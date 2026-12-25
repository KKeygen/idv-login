# Wine 11.10 / DXMT 0.80–0.81 macOS window bridge

This builds only the Wine macOS driver and a small DXMT Unix-call adapter, for x86-64 on macOS 15 or later. The original DXMT 0.80 or 0.81 Metal rendering backend and Windows DLLs are used from the matching upstream release. The two versions have 132 and 146 Unix-call entries respectively; the view functions are at the same indices in both. The adapter changes the two view lifecycle entries in both public Unix-call tables. The driver creates and releases a WineMetalView attached to the native Cocoa window; the view resizes with its parent. The existing Wine loader and all other renderer calls remain unchanged. Native windows are supported; child or cross-process HWNDs require separate compatibility work. The rendering behavior needs local game validation before the runtime can be recommended for distribution.

## Build

On a Mac with Xcode command-line tools, bison, flex, GNU make and the Wine build prerequisites available, supply an existing Wine Staging 11.10 app to link the two unmodified Wine Unix libraries. Use a dedicated ignored build directory. `build.sh` fetches the exact Wine source and the Wine Staging window-driver patch. It applies the AppKit UpdateCycle opt-out before NSApplication setup (see [SDL fix](https://github.com/libsdl-org/SDL/commit/6c2bedd5cb0194b0258d2ec13466fbc5f631ad8c)) and builds `winemac.so` using the existing ntdll and win32u libraries and independently compiles both `winemetal.so` (0.80) and `winemetal-v0.81.so` (0.81).

```sh
tools/macos_wine_bridge/build.sh '/Applications/Wine Staging.app' build/macos-wine-bridge
```

Download `wine-staging-11.10-macos-x64.tar.xz` and either `dxmt-v0.80-builtin.tar.gz` or `dxmt-v0.81.tar.gz` from the upstream release pages below. The staging script verifies both original archive hashes and checks that the Wine libraries used for linking match the official distribution. It extracts directly into a new runtime app, then installs the open-source compiled bridge and the original DXMT files. To embed this runtime in a parent application bundle, use the parent's `Contents/Helpers/Wine Staging DXMT.app` as the output path when staging. The parent app can be signed and notarized by its developer after assembly with the normal macOS tooling and an authorized Developer ID identity.

```sh
tools/macos_wine_bridge/stage-runtime.sh \
  build/macos-wine-bridge/wine-staging-11.10-macos-x64.tar.xz \
  build/macos-wine-bridge/dxmt-v0.80-builtin.tar.gz \
  build/macos-wine-bridge \
  'build/macos-wine-bridge/Wine Staging DXMT.app'
```

## Corresponding source and licenses

- Wine 11.10 ([LGPL-2.1-or-later](https://github.com/wine-mirror/wine/blob/2cac6ccf33c0807f374dc96f5a20e35a2da86157/COPYING.LIB)), [exact source](https://github.com/wine-mirror/wine/tree/2cac6ccf33c0807f374dc96f5a20e35a2da86157), [official macOS binary distribution](https://github.com/Gcenx/macOS_Wine_builds/releases/tag/11.10).
- [Wine Staging 11.10 patch set](https://github.com/wine-staging/wine-staging/tree/f45e84d7a01a52d379e4003f03800c13875c69e9), including the original `winemac.drv-no-flicker-patch` by Ken Thomases (LGPL-2.1-or-later).
- DXMT 0.80 ([MIT](DXMT-LICENSE)), [exact source tag](https://github.com/3Shain/dxmt/tree/v0.80), [official binary release](https://github.com/3Shain/dxmt/releases/tag/v0.80). Its original call-table declarations are in `src/winemetal/unix/winemetal_unix.c` and argument layouts in `src/winemetal/winemetal_thunks.h`.
- DXMT 0.81 ([LGPL-2.1-or-later](DXMT-0.81-LICENSE)), [exact source tag](https://github.com/3Shain/dxmt/tree/v0.81), [official binary release](https://github.com/3Shain/dxmt/releases/tag/v0.81).
- The Wine patch `driver.patch`, `appkit-update-cycle.patch`, candidate `driver-wine-12.0-rc3.patch` and `winemetal_bridge.c` are LGPL-2.1-or-later. The build and staging scripts provide the corresponding reproducible bridge sources. Source and license notices must accompany redistribution of the resulting Wine components.

## Wine 12 candidate

`driver-wine-12.0-rc3.patch` and `appkit-update-cycle.patch` apply to Wine commit [`c8cb7286`](https://github.com/wine-mirror/wine/tree/c8cb72863a2413b76c292ed9f2bd79cfcd1ecb32). It adapts the same view lifecycle interface to the newer native Cocoa types. This patch has been checked against the exact upstream source, but has not been compiled or rendered with a matching Wine 12 x86_64 runtime. Build the driver against that runtime's own ntdll and win32u, without mixing 11.10 and 12 binaries. The 11.10 staging script intentionally accepts only the official 11.10 archive. See the project [compatibility evaluation](../../docs/macOS-wine-compatibility.md).
