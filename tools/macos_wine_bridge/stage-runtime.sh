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
[[ "$(shasum -a 256 "$archive" | awk '{print $1}')" == 8f260e36b5739e68f3bad613381441385c4dc7b85b78ba8de653d5a6a264529d ]]
[[ -f "$work/wine-build/dlls/winemac.drv/winemac.so" && -f "$work/winemetal.so" ]]
mkdir -p "$(dirname "$output")"
mkdir "$output"
tar -xJf "$wine_archive" --strip-components=1 -C "$output"
lib="$output/Contents/Resources/wine/lib/wine"
# Ensure the local libraries used for linking match the pinned distribution.
for module in ntdll win32u; do
    cmp "$work/wine-build/dlls/$module/$module.so" "$lib/x86_64-unix/$module.so"
done
# Wine Staging 11.10 has these architecture-specific directories. Use only the
# files enumerated by the pinned public DXMT 0.80 release.
for arch in x86_64-windows i386-windows; do
    for dll in d3d10core.dll d3d11.dll dxgi.dll winemetal.dll; do
        tar -xOzf "$archive" "v0.80/$arch/$dll" > "$lib/$arch/$dll"
    done
done
for dll in nvapi64.dll nvngx.dll; do
    tar -xOzf "$archive" "v0.80/x86_64-windows/$dll" > "$lib/x86_64-windows/$dll"
done
tar -xOzf "$archive" v0.80/x86_64-unix/winemetal.so > "$lib/x86_64-unix/winemetal-real.so"
install_name_tool -id @rpath/winemetal-real.so "$lib/x86_64-unix/winemetal-real.so"
install -m 755 "$work/wine-build/dlls/winemac.drv/winemac.so" "$lib/x86_64-unix/winemac.so"
install -m 755 "$work/winemetal.so" "$lib/x86_64-unix/winemetal.so"
mkdir -p "$output/Contents/Resources/ThirdPartyNotices"
cp "$script_dir/README.md" "$script_dir/DXMT-LICENSE" "$output/Contents/Resources/ThirdPartyNotices/"
# The packager must sign and notarize the completed bundle with its own
# authorized identity if distributing a trusted app. No signing is attempted here.
echo "Staged runtime: $output"
