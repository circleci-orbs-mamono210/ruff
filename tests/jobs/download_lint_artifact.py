"""Verify the native artifact from this workflow's successful reusable lint job."""

import hashlib
import json
import os
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, urlopen

API = "https://circleci.com/api/v2"
JOB = "lint-explicit-config"
ARTIFACT = "ruff/ruff.json"


class NotVisibleYet(Exception):
    """A successful job or its artifact can take a moment to appear in the API."""


def open_url(url):
    request = Request(
        url,
        headers={"User-Agent": "Ruff-Orb-CI-verification", "Cache-Control": "no-cache"},
    )
    return urlopen(request, timeout=30)


def items(url):
    page = url
    while page:
        with open_url(page) as response:
            data = json.load(response)
        yield from data["items"]
        token = data.get("next_page_token")
        page = f"{url}?{urlencode({'page-token': token})}" if token else None


def check(workflow, project):
    jobs = [j for j in items(f"{API}/workflow/{workflow}/job") if j["name"] == JOB]
    if not jobs:
        raise NotVisibleYet(f"{JOB} is missing from workflow {workflow}")
    if len(jobs) != 1 or jobs[0]["status"] != "success":
        raise ValueError(f"expected one successful {JOB} in workflow {workflow}")
    job = jobs[0]
    number = job["job_number"]
    matches = [
        item
        for item in items(f"{API}/project/{project}/{number}/artifacts")
        if item["path"] == ARTIFACT
    ]
    if not matches:
        raise NotVisibleYet(f"job {number} has no {ARTIFACT} artifact")
    if len(matches) != 1 or matches[0]["node_index"] != 0:
        raise ValueError(f"expected one {ARTIFACT} on node 0 of job {number}")
    url = matches[0]["url"]
    if urlsplit(url).scheme != "https":
        raise ValueError("expected an HTTPS artifact URL")
    with open_url(url) as response:
        body = response.read()
    if json.loads(body.decode("utf-8")) != []:
        raise ValueError(f"expected an empty diagnostic array in job {number}'s report")
    print(
        f"Downloaded {ARTIFACT} from {JOB} #{number} ({job['id']}), node 0: "
        f"0 diagnostics, {len(body)} bytes, sha256={hashlib.sha256(body).hexdigest()}"
    )


def main():
    workflow = quote(os.environ["CIRCLE_WORKFLOW_ID"], safe="")
    owner = quote(os.environ["CIRCLE_PROJECT_USERNAME"], safe="")
    repo = quote(os.environ["CIRCLE_PROJECT_REPONAME"], safe="")
    for attempt in range(4):
        try:
            check(workflow, f"gh/{owner}/{repo}")
            return
        except HTTPError as error:
            # Avoid printing a temporary download URL (including its signature).
            if error.code not in (404, 429, 500, 502, 503, 504):
                raise SystemExit(
                    f"artifact verification failed: HTTP {error.code}"
                ) from None
            reason = f"HTTP {error.code}"
        except (URLError, TimeoutError):
            reason = "CircleCI or the artifact endpoint is unavailable"
        except NotVisibleYet as error:
            reason = str(error)
        if attempt == 3:
            raise SystemExit(reason)
        print(f"Retrying artifact verification: {reason}", flush=True)
        time.sleep(2**attempt)


if __name__ == "__main__":
    main()
