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
            cached + "\nDigest: sha256:" + "a" * 64,
        ):
            with self.assertRaises(ValueError):
                image_evidence(text, "3.14")

    def test_pull_ids(self):
        # Independent job excerpts: cached layers (#982) and a download (#981).
        for minor, layers, config in (
            (
                "3.13",
                (
                    "58a1ed4a6ee6 f3b65aa2f280 3de13f032632 574972016483 9d8eeb8de840 "
                    "4cceb3d24065 d652304327d7 84313b9f4733 5e7746e4f6a7 4f4fb700ef54 "
                    "ac04d369d5d3 b94e914a8657 cf1a5487baaf"
                ),
                "c2558ef8b75a",
            ),
            (
                "3.14",
                (
                    "7a48b8f0e5c7 cca367b7e3ad cc709b0b9de9 a2b3cba9da17 eac8e5f9330c "
                    "4c087a90c65a 99522640b5b0 4f4fb700ef54 f74b659dd59c e0d0c33db41b "
                    "816ccb676fa5 21fd502bbffe 6fa07ffd6d2f"
                ),
                "4cbd9c97d9b9",
            ),
        ):
            image = "cimg/python:" + minor
            start = f"Starting container {image}\n"
            ids = layers.split()
            cached = "".join(f"{p}: Already exists\n" for p in ids)
            pulled = "".join(
                f"{p}: Pulling fs layer 24.1MB{p}: Download complete " for p in ids
            )
            end = f"{config}: Pulling fs layer {config}: Download complete {image}:\n"
            pause = "Starting container pause:3.6\n3c69a9ca2c95: Download complete "
            for body in (cached, pulled):
                result = image_evidence(pause + start + body + end, minor)
                self.assertEqual(result["source"], "matched-manifest")
                self.assertEqual(result["observed_prefixes"], sorted(ids + [config]))
                self.assertEqual(result["config_prefix"], config)
            for body in (
                cached,
                cached + end.replace(config, "0" * 12),
                cached.replace(ids[1], ids[0]) + end,
                cached + "111111111111: Already exists\n" + end,
                cached + "111111111111: Waiting\n" + end,
                cached + "Starting container postgres:16\n" + end,
                cached + end.replace("Download complete", "Waiting"),
                cached + end + start + cached + end,
                cached + end.removesuffix(image + ":\n"),
            ):
                with self.assertRaises(ValueError):
                    image_evidence(start + body, minor)


if __name__ == "__main__":
    unittest.main()
