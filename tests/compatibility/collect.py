"""Collect the command-only #5601 receipt from two completed public pipelines."""

import argparse
import json
import re
import runpy
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

from cases import CASES, CONFIGS, F401, SPACING, VERSIONS, parameter_suite, public_cases
from compare import AUTO, COLORS, SGR
from coverage_check import EXAMPLES
from record import check_args, digest, require

# Both final-candidate collectors and D8 replay use the same setup graph.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "d8"))
from provenance import check_setup

reader = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "jobs/download_lint_artifact.py")
)
API = reader["API"]
PROJECT = "gh/circleci-orbs-mamono210/ruff"
BUILDS = "https://circleci.com/api/v1.1/project/github/circleci-orbs-mamono210/ruff"


def read(url, *, pages=False):
    require(urlsplit(url).scheme == "https", "expected HTTPS")
    for delay in (0, 2, 5):
        time.sleep(delay)
        try:
            if pages:
                return list(reader["items"](url))
            with reader["open_url"](url) as response:
                return response.read()
        except OSError:
            continue
    raise ValueError("CircleCI data unavailable, retry the same pipeline IDs")


def unique(records, key, value):
    found = [item for item in records if item[key] == value]
    require(len(found) == 1, f"expected one {key}={value}, got {len(found)}")
    return found[0]


def download_artifact(item, job):
    """Only accept an API artifact from this job's node 0, never a supplied URL."""
    url = urlsplit(item["url"])
    require(
        type(item["node_index"]) is int
        and item["node_index"] == 0
        and url.scheme == "https"
        and url.netloc == "output.circle-artifacts.com"
        and url.path == f"/output/job/{job['id']}/artifacts/0/{item['path']}",
        f"unexpected artifact source for job {job['job_number']}",
    )
    return read(item["url"])


def artifact(job, name):
    path = f"compatibility/{name}"
    url = f"{API}/project/{PROJECT}/{job['job_number']}/artifacts"
    item = unique(read(url, pages=True), "path", path)
    return download_artifact(item, job)


def pipeline(identifier, workflow_name, sha):
    endpoint = f"{API}/pipeline/{identifier}"
    info = json.loads(read(endpoint))
    vcs = info["vcs"]
    branch = vcs["branch"]
    require(
        info["project_slug"] == PROJECT
        and info["id"] == str(identifier)
        and vcs["revision"] == sha
        and not vcs.get("tag"),
        "wrong project or revision",
    )
    observing = workflow_name == "command-observation"
    require(
        bool(branch) and ((branch == f"verify/ruff-110/{sha}") == observing),
        "wrong branch",
    )
    workflows = read(endpoint + "/workflow", pages=True)
    setup = unique(workflows, "name", "lint-pack")
    workflow = unique(workflows, "name", workflow_name)
    require(
        workflow["status"] == ("failed" if observing else "success"),
        f"{workflow_name}: unexpected workflow status",
    )

    def jobs(w):
        require(w["pipeline_id"] == info["id"], "mixed pipelines")
        return read(f"{API}/workflow/{w['id']}/job", pages=True)

    first = check_setup(setup, jobs(setup))
    second = jobs(workflow)
    inject = first["orb-tools/continue"]
    producers = [first["orb-tools/pack"], unique(second, "name", "orb-tools/pack")]
    require(
        all(j["status"] == "success" for j in [*producers, inject]),
        "pack or injection failed",
    )
    inline = artifact(inject, "inline.yml")
    require(inline, "empty injection artifact")
    return {
        "project": PROJECT,
        "revision": sha,
        "branch": branch,
        "pipeline": info["id"],
        "number": info["number"],
        "setup": setup["id"],
        "workflow": workflow["id"],
        "pack_jobs": [p["id"] for p in producers],
        "injection_job": inject["id"],
        "pack": digest(inline),
    }, second


def actions(job, meta):
    number = job["job_number"]
    build = json.loads(read(f"{BUILDS}/{number}"))
    require(
        build["vcs_revision"] == meta["revision"]
        and build["branch"] == meta["branch"]
        and build["build_num"] == number
        and build["workflows"]["job_id"] == job["id"]
        and build["status"] == job["status"],
        f"mixed run for job {number}",
    )
    result = []
    for step in build["steps"]:
        for a in step["actions"]:
            require(a["index"] == 0, "unexpected parallel node")
            result.append(
                {
                    "name": step["name"],
                    "number": a["step"],
                    "status": a["status"],
                    "exit": a.get("exit_code"),
                }
            )
    return result


def verify_exit(action, code):
    require(
        type(action["exit"]) is int
        and action["exit"] == code
        and action["status"] == ("failed" if code else "success"),
        f"wrong step result: {action}, expected {code}",
    )


def output_text(job, step):
    raw = read(f"{BUILDS}/{job['job_number']}/output/{step['number']}/0")
    events = json.loads(raw)
    require(
        events and not any(e.get("truncated") for e in events), "incomplete step output"
    )
    output = "".join(e["message"] for e in events)
    return re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", output).replace("\r", "")


def diagnostic(case, version, text):
    if case.refused:
        required = ["Ruff was not run", "'@name'"]
    elif case.code == 2:
        required = ["TOML parse error", 'line-length = "broken"']
    elif case.command == "check":
        if (
            case.target == F401
            and case.parameters.get("config_file") != "tests/jobs/ignore-f401.toml"
        ):
            required = ["F401", "unused_import.py:3:8", "Found 1 error"]
        else:
            require("F401" not in text, "unexpected lint diagnostic")
            required = ["All checks passed!"]
    elif case.code == 0:
        require(
            "@@ " not in text and "would be reformatted" not in text,
            "unexpected change",
        )
        required = ["1 file already formatted"]
    elif case.parameters["mode"] == "diff":
        change = "+VALUES = [1, 2, 3]" if case.target == SPACING else "+TOTAL = max("
        required = [f"--- {case.target}", f"+++ {case.target}", "@@ ", change]
    else:
        required = [f"{case.target}:", "would be reformatted"]
    if not case.refused:
        required.append(f"ruff {version}")
    require(
        all(marker in text for marker in required), f"missing diagnostic: {required}"
    )
    return required


def link_record(record, job, meta, version, cmd, name=None):
    expected = {
        "job": job["id"],
        "number": job["job_number"],
        "node": 0,
        "workflow": meta["workflow"],
        "revision": meta["revision"],
        "pack": meta["pack"],
        "command": cmd,
        "version": version,
        "case": name,
    }
    require(
        all(record[k] == v for k, v in expected.items()),
        f"wrong identity: {job['name']}",
    )
    require(
        record["reported_version"] == f"ruff {version}"
        and record["before"] == record["after"],
        f"binary or input mismatch: {job['name']}",
    )
    for path, fingerprint in record["before"].items():
        source = (
            CONFIGS[path].encode()
            if path in CONFIGS
            else subprocess.check_output(["git", "show", f"{meta['revision']}:{path}"])
        )
        require(fingerprint == digest(source), f"wrong input {path}")
    return {
        **expected,
        "name": job["name"],
        "status": job["status"],
        "binary": record["binary"],
        "python": record["python"],
        "url": f"https://app.circleci.com/pipelines/{PROJECT}/{meta['number']}"
        f"/workflows/{meta['workflow']}/jobs/{job['job_number']}",
    }


def observe(meta, jobs, key, *, steps=None):
    version, name = key
    case = CASES[name]
    job = unique(jobs, "name", f"h2-{version}-{name}")
    require(
        job["status"] == ("failed" if case.code else "success"), f"wrong status: {name}"
    )
    record = json.loads(artifact(job, "observation.json"))
    result = link_record(record, job, meta, version, case.command, name)
    inputs = {case.target}
    if "config_file" in case.parameters:
        inputs.add(case.parameters["config_file"])
    require(
        set(record["before"]) == inputs
        and record["step"] == case.step
        and record["parameters"] == case.parameters
        and record["calls"] == ([] if case.refused else [["--version"], case.argv()]),
        f"invalid probe: {name}",
    )
    if steps is None:
        steps = actions(job, meta)
    step = unique(steps, "name", case.step)
    verify_exit(step, case.code)
    if not case.refused:
        require(
            record["direct"]["exit"] == step["exit"],
            f"direct execution differs: {name}",
        )
    verify_exit(unique(steps, "name", "Verify command observation"), 0)
    require(
        all(s["status"] == "success" for s in steps if s is not step),
        f"{name}: unrelated step did not succeed",
    )
    output = output_text(job, step)
    return {
        **result,
        "step": step,
        "diagnostic": diagnostic(case, version, output),
        "direct": record.get("direct"),
        "before": record["before"],
        "after": record["after"],
        "parameters": case.parameters,
        "calls": record["calls"],
    }


def verify_comparisons(command, version, comparisons):
    colors = {
        (values, terminal, policy)
        for values, _ in AUTO
        for terminal in (True, False)
        for policy in ("auto", "always", "never")
    }
    if command == "check":
        old = version == VERSIONS[0]
        other = {
            "settings": 0,
            "datetime": int(old),
            "star": int(not old),
            "unsafe": 1,
            "junit": 1,
        }
        for zero in (True, False):
            for label in ("clean", "one", "tee", "many", "invalid"):
                other[f"{label}-zero-{zero}"] = {"clean": 0, "invalid": 2}.get(
                    label, int(not zero)
                )
    else:
        other = {"spacing": 1, "nested": 1}
    for row in comparisons:
        label = row["test"]
        if label == "color":
            env = tuple(row["environment"].get(key) for key in COLORS)
            key = env, row["terminal"], row["parameters"]["color"]
            require(key in colors, f"repeated or unexpected color test: {key}")
            colors.remove(key)
            require(
                bool(SGR.search(row["direct"]["stdout"])) == row["sgr"],
                "wrong SGR record",
            )
            expected = 1
        else:
            require(label in other, f"repeated or unexpected comparison: {label}")
            expected = other.pop(label)
        require(
            row["direct"]["exit"] == row["orb"]["exit"] == expected,
            f"wrong exit: {label}",
        )
        if "output_file" not in row["parameters"]:
            require(row["direct"] == row["orb"], f"mismatched comparison: {label}")
        elif expected == 2:
            require(
                row["direct"]["file"] is None and row["orb"]["file"] == digest(b""),
                "invalid configuration yielded a report",
            )
        else:
            require(
                all(row[k]["file"]["bytes"] >= 2 for k in ("direct", "orb")),
                "empty report",
            )
    require(not colors and not other, "missing direct comparisons")


def public(meta, jobs, command, version):
    job = unique(jobs, "name", f"compat-{command}-{version.replace('.', '')}")
    require(job["status"] == "success", f"failed D5 job: {job['name']}")
    record = json.loads(artifact(job, "inputs.json"))
    result = link_record(record, job, meta, version, command)
    raw = artifact(job, "differences.json")
    differences = json.loads(raw)
    for key in (
        "job",
        "number",
        "workflow",
        "pack",
        "revision",
        "node",
        "version",
        "command",
    ):
        require(differences[key] == record[key], f"mixed D7 data: {key}")
    verify_comparisons(command, version, differences["comparisons"])
    require(
        bool(record["exclusions"]) == (command == "format" and version == "0.17.6"),
        "wrong write guarantee",
    )
    steps = [s for s in actions(job, meta) if s["name"] == f"Execute ruff {command}"]
    suite = parameter_suite(command)
    rows = []
    for ordinal, (expected, row, step) in enumerate(
        zip(public_cases(command), record["rows"], steps, strict=True), 1
    ):
        name, params, argv = expected
        require(
            row["row"] == name
            and row["parameters"] == params
            and row["occurrence"] == ordinal
            and row["step"] == step["name"],
            f"wrong D5 mapping: {name}",
        )
        verify_exit(step, 0)
        check_args(suite, name, row["argv"], argv)
        if "output_file" in params:
            # tee is handled by the Orb, so its two values have identical argv.
            text = output_text(job, step)
            shown = f"Report written to {params['output_file']}:" in text
            require(
                f"ruff {version}" in text
                and shown == params.get("tee", True)
                and ("All checks passed!" in text) == shown,
                f"{name}: wrong tee output",
            )
            row["report_shown"] = shown
        rows.append({**row, "step": step})
    return {
        **result,
        "rows": rows,
        "exclusions": record["exclusions"],
        "differences": digest(raw),
    }


def collect(normal_id, observation_id):
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    normal, tests = pipeline(normal_id, "test-deploy", sha)
    observed, probes = pipeline(observation_id, "command-observation", sha)
    require(normal["pack"] == observed["pack"], "pipelines injected different packs")
    regressions = [
        "command-tests",
        "parameter-tests",
        "format-tests",
        "install-tests",
        "executor-image-test",
        "resource-class-test",
        "executor-comparison",
        "packed-command-tests",
        "check-parameter-tests",
        "format-parameter-tests",
        *[f"example-{example}" for example in EXAMPLES],
    ]
    normal["regressions"] = {}
    for name in regressions:
        job = unique(tests, "name", name)
        require(job["status"] == "success", name)
        normal["regressions"][name] = {
            "id": job["id"],
            "number": job["job_number"],
            "status": job["status"],
        }
    normal["public"] = [
        public(normal, tests, c, v) for v in VERSIONS for c in ("check", "format")
    ]
    required = [(v, name) for v in VERSIONS for name in CASES]
    require(len(probes) == len(required) + 1, "unexpected observation job inventory")
    with ThreadPoolExecutor(max_workers=4) as pool:
        observed["cases"] = list(
            pool.map(lambda key: observe(observed, probes, key), required)
        )
    require(
        len({row["job"] for row in observed["cases"]}) == len(required), "reused job"
    )
    return {"normal": normal, "observation": observed}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("normal", type=UUID)
    parser.add_argument("observation", type=UUID)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = collect(args.normal, args.observation)
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(result, out, indent=2)
        out.write("\n")
    print(f"Verified both pipelines for {result['normal']['revision']}")
