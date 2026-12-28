#
# Copyright (C) 2024 CEA
#

import os
import signal
import tempfile
import threading
from io import StringIO
from unittest.mock import patch

from rift.run import RunResult, run_command

from .test_utils import RiftTestCase


class RunTest(RiftTestCase):
    """
    Tests class for run_command
    """

    def test_run_command(self):
        """Test run_command() with basic successful command."""
        proc = run_command(["/bin/true"])
        self.assertIsInstance(proc, RunResult)
        self.assertEqual(proc.returncode, 0)
        self.assertIsNone(proc.out)
        self.assertIsNone(proc.err)

    def test_run_command_failed(self):
        """Test run_command() with basic failed command."""
        proc = run_command(["/bin/false"])
        self.assertEqual(proc.returncode, 1)
        self.assertIsNone(proc.out)
        self.assertIsNone(proc.err)

    @patch("sys.stdout", new_callable=StringIO)
    def test_run_command_capture_stdout(self, mock_stdout):
        """Test run_command() with captured standard output."""
        proc = run_command(["/bin/echo", "output_data"], capture_output=True)
        # Standard output must be available in out attribute of RunResult named
        # tuple.
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.out, "output_data\n")
        self.assertEqual(proc.err, "")
        # Standard output must also be streamed into current process stdout.
        self.assertEqual(mock_stdout.getvalue(), "output_data\n")

    @patch("sys.stdout", new_callable=StringIO)
    def test_run_command_stdout(self, mock_stdout):
        """Test run_command() with standard output."""
        proc = run_command(["/bin/echo", "output_data"])
        # Standard output must be available in out attribute of RunResult named
        # tuple.
        self.assertEqual(proc.returncode, 0)
        self.assertIsNone(proc.out)
        self.assertIsNone(proc.err)
        # Standard output must also be streamed into current process stdout.
        self.assertEqual(mock_stdout.getvalue(), "output_data\n")

    @patch("sys.stderr", new_callable=StringIO)
    def test_run_command_capture_stderr(self, mock_stderr):
        """Test run_command() with captured standard error."""
        proc = run_command("/bin/echo error_data 1>&2", capture_output=True, shell=True)
        # Standard err must be available in err attribute of RunResult named
        # tuple.
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.out, "")
        self.assertEqual(proc.err, "error_data\n")
        # Standard error must also be streamed into current process stderr.
        self.assertEqual(mock_stderr.getvalue(), "error_data\n")

    @patch("sys.stderr", new_callable=StringIO)
    def test_run_command_capture_stderr_merged(self, mock_stderr):
        """Test run_command() with merged error output capture."""
        proc = run_command(
            "/bin/echo error_data 1>&2",
            capture_output=True,
            merge_out_err=True,
            shell=True,
        )
        # With merged_capture, standard err must be available in out attribute
        # of RunResult named tuple, and err attribute must be None.
        self.assertEqual(proc.out, "error_data\n")
        self.assertIsNone(proc.err)
        # Standard error must also be streamed into current process stderr.
        self.assertEqual(mock_stderr.getvalue(), "error_data\n")

    @patch("sys.stderr", new_callable=StringIO)
    def test_run_command_capture_both_merged(self, mock_stderr):
        """Test run_command() with merged error and standard output capture."""
        proc = run_command(
            "/bin/echo error_data 1>&2 && /bin/echo output_data",
            capture_output=True,
            merge_out_err=True,
            shell=True,
        )
        # With merge_out_err, standard err must be available in out attribute
        # of RunResult named tuple, and err attribute must be None.
        self.assertEqual(proc.out, "error_data\noutput_data\n")
        self.assertIsNone(proc.err)
        # Standard error must also be streamed into current process stderr.
        self.assertEqual(mock_stderr.getvalue(), "error_data\n")

    @patch("sys.stderr", new_callable=StringIO)
    @patch("sys.stdout", new_callable=StringIO)
    def test_run_command_no_output(self, mock_stdout, mock_stderr):
        """Test run_command() without live output."""
        # With live_output disabled, standard output and standard error must not
        # be redirected in current process stdout.
        run_command(["/bin/echo", "output_data"], live_output=False)
        self.assertEqual(mock_stdout.getvalue(), "")
        self.assertEqual(mock_stderr.getvalue(), "")

    def test_run_command_dont_manage_output(self):
        """Test run_command() with manage_output disabled."""
        proc = run_command(["/bin/echo", "output_data"], manage_output=False)
        self.assertEqual(proc.returncode, 0)
        # Child stdout/stderr inherit OS fds 1 and 2; that is not the same as
        # Python's sys.stdout/sys.stderr, so stream content cannot be asserted
        # here.
        self.assertIsNone(proc.out)
        self.assertIsNone(proc.err)

    def _check_interrupt(self, script, **kwargs):
        """
        Interrupt run_command() while it runs the script, and check the script is
        terminated when the interrupt is propagated.
        """
        with tempfile.TemporaryDirectory() as tmp:
            marker = os.path.join(tmp, "terminated")
            # Interrupt only the current process, while the command is running.
            timer = threading.Timer(
                0.2,
                signal.pthread_kill,
                (threading.main_thread().ident, signal.SIGINT),
            )
            timer.start()
            with self.assertRaises(KeyboardInterrupt):
                run_command(
                    ["/bin/sh", "-c", f'{script}; touch "$0"', marker], **kwargs
                )
            self.assertTrue(os.path.exists(marker))

    def test_run_command_interrupt(self):
        """Test run_command() waits for interrupted command with managed output."""
        # Write more than a pipe can hold after the interrupt, to check the
        # command is not blocked by its output.
        self._check_interrupt(
            "sleep 1; head -c 200000 /dev/zero",
            live_output=False,
            capture_output=True,
        )

    def test_run_command_dont_manage_output_interrupt(self):
        """Test run_command() waits for interrupted command with unmanaged output."""
        self._check_interrupt("sleep 1", manage_output=False)
