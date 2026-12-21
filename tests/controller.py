#
# Copyright (C) 2018 CEA
#

# Wide expected query-table fixtures contain long lines that must stay intact.
# ruff: noqa: E501

import atexit
import os.path
import shutil
import subprocess
import textwrap
import threading
import xml.etree.ElementTree as ET
from io import StringIO
from unittest.mock import Mock, call, patch

from rift import DeclError, RiftError
from rift.config import _DEFAULT_VARIANT
from rift.controller import (
    _validate_pkgs,
    get_packages_in_graph,
    get_packages_to_build,
    main,
    make_parser,
    parse_host,
    parse_token_proxy,
    remove_packages,
)
from rift.package._virtual import PackageVirtual
from rift.package.oci import ActionableArchPackageOCI, PackageOCI
from rift.package.rpm import ActionableArchPackageRPM, PackageRPM
from rift.repository.rpm import ArchRepositoriesRPM, RepositoryHost
from rift.rpm import RPM
from rift.test_results import TestCase, TestResults

from .test_utils import (
    RiftProjectTestCase,
    RiftTestCase,
    SubPackage,
    gen_rpm_spec,
    host_rpmlint,
    make_temp_dir,
    make_temp_file,
    make_temp_filename,
    make_temp_tar,
    read_file,
    remove_gpg_home,
)
from .vm import GLOBAL_CACHE, PROXY, VALID_IMAGE_URL

VALID_REPOS = {
    "os": {
        "url": "https://repo.almalinux.org/almalinux/8/BaseOS/$arch/os/",
    },
    "appstream": {
        "url": "https://repo.almalinux.org/almalinux/8/AppStream/$arch/os/",
    },
    "powertools": {
        "url": "https://repo.almalinux.org/almalinux/8/PowerTools/$arch/os/",
    },
}


class ControllerTest(RiftTestCase):
    def test_main_version(self):
        """simple 'rift --version'"""
        self.assert_except(SystemExit, "0", main, ["--version"])


class ControllerProjectActionCreateTest(RiftProjectTestCase):
    """
    Tests class for Controller action create
    """

    def test_create_missing_pkg_module_reason(self):
        """create without package, module or reason fails"""
        for cmd in (
            ["create", "-m", "Great module", "-r", "Good reason"],
            ["create", "pkg", "-r", "Good reason"],
            ["create", "pkg", "-m", "Great module"],
        ):
            with self.assertRaisesRegex(SystemExit, "2"):
                main(cmd)

    def test_create_missing_maintainer(self):
        """create without maintainer"""
        with self.assertRaisesRegex(SystemExit, "2"):
            main(["create", "pkg", "-m", "Great module", "-r", "Good reason"])

    def test_create(self):
        """simple create"""
        main(
            [
                "create",
                "pkg",
                "-m",
                "Great module",
                "-r",
                "Good reason",
                "--maintainer",
                "Myself",
            ]
        )
        pkg = PackageRPM("pkg", self.config, self.staff, self.modules)
        pkg.load_info()
        self.assertEqual(pkg.module, "Great module")
        self.assertEqual(pkg.reason, "Good reason")
        self.assertCountEqual(pkg.maintainers, ["Myself"])
        os.unlink(pkg.metafile)
        os.rmdir(os.path.dirname(pkg.metafile))

    def test_create_unknown_maintainer(self):
        """create with unknown maintainer fails"""
        with self.assertRaisesRegex(RiftError, "Maintainer 'Fail' is not defined"):
            main(
                [
                    "create",
                    "pkg",
                    "-m",
                    "Great module",
                    "-r",
                    "Good reason",
                    "--maintainer",
                    "Fail",
                ]
            )


class ControllerProjectActionImportTest(RiftProjectTestCase):
    """
    Tests class for Controller action import
    """

    @property
    def src_rpm(self):
        return os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "materials", "pkg-1.0-1.src.rpm"
        )

    @property
    def bin_rpm(self):
        return os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "materials",
            "pkg-1.0-1.noarch.rpm",
        )

    def test_import_missing_pkg_module_reason(self):
        """import without package, module or reason fails"""
        for cmd in (
            ["import", "-m", "Great module", "-r", "Good reason"],
            ["import", "pkg.src.rpm", "-r", "Good reason"],
            ["import", "pkg.src.rpm", "-m", "Great module"],
        ):
            with self.assertRaisesRegex(SystemExit, "2"):
                main(cmd)

    def test_import_missing_maintainer(self):
        """import without maintainer"""
        with self.assertRaisesRegex(SystemExit, "2"):
            main(["import", self.src_rpm, "-m", "Great module", "-r", "Good reason"])

    def test_import_bin_rpm(self):
        """import binary rpm"""
        with self.assertRaisesRegex(
            RiftError, ".*pkg-1.0-1.noarch.rpm is not a source RPM$"
        ):
            main(
                [
                    "import",
                    self.bin_rpm,
                    "-m",
                    "Great module",
                    "-r",
                    "Good reason",
                    "--maintainer",
                    "Myself",
                ]
            )

    @patch("rift.package.rpm.Mock")
    def test_import(self, mock_mock):
        """simple import"""
        main(
            [
                "import",
                self.src_rpm,
                "-m",
                "Great module",
                "-r",
                "Good reason",
                "--maintainer",
                "Myself",
            ]
        )
        pkg = PackageRPM("pkg", self.config, self.staff, self.modules)
        # mock Mock.read_spec to return spec file content directly read on host
        mock_mock.return_value.read_spec = read_file
        pkg.load()
        self.assertEqual(pkg.module, "Great module")
        self.assertEqual(pkg.reason, "Good reason")
        self.assertCountEqual(pkg.maintainers, ["Myself"])
        self.assertEqual(
            pkg.spec.changelog_name, "Myself <buddy@somewhere.org> - 1.0-1"
        )
        self.assertEqual(pkg.spec.version, "1.0")
        self.assertEqual(pkg.spec.release, "1")
        self.assertTrue(os.path.exists(f"{pkg.buildfile}.orig"))
        shutil.rmtree(os.path.dirname(pkg.metafile))

    def test_import_unknown_maintainer(self):
        """import with unknown maintainer fails"""
        with self.assertRaisesRegex(RiftError, "Maintainer 'Fail' is not defined"):
            main(
                [
                    "import",
                    self.src_rpm,
                    "-m",
                    "Great module",
                    "-r",
                    "Good reason",
                    "--maintainer",
                    "Fail",
                ]
            )


class ControllerProjectActionReimportTest(RiftProjectTestCase):
    """
    Tests class for Controller actionre import
    """

    @property
    def src_rpm(self):
        return os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "materials", "pkg-1.0-1.src.rpm"
        )

    @property
    def bin_rpm(self):
        return os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "materials",
            "pkg-1.0-1.noarch.rpm",
        )

    def test_reimport_missing_maintainer(self):
        """reimport without maintainer"""
        with self.assertRaisesRegex(RiftError, "You must specify a maintainer"):
            main(["reimport", self.src_rpm, "-m", "Great module", "-r", "Good reason"])

    @patch("rift.package.rpm.Mock")
    def test_reimport(self, mock_mock):
        """simple reimport"""
        self.make_pkg(name="pkg")
        # mock Mock.read_spec to return spec file content directly read on host
        mock_mock.return_value.read_spec = read_file
        main(["reimport", self.src_rpm, "--maintainer", "Myself"])
        pkg = PackageRPM("pkg", self.config, self.staff, self.modules)
        pkg.load()
        self.assertEqual(pkg.module, "Great module")
        self.assertEqual(pkg.reason, "Missing feature")
        self.assertCountEqual(pkg.maintainers, ["Myself"])
        self.assertEqual(
            pkg.spec.changelog_name, "Myself <buddy@somewhere.org> - 1.0-1"
        )
        self.assertEqual(pkg.spec.version, "1.0")
        self.assertEqual(pkg.spec.release, "1")
        self.assertTrue(os.path.exists(f"{pkg.buildfile}.orig"))
        os.unlink(f"{pkg.buildfile}.orig")


class ControllerProjectActionQueryTest(RiftProjectTestCase):
    """
    Tests class for Controller action query
    """

    def test_action_query(self):
        """simple 'rift query' is ok"""
        self.assertEqual(main(["query"]), 0)

    @patch("rift.package.rpm.Mock")
    def test_action_query_on_pkg(self, mock_mock):
        """Test query on one package"""
        self.make_pkg()
        # mock Mock.read_spec to return spec file content directly read on host
        mock_mock.return_value.read_spec = read_file
        self.assertEqual(main(["query", "pkg"]), 0)

    def test_action_query_formats(self):
        """Test query with format filter"""
        self.make_pkg()
        with self.assertLogs(level="INFO") as log:
            self.assertEqual(main(["query", "--formats", "rpm"]), 0)

        # Check presence of log message to indicate other formats are skipped.
        self.assertIn(
            "INFO:root:Skipping query oci package pkg due to restriction on "
            "package formats",
            log.output,
        )

    @patch("rift.package.rpm.Mock")
    def test_action_query_on_bad_pkg(self, mock_mock):
        """Test query on multiple packages with one errorneous package"""
        self.make_pkg()
        ## A package with no name should be wrong but the command should not fail
        self.make_pkg(name="pkg2", metadata={})
        mock_mock.return_value.read_spec = read_file
        self.assertEqual(main(["query"]), 0)

    @patch("rift.package.rpm.Mock")
    @patch("sys.stdout", new_callable=StringIO)
    def test_action_query_output_default(self, mock_stdout, mock_mock):
        self.make_pkg(name="pkg1")
        self.make_pkg(name="pkg2", version="2.1", release="3")
        # mock Mock.read_spec to return spec file content directly read on host
        mock_mock.return_value.read_spec = read_file
        self.assertEqual(main(["query"]), 0)
        self.assertIn(
            "NAME MODULE       MAINTAINERS FORMAT VERSION RELEASE MODULEMANAGER",
            mock_stdout.getvalue(),
        )
        self.assertIn(
            textwrap.dedent("""
            ---- ------       ----------- ------ ------- ------- -------------
            pkg1 Great module Myself      rpm    1.0     1       buddy@somewhere.org
            pkg1 Great module Myself      oci    1.0     1       buddy@somewhere.org
            pkg2 Great module Myself      rpm    2.1     3       buddy@somewhere.org
            pkg2 Great module Myself      oci    2.1     3       buddy@somewhere.org
            """),
            mock_stdout.getvalue(),
        )

    @patch("rift.package.rpm.Mock")
    @patch("sys.stdout", new_callable=StringIO)
    def test_action_query_output_format(self, mock_stdout, mock_mock):
        self.make_pkg(name="pkg1")
        self.make_pkg(name="pkg2", version="2.1", release="3")
        # mock Mock.read_spec to return spec file content directly read on host
        mock_mock.return_value.read_spec = read_file
        self.assertEqual(
            main(
                [
                    "query",
                    "--format",
                    "%name %module %origin %reason %format %tests %version "
                    "%arch %release "
                    "%changelogname %changelogtime %maintainers %modulemanager "
                    "%buildrequires",
                ]
            ),
            0,
        )
        self.assertIn(
            "NAME MODULE       ORIGIN REASON          FORMAT TESTS VERSION "
            "ARCH   RELEASE CHANGELOGNAME                      CHANGELOGTIME "
            "MAINTAINERS MODULEMANAGER       BUILDREQUIRES",
            mock_stdout.getvalue(),
        )
        self.assertIn(
            textwrap.dedent("""
            ---- ------       ------ ------          ------ ----- ------- ----   ------- -------------                      ------------- ----------- -------------       -------------
            pkg1 Great module Vendor Missing feature rpm    1     1.0     noarch 1       Myself <buddy@somewhere.org> 1.0-1 2019-02-26    Myself      buddy@somewhere.org br-package
            pkg1 Great module Vendor Missing feature oci    1     1.0            1                                                        Myself      buddy@somewhere.org
            pkg2 Great module Vendor Missing feature rpm    1     2.1     noarch 3       Myself <buddy@somewhere.org> 2.1-3 2019-02-26    Myself      buddy@somewhere.org br-package
            pkg2 Great module Vendor Missing feature oci    1     2.1            3                                                        Myself      buddy@somewhere.org
            """),
            mock_stdout.getvalue(),
        )


class ControllerProjectActionCheckTest(RiftProjectTestCase):
    """
    Tests class for Controller action check
    """

    def test_check_without_type(self):
        """check without type fails"""
        with self.assertRaisesRegex(SystemExit, "2"):
            main(["check"])

    def test_check_staff(self):
        """simple check staff"""
        with self.assertLogs(level="INFO") as log:
            exit_code = main(["check", "staff"])
        self.assertEqual(exit_code, 0)
        self.assertIn("INFO:root:Staff file is OK.", log.output)

    def test_check_staff_not_found(self):
        """check staff file not found fails"""
        with self.assertRaisesRegex(DeclError, "Could not find '/dev/fail'"):
            exit_code = main(["check", "staff", "-f", "/dev/fail"])
            self.assertEqual(exit_code, 1)

    def test_check_modules(self):
        """simple check modules"""
        with self.assertLogs(level="INFO") as log:
            exit_code = main(["check", "modules"])
        self.assertEqual(exit_code, 0)
        self.assertIn("INFO:root:Modules file is OK.", log.output)

    def test_check_modules_not_found(self):
        """check modules file not found fails"""
        with self.assertRaisesRegex(DeclError, "Could not find '/dev/fail'"):
            exit_code = main(["check", "modules", "-f", "/dev/fail"])
            self.assertEqual(exit_code, 1)

    def test_check_info_without_file(self):
        """check info without file fails"""
        with self.assertRaisesRegex(RiftError, r"You must specify a file path \(-f\)"):
            exit_code = main(["check", "info"])
            self.assertEqual(exit_code, 1)

    def test_check_info(self):
        """simple check info"""
        self.make_pkg()
        with self.assertLogs(level="INFO") as log:
            exit_code = main(
                ["check", "info", "-f", os.path.join(self.pkgdirs["pkg"], "info.yaml")]
            )
        self.assertEqual(exit_code, 0)
        self.assertIn("INFO:root:Info file is OK.", log.output)

    def test_check_info_not_found(self):
        """check info file not found fails"""
        self.make_pkg()
        with self.assertRaises(FileNotFoundError):
            exit_code = main(["check", "info", "-f", "/dev/fail"])
            self.assertEqual(exit_code, 1)

    def test_check_spec_without_file(self):
        """check spec without file fails"""
        with self.assertRaisesRegex(RiftError, r"You must specify a file path \(-f\)"):
            exit_code = main(["check", "spec"])
            self.assertEqual(exit_code, 1)

    @patch("rift.controller.Mock")
    def test_check_spec(self, mock_mock):
        """simple check spec"""
        self.make_pkg()
        # mock Mock.read_spec to return spec file content directly read on host
        mock_mock.return_value.read_spec = read_file
        with patch.object(mock_mock.return_value, "rpmlint", host_rpmlint):
            with self.assertLogs(level="INFO") as log:
                exit_code = main(["check", "spec", "-f", self.buildfiles["pkg:rpm"]])
        self.assertEqual(exit_code, 0)
        self.assertIn("INFO:root:Spec file is OK.", log.output)

    def test_check_spec_not_found(self):
        """check spec file not found fails"""
        self.make_pkg()
        with self.assertRaisesRegex(RiftError, "/dev/fail does not exist"):
            main(["check", "spec", "-f", "/dev/fail"])

    def test_check_containerfile_without_file(self):
        """check containerfile without file fails"""
        with self.assertRaisesRegex(RiftError, r"You must specify a file path \(-f\)"):
            main(["check", "containerfile"])

    def test_check_containerfile(self):
        """simple check containerfile"""
        self.make_pkg(formats=["oci"])
        with self.assertLogs(level="INFO") as log:
            main(["check", "containerfile", "-f", self.buildfiles["pkg:oci"]])
        self.assertIn("INFO:root:Containerfile is OK.", log.output)

    def test_check_containerfile_not_found(self):
        """check containerfile file not found fails"""
        self.make_pkg()
        with self.assertRaisesRegex(
            RiftError, "Unable to find Containerfile /dev/fail"
        ):
            main(["check", "containerfile", "-f", "/dev/fail"])


class ControllerProjectActionValiddiffTest(RiftProjectTestCase):
    """
    Tests class for Controller action validdiff
    """

    @patch("sys.stdout", new_callable=StringIO)
    @patch("rift.controller.remove_packages")
    @patch("rift.controller.StagingRepository")
    @patch("rift.package._project.PackageOCI", autospec=PackageOCI)
    @patch("rift.package._project.PackageRPM", autospec=PackageRPM)
    @patch("rift.controller._validate_pkgs", wraps=_validate_pkgs)
    @patch("rift.controller.get_packages_from_patch")
    def test_action_validdiff(
        self,
        mock_get_packages_from_patch,
        mock_validate_pkgs,
        mock_pkg_rpm,
        mock_pkg_oci,
        mock_staging_repo_cls,
        mock_remove_packages,
        mock_stdout,
    ):
        """Test validdiff action calls expected functions"""
        self.config.set("arch", ["x86_64"])
        self.update_project_conf()
        self.make_pkg(build_requires=[])
        self.make_pkg(name="oci", build_requires=[])

        mock_pkg_rpm_objs = mock_pkg_rpm.return_value
        mock_pkg_oci_objs = mock_pkg_oci.return_value
        PackageRPM.__init__(
            mock_pkg_rpm_objs, "pkg", self.config, self.staff, self.modules
        )
        PackageOCI.__init__(
            mock_pkg_oci_objs, "oci", self.config, self.staff, self.modules
        )
        mock_get_packages_from_patch.return_value = (
            [mock_pkg_rpm_objs, mock_pkg_oci_objs],
            [],
        )
        mock_pkg_rpm_objs.supports_arch.return_value = True
        mock_pkg_oci_objs.supports_arch.return_value = True
        mock_act_arch_pkg_rpm = Mock(spec=ActionableArchPackageRPM)
        mock_act_arch_pkg_oci = Mock(spec=ActionableArchPackageOCI)
        mock_pkg_rpm_objs.for_arch.return_value = mock_act_arch_pkg_rpm
        mock_pkg_oci_objs.for_arch.return_value = mock_act_arch_pkg_oci
        mock_act_arch_pkg_rpm.test.return_value = TestResults()
        mock_act_arch_pkg_oci.test.return_value = TestResults()
        mock_staging_repo_cls.return_value = Mock()

        self.assertEqual(main(["validdiff", "/dev/null"]), 0)

        mock_get_packages_from_patch.assert_called_once()
        mock_validate_pkgs.assert_called_once()
        mock_remove_packages.assert_called_once()

        out = mock_stdout.getvalue()
        self.assertIn("** Validate thread validate-x86_64-main output: **", out)

    @patch("sys.stdout", new_callable=StringIO)
    @patch("rift.controller.remove_packages")
    @patch("rift.controller.StagingRepository")
    @patch("rift.package._project.PackageRPM", autospec=PackageRPM)
    @patch("rift.controller.get_packages_from_patch")
    def test_action_validdiff_quiet_success(
        self,
        mock_get_packages_from_patch,
        mock_pkg_rpm,
        mock_staging_repo_cls,
        mock_remove_packages,
        mock_stdout,
    ):
        """validiff --quiet does not print build output on success."""
        self.config.set("arch", ["x86_64", "aarch64"])
        self.update_project_conf()
        self.make_pkg(build_requires=[])

        mock_pkg_rpm_objs = mock_pkg_rpm.return_value
        PackageRPM.__init__(
            mock_pkg_rpm_objs, "pkg", self.config, self.staff, self.modules
        )
        mock_get_packages_from_patch.return_value = ([mock_pkg_rpm_objs], [])
        mock_pkg_rpm_objs.supports_arch.return_value = True
        mock_act_arch_pkg_rpm = Mock(spec=ActionableArchPackageRPM)
        mock_pkg_rpm_objs.for_arch.return_value = mock_act_arch_pkg_rpm
        mock_act_arch_pkg_rpm.test.return_value = TestResults()
        mock_staging_repo_cls.return_value = Mock()

        self.assertEqual(main(["validdiff", "/dev/null", "--quiet"]), 0)

        out = mock_stdout.getvalue()
        self.assertNotIn("Validate thread", out)

    @patch("sys.stdout", new_callable=StringIO)
    @patch("rift.controller._validate_pkg_variant")
    @patch("rift.controller.remove_packages")
    @patch("rift.controller.StagingRepository")
    @patch("rift.package._project.PackageRPM", autospec=PackageRPM)
    @patch("rift.controller.get_packages_from_patch")
    def test_action_validdiff_quiet_failure(
        self,
        mock_get_packages_from_patch,
        mock_pkg_rpm,
        mock_staging_repo_cls,
        mock_remove_packages,
        mock_validate_pkg_variant,
        mock_stdout,
    ):
        """validiff --quiet prints build output on failure."""
        validate_failed = TestResults()
        validate_failed.add_failure(
            TestCase("build", "pkg", _DEFAULT_VARIANT, "x86_64", "rpm"),
            1.0,
            err="simulated validate failure",
        )
        mock_validate_pkg_variant.return_value = validate_failed
        mock_staging_repo_cls.return_value = Mock()

        self.config.set("arch", ["x86_64"])
        self.update_project_conf()
        self.make_pkg(build_requires=[])

        mock_pkg_rpm_objs = mock_pkg_rpm.return_value
        PackageRPM.__init__(
            mock_pkg_rpm_objs, "pkg", self.config, self.staff, self.modules
        )
        mock_get_packages_from_patch.return_value = ([mock_pkg_rpm_objs], [])
        mock_pkg_rpm_objs.supports_arch.return_value = True

        self.assertEqual(main(["validdiff", "/dev/null", "--quiet"]), 1)

        self.assertIn(
            "** Validate thread validate-x86_64-main output: **",
            mock_stdout.getvalue(),
        )

    @patch("rift.controller.remove_packages")
    @patch("rift.controller.StagingRepository")
    @patch("rift.package._project.PackageRPM", autospec=PackageRPM)
    @patch("rift.controller.get_packages_from_patch")
    def test_action_validdiff_formats(
        self,
        mock_get_packages_from_patch,
        mock_pkg_rpm,
        mock_staging_repo_cls,
        mock_remove_packages,
    ):
        """validdiff --formats restricts validation to specific package formats."""
        # Declare supported archs.
        self.config.set("arch", ["x86_64", "aarch64"])
        self.update_project_conf()

        # Create fake package without build requirement
        self.make_pkg(build_requires=[])

        # Get PackageRPM instances mock
        mock_pkg_rpm_objs = mock_pkg_rpm.return_value
        PackageRPM.__init__(
            mock_pkg_rpm_objs, "pkg", self.config, self.staff, self.modules
        )
        mock_get_packages_from_patch.return_value = ([mock_pkg_rpm_objs], [])
        # Make PackageRPM.supports_arch() return True for all archs
        mock_pkg_rpm_objs.supports_arch.return_value = True
        # Mock ActionableArchPackageRPM objects
        mock_act_arch_pkg_rpm = Mock(spec=ActionableArchPackageRPM)
        mock_pkg_rpm_objs.for_arch.return_value = mock_act_arch_pkg_rpm
        # Make ActionableArchPackageRPM.test() return empty but successful
        # test results.
        mock_act_arch_pkg_rpm.test.return_value = TestResults()
        # Mock StagingRepository object.
        mock_staging_repo = Mock()
        mock_staging_repo_cls.return_value = mock_staging_repo

        # Run validdiff on patch with format restriction
        self.assertEqual(main(["validdiff", "/dev/null", "--formats", "rpm"]), 0)

        # Check RPM package supports_arch() method is called for all supported
        # archs.
        for arch in self.config.get("arch"):
            mock_pkg_rpm_objs.supports_arch.assert_any_call(arch)

        # Check RPM package check() once per package.
        mock_pkg_rpm_objs.check.assert_called_once_with()

        # Check actionable RPM package build(), publish(staging), test() and
        # clean() methods are called for all supported arch (ie. twice).
        mock_act_arch_pkg_rpm.build.assert_has_calls(
            [
                call(sign=False, staging=mock_staging_repo),
                call(sign=False, staging=mock_staging_repo),
            ]
        )
        mock_act_arch_pkg_rpm.publish.assert_has_calls(
            [call(staging=mock_staging_repo), call(staging=mock_staging_repo)]
        )
        mock_act_arch_pkg_rpm.test.assert_has_calls(
            [
                call(noauto=False, staging=mock_staging_repo, noquit=False),
                call(noauto=False, staging=mock_staging_repo, noquit=False),
            ]
        )
        mock_act_arch_pkg_rpm.clean.assert_has_calls(
            [call(noquit=False), call(noquit=False)]
        )

    @patch("rift.controller.ProjectArchRepositories")
    def test_remove_packages(self, mock_parepository_class):
        """remove_packages() search, delete and update repository."""
        mock_parepository_objects = mock_parepository_class.return_value

        # Enable publish arg
        args = Mock()
        args.publish = True

        # Define a list of packages to remove
        pkgs_to_remove = [PackageVirtual("pkg", self.config, self.staff, self.modules)]

        # Define working_repo in configuration
        self.config.options["working_repo"] = "/path/to/working/repo"

        # Call remove_packages()
        remove_packages(self.config, args, pkgs_to_remove, "x86_64")

        # Check ProjectArchRepository object has been instanciated
        mock_parepository_class.assert_called()
        # Check ProjectArchRepository.delete_matching() has been called
        mock_parepository_objects.delete_matching.assert_called_once_with(
            pkgs_to_remove[0].name
        )

    @patch("rift.controller.ProjectArchRepositories.delete_matching")
    def test_remove_packages_noop(self, mock_delete_matching):
        """remove_packages() is noop if no publish arg or no working_repo"""

        pkgs_to_remove = [PackageVirtual("pkg", self.config, self.staff, self.modules)]
        args = Mock()

        # publish is False, remove_packages() must be noop
        args.publish = False
        self.config.options["working_repo"] = "/path/to/working/repo"
        remove_packages(self.config, args, pkgs_to_remove, "x86_64")
        mock_delete_matching.assert_not_called()

        # working_repo is not defined, remove_packages() must be noop
        args.publish = True
        del self.config.options["working_repo"]
        remove_packages(self.config, args, pkgs_to_remove, "x86_64")
        mock_delete_matching.assert_not_called()


class ControllerProjectActionBuildTest(RiftProjectTestCase):
    """
    Tests class for Controller actions build, test and validate
    """

    def _check_qemuuserstatic(self):
        """Skip if no qemu-$arch-static binary for configured architectures."""
        if not any(
            [
                os.path.exists(f"/usr/bin/qemu-{arch}-static")
                for arch in self.config.get("arch")
            ]
        ):
            self.skipTest("qemu-user-static is not available")

    @patch("sys.stdout", new_callable=StringIO)
    @patch("rift.package._project.PackageOCI", autospec=PackageOCI)
    @patch("rift.package._project.PackageRPM", autospec=PackageRPM)
    def test_action_build(self, mock_pkg_rpm, mock_pkg_oci, mock_stdout):

        # Declare supported archs.
        self.config.set("arch", ["x86_64", "aarch64"])

        # Create temporary working repo and register its deletion at exit
        working_repo = make_temp_dir()
        atexit.register(shutil.rmtree, working_repo)

        self.config.set("working_repo", working_repo)
        self.update_project_conf()

        # Create fake package without build requirement
        self.make_pkg(build_requires=[])

        # Get Package{RPM,OCI} mock instances
        mock_pkg_rpm_objs = mock_pkg_rpm.return_value
        mock_pkg_oci_objs = mock_pkg_oci.return_value
        # Initialize Package{RPM,OCI} object attributes
        PackageRPM.__init__(
            mock_pkg_rpm_objs, "pkg", self.config, self.staff, self.modules
        )
        PackageOCI.__init__(
            mock_pkg_oci_objs, "pkg", self.config, self.staff, self.modules
        )
        # Make Package{RPM,OCI}.supports_arch() return True for all archs
        mock_pkg_rpm_objs.supports_arch.return_value = True
        mock_pkg_oci_objs.supports_arch.return_value = True

        # Mock ActionableArchPackage{RPM,OCI} objects
        mock_act_arch_pkg_rpm = Mock(spec=ActionableArchPackageRPM)
        mock_act_arch_pkg_oci = Mock(spec=ActionableArchPackageOCI)
        mock_pkg_rpm_objs.for_arch.return_value = mock_act_arch_pkg_rpm
        mock_pkg_oci_objs.for_arch.return_value = mock_act_arch_pkg_oci

        self.assertEqual(main(["build", "pkg", "--publish"]), 0)

        # Check RPM and OCI package supports_arch() method is called for all
        # supported archs.
        for arch in self.config.get("arch"):
            mock_pkg_rpm_objs.supports_arch.assert_any_call(arch)
            mock_pkg_oci_objs.supports_arch.assert_any_call(arch)

        # Check actionable RPM and OCI package build(), publish() and clean()
        # methods are called for all supported arch (ie. twice).
        mock_act_arch_pkg_rpm.build.assert_has_calls(
            [call(sign=False, staging=None), call(sign=False, staging=None)]
        )
        mock_act_arch_pkg_oci.build.assert_has_calls(
            [call(sign=False, staging=None), call(sign=False, staging=None)]
        )
        mock_act_arch_pkg_rpm.publish.assert_has_calls(
            [
                call(updaterepo=True, sign=False),
                call(updaterepo=True, sign=False),
            ]
        )
        mock_act_arch_pkg_oci.publish.assert_has_calls(
            [
                call(updaterepo=True, sign=False),
                call(updaterepo=True, sign=False),
            ]
        )
        mock_act_arch_pkg_rpm.clean.assert_has_calls([call(), call()])
        mock_act_arch_pkg_oci.clean.assert_has_calls([call(), call()])

        out = mock_stdout.getvalue()
        self.assertIn("** Build thread build-x86_64-main output: **", out)
        self.assertIn("** Build thread build-aarch64-main output: **", out)

        # Remove temporary working repo and unregister its deletion at exit
        shutil.rmtree(working_repo)
        atexit.unregister(shutil.rmtree)

    @patch("rift.package._project.PackageRPM", autospec=PackageRPM)
    def test_action_build_formats(self, mock_pkg_rpm):

        # Declare supported archs.
        self.config.set("arch", ["x86_64", "aarch64"])
        self.update_project_conf()

        # Create fake package without build requirement
        self.make_pkg(build_requires=[])

        # Get PackageRPM instances mock
        mock_pkg_rpm_objs = mock_pkg_rpm.return_value
        # Initialize PackageRPM object attributes
        PackageRPM.__init__(
            mock_pkg_rpm_objs, "pkg", self.config, self.staff, self.modules
        )
        # Make PackageRPM.supports_arch() return True for all archs
        mock_pkg_rpm_objs.supports_arch.return_value = True

        # Mock ActionableArchPackageRPM objects
        mock_act_arch_pkg_rpm = Mock(spec=ActionableArchPackageRPM)
        mock_pkg_rpm_objs.for_arch.return_value = mock_act_arch_pkg_rpm

        with self.assertLogs(level="INFO") as log:
            self.assertEqual(main(["build", "pkg", "--formats", "rpm"]), 0)

        # Check presence of log message to indicate other formats are skipped.
        self.assertIn(
            "INFO:root:Skipping build of oci package pkg due to restriction on "
            "package formats",
            log.output,
        )

        # Check RPM package supports_arch() method is called for all supported
        # archs.
        for arch in self.config.get("arch"):
            mock_pkg_rpm_objs.supports_arch.assert_any_call(arch)

        # Check actionable RPM package build(), publish() and clean() methods
        # are called for all supported arch (ie. twice).
        mock_act_arch_pkg_rpm.build.assert_has_calls(
            [call(sign=False, staging=None), call(sign=False, staging=None)]
        )
        mock_act_arch_pkg_rpm.clean.assert_has_calls([call(), call()])

    @patch("sys.stdout", new_callable=StringIO)
    @patch("rift.package._project.PackageRPM", autospec=PackageRPM)
    def test_action_build_variants(self, mock_pkg_rpm, mock_stdout):
        """build runs each RPM variant in its own thread."""
        variants = ["variant1", "variant2"]
        arch = "x86_64"
        self.config.set("arch", [arch])
        self.update_project_conf()

        self.make_pkg(
            build_requires=[],
            formats=["rpm"],
            variants=variants,
        )

        mock_pkg_rpm_objs = mock_pkg_rpm.return_value
        PackageRPM.__init__(
            mock_pkg_rpm_objs, "pkg", self.config, self.staff, self.modules
        )
        mock_pkg_rpm_objs.variants = variants
        mock_pkg_rpm_objs.supports_arch.return_value = True

        mock_act_arch_pkg_variant1 = Mock(spec=ActionableArchPackageRPM)
        mock_act_arch_pkg_variant2 = Mock(spec=ActionableArchPackageRPM)
        mock_pkg_rpm_objs.for_arch.side_effect = [
            mock_act_arch_pkg_variant1,
            mock_act_arch_pkg_variant2,
        ]

        self.assertEqual(main(["build", "pkg", "--formats", "rpm"]), 0)

        self.assertCountEqual(
            mock_pkg_rpm_objs.for_arch.call_args_list,
            [
                call("x86_64", variant="variant1"),
                call("x86_64", variant="variant2"),
            ],
        )
        mock_act_arch_pkg_variant1.build.assert_called_once_with(
            sign=False, staging=None
        )
        mock_act_arch_pkg_variant2.build.assert_called_once_with(
            sign=False, staging=None
        )
        out = mock_stdout.getvalue()
        self.assertIn("** Build thread build-x86_64-variant1 output: **", out)
        self.assertIn("** Build thread build-x86_64-variant2 output: **", out)

    @patch("rift.controller.RiftThread")
    @patch("rift.package._project.PackageRPM", autospec=PackageRPM)
    def test_action_build_seq(self, mock_pkg_rpm, mock_rift_thread):
        """build --seq runs each architecture and variant without worker threads."""
        variants = ["variant1", "variant2"]
        archs = ["x86_64", "aarch64"]
        self.config.set("arch", archs)
        self.update_project_conf()

        self.make_pkg(
            build_requires=[],
            formats=["rpm"],
            variants=variants,
        )

        mock_pkg_rpm_objs = mock_pkg_rpm.return_value
        PackageRPM.__init__(
            mock_pkg_rpm_objs, "pkg", self.config, self.staff, self.modules
        )
        mock_pkg_rpm_objs.variants = variants
        mock_pkg_rpm_objs.supports_arch.return_value = True

        mock_act_x86_64_variant1 = Mock(spec=ActionableArchPackageRPM)
        mock_act_x86_64_variant2 = Mock(spec=ActionableArchPackageRPM)
        mock_act_aarch64_variant1 = Mock(spec=ActionableArchPackageRPM)
        mock_act_aarch64_variant2 = Mock(spec=ActionableArchPackageRPM)
        mock_pkg_rpm_objs.for_arch.side_effect = [
            mock_act_x86_64_variant1,
            mock_act_x86_64_variant2,
            mock_act_aarch64_variant1,
            mock_act_aarch64_variant2,
        ]

        self.assertEqual(main(["build", "pkg", "--formats", "rpm", "--seq"]), 0)

        self.assertEqual(
            mock_pkg_rpm_objs.for_arch.call_args_list,
            [
                call("x86_64", variant="variant1"),
                call("x86_64", variant="variant2"),
                call("aarch64", variant="variant1"),
                call("aarch64", variant="variant2"),
            ],
        )
        mock_act_x86_64_variant1.build.assert_called_once_with(sign=False, staging=None)
        mock_act_x86_64_variant2.build.assert_called_once_with(sign=False, staging=None)
        mock_act_aarch64_variant1.build.assert_called_once_with(
            sign=False, staging=None
        )
        mock_act_aarch64_variant2.build.assert_called_once_with(
            sign=False, staging=None
        )
        mock_rift_thread.assert_not_called()

    def test_action_build_publish_functional(self):
        """Functional RPM build and publish test"""
        # Declare supported archs and check qemu-user-static is available for
        # these architectures or skip the test.
        self.config.set("arch", ["x86_64", "aarch64"])
        self._check_qemuuserstatic()

        # Create temporary working repo and register its deletion at exit
        working_repo = make_temp_dir()
        atexit.register(shutil.rmtree, working_repo)

        self.config.set("working_repo", working_repo)
        self.config.options["repos"] = VALID_REPOS
        self.update_project_conf()

        # Create fake package without build requirement
        self.make_pkg(build_requires=[])

        self.assertEqual(main(["build", "pkg", "--publish"]), 0)
        for arch in self.config.get("arch"):
            self.assertTrue(
                os.path.exists(f"{working_repo}/{arch}/pkg-1.0-1.noarch.rpm")
            )
            self.assertTrue(os.path.exists(f"{working_repo}/oci/pkg_1.0-1.{arch}.tar"))

        # Remove mock build environments
        self.clean_mock_environments()

        # Remove temporary working repo and unregister its deletion at exit
        shutil.rmtree(working_repo)
        atexit.unregister(shutil.rmtree)

    def test_action_build_publish_variants_functional(self):
        """Functional RPM build and publish test with variants"""
        # Declare supported archs and check qemu-user-static is available for
        # these architectures or skip the test.
        self.config.set("arch", ["x86_64", "aarch64"])
        self._check_qemuuserstatic()

        # Create temporary working repo and register its deletion at exit
        working_repo = make_temp_dir()
        atexit.register(shutil.rmtree, working_repo)

        self.config.set("working_repo", working_repo)
        self.config.options["repos"] = VALID_REPOS
        self.update_project_conf()

        # Create fake package without build requirement but 2 variants
        self.make_pkg(build_requires=[], variants=["variant1", "variant2"])

        self.assertEqual(main(["build", "pkg", "--publish"]), 0)
        for arch in self.config.get("arch"):
            self.assertTrue(
                os.path.exists(f"{working_repo}/{arch}/pkg-variant1-1.0-1.noarch.rpm")
            )
            self.assertTrue(
                os.path.exists(f"{working_repo}/{arch}/pkg-variant2-1.0-1.noarch.rpm")
            )

        # Remove mock build environments
        self.clean_mock_environments()

        # Remove temporary working repo and unregister its deletion at exit
        shutil.rmtree(working_repo)
        atexit.unregister(shutil.rmtree)

    @patch("rift.package._project.PackageOCI", autospec=PackageOCI)
    @patch("rift.package._project.PackageRPM", autospec=PackageRPM)
    def test_action_build_load_failure(self, mock_pkg_rpm, mock_pkg_oci):

        # Create fake package without build requirement
        self.make_pkg(build_requires=[])

        # Get Package{RPM,OCI} mock instances
        mock_pkg_rpm_objs = mock_pkg_rpm.return_value
        mock_pkg_oci_objs = mock_pkg_oci.return_value
        # Initialize Package{RPM,OCI} object attributes
        PackageRPM.__init__(
            mock_pkg_rpm_objs, "pkg", self.config, self.staff, self.modules
        )
        PackageOCI.__init__(
            mock_pkg_oci_objs, "pkg", self.config, self.staff, self.modules
        )

        # Make Package{RPM,OCI}.load() raise RiftError
        mock_pkg_rpm_objs.load.side_effect = RiftError("fake rpm load failure")
        mock_pkg_oci_objs.load.side_effect = RiftError("fake oci load failure")

        # Mock ActionableArchPackage{RPM,OCI} objects
        mock_act_arch_pkg_rpm = Mock(spec=ActionableArchPackageRPM)
        mock_act_arch_pkg_oci = Mock(spec=ActionableArchPackageOCI)
        mock_pkg_rpm_objs.for_arch.return_value = mock_act_arch_pkg_rpm
        mock_pkg_oci_objs.for_arch.return_value = mock_act_arch_pkg_oci

        with self.assertLogs(level="ERROR") as log:
            # Check main returns non-zero exit code
            self.assertEqual(main(["build", "pkg"]), 2)
        self.assertIn(
            "ERROR:root:Unable to load rpm package: fake rpm load failure", log.output
        )
        self.assertIn(
            "ERROR:root:Unable to load oci package: fake oci load failure", log.output
        )
        # Check actionable RPM package build(), publish() and clean() have not
        # been called.
        mock_act_arch_pkg_rpm.build.assert_not_called()
        mock_act_arch_pkg_rpm.publish.assert_not_called()
        mock_act_arch_pkg_rpm.clean.assert_not_called()

    @patch("rift.package._project.PackageOCI", autospec=PackageOCI)
    @patch("rift.package._project.PackageRPM", autospec=PackageRPM)
    def test_action_build_skip_unsupported_arch(self, mock_pkg_rpm, mock_pkg_oci):

        # Declare multiple supported archs.
        self.config.set("arch", ["x86_64", "aarch64"])
        self.update_project_conf()

        # Create fake package without build requirement
        self.make_pkg(build_requires=[])

        # Get Package{RPM,OCI} mock instances
        mock_pkg_rpm_objs = mock_pkg_rpm.return_value
        mock_pkg_oci_objs = mock_pkg_oci.return_value
        # Initialize Package{RPM,OCI} object attributes
        PackageRPM.__init__(
            mock_pkg_rpm_objs, "pkg", self.config, self.staff, self.modules
        )
        PackageOCI.__init__(
            mock_pkg_oci_objs, "pkg", self.config, self.staff, self.modules
        )
        # Mock ActionableArchPackage{RPM,OCI} objects
        mock_act_arch_pkg_rpm = Mock(spec=ActionableArchPackageRPM)
        mock_act_arch_pkg_oci = Mock(spec=ActionableArchPackageOCI)
        mock_pkg_rpm_objs.for_arch.return_value = mock_act_arch_pkg_rpm
        mock_pkg_oci_objs.for_arch.return_value = mock_act_arch_pkg_oci

        # Run build with PackageRPM.supports_arch() that returns True only for
        # x86_64 and PackageOCI.supports_arch() that returns True only for
        # aarch64.
        with patch.object(
            mock_pkg_rpm_objs, "supports_arch", new=lambda arch: arch == "x86_64"
        ):
            with patch.object(
                mock_pkg_oci_objs, "supports_arch", new=lambda arch: arch == "aarch64"
            ):
                with self.assertLogs(level="INFO") as log:
                    self.assertEqual(main(["build", "pkg"]), 0)
        # Check skipping arch info in logs.
        self.assertIn(
            "INFO:root:Skipping build on architecture aarch64 not supported by "
            "rpm package pkg",
            log.output,
        )
        self.assertIn(
            "INFO:root:Skipping build on architecture x86_64 not supported by "
            "oci package pkg",
            log.output,
        )

        # Check actionable RPM and OCI package build() and clean() have been
        # called only once for x86_64.
        mock_act_arch_pkg_rpm.build.assert_has_calls([call(sign=False, staging=None)])
        mock_act_arch_pkg_oci.build.assert_has_calls([call(sign=False, staging=None)])
        mock_act_arch_pkg_rpm.clean.assert_has_calls([call()])
        mock_act_arch_pkg_oci.clean.assert_has_calls([call()])

    @patch("rift.package._project.PackageOCI", autospec=PackageOCI)
    @patch("rift.package._project.PackageRPM", autospec=PackageRPM)
    def test_action_build_failure(self, mock_pkg_rpm, mock_pkg_oci):

        # Declare multiple supported archs.
        self.config.set("arch", ["x86_64", "aarch64"])

        # Create temporary working repo and register its deletion at exit
        working_repo = make_temp_dir()
        atexit.register(shutil.rmtree, working_repo)

        self.config.set("working_repo", working_repo)
        self.update_project_conf()

        # Create fake package without build requirement
        self.make_pkg(build_requires=[])

        # Get Package{RPM,OCI} mock instances
        mock_pkg_rpm_objs = mock_pkg_rpm.return_value
        mock_pkg_oci_objs = mock_pkg_oci.return_value
        # Initialize Package{RPM,OCI} object attributes
        PackageRPM.__init__(
            mock_pkg_rpm_objs, "pkg", self.config, self.staff, self.modules
        )
        PackageOCI.__init__(
            mock_pkg_oci_objs, "pkg", self.config, self.staff, self.modules
        )

        # Make Package{RPM,OCI}.supports_arch() return True for all archs
        mock_pkg_rpm_objs.supports_arch.return_value = True
        mock_pkg_oci_objs.supports_arch.return_value = True

        # Mock ActionableArchPackage{RPM,OCI} objects
        mock_act_arch_pkg_rpm = Mock(spec=ActionableArchPackageRPM)
        mock_act_arch_pkg_oci = Mock(spec=ActionableArchPackageOCI)
        mock_pkg_rpm_objs.for_arch.return_value = mock_act_arch_pkg_rpm
        mock_pkg_oci_objs.for_arch.return_value = mock_act_arch_pkg_oci

        # Make ActionableArchPackage{RPM,OCI}.build() raise RiftError
        mock_act_arch_pkg_rpm.build.side_effect = RiftError("fake rpm build failure")
        mock_act_arch_pkg_oci.build.side_effect = RiftError("fake oci build failure")

        with self.assertLogs(level="ERROR") as log:
            # Check main returns non-zero exit code
            self.assertEqual(main(["build", "--publish", "pkg"]), 2)

        # Check build failure error in logs.
        self.assertIn(
            "ERROR:root:rpm build failure: fake rpm build failure", log.output
        )
        self.assertIn(
            "ERROR:root:oci build failure: fake oci build failure", log.output
        )

        # Check actionable RPM and OCI package build() and clean() have been
        # called for all supported arch (ie. twice).
        mock_act_arch_pkg_rpm.build.assert_has_calls(
            [call(sign=False, staging=None), call(sign=False, staging=None)]
        )
        mock_act_arch_pkg_rpm.clean.assert_has_calls([call(), call()])
        mock_act_arch_pkg_oci.build.assert_has_calls(
            [call(sign=False, staging=None), call(sign=False, staging=None)]
        )
        mock_act_arch_pkg_rpm.clean.assert_has_calls([call(), call()])
        mock_act_arch_pkg_oci.clean.assert_has_calls([call(), call()])
        # Check actionable RPM and OCI package publish() have not been called
        # because of build failures.
        mock_act_arch_pkg_rpm.publish.assert_not_called()
        mock_act_arch_pkg_oci.publish.assert_not_called()

        # Remove temporary working repo and unregister its deletion at exit
        shutil.rmtree(working_repo)
        atexit.unregister(shutil.rmtree)

    @patch("sys.stdout", new_callable=StringIO)
    @patch("rift.package._project.PackageRPM", autospec=PackageRPM)
    def test_action_build_quiet_success(self, mock_pkg_rpm, mock_stdout):
        """build --quiet does not print build output on success."""
        self.config.set("arch", ["x86_64", "aarch64"])
        self.update_project_conf()
        self.make_pkg(build_requires=[])

        mock_pkg_rpm_objs = mock_pkg_rpm.return_value
        PackageRPM.__init__(
            mock_pkg_rpm_objs, "pkg", self.config, self.staff, self.modules
        )
        mock_pkg_rpm_objs.supports_arch.return_value = True
        mock_act_arch_pkg_rpm = Mock(spec=ActionableArchPackageRPM)
        mock_pkg_rpm_objs.for_arch.return_value = mock_act_arch_pkg_rpm

        self.assertEqual(main(["build", "pkg", "--formats", "rpm", "--quiet"]), 0)

        out = mock_stdout.getvalue()
        self.assertNotIn("Build thread", out)

    @patch("sys.stdout", new_callable=StringIO)
    @patch("rift.controller._build_pkg_variant")
    @patch("rift.package._project.PackageRPM", autospec=PackageRPM)
    def test_action_build_quiet_failure(
        self,
        mock_pkg_rpm,
        mock_build_pkg_variant,
        mock_stdout,
    ):
        """build --quiet prints build output on failure."""
        build_failed = TestResults()
        build_failed.add_failure(
            TestCase("build", "pkg", _DEFAULT_VARIANT, "x86_64", "rpm"),
            1.0,
            err="simulated build failure",
        )
        mock_build_pkg_variant.return_value = build_failed

        self.config.set("arch", ["x86_64"])
        self.update_project_conf()
        self.make_pkg(build_requires=[])

        mock_pkg_rpm_objs = mock_pkg_rpm.return_value
        PackageRPM.__init__(
            mock_pkg_rpm_objs, "pkg", self.config, self.staff, self.modules
        )
        mock_pkg_rpm_objs.supports_arch.return_value = True

        self.assertEqual(main(["build", "pkg", "--formats", "rpm", "--quiet"]), 2)

        self.assertIn(
            "** Build thread build-x86_64-main output: **",
            mock_stdout.getvalue(),
        )

    @patch("rift.package._project.PackageOCI", autospec=PackageOCI)
    @patch("rift.package._project.PackageRPM", autospec=PackageRPM)
    def test_action_test(self, mock_pkg_rpm, mock_pkg_oci):

        # Declare supported archs.
        self.config.set("arch", ["x86_64", "aarch64"])
        self.update_project_conf()

        # Create fake package without build requirement
        self.make_pkg(build_requires=[])

        # Get Package{RPM,OCI} mock instances
        mock_pkg_rpm_objs = mock_pkg_rpm.return_value
        mock_pkg_oci_objs = mock_pkg_oci.return_value
        # Initialize Package{RPM,OCI} object attributes
        PackageRPM.__init__(
            mock_pkg_rpm_objs, "pkg", self.config, self.staff, self.modules
        )
        PackageOCI.__init__(
            mock_pkg_oci_objs, "pkg", self.config, self.staff, self.modules
        )

        # Make Package{RPM,OCI}.supports_arch() return True for all archs
        mock_pkg_rpm_objs.supports_arch.return_value = True
        mock_pkg_oci_objs.supports_arch.return_value = True

        # Mock ActionableArchPackage{RPM,OCI} objects
        mock_act_arch_pkg_rpm = Mock(spec=ActionableArchPackageRPM)
        mock_act_arch_pkg_oci = Mock(spec=ActionableArchPackageOCI)
        mock_pkg_rpm_objs.for_arch.return_value = mock_act_arch_pkg_rpm
        mock_pkg_oci_objs.for_arch.return_value = mock_act_arch_pkg_oci

        # Make ActionableArchPackage{RPM,OCI}.test() return empty but successful
        # test results.
        mock_act_arch_pkg_rpm.test.return_value = TestResults()
        mock_act_arch_pkg_oci.test.return_value = TestResults()

        # Run test on package
        self.assertEqual(main(["test", "pkg"]), 0)

        # Check RPM and OCI package supports_arch() method is called for all
        # supported archs.
        for arch in self.config.get("arch"):
            mock_pkg_rpm_objs.supports_arch.assert_any_call(arch)
            mock_pkg_oci_objs.supports_arch.assert_any_call(arch)

        # Check actionable RPM and OCI package test() method is called for all
        # supported arch (ie. twice).
        mock_act_arch_pkg_rpm.test.assert_has_calls(
            [call(noauto=False, noquit=False), call(noauto=False, noquit=False)]
        )
        mock_act_arch_pkg_oci.test.assert_has_calls(
            [call(noauto=False, noquit=False), call(noauto=False, noquit=False)]
        )

    @patch("rift.package._project.PackageOCI", autospec=PackageOCI)
    @patch("rift.package._project.PackageRPM", autospec=PackageRPM)
    def test_action_test_formats(self, mock_pkg_rpm, mock_pkg_oci):

        # Declare supported archs.
        self.config.set("arch", ["x86_64", "aarch64"])
        self.update_project_conf()

        # Create fake package without build requirement
        self.make_pkg(build_requires=[])

        # Get Package{RPM,OCI} instances mock
        mock_pkg_rpm_objs = mock_pkg_rpm.return_value
        mock_pkg_oci_objs = mock_pkg_oci.return_value
        # Initialize Package{RPM,OCI} object attributes
        PackageRPM.__init__(
            mock_pkg_rpm_objs, "pkg", self.config, self.staff, self.modules
        )
        PackageOCI.__init__(
            mock_pkg_oci_objs, "pkg", self.config, self.staff, self.modules
        )

        # Make Package{RPM,OCI}.supports_arch() return True for all archs
        mock_pkg_rpm_objs.supports_arch.return_value = True
        mock_pkg_oci_objs.supports_arch.return_value = True

        # Mock ActionableArchPackage{RPM,OCI} objects
        mock_act_arch_pkg_rpm = Mock(spec=ActionableArchPackageRPM)
        mock_act_arch_pkg_oci = Mock(spec=ActionableArchPackageOCI)
        mock_pkg_rpm_objs.for_arch.return_value = mock_act_arch_pkg_rpm
        mock_pkg_oci_objs.for_arch.return_value = mock_act_arch_pkg_oci

        # Make ActionableArchPackage{RPM,OCI}.test() return empty but successful
        # test results.
        mock_act_arch_pkg_rpm.test.return_value = TestResults()
        mock_act_arch_pkg_oci.test.return_value = TestResults()

        # Run test on package
        with self.assertLogs(level="INFO") as log:
            self.assertEqual(main(["test", "pkg", "--formats", "rpm"]), 0)

        # Check presence of log message to indicate other formats are skipped.
        self.assertIn(
            "INFO:root:Skipping tests oci package pkg due to restriction on "
            "package formats",
            log.output,
        )

        # Check RPM package supports_arch() method is called for all supported
        # archs.
        for arch in self.config.get("arch"):
            mock_pkg_rpm_objs.supports_arch.assert_any_call(arch)

        # Check OCI package supports_arch() method has not been called called.
        mock_pkg_oci_objs.supports_arch.assert_not_called()

        # Check actionable RPM package test() method is called for all
        # supported arch (ie. twice), as opposed to actionable OCI package
        # test() method.
        mock_act_arch_pkg_rpm.test.assert_has_calls(
            [call(noauto=False, noquit=False), call(noauto=False, noquit=False)]
        )
        mock_act_arch_pkg_oci.test.assert_not_called()

    @patch("rift.package._project.PackageOCI", autospec=PackageOCI)
    @patch("rift.package._project.PackageRPM", autospec=PackageRPM)
    def test_action_test_load_failure(self, mock_pkg_rpm, mock_pkg_oci):

        # Create fake package without build requirement
        self.make_pkg(build_requires=[])

        # Get Package{RPM,OCI} mock instances
        mock_pkg_rpm_objs = mock_pkg_rpm.return_value
        mock_pkg_oci_objs = mock_pkg_oci.return_value
        # Initialize Package{RPM,OCI} object attributes
        PackageRPM.__init__(
            mock_pkg_rpm_objs, "pkg", self.config, self.staff, self.modules
        )
        PackageOCI.__init__(
            mock_pkg_oci_objs, "pkg", self.config, self.staff, self.modules
        )

        # Make Package{RPM,OCI}.load() raise RiftError
        mock_pkg_rpm_objs.load.side_effect = RiftError("fake rpm load failure")
        mock_pkg_oci_objs.load.side_effect = RiftError("fake oci load failure")

        # Mock ActionableArchPackage{RPM,OCI} objects
        mock_act_arch_pkg_rpm = Mock(spec=ActionableArchPackageRPM)
        mock_act_arch_pkg_oci = Mock(spec=ActionableArchPackageOCI)
        mock_pkg_rpm_objs.for_arch.return_value = mock_act_arch_pkg_rpm
        mock_pkg_oci_objs.for_arch.return_value = mock_act_arch_pkg_oci

        with self.assertLogs(level="ERROR") as log:
            self.assertEqual(main(["test", "pkg"]), 2)
        self.assertIn(
            "ERROR:root:Unable to load rpm package: fake rpm load failure", log.output
        )
        self.assertIn(
            "ERROR:root:Unable to load oci package: fake oci load failure", log.output
        )

        # Check actionable RPM and OCI package test() method has not been
        # called.
        mock_act_arch_pkg_rpm.test.assert_not_called()
        mock_act_arch_pkg_oci.test.assert_not_called()

    @patch("rift.package._project.PackageOCI", autospec=PackageOCI)
    @patch("rift.package._project.PackageRPM", autospec=PackageRPM)
    def test_action_test_failure(self, mock_pkg_rpm, mock_pkg_oci):

        # Declare supported archs.
        self.config.set("arch", ["x86_64", "aarch64"])
        self.update_project_conf()

        # Create fake package without build requirement
        self.make_pkg(build_requires=[])

        # Get Package{RPM,OCI} mock instances
        mock_pkg_rpm_objs = mock_pkg_rpm.return_value
        mock_pkg_oci_objs = mock_pkg_oci.return_value
        # Initialize Package{RPM,OCI} object attributes
        PackageRPM.__init__(
            mock_pkg_rpm_objs, "pkg", self.config, self.staff, self.modules
        )
        PackageOCI.__init__(
            mock_pkg_oci_objs, "pkg", self.config, self.staff, self.modules
        )

        # Make Package{RPM,OCI}.supports_arch() return True for all archs
        mock_pkg_rpm_objs.supports_arch.return_value = True
        mock_pkg_oci_objs.supports_arch.return_value = True

        # Mock ActionableArchPackage{RPM,OCI} objects
        mock_act_arch_pkg_rpm = Mock(spec=ActionableArchPackageRPM)
        mock_act_arch_pkg_oci = Mock(spec=ActionableArchPackageOCI)
        mock_pkg_rpm_objs.for_arch.return_value = mock_act_arch_pkg_rpm
        mock_pkg_oci_objs.for_arch.return_value = mock_act_arch_pkg_oci

        # Make ActionableArchPackage{RPM,OCI}.test() return results with one
        # failure.
        test_results = TestResults()
        test_results.add_failure(
            TestCase("fake", "pkg", _DEFAULT_VARIANT, "x86_64", "rpm"), 0, None, None
        )
        mock_act_arch_pkg_rpm.test.return_value = test_results
        mock_act_arch_pkg_oci.test.return_value = test_results

        # Run test on package and check main returns non-zero exit code
        self.assertEqual(main(["test", "pkg"]), 2)

        # Check RPM and OCI package supports_arch() method is called for all
        # supported archs.
        for arch in self.config.get("arch"):
            mock_pkg_rpm_objs.supports_arch.assert_any_call(arch)
            mock_pkg_oci_objs.supports_arch.assert_any_call(arch)

        # Check actionable RPM and OCI package test() method is called for all
        # supported arch (ie. twice).
        mock_act_arch_pkg_rpm.test.assert_has_calls(
            [call(noauto=False, noquit=False), call(noauto=False, noquit=False)]
        )
        mock_act_arch_pkg_oci.test.assert_has_calls(
            [call(noauto=False, noquit=False), call(noauto=False, noquit=False)]
        )

    @patch("rift.package._project.PackageOCI", autospec=PackageOCI)
    @patch("rift.package._project.PackageRPM", autospec=PackageRPM)
    def test_action_test_skip_unsupported_arch(self, mock_pkg_rpm, mock_pkg_oci):

        # Declare multiple supported archs.
        self.config.set("arch", ["x86_64", "aarch64"])
        self.update_project_conf()

        # Create fake package without build requirement
        self.make_pkg(build_requires=[])

        # Get Package{RPM,OCI} mock instances
        mock_pkg_rpm_objs = mock_pkg_rpm.return_value
        mock_pkg_oci_objs = mock_pkg_oci.return_value
        # Initialize Package{RPM,OCI} object attributes
        PackageRPM.__init__(
            mock_pkg_rpm_objs, "pkg", self.config, self.staff, self.modules
        )
        PackageOCI.__init__(
            mock_pkg_oci_objs, "pkg", self.config, self.staff, self.modules
        )

        # Mock ActionableArchPackage{RPM,OCI} objects
        mock_act_arch_pkg_rpm = Mock(spec=ActionableArchPackageRPM)
        mock_act_arch_pkg_oci = Mock(spec=ActionableArchPackageOCI)
        mock_pkg_rpm_objs.for_arch.return_value = mock_act_arch_pkg_rpm
        mock_pkg_oci_objs.for_arch.return_value = mock_act_arch_pkg_oci

        # Make ActionableArchPackage{RPM,OCI}.test() return empty but successful
        # test results.
        mock_act_arch_pkg_rpm.test.return_value = TestResults()
        mock_act_arch_pkg_oci.test.return_value = TestResults()

        # Run test with PackageRPM.supports_arch() that returns True only for
        # x86_64 and PackageOCI.supports_arch() that returns True only for
        # aarch64.
        with patch.object(
            mock_pkg_rpm_objs, "supports_arch", new=lambda arch: arch == "x86_64"
        ):
            with patch.object(
                mock_pkg_oci_objs, "supports_arch", new=lambda arch: arch == "aarch64"
            ):
                with self.assertLogs(level="INFO") as log:
                    self.assertEqual(main(["test", "pkg"]), 0)
        # Check skipping arch info in logs.
        self.assertIn(
            "INFO:root:Skipping test on architecture aarch64 not supported by "
            "rpm package pkg",
            log.output,
        )
        self.assertIn(
            "INFO:root:Skipping test on architecture x86_64 not supported by "
            "oci package pkg",
            log.output,
        )

        # Check actionable RPM and OCI package test() has been called only once
        # (for x86_64).
        mock_act_arch_pkg_rpm.test.assert_has_calls([call(noauto=False, noquit=False)])
        mock_act_arch_pkg_oci.test.assert_has_calls([call(noauto=False, noquit=False)])

    def _setup_action_test_variants(self, test_side_effect):
        """Return package mock with 2 variants on 2 architectures and its actionable."""
        mock_pkg_rpm = Mock(spec=PackageRPM)
        variants = ["variant1", "variant2"]
        self.config.set("arch", ["x86_64", "aarch64"])
        self.update_project_conf()
        self.make_pkg(build_requires=[], formats=["rpm"], variants=variants)

        mock_pkg_rpm_objs = mock_pkg_rpm
        PackageRPM.__init__(
            mock_pkg_rpm_objs, "pkg", self.config, self.staff, self.modules
        )
        mock_pkg_rpm_objs.variants = variants
        mock_pkg_rpm_objs.supports_arch.return_value = True
        mock_act = Mock(spec=ActionableArchPackageRPM)
        mock_act.test.side_effect = test_side_effect
        mock_pkg_rpm_objs.for_arch.return_value = mock_act
        return mock_pkg_rpm_objs, mock_act

    def test_action_test_parallel(self):
        """test runs every architecture and variant in parallel threads."""
        # Barrier is released only if the 4 matrix jobs overlap.
        barrier = threading.Barrier(4, timeout=30)

        def _test(**kwargs):
            barrier.wait()
            return TestResults()

        mock_pkg, mock_act = self._setup_action_test_variants(_test)
        with patch("rift.package._project.PackageRPM", return_value=mock_pkg):
            self.assertEqual(main(["test", "pkg", "--formats", "rpm"]), 0)
        # Check tests have been run once per job of the matrix: 2 architectures
        # (x86_64, aarch64) x 2 variants (variant1, variant2).
        self.assertEqual(mock_act.test.call_count, 4)
        # Package is loaded once for the whole matrix
        mock_pkg.load.assert_called_once_with()

    @patch("rift.controller.RiftThread")
    def test_action_test_seq(self, mock_rift_thread):
        """test --seq does not start any thread."""
        mock_pkg, mock_act = self._setup_action_test_variants(
            lambda **kwargs: TestResults()
        )
        with patch("rift.package._project.PackageRPM", return_value=mock_pkg):
            self.assertEqual(
                main(["test", "pkg", "--formats", "rpm", "--seq", "-q"]), 0
            )
        # Check no thread has been spawned.
        mock_rift_thread.assert_not_called()
        # Check tests have been run once per job of the matrix: 2 architectures
        # (x86_64, aarch64) x 2 variants (variant1, variant2).
        self.assertEqual(mock_act.test.call_count, 4)
        mock_act.test.assert_called_with(noauto=False, noquit=False)

    def test_action_test_worker_crash(self):
        """test fails when a worker thread crashes."""

        def _test(**kwargs):
            raise RiftError("VM is already running")

        mock_pkg, _ = self._setup_action_test_variants(_test)
        with patch("rift.package._project.PackageRPM", return_value=mock_pkg):
            junit = make_temp_file("")
            self.assertEqual(
                main(["test", "pkg", "--formats", "rpm", "--junit", junit.name]), 2
            )
            with open(junit.name, encoding="utf-8") as fh:
                content = fh.read()
        # Check each crashed job is reported as a failure in the JUnit report, for
        # the 4 jobs of the matrix: 2 architectures (x86_64, aarch64) x 2 variants
        # (variant1, variant2).
        self.assertEqual(content.count("<failure"), 4)

    @patch("sys.stdout", new_callable=StringIO)
    @patch("rift.controller.StagingRepository")
    @patch("rift.package._project.PackageOCI", autospec=PackageOCI)
    @patch("rift.package._project.PackageRPM", autospec=PackageRPM)
    def test_action_validate(
        self, mock_pkg_rpm, mock_pkg_oci, mock_staging_repo_cls, mock_stdout
    ):

        # Declare supported archs.
        self.config.set("arch", ["x86_64", "aarch64"])
        self.update_project_conf()

        # Create fake package without build requirement
        self.make_pkg(build_requires=[])

        # Get Package{RPM,OCI} mock instances
        mock_pkg_rpm_objs = mock_pkg_rpm.return_value
        mock_pkg_oci_objs = mock_pkg_oci.return_value
        # Initialize Package{RPM,OCI} object attributes
        PackageRPM.__init__(
            mock_pkg_rpm_objs, "pkg", self.config, self.staff, self.modules
        )
        PackageOCI.__init__(
            mock_pkg_oci_objs, "pkg", self.config, self.staff, self.modules
        )

        # Make Package{RPM,OCI}.supports_arch() return True for all archs
        mock_pkg_rpm_objs.supports_arch.return_value = True
        mock_pkg_oci_objs.supports_arch.return_value = True

        # Mock ActionableArchPackage{RPM,OCI} objects
        mock_act_arch_pkg_rpm = Mock(spec=ActionableArchPackageRPM)
        mock_act_arch_pkg_oci = Mock(spec=ActionableArchPackageOCI)
        mock_pkg_rpm_objs.for_arch.return_value = mock_act_arch_pkg_rpm
        mock_pkg_oci_objs.for_arch.return_value = mock_act_arch_pkg_oci

        # Make ActionableArchPackage{RPM,OCI}.test() return empty but successful
        # test results.
        mock_act_arch_pkg_rpm.test.return_value = TestResults()
        mock_act_arch_pkg_oci.test.return_value = TestResults()
        # Mock StagingRepository object.
        mock_staging_repo = Mock()
        mock_staging_repo_cls.return_value = mock_staging_repo

        # Run validate on pkg
        self.assertEqual(main(["validate", "pkg"]), 0)

        out = mock_stdout.getvalue()
        self.assertIn("** Validate thread validate-x86_64-main output: **", out)
        self.assertIn("** Validate thread validate-aarch64-main output: **", out)

        # Check RPM package supports_arch() method is called for all supported
        # archs.
        for arch in self.config.get("arch"):
            mock_pkg_rpm_objs.supports_arch.assert_any_call(arch)
            mock_pkg_oci_objs.supports_arch.assert_any_call(arch)

        # Check RPM and OCI package check() once per package (not per arch).
        mock_pkg_rpm_objs.check.assert_called_once_with()
        mock_pkg_oci_objs.check.assert_called_once_with()

        # Check actionable RPM and OCI package build(), publish(staging),
        # test() and clean() methods are called for all supported arch (ie.
        # twice).
        mock_act_arch_pkg_rpm.build.assert_has_calls(
            [
                call(sign=False, staging=mock_staging_repo),
                call(sign=False, staging=mock_staging_repo),
            ]
        )
        mock_act_arch_pkg_oci.build.assert_has_calls(
            [
                call(sign=False, staging=mock_staging_repo),
                call(sign=False, staging=mock_staging_repo),
            ]
        )
        mock_act_arch_pkg_rpm.publish.assert_has_calls(
            [call(staging=mock_staging_repo), call(staging=mock_staging_repo)]
        )
        mock_act_arch_pkg_oci.publish.assert_has_calls(
            [call(staging=mock_staging_repo), call(staging=mock_staging_repo)]
        )
        mock_act_arch_pkg_rpm.test.assert_has_calls(
            [
                call(noauto=False, staging=mock_staging_repo, noquit=False),
                call(noauto=False, staging=mock_staging_repo, noquit=False),
            ]
        )
        mock_act_arch_pkg_oci.test.assert_has_calls(
            [
                call(noauto=False, staging=mock_staging_repo, noquit=False),
                call(noauto=False, staging=mock_staging_repo, noquit=False),
            ]
        )
        mock_act_arch_pkg_rpm.clean.assert_has_calls(
            [call(noquit=False), call(noquit=False)]
        )
        mock_act_arch_pkg_oci.clean.assert_has_calls(
            [call(noquit=False), call(noquit=False)]
        )

    @patch("sys.stdout", new_callable=StringIO)
    @patch("rift.controller.StagingRepository")
    @patch("rift.package._project.PackageOCI", autospec=PackageOCI)
    @patch("rift.package._project.PackageRPM", autospec=PackageRPM)
    def test_action_validate_quiet_success(
        self, mock_pkg_rpm, mock_pkg_oci, mock_staging_repo_cls, mock_stdout
    ):
        """validate --quiet does not print build output on success."""
        self.config.set("arch", ["x86_64", "aarch64"])
        self.update_project_conf()
        self.make_pkg(build_requires=[])

        mock_pkg_rpm_objs = mock_pkg_rpm.return_value
        mock_pkg_oci_objs = mock_pkg_oci.return_value
        PackageRPM.__init__(
            mock_pkg_rpm_objs, "pkg", self.config, self.staff, self.modules
        )
        PackageOCI.__init__(
            mock_pkg_oci_objs, "pkg", self.config, self.staff, self.modules
        )
        mock_pkg_rpm_objs.supports_arch.return_value = True
        mock_pkg_oci_objs.supports_arch.return_value = True
        mock_act_arch_pkg_rpm = Mock(spec=ActionableArchPackageRPM)
        mock_act_arch_pkg_oci = Mock(spec=ActionableArchPackageOCI)
        mock_pkg_rpm_objs.for_arch.return_value = mock_act_arch_pkg_rpm
        mock_pkg_oci_objs.for_arch.return_value = mock_act_arch_pkg_oci
        mock_act_arch_pkg_rpm.test.return_value = TestResults()
        mock_act_arch_pkg_oci.test.return_value = TestResults()
        mock_staging_repo = Mock()
        mock_staging_repo_cls.return_value = mock_staging_repo

        self.assertEqual(main(["validate", "pkg", "--quiet"]), 0)

        out = mock_stdout.getvalue()
        self.assertNotIn("Validate thread", out)

    @patch("sys.stdout", new_callable=StringIO)
    @patch("rift.controller._validate_pkg_variant")
    @patch("rift.controller.StagingRepository")
    @patch("rift.package._project.PackageOCI", autospec=PackageOCI)
    @patch("rift.package._project.PackageRPM", autospec=PackageRPM)
    def test_action_validate_quiet_failure(
        self,
        mock_pkg_rpm,
        mock_pkg_oci,
        mock_staging_repo_cls,
        mock_validate_pkg_variant,
        mock_stdout,
    ):
        """validate --quiet prints build output on failure."""
        validate_failed = TestResults()
        validate_failed.add_failure(
            TestCase("build", "pkg", _DEFAULT_VARIANT, "x86_64", "rpm"),
            1.0,
            err="simulated validate failure",
        )
        mock_validate_pkg_variant.return_value = validate_failed
        mock_staging_repo_cls.return_value = Mock()

        self.config.set("arch", ["x86_64"])
        self.update_project_conf()
        self.make_pkg(build_requires=[])

        mock_pkg_rpm_objs = mock_pkg_rpm.return_value
        mock_pkg_oci_objs = mock_pkg_oci.return_value
        PackageRPM.__init__(
            mock_pkg_rpm_objs, "pkg", self.config, self.staff, self.modules
        )
        PackageOCI.__init__(
            mock_pkg_oci_objs, "pkg", self.config, self.staff, self.modules
        )
        mock_pkg_rpm_objs.supports_arch.return_value = True
        mock_pkg_oci_objs.supports_arch.return_value = True

        self.assertEqual(main(["validate", "pkg", "--quiet"]), 2)

        self.assertIn(
            "** Validate thread validate-x86_64-main output: **",
            mock_stdout.getvalue(),
        )

    @patch("sys.stdout", new_callable=StringIO)
    @patch("rift.controller._validate_pkg_variant")
    @patch("rift.controller.StagingRepository")
    @patch("rift.package._project.PackageRPM", autospec=PackageRPM)
    def test_action_validate_quiet_worker_crash(
        self,
        mock_pkg_rpm,
        mock_staging_repo_cls,
        mock_validate_pkg_variant,
        mock_stdout,
    ):
        """validate --quiet reports worker crash and prints its output."""
        mock_validate_pkg_variant.side_effect = RuntimeError("worker crash")
        mock_staging_repo_cls.return_value = Mock()

        self.config.set("arch", ["x86_64"])
        self.update_project_conf()
        self.make_pkg(build_requires=[], formats=["rpm"])

        mock_pkg_rpm_objs = mock_pkg_rpm.return_value
        PackageRPM.__init__(
            mock_pkg_rpm_objs, "pkg", self.config, self.staff, self.modules
        )
        mock_pkg_rpm_objs.supports_arch.return_value = True

        self.assertEqual(main(["validate", "pkg", "--quiet"]), 2)

        # Check the buffered output of the failed thread is printed in quiet mode
        # after worker crash.
        out = mock_stdout.getvalue()
        self.assertIn("** Validate thread validate-x86_64-main output: **", out)
        self.assertIn("RuntimeError: worker crash", out)

    @patch("rift.controller.PackagesDependencyGraph")
    def test_build_graph(self, mock_graph_class):
        """Test build builds dependency graph when tracking is enabled."""
        # Enable dependency tracking in configuration
        self.config.set("dependency_tracking", True)
        self.update_project_conf()
        main(["build", "pkg"])
        mock_graph_class.from_project.assert_called_once()

    @patch("rift.controller.ProjectPackages")
    @patch("rift.controller.PackagesDependencyGraph")
    def test_build_graph_tracking_disabled(
        self, mock_graph_class, mock_project_packages_class
    ):
        """Test build skips dependency graph when tracking is disabled."""
        # Return empty list of packages with Package.list() to avoid actual
        # build iterations.
        mock_project_packages_class.list.return_value = []
        # By default, dependency tracking is disabled
        main(["build", "pkg"])
        mock_graph_class.from_project.assert_not_called()

    @patch("rift.controller.ProjectPackages")
    @patch("rift.controller.PackagesDependencyGraph")
    def test_build_graph_skip_deps(self, mock_graph_class, mock_project_packages_class):
        """Test build --skip-deps does not build graph of packages dependencies."""
        # Return empty list of packages with Package.list() to avoid actual
        # build iterations.
        mock_project_packages_class.list.return_value = []
        # Enable dependency tracking in configuration
        self.config.set("dependency_tracking", True)
        self.update_project_conf()
        main(["build", "--skip-deps", "pkg"])
        mock_graph_class.from_project.assert_not_called()

    @patch("rift.controller.PackagesDependencyGraph")
    def test_validate_graph(self, mock_graph_class):
        """Test validate builds dependency graph when tracking is enabled."""
        # Enable dependency tracking in configuration
        self.config.set("dependency_tracking", True)
        self.update_project_conf()
        main(["validate", "pkg"])
        mock_graph_class.from_project.assert_called_once()

    @patch("rift.controller.ProjectPackages")
    @patch("rift.controller.PackagesDependencyGraph")
    def test_validate_graph_tracking_disabled(
        self, mock_graph_class, mock_project_packages_class
    ):
        """Test validate skips dependency graph when tracking is disabled."""
        # Return empty list of packages with Package.list() to avoid actual
        # build iterations.
        mock_project_packages_class.list.return_value = []
        # By default, dependency tracking is disabled
        main(["validate", "pkg"])
        mock_graph_class.from_project.assert_not_called()

    @patch("rift.controller.ProjectPackages")
    @patch("rift.controller.PackagesDependencyGraph")
    def test_validate_graph_skip_deps(
        self, mock_graph_class, mock_project_packages_class
    ):
        """Test validate --skip-deps does not build graph of packages dependencies."""
        # Return empty list of packages with Package.list() to avoid actual
        # build iterations.
        mock_project_packages_class.list.return_value = []
        self.config.set("dependency_tracking", True)
        self.update_project_conf()
        main(["validate", "--skip-deps", "pkg"])
        mock_graph_class.from_project.assert_not_called()

    def test_get_packages_to_build_tracking_disabled(self):
        """Test get_packages_to_build() returns given pkgs when tracking off."""
        args = Mock()
        args.skip_deps = False
        args.packages = ["pkg"]
        pkgs = get_packages_to_build(self.config, self.staff, self.modules, args)
        self.assertEqual([pkg.name for pkg in pkgs], ["pkg"])

    def test_get_packages_to_build_skip_deps(self):
        """Test get_packages_to_build() returns given pkgs with skip_deps."""
        self.config.set("dependency_tracking", True)
        args = Mock()
        args.skip_deps = True
        args.packages = ["pkg"]
        pkgs = get_packages_to_build(self.config, self.staff, self.modules, args)
        self.assertEqual([pkg.name for pkg in pkgs], ["pkg"])

    def test_get_packages_to_build_no_package(self):
        """Test get_packages_to_build() is empty for unknown package."""
        self.config.set("dependency_tracking", True)
        args = Mock()
        args.skip_deps = False
        args.packages = ["pkg"]
        pkgs = get_packages_to_build(self.config, self.staff, self.modules, args)
        # Package 'pkg' does not exist in project directory, graph solving must
        # return an empty list.
        self.assertEqual(pkgs, [])

    @patch("rift.package.rpm.Mock")
    def test_get_packages_to_build_package_order(self, mock_mock):
        """Test get_packages_to_build() orders reverse dependencies."""
        """
        Test get_packages_to_build() returns correctly ordered list of reverse
        dependencies.
        """
        self.make_pkg(name="libone", metadata={"depends": "libtwo"})
        self.make_pkg(
            name="libtwo",
        )
        self.make_pkg(name="my-software", metadata={"depends": ["libone", "libtwo"]})
        # Enable tracking, disable --skip-deps
        self.config.set("dependency_tracking", True)
        args = Mock()
        args.skip_deps = False
        args.packages = ["libone"]
        # mock Mock.read_spec to return spec file content directly read on host
        mock_mock.return_value.read_spec = read_file
        pkgs = get_packages_to_build(self.config, self.staff, self.modules, args)
        # Package my-software must be present after libone in the ordered list
        # of build requirements, for all supported formats.
        self.assertEqual(len(pkgs), 4)
        self.assertEqual(
            [pkg.name for pkg in pkgs if isinstance(pkg, PackageRPM)],
            ["libone", "my-software"],
        )
        self.assertEqual(
            [pkg.name for pkg in pkgs if isinstance(pkg, PackageOCI)],
            ["libone", "my-software"],
        )

        args.skip_deps = False
        args.packages = ["libone", "libtwo"]
        pkgs = get_packages_to_build(self.config, self.staff, self.modules, args)
        # Package libone must be present after libtwo and my-software must be
        # present after both libtwo and libone in the ordered list of build
        # requirements, for all supported formats.
        self.assertEqual(len(pkgs), 6)
        self.assertEqual(
            [pkg.name for pkg in pkgs if isinstance(pkg, PackageRPM)],
            ["libtwo", "libone", "my-software"],
        )
        self.assertEqual(
            [pkg.name for pkg in pkgs if isinstance(pkg, PackageOCI)],
            ["libtwo", "libone", "my-software"],
        )

    @patch("rift.package.rpm.Mock")
    def test_get_packages_to_build_package_order_rpm_spec(self, mock_mock):
        """
        Test get_packages_to_build() returns correctly ordered list of reverse
        dependencies when expressed in spec files for RPM format.
        """
        self.make_pkg(
            name="libone",
            build_requires=["libtwo-devel"],
            subpackages=[SubPackage("libone-bin"), SubPackage("libone-devel")],
        )
        self.make_pkg(
            name="libtwo",
            subpackages=[SubPackage("libtwo-bin"), SubPackage("libtwo-devel")],
        )
        self.make_pkg(name="my-software", build_requires=["libone-devel, libtwo-devel"])
        # Enable tracking, disable --skip-deps
        self.config.set("dependency_tracking", True)
        args = Mock()
        args.skip_deps = False
        args.packages = ["libone"]
        # mock Mock.read_spec to return spec file content directly read on host
        mock_mock.return_value.read_spec = read_file
        pkgs = get_packages_to_build(self.config, self.staff, self.modules, args)
        # RPM package my-software must be present after RPM libone in the
        # ordered list of build requirements.
        self.assertEqual(
            [pkg.name for pkg in pkgs if isinstance(pkg, PackageRPM)],
            ["libone", "my-software"],
        )
        # Dependency solving does not work in OCI format because dependencies
        # are expressed in RPM spec file only.
        self.assertEqual(
            [pkg.name for pkg in pkgs if isinstance(pkg, PackageOCI)], ["libone"]
        )

        args.skip_deps = False
        args.packages = ["libone", "libtwo"]
        pkgs = get_packages_to_build(self.config, self.staff, self.modules, args)
        # RPM package libone must be present after RPM libtwo and RPM
        # my-software must be present after both RPM libtwo and RPM libone in
        # the ordered list of build requirements.
        self.assertEqual(
            [pkg.name for pkg in pkgs if isinstance(pkg, PackageRPM)],
            ["libtwo", "libone", "my-software"],
        )
        # Dependency solving does not work in OCI format because dependencies
        # are expressed in RPM spec file only.
        self.assertEqual(
            [pkg.name for pkg in pkgs if isinstance(pkg, PackageOCI)],
            ["libone", "libtwo"],
        )

    @patch("rift.package.rpm.Mock")
    def test_get_packages_to_build_cyclic_deps(self, mock_mock):
        """Test get_packages_to_build() orders reverse dependencies."""
        self.make_pkg(name="libone", metadata={"depends": "libtwo"})
        self.make_pkg(name="libtwo", metadata={"depends": "libthree"})
        self.make_pkg(name="libthree", metadata={"depends": "libone"})
        # Enable tracking, disable --skip-deps
        self.config.set("dependency_tracking", True)
        args = Mock()
        args.skip_deps = False
        args.packages = ["libone"]
        # mock Mock.read_spec to return spec file content directly read on host
        mock_mock.return_value.read_spec = read_file
        with self.assertLogs(level="DEBUG") as cm:
            pkgs = get_packages_to_build(self.config, self.staff, self.modules, args)
        # Package libone must be present after libtwo and my-software must be
        # present after both libtwo and libone in the order list of build
        # requirements.
        self.assertEqual(len(pkgs), 6)
        self.assertCountEqual(
            [pkg.name for pkg in pkgs if isinstance(pkg, PackageRPM)],
            ["libthree", "libtwo", "libone"],
        )
        self.assertEqual(
            [pkg.name for pkg in pkgs if isinstance(pkg, PackageOCI)],
            ["libthree", "libtwo", "libone"],
        )
        self.assertIn(
            "DEBUG:root:       ⥀ Loop detected on node rpm:libone at depth 2: "
            "rpm:libone→rpm:libthree→rpm:libtwo→rpm:libone",
            cm.output,
        )
        self.assertIn(
            "DEBUG:root:       ⥀ Loop detected on node oci:libone at depth 2: "
            "oci:libone→oci:libthree→oci:libtwo→oci:libone",
            cm.output,
        )

    @patch("rift.controller.StagingRepository")
    @patch("rift.package._project.PackageOCI", autospec=PackageOCI)
    @patch("rift.package._project.PackageRPM", autospec=PackageRPM)
    def test_action_validate_formats(
        self, mock_pkg_rpm, mock_pkg_oci, mock_staging_repo_cls
    ):

        # Declare supported archs.
        self.config.set("arch", ["x86_64", "aarch64"])
        self.update_project_conf()

        # Create fake package without build requirement
        self.make_pkg(build_requires=[])

        # Get Package{RPM,OCI} instances mock
        mock_pkg_rpm_objs = mock_pkg_rpm.return_value
        mock_pkg_oci_objs = mock_pkg_oci.return_value
        # Initialize Package{RPM,OCI} object attributes
        PackageRPM.__init__(
            mock_pkg_rpm_objs, "pkg", self.config, self.staff, self.modules
        )
        PackageOCI.__init__(
            mock_pkg_oci_objs, "pkg", self.config, self.staff, self.modules
        )

        # Make Package{RPM,OCI}.supports_arch() return True for all archs
        mock_pkg_rpm_objs.supports_arch.return_value = True
        mock_pkg_oci_objs.supports_arch.return_value = True

        # Mock ActionableArchPackage{RPM,OCI} objects
        mock_act_arch_pkg_rpm = Mock(spec=ActionableArchPackageRPM)
        mock_act_arch_pkg_oci = Mock(spec=ActionableArchPackageOCI)
        mock_pkg_rpm_objs.for_arch.return_value = mock_act_arch_pkg_rpm
        mock_pkg_oci_objs.for_arch.return_value = mock_act_arch_pkg_oci

        # Make ActionableArchPackage{RPM,OCI}.test() return empty but successful
        # test results.
        mock_act_arch_pkg_rpm.test.return_value = TestResults()
        mock_act_arch_pkg_oci.test.return_value = TestResults()
        # Mock StagingRepository object.
        mock_staging_repo = Mock()
        mock_staging_repo_cls.return_value = mock_staging_repo

        # Run validate on pkg
        with self.assertLogs(level="INFO") as log:
            self.assertEqual(main(["validate", "pkg", "--formats", "rpm"]), 0)

        # Check presence of log message to indicate other formats are skipped.
        self.assertIn(
            "INFO:root:Skipping validation of oci package pkg due to "
            "restriction on package formats",
            log.output,
        )

        # Check RPM package supports_arch() method is called for all supported
        # archs.
        for arch in self.config.get("arch"):
            mock_pkg_rpm_objs.supports_arch.assert_any_call(arch)

        # Check OCI package supports_arch() method has not been called called.
        mock_pkg_oci_objs.supports_arch.assert_not_called()

        # Check RPM package check() once per package, not OCI.
        mock_pkg_rpm_objs.check.assert_called_once_with()
        mock_pkg_oci_objs.check.assert_not_called()

        # Check actionable RPM package build(), publish(staging), test() and
        # clean() methods are called for all supported arch (ie. twice), as
        # opposed to actionable OCI package method.
        mock_act_arch_pkg_rpm.build.assert_has_calls(
            [
                call(sign=False, staging=mock_staging_repo),
                call(sign=False, staging=mock_staging_repo),
            ]
        )
        mock_act_arch_pkg_oci.build.assert_not_called()
        mock_act_arch_pkg_rpm.publish.assert_has_calls(
            [call(staging=mock_staging_repo), call(staging=mock_staging_repo)]
        )
        mock_act_arch_pkg_oci.publish.assert_not_called()
        mock_act_arch_pkg_rpm.test.assert_has_calls(
            [
                call(noauto=False, staging=mock_staging_repo, noquit=False),
                call(noauto=False, staging=mock_staging_repo, noquit=False),
            ]
        )
        mock_act_arch_pkg_oci.test.assert_not_called()
        mock_act_arch_pkg_rpm.clean.assert_has_calls(
            [call(noquit=False), call(noquit=False)]
        )
        mock_act_arch_pkg_oci.clean.assert_not_called()

    @patch("rift.package._project.PackageOCI", autospec=PackageOCI)
    @patch("rift.package._project.PackageRPM", autospec=PackageRPM)
    def test_action_validate_load_failure(self, mock_pkg_rpm, mock_pkg_oci):

        # Create fake package without build requirement
        self.make_pkg(build_requires=[])

        # Get Package{RPM,OCI} mock instances
        mock_pkg_rpm_objs = mock_pkg_rpm.return_value
        mock_pkg_oci_objs = mock_pkg_oci.return_value
        # Initialize Package{RPM,OCI} object attributes
        PackageRPM.__init__(
            mock_pkg_rpm_objs, "pkg", self.config, self.staff, self.modules
        )
        PackageOCI.__init__(
            mock_pkg_oci_objs, "pkg", self.config, self.staff, self.modules
        )

        # Make Package{RPM,OCI}.load() raise RiftError
        mock_pkg_rpm_objs.load.side_effect = RiftError("fake rpm load failure")
        mock_pkg_oci_objs.load.side_effect = RiftError("fake oci load failure")

        # Mock ActionableArchPackage{RPM,OCI} objects
        mock_act_arch_pkg_rpm = Mock(spec=ActionableArchPackageRPM)
        mock_act_arch_pkg_oci = Mock(spec=ActionableArchPackageOCI)
        mock_pkg_rpm_objs.for_arch.return_value = mock_act_arch_pkg_rpm
        mock_pkg_oci_objs.for_arch.return_value = mock_act_arch_pkg_oci

        with self.assertLogs(level="ERROR") as log:
            self.assertEqual(main(["validate", "pkg"]), 2)
        self.assertIn(
            "ERROR:root:Unable to load rpm package: fake rpm load failure", log.output
        )
        self.assertIn(
            "ERROR:root:Unable to load oci package: fake oci load failure", log.output
        )

        # Check RPM and OCI package check() method has not been called.
        mock_pkg_rpm_objs.check.assert_not_called()
        mock_pkg_oci_objs.check.assert_not_called()

        # Check actionable RPM and OCI package build(), publish(), test() and
        # clean() have not been called.
        mock_act_arch_pkg_rpm.build.assert_not_called()
        mock_act_arch_pkg_oci.build.assert_not_called()
        mock_act_arch_pkg_rpm.publish.assert_not_called()
        mock_act_arch_pkg_oci.publish.assert_not_called()
        mock_act_arch_pkg_rpm.test.assert_not_called()
        mock_act_arch_pkg_oci.test.assert_not_called()
        mock_act_arch_pkg_rpm.clean.assert_not_called()
        mock_act_arch_pkg_oci.clean.assert_not_called()

    @patch("rift.package._project.PackageOCI", autospec=PackageOCI)
    @patch("rift.package._project.PackageRPM", autospec=PackageRPM)
    def test_action_validate_check_failure(self, mock_pkg_rpm, mock_pkg_oci):

        # Declare multiple supported archs.
        self.config.set("arch", ["x86_64", "aarch64"])
        self.update_project_conf()

        # Create fake package without build requirement
        self.make_pkg(build_requires=[])

        # Get Package{RPM,OCI} mock instances
        mock_pkg_rpm_objs = mock_pkg_rpm.return_value
        mock_pkg_oci_objs = mock_pkg_oci.return_value
        # Initialize Package{RPM,OCI} object attributes
        PackageRPM.__init__(
            mock_pkg_rpm_objs, "pkg", self.config, self.staff, self.modules
        )
        PackageOCI.__init__(
            mock_pkg_oci_objs, "pkg", self.config, self.staff, self.modules
        )

        # Make Package{RPM,OCI}.supports_arch() return True for all archs
        mock_pkg_rpm_objs.supports_arch.return_value = True
        mock_pkg_oci_objs.supports_arch.return_value = True

        # Make Package{RPM,OCI}.check() raise RiftError
        mock_pkg_rpm_objs.check.side_effect = RiftError("fake rpm check failure")
        mock_pkg_oci_objs.check.side_effect = RiftError("fake oci check failure")

        # Mock ActionableArchPackage{RPM,OCI} objects
        mock_act_arch_pkg_rpm = Mock(spec=ActionableArchPackageRPM)
        mock_act_arch_pkg_oci = Mock(spec=ActionableArchPackageOCI)
        mock_pkg_rpm_objs.for_arch.return_value = mock_act_arch_pkg_rpm
        mock_pkg_oci_objs.for_arch.return_value = mock_act_arch_pkg_oci

        with self.assertLogs(level="ERROR") as log:
            self.assertEqual(main(["validate", "pkg"]), 2)
        self.assertIn(
            "ERROR:root:Static analysis of rpm package failed: fake rpm check failure",
            log.output,
        )
        self.assertIn(
            "ERROR:root:Static analysis of oci package failed: fake oci check failure",
            log.output,
        )

        # Check RPM and OCI package load() and check() once per package.
        mock_pkg_rpm_objs.load.assert_called_once_with()
        mock_pkg_oci_objs.load.assert_called_once_with()
        mock_pkg_rpm_objs.check.assert_called_once_with()
        mock_pkg_oci_objs.check.assert_called_once_with()

        # Check actionable RPM and OCI package build(), publish(), test() and
        # clean() have not been called.
        mock_act_arch_pkg_rpm.build.assert_not_called()
        mock_act_arch_pkg_oci.build.assert_not_called()
        mock_act_arch_pkg_rpm.publish.assert_not_called()
        mock_act_arch_pkg_oci.publish.assert_not_called()
        mock_act_arch_pkg_rpm.test.assert_not_called()
        mock_act_arch_pkg_oci.test.assert_not_called()
        mock_act_arch_pkg_rpm.clean.assert_not_called()
        mock_act_arch_pkg_oci.clean.assert_not_called()

    @patch("rift.controller.StagingRepository")
    @patch("rift.package._project.PackageOCI", autospec=PackageOCI)
    @patch("rift.package._project.PackageRPM", autospec=PackageRPM)
    def test_action_validate_build_failure(
        self, mock_pkg_rpm, mock_pkg_oci, mock_staging_repo_cls
    ):

        # Declare multiple supported archs.
        self.config.set("arch", ["x86_64", "aarch64"])
        self.update_project_conf()

        # Create fake package without build requirement
        self.make_pkg(build_requires=[])

        # Get Package{RPM,OCI} mock instances
        mock_pkg_rpm_objs = mock_pkg_rpm.return_value
        mock_pkg_oci_objs = mock_pkg_oci.return_value
        # Initialize Package{RPM,OCI} object attributes
        PackageRPM.__init__(
            mock_pkg_rpm_objs, "pkg", self.config, self.staff, self.modules
        )
        PackageOCI.__init__(
            mock_pkg_oci_objs, "pkg", self.config, self.staff, self.modules
        )
        # Mock StagingRepository object.
        mock_staging_repo = Mock()
        mock_staging_repo_cls.return_value = mock_staging_repo
        # Make Package{RPM,OCI}.supports_arch() return True for all archs
        mock_pkg_rpm_objs.supports_arch.return_value = True
        mock_pkg_oci_objs.supports_arch.return_value = True

        # Mock ActionableArchPackage{RPM,OCI} objects
        mock_act_arch_pkg_rpm = Mock(spec=ActionableArchPackageRPM)
        mock_act_arch_pkg_oci = Mock(spec=ActionableArchPackageOCI)
        mock_pkg_rpm_objs.for_arch.return_value = mock_act_arch_pkg_rpm
        mock_pkg_oci_objs.for_arch.return_value = mock_act_arch_pkg_oci

        # Make ActionableArchPackage{RPM,OCI}.build() raise RiftError
        mock_act_arch_pkg_rpm.build.side_effect = RiftError("fake rpm build failure")
        mock_act_arch_pkg_oci.build.side_effect = RiftError("fake oci build failure")

        with self.assertLogs(level="ERROR") as log:
            # Check main returns non-zero exit code
            self.assertEqual(main(["validate", "pkg"]), 2)

        # Check build failure error in logs.
        self.assertIn(
            "ERROR:root:rpm build failure: fake rpm build failure", log.output
        )
        self.assertIn(
            "ERROR:root:oci build failure: fake oci build failure", log.output
        )

        # Check RPM and OCI package load() and check() once per package.
        mock_pkg_rpm_objs.load.assert_called_once_with()
        mock_pkg_oci_objs.load.assert_called_once_with()
        mock_pkg_rpm_objs.check.assert_called_once_with()
        mock_pkg_oci_objs.check.assert_called_once_with()

        # Check actionable RPM and OCI package build() has been called for all
        # supported arch (ie. twice).
        mock_act_arch_pkg_rpm.build.assert_has_calls(
            [
                call(sign=False, staging=mock_staging_repo),
                call(sign=False, staging=mock_staging_repo),
            ]
        )
        mock_act_arch_pkg_oci.build.assert_has_calls(
            [
                call(sign=False, staging=mock_staging_repo),
                call(sign=False, staging=mock_staging_repo),
            ]
        )

        # Check actionable RPM and OCI package publish(), test() and clean()
        # have not been called.
        mock_act_arch_pkg_rpm.publish.assert_not_called()
        mock_act_arch_pkg_oci.publish.assert_not_called()
        mock_act_arch_pkg_rpm.test.assert_not_called()
        mock_act_arch_pkg_oci.test.assert_not_called()
        mock_act_arch_pkg_rpm.clean.assert_not_called()
        mock_act_arch_pkg_oci.clean.assert_not_called()

    @patch("rift.controller.StagingRepository")
    @patch("rift.package._project.PackageOCI", autospec=PackageOCI)
    @patch("rift.package._project.PackageRPM", autospec=PackageRPM)
    def test_action_validate_test_failure(
        self, mock_pkg_rpm, mock_pkg_oci, mock_staging_repo_cls
    ):

        # Declare supported archs.
        self.config.set("arch", ["x86_64", "aarch64"])
        self.update_project_conf()

        # Create fake package without build requirement
        self.make_pkg(build_requires=[])

        # Get Package{RPM,OCI} instances mock
        mock_pkg_rpm_objs = mock_pkg_rpm.return_value
        mock_pkg_oci_objs = mock_pkg_oci.return_value
        # Initialize Package{RPM,OCI} object attributes
        PackageRPM.__init__(
            mock_pkg_rpm_objs, "pkg", self.config, self.staff, self.modules
        )
        PackageOCI.__init__(
            mock_pkg_oci_objs, "pkg", self.config, self.staff, self.modules
        )

        # Make Package{RPM,OCI}.supports_arch() return True for all archs
        mock_pkg_rpm_objs.supports_arch.return_value = True
        mock_pkg_oci_objs.supports_arch.return_value = True
        # Mock StagingRepository object.
        mock_staging_repo = Mock()
        mock_staging_repo_cls.return_value = mock_staging_repo
        # Mock ActionableArchPackage{RPM,OCI} objects
        mock_act_arch_pkg_rpm = Mock(spec=ActionableArchPackageRPM)
        mock_act_arch_pkg_oci = Mock(spec=ActionableArchPackageOCI)
        mock_pkg_rpm_objs.for_arch.return_value = mock_act_arch_pkg_rpm
        mock_pkg_oci_objs.for_arch.return_value = mock_act_arch_pkg_oci

        # Make ActionableArchPackage{RPM,OCI}.test() return results with one
        # failure.
        test_results = TestResults()
        test_results.add_failure(
            TestCase("fake", "pkg", _DEFAULT_VARIANT, "x86_64", "rpm"),
            0,
            None,
            None,
        )
        mock_act_arch_pkg_rpm.test.return_value = test_results
        mock_act_arch_pkg_oci.test.return_value = test_results

        # Run validate on package and check main returns non-zero exit code
        self.assertEqual(main(["validate", "pkg"]), 2)

        # Check RPM and OCI package supports_arch() method is called for all
        # supported archs.
        for arch in self.config.get("arch"):
            mock_pkg_rpm_objs.supports_arch.assert_any_call(arch)
            mock_pkg_oci_objs.supports_arch.assert_any_call(arch)

        # Check RPM and OCI package check() once per package (not per arch).
        mock_pkg_rpm_objs.check.assert_called_once_with()
        mock_pkg_oci_objs.check.assert_called_once_with()

        # Check actionable RPM and OCI package build(), publish(staging),
        # test() and clean() methods are called for all supported arch (ie.
        # twice).
        mock_act_arch_pkg_rpm.build.assert_has_calls(
            [
                call(sign=False, staging=mock_staging_repo),
                call(sign=False, staging=mock_staging_repo),
            ]
        )
        mock_act_arch_pkg_oci.build.assert_has_calls(
            [
                call(sign=False, staging=mock_staging_repo),
                call(sign=False, staging=mock_staging_repo),
            ]
        )

        mock_act_arch_pkg_rpm.publish.assert_has_calls(
            [call(staging=mock_staging_repo), call(staging=mock_staging_repo)]
        )
        mock_act_arch_pkg_oci.publish.assert_has_calls(
            [call(staging=mock_staging_repo), call(staging=mock_staging_repo)]
        )
        mock_act_arch_pkg_rpm.test.assert_has_calls(
            [
                call(noauto=False, staging=mock_staging_repo, noquit=False),
                call(noauto=False, staging=mock_staging_repo, noquit=False),
            ]
        )
        mock_act_arch_pkg_oci.test.assert_has_calls(
            [
                call(noauto=False, staging=mock_staging_repo, noquit=False),
                call(noauto=False, staging=mock_staging_repo, noquit=False),
            ]
        )
        mock_act_arch_pkg_rpm.clean.assert_has_calls(
            [call(noquit=False), call(noquit=False)]
        )
        mock_act_arch_pkg_oci.clean.assert_has_calls(
            [call(noquit=False), call(noquit=False)]
        )

    @patch("rift.controller.StagingRepository")
    @patch("rift.package._project.PackageOCI", autospec=PackageOCI)
    @patch("rift.package._project.PackageRPM", autospec=PackageRPM)
    def test_action_validate_skip_unsupported_arch(
        self, mock_pkg_rpm, mock_pkg_oci, mock_staging_repo_cls
    ):

        # Declare multiple supported archs.
        self.config.set("arch", ["x86_64", "aarch64"])
        self.update_project_conf()

        # Create fake package without build requirement
        self.make_pkg(build_requires=[])

        # Get Package{RPM,OCI} instances mock
        mock_pkg_rpm_objs = mock_pkg_rpm.return_value
        mock_pkg_oci_objs = mock_pkg_oci.return_value
        # Initialize Package{RPM,OCI} object attributes
        PackageRPM.__init__(
            mock_pkg_rpm_objs, "pkg", self.config, self.staff, self.modules
        )
        PackageOCI.__init__(
            mock_pkg_oci_objs, "pkg", self.config, self.staff, self.modules
        )

        # Mock ActionableArchPackage{RPM,OCI} objects
        mock_act_arch_pkg_rpm = Mock(spec=ActionableArchPackageRPM)
        mock_act_arch_pkg_oci = Mock(spec=ActionableArchPackageOCI)
        mock_pkg_rpm_objs.for_arch.return_value = mock_act_arch_pkg_rpm
        mock_pkg_oci_objs.for_arch.return_value = mock_act_arch_pkg_oci
        # Mock StagingRepository object.
        mock_staging_repo = Mock()
        mock_staging_repo_cls.return_value = mock_staging_repo
        # Make ActionableArchPackage{RPM,OCI}.test() return empty but successful
        # test results.
        mock_act_arch_pkg_rpm.test.return_value = TestResults()
        mock_act_arch_pkg_oci.test.return_value = TestResults()

        # Run validate with PackageRPM.supports_arch() that returns True only for
        # x86_64 and PackageOCI.supports_arch() that returns True only for
        # aarch64.
        with patch.object(
            mock_pkg_rpm_objs, "supports_arch", new=lambda arch: arch == "x86_64"
        ):
            with patch.object(
                mock_pkg_oci_objs, "supports_arch", new=lambda arch: arch == "aarch64"
            ):
                with self.assertLogs(level="INFO") as log:
                    self.assertEqual(main(["validate", "pkg"]), 0)
        # Check skipping arch info in logs.
        self.assertIn(
            "INFO:root:Skipping validation on architecture aarch64 not "
            "supported by rpm package pkg",
            log.output,
        )
        self.assertIn(
            "INFO:root:Skipping validation on architecture x86_64 not "
            "supported by oci package pkg",
            log.output,
        )

        # Check RPM and OCI package check() method has been called only once
        # (for x86_64).
        mock_pkg_rpm_objs.check.assert_has_calls([call()])
        mock_pkg_oci_objs.check.assert_has_calls([call()])

        # Check actionable RPM and OCI ackage build(), publish(staging),
        # test() and clean() methods have been called only once (for x86_64).
        mock_act_arch_pkg_rpm.build.assert_has_calls(
            [call(sign=False, staging=mock_staging_repo)]
        )
        mock_act_arch_pkg_oci.build.assert_has_calls(
            [call(sign=False, staging=mock_staging_repo)]
        )
        mock_act_arch_pkg_rpm.publish.assert_has_calls(
            [call(staging=mock_staging_repo)]
        )
        mock_act_arch_pkg_oci.publish.assert_has_calls(
            [call(staging=mock_staging_repo)]
        )
        mock_act_arch_pkg_rpm.test.assert_has_calls(
            [call(noauto=False, staging=mock_staging_repo, noquit=False)]
        )
        mock_act_arch_pkg_oci.test.assert_has_calls(
            [call(noauto=False, staging=mock_staging_repo, noquit=False)]
        )
        mock_act_arch_pkg_rpm.clean.assert_has_calls([call(noquit=False)])
        mock_act_arch_pkg_oci.clean.assert_has_calls([call(noquit=False)])

    @patch("rift.controller.StagingRepository")
    @patch("rift.package._project.PackageOCI", autospec=PackageOCI)
    @patch("rift.package._project.PackageRPM", autospec=PackageRPM)
    def test_action_validate_publish(
        self, mock_pkg_rpm, mock_pkg_oci, mock_staging_repo_cls
    ):

        # Declare supported archs.
        self.config.set("arch", ["x86_64", "aarch64"])

        # Create temporary working repo and register its deletion at exit
        working_repo = make_temp_dir()
        atexit.register(shutil.rmtree, working_repo)

        self.config.set("working_repo", working_repo)
        self.update_project_conf()

        # Create fake package without build requirement
        self.make_pkg(build_requires=[])

        # Get Package{RPM,OCI} mock instances
        mock_pkg_rpm_objs = mock_pkg_rpm.return_value
        mock_pkg_oci_objs = mock_pkg_oci.return_value
        # Initialize Package{RPM,OCI} object attributes
        PackageRPM.__init__(
            mock_pkg_rpm_objs, "pkg", self.config, self.staff, self.modules
        )
        PackageOCI.__init__(
            mock_pkg_oci_objs, "pkg", self.config, self.staff, self.modules
        )

        # Make Package{RPM,OCI}.supports_arch() return True for all archs
        mock_pkg_rpm_objs.supports_arch.return_value = True
        mock_pkg_oci_objs.supports_arch.return_value = True

        # Mock ActionableArchPackage{RPM,OCI} objects
        mock_act_arch_pkg_rpm = Mock(spec=ActionableArchPackageRPM)
        mock_act_arch_pkg_oci = Mock(spec=ActionableArchPackageOCI)
        mock_pkg_rpm_objs.for_arch.return_value = mock_act_arch_pkg_rpm
        mock_pkg_oci_objs.for_arch.return_value = mock_act_arch_pkg_oci
        # Mock StagingRepository object.
        mock_staging_repo = Mock()
        mock_staging_repo_cls.return_value = mock_staging_repo
        # Make ActionableArchPackage{RPM,OCI}.test() return empty but successful
        # test results.
        mock_act_arch_pkg_rpm.test.return_value = TestResults()
        mock_act_arch_pkg_oci.test.return_value = TestResults()

        # Run validate on pkg
        self.assertEqual(main(["validate", "pkg", "--publish"]), 0)

        # Check actionable RPM and OCI package publish(staging) and
        # publish() are called for all supported arch (ie. twice).
        mock_act_arch_pkg_rpm.publish.assert_has_calls(
            [
                call(staging=mock_staging_repo),
                call(sign=False),
                call(staging=mock_staging_repo),
                call(sign=False),
            ]
        )
        mock_act_arch_pkg_oci.publish.assert_has_calls(
            [
                call(staging=mock_staging_repo),
                call(sign=False),
                call(staging=mock_staging_repo),
                call(sign=False),
            ]
        )

        # Remove temporary working repo and unregister its deletion at exit
        shutil.rmtree(working_repo)
        atexit.unregister(shutil.rmtree)

    @patch("rift.controller.StagingRepository")
    @patch("rift.package._project.PackageOCI", autospec=PackageOCI)
    @patch("rift.package._project.PackageRPM", autospec=PackageRPM)
    def test_action_validate_publish_test_failure(
        self, mock_pkg_rpm, mock_pkg_oci, mock_staging_repo_cls
    ):

        # Declare supported archs.
        self.config.set("arch", ["x86_64", "aarch64"])

        # Create temporary working repo and register its deletion at exit
        working_repo = make_temp_dir()
        atexit.register(shutil.rmtree, working_repo)

        self.config.set("working_repo", working_repo)
        self.update_project_conf()

        # Create fake package without build requirement
        self.make_pkg(build_requires=[])

        # Get Package{RPM,OCI} mock instances
        mock_pkg_rpm_objs = mock_pkg_rpm.return_value
        mock_pkg_oci_objs = mock_pkg_oci.return_value
        # Initialize Package{RPM,OCI} object attributes
        PackageRPM.__init__(
            mock_pkg_rpm_objs, "pkg", self.config, self.staff, self.modules
        )
        PackageOCI.__init__(
            mock_pkg_oci_objs, "pkg", self.config, self.staff, self.modules
        )

        # Make Package{RPM,OCI}.supports_arch() return True for all archs
        mock_pkg_rpm_objs.supports_arch.return_value = True
        mock_pkg_oci_objs.supports_arch.return_value = True

        # Mock ActionableArchPackage{RPM,OCI} objects
        mock_act_arch_pkg_rpm = Mock(spec=ActionableArchPackageRPM)
        mock_act_arch_pkg_oci = Mock(spec=ActionableArchPackageOCI)
        mock_pkg_rpm_objs.for_arch.return_value = mock_act_arch_pkg_rpm
        mock_pkg_oci_objs.for_arch.return_value = mock_act_arch_pkg_oci
        # Mock StagingRepository object.
        mock_staging_repo = Mock()
        mock_staging_repo_cls.return_value = mock_staging_repo
        # Make ActionableArchPackage{RPM,OCI}.test() return results with one
        # failure.
        test_results = TestResults()
        test_results.add_failure(
            TestCase("fake", "pkg", _DEFAULT_VARIANT, "x86_64", "rpm"), 0, None, None
        )
        mock_act_arch_pkg_rpm.test.return_value = test_results
        mock_act_arch_pkg_oci.test.return_value = test_results

        # Run validate on package and check main returns non-zero exit code
        self.assertEqual(main(["validate", "pkg", "--publish"]), 2)

        # Check actionable RPM and OCI package publish is called for staging
        # repository only (before running tests) but not for working directory
        # despite --publish.
        mock_act_arch_pkg_rpm.publish.assert_has_calls(
            [call(staging=mock_staging_repo), call(staging=mock_staging_repo)]
        )
        mock_act_arch_pkg_oci.publish.assert_has_calls(
            [call(staging=mock_staging_repo), call(staging=mock_staging_repo)]
        )

        # Remove temporary working repo and unregister its deletion at exit
        shutil.rmtree(working_repo)
        atexit.unregister(shutil.rmtree)


class ControllerProjectActionVMTest(RiftProjectTestCase):
    """
    Tests class for Controller action vm
    """

    @patch("rift.controller.VM")
    def test_vm_arch_option(self, mock_vm_class):
        """Test vm --arch option required with multiple supported archs."""
        # With only one supported architecture in project, --arch argument must
        # not be required.
        main(["vm", "connect"])

        # Define multiple supported architectures.
        self.config.set("arch", ["x86_64", "aarch64"])
        self.update_project_conf()

        # With multiple supported architectures, --arch argument must be
        # required.
        with self.assertRaisesRegex(
            RiftError, "^VM architecture must be defined with --arch argument.*$"
        ):
            main(["vm", "connect"])

        # It should run without error with --arch.
        main(["vm", "--arch", "x86_64", "connect"])

        # Test invalid value of --arch argument is reported.
        with self.assertRaisesRegex(
            RiftError, "^Project does not support architecture 'fail'$"
        ):
            main(["vm", "--arch", "fail", "connect"])

        # Remove mock build environment
        self.clean_mock_environments()

    @patch("rift.controller.VM")
    def test_action_vm_connect(self, mock_vm_class):
        """simple 'rift vm connect' calls VM.connect()"""
        mock_vm = mock_vm_class.return_value
        mock_vm.connect.return_value = 0

        self.assertEqual(main(["vm", "connect"]), 0)
        mock_vm.connect.assert_called_once_with(proxy=True)

    @patch("rift.controller.VM")
    def test_action_vm_connect_noproxy(self, mock_vm_class):
        """'rift vm connect --noproxy' disables IDP proxy startup"""
        mock_vm = mock_vm_class.return_value
        mock_vm.connect.return_value = 0

        self.assertEqual(main(["vm", "connect", "--noproxy"]), 0)
        mock_vm.connect.assert_called_once_with(proxy=False)

    @patch("rift.controller.VM")
    def test_action_vm_build(self, mock_vm_class):
        """simple 'rift vm build' is ok"""

        mock_vm_objects = mock_vm_class.return_value
        mock_vm_objects.image_is_remote.return_value = False
        mock_vm_objects.image_local = "test.qcow2"

        main(["vm", "build", "--url", "http://image", "--deploy"])
        # check VM class has been instanciated
        mock_vm_class.assert_called()

        mock_vm_objects.build.assert_called_once_with(
            "http://image", False, False, "test.qcow2"
        )
        mock_vm_objects.build.reset_mock()
        main(["vm", "build", "--url", "http://image", "--deploy", "--force"])
        mock_vm_objects.build.assert_called_once_with(
            "http://image", True, False, "test.qcow2"
        )
        mock_vm_objects.build.reset_mock()
        main(["vm", "build", "--url", "http://image", "--deploy", "--keep"])
        mock_vm_objects.build.assert_called_once_with(
            "http://image", False, True, "test.qcow2"
        )
        mock_vm_objects.build.reset_mock()
        main(
            [
                "vm",
                "build",
                "--url",
                "http://image",
                "--output",
                "OUTPUT.img",
                "--force",
            ]
        )
        mock_vm_objects.build.assert_called_once_with(
            "http://image", True, False, "OUTPUT.img"
        )
        mock_vm_objects.build.reset_mock()
        with self.assertRaisesRegex(
            RiftError, "^Either --deploy or -o,--output option must be used$"
        ):
            main(["vm", "build", "--url", "http://image"])
        with self.assertRaisesRegex(
            RiftError,
            "^Both --deploy and -o,--output options cannot be used together$",
        ):
            main(
                [
                    "vm",
                    "build",
                    "--url",
                    "http://image",
                    "--deploy",
                    "--output",
                    "OUTPUT.img",
                ]
            )
        # Test --deploy with remote image
        mock_vm_objects.image_is_remote.return_value = True
        with self.assertRaisesRegex(
            RiftError,
            "^Cannot build VM image with remote image URL and --deploy option, -o, "
            "--output option must be used$",
        ):
            main(["vm", "build", "--url", "http://image", "--deploy"])

    def test_vm_build_and_validate(self):
        """Test VM build and validate package"""
        self.skipTest("Too much instability")
        if not os.path.exists("/usr/bin/qemu-img"):
            self.skipTest("qemu-img is not available")
        self.config.options["vm"]["images_cache"] = GLOBAL_CACHE
        # Reduce memory size from default 8GB to 2GB because it is sufficient to
        # run this VM and it largely reduces storage required by virtiofs memory
        # backend file which is the same size as the VM memory, thus reducing
        # the risk to fill up small partitions when running the tests.
        self.config.options["vm"]["memory"] = 2048
        self.config.options["proxy"] = PROXY
        self.config.options["repos"] = {
            "os": {
                "url": ("https://repo.almalinux.org/almalinux/8/BaseOS/x86_64/os/"),
                "priority": 90,
            },
            "updates": {
                "url": ("https://repo.almalinux.org/almalinux/8/AppStream/x86_64/os/"),
                "priority": 90,
            },
            "extras": {
                "url": ("https://repo.almalinux.org/almalinux/8/PowerTools/x86_64/os/"),
                "priority": 90,
            },
        }
        # Enable virtiofs that is natively supported by Alma without requirement
        # of additional RPM.
        self.config.options["shared_fs_type"] = "virtiofs"
        # Update project YAML configuration with new options defined above
        self.update_project_conf()
        # Copy example cloud-init template
        self.copy_cloud_init_tpl()
        # Copy example build post script
        self.copy_build_post_script()
        # Ensure cache directory exists
        self.ensure_vm_images_cache_dir()
        # Build virtual machine image
        main(["vm", "build", VALID_IMAGE_URL["x86_64"], "--deploy"])
        # Create source package and launch validation on fresh VM image
        pkg = "pkg"
        self.make_pkg(name=pkg, build_requires=[], requires=[])
        main(["validate", pkg])
        # Remove mock build environments
        self.clean_mock_environments()


class ControllerProjectActionSignTest(RiftProjectTestCase):
    """
    Tests class for Controller action sign
    """

    def setUp(self):
        super().setUp()
        self.gpg_home = os.path.join(self.projdir, ".gnupg")

        # Launch GPG agent for this test
        cmd = [
            "gpg-agent",
            "--homedir",
            self.gpg_home,
            "--daemon",
        ]
        subprocess.run(cmd)

        # Generate keyring
        gpg_key = "rift"
        cmd = [
            "gpg",
            "--homedir",
            self.gpg_home,
            "--batch",
            "--passphrase",
            "",
            "--quick-generate-key",
            gpg_key,
        ]
        subprocess.run(cmd)

        # Update project configuration with generated key
        self.config.options.update(
            {
                "gpg": {
                    "keyring": self.gpg_home,
                    "key": gpg_key,
                }
            }
        )
        self.update_project_conf()

    def tearDown(self):
        remove_gpg_home(self.gpg_home)
        super().tearDown()

    def test_action_sign_rpm(self):
        """Test sign RPM package"""

        # Path of RPM packages assets
        tests_dir = os.path.dirname(os.path.abspath(__file__))
        original_bin_rpm = os.path.join(tests_dir, "materials", "pkg-1.0-1.noarch.rpm")
        original_src_rpm = os.path.join(tests_dir, "materials", "pkg-1.0-1.src.rpm")

        # Copy RPM packages assets in temporary project directory
        copy_bin_rpm = os.path.join(self.projdir, os.path.basename(original_bin_rpm))
        shutil.copy(original_bin_rpm, copy_bin_rpm)
        copy_src_rpm = os.path.join(self.projdir, os.path.basename(original_src_rpm))
        shutil.copy(original_src_rpm, copy_src_rpm)

        # Load packages and check they are not signed
        bin_rpm = RPM(copy_bin_rpm, self.config)
        src_rpm = RPM(copy_src_rpm, self.config)
        self.assertFalse(bin_rpm.is_signed)
        self.assertFalse(src_rpm.is_signed)

        # Launch rift sign
        os.environ["GNUPGHOME"] = self.gpg_home
        self.assertEqual(main(["sign", copy_bin_rpm, copy_src_rpm]), 0)
        del os.environ["GNUPGHOME"]

        # Reload packages and check they are signed now
        bin_rpm._load()
        src_rpm._load()
        self.assertTrue(bin_rpm.is_signed)
        self.assertTrue(src_rpm.is_signed)

        # Remove copy of packages assets
        os.unlink(copy_bin_rpm)
        os.unlink(copy_src_rpm)

    def test_action_sign_oci_archive(self):
        """Test sign OCI archive"""
        # Create temporary tarball to emulate OCI archive
        tmp_tar = make_temp_tar()

        # Check rift sign runs succesfully
        self.assertEqual(main(["sign", tmp_tar]), 0)

        # Check detached signature has been successfully created
        sig = f"{tmp_tar}.gpg"
        self.assertTrue(os.path.exists(sig))

        # Remove signature
        os.unlink(sig)

        # Remove temporary tarball
        os.unlink(tmp_tar)


class ControllerProjectActionSyncTest(RiftProjectTestCase):
    """
    Tests class for Controller action sync
    """

    @patch("rift.sync.RepoSyncBase.run")
    @patch("sys.stdout", new_callable=StringIO)
    def test_action_sync_skip_repo_wo_params(self, mock_stdout, mock_reposyncbase_run):
        """Test rift runs sync action skips repo without synchronization parameters."""
        sync_parent = make_temp_dir()
        sync_output = os.path.join(sync_parent, "output")
        self.config.set("arch", ["x86_64"])

        self.config.options["sync_output"] = sync_output
        self.config.options["repos"] = {
            "repo1": {
                "sync": {
                    "source": "https://server1/repo1",
                    "subdir": "$arch",
                },
                "url": "https://server1/repo1",
            },
            "repo2": {
                "url": "https://server2/repo2",
            },
        }
        # Update project YAML configuration with new options defined above
        self.update_project_conf()
        # Run sync and check debug log is emited to indicate repo2 is skipped.
        with self.assertLogs(level="DEBUG") as log:
            main(["sync"])
            self.assertIn(
                "WARNING:root:x86_64: Skipping repository repo2: no "
                "synchronization parameters found",
                log.output,
            )
        # RepoSyncBase.run() must have been called once for repo1.
        self.assertEqual(mock_reposyncbase_run.call_count, 1)
        self.assertIn(
            "** x86_64: Synchronizing repository repo1: "
            "https://server1/repo1/x86_64 **",
            mock_stdout.getvalue(),
        )
        # Clean synchronization output parent
        shutil.rmtree(sync_parent)

    @patch("rift.controller.RepoSyncFactory")
    def test_action_sync(self, mock_reposync):
        """Test rift runs sync action with or without sync conf."""
        # First run sync without sync conf nor -o, --output argument.
        # Check warning message log is emitted
        with self.assertLogs(level="INFO") as log:
            main(["sync"])
            self.assertIn(
                "ERROR:root:Synchronization output directory must be defined "
                "with sync_output parameter in Rift configuration or -o, "
                "--output command line option to synchronize repositories",
                log.output,
            )
        # Check factory is not called
        self.assertEqual(mock_reposync.get.call_count, 0)

        # Create temporary synchronization output parent directory
        sync_parent = make_temp_dir()
        sync_output = os.path.join(sync_parent, "output")

        # Add repositories with synchronization parameters in conf.
        self.config.options["repos"] = {
            "repo1": {
                "sync": {
                    "source": "https://server1/repo1",
                },
                "url": "https://server1/repo1",
            },
            "repo2": {
                "sync": {
                    "source": "https://server2/repo2",
                },
                "url": "https://server2/repo2",
            },
        }
        # Update project YAML configuration with new options defined above
        self.update_project_conf()

        # Run with --output parameter (without sync_output in conf)
        main(["sync", "--output", sync_output])

        # Check factory has been called twice, for repo1 and repo2
        self.assertEqual(mock_reposync.get.call_count, 2)
        # Check output directory has been created
        self.assertTrue(os.path.isdir(sync_output))
        # Clean synchronization output directory
        shutil.rmtree(sync_output)

        # Reset mock to check the second run.
        mock_reposync.get.reset_mock()

        # Add sync_output parameter in conf.
        self.config.options["sync_output"] = sync_output
        self.update_project_conf()

        # Run sync without -o, --output parameter.
        main(["sync"])
        # Check factory has been called twice, for repo1 and repo2
        self.assertEqual(mock_reposync.get.call_count, 2)
        # Check output directory has been created
        self.assertTrue(os.path.isdir(sync_output))
        # Clean synchronization output parent
        shutil.rmtree(sync_parent)

    @patch("rift.sync.RepoSyncBase.run")
    @patch("sys.stdout", new_callable=StringIO)
    def test_action_sync_multiarch(self, mock_stdout, mock_reposyncbase_run):
        """Test rift runs sync action with multiple architectures."""
        sync_parent = make_temp_dir()
        sync_output = os.path.join(sync_parent, "output")
        self.config.set("arch", ["x86_64", "aarch64"])

        self.config.options["sync_output"] = sync_output
        self.config.options["repos"] = {
            "repo1": {
                "sync": {
                    "source": "https://server1/repo1",
                    "subdir": "$arch",
                },
                "url": "https://server1/repo1",
            },
            "repo2": {
                "sync": {
                    "source": "https://server2/$arch",
                },
                "url": "https://server2/$arch",
            },
            "repo3": {
                "sync": {
                    "source": "https://server3/repo3",
                },
                "url": "https://server3/repo3",
            },
        }
        # Update project YAML configuration with new options defined above
        self.update_project_conf()
        # Run sync and check debug log is emited to indicate repo3 is skipped
        # with the 2nd architecture (as the URL is the same as for the 1st
        # arch).
        with self.assertLogs(level="DEBUG") as log:
            main(["sync"])
            self.assertIn(
                "DEBUG:root:Skipping already synchronized source "
                "https://server3/repo3/",
                log.output,
            )
        # RepoSyncBase.run() must have been called 5 times:
        # - 2 calls for repo1
        # - 2 calls for repo2
        # - 1 call for repo3
        self.assertEqual(mock_reposyncbase_run.call_count, 5)
        self.assertIn(
            "** x86_64: Synchronizing repository repo1: "
            "https://server1/repo1/x86_64 **",
            mock_stdout.getvalue(),
        )
        self.assertIn(
            "** aarch64: Synchronizing repository repo1: "
            "https://server1/repo1/aarch64 **",
            mock_stdout.getvalue(),
        )
        self.assertIn(
            "** x86_64: Synchronizing repository repo2: https://server2/x86_64/ **",
            mock_stdout.getvalue(),
        )
        self.assertIn(
            "** aarch64: Synchronizing repository repo2: https://server2/aarch64/ **",
            mock_stdout.getvalue(),
        )
        self.assertIn(
            "** x86_64: Synchronizing repository repo3: https://server3/repo3/ **",
            mock_stdout.getvalue(),
        )
        # Clean synchronization output parent
        shutil.rmtree(sync_parent)

    def test_action_sync_missing_output_parent(self):
        """Test rift raises RiftError when sync output parent is not found."""
        sync_output = "/tmp/rift/output"
        self.config.options["sync_output"] = sync_output
        self.config.options["repos"] = {
            "repo1": {
                "sync": {
                    "source": "https://server1/repo1",
                },
                "url": "https://server1/repo1",
            },
            "repo2": {
                "sync": {
                    "source": "https://server2/repo2",
                },
                "url": "https://server2/repo2",
            },
        }
        # Update project YAML configuration with new options defined above
        self.update_project_conf()
        with self.assertRaisesRegex(
            RiftError,
            "Unable to create repositories synchronization directory "
            "/tmp/rift/output, parent directory /tmp/rift does not exist.",
        ):
            main(["sync"])


class ControllerProjectActionGraphTest(RiftProjectTestCase):
    """
    Tests class for Controller action graph
    """

    @patch("rift.package.rpm.Mock")
    @patch("sys.stdout", new_callable=StringIO)
    def test_action_graph(self, mock_stdout, mock_mock):
        """Test graph with all packages formats"""
        self.make_pkg()
        # mock Mock.read_spec to return spec file content directly read on host
        mock_mock.return_value.read_spec = read_file
        self.assertEqual(main(["graph"]), 0)
        self.assertIn('"rpm:pkg" [ label', mock_stdout.getvalue())
        self.assertIn('"oci:pkg" [ label', mock_stdout.getvalue())

    @patch("rift.package.rpm.Mock")
    @patch("sys.stdout", new_callable=StringIO)
    def test_action_graph_formats(self, mock_stdout, mock_mock):
        """Test graph with format filter"""
        self.make_pkg()
        # mock Mock.read_spec to return spec file content directly read on host
        mock_mock.return_value.read_spec = read_file
        self.assertEqual(main(["graph", "--formats", "rpm"]), 0)
        self.assertIn('"rpm:pkg" [ label', mock_stdout.getvalue())
        self.assertNotIn('"oci:pkg" [ label', mock_stdout.getvalue())

    @patch("rift.package.rpm.Mock")
    def test_get_packages_in_graph(self, mock_mock):
        """Test get_packages_in_graph()."""
        self.make_pkg(
            name="libone",
            metadata={"module": "Great module"},
        )
        self.make_pkg(
            name="libtwo",
            metadata={"module": "Great module"},
        )
        self.make_pkg(
            name="my-software",
            metadata={"module": "Other module"},
        )
        args = Mock()
        args.module = "Great module"
        args.formats = None
        args.packages = []
        # mock Mock.read_spec to return spec file content directly read on host
        mock_mock.return_value.read_spec = read_file
        self.assertCountEqual(
            get_packages_in_graph(args, self.config, self.staff, self.modules),
            ["libone", "libtwo"],
        )
        # Check adding format does not change result in this case.
        args.formats = ["rpm"]
        self.assertCountEqual(
            get_packages_in_graph(args, self.config, self.staff, self.modules),
            ["libone", "libtwo"],
        )
        args.module = None
        args.packages = ["libone", "my-software"]
        self.assertCountEqual(
            get_packages_in_graph(args, self.config, self.staff, self.modules),
            ["libone", "my-software"],
        )
        # When module arg is not set and packages args is empty,
        # get_packages_in_graph() must return an empty list. This empty list
        # eventually means all projects packages when passed to
        # PackagesDependencyGraph.draw().
        args.module = None
        args.packages = []
        self.assertCountEqual(
            get_packages_in_graph(args, self.config, self.staff, self.modules), []
        )
        args.module = "fail"
        args.packages = []
        with self.assertRaisesRegex(RiftError, r"^Invalid module name fail$"):
            get_packages_in_graph(args, self.config, self.staff, self.modules)


class ControllerProjectActionGitlabTest(RiftProjectTestCase):
    """
    Tests class for Controller action gitlab
    """

    def test_gitlab_missing_patch(self):
        """gerrit without patch"""
        cmd = ["gitlab"]
        with self.assertRaisesRegex(SystemExit, "2"):
            main(cmd)

    @patch("rift.package.rpm.Mock")
    def test_gitlab(self, mock_mock):
        """simple gitlab"""
        self.make_pkg()
        patch_file = make_temp_file(
            textwrap.dedent("""
                diff --git a/packages/pkg/pkg.spec b/packages/pkg/pkg.spec
                index d1a0d0e7..b3e36379 100644
                --- a/packages/pkg/pkg.spec
                +++ b/packages/pkg/pkg.spec
                @@ -1,6 +1,6 @@
                 Name:    pkg
                 Version:        1.0
                -Release:        1
                +Release:        2
                 Summary:        A package
                 Group:          System Environment/Base
                 License:        GPL
                """)
        )
        # mock Mock.read_spec to return spec file content directly read on host
        mock_mock.return_value.read_spec = read_file
        # Test a passing check returns success
        with patch.object(mock_mock.return_value, "rpmlint", host_rpmlint):
            self.assertEqual(main(["gitlab", patch_file.name]), 0)

    @patch("rift.package.rpm.Mock")
    def test_gitlab_check_failed(self, mock_mock):
        """gitlab check error"""
        # Make package and inject rpmlint error ($RPM_BUILD_ROOT and
        # RPM_SOURCE_DIR in buildsteps) in RPM spec file, with both rpmlint v1
        # and v2.
        self.make_pkg()
        with open(self.buildfiles["pkg:rpm"], "w") as spec:
            spec.write(
                gen_rpm_spec(
                    name="pkg",
                    version="1.0",
                    release="2",
                    arch="noarch",
                    buildsteps="$RPM_SOURCE_DIR\n$RPM_BUILD_ROOT",
                )
            )
        patch_file = make_temp_file(
            textwrap.dedent("""
                diff --git a/packages/pkg/pkg.spec b/packages/pkg/pkg.spec
                index d1a0d0e7..b3e36379 100644
                --- a/packages/pkg/pkg.spec
                +++ b/packages/pkg/pkg.spec
                @@ -1,6 +1,6 @@
                 Name:    pkg
                 Version:        1.0
                -Release:        1
                +Release:        2
                 Summary:        A package
                 Group:          System Environment/Base
                 License:        GPL
                """)
        )
        # mock Mock.read_spec to return spec file content directly read on host
        mock_mock.return_value.read_spec = read_file
        # Test check failure is reported through the command return code
        with patch.object(mock_mock.return_value, "rpmlint", host_rpmlint):
            self.assertEqual(main(["gitlab", patch_file.name]), 1)

    @patch("rift.package.rpm.Mock")
    def test_gitlab_junit(self, mock_mock):
        """gitlab writes a passing junit report"""
        self.make_pkg()
        patch_file = make_temp_file(
            textwrap.dedent("""
                diff --git a/packages/pkg/pkg.spec b/packages/pkg/pkg.spec
                index d1a0d0e7..b3e36379 100644
                --- a/packages/pkg/pkg.spec
                +++ b/packages/pkg/pkg.spec
                @@ -1,6 +1,6 @@
                 Name:    pkg
                 Version:        1.0
                -Release:        1
                +Release:        2
                 Summary:        A package
                 Group:          System Environment/Base
                 License:        GPL
                """)
        )
        junit_file = make_temp_filename()
        mock_mock.return_value.read_spec = read_file
        # Check command returns success
        with patch.object(mock_mock.return_value, "rpmlint", host_rpmlint):
            self.assertEqual(
                main(["gitlab", "--junit", junit_file, patch_file.name]), 0
            )

        # Check junit file is valid XML and contains no failures.
        root = ET.parse(junit_file).getroot()
        self.assertEqual(root.tag, "testsuite")
        self.assertEqual(root.attrib["name"], "gitlab")
        self.assertEqual(root.attrib["tests"], "1")
        cases = root.findall("testcase")
        self.assertEqual(len(cases), 1)
        self.assertEqual(cases[0].attrib["name"], "check")
        self.assertEqual(cases[0].attrib["classname"], "rift.pkg")
        self.assertIsNone(cases[0].find("failure"))

    @patch("rift.package.rpm.Mock")
    def test_gitlab_junit_check_failed(self, mock_mock):
        """gitlab writes a failing junit report and returns failure"""
        self.make_pkg()
        with open(self.buildfiles["pkg:rpm"], "w") as spec:
            spec.write(
                gen_rpm_spec(
                    name="pkg",
                    version="1.0",
                    release="2",
                    arch="noarch",
                    buildsteps="$RPM_SOURCE_DIR\n$RPM_BUILD_ROOT",
                )
            )
        patch_file = make_temp_file(
            textwrap.dedent("""
                diff --git a/packages/pkg/pkg.spec b/packages/pkg/pkg.spec
                index d1a0d0e7..b3e36379 100644
                --- a/packages/pkg/pkg.spec
                +++ b/packages/pkg/pkg.spec
                @@ -1,6 +1,6 @@
                 Name:    pkg
                 Version:        1.0
                -Release:        1
                +Release:        2
                 Summary:        A package
                 Group:          System Environment/Base
                 License:        GPL
                """)
        )
        junit_file = make_temp_filename()
        mock_mock.return_value.read_spec = read_file
        # Check command returns failure
        with patch.object(mock_mock.return_value, "rpmlint", host_rpmlint):
            self.assertEqual(
                main(["gitlab", "--junit", junit_file, patch_file.name]), 1
            )

        # Check junit file is valid XML and contains a failure.
        root = ET.parse(junit_file).getroot()
        self.assertEqual(root.tag, "testsuite")
        self.assertEqual(root.attrib["tests"], "1")
        cases = root.findall("testcase")
        self.assertEqual(len(cases), 1)
        self.assertEqual(cases[0].attrib["name"], "check")
        failure = cases[0].find("failure")
        self.assertIsNotNone(failure)
        self.assertIn("rpmlint reported errors", failure.text)


class ControllerProjectActionGerritTest(RiftProjectTestCase):
    """
    Tests class for Controller action gerrit
    """

    @patch("rift.container.ContainerFile.analyze")
    @patch("rift.package.rpm.Mock")
    @patch("rift.controller.Review")
    def test_gerrit_multiformats(
        self, mock_review, mock_mock, mock_containerfile_analyze
    ):
        """simple gerrit with multiformats package"""
        self.make_pkg()
        patch_file = make_temp_file(
            textwrap.dedent("""
                diff --git a/packages/pkg/pkg.spec b/packages/pkg/pkg.spec
                index d1a0d0e7..b3e36379 100644
                --- a/packages/pkg/pkg.spec
                +++ b/packages/pkg/pkg.spec
                @@ -1,6 +1,6 @@
                 Name:    pkg
                 Version:        1.0
                -Release:        1
                +Release:        2
                 Summary:        A package
                 Group:          System Environment/Base
                 License:        GPL
                diff --git a/packages/pkg/Containerfile b/packages/pkg/Containerfile
                index a1a390f0..5755c3d6 100644
                --- a/packages/pkg/Containerfile
                +++ b/packages/pkg/Containerfile
                @@ -4,4 +4,4 @@ COPY . .
                 RUN cargo install --path .
                 FROM debian:stable-slim
                -COPY --from=builder /usr/local/cargo/bin/hello /usr/local/bin/hello
                +COPY --from=builder /usr/local/cargo/bin/hello /usr/local/sbin/hello
                 CMD ["hello"]
                """)
        )

        # mock Mock.read_spec to return spec file content directly read on host
        mock_mock.return_value.read_spec = read_file
        # Emulate rpmlint to return returncode 0
        mock_mock.return_value.rpmlint.return_value.returncode = 0
        main(["gerrit", "--change", "1", "--patchset", "2", patch_file.name])
        # Check rpmlint is run to analyze the RPM buildfile.
        mock_mock.return_value.rpmlint.assert_called_once()
        # Check Containerfile static analysis is run for OCI buildfile.
        mock_containerfile_analyze.assert_called_once()
        # Check review has not been invalidated but pushed
        mock_review.return_value.invalidate.assert_not_called()
        mock_review.return_value.push.assert_called_once()

    @patch("rift.container.ContainerFile.analyze")
    @patch("rift.package.rpm.Mock")
    @patch("rift.controller.Review")
    def test_gerrit_rpm(self, mock_review, mock_mock, mock_containerfile_analyze):
        """simple gerrit on rpm package"""
        self.make_pkg(formats=["rpm"])
        patch_file = make_temp_file(
            textwrap.dedent("""
                diff --git a/packages/pkg/pkg.spec b/packages/pkg/pkg.spec
                index d1a0d0e7..b3e36379 100644
                --- a/packages/pkg/pkg.spec
                +++ b/packages/pkg/pkg.spec
                @@ -1,6 +1,6 @@
                 Name:    pkg
                 Version:        1.0
                -Release:        1
                +Release:        2
                 Summary:        A package
                 Group:          System Environment/Base
                 License:        GPL
                """)
        )
        # mock Mock.read_spec to return spec file content directly read on host
        mock_mock.return_value.read_spec = read_file
        # Emulate rpmlint to return returncode 0
        mock_mock.return_value.rpmlint.return_value.returncode = 0
        main(["gerrit", "--change", "1", "--patchset", "2", patch_file.name])
        # Check rpmlint is run to analyze the RPM buildfile.
        mock_mock.return_value.rpmlint.assert_called_once()
        # Check Containerfile static analysis is skipped for RPM-only package.
        mock_containerfile_analyze.assert_not_called()

        # Check review has not been invalidated but pushed
        mock_review.return_value.invalidate.assert_not_called()
        mock_review.return_value.push.assert_called_once()

    @patch("rift.container.ContainerFile.analyze")
    @patch("rift.package.rpm.Mock")
    @patch("rift.controller.Review")
    def test_gerrit_oci(self, mock_review, mock_mock, mock_containerfile_analyze):
        """simple gerrit on oci package"""
        self.make_pkg(formats=["oci"])
        patch_file = make_temp_file(
            textwrap.dedent("""
                diff --git a/packages/pkg/Containerfile b/packages/pkg/Containerfile
                index a1a390f0..5755c3d6 100644
                --- a/packages/pkg/Containerfile
                +++ b/packages/pkg/Containerfile
                @@ -4,4 +4,4 @@ COPY . .
                 RUN cargo install --path .
                 FROM debian:stable-slim
                -COPY --from=builder /usr/local/cargo/bin/hello /usr/local/bin/hello
                +COPY --from=builder /usr/local/cargo/bin/hello /usr/local/sbin/hello
                 CMD ["hello"]
                """)
        )
        # mock Mock.read_spec to return spec file content directly read on host
        mock_mock.return_value.read_spec = read_file
        main(["gerrit", "--change", "1", "--patchset", "2", patch_file.name])
        # Check RPM static analysis is skipped for OCI-only package.
        mock_mock.return_value.rpmlint.assert_not_called()
        # Check Containerfile static analysis is run for OCI buildfile.
        mock_containerfile_analyze.assert_called_once()

        # Check review has not been invalidated but pushed
        mock_review.return_value.invalidate.assert_not_called()
        mock_review.return_value.push.assert_called_once()

    @patch("rift.container.ContainerFile.analyze")
    @patch("rift.package.rpm.Mock")
    @patch("rift.controller.Review")
    def test_gerrit_review_invalidated(
        self, mock_review, mock_mock, mock_containerfile_analyze
    ):
        """gerrit review invalidated"""
        # Make package and inject rpmlint error ($RPM_BUILD_ROOT and
        # RPM_SOURCE_DIR in buildsteps) in RPM spec file, with both rpmlint v1
        # and v2.
        self.make_pkg()
        with open(self.buildfiles["pkg:rpm"], "w") as spec:
            spec.write(
                gen_rpm_spec(
                    name="pkg",
                    version="1.0",
                    release="2",
                    arch="noarch",
                    buildsteps="$RPM_SOURCE_DIR\n$RPM_BUILD_ROOT",
                )
            )
        patch_file = make_temp_file(
            textwrap.dedent("""
                diff --git a/packages/pkg/pkg.spec b/packages/pkg/pkg.spec
                index d1a0d0e7..b3e36379 100644
                --- a/packages/pkg/pkg.spec
                +++ b/packages/pkg/pkg.spec
                @@ -1,6 +1,6 @@
                 Name:    pkg
                 Version:        1.0
                -Release:        1
                +Release:        2
                 Summary:        A package
                 Group:          System Environment/Base
                 License:        GPL
                """)
        )
        # mock Mock.read_spec to return spec file content directly read on host
        mock_mock.return_value.read_spec = read_file
        with patch.object(mock_mock.return_value, "rpmlint", host_rpmlint):
            main(["gerrit", "--change", "1", "--patchset", "2", patch_file.name])
        # Check Containerfile static analysis is skipped for RPM-only package.
        mock_containerfile_analyze.assert_not_called()
        # Check review has been invalidated and pushed
        mock_review.return_value.invalidate.assert_called_once()
        mock_review.return_value.push.assert_called_once()


class ControllerProjectActionChangelogTest(RiftProjectTestCase):
    """
    Tests class for Controller action changelog
    """

    def test_action_changelog_without_maintainer(self):
        """changelog without maintainer"""
        with self.assertRaisesRegex(RiftError, "You must specify a maintainer"):
            main(["changelog", "pkg", "-c", "basic change"])

    def test_action_changelog_pkg_not_found(self):
        """changelog package not found"""
        with self.assertRaisesRegex(
            RiftError, "Package 'pkg' directory does not exist"
        ):
            main(["changelog", "pkg", "-c", "basic change", "-t", "Myself"])

    @patch("rift.package.rpm.Mock")
    def test_action_changelog_multiformats(self, mock_mock):
        """simple changelog on multiformats package"""
        self.make_pkg()
        # mock Mock.read_spec to return spec file content directly read on host
        mock_mock.return_value.read_spec = read_file
        with self.assertLogs(level="INFO") as log:
            self.assertEqual(
                main(["changelog", "pkg", "-c", "basic change", "-t", "Myself"]), 0
            )
        # Check presence of log message to indicate other formats are skipped.
        self.assertIn(
            "INFO:root:Skipping package format oci which does not support changelog",
            log.output,
        )
        pkg = PackageRPM("pkg", self.config, self.staff, self.modules)
        pkg.load()
        self.assertEqual(
            pkg.spec.changelog_name, "Myself <buddy@somewhere.org> - 1.0-1"
        )
        self.assertEqual(pkg.spec.version, "1.0")
        self.assertEqual(pkg.spec.release, "1")

    @patch("rift.package.rpm.Mock")
    def test_action_changelog_rpm(self, mock_mock):
        """simple changelog on rpm package"""
        self.make_pkg(formats=["rpm"])
        # mock Mock.read_spec to return spec file content directly read on host
        mock_mock.return_value.read_spec = read_file
        with self.assertLogs(level="INFO") as log:
            self.assertEqual(
                main(["changelog", "pkg", "-c", "basic change", "-t", "Myself"]), 0
            )
        # Check absence of log message to indicate other formats are skipped.
        self.assertNotIn(
            "INFO:root:Skipping package format oci which does not support changelog",
            log.output,
        )
        pkg = PackageRPM("pkg", self.config, self.staff, self.modules)
        pkg.load()
        self.assertEqual(
            pkg.spec.changelog_name, "Myself <buddy@somewhere.org> - 1.0-1"
        )
        self.assertEqual(pkg.spec.version, "1.0")
        self.assertEqual(pkg.spec.release, "1")

    def test_action_changelog_oci(self):
        """simple changelog on oci package"""
        self.make_pkg(formats=["oci"])
        with self.assertLogs(level="INFO") as log:
            self.assertEqual(
                main(["changelog", "pkg", "-c", "basic change", "-t", "Myself"]), 1
            )
        # Check presence of log message to indicate other formats are skipped.
        self.assertIn(
            "INFO:root:Skipping package format oci which does not support changelog",
            log.output,
        )
        # Check presence of error in logs for unability to update any changelog.
        self.assertIn(
            "ERROR:root:Unable to find package pkg with changelog to update", log.output
        )

    @patch("rift.package.rpm.Mock")
    def test_action_changelog_formats(self, mock_mock):
        """simple changelog with format restriction"""
        self.make_pkg()
        # mock Mock.read_spec to return spec file content directly read on host
        mock_mock.return_value.read_spec = read_file
        with self.assertLogs(level="INFO") as log:
            self.assertEqual(
                main(
                    [
                        "changelog",
                        "pkg",
                        "-c",
                        "basic change",
                        "-t",
                        "Myself",
                        "--formats",
                        "rpm",
                    ]
                ),
                0,
            )

        # Check presence of log message to indicate other formats are skipped.
        self.assertIn(
            "INFO:root:Skipping changelog update on oci package pkg due to "
            "restriction on package formats",
            log.output,
        )

        pkg = PackageRPM("pkg", self.config, self.staff, self.modules)
        pkg.load()
        self.assertEqual(
            pkg.spec.changelog_name, "Myself <buddy@somewhere.org> - 1.0-1"
        )
        self.assertEqual(pkg.spec.version, "1.0")
        self.assertEqual(pkg.spec.release, "1")

    @patch("rift.package.rpm.Mock")
    def test_action_changelog_bump(self, mock_mock):
        """simple changelog with bump"""
        self.make_pkg()
        # mock Mock.read_spec to return spec file content directly read on host
        mock_mock.return_value.read_spec = read_file
        self.assertEqual(
            main(["changelog", "pkg", "-c", "basic change", "-t", "Myself", "--bump"]),
            0,
        )
        pkg = PackageRPM("pkg", self.config, self.staff, self.modules)
        pkg.load()
        self.assertEqual(
            pkg.spec.changelog_name, "Myself <buddy@somewhere.org> - 1.0-2"
        )
        self.assertEqual(pkg.spec.version, "1.0")
        self.assertEqual(pkg.spec.release, "2")

    @patch("rift.package.rpm.Mock")
    def test_action_changelog_unknown_maintainer(self, mock_mock):
        """changelog with unknown maintainer"""
        self.make_pkg()
        mock_mock.return_value.read_spec = read_file
        with self.assertRaisesRegex(
            RiftError, "Unknown maintainer Fail, cannot be found in staff"
        ):
            main(["changelog", "pkg", "-c", "basic change", "-t", "Fail"])


class ControllerProjectActionRepoTest(RiftProjectTestCase):
    """
    Tests class for Controller action repo
    """

    def setUp(self):
        super().setUp()
        self.config.set("arch", ["x86_64", "aarch64"])
        self.config.options["repos"] = {
            "os": {"url": "https://pkgs.internal:8443/8.8/BaseOS/$arch/os"},
            "private": {
                "url": "https://pkgs.internal/private/$arch",
                "auth": "idp_token",
            },
            "local": {"url": "file:///var/repos/$arch"},
        }
        self.config.options["aarch64"] = {
            "repos": {"alt": {"url": "https://pkgs.internal:8443/alt"}}
        }
        self.update_project_conf()

    def test_generate_stdout(self):
        """Test repo generate renders x86_64 repositories on stdout."""
        buf = StringIO()
        with patch.object(
            ArchRepositoriesRPM,
            "generate",
            autospec=True,
            return_value=[("rendered", "rendered\n")],
        ) as generate, patch("sys.stdout", buf):
            rc = main(["repo", "generate", "--arch", "x86_64"])
        self.assertEqual(rc, 0)
        self.assertEqual(buf.getvalue(), "rendered\n")
        args, kwargs = generate.call_args
        (repos,) = args
        self.assertEqual(repos.arch, "x86_64")
        self.assertCountEqual(
            [repo.name for repo in repos.supplementaries], ["os", "private", "local"]
        )
        self.assertIsNone(kwargs["host"])
        self.assertIsNone(kwargs["token_proxy"])

    def test_generate_default_arch(self):
        """Test repo generate uses project chroot architecture by default."""
        with patch.object(
            ArchRepositoriesRPM, "generate", autospec=True, return_value=[]
        ) as generate, patch("sys.stdout", StringIO()):
            rc = main(["repo", "generate"])
        self.assertEqual(rc, 0)
        self.assertEqual(generate.call_args[0][0].arch, self.config.chroot_arch())

    def test_generate_output_file(self):
        """Test repo generate writes output file with host and token proxy."""
        output = os.path.join(self.projdir, "rift.repo")
        with patch.object(
            ArchRepositoriesRPM,
            "generate",
            autospec=True,
            return_value=[("rendered", "rendered\n")],
        ) as generate:
            rc = main(
                [
                    "repo",
                    "generate",
                    "-H",
                    "pkgs.external",
                    "--token-proxy",
                    "http://127.0.0.1:8765",
                    "-o",
                    output,
                    "--arch",
                    "x86_64",
                ]
            )
        self.assertEqual(rc, 0)
        self.assertEqual(read_file(output), "rendered\n")
        kwargs = generate.call_args[1]
        self.assertEqual(kwargs["host"], RepositoryHost(None, "pkgs.external", None))
        self.assertEqual(kwargs["token_proxy"], "127.0.0.1:8765")

    def test_generate_arch_repos(self):
        """Test repo generate resolves architecture specific repositories."""
        with patch.object(
            ArchRepositoriesRPM, "generate", autospec=True, return_value=[]
        ) as generate, patch("sys.stdout", StringIO()):
            rc = main(
                ["repo", "generate", "--arch", "aarch64", "-H", "http://pkgs.external"]
            )
        self.assertEqual(rc, 0)
        args, kwargs = generate.call_args
        (repos,) = args
        self.assertEqual(repos.arch, "aarch64")
        self.assertEqual([repo.name for repo in repos.supplementaries], ["alt"])
        self.assertEqual(kwargs["host"], RepositoryHost("http", "pkgs.external", None))

    def test_generate_rendered(self):
        """Test repo generate end-to-end rendering."""
        buf = StringIO()
        with patch("sys.stdout", buf):
            rc = main(["repo", "generate", "--arch", "x86_64"])
        self.assertEqual(rc, 0)
        self.assertIn(
            "[os]\nname=os\nbaseurl=https://pkgs.internal:8443/8.8/BaseOS/$basearch/os\n",
            buf.getvalue(),
        )

    def test_generate_output_dir(self):
        """Test repo generate writes one file per repository in output directory."""
        output_dir = os.path.join(self.projdir, "repos.d")
        rc = main(["repo", "generate", "--arch", "x86_64", "-d", output_dir])
        self.assertEqual(rc, 0)
        self.assertCountEqual(
            os.listdir(output_dir), ["os.repo", "private.repo", "local.repo"]
        )
        content = read_file(os.path.join(output_dir, "os.repo"))
        self.assertTrue(
            content.startswith(
                "[os]\nname=os\n"
                "baseurl=https://pkgs.internal:8443/8.8/BaseOS/$basearch/os\n"
            )
        )
        self.assertTrue(content.endswith("\n"))
        self.assertEqual(content.count("["), 1)

    def test_generate_invalid_host(self):
        """Test repo generate fails on invalid host."""
        with self.assertRaisesRegex(RiftError, "expected no path"):
            main(["repo", "generate", "-H", "pkgs.external/extra"])


class ControllerArgumentsTest(RiftTestCase):
    """Arguments parsing tests for Controller module"""

    def test_make_parser_updaterepo(self):
        """Test option parsing"""
        args = ["build", "a_package", "--dont-update-repo"]
        parser = make_parser()
        opts = parser.parse_args(args)
        self.assertFalse(opts.updaterepo)

    def test_parse_args_build(self):
        """Test build command options parsing"""
        parser = make_parser()

        args = ["build"]
        opts = parser.parse_args(args)
        self.assertIsNone(opts.formats)
        self.assertFalse(opts.quiet)
        self.assertFalse(opts.seq)

        opts = parser.parse_args(["build", "--seq"])
        self.assertTrue(opts.seq)

        opts = parser.parse_args(["build", "--quiet"])
        self.assertTrue(opts.quiet)
        opts = parser.parse_args(["build", "-q"])
        self.assertTrue(opts.quiet)

        args = ["build", "--formats", "rpm"]
        opts = parser.parse_args(args)
        self.assertCountEqual(opts.formats, ["rpm"])

        args = ["build", "--formats", "rpm", "oci"]
        opts = parser.parse_args(args)
        self.assertCountEqual(opts.formats, ["rpm", "oci"])

        args = ["build", "--formats", "fail"]
        with self.assertRaises(SystemExit):
            opts = parser.parse_args(args)

    def test_parse_args_test(self):
        """Test test command options parsing"""
        parser = make_parser()

        args = ["test"]
        opts = parser.parse_args(args)
        self.assertIsNone(opts.formats)

        args = ["test", "--formats", "rpm"]
        opts = parser.parse_args(args)
        self.assertCountEqual(opts.formats, ["rpm"])

        args = ["test", "--formats", "rpm", "oci"]
        opts = parser.parse_args(args)
        self.assertCountEqual(opts.formats, ["rpm", "oci"])

        args = ["test", "--formats", "fail"]
        with self.assertRaises(SystemExit):
            opts = parser.parse_args(args)

        opts = parser.parse_args(["test"])
        self.assertFalse(opts.seq)
        self.assertFalse(opts.quiet)
        opts = parser.parse_args(["test", "--seq", "--quiet"])
        self.assertTrue(opts.seq)
        self.assertTrue(opts.quiet)

    def test_parse_args_validate(self):
        """Test validate command options parsing"""
        parser = make_parser()

        args = ["validate"]
        opts = parser.parse_args(args)
        self.assertIsNone(opts.formats)
        self.assertFalse(opts.quiet)
        self.assertFalse(opts.seq)

        opts = parser.parse_args(["validate", "--seq"])
        self.assertTrue(opts.seq)

        opts = parser.parse_args(["validate", "--quiet"])
        self.assertTrue(opts.quiet)
        opts = parser.parse_args(["validate", "-q", "pkg"])
        self.assertTrue(opts.quiet)

        args = ["validate", "--formats", "rpm"]
        opts = parser.parse_args(args)
        self.assertCountEqual(opts.formats, ["rpm"])

        args = ["validate", "--formats", "rpm", "oci"]
        opts = parser.parse_args(args)
        self.assertCountEqual(opts.formats, ["rpm", "oci"])

        args = ["validate", "--formats", "fail"]
        with self.assertRaises(SystemExit):
            parser.parse_args(args)

    def test_parse_args_validdiff(self):
        """Test validdiff command options parsing"""
        parser = make_parser()

        opts = parser.parse_args(["validdiff", "/dev/null"])
        self.assertFalse(opts.quiet)
        self.assertIsNone(opts.formats)
        self.assertFalse(opts.seq)

        opts = parser.parse_args(["validdiff", "/dev/null", "--seq"])
        self.assertTrue(opts.seq)

        opts = parser.parse_args(["validdiff", "/dev/null", "-q"])
        self.assertTrue(opts.quiet)
        opts = parser.parse_args(["validdiff", "/dev/null", "--quiet"])
        self.assertTrue(opts.quiet)

        args = ["validdiff", "/dev/null", "--formats", "rpm"]
        opts = parser.parse_args(args)
        self.assertCountEqual(opts.formats, ["rpm"])

        args = ["validdiff", "/dev/null", "--formats", "fail"]
        with self.assertRaises(SystemExit):
            parser.parse_args(args)

    def test_parse_args_query(self):
        """Test query command options parsing"""
        parser = make_parser()

        args = ["query"]
        opts = parser.parse_args(args)
        self.assertIsNone(opts.formats)

        args = ["query", "--formats", "rpm"]
        opts = parser.parse_args(args)
        self.assertCountEqual(opts.formats, ["rpm"])

        args = ["query", "--formats", "rpm", "oci"]
        opts = parser.parse_args(args)
        self.assertCountEqual(opts.formats, ["rpm", "oci"])

        args = ["query", "--formats", "fail"]
        with self.assertRaises(SystemExit):
            parser.parse_args(args)

    def test_parse_args_changelog(self):
        """Test changelog command options parsing"""
        parser = make_parser()

        args = ["changelog"]
        with self.assertRaises(SystemExit):
            opts = parser.parse_args(args)

        args = ["changelog", "pkg"]
        with self.assertRaises(SystemExit):
            opts = parser.parse_args(args)

        args = ["changelog", "pkg", "-c", "comment"]
        opts = parser.parse_args(args)
        self.assertIsNone(opts.formats)

        args = ["changelog", "pkg", "-c", "comment", "--formats", "rpm"]
        opts = parser.parse_args(args)
        self.assertCountEqual(opts.formats, ["rpm"])

        args = ["changelog", "pkg", "-c", "comment", "--formats", "rpm", "oci"]
        opts = parser.parse_args(args)
        self.assertCountEqual(opts.formats, ["rpm", "oci"])

        args = ["changelog", "pkg", "-c", "comment", "--formats", "fail"]
        with self.assertRaises(SystemExit):
            opts = parser.parse_args(args)

    def test_parse_args_gerrit(self):
        """Test gerrit command options parsing"""
        parser = make_parser()

        for args in (
            ["gerrit", "--change", "1", "--patchset", "2"],
            ["gerrit", "--patchset", "2", "/dev/null"],
            ["gerrit", "--change", "1", "/dev/null"],
        ):
            with self.assertRaisesRegex(SystemExit, "2"):
                opts = parser.parse_args(args)

        args = ["gerrit", "--change", "1", "--patchset", "2", "/dev/null"]
        opts = parser.parse_args(args)
        self.assertIsNone(opts.formats)

        args = [
            "gerrit",
            "--change",
            "1",
            "--patchset",
            "2",
            "/dev/null",
            "--formats",
            "rpm",
        ]
        opts = parser.parse_args(args)
        self.assertCountEqual(opts.formats, ["rpm"])

        args = [
            "gerrit",
            "--change",
            "1",
            "--patchset",
            "2",
            "/dev/null",
            "--formats",
            "rpm",
            "oci",
        ]
        opts = parser.parse_args(args)
        self.assertCountEqual(opts.formats, ["rpm", "oci"])

        args = [
            "gerrit",
            "--change",
            "1",
            "--patchset",
            "2",
            "/dev/null",
            "--formats",
            "fail",
        ]
        with self.assertRaises(SystemExit):
            opts = parser.parse_args(args)

    def test_parse_args_graph(self):
        """Test graph command options parsing"""
        parser = make_parser()

        args = ["graph"]
        opts = parser.parse_args(args)
        self.assertFalse(opts.with_external)
        self.assertIsNone(opts.formats)
        self.assertIsNone(opts.module)
        self.assertCountEqual(opts.packages, [])

        args = [
            "graph",
            "--with-external",
            "--formats",
            "rpm",
            "--module",
            "storage",
            "package1",
            "package2",
        ]
        opts = parser.parse_args(args)
        self.assertTrue(opts.with_external)
        self.assertCountEqual(opts.formats, ["rpm"])
        self.assertEqual(opts.module, "storage")
        self.assertCountEqual(opts.packages, ["package1", "package2"])

        args = ["graph", "--formats", "fail"]
        with self.assertRaises(SystemExit):
            opts = parser.parse_args(args)

    def test_make_parser_vm(self):
        """Test vm command options parsing"""
        parser = make_parser()

        args = ["vm", "--arch", "x86_64"]
        opts = parser.parse_args(args)
        self.assertEqual(opts.command, "vm")

        args = ["vm", "start"]
        opts = parser.parse_args(args)
        self.assertEqual(opts.vm_cmd, "start")
        self.assertFalse(opts.force)

        args = ["vm", "start", "--force"]
        opts = parser.parse_args(args)
        self.assertEqual(opts.vm_cmd, "start")
        self.assertTrue(opts.force)

        args = ["vm", "connect"]
        opts = parser.parse_args(args)
        self.assertEqual(opts.vm_cmd, "connect")
        self.assertFalse(opts.noproxy)

        args = ["vm", "connect", "--noproxy"]
        opts = parser.parse_args(args)
        self.assertEqual(opts.vm_cmd, "connect")
        self.assertTrue(opts.noproxy)

        args = ["vm", "--arch", "x86_64", "connect"]
        opts = parser.parse_args(args)
        self.assertEqual(opts.vm_cmd, "connect")

        args = ["vm", "build", "--url", "http://image"]
        opts = parser.parse_args(args)
        self.assertEqual(opts.vm_cmd, "build")
        self.assertEqual(opts.url, "http://image")
        self.assertFalse(opts.force)

        args = ["vm", "build", "--url", "http://image", "--force"]
        opts = parser.parse_args(args)
        self.assertTrue(opts.force)

        args = ["vm", "build", "--url", "http://image", "--deploy"]
        opts = parser.parse_args(args)
        self.assertTrue(opts.deploy)

        OUTPUT_IMG = "OUTPUT"

        args = ["vm", "build", "--url", "http://image", "-o", OUTPUT_IMG]
        opts = parser.parse_args(args)
        self.assertEqual(opts.output, OUTPUT_IMG)

        args = ["vm", "build", "--url", "http://image", "--output", OUTPUT_IMG]
        opts = parser.parse_args(args)
        self.assertEqual(opts.output, OUTPUT_IMG)

        # This must fail due to missing output filename
        args = ["vm", "build", "--url", "http://image", "--output"]
        with self.assertRaises(SystemExit):
            parser.parse_args(args)

    def test_parse_args_repo_missing_command(self):
        """Test repo parser fails without sub-command."""
        with self.assertRaises(SystemExit):
            make_parser().parse_args(["repo"])

    def test_parse_args_repo_generate_defaults(self):
        """Test repo generate parser defaults."""
        opts = make_parser().parse_args(["repo", "generate"])
        self.assertEqual(opts.repo_cmd, "generate")
        self.assertIsNone(opts.output)
        self.assertIsNone(opts.output_dir)
        self.assertIsNone(opts.arch)
        self.assertIsNone(opts.host)
        self.assertIsNone(opts.token_proxy)

    def test_parse_args_repo_generate_options(self):
        """Test repo generate parser options."""
        opts = make_parser().parse_args(
            [
                "repo",
                "generate",
                "-o",
                "out.repo",
                "--arch",
                "aarch64",
                "--host",
                "pkgs.external",
                "--token-proxy",
                "http://127.0.0.1:8765",
            ]
        )
        self.assertEqual(opts.output, "out.repo")
        self.assertEqual(opts.arch, "aarch64")
        self.assertEqual(opts.host, "pkgs.external")
        self.assertEqual(opts.token_proxy, "http://127.0.0.1:8765")
        short = make_parser().parse_args(["repo", "generate", "-H", "pkgs.external"])
        self.assertEqual(short.host, "pkgs.external")

    def test_parse_args_repo_generate_output_dir(self):
        """Test repo generate parser output directory option."""
        opts = make_parser().parse_args(["repo", "generate", "-d", "repos.d"])
        self.assertEqual(opts.output_dir, "repos.d")
        self.assertIsNone(opts.output)
        opts = make_parser().parse_args(["repo", "generate", "--output-dir", "x"])
        self.assertEqual(opts.output_dir, "x")

    def test_parse_args_repo_generate_output_exclusive(self):
        """Test repo generate parser rejects both output file and directory."""
        with self.assertRaises(SystemExit), patch("sys.stderr", StringIO()):
            make_parser().parse_args(
                ["repo", "generate", "-o", "out.repo", "-d", "repos.d"]
            )


class ReposConfParseTest(RiftTestCase):
    """Tests for parse_host and parse_token_proxy."""

    def test_parse_host(self):
        self.assertEqual(
            parse_host("pkgs.external"),
            RepositoryHost(None, "pkgs.external", None),
        )
        self.assertEqual(
            parse_host("pkgs.external:9443"),
            RepositoryHost(None, "pkgs.external", 9443),
        )
        self.assertEqual(
            parse_host("http://pkgs.external"),
            RepositoryHost("http", "pkgs.external", None),
        )
        self.assertEqual(
            parse_host("http://pkgs.external:8080"),
            RepositoryHost("http", "pkgs.external", 8080),
        )
        with self.assertRaisesRegex(RiftError, "expected no path"):
            parse_host("pkgs.external/extra")
        with self.assertRaisesRegex(RiftError, "expected no path"):
            parse_host("http://pkgs.external/extra")
        with self.assertRaisesRegex(RiftError, "expected host, host:port"):
            parse_host("http://user:pass@pkgs.external")
        with self.assertRaisesRegex(RiftError, "expected host, host:port"):
            parse_host("http://pkgs.external?arch=1")
        with self.assertRaisesRegex(RiftError, "expected host, host:port"):
            parse_host("http://")
        with self.assertRaisesRegex(RiftError, "expected host, host:port"):
            parse_host("pkgs.external:abc")

    def test_parse_token_proxy(self):
        self.assertEqual(
            parse_token_proxy("http://127.0.0.1:8765"),
            "127.0.0.1:8765",
        )
        self.assertEqual(
            parse_token_proxy("http://127.0.0.1:8765/"),
            "127.0.0.1:8765",
        )
        with self.assertRaisesRegex(RiftError, "expected an http URL with a host"):
            parse_token_proxy("https://127.0.0.1:8765")
        with self.assertRaisesRegex(RiftError, "expected an http URL with a host"):
            parse_token_proxy("http://")
        with self.assertRaisesRegex(RiftError, "expected no path other than /"):
            parse_token_proxy("http://127.0.0.1:8765/extra")
        with self.assertRaisesRegex(RiftError, "expected no user info, query"):
            parse_token_proxy("http://user:pass@127.0.0.1:8765")
        with self.assertRaisesRegex(RiftError, "expected no user info, query"):
            parse_token_proxy("http://127.0.0.1:8765?arch=1")
