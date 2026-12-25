# macOS Wine 游戏导入

在 macOS 游戏页点击「导入游戏」，选择游戏及版本，然后选择 Wine 容器目录、容器集合目录或容器中的游戏目录。向导搜索对应游戏的 EXE，确认游戏位置及运行时后即可导入。导入沿用原有游戏文件与 Wine 容器。

支持识别 WineHQ、CrossOver、MetalSharp Wine、Whisky、PlayOnMac、Heroic、Sikarugir、Kegworks、Wineskin 及常见 Porting Kit 包装布局。也可以手动选择含有 `bin/wine` 或 `bin/wine64` 及 `bin/wineserver` 的运行时目录。CrossOver 游戏使用对应的 bottle 启动，其他 Wine 容器使用所选运行时。

## MetalSharp Wine

从 [MetalSharp Wine 17.0 发行页](https://github.com/metalsharp/MetalSharp-Wine/releases/tag/v17.0) 下载适合 Apple Silicon Mac 的 ZIP。

- macOS 27 及以上：ARM64/FEX。
- macOS 15–26：x86_64/Rosetta。

解压后将应用拖入「应用程序」，或在本项目目录运行：

```bash
bash ./run-mac.sh --metalsharp-only
```

按提示拖入 ZIP。脚本校验发行包并安装至 `~/Applications`。随后在 Wine 导入向导中选择该运行时。图形后端选项见 [MetalSharp 使用文档](https://github.com/metalsharp/MetalSharp-Wine/blob/v17.0/docs/USAGE.md)。

独立 Wine 11.10 与 DXMT 窗口桥接组件的构建方式见 [桥接组件说明](../tools/macos_wine_bridge/README.md)。
