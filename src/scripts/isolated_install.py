"""Packed into ruff/install. The handoff carries this code into subsequent Bash steps."""

import fcntl
import hashlib
import json
import os
import re
import secrets
import shlex
import stat
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
TEMP = Path("/tmp")
MARKS = ("ORBSS_RUFF_ROOT", "ORBSS_RUFF_VERSION", "ORBSS_RUFF_PROOF")
PIP_OPTIONS = {
    "PIP_CONFIG_FILE",
    "PIP_INDEX_URL",
    "PIP_DISABLE_PIP_VERSION_CHECK",
    "PIP_NO_INPUT",
    "PIP_NO_CACHE_DIR",
}


class Refusal(Exception):
    """A failure that is safe to display without pip settings or credentials."""


def identity(info):
    return [info.st_dev, info.st_ino]


def private_directory(path, *, mode=None):
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o022
        or path.resolve(strict=True) != path
        or (mode is not None and stat.S_IMODE(info.st_mode) != mode)
    ):
        raise Refusal(f"unsafe directory: {path}")
    return info


def regular_file(path, info, *, executable=False):
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o022
        or info.st_nlink != 1
        or (executable and not os.access(path, os.X_OK))
    ):
        raise Refusal(f"unsafe file: {path}")


def trusted_parents(directory):
    for path in (*reversed(directory.parents), directory):
        info = path.lstat()
        sticky = info.st_mode & stat.S_ISVTX
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid not in (0, os.getuid())
            or (info.st_mode & 0o022 and not sticky)
        ):
            raise Refusal(f"unsafe parent directory: {path}")


def job_root():
    job = os.environ.get("CIRCLE_WORKFLOW_JOB_ID", "")
    if not job.strip():
        raise Refusal("missing CIRCLE_WORKFLOW_JOB_ID")
    key = hashlib.sha256(job.encode()).hexdigest()
    return TEMP / f"orbss-ruff-{os.getuid()}-{key}"


def outside_checkout(path):
    roots = [Path.cwd()]
    working = os.environ.get("CIRCLE_WORKING_DIRECTORY")
    if working:
        roots.append(Path(working).expanduser().resolve())
    if any(path.is_relative_to(root) or root.is_relative_to(path) for root in roots):
        raise Refusal(f"overlaps checkout: {path}")


def bash_env_path(root):
    path = Path(os.environ.get("BASH_ENV", ""))
    if not path.is_absolute() or path.resolve() != path or path.is_relative_to(root):
        raise Refusal("BASH_ENV must be an absolute, separate, physical path")
    outside_checkout(path)
    trusted_parents(path.parent)
    try:
        regular_file(path, path.lstat())
    except FileNotFoundError:
        if not os.access(path.parent, os.W_OK | os.X_OK):
            raise Refusal(f"BASH_ENV parent is not writable: {path.parent}") from None
    else:
        if not os.access(path, os.W_OK):
            raise Refusal(f"BASH_ENV is not writable: {path}")
    return path


def index_url():
    for name in sorted(os.environ):
        if name.startswith("PIP_") and name not in PIP_OPTIONS:
            raise Refusal(f"unsupported setting {name}")
    if os.environ.get("PIP_CONFIG_FILE", "/dev/null") != "/dev/null":
        raise Refusal("unsupported setting PIP_CONFIG_FILE")
    value = os.environ.get("PIP_INDEX_URL", "https://pypi.org/simple")
    try:
        parsed = urlsplit(value)
        port = parsed.port  # Reject malformed and out-of-range ports.
        valid = (
            parsed.scheme == "https"
            and parsed.hostname
            and not parsed.username
            and not any(c in value for c in "@?#\\,")
            and all(32 < ord(c) < 127 for c in value)
            and (port is None or port > 0)
        )
    except ValueError:
        valid = False
    if not valid:
        raise Refusal("unsupported setting PIP_INDEX_URL")
    return value


def version_of(path):
    result = subprocess.run(
        [path, "--version"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    line = result.stdout.decode("ascii", errors="replace").strip()
    if (
        result.returncode == 0
        and line.startswith("ruff ")
        and VERSION.fullmatch(line[5:])
    ):
        return line[5:]
    raise Refusal("executable returned an invalid version")


def read_record(root):
    root_info = private_directory(root, mode=0o700)
    record = root / "installation.json"
    regular_file(record, record.lstat())
    data = record.read_bytes()
    if hashlib.sha256(data).hexdigest() != os.environ.get("ORBSS_RUFF_PROOF"):
        raise Refusal(f"installation record does not match handoff: {record}")
    state = json.loads(data)
    if (
        state["job"] != os.environ["CIRCLE_WORKFLOW_JOB_ID"]
        or state["uid"] != os.getuid()
        or state["root"] != str(root)
        or state["root_id"] != identity(root_info)
        or state["version"] != os.environ.get("ORBSS_RUFF_VERSION")
    ):
        raise Refusal(
            f"job, owner, directory or version does not match record: {record}"
        )
    return state


def check_layout(root, expected_id):
    binary = root / "venv/bin/ruff"
    public = root / "bin"
    for directory in (binary.parent.parent, binary.parent, public):
        private_directory(directory)
    info = binary.lstat()
    regular_file(binary, info, executable=True)
    link = public / "ruff"
    if (
        set(public.iterdir()) != {link}
        or not link.is_symlink()
        or link.lstat().st_uid != os.getuid()
        or link.readlink() != binary
        or binary.resolve(strict=True) != binary
        or identity(info) != expected_id
    ):
        raise Refusal(f"Ruff file or public link has changed: {binary}")
    return binary


def verify(step, kind, selected):
    version = os.environ.get("ORBSS_RUFF_VERSION", "")
    observed_version = "not run"
    expected = "(missing)"
    observed = selected if kind == "file" else f"({kind or 'missing'})"
    try:
        root = job_root()
        expected = str(root / "venv/bin/ruff")
        if str(root) != os.environ.get("ORBSS_RUFF_ROOT"):
            raise Refusal("job directory does not match handoff")
        state = read_record(root)
        binary = check_layout(root, state["ruff_id"])
        if (
            kind != "file"
            or not selected
            or Path(selected).resolve(strict=True) != binary
        ):
            raise Refusal("Bash selected a different Ruff")
        if identity(Path(selected).stat()) != state["ruff_id"]:
            raise Refusal("selected Ruff identity differs")
        observed_version = "unrecognized"
        observed_version = version_of(binary)
        if observed_version != version:
            raise Refusal("version differs")
    except (OSError, ValueError, KeyError, Refusal) as error:
        reason = str(error) if isinstance(error, Refusal) else type(error).__name__
        safe_version = version if VERSION.fullmatch(version) else "(missing or invalid)"
        raise Refusal(
            f"{step}: {reason}; expected path={expected!r} version={safe_version}; "
            f"observed path={observed!r} version={observed_version}"
        ) from None
    print(
        f"ruff/{step}: verified {binary} dev={state['ruff_id'][0]} "
        f"inode={state['ruff_id'][1]} version={observed_version}",
        file=sys.stderr,
    )
    print(f"ruff {observed_version}")


def handoff(root, version, proof, verifier_python):
    # Embed the packed verifier in the job's existing Bash startup mechanism.
    # No checkout, activation script or executable from an unverified directory is sourced.
    code = shlex.quote(os.environ["ORBSS_RUFF_DRIVER"])
    interpreter = shlex.quote(verifier_python)
    public = shlex.quote(str(root / "bin"))
    # Move our entry to the front on the first source, keeping all other PATH
    # components (including empty ones) in order. Re-sourcing must not mask a
    # later collision or repair PATH behind the caller's back.
    lines = [
        "",
        "# orbss/ruff isolated install",
        f"if [[ ${{ORBSS_RUFF_PROOF-}} != {shlex.quote(proof)} ]]; then",
        "  _orbss_ruff_prepend() {",
        f'    local rest="${{PATH-}}:" item value={public}',
        "    if [[ -v PATH ]]; then",
        '      while [[ -n "$rest" ]]; do',
        "        item=${rest%%:*}",
        "        rest=${rest#*:}",
        f'        [[ "$item" == {public} ]] || value+=":$item"',
        "      done",
        "    fi",
        '    export PATH="$value"',
        "  }",
        "  _orbss_ruff_prepend",
        "  unset -f _orbss_ruff_prepend",
        "fi",
    ]
    lines.extend(
        f"export {key}={shlex.quote(value)}"
        for key, value in zip(MARKS, (str(root), version, proof))
    )
    lines.extend(
        [
            "orbss_ruff_verify() {",
            (
                f'  {interpreter} -I -B -c {code} verify "$1" '
                '"$(type -t ruff || :)" "$(command -v ruff || :)"'
            ),
            "}",
            "",
        ]
    )
    return "\n".join(lines).encode()


def publish(path, block):
    # Only this final operation publishes state. Lock competing appenders and
    # truncate to the original length if a write fails before the append completes.
    flags = os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDWR | os.O_APPEND
    created = False
    try:
        fd = os.open(path, flags | os.O_CREAT | os.O_EXCL, 0o600)
        created = True
    except FileExistsError:
        fd = os.open(path, flags)
    with os.fdopen(fd, "a+b", buffering=0) as target:
        info = os.fstat(fd)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            regular_file(path, info)
            if identity(path.lstat()) != identity(info):
                raise Refusal(f"BASH_ENV was replaced: {path}")
            size = target.seek(0, os.SEEK_END)
            try:
                if target.write(block) != len(block):
                    raise Refusal("incomplete BASH_ENV append")
                os.fsync(fd)
            except BaseException:
                target.truncate(size)
                raise
        except BaseException:
            if created and identity(path.lstat()) == identity(info):
                path.unlink()
            raise


def prepare(root, index, version):
    work = root / "work"
    work.mkdir(mode=0o700)
    # Child processes have no inherited Python/pip settings, proxy credentials,
    # user config, logs or caches. ensurepip's subprocess uses this environment too.
    env = {
        "PATH": os.defpath,
        "HOME": str(work),
        "TMPDIR": str(work),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PIP_CONFIG_FILE": "/dev/null",
        "PIP_NO_INPUT": "1",
        "PIP_NO_CACHE_DIR": "1",
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
    }

    def run(stage, argv):
        result = subprocess.run(
            argv,
            cwd=work,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if result.returncode:
            raise Refusal(f"{stage}: child exited {result.returncode}")

    venv = root / "venv"
    python = str(venv / "bin/python")
    # Supplying an empty directory and a private cwd also isolates ensurepip.
    run("venv/ensurepip", [sys.executable, "-I", "-B", "-m", "venv", str(venv)])
    run(
        "venv/pip provenance",
        [
            python,
            "-I",
            "-B",
            "-c",
            (
                "import pathlib, pip, sys; p=pathlib.Path(sys.argv[1]); "
                "sys.exit(not (pathlib.Path(sys.prefix).resolve()==p and "
                "pathlib.Path(pip.__file__).resolve().is_relative_to(p)))"
            ),
            str(venv),
        ],
    )
    run(
        "wheel install",
        [
            python,
            "-I",
            "-B",
            "-m",
            "pip",
            "install",
            "--only-binary=:all:",
            "--no-deps",
            "--no-compile",
            "--index-url",
            index,
            f"ruff=={version}",
        ],
    )
    binary = venv / "bin/ruff"
    public = root / "bin"
    public.mkdir(mode=0o700)
    (public / "ruff").symlink_to(binary)
    binary_id = identity(binary.lstat())
    check_layout(root, binary_id)
    actual = version_of(binary)
    if actual != version:
        raise Refusal(f"installed version is {actual}; requested {version}: {binary}")
    data = json.dumps(
        {
            "job": os.environ["CIRCLE_WORKFLOW_JOB_ID"],
            "uid": os.getuid(),
            "root": str(root),
            "root_id": identity(root.stat()),
            "ruff_id": binary_id,
            "version": version,
            "verifier_python": sys.executable,
            "nonce": secrets.token_hex(24),
        },
        sort_keys=True,
    ).encode()
    with (root / "installation.json").open("xb") as record:
        record.write(data)
    return hashlib.sha256(data).hexdigest()


def install(kind, selected):
    version = os.environ.get("PARAM_VERSION", "")
    if not VERSION.fullmatch(version):
        raise Refusal("version must be a fixed ASCII X.Y.Z without leading zeroes")
    index = index_url()
    root = job_root()
    trusted_parents(TEMP)
    outside_checkout(root)
    path = bash_env_path(root)
    if any(key in os.environ for key in MARKS):
        if str(root) != os.environ.get("ORBSS_RUFF_ROOT"):
            raise Refusal("incomplete handoff or job directory mismatch")
        state = read_record(root)
        if state["version"] != version:
            raise Refusal(
                f"requested {version}; this job already installed {state['version']}"
            )
        if (
            handoff(
                root, version, os.environ["ORBSS_RUFF_PROOF"], state["verifier_python"]
            )
            not in path.read_bytes()
        ):
            raise Refusal(f"incomplete BASH_ENV handoff: {path}")
        verify("reinstall", kind, selected)
        return
    try:
        root.mkdir(mode=0o700)
    except FileExistsError:
        raise Refusal(
            f"existing job directory without a verified handoff: {root}"
        ) from None
    # If preparation fails, the exclusively created directory remains unpublished.
    # Do not repair/remove an existing directory or retry through another environment.
    os.umask(0o077)
    occupied = private_directory(root, mode=0o700)
    proof = prepare(root, index, version)
    if identity(private_directory(root, mode=0o700)) != identity(occupied):
        raise Refusal(f"job directory was replaced: {root}")
    publish(bash_env_path(root), handoff(root, version, proof, sys.executable))
    print(f"Installed isolated Ruff {version}: {root / 'venv/bin/ruff'}")


if __name__ == "__main__":
    try:
        if sys.argv[1] == "install":
            install(*sys.argv[2:])
        else:
            verify(*sys.argv[2:])
    except (Refusal, OSError, ValueError, KeyError) as error:
        reason = str(error) if isinstance(error, Refusal) else type(error).__name__
        version = os.environ.get("PARAM_VERSION", "")
        label = (
            f" {version}"
            if sys.argv[1] == "install" and VERSION.fullmatch(version)
            else ""
        )
        print(f"ruff/{sys.argv[1]}{label}: {reason}", file=sys.stderr)
        sys.exit(2)
