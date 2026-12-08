"""Check the standalone format job and both packed jobs' input validation."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml


class FormatCheckJob(unittest.TestCase):
    def test_public_job_and_example(self):
        job = orb["jobs"]["format-check"]
        self.assertEqual(
            {key: value["default"] for key, value in job["parameters"].items()},
            {
                "version": "0.16.2",
                "targets": ".",
                "config_file": "",
                "image": "cimg/python:3.14",
                "resource_class": "small",
            },
        )
        self.assertEqual(
            job["executor"],
            {
                "name": "default",
                "image": "<<parameters.image>>",
                "resource_class": "<<parameters.resource_class>>",
            },
        )
        self.assertEqual(
            job["parameters"]["resource_class"]["enum"],
            orb["executors"]["default"]["parameters"]["resource_class"]["enum"],
        )
        self.assertEqual(job["environment"]["ORBSS_RUFF_REQUIRE_VENV"], "1")
        checkout, validation, install, final = job["steps"]
        self.assertEqual(checkout, "checkout")
        self.assertIn("run", validation)
        self.assertEqual(
            install,
            {"install": {"use_venv": True, "version": "<<parameters.version>>"}},
        )
        self.assertEqual(
            final,
            {
                "format": {
                    "targets": "<<parameters.targets>>",
                    "config_file": "<<parameters.config_file>>",
                    "mode": "check",
                    "isolated": False,
                    "no_cache": True,
                }
            },
        )
        example = orb["examples"]["format-check"]["usage"]
        self.assertEqual(example["orbs"], {"ruff": "orbss/ruff@1.1.0"})
        self.assertEqual(example["workflows"]["verify"]["jobs"], ["ruff/format-check"])

    def test_packed_validation(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            checkout = base / "checkout"
            checkout.mkdir()
            (checkout / "-local.py").touch()
            (checkout / "@local.py").touch()
            config = base / "ruff settings.toml"
            config.write_text("line-length = 40\n")
            nested = checkout / "nested"
            nested.mkdir()
            (nested / "link.py").symlink_to(base / "outside.py")
            (checkout / "inside").symlink_to(nested, target_is_directory=True)
            for name in ("lint", "format-check"):
                job = orb["jobs"][name]
                step = job["steps"][1]["run"]
                cases = [
                    ("-local.py\t@local.py", str(config), 0, ""),
                    ("-local.py", "missing.toml", 2, "unreadable configuration"),
                    ("../outside.py", "", 2, "outside the checkout"),
                    ("inside", "", 2, "outside the checkout"),
                    (" \t\n", "", 2, "outside the checkout"),
                ]
                for targets, config_file, status, diagnostic in cases:
                    with self.subTest(job=name, targets=targets, config=config_file):
                        inputs = {
                            "<<parameters.targets>>": targets,
                            "<<parameters.config_file>>": config_file,
                        }
                        env = os.environ.copy()
                        env.pop("RUFF_OUTPUT_FILE", None)
                        env.update(job["environment"])
                        env.update(
                            {
                                k: inputs.get(v, v)
                                for k, v in step["environment"].items()
                            }
                        )
                        result = subprocess.run(
                            ["bash", "-eo", "pipefail", "-c", step["command"]],
                            cwd=checkout,
                            env=env,
                            text=True,
                            capture_output=True,
                            check=False,
                        )
                        self.assertEqual(result.returncode, status, result.stderr)
                        if diagnostic:
                            self.assertIn(diagnostic, result.stderr)


if __name__ == "__main__":
    orb = yaml.safe_load(Path(sys.argv.pop(1)).read_text())
    unittest.main()
