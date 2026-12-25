# macOS Wine 兼容性评估

## 建议配方

用户已有的 Wine Staging 11.10 + DXMT 0.80 是实际游戏可运行的基准。优先以这个版本比较独立重建的桥接层，再验证仅替换 DXMT 0.81 的渲染效果。Wine 12.0-rc3 是用于验证新的鼠标输入路径的后续候选，需要匹配的完整 x86_64 Wine 运行时。

| Wine | DXMT | 评价 |
|---|---|---|
| Staging 11.10 | 0.80 | 原有基准已使用。独立桥接已编译、打包及装载验证，游戏渲染尚待实测。 |
| Staging 11.10 | 0.81 | 官方 renderer 直接复用，分别编译的桥接已装载验证，完整独立运行时已打包。作为渲染升级的首选候选。 |
| 11.21 / 11.23 | 0.80 / 0.81 | 维护者提供预编译 x64 发行，但仍需适配较新的窗口 ABI，也尚未包含 11 月 30 日的两项鼠标改动。没有足够收益优先替换基准。 |
| 12.0-rc3 | 0.80 | 待匹配的 Wine 12 x64 运行时，先固定 renderer 验证鼠标输入的变化。适配源码补丁已完成应用检查，无对应二进制产物。 |
| 12.0-rc3 | 0.81 | 输入及渲染两项升级结合，分别确认前两个变量后再实测。 |
| ARM64 Wine + DXMT 0.81 + x64 模拟器 | 0.81 | DXMT 已支持 ARM64，但现有游戏为 x64 PE，需另外评估 FEX、运行时的最低系统限制及游戏兼容性。 |

WineHQ macOS 预编译发行仓库目前最新为 [11.23](https://github.com/Gcenx/macOS_Wine_builds/releases/tag/11.23)，上游 Wine 开发版已有 [12.0-rc3](https://www.winehq.org/news/2026121801)。例如 MetalSharp 提供 Wine 12.0-rc1 的深度定制 x64 发行包，Miro 也提供签名、公证的 ARM64/FEX 方向运行时，但两者引入了不同 renderer、Wine 补丁及运行环境要求，不适合作为仅改变鼠标输入的对照。

DXMT [0.81 官方发布说明](https://github.com/3Shain/dxmt/releases/tag/v0.81) 包括 ARM64、Keyed Mutex、Shader Model 5、深度缓冲和内存方面的改进，同时修复 macOS 27 HUD 版本显示。0.81 没有附带 D3D12 的正式 Windows DLL，也没有列出鼠标输入修复。两个 x64 版本实际发布的 Metal 后端最低系统均为 macOS 15。

## 独立适配层

[DXMT #170](https://github.com/3Shain/dxmt/issues/170) 指出旧版依赖 Wine 8.16-era 内部窗口结构的布局和符号可见性。新版 Wine 使用不同的 `macdrv_win_data`。两个 DXMT 版本仍使用旧接口。

| DXMT | Unix table 原始条目数 | 创建 / 释放 Metal view |
|---|---:|---|
| 0.80 | 132 | 72 / 73 |
| 0.81 | 146 | 72 / 73 |

独立的 `winemetal.so` 分别转发对应版本官方 backend 的调用表，只有 72、73 转到适配后的 Wine 驱动。创建函数直接由 HWND、调用方的 MTLDevice 获取 Wine 原生 `WineMetalView`，释放沿用对应的 Wine 生命周期。这样避免假造旧的内部结构、全局导出 Wine 符号或修改 ntdll 的动态装载逻辑。两种 wrapper 已成功装载各自的原版 backend，Native 和 WoW64 表对照都仅有 72、73 改变，驱动函数也可装载。原版 Windows DLL 随相应 DXMT 版本成组安装。

Wine 12.0-rc3 改为明确的 `WineWindow`、`WineMetalView`、`CAMetalLayer` 类型，提供 native Metal swapchain 及跨进程接口。DXMT 自身持有 MTLDevice，所以候选继续采用同一 narrow ABI，请求已匹配的 Wine 12 driver 处理实际 Cocoa 类型。不要直接复用 11.10 的 `winemac.so`。上游 [DXMT PR166](https://github.com/3Shain/dxmt/pull/166) 已关闭并等待 Wine 新的跨进程 OpenGL/Vulkan Unix-call 抽象。另有较新驱动的 GDI flush 隐藏 DXMT client view 的报告。独立 view 不复用该 client view，仍需实测前后景、菜单、窗口尺寸和全屏切换。

## 鼠标输入

Wine 11.10 的 `NSEvent` 移动经 `WineEventQueue` 合并再送往 Win32；频繁回中还存在 warp 时间戳过滤和待处理移动丢弃。Wine 12 首次包含 [直接投递](https://github.com/wine-mirror/wine/commit/97ef6847) 及 [GCMouse 原始输入](https://github.com/wine-mirror/wine/commit/cb34d5d2)。这两条改动解决的机制不同：GCMouse 的原始增量进入 WM_INPUT，普通 Windows 鼠标坐标仍取 AppKit 事件。依赖传统坐标或频繁回中的游戏需要重点验证直传、warp 和普通坐标的完整路径。

不能直接把上述两个补丁替换到 11.10 驱动。直传依赖 Wine 主线程上下文和 wineserver 的 Z-order、capture 处理迁移 ([e0189d9f](https://github.com/wine-mirror/wine/commit/e0189d9f))，而 raw mouse 依赖新版 [raw payload 协议](https://github.com/wine-mirror/wine/commit/e16c6e91)。旧版 Staging 有 [独立 raw / legacy 输入的 flags](https://github.com/wine-staging/wine-staging/tree/v11.10/patches/user32-rawinput-mouse)，可以作为未来受控回移的基础，但直接移植新协议会出错。优先使用一致版本的 Wine 核心验证，避免在基准的驱动中修改全局输入行为。

## 实测顺序

1. 在已有测试容器选择已重建的 11.10 + 0.80 runtime，与原先可用的 11.10 + 0.80 比较启动、菜单、战斗渲染、窗口大小、全屏与返回桌面、退出重开。
2. 其他条件保持原先的分辨率、画质、60 FPS、高 DPI/Retina 及相机灵敏度，换为独立 11.10 + 0.81 建立 renderer 对照。
3. 取得完整 12.0-rc3 的 x86_64 对应核心构建后，应用 `driver-wine-12.0-rc3.patch` 编译新 driver，分别测试 DXMT 0.80、0.81。观察静止、慢转、快速转向、连续反转及停止时光标和镜头的响应，同时观察实际帧时间与菜单下的体验，区分输入传递与渲染延迟。
4. 保留当前正常运行的应用以及 Wine 容器。不同候选在独立应用目录中选择，避免覆盖当前运行时；测试前确认使用可弃用或已有专用测试容器。成功的独立候选再装入主应用 bundle 的 `Contents/Helpers/`。统一签名、公证和首次打开的系统提示次数需要在实际最终发行包验证。

目前的代码和装载验证支持 11.10 的两个 DXMT 候选。Wine 12 的适配源码通过 exact-source patch 应用检查，尚无匹配运行时构建产物。游戏渲染、输入跟手性及整合发行包首次打开仍需要实际验收。
