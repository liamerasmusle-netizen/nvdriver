#!/usr/bin/env python3
"""Offline unit tests for sync-symbol guard, memoryTypeCount bounds, and dlclose balance in desktop_gl_vk_probe.c."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import tempfile
import unittest

REPO = pathlib.Path(__file__).resolve().parents[2]
TOOL_SRC = REPO / "tools" / "ioctl_capture" / "desktop_gl_vk_probe.c"

STUB_C = r"""
#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int g_dlopen_calls = 0;
static int g_dlclose_calls = 0;
static int g_atexit_registered = 0;
static int g_sync_create_calls = 0;
static int g_alloc_mem_type = -1;

static const char *scenario(void) {
    const char *s = getenv("SCENARIO");
    return s ? s : "ok";
}

static void report_counts(void) {
    const char *path = getenv("COUNTS_FILE");
    if (!path) return;
    FILE *f = fopen(path, "w");
    if (!f) return;
    fprintf(
        f,
        "{\"dlopen_calls\":%d,\"dlclose_calls\":%d,\"sync_create_calls\":%d,\"alloc_mem_type\":%d}\n",
        g_dlopen_calls, g_dlclose_calls, g_sync_create_calls, g_alloc_mem_type
    );
    fclose(f);
}

void *__real_dlopen(const char *filename, int flags);
int __real_dlclose(void *handle);
void *__real_dlsym(void *handle, const char *symbol);

void *__wrap_dlopen(const char *filename, int flags) {
    if (filename && (strstr(filename, "libgbm") || strstr(filename, "libEGL") ||
                     strstr(filename, "libGLESv2") || strstr(filename, "libvulkan"))) {
        if (!g_atexit_registered) {
            g_atexit_registered = 1;
            atexit(report_counts);
        }
        if (strcmp(scenario(), "gbm_partial_dlopen") == 0 && strstr(filename, "libGLESv2")) {
            return NULL;
        }
        g_dlopen_calls++;
        return __real_dlopen(NULL, RTLD_NOW);
    }
    return __real_dlopen(filename, flags);
}

int __wrap_dlclose(void *handle) {
    g_dlclose_calls++;
    return __real_dlclose(handle);
}

/* EGL / GLES2 stubs */
static unsigned int fake_eglQueryDevicesEXT(int max_dev, void **devs, int *num) {
    if (!devs) { *num = 1; return 1; }
    if (max_dev >= 1) { devs[0] = (void *)0x101; *num = 1; return 1; }
    return 0;
}
static const char *fake_eglQueryDeviceStringEXT(void *dev, int name) { (void)dev; (void)name; return "/dev/dri/renderD128"; }
static int fake_eglDupNativeFenceFDANDROID(void *dpy, void *sync) { (void)dpy; (void)sync; return -1; }

void *eglGetProcAddress(const char *name) {
    if (strcmp(name, "eglQueryDevicesEXT") == 0) return (void *)(uintptr_t)fake_eglQueryDevicesEXT;
    if (strcmp(name, "eglQueryDeviceStringEXT") == 0) return (void *)(uintptr_t)fake_eglQueryDeviceStringEXT;
    if (strcmp(name, "eglDupNativeFenceFDANDROID") == 0) return (void *)(uintptr_t)fake_eglDupNativeFenceFDANDROID;
    return NULL;
}
void *eglGetPlatformDisplay(unsigned int plat, void *nat, const intptr_t *attr) { (void)plat; (void)nat; (void)attr; return (void *)0x201; }
unsigned int eglInitialize(void *dpy, int *maj, int *min) { (void)dpy; *maj = 1; *min = 5; return 1; }
unsigned int eglTerminate(void *dpy) { (void)dpy; return 1; }
const char *eglQueryString(void *dpy, int name) { (void)dpy; (void)name; return "MockVendor"; }
unsigned int eglBindAPI(unsigned int api) { (void)api; return 1; }
unsigned int eglChooseConfig(void *dpy, const int *attr, void **cfgs, int sz, int *n) { (void)dpy; (void)attr; (void)sz; cfgs[0] = (void *)0x301; *n = 1; return 1; }
void *eglCreatePbufferSurface(void *dpy, void *cfg, const int *attr) { (void)dpy; (void)cfg; (void)attr; return (void *)0x401; }
void *eglCreateContext(void *dpy, void *cfg, void *sh, const int *attr) { (void)dpy; (void)cfg; (void)sh; (void)attr; return (void *)0x501; }
unsigned int eglMakeCurrent(void *dpy, void *d, void *r, void *c) { (void)dpy; (void)d; (void)r; (void)c; return 1; }
unsigned int eglDestroyContext(void *dpy, void *c) { (void)dpy; (void)c; return 1; }
unsigned int eglDestroySurface(void *dpy, void *s) { (void)dpy; (void)s; return 1; }
void *eglCreateSync(void *dpy, unsigned int type, const intptr_t *attr) {
    (void)dpy; (void)type; (void)attr;
    g_sync_create_calls++;
    return (void *)0x601;
}
unsigned int eglDestroySync(void *dpy, void *s) { (void)dpy; (void)s; return 1; }

void glClearColor(float r, float g, float b, float a) { (void)r; (void)g; (void)b; (void)a; }
void glClear(unsigned int mask) { (void)mask; }
void glFinish(void) {}
void glReadPixels(int x, int y, int w, int h, unsigned int fmt, unsigned int type, void *data) {
    (void)x; (void)y; (void)fmt; (void)type;
    uint8_t *px = (uint8_t *)data;
    for (int i = 0; i < w * h; i++) {
        px[i * 4 + 0] = 64;
        px[i * 4 + 1] = 128;
        px[i * 4 + 2] = 191;
        px[i * 4 + 3] = 255;
    }
}
const unsigned char *glGetString(unsigned int name) {
    return (const unsigned char *)(name == 0x1F01u ? "Mock NVIDIA GPU" : "OpenGL ES 3.2");
}

/* Vulkan stubs */
typedef struct { uint32_t api, drv, vendor, device, type; char name[256]; uint8_t uuid[16]; uint8_t tail[1024]; } VkPropsBuf;
typedef struct { uint32_t flags, count, ts, w, h, d; } VkQFam;
typedef struct { uint32_t flags, heap; } VkMemType;
typedef struct { uint64_t size; uint32_t flags; } VkMemHeap;
typedef struct { uint32_t count; VkMemType types[32]; uint32_t heap_count; VkMemHeap heaps[16]; } VkMemProps;
typedef struct { uint64_t size, align; uint32_t bits; } VkMemReq;

int32_t vkCreateInstance(const void *ci, const void *alloc, void **inst) {
    (void)ci; (void)alloc;
    if (strcmp(scenario(), "vk_inst_fail") == 0) return -1;
    *inst = (void *)0x701;
    return 0;
}
void vkDestroyInstance(void *inst, const void *alloc) { (void)inst; (void)alloc; }
int32_t vkEnumeratePhysicalDevices(void *inst, uint32_t *count, void **devs) {
    (void)inst;
    if (!devs) { *count = 1; return 0; }
    devs[0] = (void *)0x702;
    *count = 1;
    return 0;
}
void vkGetPhysicalDeviceProperties(void *pd, VkPropsBuf *p) {
    (void)pd;
    memset(p, 0, sizeof(*p));
    p->vendor = 0x10de;
    snprintf(p->name, sizeof(p->name), "Mock NVIDIA Vulkan");
}
void vkGetPhysicalDeviceQueueFamilyProperties(void *pd, uint32_t *count, VkQFam *q) {
    (void)pd;
    if (!q) { *count = 1; return; }
    q[0].flags = 1;
    q[0].count = 1;
    *count = 1;
}
void vkGetPhysicalDeviceMemoryProperties(void *pd, VkMemProps *m) {
    (void)pd;
    memset(m, 0, sizeof(*m));
    if (strcmp(scenario(), "vk_oob_memtypes") == 0) {
        m->count = 64u;
        /* Sits immediately past types[31]; without the 32-entry cap, types[32].flags
         * reads heap_count and spuriously matches DEVICE_LOCAL_BIT when bits != 0. */
        m->heap_count = 0xFFFFFFFFu;
    }
}
int32_t vkCreateDevice(void *pd, const void *dci, const void *alloc, void **dev) {
    (void)pd; (void)dci; (void)alloc;
    *dev = (void *)0x703;
    return 0;
}
static void stub_vkDestroyDevice(void *d, const void *a) { (void)d; (void)a; }
static void stub_vkGetDeviceQueue(void *d, uint32_t f, uint32_t i, void **q) { (void)d; (void)f; (void)i; *q = (void *)0x704; }
static int32_t stub_vkCreateImage(void *d, const void *ci, const void *a, uint64_t *img) { (void)d; (void)ci; (void)a; *img = 1; return 0; }
static void stub_vkDestroyImage(void *d, uint64_t img, const void *a) { (void)d; (void)img; (void)a; }
static void stub_vkGetImageMemoryRequirements(void *d, uint64_t img, VkMemReq *r) {
    (void)d; (void)img;
    r->size = 4096;
    r->align = 4096;
    r->bits = 0xFFFFFFFFu;
}
typedef struct { uint32_t sType; const void *pNext; uint64_t allocationSize; uint32_t memoryTypeIndex; } VkMemAllocInfo;
static int32_t stub_vkAllocateMemory(void *d, const void *ai, const void *a, uint64_t *mem) {
    (void)d; (void)a; (void)mem;
    const VkMemAllocInfo *info = (const VkMemAllocInfo *)ai;
    g_alloc_mem_type = (int)info->memoryTypeIndex;
    return -1;
}
static void stub_noop(void) {}

void *vkGetDeviceProcAddr(void *dev, const char *name) {
    (void)dev;
    if (strcmp(name, "vkDestroyDevice") == 0) return (void *)(uintptr_t)stub_vkDestroyDevice;
    if (strcmp(name, "vkGetDeviceQueue") == 0) return (void *)(uintptr_t)stub_vkGetDeviceQueue;
    if (strcmp(name, "vkCreateImage") == 0) return (void *)(uintptr_t)stub_vkCreateImage;
    if (strcmp(name, "vkDestroyImage") == 0) return (void *)(uintptr_t)stub_vkDestroyImage;
    if (strcmp(name, "vkGetImageMemoryRequirements") == 0) return (void *)(uintptr_t)stub_vkGetImageMemoryRequirements;
    if (strcmp(name, "vkAllocateMemory") == 0) return (void *)(uintptr_t)stub_vkAllocateMemory;
    return (void *)(uintptr_t)stub_noop;
}

void *__wrap_dlsym(void *handle, const char *symbol) {
    if (strcmp(scenario(), "missing_egl_destroy_sync") == 0 && strcmp(symbol, "eglDestroySync") == 0) {
        return NULL;
    }
    return __real_dlsym(handle, symbol);
}
"""


class DesktopGlVkProbeSafetyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="gl_vk_probe_safety_")
        tmp = pathlib.Path(cls._tmpdir.name)
        stub_c = tmp / "stub.c"
        stub_c.write_text(STUB_C, encoding="utf-8")
        cls.binary = tmp / "desktop_gl_vk_probe"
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

    def _run(self, args: list[str], scenario: str) -> tuple[subprocess.CompletedProcess[str], dict]:
        counts_path = pathlib.Path(self._tmpdir.name) / f"counts_{scenario}.json"
        if counts_path.exists():
            counts_path.unlink()
        env = os.environ.copy()
        env["SCENARIO"] = scenario
        env["COUNTS_FILE"] = str(counts_path)
        proc = subprocess.run(
            [str(self.binary), *args],
            capture_output=True,
            text=True,
            env=env,
            timeout=15,
            check=False,
        )
        counts = json.loads(counts_path.read_text(encoding="utf-8"))
        return proc, counts

    def test_missing_egl_destroy_sync_skips_sync_without_crashing_and_closes_libs(self) -> None:
        proc, counts = self._run(["--egl-device", "--expect-renderer", "NVIDIA"], "missing_egl_destroy_sync")
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("gles_result=PASS", proc.stdout)
        self.assertEqual(counts["sync_create_calls"], 0)
        self.assertEqual(counts["dlopen_calls"], 2)
        self.assertEqual(counts["dlclose_calls"], 2)

    def test_gbm_partial_dlopen_closes_already_opened_libraries(self) -> None:
        proc, counts = self._run([], "gbm_partial_dlopen")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("gles_result=FAIL", proc.stdout)
        self.assertEqual(counts["dlopen_calls"], 2)
        self.assertEqual(counts["dlclose_calls"], 2)

    def test_vulkan_early_error_and_oob_memory_type_count_close_libvulkan(self) -> None:
        proc, counts = self._run(["--only-vk"], "vk_inst_fail")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("vk_result=FAIL", proc.stdout)
        self.assertEqual(counts["dlopen_calls"], 1)
        self.assertEqual(counts["dlclose_calls"], 1)

        proc, counts = self._run(["--only-vk"], "vk_oob_memtypes")
        self.assertEqual(proc.returncode, 1)
        # With types[0..31].flags == 0 and heap_count == 0xFFFFFFFFu at types[32],
        # find_memory_type must ignore types[>=32] and fall back to index 0 (not 32).
        self.assertEqual(counts["alloc_mem_type"], 0, msg=proc.stderr)
        self.assertEqual(counts["dlopen_calls"], 1)
        self.assertEqual(counts["dlclose_calls"], 1)


if __name__ == "__main__":
    unittest.main()
