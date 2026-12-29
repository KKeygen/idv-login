# SPDX-License-Identifier: GPL-3.0-or-later
"""Finder shortcuts and the invoking user's paths (also when run via sudo)."""
import hashlib
import os
from pathlib import Path
import pwd
import shlex
import sys
import stat
from urllib.parse import urlencode

INSTALL_ROOT = Path('/Library/Application Support/IDV-LOGIN')


def protected_installation():
    return Path(__file__).resolve().parent.parent == INSTALL_ROOT / 'app'


def work_directory():
    """Keep executable update state out of the desktop user's writable tree."""
    if not protected_installation():
        return user_home() / 'Library/Application Support/idv-login'
    if os.geteuid() != 0:
        raise PermissionError('请通过启动器的 sudo 授权运行工具')
    directory = INSTALL_ROOT / 'state' / str(desktop_user().pw_uid)
    for path in (INSTALL_ROOT, INSTALL_ROOT / 'state'):
        path.mkdir(mode=0o711 if path == INSTALL_ROOT / 'state' else 0o700, exist_ok=True)
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise PermissionError(f'工具目录必须由 root 保护：{path}')
    if not directory.exists() and not directory.is_symlink():
        from macos_state_migration import migrate_legacy_state
        migrate_legacy_state(user_home() / 'Library/Application Support/idv-login', directory,
                             legacy_app=user_home() / 'Applications/IDV-LOGIN')
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise PermissionError(f'工具目录必须由 root 保护：{directory}')
    return directory


def migrate_shortcuts():
    """Retarget only our generated legacy shortcuts, preserving their URI args."""
    old_launcher = str(user_home() / 'Applications/IDV-LOGIN/launch.command')
    for path in (user_home() / 'Desktop').glob('*.command'):
        if path.is_symlink():
            continue
        try:
            lines = path.read_text(errors='replace').splitlines()
        except OSError:
            continue
        if len(lines) != 3 or not lines[1].startswith('# idv-login shortcut '):
            continue
        try:
            command = shlex.split(lines[2])
        except ValueError:
            continue
        if command[:2] != ['exec', old_launcher]:
            continue
        lines[2] = 'exec ' + shlex.join(tool_command() + command[2:])
        path.write_text('\n'.join(lines) + '\n', encoding='utf-8')


def desktop_user():
    uid = os.getuid()
    if os.geteuid() == 0 and os.environ.get("SUDO_UID"):
        uid = int(os.environ["SUDO_UID"])
    return pwd.getpwuid(uid)


def user_home():
    return Path(desktop_user().pw_dir)


def tool_command():
    root = Path(__file__).resolve().parent.parent
    launcher = root / "launch.command"
    if launcher.is_file():
        return [str(launcher)]
    if getattr(sys, "frozen", False):
        return ["/usr/bin/sudo", str(Path(sys.executable).resolve())]
    return ["/usr/bin/sudo", str(Path(sys.executable).resolve()), str(root / "src/main.py")]


def set_icon(path, icon_url="", *, project_icon=True):
    from AppKit import NSImage, NSWorkspace
    if icon_url:
        from Foundation import NSData
        from web_uimgr import _fetch_cdn_resource
        _, body, success = _fetch_cdn_resource(icon_url)
        if success and body:
            image = NSImage.alloc().initWithData_(NSData.dataWithBytes_length_(body, len(body)))
            if image is not None:
                return bool(NSWorkspace.sharedWorkspace().setIcon_forFile_options_(image, str(path), 0))
    if not project_icon:
        # Clear a previous tool icon when regenerating an old game shortcut.
        NSWorkspace.sharedWorkspace().setIcon_forFile_options_(None, str(path), 0)
        return False
    root = Path(__file__).resolve().parent.parent
    for icon in (root / "assets/icon.ico", root / "icon.ico"):
        if icon.is_file():
            image = NSImage.alloc().initWithContentsOfFile_(str(icon))
            if image is not None:
                return bool(NSWorkspace.sharedWorkspace().setIcon_forFile_options_(image, str(path), 0))
    return False


def create_shortcut(name="IDV-LOGIN", game_id="", installation_id="", *, directory=None, icon_url=""):
    """Create only our own shortcut; quote every argument, including URI values."""
    arguments = ["--open-ui"]
    identity = "tool"
    if game_id:
        values = {"game_id": game_id}
        if installation_id:
            values["installation_id"] = installation_id
        uri = "idvlogin://start?" + urlencode(values)
        arguments = ["--uri", uri]
        identity = hashlib.sha256(uri.encode()).hexdigest()[:10]
    desktop = Path(directory) if directory else user_home() / "Desktop"
    desktop.mkdir(parents=True, exist_ok=True)
    safe_name = "".join(c for c in name if c not in '/:\\' and ord(c) >= 32).strip()[:100] or "IDV-LOGIN"
    marker = f"# idv-login shortcut {identity}\n"
    body = "#!/bin/bash\n" + marker + "exec " + shlex.join(tool_command() + arguments) + '\n'
    path = desktop / (safe_name + ".command")
    suffix = 1
    while path.exists() or path.is_symlink():
        if not path.is_symlink() and marker in path.read_text(errors="replace")[:160]:
            break
        path = desktop / f"{safe_name}-{identity}-{suffix}.command"
        suffix += 1
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    owner = desktop_user()
    if os.geteuid() == 0:
        os.chown(path, owner.pw_uid, owner.pw_gid)
    try:
        icon_set = set_icon(path, icon_url, project_icon=not bool(game_id))
    except (ImportError, OSError, RuntimeError):
        icon_set = False
    return path, icon_set
