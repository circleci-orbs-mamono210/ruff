"""Verify the actual four Orb inputs against CircleCI's public job graph."""

import hashlib
import json
import re
import time
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
from uuid import UUID

API = "https://circleci.com/api/v2"
PROJECT = "gh/circleci-orbs-mamono210/ruff"
PACK = "orb-tools/pack"
INLINE = "orb-tools/continue"
TEST = "packed-command-tests"
OBSERVED = "h2-0.16.2-lint-clean"
PUBLISH = "orb-tools/publish"
SETUP = {PACK, INLINE, "orb-tools/lint", "orb-tools/review", "shellcheck/check"}
ORB_LINT = "orb-lint"
OBSERVATIONS = {"command-observation", "lint-observation", "format-observation"}
DELAYS = (0, 2, 4, 8)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def loads(raw):
    """Do not let duplicate JSON keys replace IDs, checks or measurements."""

    def distinct(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs), "duplicate JSON field")
        return result

    def invalid(_):
        raise ValueError("non-finite JSON constant")

    return json.loads(
        raw.decode("utf-8") if isinstance(raw, bytes) else raw,
        object_pairs_hook=distinct,
        parse_constant=invalid,
    )


def read(url, *, pages=False):
    """GET only. Never report a temporary URL, including on download errors."""
    parts = urlsplit(url)
    require(
        parts.scheme == "https"
        and parts.netloc in {"circleci.com", "output.circle-artifacts.com"},
        "unexpected CircleCI host",
    )
    if pages:
        rows, tokens, page = [], set(), url
        while True:
            data = loads(read(page))
            require(type(data["items"]) is list, "invalid CircleCI list")
            rows.extend(data["items"])
            token = data.get("next_page_token")
            if token is None:
                return rows
            require(
                isinstance(token, str) and token and token not in tokens,
                "invalid or repeated CircleCI page token",
            )
            tokens.add(token)
            page = url + "?" + urlencode({"page-token": token})
    request = Request(
        url, headers={"Cache-Control": "no-cache", "User-Agent": "Ruff-Orb-D8"}
    )
    for delay in DELAYS:
        if delay:
            time.sleep(delay)
        try:
            with urlopen(request, timeout=30) as response:
                require(
                    response.status == 200 and urlsplit(response.url).scheme == "https",
                    "incomplete or insecure CircleCI response",
                )
                return response.read()
        except HTTPError as error:
            if error.code not in (404, 408, 429, 500, 502, 503, 504):
                raise ValueError(f"CircleCI HTTP {error.code}") from None
        except (OSError, HTTPException):
            pass
    raise ValueError("CircleCI data unavailable for the specified ID")


def positive(number):
    return type(number) is int and number > 0


def identifier(value):
    require(
        isinstance(value, str) and str(UUID(value)) == value, "invalid CircleCI UUID"
    )
    return value


def artifact(job_number, path, *, job_id=None):
    """Only fetch the selected node of this exact build, using the API URL."""
    require(positive(job_number), "invalid artifact job number")
    label = f"job {job_number} {path}"
    for delay in DELAYS:
        if delay:
            time.sleep(delay)
        rows = read(f"{API}/project/{PROJECT}/{job_number}/artifacts", pages=True)
        matches = [r for r in rows if r["path"] == path]
        if matches:
            break
    require(len(matches) == 1, f"{label}: missing or duplicate artifact")
    item = matches[0]
    require(
        type(item["node_index"]) is int and item["node_index"] == 0,
        f"{label}: expected node 0",
    )
    url = item["url"]
    parts = urlsplit(url)
    require(
        parts.scheme == "https" and parts.netloc == "output.circle-artifacts.com",
        f"{label}: unexpected artifact host",
    )
    if job_id is not None:
        require(
            parts.path == f"/output/job/{identifier(job_id)}/artifacts/0/{path}",
            f"{label}: mismatched job UUID, node or path",
        )
    try:
        return read(url)
    except ValueError:
        raise ValueError(f"{label}: artifact unavailable") from None


def indexed(rows):
    by_name = {row["name"]: row for row in rows}
    require(
        len(by_name) == len({identifier(r["id"]) for r in rows}) == len(rows),
        "duplicate CircleCI name or UUID, ambiguous attempt",
    )
    require(all(r["project_slug"] == PROJECT for r in rows), "wrong CircleCI project")
    return by_name


def workflows(meta, observing, running):
    endpoint = f"{API}/pipeline/{meta['pipeline']}/workflow"
    expected = {"lint-pack"} | (OBSERVATIONS if observing else {"test-deploy"})
    pinned = None
    for delay in DELAYS:
        if delay:
            time.sleep(delay)
        rows = indexed(read(endpoint, pages=True))
        ids = {name: row["id"] for name, row in rows.items()}
        require(
            pinned is None or ids == pinned, "workflow changed while waiting for setup"
        )
        pinned = ids
        require(rows.keys() == expected, "unexpected workflow set")
        for w in rows.values():
            require(
                w["pipeline_id"] == meta["pipeline"]
                and positive(w["pipeline_number"])
                and w["pipeline_number"] == meta["pipeline_number"],
                "mixed CircleCI pipelines",
            )
        setup = rows["lint-pack"]
        require(setup.get("tag") == "setup", "missing setup marker")
        first = read(f"{API}/workflow/{setup['id']}/job", pages=True)
        # Wait only for the original jobs (or the tag workflow) to finish.
        if setup["status"] != "running" or (
            not meta["tag"]
            and all(j["status"] == "success" for j in first if j["name"] in SETUP)
        ):
            break
    checked = check_setup(setup, first, tag=meta["tag"])
    status = "failed" if observing else "running" if running else "success"
    for name in expected - {"lint-pack"}:
        require(
            not rows[name].get("tag") and rows[name]["status"] == status,
            f"{name}: expected workflow status {status}",
        )
    workflow = rows["command-observation" if observing else "test-deploy"]["id"]
    return setup["id"], workflow, checked


def successful_dependencies(job, required):
    ids = [j["id"] for j in required]
    require(
        sorted(job["dependencies"]) == sorted(ids)
        and job["requires"] == {key: ["success"] for key in ids},
        f"{job['name']}: incorrect dependencies",
    )


def check_setup(flow, rows, *, tag=""):
    """Validate every setup edge. Only the original five gate the release."""
    first = indexed(rows)
    expected = SETUP if tag else SETUP | {ORB_LINT}
    require(
        flow["name"] == "lint-pack"
        and flow["project_slug"] == PROJECT
        and flow.get("tag") == "setup"
        and first.keys() == expected
        and all(first[name]["status"] == "success" for name in SETUP),
        "unexpected, missing or unsuccessful required setup job",
    )
    numbers = [j.get("job_number") for j in rows]
    require(
        all(map(positive, numbers)) and len(set(numbers)) == len(rows),
        "ambiguous setup job numbers",
    )
    for name in expected - {INLINE}:
        job = first[name]
        require(
            job["dependencies"] == [] and job.get("requires", {}) == {},
            f"{name}: unexpected setup dependency",
        )
    successful_dependencies(first[INLINE], [first[n] for n in SETUP - {INLINE}])
    if tag:
        require(flow["status"] == "success", "tag setup did not succeed")
    else:
        # Workflows and jobs come from separate snapshots. A running
        # workflow's independent job may have finished between reads.
        status = first[ORB_LINT]["status"]
        require(
            status in {"success", "failed", "running"}
            and flow["status"] in {"running", status},
            "setup status unexplained by orb-lint",
        )
    return first


def jobs(meta, first, workflow, observing, running, required, number):
    second = indexed(read(f"{API}/workflow/{workflow}/job", pages=True))
    publish = second.pop(PUBLISH, None)
    if publish is not None:
        require(
            meta["tag"] and running and publish["status"] == "blocked",
            "unexpected or unblocked publication",
        )
        successful_dependencies(publish, second.values())
    if required:
        require(second.keys() == set(required), "wrong required job set")
    if not observing and not running:
        require(
            required and all(j["status"] == "success" for j in second.values()),
            "unverified or unsuccessful required main jobs",
        )
    all_jobs = [*first.values(), *second.values()]
    require(len({j["id"] for j in all_jobs}) == len(all_jobs), "mixed job UUIDs")
    numbers = [j.get("job_number") for j in all_jobs if j.get("job_number") is not None]
    require(
        all(map(positive, numbers))
        and len(set(numbers)) == len(numbers)
        and (running or len(numbers) == len(all_jobs)),
        "ambiguous job numbers",
    )
    test = second[OBSERVED if observing else TEST]
    if number is not None or (not running and not observing):
        require(
            positive(number) and test["job_number"] == number, "wrong test job number"
        )
    require(
        second[PACK]["status"] == "success"
        and test["status"] == ("running" if running else "success"),
        "unexpected pack or test status",
    )
    dependencies = [second[PACK]]
    if not observing:
        dependencies.append(second["lint-explicit-config"])
        require(dependencies[-1]["status"] == "success", "lint dependency failed")
    successful_dependencies(test, dependencies)
    return first[PACK], first[INLINE], second[PACK], test


def digest(raw):
    return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def source(meta, workflow_name, workflow, job, kind, local=None):
    number = job["job_number"]
    require(positive(number), f"{kind}: missing job number")

    def fetch(name):
        if local is not None:
            path = Path(local) / name
            require(path.is_file() and not path.is_symlink(), f"invalid test {name}")
            return path.read_bytes()
        return artifact(number, f"d8/{kind}/{name}", job_id=job["id"])

    record = loads(fetch("source.json"))
    identity = {
        **meta,
        "workflow_name": workflow_name,
        "workflow": workflow,
        "name": job["name"],
        "job": job["id"],
        "number": number,
    }
    require(
        isinstance(record, dict)
        and record.keys()
        == identity.keys() | {"node", "kind", "input", "use", "bytes", "sha256"},
        f"job {number}: missing or unexpected {kind} source fields",
    )
    for key, value in identity.items():
        require(
            type(record.get(key)) is type(value) and record[key] == value,
            f"job {number}: wrong {kind} source {key}",
        )
    return record, fetch("orb.yml")


def compare(sources, data):
    """Check each measurement afresh before comparing inputs, including in controls."""
    uses = {
        "pack": "dist/orb_source.tar.gz",
        "inline": "dist/orb.yml",
        "test": "/tmp/packed-orb.yml",
    }
    slots = {
        "setup_pack": ("pack", PACK),
        "inline": ("inline", INLINE),
        "continuation_pack": ("pack", PACK),
        "test": ("test", TEST),
    }
    require(
        sources.keys() == data.keys() == slots.keys(), "missing or unexpected D8 input"
    )
    setup, continuation = sources["setup_pack"], sources["continuation_pack"]
    observing = continuation["workflow_name"] == "command-observation"
    continuation_name = "command-observation" if observing else "test-deploy"
    if observing:
        slots["test"] = ("test", OBSERVED)
    require(
        setup["workflow"] != continuation["workflow"]
        and len({identifier(r["job"]) for r in sources.values()}) == len(slots)
        and len({r["number"] for r in sources.values()}) == len(slots),
        "ambiguous D8 job or workflow",
    )
    for key, (kind, name) in slots.items():
        r, raw = sources[key], data[key]
        first = key in {"setup_pack", "inline"}
        flow = "lint-pack" if first else continuation_name
        anchor = setup if first else continuation
        require(
            r["project"] == PROJECT
            and positive(r["number"])
            and r["name"] == name
            and r["kind"] == kind
            and r["use"] == uses[kind]
            and r["input"]
            in ("dist/orb_source.tar.gz!./orb.yml", "dist/orb_source.tar.gz!orb.yml")
            and type(r["node"]) is int
            and r["node"] == 0
            and identifier(r["workflow"]) == anchor["workflow"]
            and r["workflow_name"] == flow
            and identifier(r["pipeline"]) == setup["pipeline"]
            and positive(r["pipeline_number"])
            and re.fullmatch("[0-9a-f]{40}", r["revision"])
            and all(
                r[k] == setup[k]
                for k in ("pipeline_number", "revision", "branch", "tag")
            ),
            f"invalid {key} source identity",
        )
        require(
            isinstance(raw, bytes)
            and positive(r.get("bytes"))
            and r["bytes"] == len(raw)
            and r.get("sha256") == hashlib.sha256(raw).hexdigest(),
            f"job {r['number']}: wrong or missing {kind} bytes or sha256",
        )
    comparisons = {}
    for left, right in (
        ("setup_pack", "inline"),
        ("continuation_pack", "test"),
        ("setup_pack", "continuation_pack"),
    ):
        if right in {"inline", "test"}:
            require(
                sources[left]["input"] == sources[right]["input"],
                f"{right} used a different archive member",
            )
        require(
            digest(data[left]) == digest(data[right]) and data[left] == data[right],
            f"job {sources[left]['number']} {left} differs from job {sources[right]['number']} {right}",
        )
        comparisons[f"{left}_vs_{right}"] = True
    return comparisons


def verify(
    pipeline,
    revision,
    *,
    branch="",
    tag="",
    local=None,
    job_number=None,
    observation=False,
    required=(),
):
    """Reconstruct the same receipt during a job and after it has completed."""
    pipeline = identifier(str(pipeline))
    running = local is not None
    require(
        isinstance(branch, str)
        and isinstance(tag, str)
        and bool(branch) != bool(tag)
        and re.fullmatch("[a-f0-9]{40}", revision),
        "invalid candidate or ref",
    )
    if observation:
        require(
            not running and branch == f"verify/ruff-110/{revision}",
            "wrong observation ref",
        )
    info = loads(read(f"{API}/pipeline/{pipeline}"))
    vcs = info["vcs"]
    require(
        info["project_slug"] == PROJECT
        and info["id"] == pipeline
        and positive(info["number"])
        and vcs["revision"] == revision
        and ("" if vcs.get("branch") is None else vcs["branch"]) == branch
        and ("" if vcs.get("tag") is None else vcs["tag"]) == tag,
        "wrong pipeline, ref or revision",
    )
    meta = {
        "project": PROJECT,
        "pipeline": pipeline,
        "pipeline_number": info["number"],
        "revision": revision,
        "branch": branch,
        "tag": tag,
    }
    setup, workflow, checked = workflows(meta, observation, running)
    first, inline, second, test = jobs(
        meta, checked, workflow, observation, running, required, job_number
    )
    name = "command-observation" if observation else "test-deploy"
    sources, data = {}, {}
    for key, group, wid, job, kind in (
        ("setup_pack", "lint-pack", setup, first, "pack"),
        ("inline", "lint-pack", setup, inline, "inline"),
        ("continuation_pack", name, workflow, second, "pack"),
        ("test", name, workflow, test, "test"),
    ):
        sources[key], data[key] = source(
            meta, group, wid, job, kind, local if kind == "test" else None
        )
    comparisons = compare(sources, data)
    return dict(
        meta,
        setup=setup,
        workflow=workflow,
        sources=sources,
        pack=digest(data["test"]),
        comparisons=comparisons,
    ), data["test"]
