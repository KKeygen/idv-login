# SPDX-License-Identifier: GPL-3.0-or-later
"""Entry for an intact, signed Python framework plus external application code."""
import os
from pathlib import Path
import runpy
import sys

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT / "deps"), str(ROOT / "src")]
os.environ["IDV_LOGIN_ENTRY"] = str(Path(__file__).resolve())
# Some modules initialize their logger before main() selects FP_WORKDIR.
# Enter protected state before importing them (also for hotfix/download restarts).
if sys.platform == 'darwin' and sys.argv[1:] != ['--create-shortcut']:
    from macos_desktop import work_directory
    directory = work_directory()
    directory.mkdir(parents=True, exist_ok=True)
    os.chdir(directory)
import certifi
os.environ["SSL_CERT_FILE"] = certifi.where()

if sys.argv[1:] == ["--create-shortcut"]:
    from macos_desktop import create_shortcut, migrate_shortcuts
    path, icon_set = create_shortcut()
    migrate_shortcuts()
    print(f"已创建：{path}" + ("（项目图标）" if icon_set else "（图标设置未成功）"))
else:
    sys.argv[0] = str(ROOT / "src/main.py")
    runpy.run_path(sys.argv[0], run_name="__main__")
