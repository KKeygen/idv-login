#!/bin/bash
# SPDX-License-Identifier: LGPL-2.1-or-later
set -euo pipefail
if [[ $# != 4 ]]; then
    echo 'Usage: stage-runtime.sh WINE_ARCHIVE DXMT_ARCHIVE BUILD_DIRECTORY OUTPUT_WINE_APP' >&2
    exit 2
fi
wine_archive="$1"
script_dir="$(cd "$(dirname "$0")" && pwd)"
archive="$2"
work="$(cd "$3" && pwd)"
output="$4"
[[ "$output" == *.app && ! -e "$output" && ! -L "$output" ]] || {
    echo 'Choose a new output .app path.' >&2; exit 1;
}
[[ "$(shasum -a 256 "$wine_archive" | awk '{print $1}')" == 940bdd1a177872020be01c5c33917cb8eecc1cc3193ad554914fb6efd90d7889 ]]
case "$(shasum -a 256 "$archive" | awk '{print $1}')" in
    8f260e36b5739e68f3bad613381441385c4dc7b85b78ba8de653d5a6a264529d)
        dxmt_version=v0.80; bridge="$work/winemetal.so" ;;
    476e59eccd974c3dc74510ea8a9d8d923684414ff1a67c3c76d919cc05eccbe3)
        dxmt_version=v0.81; bridge="$work/winemetal-v0.81.so" ;;
    *) echo "Unknown DXMT archive hash" >&2; exit 1 ;;
esac
[[ -f "$work/wine-build/dlls/winemac.drv/winemac.so" && -f "$bridge" ]]
mkdir -p "$(dirname "$output")"
mkdir "$output"
tar -xJf "$wine_archive" --strip-components=1 -C "$output"
lib="$output/Contents/Resources/wine/lib/wine"
# Ensure the local libraries used for linking match the pinned distribution.
for module in ntdll win32u; do
    cmp "$work/wine-build/dlls/$module/$module.so" "$lib/x86_64-unix/$module.so"
done
# Wine Staging 11.10 has these architecture-specific directories. Use only the
# files enumerated by the pinned public DXMT release.
for arch in x86_64-windows i386-windows; do
    for dll in d3d10core.dll d3d11.dll dxgi.dll winemetal.dll; do
        tar -xOzf "$archive" "$dxmt_version/$arch/$dll" > "$lib/$arch/$dll"
    done
done
for dll in nvapi64.dll nvngx.dll; do
    tar -xOzf "$archive" "$dxmt_version/x86_64-windows/$dll" > "$lib/x86_64-windows/$dll"
done
tar -xOzf "$archive" "$dxmt_version/x86_64-unix/winemetal.so" > "$lib/x86_64-unix/winemetal-real.so"
install_name_tool -id @rpath/winemetal-real.so "$lib/x86_64-unix/winemetal-real.so"
install -m 755 "$work/wine-build/dlls/winemac.drv/winemac.so" "$lib/x86_64-unix/winemac.so"
install -m 755 "$bridge" "$lib/x86_64-unix/winemetal.so"
mkdir -p "$output/Contents/Resources/ThirdPartyNotices"
cp "$script_dir/README.md" "$script_dir/DXMT-LICENSE" "$script_dir/DXMT-0.81-LICENSE" "$output/Contents/Resources/ThirdPartyNotices/"
cp "$work/wine-wine-11.10/COPYING.LIB" "$output/Contents/Resources/ThirdPartyNotices/Wine-LGPL"
# The packager must sign and notarize the completed bundle with its own
# authorized identity if distributing a trusted app. No signing is attempted here.
echo "Staged runtime: $output"
