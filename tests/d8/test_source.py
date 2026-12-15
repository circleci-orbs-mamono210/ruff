"""Exercise D8 with real tar files, git checkout and isolated consumer paths."""

import hashlib
import io
import json
import os
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

DATA = "description: 検査\r\nversion: 2.1".encode()
SCRIPT = Path(__file__).with_name("source.sh")
PIPELINE = "11111111-1234-4567-89ab-000000000001"


class SourceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.dist = self.root / "dist"
        self.dist.mkdir()
        self.archive = self.dist / "orb_source.tar.gz"
        self.tmp = self.root / "tmp"
        self.tmp.mkdir()
        # Redirect the script's fixed /tmp without touching the host or CI inputs.
        self.script = self.root / "source.sh"
        script = SCRIPT.read_text()
        self.assertEqual(script.count("\ntmp=/tmp\n"), 1)
        self.script.write_text(script.replace("tmp=/tmp", 'tmp="$PWD/tmp"'))
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=D8",
                "-c",
                "user.email=d8@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "--allow-empty",
                "-qm",
                "candidate",
            ],
            cwd=self.root,
            check=True,
        )
        self.sha = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.root, text=True
        ).strip()

    def pack(self, *members):
        with tarfile.open(self.archive, "w:gz") as tar:
            for name, data in members:
                entry = tarfile.TarInfo(name)
                if isinstance(data, bytes):
                    entry.size = len(data)
                    tar.addfile(entry, io.BytesIO(data))
                else:
                    entry.type = getattr(tarfile, data)
                    entry.linkname = "other"
                    tar.addfile(entry)

    def invoke(self, kind="test", workflow="auto", *, ok=True, **changes):
        env = {
            "PATH": os.environ["PATH"],
            "CIRCLE_PROJECT_USERNAME": "circleci-orbs-mamono210",
            "CIRCLE_PROJECT_REPONAME": "ruff",
            "CIRCLE_BRANCH": "5603",
            "CIRCLE_SHA1": self.sha,
            "CIRCLE_WORKFLOW_ID": "22222222-1234-4567-89ab-000000000002",
            "CIRCLE_WORKFLOW_JOB_ID": "33333333-1234-4567-89ab-000000000003",
            "CIRCLE_BUILD_NUM": "23",
            "CIRCLE_NODE_INDEX": "0",
            "CIRCLE_JOB": {
                "pack": "orb-tools/pack",
                "inline": "orb-tools/continue",
                "test": "packed-command-tests",
            }[kind],
            **changes,
        }
        result = subprocess.run(
            ["bash", self.script, kind, workflow, "12", PIPELINE],
            cwd=self.root,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        output = self.tmp / "d8" / kind
        record = output / "source.json"
        if not ok:
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertFalse(record.exists())
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((output / "orb.yml").read_bytes(), DATA)
        return json.loads(record.read_bytes())

    def test_workspace_and_both_consumers(self):
        # Match workspace-prep.sh, including the ./ directory. Other jobs
        # also persist environment/ in this workflow.
        source = self.root / "src"
        source.mkdir()
        (source / "orb.yml").write_bytes(DATA)
        subprocess.run(["tar", "-czf", self.archive, "-C", source, "."], check=True)
        (self.dist / "environment").mkdir()
        before = self.archive.read_bytes()
        pack = self.invoke("pack", "lint-pack")
        self.assertEqual(
            pack,
            {
                "project": "gh/circleci-orbs-mamono210/ruff",
                "branch": "5603",
                "tag": "",
                "revision": self.sha,
                "pipeline": PIPELINE,
                "pipeline_number": 12,
                "workflow": "22222222-1234-4567-89ab-000000000002",
                "workflow_name": "lint-pack",
                "job": "33333333-1234-4567-89ab-000000000003",
                "name": "orb-tools/pack",
                "number": 23,
                "node": 0,
                "kind": "pack",
                "input": "dist/orb_source.tar.gz!./orb.yml",
                "use": "dist/orb_source.tar.gz",
                "bytes": len(DATA),
                "sha256": hashlib.sha256(DATA).hexdigest(),
            },
        )
        self.assertFalse((self.dist / "orb.yml").exists())
        test = self.invoke()
        self.assertEqual(test["workflow_name"], "test-deploy")
        self.assertEqual(test["use"], str(self.tmp / "packed-orb.yml"))
        self.assertEqual(Path(test["use"]).read_bytes(), DATA)
        inline = self.invoke("inline", "lint-pack")
        self.assertEqual(inline["use"], "dist/orb.yml")
        self.assertEqual((self.root / inline["use"]).read_bytes(), DATA)
        self.assertEqual(self.archive.read_bytes(), before)

    def test_tag_and_observation(self):
        self.pack(("orb.yml", DATA))
        tag = self.invoke("pack", "test-deploy", CIRCLE_BRANCH="", CIRCLE_TAG="v1.1.0")
        self.assertEqual(tag["tag"], "v1.1.0")
        self.assertEqual(tag["input"], "dist/orb_source.tar.gz!orb.yml")
        observed = self.invoke(
            CIRCLE_BRANCH=f"verify/ruff-110/{self.sha}",
            CIRCLE_JOB="observe-command",
            COMPAT_VERSION="0.16.2",
            COMPAT_CASE="lint-clean",
        )
        self.assertEqual(observed["workflow_name"], "command-observation")
        self.assertEqual(observed["name"], "h2-0.16.2-lint-clean")

    def test_ref_and_checkout(self):
        self.pack(("orb.yml", DATA))
        self.invoke(ok=False, CIRCLE_SHA1="f" * 40)
        self.invoke(ok=False, CIRCLE_TAG="v1.1.0")
        self.invoke(ok=False, CIRCLE_BRANCH="")
        self.invoke(ok=False, CIRCLE_PIPELINE_ID="wrong")
        self.invoke(ok=False, CIRCLE_NODE_INDEX="1")
        self.invoke("pack", "command-observation", ok=False)

    def test_reject_ambiguous_or_unsafe_archives(self):
        valid = ("./orb.yml", DATA)
        for members in (
            (),
            (("./orb.yml", b""),),
            (valid, valid),
            (valid, ("orb.yml", DATA)),
            (("nested/orb.yml", DATA),),
            (valid, ("other/orb.yml", DATA)),
            (valid, ("../escape", DATA)),
            (("/orb.yml", DATA),),
            (("orb.yml\norb.yml", DATA),),
            (("orb.yml", "SYMTYPE"),),
            (("orb.yml", "LNKTYPE"),),
            (("orb.yml", "DIRTYPE"),),
            (("orb.yml", "FIFOTYPE"),),
        ):
            with self.subTest(members=members):
                self.pack(*members)
                self.invoke(ok=False)
                self.assertFalse((self.tmp / "packed-orb.yml").exists())
                self.assertFalse((self.tmp / "d8/test").exists())
        self.assertFalse((self.root / "escape").exists())

    def test_stale_input_or_destination(self):
        self.invoke(ok=False)
        self.pack(("orb.yml", DATA))
        workspace = self.dist / "orb.yml"
        workspace.write_bytes(b"stale")
        self.invoke("inline", "lint-pack", ok=False)
        self.assertEqual(workspace.read_bytes(), b"stale")
        workspace.unlink()
        destination = self.tmp / "packed-orb.yml"
        destination.write_bytes(b"stale")
        self.invoke(ok=False)
        self.assertEqual(destination.read_bytes(), b"stale")
        destination.unlink()
        destination.symlink_to(self.root / "missing")
        self.invoke(ok=False)
        self.assertFalse(destination.exists())

    def test_reject_linked_archive_and_stale_artifact(self):
        self.pack(("orb.yml", DATA))
        moved = self.archive.rename(self.root / "other.tar.gz")
        self.archive.symlink_to(moved)
        self.invoke(ok=False)
        self.archive.unlink()
        moved.rename(self.archive)
        stale = self.tmp / "d8/test/orb.yml"
        stale.parent.mkdir(parents=True)
        stale.write_bytes(b"stale")
        self.invoke(ok=False)
        self.assertEqual(stale.read_bytes(), b"stale")


if __name__ == "__main__":
    unittest.main()
