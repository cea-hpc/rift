#
# Copyright (C) 2024 CEA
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
Function to run a command with possibility to capture output while streaming
live output on stdout/stderr.
"""

import collections
import io
import selectors
import subprocess
import sys

RunResult = collections.namedtuple("RunResult", ["returncode", "out", "err"])


def _handle_process_output(process, capture_output, live_output, merge_out_err):
    """Handle process output until it is terminated."""

    buf_out = buf_err = None
    # Initialize string buffers to store process output in memory
    if capture_output:
        buf_out = io.StringIO()
        if merge_out_err:
            buf_err = buf_out
        else:
            buf_err = io.StringIO()

    # Process output lines handlers
    def handle_stdout_line(line):
        if capture_output:
            buf_out.write(line)
        if live_output:
            sys.stdout.write(line)

    def handle_stderr_line(line):
        if capture_output:
            buf_err.write(line)
        if live_output:
            sys.stderr.write(line)

    # Process output event handlers
    def handle_stdout_event(stream):
        handle_stdout_line(stream.readline())

    def handle_stderr_event(stream):
        handle_stderr_line(stream.readline())

    # Register callback for read events from subprocess stdout/stderr streams
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ, handle_stdout_event)
    selector.register(process.stderr, selectors.EVENT_READ, handle_stderr_event)

    # Loop until subprocess is terminated
    while process.poll() is None:
        # Wait for events and handle them with their registered callbacks
        events = selector.select()
        for key, _ in events:
            callback = key.data
            callback(key.fileobj)

    # Close selector
    selector.close()

    # The loop above stops processing output as soon as the process is
    # terminated. However, there may still be buffered output to flush.
    for line in process.stdout:
        handle_stdout_line(line)
    for line in process.stderr:
        handle_stderr_line(line)

    # Ensure process is terminated
    process.wait()

    return buf_out, buf_err


def run_command(
    cmd,
    live_output=True,
    capture_output=False,
    merge_out_err=False,
    manage_output=True,
    **kwargs,
):
    """
    Run a command and return a RunResult named tuple. When live_output is True,
    command stdout/stderr are redirected to current process stdout/stderr. When
    capture_output is True, command stdout/stderr are available in out/err
    attributes of RunResult namedtuple. When merge_out_err is True as well,
    command stderr is merged with stdout in out attribute of RunResult named
    tuple. In this case, err attribute is None.

    Initially based on:
    https://gist.github.com/nawatts/e2cdca610463200c12eac2a14efc0bfb
    """
    if not manage_output:
        channel = None
    elif capture_output or live_output:
        channel = subprocess.PIPE
    else:
        channel = subprocess.DEVNULL

    buf_out = buf_err = None

    # Launch the command
    # bufsize = 1 means output is line buffered
    # universal_newlines = True is required for line buffering
    with subprocess.Popen(
        cmd,
        bufsize=1,
        stdout=channel,
        stderr=channel,
        universal_newlines=True,
        **kwargs,
    ) as process:
        try:
            if manage_output and (capture_output or live_output):
                # Handle process output
                buf_out, buf_err = _handle_process_output(
                    process, capture_output, live_output, merge_out_err
                )
            else:
                process.wait()
        except KeyboardInterrupt:
            # The command also receives Ctrl-C. Wait for it to terminate, so
            # callers can safely clean up after it.
            #
            # Use communicate() rather than wait() because the command may still
            # write to its output pipes while terminating. With wait(), nobody
            # reads these pipes: once full, the command blocks on write and never
            # terminates. communicate() reads them until the command terminates, so
            # it never blocks on a full pipe.
            process.communicate()
            raise

    # If capture is disabled, just return the command result with the return
    # code and None values for output.
    if not capture_output or (buf_out is None and buf_err is None):
        return RunResult(process.wait(), None, None)

    # Get values for out/err buffers and close them
    out = buf_out.getvalue()
    buf_out.close()
    if merge_out_err:
        err = None
    else:
        err = buf_err.getvalue()
        buf_err.close()

    return RunResult(process.returncode, out, err)
