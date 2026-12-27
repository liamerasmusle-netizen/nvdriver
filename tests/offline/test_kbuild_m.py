#!/usr/bin/env python3
"""Offline tests for tools/kbuild_m.sh (the space-free M= path mirror).

The kernel's external-module build rejects an M= value containing whitespace
and re-derives the physical path with $(realpath), which resolves symlinks;
kbuild_m.sh mirrors a spaced kernel-open directory into a space-free location
under $TMPDIR and moves artifacts between the mirror and the real tree. These
tests drive the script against fixture trees, with TMPDIR pointed at a test-
local directory so no mirror collides with a real build.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "tools" / "kbuild_m.sh"


class KbuildMTests(unittest.TestCase):
    def setUp(self) -> None:
        self.assertTrue(SCRIPT.is_file(), f"missing {SCRIPT}")
        self.tmp = Path(tempfile.mkdtemp(prefix="kbuild-m-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        # Every script call gets a test-local TMPDIR (and a PATH-independent
        # environment) so mirrors land where the test can clean them up.
        self.tmpdir = self.tmp / "tmpdir"
        self.tmpdir.mkdir()

    def run_script(self, *args: str, tmpdir: str | None = None) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["TMPDIR"] = tmpdir if tmpdir is not None else str(self.tmpdir)
        return subprocess.run(
            ["sh", str(SCRIPT), *args],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )

    def make_repo(self, base: Path, name: str) -> Path:
        """A fixture checkout: <base>/<name>/{src,kernel-open} with kernel-open
        holding one plain file, one plain object directory and the two M=
        target directories the Makefile names."""
        repo = base / name
        (repo / "src" / "nvidia" / "src").mkdir(parents=True)
        ko = repo / "kernel-open"
        (ko / "nvidia").mkdir(parents=True)
        (ko / "uvm_bridge").mkdir()
        (ko / "modeset_bridge").mkdir()
        (ko / "Kbuild").write_text("obj-m += nvidia/\n")
        (ko / "nvidia" / "pci_driver.c").write_text("/* source */\n")
        (ko / "uvm_bridge" / "Kbuild").write_text("# bridge\n")
        (ko / "modeset_bridge" / "Kbuild").write_text("# bridge\n")
        return repo

    def test_space_free_path_passes_through_untouched(self) -> None:
        repo = self.make_repo(self.tmp, "plain-repo")
        result = self.run_script("mirror", str(repo / "kernel-open"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), str(repo / "kernel-open"))
        # Nothing was mirrored: the mirror root is the real directory itself.
        self.assertTrue((repo / "kernel-open" / "nvidia").is_dir())
        self.assertFalse((repo / "kernel-open" / "nvidia").is_symlink())
        # sync/unsync with mirror == real are no-ops.
        for mode in ("sync", "unsync"):
            done = self.run_script(mode, str(repo / "kernel-open"), str(repo / "kernel-open"))
            self.assertEqual(done.returncode, 0, done.stderr)

    def test_spaced_path_mirrors_with_symlinks_and_real_bridge_dirs(self) -> None:
        repo = self.make_repo(self.tmp, "space repo")
        result = self.run_script(
            "mirror", str(repo / "kernel-open"), "uvm_bridge", "modeset_bridge"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        mirror = Path(result.stdout.strip())
        self.assertNotIn(" ", str(mirror))
        self.assertTrue(mirror.is_dir())
        self.addCleanup(shutil.rmtree, mirror.parent, ignore_errors=True)

        ko = repo / "kernel-open"
        # Plain entries are symlinks back into the real tree.
        self.assertTrue((mirror / "Kbuild").is_symlink())
        self.assertEqual((mirror / "Kbuild").read_text(), "obj-m += nvidia/\n")
        self.assertTrue((mirror / "nvidia").is_symlink())
        self.assertTrue((mirror / "nvidia" / "pci_driver.c").is_file())
        # The M= targets are real directories whose contents are symlinked,
        # because realpath(M=) would resolve a symlinked bridge back to the
        # spaced path.
        for bridge in ("uvm_bridge", "modeset_bridge"):
            self.assertTrue((mirror / bridge).is_dir())
            self.assertFalse((mirror / bridge).is_symlink())
            self.assertTrue((mirror / bridge / "Kbuild").is_symlink())
        # The repo's src/ is linked next to the mirror root: the modeset
        # bridge Kbuild probe walks out of the M root to find driver profiles.
        self.assertTrue((mirror.parent / "src").is_symlink())
        self.assertEqual(
            Path(os.readlink(mirror.parent / "src")).resolve(),
            (repo / "src").resolve(),
        )

    def test_mirror_is_stable_and_preserves_artifacts_and_replaces_broken_links(self) -> None:
        repo = self.make_repo(self.tmp, "space repo")
        first = self.run_script("mirror", str(repo / "kernel-open"), "uvm_bridge")
        self.assertEqual(first.returncode, 0, first.stderr)
        mirror = Path(first.stdout.strip())
        self.addCleanup(shutil.rmtree, mirror.parent, ignore_errors=True)

        # An artifact a build wrote into a bridge directory survives a re-run.
        artifact = mirror / "uvm_bridge" / "nvidia_rs_uvm_bridge.ko"
        artifact.write_bytes(b"\x7fELF fake")
        # A healthy link is kept as-is (not recreated), and a broken leftover
        # link for a current source entry is replaced with a healthy one.
        healthy = mirror / "nvidia"
        healthy_inode = healthy.stat().st_ino if not healthy.is_symlink() else os.lstat(healthy).st_ino
        (mirror / "Kbuild").unlink()
        (mirror / "Kbuild").symlink_to(repo / "kernel-open" / "does-not-exist")

        second = self.run_script("mirror", str(repo / "kernel-open"), "uvm_bridge")
        self.assertEqual(second.stdout.strip(), str(mirror))
        self.assertEqual(artifact.read_bytes(), b"\x7fELF fake")
        self.assertTrue((mirror / "Kbuild").is_symlink())
        self.assertTrue((mirror / "Kbuild").exists())
        self.assertEqual((mirror / "Kbuild").read_text(), "obj-m += nvidia/\n")
        self.assertEqual(
            os.lstat(mirror / "nvidia").st_ino if (mirror / "nvidia").is_symlink() else healthy.stat().st_ino,
            healthy_inode,
        )
        self.assertTrue((mirror / "nvidia" / "pci_driver.c").is_file())

    def test_space_free_symlink_into_spaced_tree_still_mirrors(self) -> None:
        repo = self.make_repo(self.tmp, "space repo")
        link = self.tmp / "plain-link"
        link.symlink_to(repo / "kernel-open", target_is_directory=True)
        result = self.run_script("mirror", str(link), "uvm_bridge")
        self.assertEqual(result.returncode, 0, result.stderr)
        mirror = Path(result.stdout.strip())
        self.addCleanup(shutil.rmtree, mirror.parent, ignore_errors=True)
        # The M= string had no space, but $(realpath M=) does: the kernel
        # walls are on the resolved path, so this must mirror too.
        self.assertNotIn(" ", str(mirror))
        self.assertTrue((mirror / "uvm_bridge").is_dir())

    def test_spaced_tmpdir_falls_back_to_plain_tmp(self) -> None:
        repo = self.make_repo(self.tmp, "space repo")
        spaced_tmp = self.tmp / "spaced tmp"
        spaced_tmp.mkdir()
        result = self.run_script("mirror", str(repo / "kernel-open"), tmpdir=str(spaced_tmp))
        self.assertEqual(result.returncode, 0, result.stderr)
        mirror = Path(result.stdout.strip())
        self.assertNotIn(" ", str(mirror))
        self.assertEqual(mirror.parent.parent, Path("/tmp"))
        shutil.rmtree(mirror.parent, ignore_errors=True)

    def test_tmpdir_symlink_into_spaced_dir_falls_back_to_plain_tmp(self) -> None:
        # A space-free TMPDIR that resolves through a symlink into a spaced
        # directory would still put the mirror on a spaced path.
        repo = self.make_repo(self.tmp, "space repo")
        spaced_tmp = self.tmp / "spaced tmp"
        spaced_tmp.mkdir()
        link_tmp = self.tmp / "link-tmp"
        link_tmp.symlink_to(spaced_tmp, target_is_directory=True)
        result = self.run_script("mirror", str(repo / "kernel-open"), tmpdir=str(link_tmp))
        self.assertEqual(result.returncode, 0, result.stderr)
        mirror = Path(result.stdout.strip())
        self.assertNotIn(" ", str(mirror))
        self.assertEqual(mirror.parent.parent, Path("/tmp"))
        shutil.rmtree(mirror.parent, ignore_errors=True)

    def test_sync_copies_artifacts_and_unsync_removes_them(self) -> None:
        repo = self.make_repo(self.tmp, "space repo")
        result = self.run_script("mirror", str(repo / "kernel-open"), "uvm_bridge")
        self.assertEqual(result.returncode, 0, result.stderr)
        mirror = Path(result.stdout.strip())
        real = repo / "kernel-open"
        self.addCleanup(shutil.rmtree, mirror.parent, ignore_errors=True)

        (mirror / "uvm_bridge" / "Module.symvers").write_text("0x1\tsym\tEXPORT\t\n")
        (mirror / "uvm_bridge" / "nvidia_rs_uvm_bridge.mod.c").write_text("// gen\n")

        synced = self.run_script("sync", str(mirror), str(real))
        self.assertEqual(synced.returncode, 0, synced.stderr)
        self.assertTrue((real / "uvm_bridge" / "Module.symvers").is_file())
        self.assertTrue((real / "uvm_bridge" / "nvidia_rs_uvm_bridge.mod.c").is_file())
        # The manifest lives in the real tree, beside the copies it describes.
        self.assertTrue((real / ".kbuild-sync-manifest").is_file())
        # Sources are symlinks in the mirror, so a plain find never copies
        # them back: the real tree gained exactly the two artifacts and the
        # bridge Kbuild is still the original file, byte for byte.
        self.assertEqual(
            sorted(p.name for p in (real / "uvm_bridge").iterdir()),
            ["Kbuild", "Module.symvers", "nvidia_rs_uvm_bridge.mod.c"],
        )
        self.assertEqual((real / "uvm_bridge" / "Kbuild").read_text(), "# bridge\n")

        unsynced = self.run_script("unsync", str(mirror), str(real))
        self.assertEqual(unsynced.returncode, 0, unsynced.stderr)
        self.assertFalse((real / "uvm_bridge" / "Module.symvers").exists())
        self.assertFalse((real / "uvm_bridge" / "nvidia_rs_uvm_bridge.mod.c").exists())
        self.assertFalse((real / ".kbuild-sync-manifest").exists())
        self.assertFalse((mirror / ".kbuild-sync-manifest").exists())
        # The real sources are untouched.
        self.assertTrue((real / "uvm_bridge" / "Kbuild").is_file())

    def test_unsync_cleans_without_the_mirror(self):
        # The ledger lives in the real tree, so cleanup still works when the
        # temporary mirror is gone (a wiped $TMPDIR must not strand artifacts
        # in the checkout).
        repo = self.make_repo(self.tmp, "space repo")
        result = self.run_script("mirror", str(repo / "kernel-open"), "uvm_bridge")
        self.assertEqual(result.returncode, 0, result.stderr)
        mirror = Path(result.stdout.strip())
        real = repo / "kernel-open"

        (mirror / "uvm_bridge" / "Module.symvers").write_text("0x1\tsym\tEXPORT\t\n")
        synced = self.run_script("sync", str(mirror), str(real))
        self.assertEqual(synced.returncode, 0, synced.stderr)
        self.assertTrue((real / "uvm_bridge" / "Module.symvers").is_file())

        shutil.rmtree(mirror)
        unsynced = self.run_script("unsync", str(mirror), str(real))
        self.assertEqual(unsynced.returncode, 0, unsynced.stderr)
        self.assertFalse((real / "uvm_bridge" / "Module.symvers").exists())
        self.assertFalse((real / ".kbuild-sync-manifest").exists())

    def test_sync_fails_when_an_artifact_copy_fails(self):
        # find -exec does not propagate a failed cp; sync must fail on the
        # incomplete publication and must not record the manifest.
        repo = self.make_repo(self.tmp, "space repo")
        result = self.run_script("mirror", str(repo / "kernel-open"), "uvm_bridge")
        self.assertEqual(result.returncode, 0, result.stderr)
        mirror = Path(result.stdout.strip())
        real = repo / "kernel-open"
        self.addCleanup(shutil.rmtree, mirror.parent, ignore_errors=True)

        (mirror / "uvm_bridge" / "Module.symvers").write_text("0x1\tsym\tEXPORT\t\n")
        bridge = real / "uvm_bridge"
        bridge.chmod(0o555)
        try:
            synced = self.run_script("sync", str(mirror), str(real))
        finally:
            bridge.chmod(0o755)
        self.assertNotEqual(synced.returncode, 0)
        self.assertFalse((real / ".kbuild-sync-manifest").exists())
        self.assertFalse((real / "uvm_bridge" / "Module.symvers").exists())

    def test_mirror_refuses_a_group_or_other_writable_directory(self):
        # The mirror name is predictable, so a foreign account could pre-create
        # it; an existing directory that is group/other writable (or not the
        # builder's) must stop the build instead of feeding kbuild planted
        # rules.
        repo = self.make_repo(self.tmp, "space repo")
        first = self.run_script("mirror", str(repo / "kernel-open"), "uvm_bridge")
        self.assertEqual(first.returncode, 0, first.stderr)
        mirror = Path(first.stdout.strip())
        self.addCleanup(shutil.rmtree, mirror.parent, ignore_errors=True)

        mirror.parent.chmod(0o775)
        second = self.run_script("mirror", str(repo / "kernel-open"), "uvm_bridge")
        self.assertNotEqual(second.returncode, 0)
        self.assertIn("not owned by uid", second.stderr)

        mirror.parent.chmod(0o755)
        mirror.chmod(0o777)
        third = self.run_script("mirror", str(repo / "kernel-open"), "uvm_bridge")
        self.assertNotEqual(third.returncode, 0)
        self.assertIn("not owned by uid", third.stderr)

    def test_unsync_sweeps_clean_patterns_through_symlinked_dirs(self) -> None:
        repo = self.make_repo(self.tmp, "space repo")
        result = self.run_script("mirror", str(repo / "kernel-open"), "uvm_bridge")
        self.assertEqual(result.returncode, 0, result.stderr)
        mirror = Path(result.stdout.strip())
        real = repo / "kernel-open"
        self.addCleanup(shutil.rmtree, mirror.parent, ignore_errors=True)

        # Artifacts a build wrote into the real tree through the symlinked
        # object directories: kbuild's own clean runs `find .` from the mirror
        # and does not descend into symlinks, so unsync must sweep them.
        nvidia = real / "nvidia"
        for name in ("nvidia_rs.o", "nvidia_rs.mod.S", "nvidia_rs.ko", ".nvidia_rs.o.cmd"):
            (nvidia / name).write_text("artifact\n")
        (nvidia / "pci_driver.c").write_text("/* source, must survive */\n")

        unsynced = self.run_script("unsync", str(mirror), str(real))
        self.assertEqual(unsynced.returncode, 0, unsynced.stderr)
        for name in ("nvidia_rs.o", "nvidia_rs.mod.S", "nvidia_rs.ko", ".nvidia_rs.o.cmd"):
            self.assertFalse((nvidia / name).exists(), f"{name} survived the sweep")
        self.assertTrue((nvidia / "pci_driver.c").is_file())

    def test_usage_error_exits_2(self) -> None:
        result = self.run_script()
        self.assertEqual(result.returncode, 2)
        self.assertIn("usage", result.stderr)


if __name__ == "__main__":
    unittest.main()