#
# Copyright (C) 2026 CEA
#
from io import StringIO
from unittest.mock import patch

from rift import RiftError
from rift.config import _DEFAULT_VARIANT
from rift.test_results import TestCase, TestResults
from rift.threads import Job, RiftThread

from .test_utils import RiftTestCase


class JobTest(RiftTestCase):
    """Tests class for Job"""

    CASE = TestCase("build", "pkg", _DEFAULT_VARIANT, "x86_64", "rpm")

    def test_run(self):
        """Test Job run calls target with its arguments and returns its results"""
        results = TestResults()
        received = []

        def target(*args):
            received.append(args)
            return results

        job = Job("build-x86_64-main", target, ("a", "b"), self.CASE)
        self.assertIs(job.run(), results)
        self.assertEqual(received, [("a", "b")])

    @patch("sys.stderr", new_callable=StringIO)
    def test_run_crash(self, mock_stderr):
        """Test Job run reports target crash as failure of its case with traceback"""

        def target():
            raise RiftError("fail")

        results = Job("build-x86_64-main", target, (), self.CASE).run()
        self.assertFalse(results.global_result)
        self.assertEqual(len(results), 1)
        result = results.results[0]
        self.assertEqual(result.value, "Failure")
        self.assertIs(result.case, self.CASE)
        self.assertEqual(result.err, "fail")
        self.assertIn("rift.RiftError: fail", mock_stderr.getvalue())


class RiftThreadTest(RiftTestCase):
    """Tests class for RiftThread"""

    CASE = TestCase("build", "pkg", _DEFAULT_VARIANT, "x86_64", "rpm")

    def test_run_job(self):
        """Test RiftThread runs job, keeps its results and buffers its output"""
        results = TestResults()

        def target():
            print("target output")
            return results

        job = Job("build-x86_64-main", target, (), self.CASE)
        thread = RiftThread(job)
        self.assertEqual(thread.name, "build-x86_64-main")
        self.assertIs(thread.job, job)
        thread.start()
        thread.join()
        self.assertIs(thread.results, results)
        self.assertEqual(thread.output.getvalue(), "target output\n")

    def test_run_job_crash(self):
        """Test RiftThread buffers traceback of crashed job and its failure"""

        def target():
            raise RiftError("fail")

        thread = RiftThread(Job("build-x86_64-main", target, (), self.CASE))
        thread.start()
        thread.join()
        self.assertFalse(thread.results.global_result)
        self.assertIn("rift.RiftError: fail", thread.output.getvalue())
