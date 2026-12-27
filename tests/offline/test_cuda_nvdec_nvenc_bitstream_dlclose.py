#!/usr/bin/env python3
"""Offline unit tests for dlclose balance and device-name safety in cuda_nvdec_nvenc_bitstream_parity.c."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import tempfile
import unittest

REPO = pathlib.Path(__file__).resolve().parents[2]
TOOL_SRC = REPO / "tools" / "cuda_nvdec_nvenc_bitstream_parity.c"

STUB_C = r"""
#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef int CUresult;
typedef int CUdevice;
typedef void *CUcontext;

static int g_dlopen_calls = 0;
static int g_dlclose_calls = 0;
static int g_atexit_registered = 0;

static const char *scenario(void) {
    const char *s = getenv("SCENARIO");
    return s ? s : "ok";
}

static void report_counts(void) {
    const char *path = getenv("COUNTS_FILE");
    if (!path) return;
    FILE *f = fopen(path, "w");
    if (!f) return;
    fprintf(f, "{\"dlopen_calls\":%d,\"dlclose_calls\":%d}\n", g_dlopen_calls, g_dlclose_calls);
    fclose(f);
}

void *__real_dlopen(const char *filename, int flags);
int __real_dlclose(void *handle);
void *__real_dlsym(void *handle, const char *symbol);

void *__wrap_dlopen(const char *filename, int flags) {
    if (filename && (strstr(filename, "libcuda") || strstr(filename, "libnvidia-encode") || strstr(filename, "libnvcuvid"))) {
        g_dlopen_calls++;
        if (!g_atexit_registered) {
            g_atexit_registered = 1;
            atexit(report_counts);
        }
        return __real_dlopen(NULL, RTLD_NOW);
    }
    return __real_dlopen(filename, flags);
}

int __wrap_dlclose(void *handle) {
    g_dlclose_calls++;
    return __real_dlclose(handle);
}

void *__wrap_dlsym(void *handle, const char *symbol) {
    if (strcmp(scenario(), "missing_sym") == 0 && strcmp(symbol, "cuCtxCreate_v2") == 0) {
        return NULL;
    }
    if (strcmp(symbol, "NvEncodeAPICreateInstance") == 0 ||
        strncmp(symbol, "cuvid", 5) == 0) {
        return NULL;
    }
    return __real_dlsym(handle, symbol);
}

CUresult cuInit(unsigned int flags) { (void)flags; return 0; }
CUresult cuDeviceGet(CUdevice *d, int ord) { *d = ord; return 0; }
CUresult cuDeviceGetByPCIBusId(CUdevice *d, const char *id) { (void)id; *d = 0; return 0; }
CUresult cuDeviceGetPCIBusId(char *buf, int len, CUdevice d) {
    (void)d;
    snprintf(buf, (size_t)len, "0000:05:00.0");
    return 0;
}
CUresult cuDeviceGetName(char *buf, int len, CUdevice d) {
    (void)d;
    if (strcmp(scenario(), "name_fail") == 0) {
        memset(buf, 'X', (size_t)len);
        return 101;
    }
    if (strcmp(scenario(), "name_unterminated") == 0) {
        memset(buf, 'A', (size_t)len);
        return 0;
    }
    snprintf(buf, (size_t)len, "Test GPU");
    return 0;
}
CUresult cuCtxCreate_v2(CUcontext *ctx, unsigned int flags, CUdevice d) {
    (void)flags; (void)d;
    if (strcmp(scenario(), "ctx_fail") == 0) return 201;
    *ctx = (CUcontext)(uintptr_t)0x1234;
    return 0;
}
CUresult cuCtxDestroy_v2(CUcontext ctx) { (void)ctx; return 0; }
CUresult cuMemcpyDtoH_v2(void *dst, uint64_t src, size_t n) { (void)dst; (void)src; (void)n; return 0; }
"""


class CudaNvdecNvencBitstreamDlcloseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="media_dlclose_test_")
        tmp = pathlib.Path(cls._tmpdir.name)
        stub_c = tmp / "stub.c"
        stub_c.write_text(STUB_C, encoding="utf-8")
        cls.binary = tmp / "cuda_nvdec_nvenc_bitstream_parity"
        cmd = [
            "cc",
            "-O2",
            "-Wall",
            "-Wextra",
            "-Wshadow",
            "-Werror",
            "-rdynamic",
            "-Wl,--wrap=dlopen",
            "-Wl,--wrap=dlclose",
            "-Wl,--wrap=dlsym",
            str(TOOL_SRC),
            str(stub_c),
            "-ldl",
            "-o",
            str(cls.binary),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
        if proc.returncode != 0:
            raise AssertionError(
                f"compile failed ({proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
            )

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmpdir.cleanup()

    def _run_case(self, scenario: str) -> tuple[subprocess.CompletedProcess[str], dict, dict]:
        counts_path = pathlib.Path(self._tmpdir.name) / f"counts_{scenario}.json"
        if counts_path.exists():
            counts_path.unlink()
        env = os.environ.copy()
        env["SCENARIO"] = scenario
        env["COUNTS_FILE"] = str(counts_path)
        proc = subprocess.run(
            [str(self.binary)],
            capture_output=True,
            text=True,
            env=env,
            timeout=15,
            check=False,
        )
        payload = json.loads(proc.stdout.strip())
        counts = json.loads(counts_path.read_text(encoding="utf-8"))
        return proc, payload, counts

    def test_early_cuda_error_paths_close_libcuda(self) -> None:
        proc, payload, counts = self._run_case("missing_sym")
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(payload["error"], "missing_cuda_symbols")
        self.assertEqual(counts["dlopen_calls"], 1)
        self.assertEqual(counts["dlclose_calls"], 1)

        proc, payload, counts = self._run_case("ctx_fail")
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(payload["error"], "cuda_init")
        self.assertEqual(payload["cu_rc"], 201)
        self.assertEqual(counts["dlopen_calls"], 1)
        self.assertEqual(counts["dlclose_calls"], 1)

    def test_device_name_error_and_unterminated_buffer_handled_with_balanced_dlclose(self) -> None:
        proc, payload, counts = self._run_case("name_fail")
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(payload["device"], "")
        self.assertEqual(counts["dlopen_calls"], 3)
        self.assertEqual(counts["dlclose_calls"], 3)

        proc, payload, counts = self._run_case("name_unterminated")
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(payload["device"], "A" * 127)
        self.assertEqual(counts["dlopen_calls"], 3)
        self.assertEqual(counts["dlclose_calls"], 3)


if __name__ == "__main__":
    unittest.main()
