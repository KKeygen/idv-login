# SPDX-License-Identifier: GPL-3.0-or-later
"""Discover an existing Wine installation without modifying its prefix."""
import os
import subprocess
import sys
from pathlib import Path, PureWindowsPath

from nativebridge import NativeTaskRegistry

SETTING = "macos_wine"
_BUNDLE_LAYOUTS = (
    ("crossover", "Contents/SharedSupport/CrossOver/bin/wine"),
    ("wine", "Contents/Resources/wine/bin/wine"),
    ("wine", "Contents/MacOS/wine"),
)
_DEFAULT_BOTTLES = Path.home() / "Library/Application Support/CrossOver/Bottles"


def _directory_picker(task_id, kind="pick-directory"):
    task = NativeTaskRegistry.get(str(task_id or ""))
    if not task or task.get("kind") != kind or task.get("status") != "done" or not task.get("success"):
        raise ValueError("请先通过文件夹选择器选择目录")
    path = Path(task["path"]).resolve(strict=True)
    if not path.is_dir():
        raise ValueError("所选目录不存在")
    return path


def _prefix_at(path):
    for parent in (path, *path.parents):
        if (parent / "drive_c").is_dir() and (parent / "system.reg").is_file():
            return parent
    return None


def _prefixes(root):
    prefix = _prefix_at(root)
    if prefix:
        return [(prefix, root if root.is_relative_to(prefix / "drive_c") else prefix / "drive_c")]
    # A bottle collection has immediate child prefixes; avoid searching unrelated files.
    return [(child, child / "drive_c") for child in root.iterdir()
            if not child.is_symlink() and child.is_dir()
            and (child / "drive_c").is_dir() and (child / "system.reg").is_file()]


def _bundle_contents():
    if not getattr(sys, "frozen", False):
        return None
    executable = Path(sys.executable).resolve()
    contents = executable.parent.parent
    if executable.parent.name == "MacOS" and contents.name == "Contents" and contents.parent.suffix == ".app":
        return contents
    return None


def _runtime(app):
    app = Path(app).resolve(strict=True)
    if app.suffix.casefold() != ".app" or not (app / "Contents/Info.plist").is_file():
        raise ValueError("请选择现有 Wine 或 CrossOver 应用")
    for kind, relative in _BUNDLE_LAYOUTS:
        launch = app / relative
        if launch.is_file() and os.access(launch, os.X_OK):
            result = {"provider": kind, "app": str(app), "launcher_relative": relative}
            contents = _bundle_contents()
            if contents and app.parent in (contents / "Helpers", contents / "Resources" / "Runtime"):
                result["bundle_relative"] = app.relative_to(contents).as_posix()
            return result
    raise ValueError("所选应用中没有可用的 Wine 启动程序")


def installed_runtimes():
    paths = []
    # Standard app locations and a runtime supplied alongside the application.
    bases = [Path("/Applications"), Path.home() / "Applications"]
    if getattr(sys, "frozen", False):
        executable = Path(sys.executable).resolve()
        bases.append(executable.parent)
        contents = _bundle_contents()
        if contents:
            bases[:0] = [contents / "Helpers", contents / "Resources" / "Runtime"]
    for base in bases:
        if base.is_dir():
            paths.extend(sorted(base.glob("Wine*.app")))
            paths.extend(sorted(base.glob("CrossOver*.app")))
            paths.extend(sorted(base.glob("MetalSharp-Wine*.app")))
    answer = []
    for path in paths:
        try:
            item = _runtime(path)
        except (OSError, ValueError):
            continue
        if item not in answer:
            answer.append(item)
    return answer


def _game_names(game, distribution):
    ids = list(game.get_distributions())
    if distribution != -1 and distribution not in ids:
        raise ValueError("所选游戏版本不存在")
    chosen = [distribution] if distribution != -1 else ids
    names = set()
    for dist in chosen:
        data = game.get_launcher_data_for_distribution(dist) or {}
        path = PureWindowsPath(str(data.get("startup_path") or ""))
        if path.suffix.lower() == ".exe" and path.name:
            names.add(path.name.casefold())
    # These two catalogue IDs use the same executable; the user selects the title.
    if str(game.game_id).split("-")[-1] in ("h55", "h55naxx2gb"):
        names.add("dwrg.exe")
    if not names:
        raise ValueError("该游戏暂缺启动程序文件名，无法自动匹配")
    return names


def scan(manager, picker_id, game_id, distribution):
    root = _directory_picker(picker_id)
    game = manager.get_game_or_temp(game_id)
    names = _game_names(game, distribution)
    candidates = []
    for prefix, search in _prefixes(root):
        drive = (prefix / "drive_c").resolve()
        if not search.resolve().is_relative_to(drive):
            continue
        provider = "crossover" if (prefix / "cxbottle.conf").is_file() or prefix.parent == _DEFAULT_BOTTLES else "wine"
        for directory, folders, files in os.walk(search, followlinks=False):
            folders[:] = [name for name in folders if not (Path(directory) / name).is_symlink()
                          and not (Path(directory) == drive and name.casefold() == "windows")]
            for name in files:
                if name.casefold() not in names:
                    continue
                path = Path(directory) / name
                if path.is_symlink() or not path.is_file():
                    continue
                exe = path.resolve()
                if exe.is_relative_to(drive):
                    candidates.append({"path": str(exe), "prefix": str(prefix),
                                       "provider": provider, "bottle": prefix.name})
    return {"game_id": game_id, "distribution_id": distribution,
            "candidates": sorted(candidates, key=lambda x: x["path"]),
            "runtimes": installed_runtimes()}


def _validate_candidate(candidate, runtime):
    path = Path(candidate["path"]).resolve(strict=True)
    prefix = Path(candidate["prefix"]).resolve(strict=True)
    if (not path.is_file() or path.suffix.casefold() != ".exe"
            or _prefix_at(path.parent) != prefix
            or not path.is_relative_to((prefix / "drive_c").resolve())):
        raise ValueError("Wine 游戏安装位置已变更，请重新导入")
    if runtime.get("bundle_relative"):
        contents = _bundle_contents()
        if not contents:
            raise ValueError("当前启动器不包含已选 Wine 运行时，请重新导入")
        relative = Path(runtime["bundle_relative"])
        if relative.parent.as_posix() not in ("Helpers", "Resources/Runtime") or relative.suffix != ".app":
            raise ValueError("内置 Wine 运行时路径无效")
        app = _runtime(contents / relative)
        if app.get("bundle_relative") != relative.as_posix():
            raise ValueError("内置 Wine 运行时路径已变更")
    else:
        app = _runtime(runtime["app"])
    if app["provider"] != candidate["provider"] or app["provider"] != runtime["provider"]:
        raise ValueError("请选择与游戏容器匹配的 Wine 运行时")
    return path, prefix, app


def import_candidate(manager, scan_id, candidate_index, runtime_index, runtime_picker_id=""):
    result = NativeTaskRegistry.get(scan_id)
    if not result or result.get("kind") != "wine-scan" or result.get("status") != "done" or not result.get("success"):
        raise ValueError("扫描已过期，请重新选择游戏目录")
    if candidate_index < 0 or candidate_index >= len(result["candidates"]):
        raise ValueError("请选择游戏")
    candidate = result["candidates"][candidate_index]
    if runtime_picker_id:
        runtime = _runtime(_directory_picker(runtime_picker_id, "pick-executable"))
    else:
        if runtime_index < 0 or runtime_index >= len(result["runtimes"]):
            raise ValueError("请选择 Wine 运行时")
        runtime = result["runtimes"][runtime_index]
    path, prefix, runtime = _validate_candidate(candidate, runtime)
    gid, dist = result["game_id"], result["distribution_id"]
    with manager._save_lock:
        game = manager.get_existing_game(gid)
        if game and dist != -1:
            existing = game.get_installation_for_distribution(dist)
            if existing and Path(existing.path) != path:
                raise ValueError("该游戏版本已有其他安装，请先在游戏管理中移除旧记录")
        installation = manager.add_game_installation(
            gid, str(path), distribution_id=dist, source="wine",
            startup_path=path.name, installation_settings={
                SETTING: {**runtime, "prefix": str(prefix)}
            })
    return {"game_id": gid, "installation_id": installation.installation_id,
            "path": str(path), "distribution_id": installation.distribution_id}


def launch(installation):
    runtime = installation.settings.get(SETTING)
    if not isinstance(runtime, dict):
        raise ValueError("缺少 Wine 运行时，请重新导入")
    path, prefix, app = _validate_candidate(
        {"path": installation.path, "prefix": runtime["prefix"], "provider": runtime["provider"]},
        runtime,
    )
    command = [str(Path(app["app"]) / app["launcher_relative"])]
    env = os.environ.copy()
    if app["provider"] == "crossover":
        # Use the installed CrossOver's own bottle launcher.
        command += ["--bottle", prefix.name, "--cx-app", str(PureWindowsPath("C:\\", *path.relative_to((prefix / "drive_c").resolve()).parts))]
        env.pop("WINEPREFIX", None)
        env["CX_BOTTLE_PATH"] = str(prefix.parent)
    else:
        env["WINEPREFIX"] = str(prefix)
        command.append(str(path))
    subprocess.Popen(command, cwd=str(path.parent), env=env, shell=False)
