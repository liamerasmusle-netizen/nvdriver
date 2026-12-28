# The EDU guest must obey the same target-kernel code generation contract.
# make splits MAKEFILE_LIST into words on plain spaces, so dir/lastword shred a
# -f path that contains spaces (build_guest_test.sh passes this file's absolute
# path); patsubst matches within each word and reassembles the remainder.
# The caller that knows the repository root (build_guest_test.sh) passes
# it as NV_RS_GUEST_ROOT: an exported MAKEFILES puts its files at the head
# of MAKEFILE_LIST, and the patsubst fallback below would keep their words
# in ROOT. filter-out drops the MAKEFILES entries (exact word matches) so
# the fallback stays right for a direct -f invocation too; a MAKEFILES path
# containing spaces splits into words that no longer match exactly -- there
# the explicit root is the answer. The inner patsubst maps the bare relative
# form ('make -f tools/vm/guest_rust.mk' from the repository root -- a
# filename with no preceding separator the %/ pattern cannot match) onto
# ".", so the include and the recipes resolve against the cwd.
override ROOT := $(if $(NV_RS_GUEST_ROOT),$(NV_RS_GUEST_ROOT),$(patsubst %/tools/vm/guest_rust.mk,%,$(patsubst tools/vm/guest_rust.mk,.,$(filter-out $(MAKEFILES),$(MAKEFILE_LIST)))))
# Space escaping for make's filename contexts (the include directive below):
# the same definition as in the top-level Makefile, repeated here because this
# file's own include line needs it before utils.mk loads (as in src/nvidia/Makefile).
nv_rs_make_space := $(empty) $(empty)
nv_rs_make_escape = $(subst $(nv_rs_make_space),\$(nv_rs_make_space),$(1))
ROOT_ESC := $(call nv_rs_make_escape,$(ROOT))
override OUT := $(ROOT)/target/vm-module
.DEFAULT_GOAL := flags
# EDU tests use the native product and the target kernel mitigation policy.
# The guest stack and register verifier only understands x86-64.
override NV_RS_ARCH := x86_64
override RUST_KERNEL_TARGET := x86_64-unknown-none
override VGX_BUILD :=
override VGX_KVM_BUILD :=
override VGX_DEVICE_VM_BUILD :=
$(foreach var,$(filter NV_RS_KERNEL_%,$(.VARIABLES)),$(eval override undefine $(var)))
# Reject standalone use before utils.mk evaluates any receipt-writing shell probes.
# Check both the inherited descriptor identity and its exclusive flock record.
ifeq ($(shell test /proc/self/fd/9 -ef "$(OUT)/.build.lock" && grep -Eq '^lock:[[:space:]]+[0-9]+: FLOCK[[:space:]]+ADVISORY[[:space:]]+WRITE[[:space:]]' /proc/self/fdinfo/9 && echo locked),)
$(error Run build_guest_test.sh to lock the output directory)
endif
# The guest must never write production receipts or accept a caller-supplied
# replacement for the kernel-derived flags.
override RUST_RECEIPT_DIR := $(OUT)/build-product
override RUST_BUILD_PRODUCT_RECEIPT := $(RUST_RECEIPT_DIR)/config.json
override RUST_CALL_PADDING_RECEIPT := $(RUST_RECEIPT_DIR)/call-padding.txt
override RUST_FLAGS_RECEIPT := $(RUST_RECEIPT_DIR)/rust-flags.txt
override RUST_BINUTILS_RECEIPT := $(RUST_RECEIPT_DIR)/binutils.txt
override undefine RUST_KERNEL_FLAGS
override undefine RUST_BUILD_PRODUCT_FLAGS
# Freeze the shell builder's exact environment values without expanding
# literal dollar characters as Make expressions. Command-line Make values
# are supported for locked local fixtures, while the builder uses environment
# assignments to preserve leading whitespace.
ifneq ($(origin KERNEL_OUTPUT),undefined)
override KERNEL_OUTPUT := $(value KERNEL_OUTPUT)
endif
ifneq ($(origin RUSTC),undefined)
override RUSTC := $(value RUSTC)
endif
include $(ROOT_ESC)/utils.mk
export RUSTC

# The sysroot flag (NV_RS_SYSROOT_FLAG in utils.mk; empty for the guest's
# x86-64 target) is appended after the filtering -- make's list functions
# would collapse the consecutive spaces a spaced path holds inside it.
override RUST_GUEST_FLAGS := $(filter-out --crate-type=lib --emit=obj,$(RUST_KERNEL_FLAGS)) $(NV_RS_SYSROOT_FLAG) \
    --cfg=nv_rs_edu_guest -C embed-bitcode=yes \
    -C llvm-args=--max-store-memcpy=4096 -C llvm-args=--max-store-memset=4096

# Only the shell builder owns the shared output directory and its lock.
# The prerequisite is escaped for make's filename context: a spaced checkout
# puts a space in the sysroot-ready path, and a prerequisite splits on plain
# whitespace (the recipe's own paths use the shell's quoting).
.PHONY: flags
flags: $(call nv_rs_make_escape,$(NV_RS_ARM_SYSROOT_READY))
	@test /proc/self/fd/9 -ef "$(OUT)/.build.lock" || { echo "Run build_guest_test.sh to lock the output directory" >&2; exit 1; }
	@printf '%s\n' $(call nv_rs_shell_quote,$(RUST_GUEST_FLAGS)) > "$(OUT)/rust-flags.txt"
	@printf '%s\n' "$$RUSTC" > "$(OUT)/rust-compiler.txt"
	@printf '%s\n' $(call nv_rs_shell_quote,$(RUSTC_BOOTSTRAP)) > "$(OUT)/rust-bootstrap.txt"
