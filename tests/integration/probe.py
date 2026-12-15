"""Observe public jobs before validation and after their last native command."""

import hashlib
import json
import os
import platform
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

from matrix import ALT, BAD, CASES, DAMAGED, F401, NO_INSTALL

TESTS = Path(__file__).resolve().parents[1]
WORK = Path("/tmp/ruff-job")
ROOT = Path("/tmp/orbss-ruff-lint")
PART = ROOT / "current.part"
SEALED = ROOT / "ruff.json"
STALE = ROOT / "upload/ruff.json"
OLD = Path("reports/ruff.json")
MARKER = b'["earlier run"]\n'
BROKEN = b'line-length = "broken"\n'


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(data):
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def put(name, value):
    with (WORK / name).open("x") as stream:
        json.dump(value, stream, indent=2, sort_keys=True)


def get(name):
    return json.loads((WORK / name).read_bytes())


def expected_inputs(case):
    if case.key == "many-json":
        return [f"many/case_{i:02d}.py" for i in range(64)]
    if case.targets == ".":
        return sorted(
            subprocess.check_output(["git", "ls-files", "*.py"], text=True).splitlines()
        )
    return [] if case.key == "outside" else [case.targets]


def snapshot(case, shell_path):
    caller = runpy.run_path(str(TESTS / "install/environment.py"))["snapshot"](
        shell_path
    )
    caller["path"] = digest(os.pathsep.join(caller["path"]).encode())
    inputs = expected_inputs(case)
    if case.config and case.key != "missing-config":
        inputs.append(case.config)
    if case.key == "old-checkout":
        inputs.append(str(OLD))
    if case.key == "stale-report":
        inputs.append(str(STALE))
    return {
        "inputs": {p: digest(Path(p).read_bytes()) for p in inputs},
        "caller": caller,
    }


def identity(case):
    env = os.environ
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    require(sha == env["CIRCLE_SHA1"], "wrong checkout")
    if case.workflow != "test-deploy":
        require(
            env["CIRCLE_BRANCH"] == "verify/ruff-110/" + sha, "wrong observation branch"
        )
    return {
        "revision": sha,
        "name": case.name,
        "job": env["CIRCLE_WORKFLOW_JOB_ID"],
        "number": int(env["CIRCLE_BUILD_NUM"]),
        "workflow": env["CIRCLE_WORKFLOW_ID"],
        "node": int(env["CIRCLE_NODE_INDEX"]),
        "version": case.version,
        "checkout": str(Path.cwd()),
    }


def begin(case, shell_path):
    require(os.environ["JOB_TARGETS"] == case.targets, "dropped target")
    require(os.environ["JOB_CONFIG_FILE"] == case.config, "dropped configuration")
    subprocess.run(["git", "diff", "--exit-code", "--quiet", "HEAD"], check=True)
    if case.key == "many-json":
        Path("many").mkdir()
        for target in expected_inputs(case):
            shutil.copyfile(F401, target)
    elif case.key in ("stale-report", "old-checkout"):
        path = STALE if case.key == "stale-report" else OLD
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(MARKER)
    elif case.config == BAD:
        Path(BAD).write_bytes(BROKEN)
    put("before.json", {**identity(case), "before": snapshot(case, shell_path)})


def damage(case):
    # Invoked by the report step's EXIT trap only. Exclusive creation and
    # the second check below reject a missing, repeated or incomplete fault.
    require(case.key in DAMAGED and PART.read_bytes() == b"[]", "not a clean report")
    with (WORK / "damage-once").open("a") as out:
        out.write("report\n")
    put("original.json", digest(PART.read_bytes()))
    if case.key == "missing-report":
        PART.unlink()
    else:
        PART.write_bytes(b"" if case.key == "empty-report" else b"[")


def validate_fault(case):
    if case.key in DAMAGED:
        require(
            (WORK / "damage-once").read_bytes() == b"report\n", "expected one fault"
        )
        require(get("original.json") == digest(b"[]"), "wrong original report")
        if case.key == "missing-report":
            require(not PART.exists(), "report still present")
        else:
            require(
                PART.read_bytes() == (b"" if case.key == "empty-report" else b"["),
                "wrong damage",
            )
        require(not SEALED.exists(), "damaged report was sealed")
        return {"original": get("original.json"), "fault": case.key}
    if case.key == "corrupt-report":
        require(
            SEALED.read_bytes() == b"[]" and not STALE.exists(),
            "expected sealed clean report",
        )
        with SEALED.open("r+b") as stream:
            stream.write(b"{")
        return {"original": digest(b"[]"), "changed": digest(SEALED.read_bytes())}
    if case.key == "invalid-config" and case.save:
        require(
            PART.read_bytes() == b"" and not SEALED.exists(), "expected empty part only"
        )
    if case.key in ("wrong-binary", "final-mismatch"):
        a = Path(os.environ["ORBSS_RUFF_ROOT"]) / "venv/bin/ruff"
        b = WORK / "other/ruff"
        require(
            not a.samefile(b) and a.read_bytes() == b.read_bytes(),
            "missing same-version control",
        )
        return {"copy": digest(b.read_bytes()), "inode": b.stat().st_ino}
    if case.key == "redirect":
        require(not (WORK / "redirected").exists(), "unexpected redirected report")
    if case.key == "blocked-pip":
        require(not (WORK / "forbidden").exists(), "pip wrote to PIP_TARGET")
    return None


def finish(case, shell_path):
    row = get("before.json")
    require(row == {**identity(case), "before": row["before"]}, "job identity changed")
    row["after"] = snapshot(case, shell_path)
    require(
        row["before"] == row["after"], "consumer inputs or Python environment changed"
    )
    subprocess.run(["git", "diff", "--exit-code", "--quiet", "HEAD"], check=True)
    expected_python = "3.13" if case.key in ALT else "3.14"
    require(
        platform.python_version().startswith(expected_python + "."), "wrong CPython"
    )
    env = runpy.run_path(str(TESTS / "environment/record.py"))
    row.update(
        python=platform.python_version(),
        machine=platform.machine(),
        uid=os.getuid(),
        os_release=env["os_release"](),
        limits=env["cgroup_limits"](),
        binary=None,
    )
    root = os.environ.get("ORBSS_RUFF_ROOT")
    require(bool(root) == (case.key not in NO_INSTALL), "unexpected installer result")
    if root:
        binary = Path(root) / "venv/bin/ruff"
        info = binary.stat()
        require(os.environ["ORBSS_RUFF_VERSION"] == case.version, "wrong version")
        require(
            Path(shutil.which("ruff", path=shell_path)).samefile(binary),
            "wrong post-step selection",
        )
        row["binary"] = dict(
            path=str(binary),
            device=info.st_dev,
            inode=info.st_ino,
            version=case.version,
            **digest(binary.read_bytes()),
        )
        row["venv_pip"] = subprocess.check_output(
            [binary.with_name("python"), "-I", "-B", "-m", "pip", "--version"],
            text=True,
        ).strip()
    row["fault"] = validate_fault(case)
    put("job.json", row)
    print(
        f"Observed {case.name}, job {row['job']}, node {row['node']}; inputs unchanged"
    )


if __name__ == "__main__":
    case = CASES[(WORK / "name").read_text().strip()]
    {"begin": begin, "finish": finish, "damage": damage}[sys.argv[1]](
        case, *sys.argv[2:]
    )
