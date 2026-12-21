"""Offline end-to-end checks at the Git and CircleCI boundaries."""

import io
import os
import re
import unittest
from contextlib import nullcontext, redirect_stdout
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import gate
import policy
import provenance as ci
import test_provenance as api
from observations import encode
from test_provenance import RAW, SHA, uid

COMMIT = "b" * 40


class GateTests(unittest.TestCase):
    def setUp(self):
        self.fixture = api.ProvenanceTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.main, _ = self.fixture.verify()
        self.fixture.fixture(observation=True)
        observed, _ = self.fixture.verify()
        self.observed = observed
        self.proof = {
            "commit": COMMIT,
            "inputs": observed,
            "observations": {
                "pipeline": uid(1),
                "number": 1,
                "setup": uid(2),
                "workflow": uid(3),
                "pack_jobs": [uid(10), uid(15)],
                "injection_job": uid(14),
                "cases": [{"name": ci.OBSERVED, "job": uid(17)}],
            },
        }
        self.current = deepcopy(self.main)
        self.current.update(pipeline=uid(500), pipeline_number=2)
        for row in self.current["sources"].values():
            row.update(pipeline=uid(500), pipeline_number=2)
        self.stdout = self.enterContext(redirect_stdout(io.StringIO()))

    def make_receipt(self, rehearsal=True):
        self.main["branch"] = gate.MAIN_REF + SHA if rehearsal else "main"
        for row in self.main["sources"].values():
            row["branch"] = self.main["branch"]
        raw = encode(gate.main_record(self.main, self.proof, rehearsal))
        target = gate.pointer(self.main, raw)
        self.current.update(
            branch=gate.TAG_REF + target.replace(" ", "/") if rehearsal else "",
            tag="" if rehearsal else policy.TAG,
        )
        for row in self.current["sources"].values():
            row.update(branch=self.current["branch"], tag=self.current["tag"])
        self.verify = self.enterContext(
            patch.object(ci, "verify", return_value=(self.main, RAW))
        )
        self.artifact = self.enterContext(
            patch.object(ci, "artifact", return_value=raw)
        )
        self.evidence = self.enterContext(
            patch.object(gate, "evidence", return_value=self.proof)
        )
        self.tag = self.enterContext(
            patch.object(
                gate.refs, "tag", return_value=("c" * 40, f"{gate.MARKER}: {target}\n")
            )
        )
        return raw

    def test_rehearsal_binds_job_artifact_and_evidence(self):
        self.make_receipt()
        record = gate.tag_record(self.current, RAW, True)
        self.tag.assert_not_called()
        self.verify.assert_called_once_with(
            uid(1),
            SHA,
            branch=gate.MAIN_REF + SHA,
            job_number=17,
            required=policy.REQUIRED,
        )
        self.artifact.assert_called_once_with(17, "d8/main.json", job_id=uid(17))
        self.evidence.assert_called_once_with(SHA, RAW, COMMIT)
        self.assertTrue(record["rehearsal"])
        self.assertEqual(len(set(record["rejected_controls"])), 20)
        self.assertIn("cross/byte", record["rejected_controls"])

    def test_production_never_uses_rehearsal(self):
        self.make_receipt(False)
        with patch.object(gate.refs, "rehearsal_tag", side_effect=AssertionError):
            record = gate.tag_record(self.current, RAW, False)
        self.tag.assert_called_once_with(SHA)
        self.assertFalse(record["rehearsal"])
        self.assertNotIn("rejected_controls", record)
        self.assertEqual(self.verify.call_args.kwargs["branch"], "main")

    def test_reject_rehearsal_as_production(self):
        self.make_receipt()
        with self.assertRaises(ValueError):
            gate.tag_record(self.current, RAW, False)

    def test_pinned_receipt_and_evidence_cannot_change(self):
        raw = self.make_receipt()
        self.artifact.return_value = raw + b"\n"
        with self.assertRaises(ValueError):
            gate.tag_record(self.current, RAW, True)
        self.evidence.assert_not_called()
        self.artifact.return_value = raw
        self.evidence.return_value = {**self.proof, "commit": "d" * 40}
        with self.assertRaises(ValueError):
            gate.tag_record(self.current, RAW, True)
        self.verify.return_value = self.main, RAW[:-1]
        with self.assertRaises(ValueError):
            gate.tag_record(self.current, RAW, True)

    def test_observations_link_the_actual_injection_and_test_consumer(self):
        receipt = self.proof["observations"]
        with (
            patch.object(
                gate.refs,
                "evidence",
                side_effect=lambda *a, **kw: nullcontext((COMMIT, None)),
            ),
            patch.object(gate.observations, "verify", return_value=receipt),
        ):
            self.assertEqual(gate.evidence(SHA, RAW), self.proof)
            for key in ("pack_jobs", "injection_job", "workflow", "cases"):
                with (
                    self.subTest(field=key),
                    patch.dict(receipt, {key: []}),
                    self.assertRaises(ValueError),
                ):
                    gate.evidence(SHA, RAW)

    def test_failure_records_no_main_receipt(self):
        tmp = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(gate, "OUTPUT", tmp / "verdict"))
        self.enterContext(patch.object(gate, "INPUT", tmp / "packed.yml"))
        gate.INPUT.write_bytes(RAW)
        env = {
            "CIRCLE_BRANCH": "main",
            "CIRCLE_TAG": "",
            "CIRCLE_SHA1": SHA,
            "D8_PIPELINE_ID": uid(1),
            "D8_PIPELINE_NUMBER": "1",
            "CIRCLE_WORKFLOW_ID": uid(3),
            "CIRCLE_WORKFLOW_JOB_ID": uid(17),
            "CIRCLE_BUILD_NUM": "17",
        }
        with (
            patch.object(gate.subprocess, "check_output", return_value=SHA),
            patch.object(ci, "verify", return_value=(self.main, RAW)),
            patch.object(gate, "evidence", side_effect=ValueError("missing E")),
            patch.dict(os.environ, env),
        ):
            self.assertEqual(gate.main(), 1)
        self.assertFalse((gate.OUTPUT / "main.json").exists())
        report = ci.loads((gate.OUTPUT / "verdict.json").read_bytes())
        self.assertFalse(report["success"])
        self.assertEqual(report["error"], "missing E")

    def test_canonical_pointer(self):
        value = f"{gate.MARKER}: {uid(1)} 17 " + "a" * 64
        self.assertEqual(gate.annotation("Release\n\n" + value + "\n")[1], 17)
        for problem in (
            value[:-1],
            " " + value,
            value.upper(),
            value.replace(" 17 ", " 0 "),
            value + "\nruff-main-receipt: x",
            value + "\r\n",
            value.replace(" 17 ", " 017 "),
        ):
            with self.subTest(annotation=problem), self.assertRaises(ValueError):
                gate.annotation(problem)

    def test_refs(self):
        for ref, tag, expected in (
            ("5603", "", "branch"),
            ("main", "", "main"),
            (gate.MAIN_REF + SHA, "", "rehearsal-main"),
            ("", policy.TAG, "tag"),
        ):
            self.assertEqual(gate.mode(ref, tag, SHA), expected)
        for ref, tag in (
            (gate.MAIN_REF + "d" * 40, ""),
            ("main", policy.TAG),
            ("", ""),
            ("", "v1.1.1"),
            ("verify/ruff-110/" + SHA, ""),
            ("ci-evidence/ruff-110/" + SHA, ""),
        ):
            with self.assertRaises(ValueError):
                gate.mode(ref, tag, SHA)


class PolicyTests(unittest.TestCase):
    def test_setup_selection(self):
        setup, deploy = policy.configs()
        policy.check(setup, deploy)
        jobs = setup["workflows"]["lint-pack"]["jobs"]
        self.assertEqual(len(jobs), 6)
        (lint,) = policy.values(jobs, "orb-lint/lint")
        self.assertEqual(lint["name"], "orb-lint")
        self.assertEqual(lint["filters"]["tags"], {"ignore": "/.*/"})
        pattern = lint["filters"]["branches"]["ignore"][1:-1]
        for branch in (
            "5651",
            "main",
            "verify/ruff-110/" + SHA,
            gate.MAIN_REF + SHA,
            "ci-evidence/ruff-110/" + SHA[:-1],
            "ci-evidence/ruff-110/" + SHA + "/other",
        ):
            self.assertIsNone(re.fullmatch(pattern, branch))
        self.assertIsNotNone(re.fullmatch(pattern, "ci-evidence/ruff-110/" + SHA))

    def test_reject_setup_changes(self):
        setup, deploy = policy.configs()
        jobs = setup["workflows"]["lint-pack"]["jobs"]
        (row,) = (j for j in jobs if "orb-lint/lint" in j)
        lint = row["orb-lint/lint"]
        (pack,) = policy.values(jobs, ci.PACK)
        (inline,) = policy.values(jobs, ci.INLINE)
        deps = inline["requires"]
        (publish,) = policy.values(deploy, ci.PUBLISH)

        def reject(case, target, change):
            # Copy the target together with its containing config to preserve aliases.
            first, second, item = deepcopy((setup, deploy, target))
            change(item)
            with self.subTest(case=case), self.assertRaises(ValueError):
                policy.check(first, second)

        def swap_names(pair):
            independent, original = pair
            independent["name"] = ci.PACK
            original["name"] = "orb-lint"

        reject(
            "version",
            setup["orbs"],
            lambda x: x.update({"orb-lint": "orbss/orb-lint@0"}),
        )
        reject("missing", jobs, lambda x: x.remove(row))
        reject("missing original", jobs, lambda x: x.remove({ci.PACK: pack}))
        reject("duplicate", jobs, lambda x: x.append(deepcopy(row)))
        reject("unknown", jobs, lambda x: x.append({"other": {}}))
        reject(
            "caller", row, lambda x: x.update({"other/lint": x.pop("orb-lint/lint")})
        )
        reject("name", lint, lambda x: x.update(name="other"))
        reject("swap", (lint, pack), swap_names)
        reject("checker", lint, lambda x: x.update(checker_ref="v0.3.0"))
        reject("context", lint, lambda x: x.update(context="CIRCLECI_ORBS"))
        reject("evidence", lint["filters"], lambda x: x.pop("branches"))
        reject("tag", lint["filters"], lambda x: x.update(tags={"only": "/.*/"}))
        reject("pack filter", pack, lambda x: x.update(filters=lint["filters"]))
        reject("upstream", lint, lambda x: x.update(requires=[ci.PACK]))
        reject("downstream", pack, lambda x: x.update(requires=["orb-lint"]))
        reject("continue extra", deps, lambda x: x.append("orb-lint"))
        reject("continue swap", deps, lambda x: x.__setitem__(0, "orb-lint"))
        reject("continue condition", deps, lambda x: x.__setitem__(0, {x[0]: "failed"}))
        reject("continue missing", deps, lambda x: x.pop())
        reject("publish", publish["requires"], lambda x: x.append("orb-lint"))

    def test_publisher_and_inputs(self):
        original = policy.configs()
        policy.check(*original)
        self.assertEqual(len(policy.REQUIRED), 31)
        for mutation in (
            "context",
            "test",
            "tag",
            "replace",
            "workspace",
            "inline",
            "capture",
        ):
            setup, deploy = deepcopy(original)
            jobs = deploy["workflows"]["test-deploy"]["jobs"]
            publish = jobs[-1][ci.PUBLISH]
            if mutation == "context":
                jobs[0]["ruff/lint"]["context"] = "CIRCLECI_ORBS"
            elif mutation == "test":
                publish["requires"].remove(ci.TEST)
            elif mutation == "tag":
                publish["filters"]["branches"] = {"only": "/.*/"}
            elif mutation == "replace":
                publish["pre-steps"] = ["checkout"]
            elif mutation == "workspace":
                deploy["jobs"][ci.TEST]["steps"].append(
                    {"persist_to_workspace": {"paths": ["orb_source.tar.gz"]}}
                )
            elif mutation == "inline":
                setup["workflows"]["lint-pack"]["jobs"][-1][ci.INLINE]["pre-steps"][2][
                    "run"
                ]["command"] += "\necho stale > dist/orb.yml"
            else:
                deploy["commands"]["capture-packed-orb"]["steps"][1]["run"][
                    "command"
                ] = "true"
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                policy.check(setup, deploy)


if __name__ == "__main__":
    unittest.main()
