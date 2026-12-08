"""Input confinement and report handling for the packed lint job."""

import hashlib
import json
import os
import re
import stat
import sys
import tempfile
from pathlib import Path

ROOT = Path("/tmp/orbss-ruff-lint")
PART = ROOT / "current.part"
REPORT = ROOT / "ruff.json"
UPLOAD = ROOT / "upload"


def check_targets(checkout, raw):
    # Match the three IFS characters used by check.sh. Only check containment
    # here; the original value goes to the command, which builds the Ruff argv.
    words = re.findall(r"[^ \t\n]+", raw) or ["."]
    visited = set()

    def confined(path):
        resolved = path.resolve()
        if not resolved.is_relative_to(checkout):
            raise ValueError(f"target resolves outside the checkout: {path}")
        return resolved

    # Ruff can read a symlinked file while recursively scanning a directory.
    # Visit each physical directory once, including internal links and cycles.
    pending = [confined(checkout / word) for word in words]
    while pending:
        path = pending.pop()
        if path in visited or not path.is_dir():
            continue
        visited.add(path)
        with os.scandir(path) as entries:
            for entry in entries:
                if entry.is_symlink():
                    pending.append(confined(Path(entry.path)))
                elif entry.is_dir(follow_symlinks=False):
                    pending.append(Path(entry.path))


def identity(info):
    return [info.st_dev, info.st_ino]


def current_job():
    job = os.environ.get("CIRCLE_WORKFLOW_JOB_ID", "")
    if not job.strip():
        raise ValueError("missing CIRCLE_WORKFLOW_JOB_ID")
    return job


def root_identity():
    info = ROOT.lstat()
    if (
        ROOT.resolve(strict=True) != ROOT
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise ValueError(f"unsafe report directory: {ROOT}")
    return identity(info)


def read_private(path):
    # Check the open file itself. O_NONBLOCK also prevents a FIFO substitution
    # from hanging the job before the file type can be inspected.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o022
            or info.st_nlink != 1
        ):
            raise ValueError(f"unsafe report file: {path}")
        return identity(info), stream.read()


def write_record(name, data):
    with (ROOT / name).open("x", encoding="utf-8") as stream:
        json.dump(data, stream)


def read_record(name):
    return json.loads(read_private(ROOT / name)[1].decode("utf-8"))


def prepare():
    checkout = Path.cwd()
    if os.environ.get("RUFF_OUTPUT_FILE"):
        raise ValueError("RUFF_OUTPUT_FILE would redirect the lint output")
    check_targets(checkout, os.environ["LINT_TARGETS"])
    config = os.environ["LINT_CONFIG_FILE"]
    if config:
        path = Path(config)
        if not path.is_file() or not os.access(path, os.R_OK):
            raise ValueError(f"unreadable configuration file: {path}")
        if path.resolve().is_relative_to(ROOT):
            raise ValueError("configuration file is inside the report directory")
    if os.environ["LINT_SAVE_JSON"].lower() not in ("true", "1"):
        return
    working = Path(os.environ.get("CIRCLE_WORKING_DIRECTORY") or checkout)
    for tree in (checkout, working.expanduser().resolve()):
        if ROOT.is_relative_to(tree) or tree.is_relative_to(ROOT):
            raise ValueError("report directory overlaps the checkout")
    parent = ROOT.parent.lstat()
    if (
        ROOT.parent.resolve(strict=True) != ROOT.parent
        or not stat.S_ISDIR(parent.st_mode)
        or parent.st_uid not in (0, os.getuid())
        or (parent.st_mode & 0o022 and not parent.st_mode & stat.S_ISVTX)
    ):
        raise ValueError(f"unsafe parent: {ROOT.parent}")
    job = current_job()
    ROOT.mkdir(mode=0o700)  # Never reuse or clean up an existing path.
    owner = {"job": job, "directory": root_identity()}
    with PART.open("xb") as stream:
        owner["part"] = identity(os.fstat(stream.fileno()))
    write_record("owner.json", owner)
    print(f"Prepared new report directory {ROOT} for job {owner['job']}")


def verify_slot(owner):
    file_id, data = read_private(PART)
    if file_id != owner["part"] or data:
        raise ValueError("the reserved output file was replaced or is no longer empty")


def reject_constant(value):
    raise ValueError(f"invalid JSON constant: {value}")


def fingerprint(file_id, data):
    return {
        "file": file_id,
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def seal(owner):
    file_id, data = read_private(PART)
    if file_id != owner["part"]:
        raise ValueError("report file identity changed before validation")
    rows = json.loads(data.decode("utf-8"), parse_constant=reject_constant)
    if not isinstance(rows, list) or not all(
        isinstance(item, dict)
        and "code" in item
        and isinstance(item.get("filename"), str)
        and isinstance(item.get("message"), str)
        for item in rows
    ):
        raise ValueError("expected a JSON array of Ruff diagnostics")
    proof = fingerprint(file_id, data)
    os.link(PART, REPORT, follow_symlinks=False)  # Fail if the name exists.
    PART.unlink()
    write_record("proof.json", proof)
    print(
        f"Verified {len(rows)} diagnostics in {REPORT} for job {owner['job']}: "
        f"{proof['bytes']} bytes, sha256={proof['sha256']}"
    )


def stage(owner):
    # This directory did not exist when the job reserved ROOT. Preserve an
    # unexpected entry without letting the native store step follow it.
    if os.path.lexists(UPLOAD):
        quarantine = Path(tempfile.mkdtemp(dir=ROOT, prefix="unexpected-"))
        UPLOAD.rename(quarantine / "upload")
        raise ValueError("unexpected upload path; no report staged")
    proof = read_record("proof.json")
    file_id, data = read_private(REPORT)
    observed = fingerprint(file_id, data)
    if observed != proof:
        raise ValueError(
            f"sealed report changed: expected {proof}, observed {observed}"
        )
    # Populate a separate inode before exposing the single upload path.
    # Mutating the original after this point cannot change the staged bytes.
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="staging-") as temp:
        temp_file = Path(temp) / "ruff.json"
        temp_file.write_bytes(data)
        UPLOAD.mkdir(mode=0o700)
        os.link(temp_file, UPLOAD / "ruff.json")
    print(
        f"Ready for transfer: ruff/ruff.json for job {owner['job']}, "
        f"{proof['bytes']} bytes, sha256={proof['sha256']}"
    )


def main():
    phase = sys.argv[1]
    os.umask(0o077)
    try:
        if phase == "prepare":
            prepare()
        else:
            current = root_identity()
            owner = read_record("owner.json")
            if owner["directory"] != current or owner["job"] != current_job():
                raise ValueError("report directory belongs to another job or inode")
            {"verify-slot": verify_slot, "seal": seal, "stage": stage}[phase](owner)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as error:
        print(f"ruff/lint {phase}: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
