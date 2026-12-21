"""Offline controls for the S-owned observation matrix and E data boundary."""

import json
import unittest
from unittest.mock import patch
from uuid import UUID

import observations as obs

SHA = "a" * 40
PIPELINE = str(UUID(int=1))
PACK = obs.digest(b"source")


def example(meta, job):
    name = job["name"]
    case = obs.CONSUMERS.get(name)
    if case:
        version, code = case.version, case.exit
    else:
        version, key = obs.COMMANDS[name]
        code = obs.ci.CASES[key].code
    step = {"name": "step", "number": 106, "status": job["status"], "exit": code}
    binary = obs.digest(version.encode())
    raw = b"[]" if name in obs.REPORTS else None
    row = {
        "decision": step,
        "steps": {"check": step},
        "diagnostics": {},
        "skipped": [],
        "executor": {},
        "report": obs.digest(raw) if raw else None,
    }
    if not case:
        return {**row, "binary": binary, "observed_version": version}
    medium = case.key in obs.consumer.ALT
    snapshot = {"inputs": {}, "caller": {"omitted": "not-copied"}}
    record = {
        "binary": {
            **binary,
            "version": version,
            "device": 1,
            "inode": 2,
            "path": "/ruff",
        },
        "before": snapshot,
        "after": snapshot,
        "version": version,
        "python": "3.13.1" if medium else "3.14.1",
        "limits": {"cpu_limit": 1 + medium, "memory_limit": 10 + medium},
    }
    return {**row, "name": name, "record": record}, raw


class ObservationTest(unittest.TestCase):
    def setUp(self):
        self.flows, self.jobs = [], {}
        number = 0
        for i, (name, names) in enumerate(obs.INVENTORY.items(), 2):
            uid = str(UUID(int=i))
            self.flows.append(
                {
                    "name": name,
                    "id": uid,
                    "project_slug": obs.ci.PROJECT,
                    "pipeline_id": PIPELINE,
                    "pipeline_number": 7,
                    "status": "success" if name == obs.SETUP else "failed",
                }
            )
            jobs = []
            for label in sorted(names):
                number += 1
                if label in obs.COMMANDS:
                    code = obs.ci.CASES[obs.COMMANDS[label][1]].code
                elif label in obs.CONSUMERS:
                    code = obs.CONSUMERS[label].exit
                else:
                    code = 0
                jobs.append(
                    {
                        "name": label,
                        "id": str(UUID(int=100 + number)),
                        "job_number": number,
                        "status": "failed" if code else "success",
                    }
                )
            if name == obs.SETUP:
                self.setup = self.flows[-1]
                self.setup["tag"] = "setup"
                self.lint = obs.ci.unique(jobs, "name", obs.ORB_LINT)
                for job in jobs:
                    job.update(
                        project_slug=obs.ci.PROJECT, dependencies=[], requires={}
                    )
                required = obs.SETUP_JOBS - {"orb-tools/continue"}
                deps = [j["id"] for j in jobs if j["name"] in required]
                obs.ci.unique(jobs, "name", "orb-tools/continue").update(
                    dependencies=deps, requires={key: ["success"] for key in deps}
                )
            self.jobs[uid] = jobs

        def read(url, *, pages=False):
            pipeline = f"{obs.ci.API}/pipeline/{PIPELINE}"
            if url == pipeline:
                return obs.encode(
                    {
                        "id": PIPELINE,
                        "number": 7,
                        "project_slug": obs.ci.PROJECT,
                        "vcs": {"branch": f"verify/ruff-110/{SHA}", "revision": SHA},
                    }
                )
            self.assertTrue(pages)
            if url == pipeline + "/workflow":
                return self.flows
            return self.jobs[url.split("/")[-2]]

        for patcher in (
            patch.object(obs, "print", create=True),
            patch.object(obs.ci, "read", read),
            patch.object(obs.ci, "artifact", return_value=b"source"),
            patch.object(obs, "command_row", example),
            patch.object(obs.consumer, "observe", example),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.files = obs.collect(PIPELINE, SHA, PACK)

    def verify(self):
        return obs.verify(self.files.__getitem__, SHA, PACK)

    def test_independent_lint_never_changes_observation_bytes(self):
        for status in ("success", "failed", "running"):
            with self.subTest(status=status):
                self.setup["status"] = self.lint["status"] = status
                self.assertEqual(obs.collect(PIPELINE, SHA, PACK), self.files)
                self.verify()

    def test_collectors_require_exact_setup_on_candidate_branches(self):
        args = PIPELINE, obs.COMMAND, SHA
        jobs = [j for j in self.jobs[self.setup["id"]] if j is not self.lint]
        with (
            patch.dict(self.jobs, {self.setup["id"]: jobs}),
            self.assertRaises(ValueError),
        ):
            obs.ci.pipeline(*args)
        normal = next(f for f in self.flows if f["name"] == obs.COMMAND)
        original = obs.ci.read

        def read(url, *, pages=False):
            data = original(url, pages=pages)
            if pages:
                return data
            info = json.loads(data)
            info["vcs"]["branch"] = "main"
            return obs.encode(info)

        with (
            patch.dict(normal, name="test-deploy", status="success"),
            patch.object(obs.ci, "read", read),
        ):
            args = PIPELINE, "test-deploy", SHA
            expected = obs.ci.pipeline(*args)
            for status in ("failed", "running"):
                self.setup["status"] = self.lint["status"] = status
                self.assertEqual(obs.ci.pipeline(*args), expected)
            normal["status"] = "failed"
            with self.assertRaises(ValueError):
                obs.ci.pipeline(*args)

    def test_recheck_mandatory_setup_jobs_in_both_snapshots(self):
        original = obs.ci.read
        endpoint = f"{obs.ci.API}/workflow/{self.setup['id']}/job"

        def read(url, *, pages=False):
            nonlocal seen
            rows = original(url, pages=pages)
            if url == endpoint:
                seen += 1
                if seen == changed:
                    return [
                        dict(j, status="failed") if j["name"] == "orb-tools/lint" else j
                        for j in rows
                    ]
            return rows

        self.setup["status"] = self.lint["status"] = "failed"
        for changed in (1, 2):
            seen = 0
            with (
                self.subTest(snapshot=changed),
                patch.object(obs.ci, "read", read),
                self.assertRaises(ValueError),
            ):
                self.verify()
            self.assertEqual(seen, changed)

    def test_lint_cannot_mask_an_unexpected_workflow_or_job(self):
        self.setup["status"] = self.lint["status"] = "failed"
        command = obs.ci.unique(self.flows, "name", obs.COMMAND)
        for target, change in (
            (self.lint, {"name": "unapproved"}),
            (command, {"status": "success"}),
            (self.flows[-1], {"status": "success"}),
        ):
            with patch.dict(target, change), self.assertRaises(ValueError):
                self.verify()

    def test_replays_every_case_and_report(self):
        summary = self.verify()
        self.assertEqual(obs.print.call_count, 24)
        obs.print.assert_called_with("Read CircleCI observations 120/120", flush=True)
        self.assertEqual(len(obs.COMMANDS), 44)
        self.assertEqual(len(obs.CONSUMERS), 76)
        self.assertEqual(len(summary["cases"]), 120)
        self.assertEqual(summary["counts"], {"0": 24, "1": 40, "2": 56})
        self.assertEqual(len(self.files), 11)
        self.assertNotIn(b"not-copied", self.files[obs.RECEIPT])
        for path in obs.FILES - {obs.RECEIPT}:
            with (
                self.subTest(path=path),
                patch.dict(self.files, {path: b"[ ]"}),
                self.assertRaises(ValueError),
            ):
                self.verify()

    def test_receipt_does_not_select_a_url_or_case_list(self):
        for change in (
            lambda r: r.update(pipeline="https://example.invalid/"),
            lambda r: r.update(pack=obs.digest(b"other")),
            lambda r: r["cases"].pop(),
            lambda r: r["cases"].__setitem__(0, r["cases"][1]),
        ):
            receipt = json.loads(self.files[obs.RECEIPT])
            change(receipt)
            self.files[obs.RECEIPT] = obs.encode(receipt)
            with patch.object(obs, "collect") as replay, self.assertRaises(ValueError):
                self.verify()
            replay.assert_not_called()
            self.files = obs.collect(PIPELINE, SHA, PACK)

    def test_original_must_match_steps_and_identity(self):
        for field, value in (("exit", False), ("exit", None), ("number", 99)):
            receipt = json.loads(self.files[obs.RECEIPT])
            receipt["cases"][0]["decision"][field] = value
            with (
                patch.dict(self.files, {obs.RECEIPT: obs.encode(receipt)}),
                self.assertRaises(ValueError),
            ):
                self.verify()
        jobs = self.jobs[self.flows[-1]["id"]]
        for field in ("id", "job_number", "name"):
            with (
                patch.dict(jobs[0], {field: jobs[1][field]}),
                self.assertRaises(ValueError),
            ):
                self.verify()
        with patch.dict(jobs[0], {"status": "success"}), self.assertRaises(ValueError):
            self.verify()
        with (
            patch.dict(self.flows[-1], {"pipeline_id": "other"}),
            self.assertRaises(ValueError),
        ):
            self.verify()


class ArtifactTest(unittest.TestCase):
    def test_read_original_command_exit_and_image(self):
        name = "h2-0.16.2-lint-clean"
        job = {"name": name, "job_number": 10, "id": PIPELINE, "status": "success"}
        case = obs.ci.CASES["lint-clean"]
        inputs = {case.target: obs.digest(b"source")}
        meta = {"workflow": PIPELINE, "revision": SHA, "pack": PACK, "number": 7}
        record = {
            "workflow": PIPELINE,
            "revision": SHA,
            "pack": PACK,
            "job": PIPELINE,
            "number": 10,
            "node": 0,
            "version": "0.16.2",
            "reported_version": "ruff 0.16.2",
            "python": "3.14.1",
            "binary": obs.digest(b"ruff"),
            "command": "check",
            "case": "lint-clean",
            "step": case.step,
            "parameters": case.parameters,
            "before": inputs,
            "after": inputs,
            "calls": [["--version"], case.argv()],
            "direct": {"exit": 0},
        }
        actions = [
            {"name": title, "number": i, "status": "success", "exit": 0}
            for i, title in enumerate(
                ("Spin up environment", case.step, "Verify command observation")
            )
        ]
        text = "ruff 0.16.2\nAll checks passed!\ncimg/python:3.14@sha256:" + "b" * 64
        with (
            patch.object(obs.ci, "actions", return_value=actions),
            patch.object(obs.ci, "artifact", return_value=obs.encode(record)),
            patch.object(obs.ci, "output_text", return_value=text),
            patch.object(obs.ci.subprocess, "check_output", return_value=b"source"),
        ):
            result = obs.command_row(meta, job)
            self.assertEqual(result["decision"], actions[1])
            self.assertEqual(result["executor"]["image"], "cimg/python:3.14")
            for code in (None, False, 1, 2):
                with (
                    patch.dict(actions[1], {"exit": code}),
                    self.assertRaises(ValueError),
                ):
                    obs.command_row(meta, job)

    def test_reject_wrong_artifact_before_download(self):
        job = {"id": PIPELINE, "job_number": 10}
        url = f"https://output.circle-artifacts.com/output/job/{PIPELINE}/artifacts/0/ruff/ruff.json"
        item = {"path": "ruff/ruff.json", "node_index": 0, "url": url}
        with patch.object(obs.ci, "read") as read:
            for change in (
                {"url": url.replace(PIPELINE, "wrong-job")},
                {"url": url.replace("https://", "https://other.invalid/")},
                {"node_index": 1},
                {"node_index": False},
                {"path": "old.json"},
            ):
                with self.assertRaises(ValueError):
                    obs.ci.download_artifact({**item, **change}, job)
            read.assert_not_called()
            obs.ci.download_artifact(item, job)
            read.assert_called_once_with(url)


if __name__ == "__main__":
    unittest.main()
