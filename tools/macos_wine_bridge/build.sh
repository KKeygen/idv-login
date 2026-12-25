#!/bin/bash
# SPDX-License-Identifier: LGPL-2.1-or-later
set -euo pipefail
if [[ $# != 2 ]]; then
    echo 'Usage: build.sh /path/to/Wine\ Staging.app /path/to/build-directory' >&2
    exit 2
fi
script_dir="$(cd "$(dirname "$0")" && pwd)"
stock_app="$(cd "$1" && pwd)"
mkdir -p "$2"
work="$(cd "$2" && pwd)"
stock="$stock_app/Contents/Resources/wine/lib/wine/x86_64-unix"
version=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$stock_app/Contents/Info.plist")
[[ "$version" == 11.10 && -f "$stock/ntdll.so" && -f "$stock/win32u.so" ]] || {
    echo 'Use an unmodified Wine Staging 11.10 app.' >&2; exit 1;
}
source_dir="$work/wine-wine-11.10"
revision=2cac6ccf33c0807f374dc96f5a20e35a2da86157
staging_revision=f45e84d7a01a52d379e4003f03800c13875c69e9
if [[ ! -d "$source_dir" ]]; then
    mkdir "$source_dir"
    curl -fLsS --retry 2 "https://codeload.github.com/wine-mirror/wine/tar.gz/$revision" | tar -xz --strip-components=1 -C "$source_dir"
    printf '%s\n' "$revision" > "$source_dir/.bridge-source-revision"
fi
[[ -f "$source_dir/.bridge-source-revision" && "$(cat "$source_dir/.bridge-source-revision")" == "$revision" ]] || {
    echo 'Existing Wine source directory has unverified provenance.' >&2; exit 1;
}
staging_patch="$work/staging-winemac.patch"
if [[ ! -f "$staging_patch" ]]; then
    curl -fLsS --retry 2 "https://raw.githubusercontent.com/wine-staging/wine-staging/$staging_revision/patches/winemac.drv-no-flicker-patch/0001-winemac.drv-No-Flicker-patch.patch" -o "$staging_patch"
fi
[[ "$(shasum -a 256 "$staging_patch" | awk '{print $1}')" == 9c489b0863700a7f47d148ac632bf4255c7712419bba7292d6122857b51c7f6e ]]
apply_patch_once() {
    if patch -d "$source_dir" -p1 -R --dry-run -f < "$1" >/dev/null 2>&1; then
        return
    fi
    patch -d "$source_dir" -p1 --dry-run -f < "$1" >/dev/null
    patch -d "$source_dir" -p1 -f < "$1"
}
apply_patch_once "$staging_patch"
apply_patch_once "$script_dir/driver.patch"
apply_patch_once "$script_dir/appkit-update-cycle.patch"
export MACOSX_DEPLOYMENT_TARGET=15.0
export PATH="/opt/homebrew/opt/bison/bin:/opt/homebrew/opt/flex/bin:$PATH"
mkdir -p "$work/wine-build"
cd "$work/wine-build"
CC='clang -arch x86_64' CXX='clang++ -arch x86_64' OBJC='clang -arch x86_64' \
    "$source_dir/configure" --host=x86_64-apple-darwin --enable-archs=x86_64 \
    --without-x --without-alsa --without-pulse --without-cups --without-gphoto \
    --without-sane --without-udev --without-usb --without-gstreamer --without-vulkan \
    --without-wayland --without-freetype --without-gnutls --disable-tests
# Link the original Wine modules instead of building ntdll or win32u.
for module in ntdll win32u; do
    link="dlls/$module/$module.so"
    if [[ -L "$link" ]]; then
        [[ "$(readlink "$link")" == "$stock/$module.so" ]] || exit 1
    else
        [[ ! -e "$link" ]] || exit 1
        ln -s "$stock/$module.so" "$link"
    fi
done
make -B -j"${JOBS:-4}" -o dlls/ntdll/ntdll.so -o dlls/win32u/win32u.so dlls/winemac.drv/winemac.so
# Use the runtime's conventional relative dependency paths in the new driver.
install_name_tool -change ntdll.so @rpath/ntdll.so -change win32u.so @rpath/win32u.so dlls/winemac.drv/winemac.so
clang -arch x86_64 -mmacosx-version-min=15.0 -dynamiclib -std=c11 -D_DARWIN_C_SOURCE \
    -fvisibility=hidden -Wall -Wextra -O2 -Wl,-install_name,@rpath/winemetal.so \
    -o "$work/winemetal.so" "$script_dir/winemetal_bridge.c"
clang -arch x86_64 -mmacosx-version-min=15.0 -dynamiclib -std=c11 -D_DARWIN_C_SOURCE -DCALL_COUNT=146 \
    -fvisibility=hidden -Wall -Wextra -O2 -Wl,-install_name,@rpath/winemetal.so \
    -o "$work/winemetal-v0.81.so" "$script_dir/winemetal_bridge.c"
nm -gU dlls/winemac.drv/winemac.so | grep dxmt_macdrv_create_view
nm -gU dlls/winemac.drv/winemac.so | grep dxmt_macdrv_release_view
nm -gU "$work/winemetal.so" | grep __wine_unix_call_funcs
nm -gU "$work/winemetal.so" | grep __wine_unix_call_wow64_funcs
