"""Create and independently replay §13.5 observation data from public CircleCI."""

import argparse
import json
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from provenance import ORB_LINT, check_setup, identifier, loads
from provenance import SETUP as SETUP_JOBS

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/integration"))
import evidence as consumer
from evidence import ci, digest, require

# S selects the complete inventory, never an untrusted receipt or artifact.
COMMAND = "command-observation"
COMMANDS = {
    f"h2-{version}-{name}": (version, name)
    for version in ci.VERSIONS
    for name in ci.CASES
}
CONSUMERS = {
    name: case
    for name, case in consumer.CASES.items()
    if case.workflow != "test-deploy"
}
REPORTS = tuple(sorted(n for n, case in CONSUMERS.items() if case.reports))
RECEIPT = "observation/receipt.json"
FILES = frozenset([RECEIPT, *(f"observation/{n}.json" for n in REPORTS)])
SETUP = "lint-pack"
PACK = "orb-tools/pack"
INVENTORY = {
    SETUP: SETUP_JOBS | {ORB_LINT},
    COMMAND: {PACK, *COMMANDS},
    **{
        flow: {n for n, case in CONSUMERS.items() if case.workflow == flow}
        for flow in ("lint-observation", "format-observation")
    },
}


def encode(data):
    return (
        json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
    ).encode()


def inventory(meta, command_jobs):
    pipeline = meta["pipeline"]
    flows = ci.read(f"{ci.API}/pipeline/{pipeline}/workflow", pages=True)
    require(sorted(f["name"] for f in flows) == sorted(INVENTORY), "wrong workflows")
    workflows = {f["name"]: identifier(f["id"]) for f in flows}
    require(
        len(set(workflows.values())) == len(INVENTORY)
        and workflows[SETUP] == meta["setup"]
        and workflows[COMMAND] == meta["workflow"],
        "mixed observation workflows",
    )
    tasks = []
    ids, numbers = set(), set()
    for name, expected in INVENTORY.items():
        flow = ci.unique(flows, "name", name)
        uid = workflows[name]
        require(
            flow["pipeline_id"] == pipeline
            and (name == SETUP or flow["status"] == "failed"),
            f"{name}: wrong pipeline or status",
        )
        jobs = (
            command_jobs
            if name == COMMAND
            else ci.read(f"{ci.API}/workflow/{uid}/job", pages=True)
        )
        require(
            sorted(j["name"] for j in jobs) == sorted(expected),
            f"{name}: wrong job inventory",
        )
        if name == SETUP:
            setup = check_setup(flow, jobs)
            require(
                setup[PACK]["id"] == meta["pack_jobs"][0]
                and setup["orb-tools/continue"]["id"] == meta["injection_job"],
                "changed setup jobs",
            )
        for job in jobs:
            job_id, number = identifier(job["id"]), job["job_number"]
            require(
                type(number) is int
                and number > 0
                and job_id not in ids
                and number not in numbers,
                "missing or repeated observation job",
            )
            ids.add(job_id)
            numbers.add(number)
            if name == SETUP:
                continue  # Checked above. Setup jobs are never observation cases.
            if job["name"] == PACK:
                require(job["status"] == "success", "observation prerequisites failed")
            else:
                tasks.append(({**meta, "workflow": uid}, job))
    return workflows, sorted(tasks, key=lambda task: task[1]["name"])


def fingerprint(binary):
    size, sha = binary["bytes"], binary["sha256"]
    require(
        type(size) is int and size > 0 and re.fullmatch("[a-f0-9]{64}", sha),
        "invalid binary",
    )
    return {"bytes": size, "sha256": sha}


def command_row(meta, job):
    key = COMMANDS[job["name"]]
    actions = ci.actions(job, meta)
    case = ci.CASES[key[1]]
    numbers = [s["number"] for s in actions]
    require(
        all(type(n) is int for n in numbers)
        and numbers == sorted(set(numbers))
        and [s["name"] for s in actions if s["name"].startswith("Execute ruff ")]
        == [case.step]
        and all(s["exit"] in (None, 0) for s in actions if s["name"] != case.step),
        "unexpected command actions",
    )
    row = ci.observe(meta, [job], key, steps=actions)
    direct = row["direct"]
    if case.refused:
        require(direct is None, "unexpected direct run")
    else:
        require(
            type(direct["exit"]) is int and direct["exit"] == case.code,
            "wrong direct result",
        )
    spin = ci.unique(actions, "name", "Spin up environment")
    return {
        "decision": row["step"],
        "steps": {case.command: row["step"]},
        "diagnostics": {case.command: row["diagnostic"]},
        "skipped": [],
        "executor": consumer.image_evidence(ci.output_text(job, spin), "3.14"),
        "binary": fingerprint(row["binary"]),
        "observed_version": row["version"],
        "direct_exit": None if case.refused else direct["exit"],
        "before": row["before"],
        "after": row["after"],
        "parameters": case.parameters,
        "calls": row["calls"],
        "report": None,
    }


def consumer_row(row):
    record = row["record"]
    binary = record["binary"]
    # Do not copy the full caller environment, step logs or signed URLs into Git.
    result = {
        k: row[k]
        for k in ("decision", "steps", "skipped", "diagnostics", "executor", "report")
    }
    for side in ("before", "after"):
        snapshot = record[side]
        result[side] = {
            "inputs": snapshot["inputs"],
            "caller": digest(encode(snapshot["caller"])),
        }
    result["binary"] = None
    result["observed_version"] = None
    if binary:
        require(
            type(binary["device"]) is int and type(binary["inode"]) is int,
            "invalid file identity",
        )
        result["binary"] = {
            **fingerprint(binary),
            **{k: binary[k] for k in ("path", "device", "inode")},
        }
        result["observed_version"] = binary["version"]
    else:
        result["not_installed"] = CONSUMERS[row["name"]].key
    return result


def collect(pipeline_id, sha, pack):
    """Read one completed observation pipeline, with no dependency on a main run."""
    require(re.fullmatch("[a-f0-9]{40}", sha), "expected a full revision")
    meta, commands = ci.pipeline(identifier(pipeline_id), COMMAND, sha)
    require(pack is None or pack == meta["pack"], "different inline pack")
    workflows, tasks = inventory(meta, commands)

    def observe(task):
        current, job = task
        name = job["name"]
        try:
            if name in COMMANDS:
                return command_row(current, job), None
            return consumer.observe(current, job)
        except (
            ValueError,
            LookupError,
            TypeError,
            OSError,
            subprocess.CalledProcessError,
        ):
            # A failing HTTP client or JSON parser may include sensitive input.
            raise ValueError(
                f"observation failed: {name}, job {job['job_number']}"
            ) from None

    results = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        # map preserves S's row order regardless of request completion order.
        for count, result in enumerate(pool.map(observe, tasks), 1):
            results.append(result)
            if count % 10 == 0:
                print(f"Read CircleCI observations {count}/{len(tasks)}", flush=True)
    consumer.compare_environments([r for r, _ in results if "record" in r])
    rows, files, binaries = [], {}, {}
    for (current, job), (row, raw) in zip(tasks, results, strict=True):
        name = job["name"]
        if name in COMMANDS:
            version, key = COMMANDS[name]
            expected = ci.CASES[key].code
        else:
            case = CONSUMERS[name]
            version, expected = case.version, case.exit
            row = consumer_row(row)
        ci.verify_exit(row["decision"], expected)
        require(job["status"] == row["decision"]["status"], "unexpected job status")
        if row["binary"]:
            binary = fingerprint(row["binary"])
            require(
                row["observed_version"] == version
                and binaries.setdefault(version, binary) == binary,
                "inconsistent Ruff builds",
            )
        if raw is not None:
            require(name in REPORTS and raw, "unexpected or empty report")
            files[f"observation/{name}.json"] = raw
        rows.append(
            {
                "name": name,
                "version": version,
                "workflow": current["workflow"],
                "job": job["id"],
                "number": job["job_number"],
                "node": 0,
                "status": job["status"],
                **row,
            }
        )
    counts = {str(n): sum(r["decision"]["exit"] == n for r in rows) for n in (0, 1, 2)}
    files[RECEIPT] = encode(
        {**meta, "workflows": workflows, "counts": counts, "cases": rows}
    )
    require(files.keys() == FILES, "incomplete observation data")
    return files


def verify(read_file, sha, pack):
    """Only the canonical UUID from E selects a request. Never follow E's URLs."""
    raw = read_file(RECEIPT)
    receipt = loads(raw)
    require(
        receipt["revision"] == sha
        and receipt["pack"] == pack
        and pack is not None
        and receipt["project"] == ci.PROJECT
        and receipt["branch"] == f"verify/ruff-110/{sha}"
        and sorted(r["name"] for r in receipt["cases"])
        == sorted([*COMMANDS, *CONSUMERS]),
        "wrong observation receipt",
    )
    expected = collect(identifier(receipt["pipeline"]), sha, pack)
    # Canonical bytes also reject duplicates, bool-as-int, extra fields and stale step data.
    require(raw == expected.pop(RECEIPT), "receipt differs from CircleCI")
    for path, data in expected.items():
        require(read_file(path) == data, f"wrong observation JSON: {path}")
    summary = {k: v for k, v in receipt.items() if k != "cases"}
    summary["receipt_sha256"] = digest(raw)["sha256"]
    summary["cases"] = [
        {
            k: r[k]
            for k in (
                "name",
                "version",
                "workflow",
                "job",
                "number",
                "status",
                "decision",
                "report",
            )
        }
        for r in receipt["cases"]
    ]
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pipeline", type=identifier)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    dest = args.directory.resolve()
    require(
        Path.cwd() == ROOT and not dest.is_relative_to(ROOT),
        "run at S, write outside the checkout",
    )
    require(not dest.exists(), "output directory exists")
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    subprocess.run(["git", "diff", "--quiet", "HEAD"], check=True)
    files = collect(args.pipeline, sha, None)
    dest.mkdir()
    (dest / "observation").mkdir()
    for name, data in files.items():
        (dest / name).write_bytes(data)
    print(f"Verified {len(COMMANDS) + len(CONSUMERS)} observations for {sha}")


if __name__ == "__main__":
    main()
