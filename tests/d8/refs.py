"""Read a single public evidence ref or release tag. Never check out either."""

import argparse
import json
import os
import re
import subprocess
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from observations import FILES, RECEIPT

ORIGIN = "https://github.com/circleci-orbs-mamono210/ruff.git"
PROTOCOL = "https"
RELEASE = "v1.1.0"
LIMIT = 16 * 1024 * 1024


def _oid(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{40}", value):
        raise ValueError("expected a full Git object ID")
    return value


def _branch(sha):
    return "refs/heads/ci-evidence/ruff-110/" + _oid(sha)


def _confirmation(sha):
    # An operator declaration. Access restrictions must be verified separately.
    return f"Observe {_oid(sha)}\n\nTrusted-writers-checked: {_branch(sha)}\n"


def _git(repo, *args, data=b""):
    # No inherited credentials, alternate object stores, config rewrites or hooks.
    env = {
        "PATH": os.environ["PATH"],
        "HOME": os.path.abspath(repo),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_ALLOW_PROTOCOL": PROTOCOL,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_NO_REPLACE_OBJECTS": "1",
    }
    try:
        return subprocess.run(
            [
                "git",
                "-c",
                "credential.helper=",
                "-c",
                "http.followRedirects=false",
                "-c",
                "core.hooksPath=" + os.devnull,
                "-c",
                "fetch.fsckObjects=true",
                "-c",
                "user.name=Ruff evidence",
                "-c",
                "user.email=evidence@example.invalid",
                *args,
            ],
            cwd=repo,
            env=env,
            input=data,
            capture_output=True,
            check=True,
            timeout=90,
        ).stdout
    except (subprocess.SubprocessError, OSError) as error:
        raise ValueError(f"git {args[0]} failed") from error


@contextmanager
def _bare():
    with TemporaryDirectory() as work:
        _git(work, "init", "--quiet", "--bare", "--template=")
        yield work


def _fetch(repo, ref, kind):
    # Git resolves the remote ref in this one fetch. Subsequent reads use OIDs.
    dest = "refs/d8/snapshot"
    _git(
        repo,
        "fetch",
        "--quiet",
        "--depth=1",
        "--no-tags",
        "--no-recurse-submodules",
        ORIGIN,
        f"{ref}:{dest}",
    )
    oid = _oid(_git(repo, "rev-parse", "--verify", dest).decode().strip())
    if _git(repo, "cat-file", "-t", oid).strip() != kind:
        raise ValueError(f"wrong Git object type for {ref}")
    return oid


def _blobs(repo, commit):
    root = _git(repo, "ls-tree", "-z", commit)
    match = re.fullmatch(rb"040000 tree ([0-9a-f]{40})\tobservation\x00", root)
    if not match:
        raise ValueError("expected a data-only observation tree")
    entries = _git(repo, "ls-tree", "-zl", match[1].decode())
    blobs = {}
    total = 0
    for entry in entries.removesuffix(b"\0").split(b"\0"):
        meta, name = entry.split(b"\t", 1)
        mode, kind, oid, size = meta.split()
        path = "observation/" + name.decode("ascii")
        total += int(size)
        if mode != b"100644" or kind != b"blob" or path in blobs or total > LIMIT:
            raise ValueError("invalid evidence entry or size")
        blobs[path] = _oid(oid.decode())
    if blobs.keys() != FILES:
        raise ValueError("missing or unexpected observation files")
    return blobs


@contextmanager
def evidence(sha, expected=None):
    """Pin E once, including equality with the approved main receipt on tags."""
    with _bare() as repo:
        commit = _fetch(repo, _branch(sha), b"commit")
        if expected is not None and commit != _oid(expected):
            raise ValueError("evidence ref no longer points to the approved E")
        blobs = _blobs(repo, commit)
        header, message = _git(repo, "cat-file", "commit", commit).split(b"\n\n", 1)
        if b"\nparent " in header or message != _confirmation(sha).encode():
            raise ValueError(
                "missing writer confirmation or unexpected evidence parent"
            )

        def read_file(path):
            if path not in blobs:
                raise ValueError("unknown evidence path")
            return _git(repo, "cat-file", "blob", blobs[path])

        yield commit, read_file


def _annotation(repo, oid, name, sha):
    if int(_git(repo, "cat-file", "-s", oid)) > 65536:
        raise ValueError("oversized tag")
    tag = _git(repo, "cat-file", "tag", oid).decode("utf-8")
    header, message = tag.split("\n\n", 1)
    expected = f"object {_oid(sha)}\ntype commit\ntag {name}\n"
    if not header.startswith(expected) or not re.fullmatch(
        r"tagger [^\r\n\x00]+ <[^>\r\n\x00]*> [0-9]+ [+-][0-9]{4}",
        header[len(expected) :],
    ):
        raise ValueError("wrong tag name, tagger or direct target")
    return oid, message


def tag(sha):
    with _bare() as repo:
        oid = _fetch(repo, "refs/tags/" + RELEASE, b"tag")
        if _git(repo, "cat-file", "-t", _oid(sha)) != b"commit\n":
            raise ValueError("expected a commit")
        return _annotation(repo, oid, RELEASE, sha)


def rehearsal_tag(sha, message):
    """Use the same object reader, without creating a tag ref or contacting GitHub."""
    name = "d8-rehearsal"
    raw = (
        f"object {_oid(sha)}\ntype commit\ntag {name}\n"
        f"tagger D8 <d8@example.invalid> 1700000000 +0000\n\n{message}"
    )
    with _bare() as repo:
        oid = _git(repo, "hash-object", "-w", "-t", "tag", "--stdin", data=raw.encode())
        return _annotation(repo, _oid(oid.decode().strip()), name, sha)


def _build(repo, output):
    """Create an orphan commit from the collector's exact output. No index or ref writes."""
    directory = output / "observation"
    if (
        output.is_symlink()
        or directory.is_symlink()
        or set(output.iterdir()) != {directory}
    ):
        raise ValueError("expected only observation/ in the output directory")
    expected = FILES
    if {p.relative_to(output).as_posix() for p in directory.iterdir()} != expected:
        raise ValueError("missing or unexpected observation files")
    files = {}
    size = 0
    for path in sorted(expected):
        source = output / path
        if source.is_symlink() or not source.is_file():
            raise ValueError("expected regular evidence files")
        size += source.stat().st_size
        if size > LIMIT:
            raise ValueError("oversized evidence")
        files[path] = source.read_bytes()
    receipt = json.loads(files[RECEIPT])
    sha = _oid(receipt["revision"])
    if sha != _git(repo, "rev-parse", "--verify", "HEAD^{commit}").decode().strip():
        raise ValueError("check out the observed candidate before creating E")

    tree = bytearray()
    for path, content in files.items():
        oid = _git(repo, "hash-object", "-w", "--stdin", data=content).strip()
        tree += b"100644 blob " + oid + b"\t" + Path(path).name.encode() + b"\n"
    subtree = _git(repo, "mktree", data=bytes(tree)).strip()
    root = _git(repo, "mktree", data=b"040000 tree " + subtree + b"\tobservation\n")
    oid = _git(
        repo, "commit-tree", root.decode().strip(), data=_confirmation(sha).encode()
    )
    return sha, _oid(oid.decode().strip())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=_build.__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--trusted-writers-checked",
        action="store_true",
        required=True,
        help="Confirm that only trusted operators can write the evidence ref on the Git server and GitHub.",
    )
    try:
        sha, commit = _build(Path.cwd(), parser.parse_args().output)
    except (KeyError, OSError, ValueError, TypeError) as exc:
        parser.error(str(exc))
    print(f"S={sha}\nE={commit}\ngit push origin {commit}:{_branch(sha)}")
