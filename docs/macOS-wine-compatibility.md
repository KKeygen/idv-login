# macOS Wine 兼容性评估

## 建议配方

优先评估 [MetalSharp Wine 17.0 ARM64/FEX](https://github.com/metalsharp/MetalSharp-Wine/releases/tag/v17.0) 的完整签名、公证发行包，使用默认 Mullion Metal 后端。macOS 27 及 AMD64 游戏可以通过 ARM64EC 运行；同一个包也提供 Apple D3DMetal（GPTK 4 beta 4），可以在实测中比较两个渲染后端。现有独立 Wine Staging 11.10 + DXMT 0.81 + AppKit 高频鼠标事件改动保留作为已构建的对照候选，0.80 配方可回退。Wine 12.0-rc3 + DXMT 0.81 的独立适配仍需匹配的完整 x86_64 Wine 运行时。

| Wine | 图形后端 | 评价 |
|---|---|---|
| MetalSharp 17.0（ARM64 / FEX） | Mullion / D3DMetal | 上游完整签名、公证包，包含 Wine 12.0-rc1 的直接鼠标输入改造。优先进行游戏实测。 |
| MetalSharp 17.0（x86_64 / Rosetta） | Mullion / D3DMetal | 同一发行版本保留原 x64 执行架构，显式选择图形后端。 |
| Staging 11.10 | 0.80 | 原有基准已使用。独立桥接已编译、打包及装载验证，游戏渲染尚待实测。 |
| Staging 11.10 | 0.81 | 官方 renderer 直接复用，附加 AppKit 高频事件补丁的独立运行时已编译、打包和装载验证。作为独立对照候选。 |
| 11.21 / 11.23 | 0.80 / 0.81 | 维护者提供预编译 x64 发行，但仍需适配较新的窗口 ABI，也尚未包含 11 月 30 日的两项鼠标改动。没有足够收益优先替换基准。 |
| 12.0-rc3 | 0.80 | 待匹配的 Wine 12 x64 运行时，先固定 renderer 验证鼠标输入的变化。适配源码补丁已完成应用检查，无对应二进制产物。 |
| 12.0-rc3 | 0.81 | 最新渲染器及 Wine 直接输入改动结合，附加 AppKit opt-out；适配源码已检查，待匹配完整 Wine 12 运行时。 |
| ARM64 Wine + DXMT 0.81 + x64 模拟器 | 0.81 | DXMT 已支持 ARM64，但现有游戏为 x64 PE，需另外评估 FEX、运行时的最低系统限制及游戏兼容性。 |

WineHQ macOS 预编译发行仓库目前最新为 [11.23](https://github.com/Gcenx/macOS_Wine_builds/releases/tag/11.23)，上游 Wine 开发版已有 [12.0-rc3](https://www.winehq.org/news/2026121801)。MetalSharp 提供基于 Wine 12.0-rc1 的 ARM64 与 x86_64 完整发行包。另有 [wine-macos-arm64 12.0-rc3](https://github.com/iagodpassos/wine-macos-arm64/releases/tag/v12.0-rc3) 的签名、公证发行，其默认渲染为 wined3d/OpenGL，若用于 Metal 游戏还需另行适配。

DXMT [0.81 官方发布说明](https://github.com/3Shain/dxmt/releases/tag/v0.81) 包括 ARM64、Keyed Mutex、Shader Model 5、深度缓冲和内存方面的改进，同时修复 macOS 27 HUD 版本显示。0.81 没有附带 D3D12 的正式 Windows DLL，也没有列出鼠标输入修复。两个 x64 版本实际发布的 Metal 后端最低系统均为 macOS 15。

## 已签名的 Metal 运行时

NeoX 本地 C reference 与现有 AMD64 引擎 DLL 的静态检查显示 D3D11、DXGI、D3DCompile、D3DReflect，以及顶点、像素、计算、几何和曲面细分的 Shader Model 5.0 profile；另有 SM4.0 顶点和像素 profile。无需因引擎需求选择 D3D12。Mullion 和 D3DMetal 均可作为 D3D11 到 Metal 的候选。

MetalSharp 17.0 ARM64 使用 FEX 和 ARM64EC/ARM64X，并在签名包中提供默认 Mullion、可选 D3DMetal。该版本的 Wine 基于 12.0-rc1，该版已经纳入直接鼠标事件传递与 GCMouse；MetalSharp 还增加了输入及帧节奏改进。其统一帧节奏优化不覆盖 D3DMetal。ARM64 loader 的 SDK 链接版本较旧，具备避开 macOS 26 SDK 默认 AppKit 事件同步的可能，具体二进制及实测仍需核验。上游预构建包可保持原签名，不修改其中的驱动、桥接库或 Apple 组件。

上游组件独立许可见 [LICENSES](https://github.com/metalsharp/MetalSharp-Wine/blob/v17.0/docs/LICENSES.md) 和 [PROVENANCE](https://github.com/metalsharp/MetalSharp-Wine/blob/v17.0/docs/PROVENANCE.md)。MetalSharp 自有材料为 AGPL-3.0，Wine 与 Mullion 为 LGPL。D3DMetal 按 Apple 独立许可分发，包含非商业再分发、完整框架、Apple 硬件及保持签名和通知的条件。当前 PR 识别用户安装的签名运行时；发行物的完整许可和签名检查仍需完成。

## 独立适配层

[DXMT #170](https://github.com/3Shain/dxmt/issues/170) 指出旧版依赖 Wine 8.16-era 内部窗口结构的布局和符号可见性。新版 Wine 使用不同的 `macdrv_win_data`。两个 DXMT 版本仍使用旧接口。

| DXMT | Unix table 原始条目数 | 创建 / 释放 Metal view |
|---|---:|---|
| 0.80 | 132 | 72 / 73 |
| 0.81 | 146 | 72 / 73 |

独立的 `winemetal.so` 分别转发对应版本官方 backend 的调用表，只有 72、73 转到适配后的 Wine 驱动。创建函数直接由 HWND、调用方的 MTLDevice 获取 Wine 原生 `WineMetalView`，释放沿用对应的 Wine 生命周期。这样避免假造旧的内部结构、全局导出 Wine 符号或修改 ntdll 的动态装载逻辑。两种 wrapper 已成功装载各自的原版 backend，Native 和 WoW64 表对照都仅有 72、73 改变，驱动函数也可装载。原版 Windows DLL 随相应 DXMT 版本成组安装。

Wine 12.0-rc3 改为明确的 `WineWindow`、`WineMetalView`、`CAMetalLayer` 类型，提供 native Metal swapchain 及跨进程接口。DXMT 自身持有 MTLDevice，所以候选继续采用同一 narrow ABI，请求已匹配的 Wine 12 driver 处理实际 Cocoa 类型。不要直接复用 11.10 的 `winemac.so`。上游 [DXMT PR166](https://github.com/3Shain/dxmt/pull/166) 已关闭并等待 Wine 新的跨进程 OpenGL/Vulkan Unix-call 抽象。另有较新驱动的 GDI flush 隐藏 DXMT client view 的报告。独立 view 不复用该 client view，仍需实测前后景、菜单、窗口尺寸和全屏切换。

## 鼠标输入

macOS 26 SDK 对 AppKit 应用启用了新的与显示同步的事件循环，常规鼠标移动的交付频率可能因此降至显示刷新率。SDL [6c2bedd](https://github.com/libsdl-org/SDL/commit/6c2bedd5cb0194b0258d2ec13466fbc5f631ad8c) 已通过在 NSApplication 创建之前注册 `NSApplicationUpdateCycleEnabled=NO` 恢复高频鼠标事件；Moonlight [f018a71](https://github.com/moonlight-stream/moonlight-qt/commit/f018a71a8a2a63377acde15366625e8effeae05b) 也使用同一个设置解决鼠标轮询频率降低。Wine 11.10 预编译 x64 loader 使用 macOS 26.5 SDK，Wine 的 `run_cocoa_app` 在 `WineApplication.sharedApplication` 前具有相同的设置时机。

`appkit-update-cycle.patch` 在这一处注册进程内默认值，不改变系统全局默认值或用户 Wine prefix。11.10 与 12.0-rc3 的实际 `cocoa_main.m` 均通过补丁应用检查；11.10 的更新 driver 已编译、嵌入 0.81 候选并成功装载，原有渲染器调用表保持匹配。这个改动针对普通坐标事件交付频率，适合先验证。本地实际游戏响应仍需测试。

CrossOver 26.3 基于 Wine 11.0，26.1 的 Unity 鼠标修复主要对应 `EnableMouseInPointer` 的点击/拖动缺失 [Wine #53847](https://list.winehq.org/hyperkitty/list/wine-bugs%40list.winehq.org/thread/MZV3GRKFSCHMZ76FTL6IQRZG5W37UAVH/)；其 [版本日志](https://www.codeweavers.com/crossover/changelog) 未显示解决频繁转向的 AppKit 事件循环。可用 Wine 分支不受现有配方版本限制，但必须核验实际针对的输入路径。

Wine 11.10 的 `NSEvent` 移动经 `WineEventQueue` 合并再送往 Win32；频繁回中还存在 warp 时间戳过滤和待处理移动丢弃。Wine 12 首次包含 [直接投递](https://github.com/wine-mirror/wine/commit/97ef6847) 及 [GCMouse 原始输入](https://github.com/wine-mirror/wine/commit/cb34d5d2)。这两条改动解决的机制不同：GCMouse 的原始增量进入 WM_INPUT，普通 Windows 鼠标坐标仍取 AppKit 事件。依赖传统坐标或频繁回中的游戏需要重点验证直传、warp 和普通坐标的完整路径。

不能直接把上述两个补丁替换到 11.10 驱动。直传依赖 Wine 主线程上下文和 wineserver 的 Z-order、capture 处理迁移 ([e0189d9f](https://github.com/wine-mirror/wine/commit/e0189d9f))，而 raw mouse 依赖新版 [raw payload 协议](https://github.com/wine-mirror/wine/commit/e16c6e91)。旧版 Staging 有 [独立 raw / legacy 输入的 flags](https://github.com/wine-staging/wine-staging/tree/v11.10/patches/user32-rawinput-mouse)，可以作为未来受控回移的基础，但直接移植新协议会出错。优先使用一致版本的 Wine 核心验证，避免在基准的驱动中修改全局输入行为。

## 实测验收

先测试 MetalSharp 17.0 ARM64/FEX 签名运行时的默认 Mullion，使用相匹配的专用测试容器和原先出现问题的 60 FPS、分辨率、画质、Retina 与灵敏度设置。通过同一运行时的 D3DMetal 对照渲染和帧节奏；独立 Wine 11.10 + DXMT 0.81 + AppKit 改动仍作为对照。验证正常启动、渲染、菜单点击、战斗、快速及连续反向转视角、停止响应、窗口缩放、退出全屏及重开。如果出现渲染或输入回归，再使用原先已经能运行的配方回退并定位具体差异。

如果预构建候选和独立对照仍存在明显迟滞，并且需要自建运行时，优先匹配 Wine 12.0-rc3 x86_64，根据 `driver-wine-12.0-rc3.patch` 和 `appkit-update-cycle.patch` 适配 driver，再配 DXMT 0.81。无需为验证这套组合更换 Windows DLL 的类别或重新编译 DXMT。Wine 12 的补丁已通过对应公开源码应用检查，完整运行时仍留待构建。

成功的独立候选再装入主应用 bundle 的 `Contents/Helpers/`。统一签名、公证和首次打开的系统提示次数需要在实际最终发行包验证。游戏渲染和鼠标跟手性以真实游戏验收为准。
