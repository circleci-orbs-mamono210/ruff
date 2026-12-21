"""Offline D8 tests at the HTTP boundary, including failed observation workflows."""

import json
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import UUID

import provenance as p

SHA = "a" * 40
RAW = b"version: 2.1\r\n#\xc3\xa9\n"
REQUIRED = {p.PACK, p.TEST, "lint-explicit-config", "command-tests"}


def uid(n):
    return str(UUID(int=n))


def encoded(data):
    return json.dumps(data).encode()


def job(name, number, dependencies=(), status="success"):
    ids = [uid(i) for i in dependencies]
    return {
        "project_slug": p.PROJECT,
        "id": uid(number),
        "name": name,
        "status": status,
        "job_number": number,
        "dependencies": ids,
        "requires": {i: ["success"] for i in ids},
    }


class ProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        for target, value in (("urlopen", self.get), ("DELAYS", (0, 0))):
            override = patch.object(p, target, value)
            override.start()
            self.addCleanup(override.stop)
        self.fixture()

    def fixture(self, observation=False, tag=""):
        self.urls = {}
        self.endpoint = f"{p.API}/pipeline/{uid(1)}"
        branch = f"verify/ruff-110/{SHA}" if observation else "" if tag else "main"
        self.options = {"branch": branch, "tag": tag, "observation": observation}
        if not observation:
            self.options.update(required=REQUIRED, job_number=17)
        self.pipeline = {
            "project_slug": p.PROJECT,
            "id": uid(1),
            "number": 1,
            "vcs": {"revision": SHA, **({"tag": tag} if tag else {"branch": branch})},
        }
        self.urls[self.endpoint] = self.pipeline
        names = (
            ["command-observation", "lint-observation", "format-observation"]
            if observation
            else ["test-deploy"]
        )
        self.flows = [
            {
                "name": name,
                "id": uid(n),
                "project_slug": p.PROJECT,
                "pipeline_id": uid(1),
                "pipeline_number": 1,
                "status": "failed" if n != 2 and observation else "success",
            }
            for n, name in enumerate(["lint-pack", *names], 2)
        ]
        self.flows[0]["tag"] = "setup"
        self.urls[self.endpoint + "/workflow"] = {"items": self.flows}
        self.setup = [
            job(p.PACK, 10),
            job("orb-tools/review", 11),
            job("orb-tools/lint", 12),
            job("shellcheck/check", 13),
            job(p.INLINE, 14, range(10, 14)),
        ]
        if not tag:
            self.setup.insert(-1, job("orb-lint", 20))
        self.jobs = (
            [job(p.PACK, 15), job(p.OBSERVED, 17, [15])]
            if observation
            else [
                job(p.PACK, 15),
                job("lint-explicit-config", 16),
                job(p.TEST, 17, [15, 16]),
                job("command-tests", 18),
            ]
        )
        for i, group in ((2, self.setup), (3, self.jobs)):
            self.urls[f"{p.API}/workflow/{uid(i)}/job"] = {"items": group}
        self.records, self.artifacts = {}, {}
        for j, kind, flow, use in (
            (self.setup[0], "pack", 0, "dist/orb_source.tar.gz"),
            (self.setup[-1], "inline", 0, "dist/orb.yml"),
            (self.jobs[0], "pack", 1, "dist/orb_source.tar.gz"),
            (self.jobs[1 if observation else 2], "test", 1, "/tmp/packed-orb.yml"),
        ):
            n = j["job_number"]
            record = {
                "name": j["name"],
                "job": j["id"],
                "number": n,
                "node": 0,
                "project": p.PROJECT,
                "pipeline": uid(1),
                "pipeline_number": 1,
                "revision": SHA,
                "branch": branch,
                "tag": tag,
                "workflow_name": self.flows[flow]["name"],
                "workflow": self.flows[flow]["id"],
                "kind": kind,
                "input": "dist/orb_source.tar.gz!./orb.yml",
                "use": use,
                **p.digest(RAW),
            }
            self.records[n] = record
            items = []
            for filename, data in (("orb.yml", RAW), ("source.json", record)):
                path = f"d8/{kind}/{filename}"
                url = f"https://output.circle-artifacts.com/output/job/{uid(n)}/artifacts/0/{path}"
                items.append({"path": path, "node_index": 0, "url": url})
                self.urls[url] = data
            self.artifacts[n] = items
            self.urls[f"{p.API}/project/{p.PROJECT}/{n}/artifacts"] = {"items": items}

    def get(self, request, timeout):
        url = request.full_url
        self.calls.append(url)
        value = self.urls[url]
        if callable(value):
            value = value()
        if isinstance(value, Exception):
            raise value
        response = BytesIO(value if isinstance(value, bytes) else encoded(value))
        response.status, response.url = 200, url
        return response

    def verify(self, **options):
        return p.verify(uid(1), SHA, **(self.options | options))

    def running(self, local):
        self.flows[1]["status"] = self.jobs[2]["status"] = "running"
        self.jobs[3]["status"] = "running"
        (local / "orb.yml").write_bytes(RAW)
        (local / "source.json").write_bytes(encoded(self.records[17]))
        del self.urls[f"{p.API}/project/{p.PROJECT}/17/artifacts"]
        return self.verify(local=local)

    def test_same_receipt_after_completion(self):
        completed, raw = self.verify()
        self.assertEqual(raw, RAW)
        self.assertEqual(len(completed["comparisons"]), 3)
        with TemporaryDirectory() as directory:
            local = Path(directory)
            self.assertEqual(self.running(local), (completed, RAW))
            (local / "orb.yml").write_bytes(RAW.strip())
            with self.assertRaises(ValueError):
                self.verify(local=local)

    def test_tag_and_publish_dependencies(self):
        self.fixture(tag="v1.1.0")
        self.jobs.append(job(p.PUBLISH, 19, range(15, 19), "blocked"))
        with TemporaryDirectory() as directory:
            self.assertEqual(self.running(Path(directory))[0]["tag"], "v1.1.0")
            self.jobs[-1]["dependencies"].remove(uid(17))
            with self.assertRaises(ValueError):
                self.verify(local=Path(directory))

    def test_independent_lint_does_not_change_receipts(self):
        for observing in (False, True):
            self.fixture(observation=observing)
            expected = self.verify()
            for status in ("success", "failed", "running"):
                with self.subTest(observing=observing, lint=status):
                    self.fixture(observation=observing)
                    lint = self.setup[-2]
                    lint.pop("requires")
                    lint["status"] = self.flows[0]["status"] = status
                    self.calls.clear()
                    self.assertEqual(self.verify(), expected)
                    self.assertEqual(self.calls.count(self.endpoint + "/workflow"), 1)
                    if not observing:
                        with TemporaryDirectory() as directory:
                            self.assertEqual(self.running(Path(directory)), expected)

    def test_required_setup_cannot_be_replaced_or_fail(self):
        for name in (
            p.PACK,
            p.INLINE,
            "orb-tools/lint",
            "orb-tools/review",
            "shellcheck/check",
        ):
            for state in ("missing", "failed", "running"):
                with self.subTest(name=name, state=state):
                    self.fixture()
                    required = next(j for j in self.setup if j["name"] == name)
                    if state == "missing":
                        self.setup.remove(required)
                    else:
                        required["status"] = self.flows[0]["status"] = state
                        self.setup[-2]["status"] = state
                    with self.assertRaises(ValueError):
                        self.verify()

    def test_setup_boundaries(self):
        def reject(case, change):
            self.fixture()
            change(*self.setup[-2:])
            with self.subTest(case=case), self.assertRaises(ValueError):
                self.verify()

        reject("missing lint", lambda lint, _: self.setup.remove(lint))
        reject("unknown", lambda *_: self.setup.append(job("other", 21)))
        reject("duplicate", lambda *_: self.setup.append(job("orb-lint", 21)))
        reject("name", lambda lint, _: lint.update(name="other"))
        reject("reused number", lambda lint, _: lint.update(job_number=10))
        reject("reused id", lambda lint, _: lint.update(id=uid(10)))
        reject("lint dependency", lambda lint, _: lint.update(dependencies=[uid(10)]))
        reject(
            "lint requires",
            lambda lint, _: lint.update(requires={uid(10): ["success"]}),
        )
        reject("pack waits", lambda *_: self.setup[0].update(dependencies=[uid(20)]))
        reject(
            "continue waits",
            lambda _, inline: inline.update(job(p.INLINE, 14, [10, 11, 12, 13, 20])),
        )
        reject(
            "continue swap",
            lambda _, inline: inline.update(job(p.INLINE, 14, [10, 11, 12, 20])),
        )
        reject(
            "continue status",
            lambda _, inline: inline["requires"].update({uid(10): ["failed"]}),
        )
        reject("unexplained failure", lambda *_: self.flows[0].update(status="failed"))
        reject("cancelled", lambda *_: self.flows[0].update(status="canceled"))
        reject("wrong status", lambda lint, _: lint.update(status="failed"))

        self.fixture(tag="v1.1.0")
        self.setup.append(job("orb-lint", 20))
        with self.assertRaises(ValueError):
            self.verify()
        self.setup.pop()
        self.flows[0]["status"] = "failed"
        with self.assertRaises(ValueError):
            self.verify()

    def test_observation(self):
        self.fixture(observation=True)
        self.assertEqual(self.verify()[0]["sources"]["test"]["name"], p.OBSERVED)
        self.jobs[-1]["status"] = "failed"
        with self.assertRaises(ValueError):
            self.verify()

    def test_mismatches(self):
        for case, mutate in {
            "mixed S": lambda: self.pipeline["vcs"].update(revision="0" * 40),
            "ref": lambda: self.pipeline["vcs"].update(tag="v1.1.0"),
            "wrong project": lambda: self.jobs[2].update(
                project_slug="gh/other/project"
            ),
            "wrong pipeline": lambda: self.flows[0].update(pipeline_id=uid(8)),
            "rerun": lambda: self.flows.append(dict(self.flows[1], id=uid(8))),
            "duplicate job": lambda: self.jobs.append(job(p.PACK, 20)),
            "wrong dependency": lambda: self.jobs[2].update(dependencies=[uid(10)]),
            "failed main sibling": lambda: self.jobs[3].update(status="failed"),
            "missing required job": lambda: self.jobs.pop(),
            "stale record": lambda: self.records[15].update(job=uid(10)),
            "missing hash": lambda: self.records[15].pop("sha256"),
            "wrong size": lambda: self.records[17].update(bytes=1),
            "other member": lambda: self.records[10].update(
                input="dist/orb_source.tar.gz!orb.yml"
            ),
            "wrong main number": lambda: self.options.update(job_number=18),
            "wrong node": lambda: self.artifacts[17][0].update(node_index=1),
            "wrong job URL": lambda: self.artifacts[15][0].update(
                url=self.artifacts[10][0]["url"]
            ),
            "duplicate artifact": lambda: self.artifacts[14].append(
                self.artifacts[14][0]
            ),
            "unavailable": lambda: self.artifacts[15].clear(),
        }.items():
            with self.subTest(case=case):
                self.fixture()
                mutate()
                with self.assertRaises(ValueError):
                    self.verify()

    def test_recomputed_one_byte_differences(self):
        for changed in ([14], [17], [15, 17]):
            self.fixture()
            other = RAW[:-1] + b" "
            for number in changed:
                self.records[number].update(p.digest(other))
                self.urls[self.artifacts[number][0]["url"]] = other
            with self.assertRaisesRegex(ValueError, "differs"):
                self.verify()

    def test_retry_and_pagination(self):
        url = f"{p.API}/project/{p.PROJECT}/10/artifacts"
        last_page = url + "?page-token=a%2Bb"
        values = iter(
            [TimeoutError(), {"items": []}, {"items": [], "next_page_token": "a+b"}]
        )
        self.urls[url] = lambda: next(values, {"items": [], "next_page_token": "a+b"})
        self.urls[last_page] = {"items": self.artifacts[10]}
        self.assertEqual(self.verify()[1], RAW)
        self.assertEqual(self.calls.count(url), 4)
        self.urls[last_page]["next_page_token"] = "a+b"
        with self.assertRaisesRegex(ValueError, "page token"):
            self.verify()

    def test_pinned_setup_retry(self):
        endpoint = self.endpoint + "/workflow"
        jobs = f"{p.API}/workflow/{uid(2)}/job"
        active = [*self.setup[:-1], dict(self.setup[-1], status="running")]
        snapshots = iter([active, self.setup, active])
        self.urls[jobs] = lambda: {"items": next(snapshots)}
        pending = {"items": [dict(self.flows[0], status="running"), self.flows[1]]}
        waits = iter([pending, {"items": self.flows}])
        self.urls[endpoint] = lambda: next(waits)
        self.assertEqual(self.verify()[1], RAW)
        waits = iter(
            [pending, {"items": [dict(self.flows[0], id=uid(8)), self.flows[1]]}]
        )
        with self.assertRaisesRegex(ValueError, "workflow changed"):
            self.verify()

    def test_invalid_source_fields(self):
        self.records[14]["untrusted"] = "arbitrary data"
        with self.assertRaisesRegex(ValueError, "source fields"):
            self.verify()

    def test_duplicate_field(self):
        with self.assertRaises(ValueError):
            p.loads(b'{"revision":"a","revision":"b"}')


if __name__ == "__main__":
    unittest.main()
