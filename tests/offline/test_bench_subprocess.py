# SPDX-License-Identifier: MIT
"""Unit tests for tools/_bench_subprocess.py."""

import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import unittest

TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from _bench_subprocess import run_in_process_group  # noqa: E402


class BenchSubprocessTests(unittest.TestCase):
    def test_succeeds_on_zero_exit(self):
        run_in_process_group([sys.executable, "-c", "pass"], timeout=10)

    def test_raises_called_process_error_on_nonzero_exit(self):
        with self.assertRaises(subprocess.CalledProcessError) as ctx:
            run_in_process_group([sys.executable, "-c", "raise SystemExit(7)"], timeout=10)
        self.assertEqual(ctx.exception.returncode, 7)

    def test_kills_child_process_group_on_timeout(self):
        with tempfile.TemporaryDirectory(prefix="nvdriver-bench-subproc-") as tmp:
            pid_file = Path(tmp) / "child.pid"
            script = f"sleep 30 & echo $! > {shlex.quote(str(pid_file))}; wait"
            with self.assertRaises(subprocess.TimeoutExpired):
                run_in_process_group(["sh", "-c", script], timeout=0.5)
            self.assertTrue(pid_file.is_file(), "background child PID file was not written")
            child_pid = int(pid_file.read_text().strip())
            deadline = time.monotonic() + 2.0
            alive = True
            while time.monotonic() < deadline:
                try:
                    os.kill(child_pid, 0)
                except ProcessLookupError:
                    alive = False
                    break
                time.sleep(0.05)
            self.assertFalse(alive, f"background child {child_pid} survived process-group kill")


if __name__ == "__main__":
    unittest.main()
