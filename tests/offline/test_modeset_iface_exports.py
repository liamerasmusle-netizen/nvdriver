#!/usr/bin/env python3
"""Offline symbol-parity tests for modeset_iface_exports.c, modeset_ffi.rs, and src/nvidia/Makefile."""
from __future__ import annotations

from pathlib import Path
import re
import unittest

REPO_ROOT = Path(__file__).resolve().parents[2]
KERNEL_NVIDIA = REPO_ROOT / "kernel-open/nvidia"
MODESET_EXPORTS_C = KERNEL_NVIDIA / "modeset_iface_exports.c"
MODESET_FFI_RS = REPO_ROOT / "src/nvidia/kernel/modeset_ffi.rs"
NVIDIA_MAKEFILE = REPO_ROOT / "src/nvidia/Makefile"


class ModesetIfaceExportsParityTests(unittest.TestCase):
    def test_modeset_exports_match_rust_ffi_and_makefile(self) -> None:
        c_src = MODESET_EXPORTS_C.read_text(encoding="utf-8")
        rust_src = MODESET_FFI_RS.read_text(encoding="utf-8")
        mk_src = NVIDIA_MAKEFILE.read_text(encoding="utf-8")

        c_externs = set(re.findall(r"extern\s+[^(]+\b(nv_rs_\w+)\s*\(", c_src))
        c_exports = set(re.findall(r"EXPORT_SYMBOL(?:_GPL)?\(\s*(nv_rs_\w+)\s*\)", c_src))
        rust_fns = set(
            re.findall(
                r'pub\s+(?:unsafe\s+)?extern\s+"C"\s+fn\s+(nv_rs_\w+)\s*\(',
                rust_src,
            )
        )
        mk_u = {
            "nv_rs_" + name
            for name in re.findall(r"\b((?:modeset|nvkms|drm)_\w+)\b", mk_src)
        }

        self.assertGreaterEqual(len(c_externs), 150)
        self.assertEqual(
            c_externs - c_exports,
            set(),
            "C extern declarations in modeset_iface_exports.c missing EXPORT_SYMBOL",
        )
        self.assertEqual(
            c_externs - rust_fns,
            set(),
            "C extern declarations in modeset_iface_exports.c missing from modeset_ffi.rs",
        )
        self.assertEqual(
            c_externs - mk_u,
            set(),
            "C extern declarations in modeset_iface_exports.c missing from src/nvidia/Makefile -u list",
        )
        self.assertEqual(
            rust_fns - mk_u,
            set(),
            "Rust FFI symbols in modeset_ffi.rs missing from src/nvidia/Makefile -u list",
        )

        # Every Rust FFI function not exported to nvidia_rs_modeset.ko must still be referenced
        # internally by kernel-open/nvidia/*.c (e.g. pci_driver.c / gpu_owner.c lifecycle hooks).
        other_c_src = "\n".join(
            path.read_text(encoding="utf-8")
            for path in sorted(KERNEL_NVIDIA.glob("*.c"))
            if path != MODESET_EXPORTS_C
        )
        orphaned = sorted(
            sym for sym in (rust_fns - c_externs) if not re.search(rf"\b{re.escape(sym)}\b", other_c_src)
        )
        self.assertEqual(
            orphaned,
            [],
            f"modeset_ffi.rs symbols neither exported in modeset_iface_exports.c nor referenced in kernel-open/nvidia/*.c: {orphaned}",
        )


if __name__ == "__main__":
    unittest.main()
