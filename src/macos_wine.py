# SPDX-License-Identifier: GPL-3.0-or-later
"""Discover an existing Wine installation without modifying its prefix."""
import os
import hashlib
import shlex
import shutil
import subprocess
import sys
import platform
from functools import cache
from pathlib import Path, PureWindowsPath

from nativebridge import NativeTaskRegistry
from macos_desktop import desktop_user, user_home

SETTING = "macos_wine"
_BUNDLE_LAYOUTS = (
    ("crossover", "Contents/SharedSupport/CrossOver/bin/wine"),
    ("wine", "Contents/Resources/wine/bin/wine"),
    ("wine", "Contents/Resources/wine/bin/wine64"),
    ("wine", "Contents/MacOS/wine"),
    ("wine", "Contents/SharedSupport/wine/bin/wine"),
    ("wine", "Contents/SharedSupport/wine/bin/wine64"),
    ("wine", "Contents/Frameworks/wswine.bundle/bin/wine"),
    ("wine", "Contents/Frameworks/wswine.bundle/bin/wine64"),
)
_DEFAULT_BOTTLES = user_home() / "Library/Application Support/CrossOver/Bottles"
_WRAPPER_PREFIXES = ("Contents/SharedSupport/prefix", "Contents/Resources", "Contents")
_WHISKY_IDS = ("com.isaacmarovitz.Whisky", "com.franke.Whisky")


def _is_prefix(path):
    return (path / "drive_c").is_dir() and (path / "system.reg").is_file()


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
        if _is_prefix(parent):
            return parent
    return None


def _prefixes(root):
    prefix = _prefix_at(root)
    if prefix:
        drive = (prefix / "drive_c").resolve()
        return [(prefix, root if root.is_relative_to(drive) else drive)]
    # Discover nested bottle collections and embedded wrapper prefixes without
    # following symlinks or traversing an unrelated app bundle's resources.
    found = {}
    for directory, folders, _ in os.walk(root, followlinks=False):
        path = Path(directory)
        if _is_prefix(path):
            prefix = path.resolve()
            drive = (prefix / "drive_c").resolve()
            found.setdefault(drive, (prefix, drive))
            folders.clear()
            continue
        if path.suffix.casefold() == ".app":
            for relative in _WRAPPER_PREFIXES:
                candidate = path / relative
                if _is_prefix(candidate):
                    prefix = candidate.resolve()
                    if prefix.is_relative_to(path.resolve()):
                        drive = (prefix / "drive_c").resolve()
                        found.setdefault(drive, (prefix, drive))
            folders.clear()
            continue
        folders[:] = [name for name in folders if not (path / name).is_symlink()]
    return list(found.values())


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
    if (app / "Contents/Info.plist").is_file():
        layouts = _BUNDLE_LAYOUTS
    elif app.suffix.casefold() == ".app":
        raise ValueError("所选应用不是有效的 macOS 应用包")
    else:
        if not (app / "bin/wineserver").is_file():
            raise ValueError("请选择 Wine 应用或包含 bin/wineserver 的运行时目录")
        layouts = (("wine", "bin/wine"), ("wine", "bin/wine64"))
    for kind, relative in layouts:
        launch = app / relative
        if launch.is_file() and os.access(launch, os.X_OK):
            result = {"provider": kind, "app": str(app), "launcher_relative": relative}
            contents = _bundle_contents()
            if contents and app.suffix.casefold() == ".app" and app.parent in (contents / "Helpers", contents / "Resources" / "Runtime"):
                result["bundle_relative"] = app.relative_to(contents).as_posix()
            return result
    raise ValueError("所选应用或运行时目录中没有可用的 Wine 启动程序")


def installed_runtimes(extra=()):
    bundled = bundled_runtime()
    if bundled:
        return [bundled]
    paths = list(extra)
    # Standard app locations and a runtime supplied alongside the application.
    bases = [Path(__file__).resolve().parent.parent / "runtime/Wine",
             Path("/Applications"), user_home() / "Applications"]
    if getattr(sys, "frozen", False):
        executable = Path(sys.executable).resolve()
        bases.append(executable.parent)
        contents = _bundle_contents()
        if contents:
            bases[:0] = [contents / "Helpers", contents / "Resources" / "Runtime"]
    for base in bases:
        if base.is_dir():
            paths.extend(sorted(base.glob("*.app")))
            paths.extend(sorted(base.glob("MetalSharp*.app/Contents/Resources/MetalSharp-Wine*.app")))
    support = user_home() / "Library/Application Support"
    paths.extend(support / identifier / "Libraries/Wine" for identifier in _WHISKY_IDS)
    paths.append(support / "Whisky/Libraries/Wine")
    paths.extend((user_home() / "Library/PlayOnMac/wine").glob("*/*"))
    paths.extend((support / "heroic/tools/wine").glob("*"))
    paths.extend((support / "heroic/tools/game-porting-toolkit").glob("*"))
    for name in ("wine", "wine64"):
        executable = shutil.which(name)
        if executable:
            paths.append(Path(executable).resolve().parent.parent)
    paths.extend(Path(prefix) for prefix in ("/opt/homebrew", "/usr/local", "/opt/local"))
    answer, seen = [], set()
    for path in paths:
        try:
            item = _runtime(path)
            runtime_root = Path(item["app"])
            executable = (runtime_root / item["launcher_relative"]).resolve()
            # Distinct app wrappers may share an executable via symlinks, but
            # their container-specific location still matters.
            identity = runtime_root if (runtime_root / "Contents/Info.plist").is_file() else executable
        except (OSError, ValueError):
            continue
        if identity not in seen:
            seen.add(identity)
            answer.append(item)
    return answer


@cache
def bundled_runtime():
    """Resolve the bundled engine once per process; installation changes require restart."""
    root = Path(__file__).resolve().parent.parent / "runtime/Wine"
    if not root.exists():
        return None
    apps = list(root.glob("MetalSharp-Wine*.app"))
    if len(apps) != 1:
        raise ValueError("内置 Wine 不完整，请重新安装工具")
    environment = {"GRAPHICS_BACKEND": "dxmt"}
    if apps[0].name == "MetalSharp-Wine-x86_64.app":
        environment["WINEMSYNC"] = "1"
        if int(platform.mac_ver()[0].split('.')[0]) < 27:
            # Upstream's standalone x86_64 settings for macOS 15/26.
            environment.update(
                D3DMETAL_RUNTIME_DIR=str(apps[0] / "Contents/share/metalsharp/runtime/d3dmetal-gptk3"),
                MULLION_CONFIG="mullion.shaderMetalVersion=320",
                DXVK_CONFIG="d3d9.shaderModel = 3",
            )
    return {**_runtime(apps[0]), "bundled": True, "environment": environment}


def _managed_prefix(runtime, target):
    # Server protocol changes must get a new namespace, even if the app path
    # stays the same after an upgrade. Never attach to another Wine's prefix.
    server = Path(runtime["app"]) / "Contents/MacOS/wineserver"
    with server.open("rb") as stream:
        engine = hashlib.file_digest(stream, "sha256").hexdigest()
    identity = hashlib.sha256(f"{engine}:{Path(target).resolve()}".encode()).hexdigest()[:24]
    return user_home() / "Library/Application Support/idv-login/wine-prefixes" / identity


def settings_for_installation(installation):
    if bundled_runtime():
        settings = prepare_installation(Path(installation.path).parent, "", -1)[SETTING]
        installation.settings[SETTING] = settings
        return settings
    return installation.settings.get(SETTING)


def _associated_runtime(prefix):
    # A wrapper carries its own engine. Whisky stores its engine outside the bottle.
    for parent in prefix.parents:
        if parent.suffix.casefold() == ".app":
            try:
                return _runtime(parent)["app"]
            except (OSError, ValueError):
                break
    support = user_home() / "Library/Application Support"
    containers = user_home() / "Library/Containers"
    for identifier in _WHISKY_IDS:
        if (prefix.is_relative_to(containers / identifier) or prefix.is_relative_to(support / identifier)):
            try:
                return _runtime(support / identifier / "Libraries/Wine")["app"]
            except (OSError, ValueError):
                return None
    return None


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
    bundled = bundled_runtime()
    searches = _prefixes(root)
    if bundled and not searches:
        searches = [(None, root)]
    for prefix, search in searches:
        drive = (prefix / "drive_c").resolve() if prefix else root
        if not search.resolve().is_relative_to(drive):
            continue
        provider = "crossover" if prefix and ((prefix / "cxbottle.conf").is_file() or prefix.parent == _DEFAULT_BOTTLES) else "wine"
        preferred_runtime = _associated_runtime(prefix) if prefix and provider == "wine" else None
        if bundled:
            provider, preferred_runtime = "wine", bundled["app"]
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
                    candidates.append({"path": str(exe), "prefix": str(prefix) if prefix else "",
                                       "provider": provider, "bottle": prefix.name if prefix else root.name,
                                       "preferred_runtime": preferred_runtime})
    preferred = (Path(c["preferred_runtime"]) for c in candidates if c["preferred_runtime"])
    return {"game_id": game_id, "distribution_id": distribution,
            "candidates": sorted(candidates, key=lambda x: x["path"]),
            "runtimes": installed_runtimes(preferred), "runtime_managed": bool(bundled)}


def _validate_candidate(candidate, runtime):
    path = Path(candidate["path"]).resolve(strict=True)
    bundled = bundled_runtime()
    if bundled:
        if not path.is_file() or path.suffix.casefold() != ".exe":
            raise ValueError("游戏文件已变更，请重新选择")
        return path, _managed_prefix(bundled, path.parent), bundled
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
    if bundled_runtime():
        runtime = bundled_runtime()
    elif runtime_picker_id:
        picked = NativeTaskRegistry.get(runtime_picker_id)
        kind = picked.get("kind") if picked else None
        if kind not in ("pick-executable", "pick-directory"):
            raise ValueError("请选择 Wine 应用或运行时目录")
        runtime = _runtime(_directory_picker(runtime_picker_id, kind))
    else:
        if runtime_index < 0 or runtime_index >= len(result["runtimes"]):
            raise ValueError("请选择 Wine 运行时")
        runtime = result["runtimes"][runtime_index]
    path, prefix, runtime = _validate_candidate(candidate, runtime)
    if runtime.get("bundled"):
        runtime = prepare_installation(path.parent, result["game_id"], result["distribution_id"])[SETTING]
        prefix = Path(runtime["prefix"])
    gid, dist = result["game_id"], result["distribution_id"]
    launcher_data = manager.get_game_or_temp(gid).get_launcher_data_for_distribution(dist) if dist != -1 else {}
    with manager._save_lock:
        game = manager.get_existing_game(gid)
        if game and dist != -1:
            existing = game.get_installation_for_distribution(dist)
            if existing and Path(existing.path) != path:
                raise ValueError("该游戏版本已有其他安装，请先在游戏管理中移除旧记录")
        installation = manager.add_game_installation(
            gid, str(path), distribution_id=dist, source="wine",
            startup_path=path.name,
            startup_args=str((launcher_data or {}).get("startup_params") or ""),
            installation_settings={
                SETTING: {**runtime, "prefix": str(prefix)}
            })
    from envmgr import genv
    genv.set("macos_wine_runtime", runtime, True)
    game = manager.get_existing_game(gid)
    if game:
        game.create_tool_launch_shortcut(str(path), installation.installation_id)
    return {"game_id": gid, "installation_id": installation.installation_id,
            "path": str(path), "distribution_id": installation.distribution_id}


def launch(installation, start_args="", env=None):
    runtime = settings_for_installation(installation)
    if not isinstance(runtime, dict):
        raise ValueError("缺少 Wine 运行时，请重新导入")
    path = Path(installation.path).resolve(strict=True)
    app, prefix = _context(runtime)
    if not path.is_file() or not _is_prefix(prefix):
        raise ValueError("Wine 游戏或容器不存在")
    return popen(runtime, path, shlex.split(start_args) if start_args else [],
                 cwd=path.parent, env=env)


def _context(runtime):
    bundled = bundled_runtime()
    if bundled:
        app = bundled
        if not runtime.get("bundled") or not Path(runtime["prefix"]).resolve().is_relative_to(
                (user_home() / "Library/Application Support/idv-login/wine-prefixes").resolve()):
            raise ValueError("旧 Wine 容器不能用于内置运行时，请从工具重新启动游戏或下载任务")
    elif runtime.get("bundle_relative"):
        contents = _bundle_contents()
        relative = Path(runtime["bundle_relative"])
        if contents is None or relative.parent.as_posix() not in ("Helpers", "Resources/Runtime"):
            raise ValueError("内置 Wine 运行时位置已变更，请重新导入")
        app = _runtime(contents / relative)
    else:
        app = _runtime(runtime["app"])
    prefix = Path(runtime["prefix"]).resolve()
    if app["provider"] != runtime["provider"]:
        raise ValueError("Wine 运行时类型已变更，请重新导入")
    return app, prefix


def command_options(runtime, executable, arguments=(), *, cwd=None, env=None):
    """One Wine process contract for games, winepath, wineboot and downloadIPC."""
    app, prefix = _context(runtime)
    command = [str(Path(app["app"]) / app["launcher_relative"])]
    environment = dict(os.environ if env is None else env)
    owner = desktop_user()
    environment.update(HOME=owner.pw_dir, USER=owner.pw_name, LOGNAME=owner.pw_name)
    environment.pop("PYTHONHOME", None)
    environment.pop("PYTHONPATH", None)
    if app.get("bundled"):
        for name in ("WINESERVER", "WINELOADER", "WINEDLLPATH", "WINEARCH", "WINEDLLOVERRIDES",
                     "DYLD_LIBRARY_PATH", "DYLD_FALLBACK_LIBRARY_PATH", "DYLD_INSERT_LIBRARIES",
                     "LD_LIBRARY_PATH", "LD_PRELOAD", "CX_BOTTLE_PATH", "GRAPHICS_BACKEND", "WINEMSYNC",
                     "D3DMETAL_RUNTIME_DIR", "MULLION_CONFIG", "DXVK_CONFIG"):
            environment.pop(name, None)
        environment.update(app["environment"])
        environment["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
        environment["WINESERVER"] = str(Path(app["app"]) / "Contents/MacOS/wineserver")
    if app["provider"] == "crossover":
        path = Path(executable)
        drive = (prefix / "drive_c").resolve()
        if path.is_absolute() and path.resolve().is_relative_to(drive):
            executable = str(PureWindowsPath("C:/", *path.resolve().relative_to(drive).parts))
        command += ["--bottle", prefix.name, "--cx-app", str(executable)]
        environment.pop("WINEPREFIX", None)
        environment["CX_BOTTLE_PATH"] = str(prefix.parent)
    else:
        environment["WINEPREFIX"] = str(prefix)
        environment["PATH"] = str(Path(command[0]).parent) + os.pathsep + environment.get("PATH", "")
        command.append(str(executable))
    command.extend(str(arg) for arg in arguments)
    options = {"env": environment, "shell": False}
    if cwd:
        options["cwd"] = str(cwd)
    if os.geteuid() == 0:
        if owner.pw_uid == 0:
            raise ValueError("请从普通用户终端启动工具，Wine 不应以 root 运行")
        options.update(user=owner.pw_uid, group=owner.pw_gid,
                       extra_groups=os.getgrouplist(owner.pw_name, owner.pw_gid))
    return command, options


def popen(runtime, executable, arguments=(), *, cwd=None, env=None, **kwargs):
    command, options = command_options(runtime, executable, arguments, cwd=cwd, env=env)
    return subprocess.Popen(command, **options, **kwargs)


def windows_path(runtime, path):
    command, options = command_options(runtime, "winepath", ["-w", str(Path(path).resolve())])
    result = subprocess.run(command, **options, capture_output=True, text=True, timeout=30, check=True)
    value = result.stdout.strip()
    if not value or "\n" in value or not PureWindowsPath(value).is_absolute():
        raise ValueError("Wine 未能转换文件路径")
    return value


def _make_user_directory(path):
    path = Path(path)
    missing = []
    parent = path
    while not parent.exists():
        missing.append(parent)
        parent = parent.parent
    path.mkdir(parents=True, exist_ok=True)
    if os.geteuid() == 0:
        owner = desktop_user()
        for created in reversed(missing):
            os.chown(created, owner.pw_uid, owner.pw_gid)
    return path


def prepare_installation(target_dir, game_id, distribution_id):
    """Reuse a selected engine; new downloads get their own persistent prefix."""
    from envmgr import genv
    bundled = bundled_runtime()
    saved = genv.get("macos_wine_runtime", {})
    if bundled:
        runtime = bundled
    elif isinstance(saved, dict) and saved.get("app"):
        runtime = _runtime(saved["app"])
    else:
        candidates = [item for item in installed_runtimes()
                      if "metalsharp" in Path(item["app"]).name.lower()]
        bundled_root = (Path(__file__).resolve().parent.parent / "runtime/Wine").resolve()
        bundled = [item for item in candidates if Path(item["app"]).parent == bundled_root]
        if len(bundled) == 1:
            candidates = bundled
        if len(candidates) != 1:
            raise ValueError("请先安装 MetalSharp Wine；存在多个运行时时，请通过 Wine 导入向导选择一次运行时")
        runtime = candidates[0]
    target = Path(target_dir).resolve()
    prefix = _managed_prefix(runtime, target) if bundled else _prefix_at(target)
    if bundled:
        _make_user_directory(prefix)
    if prefix is None:
        if runtime["provider"] == "crossover":
            raise ValueError("CrossOver 新游戏请选择已有容器 drive_c 中的目录")
        identity = hashlib.sha256(f"{game_id}:{distribution_id}:{target}".encode()).hexdigest()[:16]
        prefix = user_home() / "Library/Application Support/idv-login/wine-prefixes" / identity
        _make_user_directory(prefix)
    settings = {**runtime, "prefix": str(prefix)}
    if not _is_prefix(prefix):
        command, options = command_options(settings, "wineboot", ["-u"])
        subprocess.run(command, **options, check=True, timeout=180)
        if not _is_prefix(prefix):
            raise ValueError("Wine 容器初始化未完成")
    _make_user_directory(target)
    # Check that the selected engine can access this user-selected location.
    windows_path(settings, target)
    return {SETTING: settings}
