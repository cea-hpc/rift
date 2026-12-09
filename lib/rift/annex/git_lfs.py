# Copyright (C) 2026 CEA
#
# This file is part of Rift project.
#
# This software is governed by the CeCILL license under French law and
# abiding by the rules of distribution of free software.  You can  use,
# modify and/ or redistribute the software under the terms of the CeCILL
# license as circulated by CEA, CNRS and INRIA at the following URL
# "http://www.cecill.info".
#
# As a counterpart to the access to the source code and  rights to copy,
# modify and redistribute granted by the license, users are provided only
# with a limited warranty  and  the software's author,  the holder of the
# economic rights,  and the successive licensors  have only  limited
# liability.
#
# In this respect, the user's attention is drawn to the risks associated
# with loading,  using,  modifying and/or developing or reproducing the
# software by the user in light of its specific status as free software,
# that may mean  that it is  complicated to manipulate,  and  that  also
# therefore means  that it is reserved for developers  and  experienced
# professionals having in-depth computer knowledge. Users are therefore
# encouraged to load and test the software's suitability as regards their
# requirements in conditions enabling the security of their systems and/or
# data to be ensured, and  more generally, to use, operate it in the same
# conditions as regards security.
#
# The fact that you are presently reading this means that you have had
# knowledge of the CeCILL license and that you accept its terms.
#

"""
Implementation of the Annex class for a Git LFS annex

Git and Git LFS commands are run through subprocesses: no Git LFS
module or library is available that is both maintained and complete.
"""

import errno
import logging
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile

from rift import RiftError
from rift.annex.generic_annex import GenericAnnex
from rift.annex.utils import (
    _LFS_POINTER_VERSION,
    parse_lfs_pointer,
    print_annex_tar_progress,
)
from rift.run import run_command

# The smudge filter must run without this variable set, to actually
# download the requested object, while every checkout operation keeps
# the working tree files as small pointers.
_SKIP_SMUDGE_ENV = "GIT_LFS_SKIP_SMUDGE"


class GitLFSAnnex(GenericAnnex):
    """
    Repository of binary files stored as Git LFS objects of the project
    repository, a git repository with LFS enabled.

    Pushing a source file runs the Git LFS clean filter on it: its
    content is stored in the local LFS store of the project repository,
    ready to be uploaded on the next 'git push' of the project, and
    the file is replaced by the LFS pointer referencing the object.
    Committing the pointer file and the .gitattributes entries Rift
    adds, like any other change of the project, stays the user's job.
    Objects are identified by their LFS oid, and getting one back runs
    the smudge filter, which downloads it from the LFS storage of the
    remote repository when it misses from the local store.
    """

    def __init__(self, _, address=None):
        if address is not None:
            raise RiftError(
                "the git_lfs annex takes no address: objects are hosted "
                "by the LFS storage of the project repository"
            )

        self._toplevel = None
        self._objectsdir = None
        self._lfs_ready = False

    def _get_toplevel(self):
        """
        Return the root of the project Git repository, whose LFS storage
        hosts the annex objects.
        """
        if self._toplevel is None:
            res = run_command(
                ["git", "rev-parse", "--show-toplevel"],
                live_output=False,
                capture_output=True,
            )
            if res.returncode != 0:
                raise RiftError(
                    "the git_lfs annex requires the project to be a Git "
                    f"repository: {(res.err or res.out or '').strip()}"
                )
            self._toplevel = os.path.abspath(res.out.strip())

        return self._toplevel

    def _run_git(self, args, check=True, skip_smudge=True):
        """
        Run a git command at the root of the project repository and
        return its result. Raise a RiftError on failure when check is
        set.
        """
        env = os.environ.copy()
        if skip_smudge:
            env[_SKIP_SMUDGE_ENV] = "1"
        else:
            env.pop(_SKIP_SMUDGE_ENV, None)

        res = run_command(
            ["git"] + args,
            live_output=False,
            capture_output=True,
            cwd=self._get_toplevel(),
            env=env,
        )

        if check and res.returncode != 0:
            raise RiftError(
                f"git {' '.join(args)} failed in git_lfs annex "
                f"{self._toplevel}: {(res.err or res.out or '').strip()}"
            )

        return res

    def _ensure_lfs(self):
        """
        Set up Git LFS in the project repository: the clean and smudge
        filters, and the pre-push hook uploading the objects of the
        commits pushed to the remote repository.
        """
        if not self._lfs_ready:
            self._run_git(["lfs", "install", "--local"], skip_smudge=False)
            self._lfs_ready = True

    def _is_tracked(self, relpath):
        """Return True if the given repository file is LFS-tracked."""
        res = self._run_git(["check-attr", "filter", "--", relpath])
        return res.out.rstrip("\n").endswith(": lfs")

    def _track(self, relpath):
        """Add the given repository file to the LFS-tracked ones."""
        self._run_git(["lfs", "track", f"/{relpath}"])

    def _get_objectsdir(self):
        """Return the local LFS store of the project repository."""
        if self._objectsdir is None:
            res = self._run_git(["rev-parse", "--git-dir"])
            gitdir = res.out.strip()
            if not os.path.isabs(gitdir):
                gitdir = os.path.join(self._get_toplevel(), gitdir)
            self._objectsdir = os.path.join(gitdir, "lfs", "objects")

        return self._objectsdir

    def _index_pointer(self, relpath):
        """
        Return the LFS pointer staged for the given repository file, or
        None when the file is not in the Git index.
        """
        res = self._run_git(["show", f":{relpath}"], check=False)
        if res.returncode != 0:
            return None

        return res.out

    def _find_pointer(self, oid):
        """
        Return an LFS pointer referencing the given object, or None when
        the project holds no such object.

        The pointer is read from the Git index of the project for the
        committed and staged files, and rebuilt from the local LFS store
        for the objects just pushed and not committed yet.
        """
        res = self._run_git(["lfs", "ls-files", "-l"], check=False)
        if res.returncode == 0:
            for line in res.out.splitlines():
                # Lines read "<oid> <marker> <path>"
                parts = line.split(None, 2)
                if len(parts) == 3 and parts[0] == oid:
                    pointer = self._index_pointer(parts[2])
                    if pointer is not None:
                        return pointer

        objectpath = os.path.join(self._get_objectsdir(), oid[:2], oid[2:4], oid)
        if os.path.isfile(objectpath):
            return (
                f"{_LFS_POINTER_VERSION}\n"
                f"oid sha256:{oid}\n"
                f"size {os.path.getsize(objectpath)}\n"
            )

        return None

    def _fetch_pointer(self, pointer, destpath):
        """
        Run the smudge filter on the given LFS pointer and write the
        object content at destpath. Return True on success, or False
        when the object cannot be fetched.
        """
        # The smudge filter must run for real: it is the one in charge of
        # downloading the object from the project LFS storage
        env = os.environ.copy()
        env.pop(_SKIP_SMUDGE_ENV, None)

        # Write the object content next to its final destination, so that
        # an existing destination is only replaced once the content has
        # been fetched.
        destpath = os.path.abspath(destpath)
        tmp_dir = tempfile.mkdtemp(prefix=".rift-lfs-", dir=os.path.dirname(destpath))
        pointer_file = os.path.join(tmp_dir, "pointer")
        content_file = os.path.join(tmp_dir, "content")
        pointer_bytes = pointer.encode("utf-8")
        with open(pointer_file, "wb") as fh:
            fh.write(pointer_bytes)

        try:
            # git lfs smudge reads a pointer file on its standard input
            # and writes the object content on its standard output. It
            # runs through subprocess because the shared command helper
            # only handles text outputs, while the object content is
            # binary.
            with open(pointer_file, "rb") as pin, open(content_file, "wb") as pout:
                proc = subprocess.run(
                    ["git", "lfs", "smudge", os.path.basename(destpath)],
                    cwd=self._get_toplevel(),
                    env=env,
                    stdin=pin,
                    stdout=pout,
                    stderr=subprocess.PIPE,
                    universal_newlines=True,
                    check=False,
                )

            # On download failure, git lfs smudge falls back to writing
            # the pointer file itself, with a successful exit code: make
            # sure not to hand out a pointer as annex content.
            with open(content_file, "rb") as fh:
                fallback = fh.read(len(pointer_bytes))
            if proc.returncode != 0 or (
                fallback == pointer_bytes
                and os.path.getsize(content_file) == len(pointer_bytes)
            ):
                logging.error(
                    "failed to fetch LFS object for %s: %s",
                    os.path.basename(destpath),
                    (proc.stderr or "").strip(),
                )
                return False

            shutil.move(content_file, destpath)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

        return True

    def get(self, identifier, destpath):
        """
        Get a file identified by identifier and copy it at destpath.

        The identifier is the oid of the LFS object, or the content of
        its pointer file.
        """
        pointer = identifier
        if parse_lfs_pointer(identifier) is None:
            pointer = self._find_pointer(identifier)
            if pointer is None:
                logging.info("object not found in git_lfs annex: %s", identifier)
                return False

        return self._fetch_pointer(pointer, destpath)

    def delete(self, identifier):
        """
        Remove a file from annex, whose ID is `identifier'

        Deleting an object is not supported: Git LFS provides no removal
        of objects from a remote storage, and the pointer files
        referencing them belong to the commits of the user's project.
        Removing a source means deleting its pointer file and committing
        the change, which stays the user's job.
        """
        logging.error(
            "Delete not supported for git_lfs annex: a simple rm of the "
            "pointer file and a git push works instead"
        )
        sys.exit(errno.ENOTSUP)

    def list(self):
        """
        Iterate over the LFS files of the project repository, returning
        for them: name, size and insertion time.
        """
        self._get_toplevel()

        res = self._run_git(["lfs", "ls-files", "-l"], check=False)
        if res.returncode != 0:
            return

        for line in res.out.splitlines():
            # Lines read "<oid> <marker> <path>"
            parts = line.split(None, 2)
            if len(parts) != 3:
                continue

            _oid, _marker, relpath = parts
            pointer = parse_lfs_pointer(self._index_pointer(relpath) or "")
            if pointer is None:
                logging.warning("file is not an LFS pointer: %s", relpath)
                continue

            _oid, size = pointer
            yield relpath, size, self._last_change_date(relpath), [relpath]

    def _last_change_date(self, relpath):
        """
        Return the date of the last commit of the project touching the
        given repository file, falling back to its modification time
        when it was never committed.
        """
        res = self._run_git(["log", "-1", "--format=%ct", "--", relpath], check=False)
        if res.returncode == 0 and res.out.strip():
            return int(res.out.strip())

        filepath = os.path.join(self._get_toplevel(), relpath)
        if os.path.exists(filepath):
            return os.path.getmtime(filepath)

        return 0

    def push(self, filepath, digest):
        """
        Copy file at `filepath' into this annex and return the content of
        the pointer file replacing the original one.

        The content is stored in the local LFS store of the project
        repository, and uploaded on the next 'git push' of the project:
        committing the pointer file stays the user's job.
        """
        toplevel = self._get_toplevel()
        self._ensure_lfs()

        relpath = os.path.relpath(os.path.abspath(filepath), toplevel)
        if not self._is_tracked(relpath):
            # Make git add and the checkouts run the LFS filters on the
            # source file; the .gitattributes entry is left uncommitted,
            # like the pointer file itself
            self._track(relpath)

        # git lfs clean reads the file content on its standard input,
        # stores the object in the local LFS store and writes the pointer
        # file on its standard output. It runs through subprocess because
        # the content is binary while the pointer is text.
        with open(filepath, "rb") as pin:
            proc = subprocess.run(
                ["git", "lfs", "clean"],
                cwd=toplevel,
                stdin=pin,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                universal_newlines=True,
                check=False,
            )

        if proc.returncode != 0 or parse_lfs_pointer(proc.stdout) is None:
            raise RiftError(
                f"failed to push {filepath} to the git_lfs annex: "
                f"{(proc.stderr or proc.stdout or '').strip()}"
            )

        return proc.stdout

    def backup(self, filelist, output_file):
        """
        Create a full backup of the given filelist to output_file, with
        the content of each source file archived under its path in the
        project repository.
        """
        toplevel = self._get_toplevel()

        # Manage progression
        total_packages = len(filelist)
        pkg_nb = 0

        # Fetch the objects next to the archive being built: they can be
        # large and the system temporary directory may have no room for
        # them
        output_dir = os.path.dirname(os.path.abspath(output_file))
        with tempfile.TemporaryDirectory(dir=output_dir) as tmp_dir:
            with tarfile.open(output_file, "w:gz") as tar:
                for _file in filelist:
                    with open(_file, encoding="utf-8") as fh:
                        pointer = fh.read()

                    if parse_lfs_pointer(pointer) is None:
                        raise RiftError(f"not an LFS pointer: {_file}")

                    arcname = os.path.relpath(os.path.abspath(_file), toplevel)
                    annex_file = os.path.join(tmp_dir, os.path.basename(_file))
                    if not self._fetch_pointer(pointer, annex_file):
                        raise RiftError(
                            f"failed to fetch {arcname} from git_lfs annex"
                        )

                    tar.add(annex_file, arcname=arcname)

                    print_annex_tar_progress(pkg_nb, total_packages)
                    pkg_nb += 1

        return output_file
