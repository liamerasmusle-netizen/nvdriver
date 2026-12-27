#!/bin/sh
# Manage the space-free M= path the kernel's external-module build can accept
# for a kernel-open directory, and move build artifacts between the mirror and
# the real tree.
#
# The kernel Makefile rejects any M= value containing whitespace ("building
# multiple external modules is not supported" -- it counts words) and forbids
# '%' and ':' in it, then re-derives the physical path with $(realpath), which
# resolves symlinks:
#
#   - abs_output := $(realpath $(output)) goes into the unquoted -C of the
#     __sub-make recipe, so a symlinked M= leaks a spaced path back out;
#   - srcroot := $(realpath $(KBUILD_EXTMOD)) is prepended to every source
#     prerequisite of scripts/Makefile.build, and make splits prerequisites
#     on whitespace.
#
# A repository under a spaced directory therefore cannot be handed to kbuild
# directly. Workaround: mirror the kernel-open entries into a space-free
# directory and pass that as M=.
#
#   - Plain entries (files and object directories such as nvidia/ or common/)
#     become symlinks: compilation reads the real sources through them and the
#     .o/.cmd files written under them land back in the real tree.
#   - Directories that are themselves an M= target (the two bridges) must be
#     real directories inside the mirror, or realpath(M=) resolves the symlink
#     back to the spaced path. Their contents are symlinked; artifacts written
#     into them stay in the mirror, so `sync` copies them back afterwards and
#     `unsync` removes the copies after `make clean`, guided by a manifest.
#   - kernel-open/modeset_bridge/Kbuild probes $(src)/../../src/nvidia/src/profile
#     for compiled-in driver profiles. From the mirror that probe lands above
#     the M root, whose only entry is kernel-open, so the repo's src/ is linked
#     next to the mirrored kernel-open.
#
# `unsync` also sweeps the kernel's clean patterns through the symlinked
# object directories: kbuild's clean runs `find .` from the mirror root and
# plain find does not descend into symlinks, so without the sweep the .o/.cmd
# files written through nvidia/ and friends survive in the real tree.
#
# With a space-free input nothing is mirrored: mirror prints the path
# unchanged and sync/unsync are no-ops, so a plain checkout behaves exactly
# as before.
#
# Usage:
#   kbuild_m.sh mirror <kernel-open> [M=-target-dir-name...]
#   kbuild_m.sh sync   <mirror-dir> <real-dir>
#   kbuild_m.sh unsync <mirror-dir> <real-dir>
set -eu

mode=${1:-}
manifest=.kbuild-sync-manifest

case $mode in
mirror)
	src=$2
	shift 2
	case $src in
	*[[:space:]]*) spaced=1 ;;
	*) spaced=0 ;;
	esac
	if [ "$spaced" = 0 ]; then
		# The kernel's walls are on $(realpath M=), not on the M= string:
		# a space-free path that resolves through a symlink into a spaced
		# location would leak the spaces back into srcroot and the unquoted
		# -C. Mirror when either form has a space.
		resolved=$(realpath "$src" 2>/dev/null) || resolved=$src
		case $resolved in
		*[[:space:]]*) spaced=1 ;;
		esac
	fi
	if [ "$spaced" = 0 ]; then
		printf '%s\n' "$src"
		exit 0
	fi

	base=${TMPDIR:-/tmp}
	case $base in
	*[[:space:]]*) base=/tmp ;;
	esac

	# Stable per-checkout mirror location: the name must not change between
	# runs or kbuild's .cmd dependency state would be invalidated every build.
	uid=$(id -u 2>/dev/null || echo 0)
	sum=$(printf '%s' "$src" | cksum | tr -d ' ')
	dst="$base/nvdriver-kbuild-$uid-$sum/kernel-open"

	mkdir -p "$dst"

	# The repo's src/ next to the mirrored kernel-open (see the header): the
	# modeset_bridge profile probe walks out of the M root and must find it.
	# The link target may contain spaces -- only the wildcard pattern, built
	# from the space-free $(src), has to be space-free, and globbing and stat
	# follow the link.
	if [ -d "$src/../src" ]; then
		linked=$(realpath "$src/../src" 2>/dev/null) || linked="$src/../src"
		# Recreate only when the link is missing or points elsewhere: unlinking a
		# healthy link on every run churns it ~11x per build, and two parallel
		# mirror runs (make -j with two goals that expand NV_RS_KBUILD_M) would
		# both rm -f and race the second ln -s into EEXIST under set -e.
		if [ ! -L "$dst/../src" ] || [ "$(readlink "$dst/../src" 2>/dev/null)" != "$linked" ]; then
			rm -f "$dst/../src"
			ln -s "$linked" "$dst/../src"
		fi
	fi

	for entry in "$src"/* "$src"/.[!.]*; do
		[ -e "$entry" ] || [ -L "$entry" ] || continue
		name=${entry##*/}

		is_m_target=0
		for m in "$@"; do
			if [ "$name" = "$m" ]; then
				is_m_target=1
				break
			fi
		done

		if [ "$is_m_target" = 1 ]; then
			# A real directory in the mirror; replace a stale symlink
			# from an older layout of this script.
			if [ -L "$dst/$name" ] || [ -f "$dst/$name" ]; then
				rm -f "$dst/$name"
			fi
			mkdir -p "$dst/$name"
			for sub in "$entry"/* "$entry"/.[!.]*; do
				[ -e "$sub" ] || [ -L "$sub" ] || continue
				sname=${sub##*/}
				# Keep whatever is already there: healthy source
				# symlinks and artifacts of earlier builds alike.
				# Replace broken leftover links.
				if [ -e "$dst/$name/$sname" ]; then
					continue
				fi
				rm -f "$dst/$name/$sname"
				ln -s "$sub" "$dst/$name/$sname"
			done
			continue
		fi

		# -e follows the symlink: an existing valid entry (including a
		# healthy link) is kept; a broken leftover link is replaced.
		if [ -e "$dst/$name" ]; then
			continue
		fi
		rm -f "$dst/$name"
		ln -s "$entry" "$dst/$name"
	done

	printf '%s\n' "$dst"
	;;

sync)
	dst=$2
	real=$3
	if [ "$dst" = "$real" ]; then
		exit 0
	fi
	# Regular files in the mirror are build artifacts: sources are symlinks,
	# and find does not follow the symlinked object directories (their
	# artifacts already live in the real tree). cp --parents keeps any
	# subdirectory layout (.tmp_versions/ and the like).
	(cd "$dst" && find . -type f ! -name "$manifest" -exec cp -p --parents {} "$real/" \;)
	(cd "$dst" && find . -type f ! -name "$manifest" | sed 's|^\./||' >>"$dst/$manifest")
	sort -u -o "$dst/$manifest" "$dst/$manifest"
	;;

unsync)
	dst=$2
	real=$3
	if [ "$dst" = "$real" ]; then
		exit 0
	fi
	if [ -f "$dst/$manifest" ]; then
		while IFS= read -r f; do
			[ -n "$f" ] || continue
			rm -f "$real/$f"
			# Drop the parent directory only when the synced artifacts
			# were all it held (scoped, unlike a blanket empty-dir sweep).
			d=${f%/*}
			[ "$d" = "$f" ] && d=.
			rmdir "$real/$d" >/dev/null 2>&1 || :
		done <"$dst/$manifest"
		rm -f "$dst/$manifest"
	fi
	# Clean parity for the symlinked object directories: kbuild's clean sweeps
	# its own cwd (the mirror root) with `find .`, and plain find does not
	# descend into symlinked directories, so the .o/.cmd files written through
	# nvidia/, common/, nvidia-drm/, ... survive a clean of a spaced tree. Sweep
	# the same artifact patterns with find -L. The list is copied from the
	# kernel's clean rule on purpose: it must delete exactly what a space-free
	# `make clean` deletes, no more (the rule's `.tmp_*` branch only matches
	# build directories at the mirror root, real entries kbuild's own find
	# already removes). The repo src/ link sits next to the kernel-open root,
	# outside `.`, so the sweep never walks into the real source tree. Best
	# effort: a stale mirror with dangling links (a source removed or the repo
	# moved mid-life) makes find complain without proving the sweep wrong, and
	# kbuild's own find has already removed everything reachable -- at worst a
	# failed sweep leaves what an un-swept clean leaves today.
	(cd "$dst" && find -L . \
		\( -name '*.[aios]' -o -name '*.rsi' -o -name '*.ko' -o -name '.*.cmd' \
		-o -name '.depcheck.mk*' \
		-o -name '*.ko.*' -o -name '*.o.thinlto.bc' \
		-o -name '*.dtb' -o -name '*.dtbo' \
		-o -name '*.dtb.S' -o -name '*.dtbo.S' \
		-o -name '*.dt.yaml' -o -name 'dtbs-list' \
		-o -name '*.dwo' -o -name '*.lst' \
		-o -name '*.su' -o -name '*.mod' \
		-o -name '.*.d' -o -name '.*.tmp' -o -name '*.mod.c' -o -name '*.mod.S' \
		-o -name '*.lex.c' -o -name '*.tab.[ch]' \
		-o -name '*.asn1.[ch]' \
		-o -name '*.symtypes' -o -name 'modules.order' \
		-o -name '*.c.[012]*.*' \
		-o -name '*.ll' \
		-o -name '*.gcno' \
		-o -name '*.long-type-*.txt' \
		-o -name '*.header-check' \
		\) -type f -exec rm -f {} +) || :
	;;

*)
	echo "usage: kbuild_m.sh mirror <kernel-open> [M=-target-dir-name...]" >&2
	echo "       kbuild_m.sh sync|unsync <mirror-dir> <real-dir>" >&2
	exit 2
	;;
esac