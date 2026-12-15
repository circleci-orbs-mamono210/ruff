"""D8 checks for packed-command-tests. This module has no publish operation."""

import os
import re
import subprocess
from pathlib import Path

import observations
import policy
import provenance as ci
import refs
from observations import encode
from provenance import digest, require

ROOT = Path("/tmp/d8")
INPUT = Path("/tmp/packed-orb.yml")
OUTPUT = ROOT / "verdict"
MARKER = "Ruff-Main-Receipt"
MAIN_REF = "verify/d8-main/"
TAG_REF = "verify/d8-tag/"
RECEIPT = "d8/main.json"
FILES = {
    kind: [f"d8/{kind}/orb.yml", f"d8/{kind}/source.json"]
    for kind in ("pack", "inline", "test")
}


def mode(branch, tag, sha):
    require(bool(branch) != bool(tag), "ambiguous ref")
    if tag:
        require(tag == policy.TAG, "unexpected release tag")
        return "tag"
    if branch == "main":
        return "main"
    if branch == MAIN_REF + sha:
        return "rehearsal-main"
    if branch.startswith(TAG_REF):
        return "rehearsal-tag"
    require(
        not branch.startswith(("verify/d8", "ci-evidence/", "verify/ruff-110/")),
        "invalid or misplaced verification ref",
    )
    return "branch"


def annotation(message):
    require(
        message.isprintable()
        or all(line.isprintable() for line in message.split("\n")),
        "invalid annotation characters",
    )
    lines = [line for line in message.split("\n") if MARKER.lower() in line.lower()]
    require(len(lines) == 1, "missing or repeated receipt line")
    match = re.fullmatch(
        rf"{MARKER}: ([a-f0-9-]{{36}}) ([1-9][0-9]{{0,14}}) ([a-f0-9]{{64}})", lines[0]
    )
    require(match, "malformed receipt line")
    return ci.identifier(match[1]), int(match[2]), match[3]


def pointer(main, raw):
    return f"{main['pipeline']} {main['sources']['test']['number']} {digest(raw)['sha256']}"


def evidence(sha, packed, expected=None):
    with refs.evidence(sha, expected=expected) as (commit, read_file):
        proof = observations.verify(read_file, sha, digest(packed))
    observed, raw = ci.verify(
        proof["pipeline"], sha, branch=f"verify/ruff-110/{sha}", observation=True
    )
    src = observed["sources"]
    require(
        raw == packed
        and observed["pack"] == digest(packed)
        and observed["pipeline_number"] == proof["number"]
        and observed["setup"] == proof["setup"]
        and observed["workflow"] == proof["workflow"]
        and proof["pack_jobs"]
        == [src["setup_pack"]["job"], src["continuation_pack"]["job"]]
        and proof["injection_job"] == src["inline"]["job"]
        and [r["job"] for r in proof["cases"] if r["name"] == ci.OBSERVED]
        == [src["test"]["job"]],
        "observation and candidate do not share the verified source",
    )
    return {"commit": commit, "observations": proof, "inputs": observed}


def main_record(main, proof, rehearsal):
    """Deterministic. This does not predict the status of the running workflow."""
    return {
        "schema": 1,
        "rehearsal": rehearsal,
        "planned_tag": policy.TAG,
        "target": policy.ORB + "@" + policy.TAG[1:],
        "artifacts": FILES,
        "required": sorted(policy.REQUIRED),
        "main": main,
        "evidence": proof,
    }


def check_receipt(raw, checksum, main, rehearsal):
    require(digest(raw)["sha256"] == checksum, "main.json digest mismatch")
    record = ci.loads(raw)
    require(
        raw == encode(main_record(main, record["evidence"], rehearsal)),
        "main.json differs from the pinned run or planned release",
    )
    commit = record["evidence"]["commit"]
    require(re.fullmatch("[a-f0-9]{40}", commit), "missing or malformed E")
    return commit


def across(main, original, current, packed):
    require(
        main["pipeline"] != current["pipeline"]
        and main["project"] == current["project"] == ci.PROJECT
        and main["revision"] == current["revision"]
        and main["pipeline_number"] < current["pipeline_number"],
        "invalid main and tag attribution",
    )
    require(
        original
        and original == packed
        and main["pack"] == digest(original) == current["pack"] == digest(packed),
        "main test and tag publication inputs differ",
    )


def controls(main, original, current, packed, raw, proof, message):
    """Use copies of the fetched inputs. Never modify a workspace or remote ref."""
    stopped = []

    def reject(label, function, *args):
        try:
            function(*args)
        except ValueError:
            stopped.append(label)
        else:
            raise ValueError("unexpected pass: " + label)

    def change(data):
        return bytes([data[0] ^ 1]) + data[1:]

    for label, run, data in (("main", main, original), ("tag", current, packed)):
        sources = run["sources"]
        inputs = dict.fromkeys(sources, data)
        ci.compare(sources, inputs)
        # Both pairs are internally consistent. Only the cross-workflow
        # comparison can detect this one-byte change in the second pack.
        different = change(data)
        amended, files = sources.copy(), inputs.copy()
        for item in ("continuation_pack", "test"):
            amended[item] = {**sources[item], **digest(different)}
            files[item] = different
        reject(f"{label}/byte", ci.compare, amended, files)
        reject(f"{label}/empty", ci.compare, sources, dict(inputs, inline=b""))
        for key, value in (("number", 0), ("sha256", ""), ("revision", "unknown")):
            changed = dict(sources, test={**sources["test"], key: value})
            reject(f"{label}/{key}", ci.compare, changed, inputs)

    other = change(packed)
    reject(
        "cross/byte", across, main, original, dict(current, pack=digest(other)), other
    )
    for key, value in (
        ("pack", {}),
        ("project", ""),
        ("revision", "unknown"),
        ("pipeline", main["pipeline"]),
    ):
        reject(f"cross/{key}", across, main, original, {**current, key: value}, packed)
    reject("annotation/missing", annotation, "D8")
    reject("annotation/duplicate", annotation, message + "\n" + message)
    checksum = digest(raw)["sha256"]
    reject("receipt/byte", check_receipt, change(raw), checksum, main, True)
    reject("receipt/production", check_receipt, raw, checksum, main, False)
    wrong = encode(main_record(main, dict(proof, commit=""), True))
    reject("receipt/E", check_receipt, wrong, digest(wrong)["sha256"], main, True)
    return stopped


def tag_record(current, packed, rehearsal):
    sha = current["revision"]
    if rehearsal:
        parts = current["branch"].removeprefix(TAG_REF).split("/")
        require(len(parts) == 3, "invalid rehearsal pointer")
        oid, message = refs.rehearsal_tag(sha, f"{MARKER}: {' '.join(parts)}\n")
    else:
        oid, message = refs.tag(sha)
    pipeline, number, checksum = annotation(message)
    require(pipeline != current["pipeline"], "self-referential receipt")
    main, original = ci.verify(
        pipeline,
        sha,
        branch=MAIN_REF + sha if rehearsal else "main",
        job_number=number,
        required=policy.REQUIRED,
    )
    raw = ci.artifact(number, RECEIPT, job_id=main["sources"]["test"]["job"])
    expected = check_receipt(raw, checksum, main, rehearsal)
    across(main, original, current, packed)
    proof = evidence(sha, packed, expected)
    record = main_record(main, proof, rehearsal)
    require(raw == encode(record), "observation evidence changed since main")
    result = {
        **record,
        "tag_object": oid,
        "receipt": {"path": RECEIPT, "node": 0, **digest(raw)},
        "tag": current,
        "main_jobs_successful": True,
        "main_test_equals_tag_publish_input": True,
        "publication_input": "dist/orb_source.tar.gz -> dist/orb.yml",
    }
    if rehearsal:
        result["rejected_controls"] = controls(
            main, original, current, packed, raw, proof, message
        )
    return result


def run(env, report):
    policy.check(*policy.configs())
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    require(sha == env["CIRCLE_SHA1"], "wrong checkout")
    branch, tag = env.get("CIRCLE_BRANCH", ""), env.get("CIRCLE_TAG", "")
    kind = mode(branch, tag, sha)
    pipeline = ci.identifier(env["D8_PIPELINE_ID"])
    report.update(mode=kind, revision=sha, pipeline=pipeline, stage="pipeline")
    current, packed = ci.verify(
        pipeline,
        sha,
        branch=branch,
        tag=tag,
        local=ROOT / "test",
        job_number=int(env["CIRCLE_BUILD_NUM"]),
        required=policy.REQUIRED,
    )
    require(
        str(current["pipeline_number"]) == env["D8_PIPELINE_NUMBER"]
        and current["workflow"] == env["CIRCLE_WORKFLOW_ID"]
        and current["sources"]["test"]["job"] == env["CIRCLE_WORKFLOW_JOB_ID"]
        and INPUT.is_file()
        and not INPUT.is_symlink()
        and INPUT.read_bytes() == packed,
        "incorrect pipeline, test job or actual test input",
    )
    report["inputs"] = current
    if kind == "branch":
        report["scope"] = "within-pipeline only"
        return
    report["stage"] = kind
    if kind in ("main", "rehearsal-main"):
        proof = evidence(sha, packed)
        raw = encode(main_record(current, proof, kind == "rehearsal-main"))
        (OUTPUT / "main.json").write_bytes(raw)
        target = pointer(current, raw)
        if kind == "main":
            print(f"{MARKER}: {target}")
        else:
            print("Next rehearsal branch: " + TAG_REF + target.replace(" ", "/"))
    else:
        result = tag_record(current, packed, kind == "rehearsal-tag")
        (OUTPUT / "tag.json").write_bytes(encode(result))
        proof = result["evidence"]
        if "rejected_controls" in result:
            print("D8 rejected controls:", ", ".join(result["rejected_controls"]))
    report["evidence_commit"] = proof["commit"]


def main():
    OUTPUT.mkdir(exist_ok=False)
    report = {"stage": "configuration", "success": False}
    try:
        run(os.environ, report)
    except (
        OSError,
        ValueError,
        TypeError,
        LookupError,
        subprocess.SubprocessError,
    ) as exc:
        # Avoid printing request URLs, untrusted JSON, Git diagnostics or CI environment.
        description = type(exc).__name__
        if type(exc) is ValueError and re.fullmatch(
            r"[A-Za-z0-9 ./_():,-]{1,180}", str(exc)
        ):
            description = str(exc)
        report["error"] = description
        print(f"D8 stopped at {report['stage']}: {description}")
        return 1
    else:
        report.update(stage="verified", success=True)
        print(f"D8 {report['mode']} verified", report["inputs"]["pack"])
        return 0
    finally:
        (OUTPUT / "verdict.json").write_bytes(encode(report))


if __name__ == "__main__":
    raise SystemExit(main())
