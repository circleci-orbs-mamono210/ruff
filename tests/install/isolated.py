"""Exercise the packed install/check/format steps in independent Bash processes.

python3 tests/install/isolated.py PACKED_ORB [--index HTTPS_SIMPLE_INDEX]
Add --baseline V1_PACKED_ORB --legacy-ruff /absolute/path/to/ruff for the
byte-for-byte v1.0.0 comparison. The fixed wheels must be on the one index.
"""

import argparse
import atexit
import hashlib
import os
import shlex
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

import yaml

SNAPSHOT = Path(__file__).with_name("environment.py").resolve()


def check(result, status=0, *, contains=""):
    if (
        result.returncode != status
        or contains.encode() not in result.stdout + result.stderr
    ):
        raise AssertionError(
            (status, contains, result.returncode, result.stdout, result.stderr)
        )
    return result.stdout


def file_hashes(directory):
    return {
        str(p.relative_to(directory)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in directory.rglob("*")
        if p.is_file() and not p.is_symlink()
    }


def script(path, text):
    path.write_text("#!/bin/bash\n" + text + "\n")
    path.chmod(0o700)


class Job:
    def __init__(self, parent, commands, index=None):
        self.commands = commands
        self.temp = Path(tempfile.mkdtemp(dir=parent))
        self.checkout = self.temp / "checkout"
        self.home = self.temp / "home"
        self.shell = self.temp / "bash env"
        self.checkout.mkdir()
        self.home.mkdir()
        self.shell.write_bytes(b"export PRIOR_LINE='two words'")
        self.job_id = str(uuid.uuid4())
        self.env = {
            k: os.environ[k] for k in ("PATH", "PYENV_ROOT", "USER") if k in os.environ
        }
        self.env.update(
            HOME=str(self.home),
            CIRCLE_WORKFLOW_JOB_ID=self.job_id,
            CIRCLE_WORKING_DIRECTORY=str(self.checkout),
            BASH_ENV=str(self.shell),
            PYTHONDONTWRITEBYTECODE="1",
            LANG="C.UTF-8",
        )
        if index:
            self.env["PIP_INDEX_URL"] = index
        digest = hashlib.sha256(self.job_id.encode()).hexdigest()
        self.root = Path("/tmp") / f"orbss-ruff-{os.getuid()}-{digest}"
        assert not self.root.exists()

    def bash(self, body, env=None):
        return subprocess.run(
            ["/bin/bash", "-eo", "pipefail", "-c", body],
            cwd=self.checkout,
            env={**self.env, **(env or {})},
            capture_output=True,
            check=False,
        )

    def step(self, name, params=None, *, prefix="", env=None, commands=None):
        cmd = (commands or self.commands)[name]
        run = cmd["steps"][0]["run"]
        values = {}
        for var, text in run["environment"].items():
            if text.startswith("<<parameters.") and text.endswith(">>"):
                key = text[len("<<parameters.") : -2]
                value = (params or {}).get(key, cmd["parameters"][key]["default"])
                text = str(value).lower() if isinstance(value, bool) else str(value)
            values[var] = text.replace(r"\<<", "<<")
        return self.bash(
            prefix + "\n" + run["command"].replace(r"\<<", "<<"),
            {**values, **(env or {})},
        )

    def install(self, version, **kwargs):
        absent = not os.path.lexists(self.root)
        result = self.step("install", {"use_venv": True, "version": version}, **kwargs)
        if absent and self.root.is_dir() and not self.root.is_symlink():
            created = self.root.lstat()

            def cleanup():
                if self.root.exists() and os.path.samestat(self.root.lstat(), created):
                    shutil.rmtree(self.root)

            atexit.register(cleanup)
        return result


def legacy(job, baseline, binary):
    stub = job.temp / "recorder"
    stub.mkdir()
    script(stub / "python", '''printf '%s\\n' "$@" >"$CALLS"''')
    calls = job.temp / "calls"
    env = {"CALLS": str(calls), "PATH": f"{stub}:{job.env['PATH']}"}
    for params, requirement in (
        ({}, "ruff==0.16.2"),
        ({"version": "0.17.6"}, "ruff==0.17.6"),
        ({"version": ""}, "ruff"),
    ):
        outcomes = []
        for commands in (baseline, job.commands):
            result = job.step("install", params, env=env, commands=commands)
            check(result)
            outcomes.append((result.stdout, result.stderr, calls.read_bytes()))
        assert outcomes[0] == outcomes[1]
        assert calls.read_text().splitlines() == [
            "-m",
            "pip",
            "install",
            "--upgrade",
            requirement,
        ]

    assert subprocess.check_output([binary, "--version"]).strip() == b"ruff 0.16.2"
    env = {"PATH": f"{binary.parent}:{job.env['PATH']}"}
    (job.checkout / "clean.py").write_text("x = 1\n")
    (job.checkout / "bad.py").write_text("import os\nx=1\n")
    (job.checkout / "bad.toml").write_text("line-length = 'wrong'\n")
    initial = file_hashes(job.checkout)
    cases = [
        ("check", {"targets": "clean.py"}, 0),
        ("check", {"targets": "bad.py"}, 1),
        ("check", {"targets": "bad.py", "exit_zero": True}, 0),
        ("check", {"targets": "bad.py", "config_file": "bad.toml"}, 2),
        ("check", {"targets": "bad.py", "extra_args": "@opts"}, 1),
        ("format", {"targets": "bad.py", "extra_args": "@opts"}, 1),
    ]
    for mode in ("check", "diff"):
        cases.extend(
            [
                ("format", {"mode": mode, "targets": "clean.py"}, 0),
                ("format", {"mode": mode, "targets": "bad.py"}, 1),
                (
                    "format",
                    {"mode": mode, "targets": "bad.py", "config_file": "bad.toml"},
                    2,
                ),
            ]
        )
    for name, params, status in cases:
        observed = []
        for commands in (baseline, job.commands):
            result = job.step(
                name, {**params, "no_cache": True}, env=env, commands=commands
            )
            check(result, status)
            observed.append((result.stdout, result.stderr))
            assert file_hashes(job.checkout) == initial
        assert observed[0] == observed[1], (name, params)
    print(
        f"legacy: 3 installation branches and {len(cases)} byte-identical result pairs"
    )


def preflight(job):
    original = job.shell.read_bytes()
    for invalid in (
        "",
        "01.2.3",
        "1.02.3",
        "1.2.03",
        "v0.16.2",
        "0.16",
        "1.*.0",
        "1.0.0rc1",
        " 0.16.2",
        "１.0.0",
        ">=0.16.2",
    ):
        check(job.install(invalid), 2, contains="fixed ASCII")
    settings = [
        (k, "")
        for k in (
            "PIP_TARGET",
            "PIP_PREFIX",
            "PIP_ROOT",
            "PIP_USER",
            "PIP_PYTHON",
            "PIP_EXTRA_INDEX_URL",
            "PIP_FIND_LINKS",
            "PIP_TRUSTED_HOST",
            "PIP_LOG",
            "PIP_CACHE_DIR",
            "PIP_NO_INDEX",
            "PIP_UNKNOWN",
        )
    ]
    settings.extend(
        [
            ("PIP_USER", "0"),
            ("PIP_CONFIG_FILE", ""),
            ("PIP_CONFIG_FILE", "/unused/pip.conf"),
        ]
    )
    for value in (
        "",
        "http://index/simple",
        "https://user:masked@example.org/simple",
        "https://example.org/simple?secret=masked",
        "https://example.org/simple#masked",
        "https://one/simple https://two/simple",
    ):
        settings.append(("PIP_INDEX_URL", value))
    for key, value in settings:
        result = job.install("0.16.2", env={key: value})
        check(result, 2, contains=key)
        assert b"masked" not in result.stderr
    check(
        job.install("0.16.2", env={"CIRCLE_WORKFLOW_JOB_ID": ""}), 2, contains="JOB_ID"
    )
    check(
        job.install("0.16.2", env={"PATH": "/nonexistent"}),
        2,
        contains="requires python",
    )
    for dest in (job.checkout / "bash-env", job.temp / "link"):
        if dest.name == "link":
            dest.symlink_to(job.shell)
        check(
            job.install("0.16.2", env={"BASH_ENV": str(dest)}),
            2,
            contains="BASH_ENV" if dest.is_symlink() else "overlaps checkout",
        )
    job.shell.chmod(0o666)
    check(job.install("0.16.2"), 2, contains="unsafe file")
    job.shell.chmod(0o600)
    assert not job.root.exists() and job.shell.read_bytes() == original
    job.root.mkdir(mode=0o700)
    (job.root / "sentinel").write_text("keep")
    check(job.install("0.16.2"), 2, contains="without a verified handoff")
    assert (job.root / "sentinel").read_text() == "keep"
    (job.root / "sentinel").unlink()
    job.root.rmdir()
    print(
        f"preparation: 11 version refusals, {len(settings)} pip settings, prerequisites and ownership"
    )


def isolated(job, version, *, active=False):
    # Leave a pre-existing Ruff, Python config and user files in place.
    old = job.temp / "old-bin"
    old.mkdir()
    calls = job.temp / "foreign-calls"
    script(old / "ruff", f"touch {shlex.quote(str(calls))}\nprintf 'ruff {version}\\n'")
    if active:
        venv = job.temp / "caller-venv"
        check(job.bash(f"python -I -B -m venv {shlex.quote(str(venv))}"))
        job.env["VIRTUAL_ENV"] = str(venv)
        job.env["PATH"] = f"{venv / 'bin'}:{job.env['PATH']}"
    job.env["PATH"] = f"{old}:{job.env['PATH']}"
    (job.home / "pip").mkdir()
    (job.home / "pip/pip.conf").write_text("[global]\nno-index = true\n")
    conf = job.home / ".config/pip"
    conf.mkdir(parents=True)
    (conf / "pip.conf").write_text("[install]\ntarget = /unwritable-target\n")
    (job.checkout / "clean.py").write_text("x = 1\n")
    injection = job.checkout / "import-trap"
    injection.mkdir()
    (injection / "pip.py").write_text("raise RuntimeError('checkout import')\n")
    (injection / "sitecustomize.py").write_text(
        "raise RuntimeError('checkout import')\n"
    )
    originals = file_hashes(job.checkout), file_hashes(job.home)
    venv_files = file_hashes(venv) if active else {}
    snapshot = f'python -I -B {shlex.quote(str(SNAPSHOT))} "$PATH"'
    before = check(job.bash(snapshot))
    startup = job.shell.read_bytes()
    check(
        job.install(
            version,
            env={
                "PYTHONHOME": "/absent",
                "PYTHONPATH": str(injection),
                "PIP_CONFIG_FILE": "/dev/null",
                "PIP_NO_INPUT": "0",
                "PIP_DISABLE_PIP_VERSION_CHECK": "0",
                "PIP_NO_CACHE_DIR": "0",
            },
        ),
        contains=f"Installed isolated Ruff {version}",
    )
    published = job.shell.read_bytes()
    assert published.startswith(startup + b"\n")
    public = str(job.root / "bin")
    # The caller may already have named the not-yet-created bin directory.
    path_with_duplicates = f"{job.env['PATH']}:{public}::{public}:"
    reordered = check(
        job.bash('printf "%s" "$PATH"', env={"PATH": path_with_duplicates})
    )
    assert reordered.decode() == f"{public}:{job.env['PATH']}::"

    binary = job.root / "venv/bin/ruff"
    info = binary.stat()
    pip_version = (
        check(job.bash('"$ORBSS_RUFF_ROOT/venv/bin/python" -I -B -m pip --version'))
        .decode()
        .split()[1]
    )
    print(
        f"{version}: {binary}, dev={info.st_dev}, inode={info.st_ino}, venv pip={pip_version}"
    )
    check(job.bash('source "$BASH_ENV"; test "$PRIOR_LINE" = "two words"'))
    assert before == check(job.bash('source "$BASH_ENV"; ' + snapshot))
    successful = {"targets": "clean.py", "no_cache": True}
    for name in ("check", "format"):
        result = job.step(name, successful)
        check(result, contains=f"ruff {version}")
        assert (
            f"ruff/{name}: verified {binary} dev={info.st_dev} "
            f"inode={info.st_ino} version={version}"
        ).encode() in result.stderr
    # Make a second invocation of the private pip observable, even if it would
    # consider the installed wheel already satisfied and skip the index.
    (pip_main,) = (job.root / "venv/lib").glob("python*/site-packages/pip/__main__.py")
    original_pip = pip_main.read_bytes()
    try:
        pip_main.write_text("raise SystemExit(91)\n")
        check(job.install(version), contains=f"ruff {version}")
    finally:
        pip_main.write_bytes(original_pip)
    legacy_bin = job.temp / "legacy-pip-probe"
    legacy_bin.mkdir()
    script(legacy_bin / "python", "printf '%s\\n' \"$@\"")
    legacy_result = job.step(
        "install",
        {"version": "0.16.1", "use_venv": False},
        prefix=f"export PATH={shlex.quote(str(legacy_bin))}:$PATH",
    )
    check(legacy_result, contains="-m\npip\ninstall\n--upgrade\nruff==0.16.1")
    check(job.install("1.2.3"), 2, contains=f"already installed {version}")
    # A different file with the same version, a shell function, a missing
    # selected binary or a changed inode must never start a substitute.
    shadows = [f"export PATH={shlex.quote(str(old))}:$PATH", "ruff() { return 98; }"]
    for prefix in shadows:
        for name in ("check", "format"):
            result = job.step(name, successful, prefix=prefix)
            check(result, 2, contains="version=not run")
            check(result, 2, contains="expected path=")
            check(result, 2, contains="observed path=")
            check(
                job.step(name, {"extra_args": "@opts"}, prefix=prefix),
                1,
                contains="not accepted",
            )
        check(job.install(version, prefix=prefix), 2, contains="version=not run")
    report = job.checkout / "report.txt"
    check(
        job.step(
            "check", {**successful, "output_file": str(report)}, prefix=shadows[0]
        ),
        2,
    )
    assert not report.exists() and not calls.exists()
    saved = binary.with_name("saved")
    binary.rename(saved)
    try:
        check(job.step("check", successful), 2, contains="version=not run")
        shutil.copy2(saved, binary)
        check(job.step("format", successful), 2, contains="version=not run")
        binary.unlink()
    finally:
        saved.rename(binary)
    record = job.root / "installation.json"
    recorded = record.read_bytes()
    try:
        record.write_bytes(recorded + b" ")
        check(
            job.step("check", successful), 2, contains="record does not match handoff"
        )
        check(job.install(version), 2, contains="record does not match handoff")
    finally:
        record.write_bytes(recorded)
    original_binary = binary.read_bytes()
    try:
        script(binary, "echo 'ruff 9.9.9'")
        check(job.step("check", successful), 2, contains="version=9.9.9")
    finally:
        binary.write_bytes(original_binary)
    for name in ("check", "format"):
        check(
            job.step(name, successful, prefix="unset -f orbss_ruff_verify"),
            2,
            contains="missing handoff",
        )
        check(
            job.step(
                name,
                successful,
                env={"BASH_ENV": "/dev/null", "ORBSS_RUFF_REQUIRE_VENV": "1"},
            ),
            2,
        )
    startup_data = job.shell.read_bytes()
    job.shell.write_bytes(startup + b"\n")
    try:
        check(job.install(version), 2, contains="without a verified handoff")
    finally:
        job.shell.write_bytes(startup_data)
    check(job.step("format", successful))
    assert published == job.shell.read_bytes() and check(job.bash(snapshot)) == before
    assert originals == (file_hashes(job.checkout), file_hashes(job.home))
    assert not active or venv_files == file_hashes(venv)
    print(
        f"{version}: both consumers, conflicts, input order, retries and environment preservation passed"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("packed", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--legacy-ruff", type=Path)
    parser.add_argument("--index")
    args = parser.parse_args()
    commands = yaml.safe_load(args.packed.read_bytes())["commands"]
    if bool(args.baseline) != bool(args.legacy_ruff):
        parser.error("--baseline and --legacy-ruff must be supplied together")
    with tempfile.TemporaryDirectory(prefix="ruff-isolated-cases-") as tmp:

        def job():
            return Job(tmp, commands, args.index)

        if args.baseline:
            legacy(
                job(),
                yaml.safe_load(args.baseline.read_bytes())["commands"],
                args.legacy_ruff.resolve(),
            )
        preflight(job())
        for version in ("0.16.2", "0.17.6"):
            test_job = job()
            isolated(test_job, version, active=version == "0.17.6")
        failure = job()
        before = failure.shell.read_bytes()
        check(failure.install("999999.999999.999999"), 2, contains="wheel install")
        assert before == failure.shell.read_bytes()
        assert not (failure.root / "installation.json").exists()
        print("unavailable wheel: exit 2, no published state")


if __name__ == "__main__":
    main()
