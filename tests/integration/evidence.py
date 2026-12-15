"""Read the two completed CircleCI pipelines for #5602, without credentials."""

import argparse
import csv
import json
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import UUID

import install
import yaml
from matrix import ALT, BAD, CASES, DAMAGED, F401, INSTALLS, NO_INSTALL, check_config
from probe import BROKEN, MARKER, OLD, STALE, digest, expected_inputs, require
from steps import verify_steps

# Reuse #5601's paginated transport, workflow identity, injection and step checks.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "compatibility"))
import collect as ci

REPORT = "ruff/ruff.json"
WEB = f"https://app.circleci.com/pipelines/{ci.PROJECT}"
MANIFESTS = {
    "3.13": "a6fd76df1ba285f4764a898155b7baf4a55e061a77732540a7d7b000b4369861",
    "3.14": "be79d3a7c2e4d0ed780da15c28cb7352ce82d1303227b3ee1199224a514449b0",
}


def reject_number(value):
    raise ValueError("invalid JSON number")


def read_report(case, raw, checkout):
    """Link every diagnostic to the expected file in this exact checkout."""
    require(
        case.reports == (raw is not None), f"{case.name}: unexpected artifact inventory"
    )
    if raw is None:
        return None
    rows = json.loads(raw.decode("utf-8"), parse_constant=reject_number)
    expected = expected_inputs(case) if case.key in ("f401-json", "many-json") else []
    require(
        isinstance(rows, list) and len(rows) == len(expected),
        f"{case.name}: bad report length",
    )
    files = []
    for item in rows:
        require(
            item["code"] == "F401" and item["location"] == {"row": 3, "column": 8},
            f"{case.name}: unexpected violation",
        )
        files.append(str(Path(item["filename"]).relative_to(checkout)))
    require(
        sorted(files) == sorted(expected), f"{case.name}: wrong files or duplicates"
    )
    return {
        **digest(raw),
        "path": REPORT,
        "diagnostics": len(rows),
        "files": sorted(files),
        "codes": ["F401"] if files else [],
    }


def verify_public(case, record, native):
    expected = {}
    for name in expected_inputs(case):
        source = F401 if case.key == "many-json" else name
        expected[name] = digest(Path(source).read_bytes())
    if case.config and case.key != "missing-config":
        expected[case.config] = digest(
            BROKEN if case.config == BAD else Path(case.config).read_bytes()
        )
    if case.key == "old-checkout":
        expected[str(OLD)] = digest(MARKER)
    if case.key == "stale-report":
        expected[str(STALE)] = digest(MARKER)
    before = record["before"]
    require(
        before == record["after"] and before["inputs"] == expected,
        "unexpected input or caller changes",
    )
    require(
        before["caller"]["pip"].startswith("pip ")
        and before["caller"]["command_paths"]["python"],
        "missing Python baseline",
    )
    require(record["machine"] == "x86_64" and record["uid"] > 0, "wrong runner")
    installed = record["binary"]
    require(
        (installed is None) == (case.key in NO_INSTALL), "wrong installation outcome"
    )
    fault = None
    if installed:
        root = f"/tmp/orbss-ruff-{record['uid']}-{digest(record['job'].encode())['sha256']}/venv"
        require(
            installed["version"] == case.version
            and installed["path"] == root + "/bin/ruff"
            and f" from {root}/" in record["venv_pip"],
            "wrong venv",
        )
        if native["binary"]:
            require(
                all(installed[k] == v for k, v in native["binary"].items()),
                "selected another Ruff",
            )
        if case.key in ("wrong-binary", "final-mismatch"):
            inode = record["fault"]["inode"]
            require(inode > 0 and inode != installed["inode"], "same inode")
            fault = {
                "copy": {k: installed[k] for k in ("bytes", "sha256")},
                "inode": inode,
            }
    if case.key in DAMAGED:
        fault = {"original": digest(b"[]"), "fault": case.key}
    if case.key == "corrupt-report":
        fault = {"original": digest(b"[]"), "changed": digest(b"{]")}
    require(record["fault"] == fault, "missing or unexpected fault injection")


def verify_install(record, actions, output):
    install.verify(record)
    require(
        all(s["status"] == "success" and s["exit"] in (0, None) for s in actions),
        "unexpected install job failure",
    )
    binary = record["binary"]
    isolated = record["route"] != "direct"
    runs = [s for s in actions if s["name"] == "Install Ruff"]
    require(len(runs) == 1 + isolated, "wrong install count")
    for run in runs:
        ci.verify_exit(run, 0)
    steps = {"install": runs[0]}
    markers = {}
    for role, name in [
        ("check", "Execute ruff check"),
        ("format", "Execute ruff format"),
    ]:
        step = ci.unique(actions, "name", name)
        ci.verify_exit(step, 0)
        text = output(step)
        expected = (
            "All checks passed!" if role == "check" else "1 file already formatted"
        )
        require(binary["version"] in text and expected in text, f"wrong {role} result")
        steps[role] = step
        markers[role] = [binary["version"], expected]
    if isolated:
        steps["reinstall"] = runs[1]
        for role in ("check", "format", "reinstall"):
            message = (
                f"ruff/{role}: verified {binary['path']} dev={binary['device']} "
                f"inode={binary['inode']} version={record['version']}"
            )
            require(message in output(steps[role]), f"wrong binary in {role}")
            markers.setdefault(role, []).append(message)
    numbers = [s["number"] for s in steps.values()]
    require(numbers == sorted(set(numbers)), "unexpected install/check/format order")
    return {"steps": steps, "diagnostics": markers, "decision": steps["format"]}


def match_manifest(text, minor):
    """Correlate CircleCI's short pull IDs with a reviewed linux/amd64 manifest."""
    image = "cimg/python:" + minor
    start = re.findall(r"Starting container (cimg/python[^\s]*)", text)
    require(start == [image], "missing or ambiguous Python container")
    # Progress events can run together. Ignore the pause image and require
    # the matching end marker before another container can contribute IDs.
    block = text.split("Starting container " + image, 1)[1]
    block = block.split("Starting container ", 1)[0]
    block, end, _ = block.partition(image + ":")
    require(end and "sha256:" not in block, "incomplete or conflicting image log")
    # The status stream may concatenate a byte count and the next ID.
    prefix = r"(?<![a-f0-9])([a-f0-9]{12}):\s+"
    seen = set(re.findall(prefix, block))
    complete = set(
        re.findall(prefix + r"(?:Already exists|Download complete)\b", block)
    )
    require(seen and seen == complete, "incomplete image pull")

    path = Path(__file__).with_name("images") / f"cimg-python-{minor}-amd64.json"
    data = path.read_bytes()
    sha = digest(data)["sha256"]
    require(sha == MANIFESTS[minor], "unexpected image manifest bytes")
    manifest = json.loads(data)
    entries = [manifest["config"], *manifest["layers"]]
    prefixes = {entry["digest"][7:19] for entry in entries}
    require(
        len(prefixes) == len(entries) and prefixes == complete,
        "image config or layer IDs do not match the reviewed manifest",
    )
    return {
        "image": image,
        "digest": "sha256:" + sha,
        "source": "matched-manifest",
        "platform": "linux/amd64",
        "config_prefix": manifest["config"]["digest"][7:19],
        "observed_prefixes": sorted(complete),
    }


def image_evidence(text, minor):
    """Select the primary Python image, excluding other images in the setup log."""
    image = "cimg/python:" + minor
    wanted = re.escape(image) + r"(?=[@\s,)]|$)"
    require(re.search(wanted, text), "wrong or missing executor image")
    matches = re.findall(
        r"cimg/python(?::" + re.escape(minor) + r")?@(sha256:[a-f0-9]{64})", text
    )
    if not matches:
        # Docker also prints a stand-alone Digest line within a pull.
        primary = False
        for line in text.splitlines():
            if re.search(
                r"(?i)\b(pulling (?!fs layer)|starting container |using image )", line
            ):
                primary = bool(re.search(wanted, line))
            if re.search(wanted, line) or re.search(
                r"\b"
                + re.escape(minor)
                + r":\s*Pulling from (?:docker\.io/)?cimg/python\s*$",
                line,
            ):
                primary = True
            if primary:
                matches.extend(re.findall(r"Digest:\s*(sha256:[a-f0-9]{64})\b", line))
    if not matches:
        return match_manifest(text, minor)
    require(len(set(matches)) == 1, "ambiguous image digest")
    return {"image": image, "digest": matches[0], "source": "spin-up-log"}


def observe(meta, job):
    name, number = job["name"], job["job_number"]
    case = CASES.get(name)
    route, version = (None, case.version) if case else INSTALLS[name]
    expected = "failed" if case and case.exit else "success"
    require(job["status"] == expected, f"{name}: expected {expected}")
    actions = ci.actions(job, meta)
    inventory = ci.read(f"{ci.API}/project/{ci.PROJECT}/{number}/artifacts", pages=True)

    def download(path):
        entry = ci.unique(inventory, "path", path)
        require(entry["node_index"] == 0, f"{name}: wrong node")
        return ci.read(entry["url"])

    record = json.loads(
        download("integration/job.json" if case else "integration/install.json")
    )
    identity = {
        "revision": meta["revision"],
        "workflow": meta["workflow"],
        "job": job["id"],
        "number": number,
        "node": 0,
        "version": version,
    }
    require(all(record[k] == v for k, v in identity.items()), f"{name}: mixed run")
    require(
        (
            record["name"] == name
            if case
            else record["route"] == route and record["pack"] == meta["pack"]
        ),
        f"{name}: wrong case or pack",
    )
    minor = "3.13" if (case.key in ALT if case else route == "alt") else "3.14"
    require(record["python"].startswith(minor + "."), f"{name}: wrong Python")
    cache = {}

    def output(step):
        if step["number"] not in cache:
            cache[step["number"]] = ci.output_text(job, step)
        return cache[step["number"]]

    image = image_evidence(
        output(ci.unique(actions, "name", "Spin up environment")), minor
    )
    raw = download(REPORT) if any(a["path"] == REPORT for a in inventory) else None
    if case:
        report = read_report(case, raw, record["checkout"])
        native = verify_steps(case, actions, output, report, job["id"])
        verify_public(case, record, native)
    else:
        require(raw is None, "unexpected install report")
        report = None
        native = verify_install(record, actions, output)
    return {
        "name": name,
        **identity,
        **native,
        "record": record,
        "report": report,
        "status": job["status"],
        "executor": image,
        "pipeline": meta["pipeline"],
        "pack": meta["pack"],
        "url": f"{WEB}/{meta['number']}/workflows/{meta['workflow']}/jobs/{number}",
    }, raw


def compare_environments(records):
    limits = {"3.13": set(), "3.14": set()}
    binaries = {}
    for r in records:
        row = r["record"]
        info = row["limits"]
        limits[row["python"].rsplit(".", 1)[0]].add(
            (info["cpu_limit"], info["memory_limit"])
        )
        if row["binary"]:
            key = row["version"]
            actual = (row["binary"]["sha256"], row["binary"]["bytes"])
            require(
                binaries.setdefault(key, actual) == actual, "inconsistent Ruff builds"
            )
    require(len(set(binaries.values())) == 2, "missing distinct Ruff versions")
    for entries in limits.values():
        require(len(entries) == 1, "resource limits changed within one class")
    small, medium = next(iter(limits["3.14"])), next(iter(limits["3.13"]))
    require(
        all(
            x is not None and y is not None and 0 < x < y for x, y in zip(small, medium)
        ),
        "resource class not confirmed",
    )


def gather(normal_id, observation_id):
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    subprocess.run(["git", "diff", "--quiet", "HEAD"], check=True)
    check_config(yaml.safe_load(Path(".circleci/test-deploy.yml").read_text()))
    normal, tests = ci.pipeline(normal_id, "test-deploy", sha)
    obs, commands = ci.pipeline(observation_id, "command-observation", sha)
    require(normal["pack"] == obs["pack"], "different injection packs")
    # This probe attaches the observation workflow's second pack.
    h2 = ci.unique(commands, "name", "h2-0.16.2-lint-clean")
    proof = json.loads(ci.artifact(h2, "observation.json"))
    require(
        h2["status"] == "success"
        and proof["pack"] == obs["pack"]
        and proof["revision"] == sha
        and proof["workflow"] == obs["workflow"]
        and proof["job"] == h2["id"]
        and proof["number"] == h2["job_number"]
        and proof["node"] == 0,
        "unverified observation pack",
    )
    obs["pack_consumer"] = h2["id"]
    flows = ci.read(f"{ci.API}/pipeline/{observation_id}/workflow", pages=True)
    require(
        sorted(w["name"] for w in flows)
        == sorted(
            [
                "lint-pack",
                "command-observation",
                "lint-observation",
                "format-observation",
            ]
        ),
        "unexpected observation workflows",
    )
    jobs = [
        (normal, ci.unique(tests, "name", n))
        for n in [
            *INSTALLS,
            *(x.name for x in CASES.values() if x.workflow == "test-deploy"),
        ]
    ]
    for name in ("lint-observation", "format-observation"):
        flow = ci.unique(flows, "name", name)
        require(
            flow["pipeline_id"] == str(observation_id) and flow["status"] == "failed",
            "wrong observation pipeline or status",
        )
        current = ci.read(f"{ci.API}/workflow/{flow['id']}/job", pages=True)
        require(
            sorted(j["name"] for j in current)
            == sorted(c.name for c in CASES.values() if c.workflow == name),
            "missing, duplicate or extra probes",
        )
        jobs.extend(({**obs, "workflow": flow["id"]}, j) for j in current)
    for key in ("id", "job_number"):
        require(
            len({j[key] for _, j in jobs}) == len(CASES) + len(INSTALLS), "reused job"
        )
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda pair: observe(*pair), jobs))
    records = [r for r, _ in results]
    compare_environments(records)
    return {"normal": normal, "observation": obs, "jobs": records}, {
        row["name"]: raw for row, raw in results if raw is not None
    }


def save(directory, receipt, reports):
    directory.mkdir()
    (directory / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    for name, raw in reports.items():
        (directory / (name + ".json")).write_bytes(raw)
    with (directory / "jobs.csv").open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            [
                "Ruff",
                "case",
                "job_id",
                "job",
                "status",
                "step",
                "step_number",
                "exit",
                "artifact",
                "bytes",
                "sha256",
                "codes",
                "diagnostics",
                "commit",
                "pack_sha256",
                "job_url",
            ]
        )
        for r in receipt["jobs"]:
            s = r["decision"]
            art = r["report"] or {}
            writer.writerow(
                [
                    r["version"],
                    r["name"],
                    r["job"],
                    r["number"],
                    r["status"],
                    s["name"],
                    s["number"],
                    s["exit"],
                    art.get("path"),
                    art.get("bytes"),
                    art.get("sha256"),
                    ",".join(art.get("codes", [])),
                    art.get("diagnostics"),
                    r["revision"],
                    r["pack"]["sha256"],
                    r["url"],
                ]
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("normal", type=UUID)
    parser.add_argument("observation", type=UUID)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    save(args.directory, *gather(args.normal, args.observation))
