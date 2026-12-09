#
# Copyright (C) 2026 CEA
#

import hashlib
import os
import shutil
import tempfile

from rift import RiftError
from rift.annex import Annex, is_pointer
from rift.annex.git_lfs import GitLFSAnnex
from rift.config import Config
from rift.run import run_command

from ..test_utils import RiftTestCase


def _run(*args):
    """Run a command and fail the test if it does not succeed."""
    res = run_command(list(args), live_output=False, capture_output=True)
    if res.returncode != 0:
        raise AssertionError(
            f"command failed: {' '.join(args)}\n{(res.err or '').strip()}"
        )
    return res


class GitLFSAnnexTest(RiftTestCase):
    """Test class for the Git LFS annex."""

    def setUp(self):
        # The Git LFS annex relies on the git and git lfs commands
        try:
            res = run_command(
                ["git", "lfs", "version"], live_output=False, capture_output=True
            )
        except OSError:
            res = None
        if res is None or res.returncode != 0:
            self.skipTest("git and git-lfs are required for Git LFS annex tests")

        # The annex stores the objects in the LFS storage of the project
        # repository, pushed to a bare repository standing for the remote
        self.tmpdir = tempfile.mkdtemp(prefix="rift-test-lfs-")
        self.project = os.path.join(self.tmpdir, "project")
        self.origin = os.path.join(self.tmpdir, "origin.git")
        _run("git", "init", "-q", self.project)
        _run("git", "init", "--bare", "-q", self.origin)
        self._cwd = os.getcwd()
        os.chdir(self.project)
        _run("git", "config", "user.email", "test@localhost")
        _run("git", "config", "user.name", "Rift Tests")
        _run("git", "remote", "add", "origin", self.origin)

        # A git_lfs annex on the project repository
        self.config = Config()
        self.config.set("set_annex", {"type": "git_lfs"})
        self.annex = Annex(self.config)

        # A binary source file with a known content
        self.content = os.urandom(4096)
        self.source_relpath = "pkg/src.tar.gz"
        self.source = os.path.join(self.project, self.source_relpath)
        os.mkdir(os.path.dirname(self.source))
        with open(self.source, "wb") as fh:
            fh.write(self.content)
        self.source_oid = hashlib.sha256(self.content).hexdigest()

    def tearDown(self):
        os.chdir(self._cwd)
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _store_object(self, oid):
        """Return the path of an object in the local LFS store."""
        return os.path.join(
            self.project, ".git", "lfs", "objects", oid[:2], oid[2:4], oid
        )

    def _origin_object(self, oid):
        """Return the path of an object in the origin LFS storage."""
        return os.path.join(self.origin, "lfs", "objects", oid[:2], oid[2:4], oid)

    def _user_commit_and_push(self):
        """Commit the pending changes and push them, as the user does."""
        _run("git", "add", "-A")
        _run("git", "commit", "-q", "-m", "add sources")
        _run("git", "push", "-q", "-u", "origin", "HEAD")

    def test_init(self):
        """Test git_lfs annex initialization"""

        self.assertIsInstance(self.annex.set_annex, GitLFSAnnex)
        self.assertIsInstance(self.annex.staging_annex, GitLFSAnnex)

    def test_reject_address(self):
        """A git_lfs annex configured with an address is rejected"""

        config = Config()
        config.set("set_annex", {"type": "git_lfs", "address": "https://somewhere"})

        with self.assertRaises(RiftError):
            Annex(config)

    def test_push(self):
        """Test push method"""

        self.annex.push(self.source)

        # The source file has been replaced by an LFS pointer
        self.assertTrue(is_pointer(self.source))
        with open(self.source, encoding="utf-8") as fh:
            pointer = fh.read()
        self.assertIn(f"oid sha256:{self.source_oid}", pointer)
        self.assertIn(f"size {len(self.content)}", pointer)

        # The object is stored in the local LFS store of the project
        with open(self._store_object(self.source_oid), "rb") as fh:
            self.assertEqual(self.content, fh.read())

        # The source file is LFS-tracked through a .gitattributes entry
        res = _run("git", "check-attr", "filter", "--", self.source_relpath)
        self.assertIn("filter: lfs", res.out)

        # Nothing is committed: the user owns the commits of the project
        res = run_command(
            ["git", "rev-parse", "HEAD"], live_output=False, capture_output=True
        )
        self.assertNotEqual(0, res.returncode)

    def test_push_uploads_on_user_push(self):
        """The objects are uploaded when the user commits and pushes"""

        self.annex.push(self.source)
        self._user_commit_and_push()

        # The LFS object reached the storage of the origin repository
        self.assertTrue(os.path.isfile(self._origin_object(self.source_oid)))
        with open(self._origin_object(self.source_oid), "rb") as fh:
            self.assertEqual(self.content, fh.read())

    def test_restore(self):
        """Restore the content of a file previously pushed to the annex"""

        self.annex.push(self.source)
        self.assertTrue(is_pointer(self.source))

        self.annex.get_by_path(self.source, self.source)

        with open(self.source, "rb") as fh:
            self.assertEqual(self.content, fh.read())
