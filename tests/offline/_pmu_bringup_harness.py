"""Shared rustc compile-and-run helper for offline pmu_bringup.rs tests."""

import fcntl
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
BRINGUP_RS = ROOT / "src/nvidia/kernel/pmu_bringup.rs"
HOST_RLIB_DIR = ROOT / "target/host-rlib"
BUILD_TIMEOUT = 180
RUN_TIMEOUT = 60
TERM_GRACE = 2.0


def _wait_leader_without_reap(pid: int, grace: float) -> None:
    """Wait up to ``grace`` seconds for ``pid`` to exit without reaping it."""
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        try:
            info = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        except ChildProcessError:
            return
        if info is not None:
            return
        time.sleep(0.05)


def _stop_group(proc: subprocess.Popen) -> None:
    """Terminate an isolated process group without signaling after PID reuse."""
    if proc.returncode is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    _wait_leader_without_reap(proc.pid, TERM_GRACE)
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    try:
        proc.wait(timeout=TERM_GRACE)
    except subprocess.TimeoutExpired:
        pass


def _cleanup_interrupted_build_dirs(cache_root: Path) -> None:
    """Remove leftover ``.build.*`` staging dirs when no active build holds ``.build.lock``."""
    lock_path = cache_root / ".build.lock"
    if not lock_path.exists():
        return
    try:
        fd = os.open(str(lock_path), os.O_RDWR)
    except OSError:
        return
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        for entry in cache_root.iterdir():
            if entry.name.startswith(".build.") and entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry, ignore_errors=True)
    finally:
        os.close(fd)


def _run_bounded(
    cmd: list[object],
    *,
    cwd: Path | None = None,
    timeout: float,
    capture_stdout: bool = False,
) -> subprocess.CompletedProcess:
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        stdout=subprocess.PIPE if capture_stdout else None,
        text=capture_stdout,
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _stop_group(proc)
        raise
    except BaseException:
        _stop_group(proc)
        raise
    finally:
        if proc.stdout is not None:
            proc.stdout.close()
    if proc.returncode != 0:
        raise subprocess.CalledProcessError(proc.returncode, cmd, output=stdout, stderr=stderr)
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


def compile_and_run(source: str, stem: str, *, test_args: tuple[str, ...] = ()) -> None:
    try:
        libs = _run_bounded(
            [sys.executable, "tools/ensure_host_rlibs.py"],
            cwd=ROOT,
            timeout=BUILD_TIMEOUT,
            capture_stdout=True,
        ).stdout.strip()
    except subprocess.TimeoutExpired:
        _cleanup_interrupted_build_dirs(HOST_RLIB_DIR)
        raise
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / f"{stem}.rs"
        path.write_text(source, encoding="utf-8")
        runner = path.with_suffix("")
        _run_bounded(
            [
                os.environ.get("RUSTC", "rustc"), "--edition=2024", "--test", "-Dwarnings",
                "-L", f"dependency={libs}", "--extern", f"nv_rs_abi={libs}/libnv_rs_abi.rlib",
                "--extern", f"nv_rs_core={libs}/libnv_rs_core.rlib", path, "-o", runner,
            ],
            cwd=ROOT,
            timeout=BUILD_TIMEOUT,
        )
        _run_bounded([runner, *test_args], timeout=RUN_TIMEOUT)
