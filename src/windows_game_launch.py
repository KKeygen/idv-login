# Copyright (c) 2026 KKeygen
# SPDX-License-Identifier: GPL-3.0-or-later
"""Windows game launch environment and isolated ShellExecute fallback."""
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys


def with_high_dpi(environment):
    """Override DPI for this launch while preserving unrelated compatibility flags."""
    result = dict(environment)
    key = next((name for name in result if name.upper() == "__COMPAT_LAYER"), "__COMPAT_LAYER")
    flags = result.get(key, "").split()
    flags = [flag for flag in flags if flag.upper() not in {
        "DPIUNAWARE", "GDIDPISCALING", "HIGHDPIAWARE",
    }]
    flags.append("HIGHDPIAWARE")
    result[key] = " ".join(flags)
    return result


def shell_execute_with_environment(game_path, arguments, directory, environment):
    """ShellExecuteEx inherits the short-lived worker's environment only."""
    if getattr(sys, "frozen", False):
        command = [os.path.abspath(sys.executable), "--shell-execute-game"]
    else:
        executable = Path(sys.executable)
        if executable.name.lower() == "pythonw.exe":
            executable = executable.with_name("python.exe")
        command = [str(executable), "-B", str(Path(__file__).resolve())]
    payload = json.dumps({"path": game_path, "arguments": arguments, "directory": directory})
    result = subprocess.run(
        command, input=payload.encode("utf-8"), env=environment,
        cwd=directory, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=False,
    )
    if result.returncode:
        raise OSError("ShellExecuteEx 辅助进程启动失败")


def _shell_execute(game_path, arguments, directory):
    from ctypes import wintypes

    class ShellExecuteInfo(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD), ("fMask", wintypes.ULONG),
            ("hwnd", wintypes.HWND), ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE), ("lpIDList", ctypes.c_void_p),
            ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD), ("hIcon", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        ]

    info = ShellExecuteInfo()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x00000100  # SEE_MASK_NOASYNC
    info.lpVerb = "open"
    info.lpFile = game_path
    info.lpParameters = arguments or None
    info.lpDirectory = directory
    info.nShow = 1  # SW_SHOWNORMAL
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    launch = shell32.ShellExecuteExW
    launch.argtypes = [ctypes.POINTER(ShellExecuteInfo)]
    launch.restype = wintypes.BOOL
    if not launch(ctypes.byref(info)):
        raise ctypes.WinError(ctypes.get_last_error())


def _read_worker_payload():
    if sys.stdin is not None:
        return sys.stdin.buffer.read()

    # A frozen GUI entry point may leave sys.stdin unset even with a pipe.
    import msvcrt
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    get_handle = kernel32.GetStdHandle
    get_handle.argtypes = [wintypes.DWORD]
    get_handle.restype = wintypes.HANDLE
    handle = get_handle(-10)  # STD_INPUT_HANDLE
    if handle in (None, ctypes.c_void_p(-1).value):
        raise OSError("ShellExecuteEx 辅助进程缺少输入管道")
    descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    with os.fdopen(descriptor, "rb") as pipe:
        return pipe.read()


def shell_execute_worker():
    if sys.platform != "win32":
        return 1
    try:
        payload = json.loads(_read_worker_payload().decode("utf-8"))
        game_path, arguments, directory = (payload[k] for k in ("path", "arguments", "directory"))
        if not all(isinstance(value, str) for value in (game_path, arguments, directory)):
            return 1
        ole32 = ctypes.WinDLL("ole32")
        initialize = ole32.CoInitializeEx
        initialize.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        initialize.restype = ctypes.c_long
        if initialize(None, 2) < 0:  # COINIT_APARTMENTTHREADED
            raise OSError("ShellExecuteEx 辅助进程 COM 初始化失败")
        try:
            _shell_execute(game_path, arguments, directory)
        finally:
            ole32.CoUninitialize()
    except Exception:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(shell_execute_worker())
