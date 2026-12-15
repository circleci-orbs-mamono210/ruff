"""All refs are local to disposable repositories. No GitHub or CircleCI access."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import refs


class PublicRefs(unittest.TestCase):
    def setUp(self):
        self.repo = self.enterContext(refs._bare())
        self.enterContext(patch.object(refs, "ORIGIN", self.repo))
        self.enterContext(patch.object(refs, "PROTOCOL", "file"))
        tree = self.git("mktree")
        self.sha = self.git("commit-tree", tree, "-m", "candidate")
        self.git("update-ref", "HEAD", self.sha)
        self.branch = refs._branch(self.sha)
        self.output = Path(self.enterContext(TemporaryDirectory()))
        (self.output / "observation").mkdir()
        for path in refs.FILES:
            (self.output / path).write_bytes(b"[]\n")
        (self.output / refs.RECEIPT).write_text(json.dumps({"revision": self.sha}))

    def git(self, *args, data=b""):
        return refs._git(self.repo, *args, data=data).decode().strip()

    def test_orphan_pin_and_reject_moved_ref(self):
        before = self.git("show-ref")
        sha, saved = refs._build(self.repo, self.output)
        self.assertEqual(sha, self.sha)
        self.assertEqual(self.git("show-ref"), before)
        self.assertEqual(self.git("rev-list", "--parents", saved), saved)
        self.git("update-ref", self.branch, saved)
        with refs.evidence(sha, saved) as (commit, read):
            self.git("update-ref", self.branch, self.sha)
            self.assertEqual(commit, saved)
            for path in refs.FILES:
                self.assertEqual(read(path), (self.output / path).read_bytes())
            for path in ("observation/../HEAD", ".git/config", "HEAD:receipt.json"):
                with self.assertRaises(ValueError):
                    read(path)
        with (
            self.assertRaisesRegex(ValueError, "approved E"),
            refs.evidence(sha, saved),
        ):
            self.fail("moved E")
        with self.assertRaisesRegex(ValueError, "data-only"), refs.evidence(sha):
            self.fail("not an evidence tree")

    def test_receipt_alone_cannot_confirm_write_access(self):
        _, saved = refs._build(self.repo, self.output)
        tree = self.git("rev-parse", saved + "^{tree}")
        unconfirmed = self.git("commit-tree", tree, "-m", "Observe " + self.sha)
        self.git("update-ref", self.branch, unconfirmed)
        with (
            self.assertRaisesRegex(ValueError, "confirmation"),
            refs.evidence(self.sha),
        ):
            self.fail("missing confirmation")

    def test_untrusted_tree(self):
        _, saved = refs._build(self.repo, self.output)
        entries = refs._git(self.repo, "ls-tree", saved + ":observation")
        for mode in [b"120000", b"100755"]:
            with self.subTest(mode=mode):
                tree = self.git("mktree", data=entries.replace(b"100644", mode, 1))
                root = self.git(
                    "mktree", data=f"040000 tree {tree}\tobservation\n".encode()
                )
                oid = self.git("commit-tree", root, "-m", "not a regular file")
                self.git("update-ref", self.branch, oid)
                with self.assertRaises(ValueError), refs.evidence(self.sha):
                    self.fail("symlink or executable accepted")

    def test_reject_noncollector_input(self):
        receipt = self.output / refs.RECEIPT
        receipt.write_text(json.dumps({"revision": "f" * 40}))
        with self.assertRaisesRegex(ValueError, "candidate"):
            refs._build(self.repo, self.output)
        receipt.unlink()
        receipt.symlink_to("target")
        with self.assertRaisesRegex(ValueError, "regular"):
            refs._build(self.repo, self.output)
        (self.output / ".env").touch()
        with self.assertRaisesRegex(ValueError, "only observation"):
            refs._build(self.repo, self.output)

    def test_tag_requires_direct_annotated_target_and_matching_name(self):
        dest = "refs/tags/" + refs.RELEASE
        self.git("update-ref", dest, self.sha)
        with self.assertRaisesRegex(ValueError, "type"):
            refs.tag(self.sha)
        self.git("tag", "-a", "other", "-m", "other")
        self.git("update-ref", dest, self.git("rev-parse", "other"))
        with self.assertRaisesRegex(ValueError, "wrong tag"):
            refs.tag(self.sha)
        self.git("tag", "-fa", refs.RELEASE, "-m", "nested", "other")
        with self.assertRaisesRegex(ValueError, "direct target"):
            refs.tag(self.sha)
        self.git("tag", "-fa", refs.RELEASE, "-m", "release", self.sha)
        self.assertEqual(refs.tag(self.sha), (self.git("rev-parse", dest), "release\n"))
        with self.assertRaises(ValueError):
            refs.tag("1" * 40)

    def test_rehearsal_without_tag_or_fetch(self):
        before = self.git("show-ref")
        with patch.object(refs, "_fetch", side_effect=AssertionError):
            oid, message = refs.rehearsal_tag(self.sha, "annotation\n")
        self.assertRegex(oid, r"^[0-9a-f]{40}$")
        self.assertEqual(message, "annotation\n")
        self.assertEqual(self.git("show-ref"), before)

    def test_invalid_revision_is_not_a_refspec(self):
        with (
            patch.object(refs, "_fetch", side_effect=AssertionError),
            self.assertRaises(ValueError),
            refs.evidence(self.sha + ":HEAD"),
        ):
            self.fail("unsafe refspec")
