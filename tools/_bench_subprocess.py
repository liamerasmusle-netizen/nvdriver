# SPDX-License-Identifier: MIT
"""Bounded subprocess helpers shared by host benchmark scripts."""

import os
import signal
import subprocess

GIT_TIMEOUT = 60
COMPILE_TIMEOUT = 120
CARGO_BUILD_TIMEOUT = 300
BENCH_TIMEOUT = 120
TOOL_TIMEOUT = 30


def run_in_process_group(cmd, *, timeout=COMPILE_TIMEOUT, cwd=None, stdout=None, stderr=None):
    """Run a subprocess in its own process group and kill the group on timeout."""
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        stdout=stdout,
        stderr=stderr,
        start_new_session=True,
    )
    try:
        proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.communicate()
        raise
    if proc.returncode != 0:
        raise subprocess.CalledProcessError(proc.returncode, cmd)
