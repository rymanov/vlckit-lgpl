#!/bin/sh
# VLC_PATH is injected into the build PATH by buildMobileVLCKit.sh line 306,
# ahead of /usr/bin and /sbin -- so our sha512sum shim shadows Apple's /sbin one.
export VLC_PATH="$HOME/dev/vlckit-lgpl/shims"
cd "$HOME/dev/vlckit-lgpl/VLCKit" || exit 1
echo "=== BUILD START $(date -u +%Y-%m-%dT%H:%M:%SZ) ==="
echo "=== host: $(hostname)  xcode: $(xcodebuild -version | head -1) ==="
echo "=== VLC_PATH=$VLC_PATH ==="
echo "=== shim resolves to: $(PATH="$VLC_PATH:$PATH" command -v sha512sum) ==="
./buildMobileVLCKit.sh -x -v
rc=$?
echo "=== BUILD END rc=$rc $(date -u +%Y-%m-%dT%H:%M:%SZ) ==="
exit $rc
