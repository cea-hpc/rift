#
# Copyright (C) 2023 CEA
#

import getpass
import os
import shlex
import tempfile
from textwrap import dedent
from unittest.mock import ANY, MagicMock, patch

from rift import RiftError
from rift.config import _DEFAULT_VARIANT
from rift.mock import Mock, rpmlint_chroot_script, rpmlint_env
from rift.repository import ProjectArchRepositories
from rift.repository.rpm import ConsumableRepository
from rift.rpm import RPM
from rift.run import RunResult
from rift.temp_dir import TempDir

from .test_utils import RiftProjectTestCase

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))


class MockTest(RiftProjectTestCase):
    """
    Tests class for Mock
    """

    def test_mock_object(self):
        """Test Mock instanciation and buildroot name (arch, version, slot)."""
        user = getpass.getuser()
        mock0 = Mock(config=[], arch="x86_64", proj_vers=1.0)
        self.assertEqual(mock0._mockname, f"rift-x86_64-{user}-1.0-0")
        self.assertEqual(mock0._config, [])
        self.assertEqual(mock0._slot, 0)
        mock1 = Mock(config=[], arch="x86_64", proj_vers=1.0, slot=1)
        self.assertEqual(mock1._mockname, f"rift-x86_64-{user}-1.0-1")
        mock2 = Mock(config=[], arch="x86_64", proj_vers=1.0, slot=2)
        self.assertEqual(mock2._mockname, f"rift-x86_64-{user}-1.0-2")

    def test_build_context(self):
        """Test mock context generation"""
        arch = "aarch64"
        _repo_config = {
            "module_hotfixes": True,
            "excludepkgs": "somepkg",
            "proxy": "myproxy",
        }
        mock = Mock({}, arch)
        repolist = [
            ConsumableRepository(
                f"file:///tmp/{arch}", name="tmp", options=_repo_config
            )
        ]
        context = mock._build_template_ctx(repolist)
        self.assertEqual(
            context["name"],
            f"rift-{arch}-{getpass.getuser()}-0",
        )
        self.assertEqual(context["arch"], arch)
        repos_ctx = context["repos"][0]
        self.assertEqual(repos_ctx["name"], "tmp")
        self.assertEqual(repos_ctx["priority"], 999)
        self.assertEqual(repos_ctx["url"], "file:///tmp/$basearch")
        self.assertEqual(repos_ctx["module_hotfixes"], True)
        self.assertEqual(repos_ctx["excludepkgs"], "somepkg")
        self.assertEqual(repos_ctx["proxy"], "myproxy")

    @patch("rift.mock.run_command")
    def test_init(self, mock_run_command):
        """Test Mock init creates all files required by mock"""
        # Emulate successful mock execution
        mock_run_command.return_value = RunResult(0, None, None)
        mock = Mock(config=self.config, arch="x86_64", proj_vers=1.0)
        mock.init([])
        self.assertTrue(
            os.path.exists(os.path.join(mock._tmpdir.path, mock.MOCK_DEFAULT))
        )
        for filename in mock.MOCK_FILES:
            self.assertTrue(os.path.exists(os.path.join(mock._tmpdir.path, filename)))
        mock.clean()

    @patch("rift.mock.run_command")
    def test_init_mock_failure(self, mock_run_command):
        """Test Mock init raise error on mock command failure"""
        # Emulate mock execution failure
        mock_run_command.return_value = RunResult(1, "output", None)
        mock = Mock(config=self.config, arch="x86_64", proj_vers=1.0)
        with self.assertRaisesRegex(RiftError, "^output$"):
            mock.init([])
        mock.clean()

    def test_init_unexisting_repo(self):
        """Test Mock init raise error on unexisting local file repository"""
        # Emulate mock execution failure
        mock = Mock(config=self.config, arch="x86_64", proj_vers=1.0)
        with self.assertRaisesRegex(
            RiftError,
            "^Repository /fail does not exist, unable to initialize Mock environment$",
        ):
            mock.init([ConsumableRepository("file:///fail")])
        mock.clean()

    def test_args(self):
        """Test mock standard arguments"""
        mock = Mock(config={}, arch="x86_64", proj_vers=1.0)
        # Init tmp directory
        mock._tmpdir = TempDir("test_mock")
        mock._tmpdir.create()
        self.assertEqual(
            mock._mock_base(),
            [
                "mock",
                "--config-opts",
                "print_main_output=yes",
                f"--configdir={mock._tmpdir.path}",
            ],
        )

    def test_args_with_macros(self):
        """Test Mock macro arguments"""
        mock = Mock(
            config={"rpm_macros": {"my_version": 1}}, arch="x86_64", proj_vers=1.0
        )
        # Init tmp directory
        mock._tmpdir = TempDir("test_mock")
        mock._tmpdir.create()

        macro_file = os.path.join(mock._tmpdir.path, "rpm.macro")
        self.assertEqual(
            mock._mock_base(),
            [
                "mock",
                "--config-opts",
                "print_main_output=yes",
                f"--configdir={mock._tmpdir.path}",
                f"--macro-file={macro_file}",
            ],
        )
        self.assertEqual(open(macro_file).readlines(), ["%my_version 1\n"])

    @patch("rift.mock.run_command")
    def test_build_rpms(self, mock_run_command):
        """Test Mock build_rpms() mock build command line"""
        # Emulate successful mock execution
        mock_run_command.return_value = RunResult(0, None, None)
        mock = Mock(config=self.config, arch="x86_64", proj_vers=1.0)
        # Init tmp directory
        mock._tmpdir = TempDir("test_mock")
        mock._tmpdir.create()

        src_rpm_path = os.path.join(TESTS_DIR, "materials", "pkg-1.0-1.src.rpm")
        repos = ProjectArchRepositories(self.config, "x86_64").for_format("rpm")
        srpm = RPM(src_rpm_path)
        mock.build_rpms(srpm, _DEFAULT_VARIANT, repos, False)
        mock_run_command.assert_called_once_with(
            [
                "mock",
                "--config-opts",
                "print_main_output=yes",
                f"--configdir={mock._tmpdir.path}",
                "--no-clean",
                "--no-cleanup-after",
                src_rpm_path,
            ],
            live_output=True,
            capture_output=True,
            merge_out_err=True,
            cwd="/",
        )

    @patch("rift.mock.run_command")
    def test_build_rpms_variant(self, mock_run_command):
        """Test Mock build_rpms() mock build command line with variant"""
        # Emulate successful mock execution
        mock_run_command.return_value = RunResult(0, None, None)
        mock = Mock(config=self.config, arch="x86_64", proj_vers=1.0)
        # Init tmp directory
        mock._tmpdir = TempDir("test_mock")
        mock._tmpdir.create()
        src_rpm_path = os.path.join(TESTS_DIR, "materials", "pkg-1.0-1.src.rpm")
        repos = ProjectArchRepositories(self.config, "x86_64").for_format("rpm")
        repos.for_variant = MagicMock(
            return_value=[
                ConsumableRepository("http://repo1", name="variant1-repo1"),
                ConsumableRepository("http://repo2", name="variant1-repo2"),
            ]
        )
        srpm = RPM(src_rpm_path)
        mock.build_rpms(srpm, "variant1", repos, False)
        mock_run_command.assert_called_once_with(
            [
                "mock",
                "--config-opts",
                "print_main_output=yes",
                f"--configdir={mock._tmpdir.path}",
                "--no-clean",
                "--no-cleanup-after",
                src_rpm_path,
                "--with",
                "variant1",
                "--enablerepo",
                "variant1-repo1",
                "--enablerepo",
                "variant1-repo2",
            ],
            live_output=True,
            capture_output=True,
            merge_out_err=True,
            cwd="/",
        )

    @patch("rift.mock.run_command")
    def test_read_spec(self, mock_run_command):
        err = "error: foo\nwarning: bar\nsh: baz\nrpm: qux\negrep\n"
        specfile = "/dev/'package' \"2.spec"
        specfile_rp = os.path.realpath(specfile)
        mock_run_command.return_value = RunResult(0, "standard output", err)
        mock = Mock(config=self.config, arch="x86_64", proj_vers=1.0)
        mock.init([])
        result = mock.read_spec(specfile)
        mock_run_command.assert_called_with(
            [
                "mock",
                "--config-opts",
                "print_main_output=yes",
                f"--configdir={mock._tmpdir.path}",
                "--plugin-option=bind_mount:dirs=" + str([(specfile_rp, specfile_rp)]),
                "shell",
                "rpmspec",
                "--parse",
                shlex.quote(specfile_rp),
            ],
            live_output=True,
            capture_output=True,
            merge_out_err=False,
            cwd="/",
        )
        mock.clean()
        self.assertEqual(result, "standard output")

    @patch("rift.mock.run_command")
    def test_read_spec_variant(self, mock_run_command):
        """Non-main variant is enabled with rpmspec --define before --parse."""
        mock_run_command.return_value = RunResult(
            0, "standard output", "standard error"
        )
        mock = Mock(config=self.config, arch="x86_64", proj_vers=1.0)
        mock.init([])
        mock.read_spec("/dev/package.spec", "variant1")
        mock_run_command.assert_called_with(
            [
                "mock",
                "--config-opts",
                "print_main_output=yes",
                f"--configdir={mock._tmpdir.path}",
                "--plugin-option=bind_mount:dirs="
                "[('/dev/package.spec', '/dev/package.spec')]",
                "shell",
                "rpmspec",
                "--define",
                shlex.quote("_with_variant1 --with-variant1"),
                "--parse",
                shlex.quote("/dev/package.spec"),
            ],
            live_output=True,
            capture_output=True,
            merge_out_err=False,
            cwd="/",
        )
        mock.clean()

    @patch("rift.mock.run_command")
    def test_read_spec_exec_error(self, mock_run_command):
        mock = Mock(config=self.config, arch="x86_64", proj_vers=1.0)
        # First run_command call for init OK
        mock_run_command.return_value = RunResult(
            0, "standard output", "standard error"
        )
        mock.init([])
        # Second run_command call for rpmspec with non-zero return code
        mock_run_command.return_value = RunResult(
            1, "standard output", "standard error"
        )
        with self.assertRaisesRegex(RiftError, "standard error"):
            mock.read_spec("/dev/package.spec")
        mock.clean()

    def test_rpmlint_env_returns_none_without_configdir(self):
        """Test rpmlint_env() returns None without configdir."""
        self.assertIsNone(rpmlint_env())
        self.assertIsNone(rpmlint_env(None))
        self.assertIsNone(rpmlint_env(""))

    def test_rpmlint_env_sets_xdg_config_home_realpath(self):
        """Test rpmlint_env() sets XDG_CONFIG_HOME to realpath of configdir."""
        with tempfile.TemporaryDirectory() as tmp:
            cfg = os.path.join(tmp, "nested")
            os.mkdir(cfg)
            env = rpmlint_env(cfg)
            self.assertIsNotNone(env)
            self.assertEqual(env["XDG_CONFIG_HOME"], os.path.realpath(cfg))
            self.assertIsNot(env, os.environ)

    def test_rpmlint_env_is_copy_of_environ(self):
        """Test rpmlint_env() is a copy of os.environ."""
        with patch.dict(os.environ, {"RIFT_RPMLINT_ENV_TEST": "orig"}, clear=False):
            env = rpmlint_env("/tmp")
            self.assertEqual(env["RIFT_RPMLINT_ENV_TEST"], "orig")
            env["RIFT_RPMLINT_ENV_TEST"] = "changed"
            self.assertEqual(os.environ["RIFT_RPMLINT_ENV_TEST"], "orig")

    def test_rpmlint_chroot_script(self):
        """Test rpmlint_chroot_script() returns shell script for rpmlint."""
        # Generate spec file in temporary directory and generate script.
        with tempfile.TemporaryDirectory() as tmp:
            spec = os.path.join(tmp, "pkg.spec")
            with open(spec, "w", encoding="utf-8"):
                pass
            script = rpmlint_chroot_script(spec)
        self.assertEqual(
            script,
            dedent(f"""
                set +e
                VERLINE=$(rpmlint --version 2>/dev/null | head -1)
                if echo "$VERLINE" | grep -q '^2'; then
                    rpmlint {spec}
                else
                    rpmlint -o 'NetworkEnabled False' -f {tmp}/rpmlint {spec}
                fi
                exit $?
            """).strip(),
        )

    def test_rpmlint_chroot_script_v2_branch_inserts_config_when_toml_exists(self):
        """Test rpmlint_chroot_script() v2 branch inserts config when toml exists."""
        # Generate spec and toml files in temporary directory and generate script.
        with tempfile.TemporaryDirectory() as tmp:
            spec = os.path.join(tmp, "pkg.spec")
            with open(spec, "w", encoding="utf-8"):
                pass
            with open(os.path.join(tmp, "rpmlint.toml"), "w", encoding="utf-8"):
                pass
            script = rpmlint_chroot_script(spec)
        # Check script contains rpmlint -c <toml> <spec>.
        self.assertIn(
            f"rpmlint -c {tmp}/rpmlint.toml {spec}",
            script,
        )

    @patch("rift.mock.run_command")
    def test_rpmlint(self, mock_run_command):
        """Test Mock.rpmlint() installs, runs, cleans, and returns result."""
        spec_path = "/dev/package.spec"
        expected_script = rpmlint_chroot_script(spec_path)

        mock = Mock(config=self.config, arch="x86_64", proj_vers=1.0)

        mock_run_command.side_effect = [
            RunResult(0, None, None),  # init
            RunResult(0, None, None),  # install rpmlint
            RunResult(4, "rpmlint stdout", "rpmlint stderr"),  # chroot rpmlint
            RunResult(0, None, None),  # clean
        ]
        mock.init([])
        result = mock.rpmlint(spec_path)

        # Check return value
        self.assertEqual(result, RunResult(4, "rpmlint stdout", "rpmlint stderr"))
        self.assertEqual(mock_run_command.call_count, 4)

        # Check mock command calls
        base = [
            "mock",
            "--config-opts",
            "print_main_output=yes",
            f"--configdir={mock._tmpdir.path}",
        ]
        mock_run_command.assert_any_call(
            base
            + [
                "--no-clean",
                "--no-cleanup-after",
                "--quiet",
                "--pm-cmd",
                "install",
                "-y",
                "rpmlint",
                "kernel-devel",
            ],
            live_output=ANY,
            capture_output=True,
            merge_out_err=True,
            cwd="/",
        )
        mock_run_command.assert_any_call(
            base
            + [
                "--plugin-option=bind_mount:dirs=[('/dev', '/dev')]",
                "--quiet",
                "shell",
                "--",
                expected_script,
            ],
            capture_output=True,
            merge_out_err=False,
            cwd="/",
            env=None,
        )
        mock_run_command.assert_any_call(
            base + ["--quiet", "--clean"],
            live_output=ANY,
            capture_output=True,
            merge_out_err=True,
            cwd="/",
        )
        mock.clean()

    @patch("rift.mock.run_command")
    def test_rpmlint_install_failure_no_chroot_or_clean(self, mock_run_command):
        """Test Mock.rpmlint() install failure no chroot or clean."""
        mock = Mock(config=self.config, arch="x86_64", proj_vers=1.0)
        mock_run_command.side_effect = [
            RunResult(0, None, None),  # init
            RunResult(1, "install failed", None),  # install rpmlint/kernel-devel
        ]
        mock.init([])
        with self.assertRaisesRegex(RiftError, "install failed"):
            mock.rpmlint("/dev/package.spec")
        mock.clean()
        # Check mock called 2 commands: init and install rpmlint/kernel-devel.
        self.assertEqual(mock_run_command.call_count, 2)

    @patch("rift.mock.run_command")
    def test_chroot(self, mock_run_command):
        """Test Mock chroot() installs dnf, runs command, then cleans chroot"""
        mock_run_command.side_effect = [
            RunResult(0, None, None),  # init
            RunResult(0, None, None),  # install dnf
            RunResult(0, "dnf output", None),  # shell command
            RunResult(0, None, None),  # clean
        ]
        mock = Mock(config=self.config, arch="x86_64", proj_vers=1.0)
        result = mock.chroot([], "dnf -q list installed")

        self.assertEqual(result, RunResult(0, "dnf output", None))
        self.assertEqual(mock_run_command.call_count, 4)
        install_call = mock_run_command.call_args_list[1]
        self.assertEqual(
            install_call[0][0][4:],
            ["--no-clean", "--no-cleanup-after", "--quiet", "--install", "dnf"],
        )
        shell_call = mock_run_command.call_args_list[2]
        self.assertEqual(
            shell_call[0][0][4:],
            ["--enable-network", "shell", "--", "dnf -q list installed"],
        )
        self.assertEqual(
            shell_call[1],
            {
                "capture_output": False,
                "live_output": True,
                "manage_output": False,
                "cwd": "/",
            },
        )
        self.assertEqual(
            mock_run_command.call_args_list[3][0][0][4:], ["--quiet", "--clean"]
        )

    @patch("rift.mock.run_command")
    def test_chroot_interactive(self, mock_run_command):
        """Test Mock chroot() without command runs interactive shell"""
        mock_run_command.side_effect = [
            RunResult(0, None, None),  # init
            RunResult(0, None, None),  # install dnf
            RunResult(0, None, None),  # interactive shell
            RunResult(0, None, None),  # clean
        ]
        mock = Mock(config=self.config, arch="x86_64", proj_vers=1.0)
        mock.chroot([])

        shell_cmd = mock_run_command.call_args_list[2][0][0]
        self.assertEqual(shell_cmd[4:], ["--enable-network", "shell"])

    @patch("rift.mock.run_command")
    def test_chroot_binds_local_repos(self, mock_run_command):
        """Test Mock chroot() bind mounts local repositories in the chroot"""
        mock_run_command.side_effect = [
            RunResult(0, None, None),  # init
            RunResult(0, None, None),  # install dnf
            RunResult(0, None, None),  # shell command
            RunResult(0, None, None),  # clean
        ]
        mock = Mock(config=self.config, arch="x86_64", proj_vers=1.0)
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = os.path.join(tmp, "x86_64")
            os.mkdir(repo_dir)
            mock.chroot([ConsumableRepository(f"file://{repo_dir}")], "dnf list")

        shell_cmd = mock_run_command.call_args_list[2][0][0]
        bind_opt = "--plugin-option=bind_mount:dirs=" + str([(repo_dir, repo_dir)])
        self.assertEqual(
            shell_cmd[4:], ["--enable-network", bind_opt, "shell", "--", "dnf list"]
        )

    @patch("rift.mock.run_command")
    def test_chroot_clean_on_interrupt(self, mock_run_command):
        """Test Mock chroot() cleans chroot when command is interrupted"""
        mock_run_command.side_effect = [
            RunResult(0, None, None),  # init
            RunResult(0, None, None),  # install dnf
            KeyboardInterrupt,  # shell command interrupted
            RunResult(0, None, None),  # clean
        ]
        mock = Mock(config=self.config, arch="x86_64", proj_vers=1.0)
        with self.assertRaises(KeyboardInterrupt):
            mock.chroot([], "dnf -y install foo")

        self.assertEqual(mock_run_command.call_count, 4)
        self.assertEqual(
            mock_run_command.call_args_list[3][0][0][4:], ["--quiet", "--clean"]
        )
