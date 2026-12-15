"""Offline controls for the consumer matrix and its evidence reader."""

import copy
import json
import unittest
from pathlib import Path

import yaml
from evidence import image_evidence, read_report
from matrix import CASES, INSTALLS, check_config
from probe import expected_inputs
from steps import NAMES, match_steps, plan


class Controls(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = yaml.safe_load(Path(".circleci/test-deploy.yml").read_text())

    def test_missing_consumer_inputs(self):
        check_config(self.config)
        self.assertEqual((len(INSTALLS), len(CASES)), (6, 80))
        for key in (
            "version",
            "image",
            "resource_class",
            "config_file",
            "targets",
            "save_json",
            "pre-steps",
            "post-steps",
        ):
            with self.subTest(key=key):
                config = copy.deepcopy(self.config)
                jobs = config["workflows"]["test-deploy"]["jobs"]
                (call,) = [
                    j["ruff/lint"]
                    for j in jobs
                    if j.get("ruff/lint", {}).get("name") == "lint-explicit-config"
                ]
                del call[key]
                with self.assertRaises(ValueError):
                    check_config(config)

    def test_scope(self):
        for key in ("branches", "tags"):
            config = copy.deepcopy(self.config)
            config["observation_filters"][key] = {"only": "/.*/"}
            with self.assertRaises(ValueError):
                check_config(config)

    def test_exact_report(self):
        for name in ("lint-f401-json", "lint-many-json-0176"):
            case = CASES[name]
            root = Path("/tmp/consumer")
            rows = [
                {
                    "filename": str(root / target),
                    "code": "F401",
                    "location": {"row": 3, "column": 8},
                }
                for target in expected_inputs(case)
            ]
            raw = json.dumps(rows).encode()
            self.assertEqual(read_report(case, raw, root)["diagnostics"], len(rows))
            for fault in (
                None,
                b"",
                raw[:-1],
                raw + b"[]",
                raw.replace(b"F401", b"F821", 1),
                raw.replace(b"/tmp/consumer", b"/tmp/other", 1),
                json.dumps(rows[:-1] + rows[:1]).encode() if len(rows) > 1 else b"[]",
            ):
                with self.assertRaises(ValueError):
                    read_report(case, fault, root)
        self.assertEqual(
            read_report(CASES["lint-clean-json"], b"[]", root)["diagnostics"], 0
        )
        with self.assertRaises(ValueError):
            read_report(CASES["lint-clean"], b"[]", root)

    def test_actual_step_decides(self):
        for name in (
            "lint-f401-json",
            "lint-invalid-config",
            "lint-corrupt-report",
            "format-needs-formatting",
        ):
            case = CASES[name]
            roles, _, decision = plan(case)
            actions = [
                {
                    "name": NAMES[role],
                    "number": i,
                    "status": "failed" if role == decision else "success",
                    "exit": case.exit if role == decision else 0,
                }
                for i, role in enumerate(roles)
            ]
            match_steps(case, actions)
            for wrong in (None, 0, 3 - case.exit):
                modified = copy.deepcopy(actions)
                modified[roles.index(decision)]["exit"] = wrong
                with self.assertRaises(ValueError):
                    match_steps(case, modified)
            with self.assertRaises(ValueError):
                match_steps(case, actions[:-1])

    def test_primary_image(self):
        digest = "sha256:" + "b" * 64
        start = "Starting container cimg/python:3.14\n"
        self.assertEqual(
            image_evidence(start + "Using image cimg/python@" + digest, "3.14")[
                "digest"
            ],
            digest,
        )
        cached = (
            start
            + "3.14: Pulling from cimg/python\nabc: Pulling fs layer\nDigest: "
            + digest
        )
        self.assertEqual(image_evidence(cached, "3.14")["digest"], digest)
        for text in (
            start,
            start + "Pulling postgres:16\nDigest: " + digest,
            "Starting container cimg/python:3.14.1\nDigest: " + digest,
        ):
            with self.assertRaises(ValueError):
                image_evidence(text, "3.14")


if __name__ == "__main__":
    unittest.main()
