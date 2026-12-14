"""Bracket native CircleCI steps. The step and the job keep their real status."""

import hashlib
import json
import os
import platform
import shlex
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

from cases import (
    ARGUMENTS,
    CASES,
    CLEAN,
    CONFIGS,
    VERSIONS,
    parameter_suite,
    public_cases,
)

ROOT = Path("/tmp/ruff-compat")
RESULTS = ROOT / "results"
SHIM = ROOT / "bin/ruff"
CALLS = ROOT / "calls"
PACK = Path("/tmp/packed-orb.yml")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(data):
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def save(path, data):
    path.write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def packed():
    """Only the root orb.yml of this workflow's pack is a valid reference."""
    with tarfile.open("dist/orb_source.tar.gz", "r:gz") as archive:
        files = [m for m in archive if Path(m.name).name == "orb.yml"]
        require(len(files) == 1, "missing or duplicate orb.yml")
        member = files[0]
        require(
            member.name in ("./orb.yml", "orb.yml") and member.isfile() and member.size,
            "expected a nonempty regular orb.yml at archive root",
        )
        return archive.extractfile(member).read()


def inputs(case):
    files = [case.target if case else CLEAN]
    if case and "config_file" in case.parameters:
        files.append(case.parameters["config_file"])
    result = {}
    for name in files:
        data = Path(name).read_bytes()
        expected = (
            CONFIGS[name].encode()
            if name in CONFIGS
            else subprocess.check_output(["git", "show", f"HEAD:{name}"])
        )
        require(data and data == expected, f"missing or changed input: {name}")
        result[name] = digest(data)
    return result


def identity():
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    require(sha == os.environ["CIRCLE_SHA1"], "checkout revision differs from pipeline")
    return {
        "revision": sha,
        "workflow": os.environ["CIRCLE_WORKFLOW_ID"],
        "job": os.environ["CIRCLE_WORKFLOW_JOB_ID"],
        "number": int(os.environ["CIRCLE_BUILD_NUM"]),
        "node": int(os.environ["CIRCLE_NODE_INDEX"]),
        "version": os.environ["COMPAT_VERSION"],
        "command": (
            CASES[os.environ["COMPAT_CASE"]].command
            if os.getenv("COMPAT_CASE")
            else os.environ["COMPAT_COMMAND"]
        ),
        "case": os.getenv("COMPAT_CASE"),
        "pack": digest(packed()),
    }


def validate_recorder(env, version):
    selected = shutil.which("ruff", path=env["PATH"])
    require(selected == str(SHIM), f"expected recorder {SHIM}, found {selected}")
    start = CALLS.stat().st_size
    result = subprocess.check_output(["ruff", "--version"], env=env, text=True)
    require(result.strip() == f"ruff {version}", f"unexpected executable: {result}")
    require(
        CALLS.read_bytes()[start:].split() == [b"ruff", b"--version"],
        "recorder inactive",
    )
    return result.strip()


def begin(meta, case):
    RESULTS.mkdir(parents=True, exist_ok=True)
    if case:
        for name, body in CONFIGS.items():
            Path(name).write_text(body, encoding="utf-8")
    else:
        require(
            PACK.read_bytes() == packed(),
            "the rendered pack differs from the workspace",
        )
    meta["before"] = inputs(case)
    real = Path(shutil.which("ruff")).resolve()
    meta["binary"] = digest(real.read_bytes())
    meta["executable"] = str(real)
    SHIM.parent.mkdir()
    shutil.copyfile(ARGUMENTS / "record-real-ruff.sh", SHIM)
    SHIM.chmod(0o755)
    CALLS.touch(exist_ok=False)
    exports = {
        # Launch finish directly. The pyenv python shim prepends its own
        # bin directory to PATH, hiding the recorder used by native steps.
        "RECORD_PYTHON": sys.executable,
        "RECORD_RUFF_CALLS": str(CALLS),
        "RECORD_RUFF_ARGV": str(ROOT / "argv"),
        "RECORD_RUFF_REAL": str(real),
    }
    env = {**os.environ, **exports, "PATH": f"{SHIM.parent}:{os.environ['PATH']}"}
    meta["reported_version"] = validate_recorder(env, meta["version"])
    meta["python"] = platform.python_version()
    CALLS.write_bytes(b"")
    save(ROOT / "begin.json", meta)
    with open(os.environ["BASH_ENV"], "a", encoding="utf-8") as dest:
        for key, value in exports.items():
            print(f"export {key}={shlex.quote(value)}", file=dest)
        print(f'export PATH={SHIM.parent}:"$PATH"', file=dest)


def check_args(suite, name, actual, expected):
    # Allow a different order for independent flags, never for --config or paths.
    def signature(tokens):
        boundary = tokens.index("--")
        flags = tokens[1:boundary]
        return (
            tokens[0],
            sorted(suite["items"](flags)),
            suite["config_values"](flags),
            tokens[boundary:],
        )

    require(
        signature(actual) == signature(expected), f"{name}: {actual!r} != {expected!r}"
    )


def public_inputs(command, calls):
    suite = parameter_suite(command)
    rows = list(public_cases(command))
    require(len(calls) == 2 * len(rows), f"{command}: unexpected number of calls")
    observations = []
    for index, (name, parameters, expected) in enumerate(rows):
        version, actual = calls[2 * index : 2 * index + 2]
        require(version == ["--version"], f"{name}: missing version probe")
        check_args(suite, name, actual, expected)
        observations.append(
            {
                "row": name,
                "parameters": parameters,
                "step": f"Execute ruff {command}",
                "occurrence": index + 1,
                "argv": actual,
            }
        )
    return observations


def finish(current, case):
    meta = json.loads((ROOT / "begin.json").read_text())
    require(
        all(meta[key] == value for key, value in current.items()),
        "job identity changed",
    )
    real = Path(os.environ["RECORD_RUFF_REAL"])
    require(
        str(real) == meta["executable"] and digest(real.read_bytes()) == meta["binary"],
        "Ruff executable changed",
    )
    meta["after"] = inputs(case)
    require(meta["before"] == meta["after"], "fixtures changed")
    # Snapshot before the second positive control, so neither control is counted.
    lines = [shlex.split(line) for line in CALLS.read_text().splitlines()]
    require(
        all(line and line[0] == "ruff" for line in lines), "malformed recorder output"
    )
    calls = [line[1:] for line in lines]
    require(
        validate_recorder(os.environ, meta["version"]) == meta["reported_version"],
        "Ruff version changed",
    )
    if case:
        expected = [] if case.refused else [["--version"], case.argv()]
        require(calls == expected, f"{meta['case']}: unexpected calls {calls!r}")
        meta.update(step=case.step, parameters=case.parameters, calls=calls)
        # Outside the measurement window, replay the actual argv without the
        # Orb. A rejected input must never be replayed as an argument file.
        if not case.refused:
            control = subprocess.run(
                [real, *calls[-1]], capture_output=True, check=False
            )
            require(
                control.returncode == case.code and inputs(case) == meta["after"],
                f"direct control failed: {meta['case']}",
            )
            meta["direct"] = {
                "exit": control.returncode,
                "stdout": digest(control.stdout),
                "stderr": digest(control.stderr),
            }
        # A failed job's numeric exit code must come from CircleCI, not this step.
        save(RESULTS / "observation.json", meta)
    else:
        meta["rows"] = public_inputs(meta["command"], calls)
        meta["exclusions"] = []
        if meta["version"] == "0.17.6" and meta["command"] == "format":
            meta["exclusions"].append(
                {
                    "version": "0.17.6",
                    "scope": "exit_non_zero_on_format when mode=write rewrites the input",
                    "reason": "H2(a) covers inspection only. Write argument acceptance is tested on clean input.",
                }
            )
        save(RESULTS / "inputs.json", meta)
    print(
        f"{meta['command']} {meta['version']}: {len(calls)} launches, pack {meta['pack']}"
    )


if __name__ == "__main__":
    metadata = identity()
    require(metadata["version"] in VERSIONS, "unknown version")
    probe = CASES[metadata["case"]] if metadata["case"] else None
    if probe:
        require(probe.command == metadata["command"], "wrong command for observation")
    {"begin": begin, "finish": finish}[sys.argv[1]](metadata, probe)
