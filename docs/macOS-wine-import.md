# macOS Wine 游戏导入

在游戏导入向导选择 Wine / CrossOver，选择游戏及版本，然后选择 Wine 容器目录、容器集合目录，或容器中的游戏目录。工具只针对该游戏已知的 EXE 文件名搜索已有安装。选择结果、已有运行时并确认即可登记。默认支持标准 Wine.app、CrossOver.app 及 MetalSharp-Wine.app 布局。其他兼容 Wine 应用可以通过文件选择器选择。

导入后沿用原有安装实例、游戏列表及启动按钮。启动时使用用户所选的原 Wine 容器和运行时，CrossOver 使用其自身命令行入口。运行时应与所选容器匹配。MetalSharp ARM64/FEX 使用签名的原版 app 和适配的 Wine 容器；建议在专用容器完成实测后再使用既有游戏安装。若导入的游戏版本已经登记在其他路径，先在游戏管理中移除旧记录，再确认导入。

## 常见 Wine 安装布局

选择 Wine 容器、容器所在目录或游戏目录，向导按 `system.reg` 和 `drive_c` 识别嵌套 prefix，匹配对应游戏已知的 EXE 文件名。导入只在本应用内部登记原路径、容器和运行时，无需复制游戏或改写原管理工具的记录、注册表、组件或签名。

- WineHQ、CrossOver、MetalSharp 的应用包及标准 Wine CLI 安装目录可被发现。CrossOver 容器由 CrossOver 原生 bottle 命令启动。
- Whisky（包括 frankea 版本）、PlayOnMac 与 Heroic 已下载的兼容 Wine 运行时目录也可被发现，其他可移植运行时可手动选择含 `bin/wine` 或 `bin/wine64` 及 `bin/wineserver` 的目录。
- Sikarugir、Kegworks、Wineskin 和使用相同包装布局的 Porting Kit 可以从包含 `Contents/SharedSupport/prefix` 或旧 `Contents/Resources` 的应用包发现 prefix，并优先提供其内嵌 Wine。位于 prefix 内的游戏可直接选择其游戏目录。

上述管理工具的路径识别依据是可读目录结构。除 CrossOver 已有原生 bottle 路径外，嵌入/可移植 Wine 通过其本身的 CLI 启动。各管理工具的额外启动参数、游戏专用环境和实际渲染仍需对应运行时实测。对于非标准布局，用户可以选对应的容器和运行时目录，无需新增专用渠道。

参考：[Whisky 运行时布局](https://github.com/Whisky-App/Whisky/blob/main/WhiskyKit/Sources/WhiskyKit/WhiskyWine/WhiskyWineInstaller.swift)、[Heroic macOS Wine 识别](https://github.com/Heroic-Games-Launcher/HeroicGamesLauncher/blob/main/src/backend/utils/compatibility_layers.ts)、[Sikarugir](https://github.com/Sikarugir-App/Sikarugir)、[Wineskin](https://github.com/The-Wineskin-Project/wineskin-source)。

当前阶段支持已有游戏的文件发现、记录及正常启动。Windows 下载核心的 Wine 化、新游戏安装、更新、修复及 Wine 驱动的独立构建仍需另行完成兼容性验证。

## 自带运行时与发行签名

应用形式的发行包可以将已构建的 Wine 应用放在主应用的 `Contents/Helpers/` 下（兼容早期 `Contents/Resources/Runtime/` 布局）。导入向导会检测该目录。Qt/Python 主程序和自带运行时应一起打包，以免用户为两个独立下载的应用分别进行首次信任操作。

MetalSharp-Wine 17.0 的 ARM64/FEX 与 x86_64 上游原版应用可以识别并调用其 `Contents/MacOS/wine` 入口，保留原签名。ARM64 默认使用 Mullion，其他渲染后端可通过 [上游游戏设置](https://github.com/metalsharp/MetalSharp-Wine/blob/v17.0/docs/USAGE.md) 选择。

目前发布流程使用 PyInstaller 的单文件模式，自带运行时版还需要专门的 app bundle 构建。Wine 11.10 + DXMT 0.80 / 0.81 的独立 Metal 窗口兼容组件已在 `tools/macos_wine_bridge/` 提供开源构建和运行时打包流程。实际渲染验收后才能作为默认发行运行时。版本比较及测试顺序见 [macOS Wine 兼容性评估](macOS-wine-compatibility.md)。Wine 和 DXMT 0.81 为 LGPL，DXMT 0.80 为 MIT。

开发者本地 ad-hoc 签名无法代替 Developer ID 签名与公证，也不能保证下载者在各 macOS 版本的信任提示行为一致。发布完整 runtime 前须在干净 macOS 环境核验首次启动及内嵌可执行组件的实际提示次数。未有该项验收结果时继续使用用户已有运行时。

参考资料：
- [CrossOver Mac 用户指南](https://support.codeweavers.com/en_US/crossover-mac-user-guide)
- [CrossOver 容器路径](https://support.codeweavers.com/en_US/change-the-bottle-directory-in-crossover-mac)
- [Wine 与 DXMT 窗口接口兼容问题](https://github.com/3Shain/dxmt/issues/170)
- [Apple 应用公证](https://developer.apple.com/documentation/security/notarizing-macos-software-before-distribution)
