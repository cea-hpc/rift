#
# Copyright (C) 2026 CEA
#

import errno
import hashlib
import os
import shutil
import tempfile
import time

from rift import RiftError
from rift.annex import Annex, is_pointer
from rift.annex.git_lfs import GitLFSAnnex
from rift.config import Config
from rift.run import run_command

from ..test_utils import RiftTestCase, make_temp_filename


def _run(*args):
    """Run a command and fail the test if it does not succeed."""
    res = run_command(list(args), live_output=False, capture_output=True)
    if res.returncode != 0:
        raise AssertionError(
            f"command failed: {' '.join(args)}\n{(res.err or '').strip()}"
        )
    return res


def _run_env(env, *args):
    """Run a command with a specific environment."""
    res = run_command(list(args), live_output=False, capture_output=True, env=env)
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

    def test_restore_unstaged_pointer(self):
        """Restoring an unstaged pointer fetches the object from the remote"""

        self.annex.push(self.source)
        self._user_commit_and_push()

        # Fresh clone: the object is only on the remote
        clone = os.path.join(self.tmpdir, "clone")
        env = dict(os.environ, GIT_LFS_SKIP_SMUDGE="1")
        _run_env(env, "git", "clone", "-q", self.origin, clone)
        os.chdir(clone)

        # Remove the pointer from the index so that it cannot be looked
        # up in the project: the restore uses the pointer file content
        cloned_source = os.path.join(clone, self.source_relpath)
        _run("git", "rm", "-q", "--cached", self.source_relpath)

        config = Config()
        config.set("set_annex", {"type": "git_lfs"})
        annex = Annex(config)

        dest = make_temp_filename()
        annex.get_by_path(cloned_source, dest)
        with open(dest, "rb") as fh:
            self.assertEqual(self.content, fh.read())
        os.remove(dest)
        os.chdir(self.project)

    def test_get(self):
        """Test get method"""

        self.annex.push(self.source)

        dest = make_temp_filename()
        self.annex.get(self.source_oid, dest)
        with open(dest, "rb") as fh:
            self.assertEqual(self.content, fh.read())
        os.remove(dest)

    def test_get_from_fresh_client(self):
        """A fresh clone of the project fetches objects like the CI"""

        self.annex.push(self.source)
        self._user_commit_and_push()

        # The CI clones the project without downloading the objects
        clone = os.path.join(self.tmpdir, "clone")
        env = dict(os.environ, GIT_LFS_SKIP_SMUDGE="1")
        _run_env(env, "git", "clone", "-q", self.origin, clone)

        # The source file of the clone is a pointer, restored on demand
        cloned_source = os.path.join(clone, self.source_relpath)
        self.assertTrue(is_pointer(cloned_source))
        os.chdir(clone)

        config = Config()
        config.set("set_annex", {"type": "git_lfs"})
        annex = Annex(config)

        dest = make_temp_filename()
        annex.get(self.source_oid, dest)
        with open(dest, "rb") as fh:
            self.assertEqual(self.content, fh.read())
        os.remove(dest)
        os.chdir(self.project)

    def test_get_missing_object(self):
        """Getting an object absent from the annex exits with ENOENT"""

        dest = make_temp_filename()
        try:
            with self.assertRaises(SystemExit) as ctx:
                self.annex.get("0" * 64, dest)
            self.assertEqual(errno.ENOENT, ctx.exception.code)
        finally:
            os.remove(dest)

    def test_get_unavailable_object(self):
        """Getting an object that cannot be fetched raises a RiftError"""

        self.annex.push(self.source)
        self._user_commit_and_push()

        clone = os.path.join(self.tmpdir, "clone")
        env = dict(os.environ, GIT_LFS_SKIP_SMUDGE="1")
        _run_env(env, "git", "clone", "-q", self.origin, clone)

        # The object is gone from the remote LFS storage
        shutil.rmtree(os.path.join(self.origin, "lfs"))

        os.chdir(clone)
        config = Config()
        config.set("set_annex", {"type": "git_lfs"})
        annex = Annex(config)

        dest = make_temp_filename()
        try:
            with self.assertRaises(RiftError):
                annex.get(self.source_oid, dest)
        finally:
            os.remove(dest)
            os.chdir(self.project)

    def test_get_with_restore_cache(self):
        """Objects are restored once from the annex then read from the cache"""

        self.annex.push(self.source)

        self.config.set("annex_restore_cache", os.path.join(self.tmpdir, "cache"))
        annex = Annex(self.config)

        # The first restore fetches the object from the pointer file
        # content and fills the restore cache, keyed by the oid
        dest = make_temp_filename()
        annex.get_by_path(self.source, dest)
        cached = os.path.join(self.tmpdir, "cache", self.source_oid)
        self.assertTrue(os.path.isfile(cached))
        with open(cached, "rb") as fh:
            self.assertEqual(self.content, fh.read())
        os.remove(dest)

        # The object is gone from the local store, so the next get can
        # only succeed through the restore cache
        os.unlink(self._store_object(self.source_oid))
        dest = make_temp_filename()
        annex.get(self.source_oid, dest)
        with open(dest, "rb") as fh:
            self.assertEqual(self.content, fh.read())
        os.remove(dest)

    def test_delete(self):
        """Delete is not supported and reports it"""

        with self.assertRaises(SystemExit) as ctx:
            self.annex.delete(self.source_oid)
        self.assertEqual(errno.ENOTSUP, ctx.exception.code)

    def test_list(self):
        """Test list method"""

        self.annex.push(self.source)

        before = time.time()
        self._user_commit_and_push()
        after = time.time()

        entries = list(self.annex.list())
        self.assertEqual(1, len(entries))

        oid, size, insertion_time, names = entries[0]
        self.assertEqual(self.source_oid, oid)
        self.assertEqual(len(self.content), size)
        self.assertTrue(int(before) <= insertion_time <= after)
        self.assertEqual([self.source_relpath], names)

    def test_list_git_lfs_failure(self):
        """list raises a RiftError when git-lfs cannot be run"""

        # Only expose git in PATH, so that git lfs is not found
        onlygit = os.path.join(self.tmpdir, "onlygit")
        os.mkdir(onlygit)
        os.symlink(shutil.which("git"), os.path.join(onlygit, "git"))

        path = os.environ["PATH"]
        os.environ["PATH"] = onlygit
        try:
            with self.assertRaises(RiftError):
                list(self.annex.list())
        finally:
            os.environ["PATH"] = path

    def test_backup(self):
        """Backup is not supported and reports it"""

        output = make_temp_filename()
        try:
            with self.assertRaises(SystemExit) as ctx:
                self.annex.set_annex.backup([self.source], output)
            self.assertEqual(errno.ENOTSUP, ctx.exception.code)
        finally:
            os.remove(output)
