"""Check the packed lint job's public wiring and report lifecycle."""

import hashlib
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml


class LintJob(unittest.TestCase):
    def test_public_job(self):
        job = orb["jobs"]["lint"]
        defaults = {k: v["default"] for k, v in job["parameters"].items()}
        self.assertEqual(
            defaults,
            {
                "version": "0.16.2",
                "targets": ".",
                "config_file": "",
                "image": "cimg/python:3.14",
                "resource_class": "small",
                "save_json": False,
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
        checkout, prep, install, optional, final = job["steps"]
        self.assertEqual(checkout, "checkout")
        self.assertEqual(
            install,
            {"install": {"use_venv": True, "version": "<<parameters.version>>"}},
        )
        self.assertIn("prepare", prep["run"]["command"])
        self.assertEqual(optional["when"]["condition"], "<<parameters.save_json>>")
        reserved, report, seal, upload_registration, stage_registration = optional[
            "when"
        ]["steps"]
        self.assertIn("verify-slot", reserved["run"]["command"])
        common = {
            "config_file": "<<parameters.config_file>>",
            "targets": "<<parameters.targets>>",
            "fix": "never",
            "fix_only": False,
            "isolated": False,
            "no_cache": True,
        }
        self.assertEqual(
            report,
            {
                "check": common
                | {
                    "output_format": "json",
                    "tee": False,
                    "exit_zero": True,
                    "output_file": "/tmp/orbss-ruff-lint/current.part",
                }
            },
        )
        self.assertEqual(
            final,
            {
                "check": common
                | {"output_format": "concise", "exit_zero": False, "output_file": ""}
            },
        )
        self.assertIn("seal", seal["run"]["command"])
        self.assertNotIn("teardown", seal["run"])
        # The most recently started run supplies the first teardown. Register
        # each operation separately so list ordering within a run is irrelevant.
        for registration in (upload_registration, stage_registration):
            self.assertEqual(registration["run"]["when"], "on_success")
        (stage,) = stage_registration["run"]["teardown"]
        (store,) = upload_registration["run"]["teardown"]
        self.assertEqual(stage["run"].get("when", "always"), "always")
        self.assertIn("stage", stage["run"]["command"])
        self.assertEqual(
            store,
            {
                "store_artifacts": {
                    "path": "/tmp/orbss-ruff-lint/upload/ruff.json",
                    "destination": "ruff/ruff.json",
                }
            },
        )
        self.assertEqual(
            orb["examples"]["lint"]["usage"]["workflows"]["verify"]["jobs"],
            [{"ruff/lint": {"save_json": True}}],
        )

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.checkout = base / "checkout"
        self.checkout.mkdir()
        self.root = base / "orbss-ruff-lint"
        self.part = self.root / "current.part"
        self.artifact = self.root / "upload/ruff.json"
        self.env = {
            "CIRCLE_WORKFLOW_JOB_ID": "job-a",
            "CIRCLE_WORKING_DIRECTORY": str(self.checkout),
            "LINT_SAVE_JSON": "true",
            "LINT_TARGETS": ".",
            "LINT_CONFIG_FILE": "",
        }
        self.script = orb["jobs"]["lint"]["environment"]["ORBSS_RUFF_LINT_SCRIPT"]
        # Exercise the packed source in a new process per CI step. Only its
        # filesystem paths are redirected so parallel tests cannot share state.
        self.driver = (
            "import pathlib,sys\n"
            "ns={'__name__':'packed_lint'}\n"
            "exec(compile(sys.stdin.read(),'<packed lint>','exec'),ns)\n"
            "root=pathlib.Path(sys.argv.pop())\n"
            "ns.update(ROOT=root,PART=root/'current.part',REPORT=root/'ruff.json',UPLOAD=root/'upload')\n"
            "sys.exit(ns['main']())\n"
        )

    def phase(self, name, status=0, **env):
        clean = os.environ.copy()
        clean.pop("RUFF_OUTPUT_FILE", None)
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-c", self.driver, name, str(self.root)],
            input=self.script,
            text=True,
            capture_output=True,
            check=False,
            cwd=self.checkout,
            env=clean | self.env | env,
        )
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        return result.stdout + result.stderr

    def test_no_save_and_refused_inputs(self):
        self.phase("prepare", LINT_SAVE_JSON="false")
        self.phase("prepare", 2, RUFF_OUTPUT_FILE="caller.json")
        self.phase("prepare", 2, LINT_CONFIG_FILE="absent.toml")
        self.phase("prepare", 2, LINT_TARGETS="../")
        (self.checkout / "outside.py").symlink_to(self.root.parent / "outside.py")
        self.phase("prepare", 2)
        self.assertFalse(self.root.exists())

    def test_stale_report(self):
        self.artifact.parent.mkdir(parents=True)
        self.artifact.write_bytes(b"previous run")
        self.phase("prepare", 2)
        self.assertEqual(self.artifact.read_bytes(), b"previous run")

    def test_replaced_output_slot(self):
        self.phase("prepare")
        self.phase("verify-slot")
        other = self.checkout / "keep.json"
        other.write_bytes(b"earlier report")
        self.part.unlink()
        self.part.symlink_to(other)
        self.phase("verify-slot", 2)
        self.assertEqual(other.read_bytes(), b"earlier report")
        self.assertFalse(self.artifact.exists())

    def test_incomplete_report(self):
        self.phase("prepare")
        for data in [b"", b"[", b"[] trailing", b"{}", b"[{}]", b"[NaN]", b"[\xff]"]:
            with self.subTest(data=data):
                self.part.write_bytes(data)
                self.phase("seal", 2)
                self.assertFalse(self.artifact.exists())
        self.part.unlink()
        self.phase("seal", 2)

    def test_owned_report(self):
        self.phase("prepare")
        contents = b'[{"code":"F401","message":"unused import","filename":"test.py"}]\n'
        self.part.write_bytes(contents)
        self.phase("seal", 2, CIRCLE_WORKFLOW_JOB_ID="another-job")
        self.assertIn(hashlib.sha256(contents).hexdigest(), self.phase("seal"))
        self.assertFalse(self.artifact.exists())
        self.phase("stage")
        self.assertEqual(self.artifact.read_bytes(), contents)
        (self.root / "ruff.json").write_bytes(b"changed after staging")
        self.assertEqual(self.artifact.read_bytes(), contents)

    def test_changed_after_seal(self):
        self.phase("prepare")
        self.part.write_bytes(b"[]")
        self.phase("seal")
        (self.root / "ruff.json").write_bytes(b"[ ")
        self.phase("stage", 2)
        self.assertFalse(self.artifact.exists())

    def test_unexpected_upload_path(self):
        self.phase("prepare")
        self.part.write_bytes(b"[]")
        self.phase("seal")
        other = self.checkout / "reports"
        other.mkdir()
        (other / "ruff.json").write_bytes(b"old")
        self.artifact.parent.symlink_to(other, target_is_directory=True)
        self.phase("stage", 2)
        self.assertFalse(self.artifact.exists())
        self.assertEqual((other / "ruff.json").read_bytes(), b"old")


if __name__ == "__main__":
    orb = yaml.safe_load(Path(sys.argv.pop(1)).read_text())
    unittest.main()
