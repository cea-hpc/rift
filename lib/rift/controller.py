#
# Copyright (C) 2014-2024 CEA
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
# with a limited warranty  and the software's author,  the holder of the
# economic rights,  and the successive licensors  have only  limited
# liability.
#
# In this respect, the user's attention is drawn to the risks associated
# with loading,  using,  modifying and/or developing or reproducing the
# software by the user in light of its specific status of free software,
# that may mean  that it is complicated to manipulate,  and  that  also
# therefore means  that it is reserved for developers  and  experienced
# professionals having in-depth computer knowledge. Users are therefore
# encouraged to load and test the software's suitability as regards their
# requirements in conditions enabling the security of their systems and/or
# data to be ensured and,  more generally, to use and operate it in the
# same conditions as regards security.
#
# The fact that you are presently reading this means that you have had
# knowledge of the CeCILL license and that you accept its terms.
#
"""
Controler.py:
    Core package to manage rift actions
"""

import argparse
import logging
import os
import time
import urllib.parse
from operator import attrgetter

# Since pylint can not found rpm.error, disable this check
from rpm import error as RpmError  # pylint: disable=no-name-in-module

from rift import RiftError, __version__
from rift.annex import Annex, is_binary, is_pointer
from rift.auth import Auth
from rift.config import _DEFAULT_VARIANT, Config, Modules, Staff
from rift.container import ContainerArchive, ContainerFile
from rift.gerrit import Review
from rift.graph import PackagesDependencyGraph
from rift.mock import Mock
from rift.package import RIFT_SUPPORTED_FORMATS, ProjectPackages
from rift.patches import get_packages_from_patch
from rift.repository import ProjectArchRepositories, StagingRepository
from rift.repository.rpm import (
    ArchRepositoriesRPM,
    RepositoryHost,
)
from rift.rpm import RPM, Spec
from rift.sync import RepoSyncFactory
from rift.test_results import TestCase, TestResults
from rift.text_table import TextTable
from rift.threads import Job, RiftThread
from rift.utils import banner, message
from rift.vm import VM
from unidiff import parse_unidiff


def make_parser():
    """Create command line parser"""

    parser = argparse.ArgumentParser()
    # Generic options
    parser.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        help="increase output verbosity (twice for debug)",
    )
    parser.add_argument("--version", action="version", version=f"Rift {__version__}")

    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")

    # Create options
    subprs = subparsers.add_parser("create", help="create a new package")
    subprs.add_argument("name", metavar="PKGNAME", help="package name to be created")
    subprs.add_argument(
        "-m",
        "--module",
        dest="module",
        required=True,
        help="module name this package will belong to",
    )
    subprs.add_argument(
        "-r",
        "--reason",
        dest="reason",
        required=True,
        help="reason this package is added to project",
    )
    subprs.add_argument(
        "-o", "--origin", dest="origin", help="source of original package"
    )
    subprs.add_argument(
        "-t",
        "--maintainer",
        dest="maintainer",
        required=True,
        help="maintainer name from staff.yaml",
    )

    # Import options
    subprs = subparsers.add_parser("import", help="import a SRPM and create a package")
    subprs.add_argument("file", metavar="FILE", help="source RPM to import")
    subprs.add_argument(
        "-m",
        "--module",
        dest="module",
        required=True,
        help="module name this package will belong to",
    )
    subprs.add_argument(
        "-r",
        "--reason",
        dest="reason",
        required=True,
        help="reason this package is added to project",
    )
    subprs.add_argument(
        "-o", "--origin", dest="origin", help="source of original package"
    )
    subprs.add_argument(
        "-t",
        "--maintainer",
        dest="maintainer",
        required=True,
        help="maintainer name from staff.yaml",
    )

    # Reimport options
    subprs = subparsers.add_parser(
        "reimport", help="update an existing package with a SRPM"
    )
    subprs.add_argument("file", metavar="FILE", help="source RPM to import")
    subprs.add_argument(
        "-m", "--module", dest="module", help="module name this package will belong to"
    )
    subprs.add_argument(
        "-r", "--reason", dest="reason", help="reason this package is added to project"
    )
    subprs.add_argument(
        "-o", "--origin", dest="origin", help="source of original package"
    )
    subprs.add_argument(
        "-t", "--maintainer", dest="maintainer", help="maintainer name from staff.yaml"
    )

    # Check options
    subprs = subparsers.add_parser("check", help="verify various config file syntaxes")
    subprs.add_argument(
        "type",
        choices=["staff", "modules", "info", "spec", "containerfile"],
        metavar="CHKTYPE",
        help="type of check",
    )
    subprs.add_argument("-f", "--file", metavar="FILE", help="path of file to check")

    # Build options
    subprs = subparsers.add_parser("build", help="build package")
    subprs.add_argument(
        "packages", metavar="PACKAGE", nargs="*", help="package name to build"
    )
    subprs.add_argument(
        "-p", "--publish", action="store_true", help="publish package to repository"
    )
    subprs.add_argument(
        "-s",
        "--sign",
        action="store_true",
        help="sign built packages with GPG key (implies -p, --publish)",
    )
    subprs.add_argument(
        "-S",
        "--skip-deps",
        action="store_true",
        help="Skip automatic rebuild of reverse dependencies",
    )
    subprs.add_argument("--junit", metavar="FILENAME", help="write junit result file")
    subprs.add_argument(
        "--dont-update-repo",
        dest="updaterepo",
        action="store_false",
        help="do not update repository metadata when publishing a package",
    )
    subprs.add_argument(
        "-F",
        "--formats",
        nargs="+",
        choices=RIFT_SUPPORTED_FORMATS,
        help="restrict build to specific package formats",
    )
    subprs.add_argument(
        "-q", "--quiet", action="store_true", help="omit build output when it succeeds"
    )
    subprs.add_argument(
        "--seq",
        action="store_true",
        help=(
            "run one architecture and one variant at a time with live output "
            "(no parallel threads)"
        ),
    )

    # Sign options
    subprs = subparsers.add_parser("sign", help="Sign RPM package with GPG key.")
    subprs.add_argument(
        "packages", metavar="PACKAGE", nargs="*", help="package to sign."
    )

    # Test options
    subprs = subparsers.add_parser("test", help="execute package tests")
    subprs.add_argument(
        "packages", metavar="PACKAGE", nargs="*", help="package name to test"
    )
    subprs.add_argument(
        "--noquit", action="store_true", help="do not stop VM at the end"
    )
    subprs.add_argument("--noauto", action="store_true", help="do not run auto tests")
    subprs.add_argument("--junit", metavar="FILENAME", help="write junit result file")
    subprs.add_argument(
        "-F",
        "--formats",
        nargs="+",
        choices=RIFT_SUPPORTED_FORMATS,
        help="restrict tests to specific package formats",
    )
    subprs.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="omit tests output when they succeed",
    )
    subprs.add_argument(
        "--seq",
        action="store_true",
        help=(
            "run one architecture and one variant at a time with live output "
            "(no parallel threads)"
        ),
    )

    # Validate options
    subprs = subparsers.add_parser("validate", help="Fully validate package")
    subprs.add_argument(
        "packages", metavar="PACKAGE", nargs="*", help="package name to validate"
    )
    subprs.add_argument(
        "-s",
        "--sign",
        action="store_true",
        help="sign built packages with GPG key (implies -p, --publish)",
    )
    subprs.add_argument(
        "--noquit", action="store_true", help="do not stop VM at the end"
    )
    subprs.add_argument("--noauto", action="store_true", help="do not run auto tests")
    subprs.add_argument(
        "--notest",
        dest="test",
        action="store_false",
        default=True,
        help="do not run ANY tests",
    )
    subprs.add_argument("--junit", metavar="FILENAME", help="write junit result file")
    subprs.add_argument(
        "-p",
        "--publish",
        action="store_true",
        help="publish built package to repository",
    )
    subprs.add_argument(
        "-S",
        "--skip-deps",
        action="store_true",
        help="Skip automatic validation of reverse dependencies",
    )
    subprs.add_argument(
        "-F",
        "--formats",
        nargs="+",
        choices=RIFT_SUPPORTED_FORMATS,
        help="restrict validation to specific package formats",
    )
    subprs.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="omit validate output when it succeeds",
    )
    subprs.add_argument(
        "--seq",
        action="store_true",
        help=(
            "run one architecture and one variant at a time with live output "
            "(no parallel threads)"
        ),
    )

    # Validate diff
    subprs = subparsers.add_parser("validdiff")
    subprs.add_argument("patch", metavar="PATCH", type=argparse.FileType("r"))
    subprs.add_argument(
        "-s",
        "--sign",
        action="store_true",
        help="sign built packages with GPG key (implies -p, --publish)",
    )
    subprs.add_argument(
        "--noquit", action="store_true", help="do not stop VM at the end"
    )
    subprs.add_argument("--noauto", action="store_true", help="do not run auto tests")
    subprs.add_argument(
        "--notest",
        dest="test",
        action="store_false",
        default=True,
        help="do not run ANY tests",
    )
    subprs.add_argument("--junit", metavar="FILENAME", help="write junit result file")
    subprs.add_argument(
        "-p",
        "--publish",
        action="store_true",
        help="publish built packages to repository",
    )
    subprs.add_argument(
        "-F",
        "--formats",
        nargs="+",
        choices=RIFT_SUPPORTED_FORMATS,
        help="restrict validdiff to specific package formats",
    )
    subprs.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="omit validate diff output when it succeeds",
    )
    subprs.add_argument(
        "--seq",
        action="store_true",
        help=(
            "run one architecture and one variant at a time with live output "
            "(no parallel threads)"
        ),
    )

    # Annex options
    subprs = subparsers.add_parser("annex", help="Manipulate annex cache")

    subprs_annex = subprs.add_subparsers(dest="annex_cmd", title="possible commands")
    subsubprs_annex_backup = subprs_annex.add_parser(
        "backup", help="backup the annex to a tar.gz archive"
    )
    subsubprs_annex_backup.add_argument(
        "--output-file", metavar="PATH", required=False, help="annex backup output file"
    )

    subprs_annex.add_parser("list", help="list cache content")
    subsubprs = subprs_annex.add_parser("push", help="move a file into cache")
    subsubprs.add_argument(
        "files", metavar="FILENAME", nargs="+", help="file path to be move"
    )
    subsubprs = subprs_annex.add_parser(
        "restore", help="restore file content previously pushed to annex"
    )
    subsubprs.add_argument(
        "files", metavar="FILENAME", nargs="+", help="file path to be restored"
    )
    subsubprs = subprs_annex.add_parser("delete", help="remove a file from cache")
    subsubprs.add_argument("id", metavar="ID", help="digest ID to delete")
    subsubprs = subprs_annex.add_parser("get", help="Copy a file from cache")
    subsubprs.add_argument(
        "--id", metavar="DIGEST", required=True, help="digest ID to read"
    )
    subsubprs.add_argument(
        "--dest", metavar="PATH", required=True, help="destination path"
    )

    # Auth options
    subprs = subparsers.add_parser(
        "auth", help="Authenticate to an IDP for privileged actions"
    )

    # VM options
    subprs = subparsers.add_parser("vm", help="Manipulate VM process")
    subprs.add_argument("-a", "--arch", help="CPU architecture of the VM")
    subprs_vm = subprs.add_subparsers(dest="vm_cmd", title="possible commands")
    subsubprs = subprs_vm.add_parser("connect", help="connect to running VM")
    subsubprs.add_argument(
        "--noproxy",
        action="store_true",
        help="do not start the IDP repository proxy",
    )
    subsubprs = subprs_vm.add_parser("start", help="launch a new VM")
    subsubprs.add_argument(
        "--force",
        action="store_true",
        help="ignore local copy and force download of remote image",
    )
    subsubprs.add_argument(
        "--notemp",
        action="store_false",
        dest="tmpimg",
        default=True,
        help="modify the real VM image",
    )
    subprs_vm.add_parser("stop", help="stop the running VM")
    subprs_vm.add_parser("console", help="console of the running VM")
    subsubprs = subprs_vm.add_parser("cmd", help="run a command inside the VM")
    subsubprs.add_argument(
        "commandline", help="command line arguments", nargs=argparse.REMAINDER
    )
    subsubprs = subprs_vm.add_parser("copy", help="copy files with VM")
    subsubprs.add_argument("source", help="source files")
    subsubprs.add_argument("dest", help="destination files")
    subsubprs = subprs_vm.add_parser("build", help="build image of test VM")
    subsubprs.add_argument("--url", help="URL of base cloud image")
    subsubprs.add_argument(
        "--force",
        action="store_true",
        help="ignore cache and force download of cloud image",
    )
    subsubprs.add_argument(
        "-o", "--output", help="path of generated virtual machine image"
    )
    subsubprs.add_argument(
        "--deploy",
        action="store_true",
        help="deploy project image defined in configuration",
    )
    subsubprs.add_argument(
        "--keep",
        action="store_true",
        help="keep virtual machine alive in case of boot failure",
    )

    # Mock options
    subprs = subparsers.add_parser(
        "mock", help="run a command (or an interactive shell) in a Mock chroot"
    )
    subprs.add_argument("-a", "--arch", help="CPU architecture of the chroot")
    subprs_mock = subprs.add_subparsers(dest="mock_cmd", title="possible commands")
    subsubprs = subprs_mock.add_parser(
        "shell", help="interactive shell (no argument) or command in the chroot"
    )
    subsubprs.add_argument(
        "commandline", help="command line arguments", nargs=argparse.REMAINDER
    )

    # query
    subprs = subparsers.add_parser("query", help="Show packages metadata")
    subprs.add_argument(
        "packages", metavar="PACKAGE", nargs="*", help="package name to validate"
    )
    subprs.add_argument("--format", dest="fmt", help="Display format")
    subprs.add_argument(
        "--nospec", dest="spec", action="store_false", help="Don't load specfile info"
    )
    subprs.add_argument(
        "-H",
        "--no-header",
        dest="headers",
        action="store_false",
        help="Hide table headers",
    )
    subprs.add_argument(
        "-F",
        "--formats",
        nargs="+",
        choices=RIFT_SUPPORTED_FORMATS,
        help="Restrict query to specific package formats",
    )

    # Add changelog entry
    subprs = subparsers.add_parser("changelog", help="Add a new changelog entry")
    subprs.add_argument(
        "package", metavar="PACKAGE", help="package name to add changelog entry to"
    )
    subprs.add_argument(
        "-c", "--comment", metavar="COMMENT", required=True, help="Changelog comment"
    )
    subprs.add_argument(
        "-t", "--maintainer", dest="maintainer", help="maintainer name from staff.yaml"
    )
    subprs.add_argument(
        "--bump", dest="bump", action="store_true", help="also bump the release number"
    )
    subprs.add_argument(
        "-F",
        "--formats",
        nargs="+",
        choices=RIFT_SUPPORTED_FORMATS,
        help="restrict command to specific package formats",
    )

    # GitLab review
    subprs = subparsers.add_parser(
        "gitlab", add_help=False, help="Check specfiles for GitLab"
    )
    subprs.add_argument("--junit", metavar="FILENAME", help="write junit result file")
    subprs.add_argument("patch", metavar="PATCH", type=argparse.FileType("r"))

    # Gerrit review
    subprs = subparsers.add_parser(
        "gerrit", add_help=False, help="Make Gerrit automatic review"
    )
    subprs.add_argument("--change", help="Gerrit Change-Id", required=True)
    subprs.add_argument("--patchset", help="Gerrit patchset ID", required=True)
    subprs.add_argument(
        "-F",
        "--formats",
        nargs="+",
        choices=RIFT_SUPPORTED_FORMATS,
        help="restrict command to specific package formats",
    )
    subprs.add_argument("patch", metavar="PATCH", type=argparse.FileType("r"))

    # sync
    subprs = subparsers.add_parser("sync", help="Synchronize remote repositories")
    subprs.add_argument("-o", "--output", help="Synchronization output directory")
    subprs.add_argument(
        "-m",
        "--max-size",
        type=int,
        help="Max size authorized for the download of each file, in bytes",
    )
    subprs.add_argument(
        "-r",
        "--retries",
        type=int,
        default=0,
        help="Allowed retries when a package download failed",
    )
    subprs.add_argument(
        "-l",
        "--log-file",
        action="store_true",
        help="Log the sync process to a log file in the current directory",
    )
    subprs.add_argument(
        "repositories",
        metavar="REPOSITORY",
        nargs="*",
        help="repositories to synchronize (default: all)",
    )

    # graph
    subprs = subparsers.add_parser("graph", help="Draw graph of packages dependencies")
    subprs.add_argument(
        "--with-external",
        action="store_true",
        help="add project external dependencies in the graph",
    )
    subprs.add_argument(
        "--module", help="represent packages from this module in the graph"
    )
    subprs.add_argument(
        "-F",
        "--formats",
        nargs="+",
        choices=RIFT_SUPPORTED_FORMATS,
        help="restrict command to specific package formats",
    )
    subprs.add_argument(
        "packages",
        metavar="PACKAGE",
        nargs="*",
        help="packages to represent in the graph",
    )

    # Repo options
    subprs = subparsers.add_parser("repo", help="Manipulate project repositories")
    subprs_repo = subprs.add_subparsers(
        dest="repo_cmd", metavar="COMMAND", title="possible commands"
    )
    # Set required attribute after creation as required argument of
    # add_subparsers() is not supported before Python 3.7.
    subprs_repo.required = True
    subsubprs = subprs_repo.add_parser(
        "generate",
        help="generate a dnf/yum repository file from project configuration",
    )
    output_group = subsubprs.add_mutually_exclusive_group()
    output_group.add_argument(
        "-o",
        "--output",
        help="write the repository file to this path (default: stdout)",
    )
    output_group.add_argument(
        "-d",
        "--output-dir",
        help="write one <repository>.repo file per repository in this directory",
    )
    subsubprs.add_argument(
        "--arch",
        help=(
            "architecture used to resolve repositories "
            "(default: host architecture when the project supports it)"
        ),
    )
    subsubprs.add_argument(
        "-H",
        "--host",
        help=(
            "replacement host for declared repository URLs, "
            "as host, host:port, scheme://host, or scheme://host:port"
        ),
    )
    subsubprs.add_argument(
        "--token-proxy",
        help="base URL of a running repos-token-proxy, such as http://127.0.0.1:8765",
    )

    # Parse options
    return parser


def action_check(args, config):
    """Action for 'check' sub-commands."""

    if args.type == "staff":
        staff = Staff(config)
        staff.load(args.file or config.get("staff_file"))
        logging.info("Staff file is OK.")

    elif args.type == "modules":
        staff = Staff(config)
        staff.load(config.get("staff_file"))
        modules = Modules(config, staff)
        modules.load(args.file or config.get("modules_file"))
        logging.info("Modules file is OK.")

    elif args.type == "info":
        staff = Staff(config)
        staff.load(config.get("staff_file"))
        modules = Modules(config, staff)
        modules.load(config.get("modules_file"))

        if args.file is None:
            raise RiftError("You must specify a file path (-f)")

        # If the package supports multiple format, check only the first as
        # the info file is the name for all formats.
        pkg = ProjectPackages.get("dummy", config, staff, modules)[0]
        pkg.sourcesdir = "/"
        pkg.load_info(args.file)
        logging.info("Info file is OK.")

    elif args.type == "spec":
        if args.file is None:
            raise RiftError("You must specify a file path (-f)")

        arch = config.chroot_arch()
        mock = Mock(config, arch)
        repos = ProjectArchRepositories(config, arch).for_format("rpm")
        spec = Spec(args.file, mock, repos.all, config=config)
        spec.check()
        logging.info("Spec file is OK.")

    elif args.type == "containerfile":
        if args.file is None:
            raise RiftError("You must specify a file path (-f)")

        container_file = ContainerFile(config, args.file)
        container_file.check()
        logging.info("Containerfile is OK.")


def action_annex(args, config, staff, modules):
    """Action for 'annex' sub-commands."""
    annex = Annex(config)

    assert args.annex_cmd in ("backup", "list", "get", "push", "delete", "restore")
    if args.annex_cmd == "list":
        fmt = "%-32s %10s  %-18s %s"
        print(fmt % ("ID", "SIZE", "DATE", "FILENAMES"))
        print(fmt % ("--", "----", "----", "---------"))
        for filename, size, mtime, names in annex.list():
            try:
                timestr = time.strftime("%x %X", time.localtime(mtime))
                print(fmt % (filename, size, timestr, ",".join(names)))

            except TypeError:
                print(fmt % (filename, size, mtime, ",".join(names)))

    elif args.annex_cmd == "push":
        for srcfile in args.files:
            if is_pointer(srcfile):
                message(f"{srcfile}: already pointing to annex")
            elif is_binary(srcfile):
                annex.push(srcfile)
                message(f"{srcfile}: moved and replaced")
            else:
                message(f"{srcfile}: not binary, ignoring")

    elif args.annex_cmd == "restore":
        for srcfile in args.files:
            if is_pointer(srcfile):
                annex.get_by_path(srcfile, srcfile)
                message(f"{srcfile}: fetched from annex")
            else:
                message(f"{srcfile}: not an annex pointer, ignoring")

    elif args.annex_cmd == "delete":
        if annex.delete(args.id):
            message(f"{args.id} has been deleted")

    elif args.annex_cmd == "get":
        annex.get(args.id, args.dest)
        message(f"{args.dest} has been created")

    elif args.annex_cmd == "backup":
        message("Annex backup in progress...")
        output_file = annex.backup(
            ProjectPackages.list(config, staff, modules), args.output_file
        )

        message(f"Annex backup is available here: {output_file}")


def action_auth(config):
    """Action for 'auth' sub-commands."""
    auth_obj = Auth(config)

    if auth_obj.authenticate():
        msg = "succesfully authenticated"

        t = auth_obj.state.s3_expiration_str()
        if t != "":
            msg += f"; token expires in {t}"
        else:
            msg += "; token expiration time is unknown"

        message(msg)
    else:
        message("error: authentication failed")


def _validate_pkg_variant(args, pkg, arch, staging, variant):
    """
    Build, test, and optionally publish one package variant; return results.
    """
    results = TestResults()
    pkg_arch = pkg.for_arch(arch, variant=variant)
    case = TestCase("build", pkg.name, variant, arch, pkg.format)

    try:
        now = time.time()
        pkg_arch.build(sign=args.sign, staging=staging)
    except RiftError as ex:
        logging.error("%s build failure: %s", pkg.format, str(ex))
        results.add_failure(case, time.time() - now, err=str(ex))
        return results

    results.add_success(case, time.time() - now)

    # Publish package in staging environment for testing
    pkg_arch.publish(staging=staging)

    pkg_results = None
    # Check tests
    if args.test:
        pkg_results = pkg_arch.test(
            noauto=args.noauto,
            staging=staging,
            noquit=args.noquit,
        )
        results.extend(pkg_results)

    # Also publish on working repo if requested
    # XXX: All packages should be published when all of them have been validated
    if (pkg_results is None or pkg_results.global_result) and args.publish:
        pkg_arch.publish(sign=args.sign)

    # Clean build environment
    pkg_arch.clean(noquit=args.noquit)
    return results


def _run_pkg_matrix(args, pkg, archs, stagings, worker, action):
    """
    Run worker for each supported (arch, variant) on a loaded package.

    One Job is created per pair. When not --seq, each job runs in a RiftThread
    named after the job ``{action}-{arch}-{variant}`` (e.g. build-x86_64-main).
    """
    results = TestResults()

    # Compute list of (arch, variant) jobs to run.
    jobs = []
    for arch in archs:
        if not pkg.supports_arch(arch):
            logging.info(
                "Skipping %s on architecture %s not supported by %s package %s",
                "validation" if action == "validate" else action,
                arch,
                pkg.format,
                pkg.name,
            )
            continue
        for variant in pkg.variants:
            jobs.append(
                Job(action, worker, args, pkg, arch, variant, stagings.get(arch))
            )

    if not jobs:
        return results

    # Run jobs sequentially if --seq option is used
    if getattr(args, "seq", False):
        for job in jobs:
            results.extend(job.run())
        return results

    # Run jobs in parallel threads otherwise
    threads = [RiftThread(job) for job in jobs]
    for thread in threads:
        message(f"Starting {action} thread {thread.name}")
        thread.start()
    for thread in threads:
        thread.join()
        results.extend(thread.results)
        if not getattr(args, "quiet", False) or not thread.results.global_result:
            banner(f"{action.capitalize()} thread {thread.name} output:")
            print(thread.output.getvalue(), end="")
    return results


def vm_build(config, vm, args):
    """Build VM image."""
    if not args.deploy and args.output is None:
        raise RiftError("Either --deploy or -o,--output option must be used")
    if args.deploy and args.output is not None:
        raise RiftError("Both --deploy and -o,--output options cannot be used together")
    if args.deploy:
        if vm.image_is_remote():
            raise RiftError(
                "Cannot build VM image with remote image URL and --deploy option, "
                "-o, --output option must be used"
            )
        output = vm.image_local
    else:
        output = args.output

    vm_source_url = ""
    if args.url is not None:
        vm_source_url = args.url

    elif "image_source" in config.get(args.arch)["vm"]:
        vm_source_url = config.get(args.arch)["vm"]["image_source"]

    else:
        raise RiftError(
            "VM source image must be specified with --url or 'image_source'"
            "in project.conf"
        )

    logging.debug("Using %s as VM source URL", vm_source_url)

    message(f"Building new vm image {output}")
    vm.build(vm_source_url, args.force, args.keep, output)
    banner(f"New vm image {output} is ready")
    return 0


def remove_packages(config, args, pkgs_to_remove, arch):
    """
    If publish arg is enabled and working_repo is defined, remove packages
    deleted by patch that are present in this working_repo.
    """
    repos = ProjectArchRepositories(config, arch)

    if not args.publish or not repos.can_publish():
        return

    for pkg in pkgs_to_remove:
        repos.delete_matching(pkg.name)


def action_vm(args, config):
    """Action for 'vm' sub-commands."""

    ret = 1

    assert args.vm_cmd in (
        "connect",
        "console",
        "start",
        "stop",
        "cmd",
        "copy",
        "build",
    )
    supported_archs = config.get("arch")
    if args.arch is None:
        # If --arch argument is not set and there is more than one supported
        # architecture, raise error to ask user to set the argument. If only one
        # architecture is supported, use this architecture by default.
        if len(supported_archs) > 1:
            raise RiftError(
                "VM architecture must be defined with --arch argument "
                f"(possible values: {', '.join(supported_archs)})"
            )
        args.arch = supported_archs[0]
    if args.arch not in config.get("arch"):
        raise RiftError(f"Project does not support architecture '{args.arch}'")
    vm = VM(config, args.arch)
    if args.vm_cmd == "connect":
        ret = vm.connect(proxy=not args.noproxy)
    elif args.vm_cmd == "console":
        ret = vm.console()
    elif args.vm_cmd == "cmd":
        ret = vm.cmd(" ".join(args.commandline), options=None).returncode
    elif args.vm_cmd == "copy":
        ret = vm.copy(args.source, args.dest)
    elif args.vm_cmd == "start":
        vm.tmpmode = args.tmpimg
        if vm.start(args.force):
            message("VM started. Use: rift vm connect")
            ret = 0
    elif args.vm_cmd == "stop":
        ret = vm.cmd("poweroff").returncode
    elif args.vm_cmd == "build":
        ret = vm_build(config, vm, args)
    return ret


def action_mock(args, config):
    """Action for 'mock' sub-commands."""

    if args.mock_cmd is None:
        raise RiftError("Mock command must be defined (possible values: shell)")

    arch = args.arch or config.chroot_arch()
    if arch not in config.get("arch"):
        raise RiftError(f"Project does not support architecture '{arch}'")

    command = " ".join(args.commandline) or None

    mock = Mock(config, arch, config.get("version"))
    repos = ProjectArchRepositories(config, arch).for_format("rpm").all
    return mock.chroot(repos, command).returncode


def _build_pkg_variant(args, pkg, arch, staging, variant):
    """
    Build one package variant on an architecture and return results.
    """
    results = TestResults()
    pkg_arch = pkg.for_arch(arch, variant=variant)
    case = TestCase("build", pkg.name, variant, arch, pkg.format)

    build_success = True
    now = time.time()
    try:
        pkg_arch.build(sign=args.sign, staging=staging)
    except RiftError as ex:
        logging.error("%s build failure: %s", pkg.format, str(ex))
        results.add_failure(case, time.time() - now, err=str(ex))
        build_success = False
    else:
        results.add_success(case, time.time() - now)

    if not build_success:
        pkg_arch.clean()
        return results

    # If defined, publish in staging repository
    if staging:
        message("Publishing packages in staging repository...")
        pkg_arch.publish(staging=staging)

    # Publish
    if args.publish:
        pkg_arch.publish(updaterepo=args.updaterepo, sign=args.sign)
    else:
        logging.info("Skipping publication")

    # Clean build environment
    pkg_arch.clean()
    return results


def action_build(args, config):
    """Action for 'build' command."""

    # Option --sign implies --publish.
    if args.sign:
        args.publish = True

    # Check working repo is properly defined if publish arg is used or raise
    # RiftError
    if args.publish and config.get("working_repo") is None:
        raise RiftError("Cannot publish if 'working_repo' is undefined")

    results = TestResults("build")

    staff, modules = staff_modules(config)
    pkgs = get_packages_to_build(config, staff, modules, args)
    logging.info(
        "Ordered list of packages to build: %s", str([pkg.name for pkg in pkgs])
    )

    archs = config.get("arch")

    # Initialize staging repositories for all architectures if necessary.
    stagings = {}
    if config.get("dependency_tracking") and not args.skip_deps:
        stagings = {arch: StagingRepository(config) for arch in archs}

    try:
        for pkg in pkgs:
            if args.formats and pkg.format not in args.formats:
                logging.info(
                    "Skipping build of %s package %s due to restriction on "
                    "package formats",
                    pkg.format,
                    pkg.name,
                )
                continue

            case = TestCase("build", pkg.name, _DEFAULT_VARIANT, archs[0], pkg.format)
            now = time.time()
            try:
                pkg.load()
            except RiftError as ex:
                logging.error("Unable to load %s package: %s", pkg.format, str(ex))
                results.add_failure(case, time.time() - now, err=str(ex))
                continue

            results.extend(
                _run_pkg_matrix(
                    args,
                    pkg,
                    archs,
                    stagings,
                    _build_pkg_variant,
                    "build",
                )
            )
    finally:
        # Delete all staging repositories.
        for staging in stagings.values():
            staging.delete()

    banner("All packages processed on all architectures")

    if len(results) > 1:
        print(results.summary())

    if getattr(args, "junit", False):
        logging.info("Writing test results in %s", args.junit)
        results.junit(args.junit)

    if not results.global_result:
        return 2
    return 0


def action_sign(args, config):
    """Action for 'sign' command."""
    for package in args.packages:
        if package.endswith(".rpm"):
            banner(f"Signing RPM package {package} with GPG key")
            rpm = RPM(package, config)
            rpm.sign()
        elif package.endswith(".tar"):
            banner(f"Signing OCI archive {package} with GPG key")
            container_archive = ContainerArchive(config, package)
            container_archive.sign()
    return 0


def _test_pkg_variant(args, pkg, arch, _, variant):
    """
    Test one package variant on an architecture and return results.
    """
    return pkg.for_arch(arch, variant=variant).test(
        noauto=args.noauto, noquit=args.noquit
    )


def action_test(args, config):
    """Action for 'test' command."""
    staff, modules = staff_modules(config)
    results = TestResults("test")
    archs = config.get("arch")

    # Test package on all project supported architectures
    for pkg in ProjectPackages.list(config, staff, modules, args.packages):
        # Skip package if format is not selected by user
        if args.formats and pkg.format not in args.formats:
            logging.info(
                "Skipping tests %s package %s due to restriction on package formats",
                pkg.format,
                pkg.name,
            )
            continue

        # Load package and report possible failure
        now = time.time()
        try:
            pkg.load()
        except RiftError as ex:
            # Create a dummy parse test case to report this error
            # specifically. When parsing succeeds, this test case is not
            # reported in test results.
            case = TestCase("load", pkg.name, _DEFAULT_VARIANT, archs[0], pkg.format)
            logging.error("Unable to load %s package: %s", pkg.format, str(ex))
            results.add_failure(case, time.time() - now, err=str(ex))
            continue  # skip current package

        results.extend(_run_pkg_matrix(args, pkg, archs, {}, _test_pkg_variant, "test"))

    if getattr(args, "junit", False):
        logging.info("Writing test results in %s", args.junit)
        results.junit(args.junit)

    if len(results) > 1:
        print(results.summary())

    if results.global_result:
        banner("Test suite SUCCEEDED")
        return 0
    banner("Test suite FAILED!")
    return 2


def _validate_pkgs(config, args, pkgs):
    """
    Validate packages in dependency order; for each package run every
    architecture and variant before moving to the next package.
    """
    results = TestResults("validate")
    archs = config.get("arch")

    # Check if working repository is defined for all architectures supported by the
    # project.
    for arch in archs:
        repos = ProjectArchRepositories(config, arch)
        if args.publish and not repos.can_publish():
            raise RiftError("Cannot publish if 'working_repo' is undefined")

    # Initialize staging repositories for all architectures.
    stagings = {arch: StagingRepository(config) for arch in archs}
    try:
        for pkg in pkgs:
            if args.formats and pkg.format not in args.formats:
                logging.info(
                    "Skipping validation of %s package %s due to restriction on "
                    "package formats",
                    pkg.format,
                    pkg.name,
                )
                continue

            case = TestCase("build", pkg.name, _DEFAULT_VARIANT, archs[0], pkg.format)
            now = time.time()
            try:
                pkg.load()
            except RiftError as ex:
                logging.error("Unable to load %s package: %s", pkg.format, str(ex))
                results.add_failure(case, time.time() - now, err=str(ex))
                continue

            banner(f"Checking {pkg.format} package '{pkg.name}'")

            now = time.time()
            try:
                pkg.check()
            except RiftError as ex:
                logging.error(
                    "Static analysis of %s package failed: %s", pkg.format, str(ex)
                )
                results.add_failure(case, time.time() - now, err=str(ex))
                continue

            results.extend(
                _run_pkg_matrix(
                    args,
                    pkg,
                    archs,
                    stagings,
                    _validate_pkg_variant,
                    "validate",
                )
            )
    finally:
        # Delete all staging repositories.
        for staging in stagings.values():
            staging.delete()

    return results


def action_validate(args, config):
    """Action for 'validate' command."""

    # Option --sign implies --publish.
    if args.sign:
        args.publish = True

    staff, modules = staff_modules(config)
    pkgs = get_packages_to_build(config, staff, modules, args)
    logging.info(
        "Ordered list of packages to validate: %s", str([pkg.name for pkg in pkgs])
    )

    results = _validate_pkgs(config, args, pkgs)

    banner("All packages checked on all architectures")

    if getattr(args, "junit", False):
        logging.info("Writing test results in %s", args.junit)
        results.junit(args.junit)

    if len(results) > 1:
        print(results.summary())

    if results.global_result:
        banner("Test suite SUCCEEDED")
        return 0
    banner("Test suite FAILED!")
    return 2


def action_validdiff(args, config):
    """Action for 'validdiff' command."""

    # Option --sign implies --publish.
    if args.sign:
        args.publish = True

    staff, modules = staff_modules(config)
    # Get updated and removed packages from patch
    (updated, removed) = get_packages_from_patch(
        args.patch, config=config, modules=modules, staff=staff
    )

    results = _validate_pkgs(config, args, updated)

    if getattr(args, "junit", False):
        logging.info("Writing test results in %s", args.junit)
        results.junit(args.junit)

    if len(results) > 1:
        print(results.summary())

    if results.global_result:
        rc = 0
        banner("Test suite SUCCEEDED")
    else:
        rc = 1
        banner("Test suite FAILED!")

    # Remove from working repository packages detected as removed in patch for
    # all architectures supported by the project.
    for arch in config.get("arch"):
        remove_packages(config, args, removed, arch)

    return rc


def action_gitlab(args, config, staff, modules):
    """Review a patchset for GitLab (specfiles)"""

    results = TestResults("gitlab")

    # Parse matching diff and specfiles in it
    for f in parse_unidiff(args.patch):
        path = f.path
        names = path.split(os.path.sep)
        if names[0] == config.get("packages_dir"):
            pkgs = ProjectPackages.get(names[1], config, staff, modules)
            for pkg in pkgs:
                if os.path.abspath(path) == pkg.buildfile and not f.is_deleted_file:
                    now = time.time()
                    case = TestCase(
                        "check",
                        pkg.name,
                        _DEFAULT_VARIANT,
                        config.chroot_arch(),
                        pkg.format,
                    )
                    try:
                        pkg.load()
                        pkg.check()
                    except RiftError as ex:
                        logging.error(str(ex))
                        results.add_failure(case, time.time() - now, err=str(ex))
                    else:
                        results.add_success(case, time.time() - now)

    if getattr(args, "junit", False):
        logging.info("Writing test results in %s", args.junit)
        results.junit(args.junit)

    if len(results) > 1:
        print(results.summary())

    if results.global_result:
        banner("Test suite SUCCEEDED")
        return 0
    banner("Test suite FAILED!")
    return 1


def action_gerrit(args, config, staff, modules):
    """Review a patchset for Gerrit (specfiles)"""

    review = Review()

    # Parse matching diff and specfiles in it
    for patchedfile in parse_unidiff(args.patch):
        filepath = patchedfile.path
        names = filepath.split(os.path.sep)
        if names[0] == config.get("packages_dir"):
            pkgs = ProjectPackages.get(names[1], config, staff, modules)
            for pkg in pkgs:
                # Skip package if format is not selected by user
                if args.formats and pkg.format not in args.formats:
                    logging.info(
                        "Skipping gerrit review on %s package %s due to "
                        "restriction on package formats",
                        pkg.format,
                        pkg.name,
                    )
                    continue
                if (
                    filepath == os.path.relpath(pkg.buildfile)
                    and not patchedfile.is_deleted_file
                ):
                    pkg.load()
                    try:
                        pkg.analyze(review, pkg.dir)
                    except NotImplementedError:
                        logging.info(
                            "Skipping package format %s which does "
                            "not support static analysis",
                            pkg.format,
                        )

    # Push review
    review.msg_header = "rift static analysis"
    review.push(config, args.change, args.patchset)


def action_sync(args, config):
    """Action for 'sync' command."""
    synchronized_sources = []

    # If output is set in command line arguments, use it or use sync_output
    # configuration parameter as default value.
    if args.output:
        output = args.output
        max_size = args.max_size
        retries = args.retries
        enable_log_file = args.log_file
    else:
        output = config.get("sync_output")
        max_size = None
        retries = 0
        enable_log_file = False
    if output is None:
        raise RiftError(
            "Synchronization output directory must be defined with "
            "sync_output parameter in Rift configuration or -o, --output "
            "command line option to synchronize repositories"
        )
    # Check output directory exists or can be created.
    output = os.path.expanduser(output)
    if not os.path.exists(output):
        try:
            os.mkdir(output)
        except FileNotFoundError as exc:
            raise RiftError(
                "Unable to create repositories synchronization directory "
                f"{output}, parent directory {os.path.dirname(output)} does "
                "not exist."
            ) from exc
    for arch in config.get("arch"):
        for name, repo in config.get("repos", default={}, arch=arch).items():
            if args.repositories and name not in args.repositories:
                logging.info(
                    "%s: Skipping repository %s not selected by user",
                    arch,
                    name,
                )
                continue
            sync = repo.get("sync")
            if sync is None:
                logging.warning(
                    "%s: Skipping repository %s: no synchronization parameters found",
                    arch,
                    name,
                )
                continue
            # Use repo URL as fallback source when source is not defined in
            # sync config.
            if sync.get("source") is None:
                logging.debug(
                    "Using repository URL %s as synchronization source", repo.get("url")
                )
                sync["source"] = repo.get("url")
            synchronizer = RepoSyncFactory.get(
                config, name, output, sync, max_size, retries, enable_log_file, arch
            )
            if synchronizer.source in synchronized_sources:
                logging.debug(
                    "Skipping already synchronized source %s",
                    synchronizer.source.geturl(),
                )
                continue
            synchronized_sources.append(synchronizer.source)
            banner(
                f"{arch}: Synchronizing repository {name}: "
                f"{synchronizer.source.geturl()}"
            )
            synchronizer.run()


def action_changelog(args, config):
    """Action for 'changelog' command."""
    staff, modules = staff_modules(config)
    if args.maintainer is None:
        raise RiftError("You must specify a maintainer")

    pkgs = ProjectPackages.get(args.package, config, staff, modules)
    package_found = False
    for pkg in pkgs:
        # Skip package if format is not selected by user
        if args.formats and pkg.format not in args.formats:
            logging.info(
                "Skipping changelog update on %s package %s due to restriction "
                "on package formats",
                pkg.format,
                pkg.name,
            )
            continue

        pkg.load()
        try:
            pkg.add_changelog_entry(args.maintainer, args.comment, args.bump)
            package_found = True
        except NotImplementedError:
            logging.info(
                "Skipping package format %s which does not support changelog",
                pkg.format,
            )

    if not package_found:
        logging.error(
            "Unable to find package %s with changelog to update", args.package
        )
        return 1

    return 0


def action_graph(args, config, staff, modules):
    """Action for 'graph' command."""
    # Build dependency graph with all selected packages and generate graphviz
    # representation of this graph.
    PackagesDependencyGraph.from_project(config, staff, modules, args.format).draw(
        args.with_external, get_packages_in_graph(args, config, staff, modules)
    )
    return 0


def get_packages_in_graph(args, config, staff, modules):
    """
    Return the list of packages to represent in the graph depending on the
    arguments.
    """
    if args.module:
        # If module arg is set by user, search for all packages in this module.
        if args.module not in modules:
            raise RiftError(f"Invalid module name {args.module}")
        packages = []
        for pkg in ProjectPackages.list(config, staff, modules, args.packages):
            pkg.load()
            # Checks package respects module filter and avoid duplicate names
            # that could be caused by packages in multiple formats.
            if pkg.module == args.module and pkg.name not in packages:
                packages.append(pkg.name)
        return packages
    # Else (module arg undefined), use packages args (possibly empty, ie.
    # all packages are selected eventually).
    return args.packages


def action_create_import(args, config):
    """Action for 'create', 'import' and 'reimport' commands."""
    if args.command == "create":
        pkgname = args.name
    elif args.command in ("import", "reimport"):
        rpm = RPM(args.file, config)
        if not rpm.is_source:
            raise RiftError(f"{args.file} is not a source RPM")
        pkgname = rpm.name
    else:
        raise RiftError(f"Unsupported command {args.command} for action_create_import")

    if args.maintainer is None:
        raise RiftError("You must specify a maintainer")

    staff, modules = staff_modules(config)

    # Resolve the module name case-insensitively to its canonical spelling
    # in modules.yaml, so package metadata uses the project spelling.
    if args.module:
        args.module = modules.canonical_name(args.module)

    pkgs = ProjectPackages.get(pkgname, config, staff, modules)

    for pkg in pkgs:
        if args.command == "reimport":
            pkg.load()

        if args.module:
            pkg.module = args.module
        if args.maintainer not in pkg.maintainers:
            pkg.maintainers.append(args.maintainer)
        if args.reason:
            pkg.reason = args.reason
        if args.origin:
            pkg.origin = args.origin

        pkg.check_info()

        if args.command in ("create", "import"):
            # Write package metadata file only with create and import commands.
            # Do not overwrite the file with reimport because it may discard
            # metadata for other formats.
            pkg.write()
            message(f"Package '{pkg.name}' has been created")

        if args.command in ("import", "reimport"):
            rpm.extract_srpm(pkg.dir, pkg.sourcesdir)
            message(f"Package '{pkg.name}' has been {args.command}ed")

    return 0


def action_query(args, config):
    """Action for 'query' command."""
    staff, modules = staff_modules(config)
    pkglist = sorted(
        ProjectPackages.list(config, staff, modules, args.packages),
        key=attrgetter("name"),
    )

    tbl = TextTable()
    tbl.fmt = (
        args.fmt
        or "%name %module %maintainers %format %version %release %modulemanager"
    )
    tbl.show_header = args.headers
    tbl.color = True

    supported_keys = set(
        (
            "name",
            "module",
            "origin",
            "reason",
            "format",
            "tests",
            "version",
            "arch",
            "release",
            "changelogname",
            "changelogtime",
            "maintainers",
            "modulemanager",
            "buildrequires",
        )
    )
    diff_keys = set(tbl.pattern_fields()) - supported_keys
    if diff_keys:
        raise RiftError(
            f"Unknown placeholder(s): {', '.join(diff_keys)} "
            f"(supported keys are: {', '.join(supported_keys)})"
        )

    for pkg in pkglist:
        # Skip package if format is not selected by user
        if args.formats and pkg.format not in args.formats:
            logging.info(
                "Skipping query %s package %s due to restriction on package formats",
                pkg.format,
                pkg.name,
            )
            continue

        logging.debug("Loading package %s", pkg.name)
        try:
            pkg.load()
        except RiftError as exp:
            logging.error("%s: %s", pkg.name, str(exp))
            continue

        # Represent changelog time if defined on package.
        if pkg.changelog_time:
            date = str(time.strftime("%Y-%m-%d", time.localtime(pkg.changelog_time)))
        else:
            date = None
        modulemanager = staff.get(modules.get(pkg.module).get("manager")[0])
        tbl.append(
            {
                "name": pkg.name,
                "module": pkg.module,
                "origin": pkg.origin,
                "reason": pkg.reason,
                "format": pkg.format,
                "tests": str(len(list(pkg.tests()))),
                "version": pkg.version,
                "arch": pkg.arch,
                "release": pkg.release,
                "changelogname": pkg.changelog_name,
                "changelogtime": date,
                "buildrequires": pkg.buildrequires,
                "modulemanager": modulemanager["email"],
                "maintainers": ", ".join(pkg.maintainers),
            }
        )
    print(tbl)

    return 0


def get_packages_to_build(config, staff, modules, args):
    """
    Return ordered list of Packages to build. If dependency_tracking is disabled
    in project configuration or --skip-deps arguments is set, only the list of
    packages in arguments is selected. Else, this function builds a dependency
    graph of all packages in the project to determine the list of packages that
    reverse depends on the list of packages in arguments, recursively.
    """
    if not config.get("dependency_tracking") or args.skip_deps:
        return list(ProjectPackages.list(config, staff, modules, args.packages))

    # Build dependency graph with all projects packages.
    graph = PackagesDependencyGraph.from_project(config, staff, modules)

    result = []

    def result_position(new_build_requirements):
        """
        Return the index of the first package in result that appear as a build
        requirement in new_build_requirements
        """
        for build_requirement in new_build_requirements:
            for index, package in enumerate(result):
                if build_requirement.package == package:
                    return index
        return -1

    for pkg in ProjectPackages.list(config, staff, modules, args.packages):
        required_builds = graph.solve(pkg)
        for index, required_build in enumerate(required_builds):
            if required_build.package in result:
                continue
            # Search the position in result before all its own reverse
            # dependencies.
            position = result_position(required_builds[index + 1 :])
            logging.info(
                "Package %s:%s must be built: %s",
                required_build.package.format,
                required_build.package.name,
                required_build.reasons,
            )
            # No position constraint in result, just append the package at the
            # end. Else insert at the right position.
            if position == -1:
                result.append(required_build.package)
            else:
                result.insert(position, required_build.package)
    return result


def staff_modules(config):
    """
    Return tuple with staff and modules objects.
    """
    staff = Staff(config)
    staff.load(config.get("staff_file"))

    modules = Modules(config, staff)
    modules.load(config.get("modules_file"))

    return staff, modules


def parse_host(value):
    """
    Parse a --host value into a RepositoryHost.

    The value is [scheme://]host[:port]. scheme is None when the value does not set one.
    port is None when the value does not set one.
    """
    host_form = "expected host, host:port, scheme://host, or scheme://host:port"
    if "://" in value:
        parts = urllib.parse.urlsplit(value)
    else:
        if any(char in value for char in "/?#@"):
            raise RiftError(f"Invalid host '{value}': expected no path")
        parts = urllib.parse.urlsplit(f"//{value}")
    if parts.path not in ("",):
        raise RiftError(f"Invalid host '{value}': expected no path")
    if parts.query or parts.fragment or parts.username or parts.password:
        raise RiftError(f"Invalid host '{value}': {host_form}")
    if not parts.hostname or ("://" in value and not parts.scheme):
        raise RiftError(f"Invalid host '{value}': {host_form}")
    try:
        port = parts.port
    except ValueError as err:
        raise RiftError(f"Invalid host '{value}': {host_form}") from err
    scheme = parts.scheme if "://" in value else None
    return RepositoryHost(scheme, parts.hostname, port)


def parse_token_proxy(value):
    """
    Parse a --token-proxy value.

    The value must be an http URL with a host and no path other than /.
    """
    parts = urllib.parse.urlsplit(value)
    if parts.scheme != "http" or not parts.hostname:
        raise RiftError(
            f"Invalid token proxy URL '{value}': expected an http URL with a host"
        )
    if parts.path not in ("", "/"):
        raise RiftError(
            f"Invalid token proxy URL '{value}': expected no path other than /"
        )
    if parts.query or parts.fragment or parts.username or parts.password:
        raise RiftError(
            f"Invalid token proxy URL '{value}': expected no user info, query, "
            "or fragment"
        )
    return parts.netloc


def action_repo(args, config):
    """Action for 'repo' sub-commands."""

    assert args.repo_cmd in ("generate",)
    # Use the architecture specified on the command line, or the chroot
    # architecture for the project (ie. the host architecture if supported or the
    # first supported architecture).
    arch = args.arch or config.chroot_arch()
    # Get the consumable repositories declared in project configuration for the
    # architecture. The working repository is not included: passing None as
    # working directory avoids creating it.
    repos = ArchRepositoriesRPM(config, None, arch)
    # Parse the host replacement specified on the command line, if any.
    host = parse_host(args.host) if args.host else None
    # Parse the token proxy base URL specified on the command line, if any.
    token_proxy = parse_token_proxy(args.token_proxy) if args.token_proxy else None
    # Render the repository stanzas.
    stanzas = repos.generate(host=host, token_proxy=token_proxy)
    # When an output directory is specified, write one file per repository.
    if args.output_dir:
        os.makedirs(args.output_dir, exist_ok=True)
        for name, stanza in stanzas:
            path = os.path.join(args.output_dir, f"{name}.repo")
            with open(path, "w", encoding="utf-8") as repo_file:
                repo_file.write(stanza)
            logging.info("Repository file %s written", path)
        return 0
    # Join the stanzas, separated by blank lines, into a single repository file.
    text = "\n".join(stanza for _, stanza in stanzas)
    # Write the repository file to the output file, if specified, or to stdout.
    if args.output:
        with open(args.output, "w", encoding="utf-8") as repo_file:
            repo_file.write(text)
    else:
        print(text, end="")
    return 0


def action(config, args):
    """
    Manage rift actions on annex, vm, packages or repositories
    """

    if getattr(args, "file", None) is not None:
        args.file = os.path.abspath(args.file)

    # CHECK
    if args.command == "check":
        action_check(args, config)
        return 0

    # ANNEX
    if args.command == "annex":
        action_annex(args, config, *staff_modules(config))
        return 0

    # AUTH
    if args.command == "auth":
        action_auth(config)
        return 0

    # VM
    if args.command == "vm":
        return action_vm(args, config)

    # MOCK
    if args.command == "mock":
        return action_mock(args, config)

    # CREATE/IMPORT/REIMPORT
    if args.command in ["create", "import", "reimport"]:
        return action_create_import(args, config)

    # BUILD
    if args.command == "build":
        return action_build(args, config)

    # SIGN
    if args.command == "sign":
        return action_sign(args, config)

    # TEST
    if args.command == "test":
        return action_test(args, config)

    # VALIDATE
    if args.command == "validate":
        return action_validate(args, config)

    # VALIDDIFF
    if args.command == "validdiff":
        return action_validdiff(args, config)

    # QUERY
    if args.command == "query":
        return action_query(args, config)

    # CHANGELOG
    if args.command == "changelog":
        return action_changelog(args, config)

    # GITLAB
    if args.command == "gitlab":
        return action_gitlab(args, config, *staff_modules(config))

    # GERRIT
    if args.command == "gerrit":
        return action_gerrit(args, config, *staff_modules(config))

    # SYNC
    if args.command == "sync":
        return action_sync(args, config)

    # GRAPH
    if args.command == "graph":
        return action_graph(args, config, *staff_modules(config))

    # REPO
    if args.command == "repo":
        return action_repo(args, config)

    return 0


def main(args=None):
    """Main code of 'rift'"""

    # Parse options
    args = make_parser().parse_args(args)

    logging.basicConfig(
        format="%(levelname)-8s %(message)s", level=logging.WARNING - args.verbose * 10
    )

    try:
        # Load configuration
        config = Config()
        config.load()
        if hasattr(args, "maintainer"):
            args.maintainer = args.maintainer or config.get("maintainer")

        # Do the job
        return action(config, args)

    except (RpmError, RiftError, IOError, OSError) as exp:
        if logging.getLogger().isEnabledFor(logging.DEBUG):
            raise
        logging.error(str(exp))
        return 1
    except KeyboardInterrupt:
        message("Keyboard interrupt. Exiting...")
        return 1

    return 0
