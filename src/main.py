# coding=UTF-8
"""
 Copyright (c) 2026 KKeygen

 This program is free software: you can redistribute it and/or modify
 it under the terms of the GNU General Public License as published by
 the Free Software Foundation, either version 3 of the License, or
 (at your option) any later version.

 This program is distributed in the hope that it will be useful,
 but WITHOUT ANY WARRANTY; without even the implied warranty of
 MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
 GNU General Public License for more details.

 You should have received a copy of the GNU General Public License
 along with this program. If not, see <https://www.gnu.org/licenses/>.
 """

import sys
import os

script_dir = os.path.dirname(os.path.abspath(__file__))
sys.path.append(script_dir)
if __name__ == "__main__" and sys.argv[1:] == ["--shell-execute-game"]:
    from windows_game_launch import shell_execute_worker
    raise SystemExit(shell_execute_worker())

from crash_recording import enable_crash_recording

NATIVE_CRASH_LOG_PATH = enable_crash_recording()

import argparse
import subprocess
import time
import base64


def parse_command_line_args():
    """解析命令行参数"""
    arg_parser = argparse.ArgumentParser(description="第五人格登陆助手")
    arg_parser.add_argument('--download', type=str, default="", help='下载任务文件绝对路径')
    arg_parser.add_argument('--uri', type=str, default="", help='处理 idvlogin:// URI Scheme 调用')
    arg_parser.add_argument('--open-ui', action='store_true', help='启动后直接打开渠道服管理界面')
    arg_parser.add_argument("--finish-hotfix", action="store_true", help=argparse.SUPPRESS)
    arg_parser.add_argument('--proxy-port', type=int, default=10717, help='mitmproxy 监听端口 (默认 10717)')
    arg_parser.add_argument('--debug', action='store_true', help='开发调试：使用 mitmweb 打开 Web 代理界面 (默认 http://127.0.0.1:8081/)')
    arg_parser.add_argument('--mock-version', default=None, help='源码调试时向前端模拟工具版本（默认 v6.3.3-beta，不影响更新策略）')
    return arg_parser.parse_args()


CLI_ARGS = parse_command_line_args()


import socket
import ctypes
import atexit
import requests
import requests.packages
import json
import random
import string

from envmgr import genv

# Capture the launch form before hotfix handling can request a restart.
if getattr(sys, "frozen", False):
    genv.set("TOOL_COMMAND", [sys.executable])
elif sys.platform == "darwin" and os.environ.get("IDV_LOGIN_ENTRY"):
    genv.set("TOOL_COMMAND", [sys.executable, "-I", "-B", os.environ["IDV_LOGIN_ENTRY"]])
else:
    genv.set("TOOL_COMMAND", [sys.executable, os.path.abspath(__file__)])

import hotfixmgr
import app_state
from proxy_env import set_proxy as _set_proxy, unset_proxy as _unset_proxy


# Global variable declarations
m_certmgr = None
m_proxy = None
m_cloudres=None
logger = None # Will be initialized in __main__
_console_ctrl_handler = None

# Compat mode globals
_dns_policy_mgr = None  # DnsPolicyManager instance for compat mode
_dns_server = None      # LocalDnsServer instance for compat mode


def _configured_target_domains():
    domains = [
        genv.get("DOMAIN_TARGET", "service.mkey.163.com"),
        genv.get("DOMAIN_TARGET_OVERSEA", "sdk-os.mpsdk.easebar.com"),
        genv.get("DOMAIN_TARGET_AUTH_STATUS", ""),
    ]
    return [str(domain).strip() for domain in domains if str(domain or "").strip()]


# -- 全局异常钩子 --
def _safe_exception_summary(exc_type, exc_tb, exc_value=None):
    import traceback
    frames = traceback.extract_tb(exc_tb) if exc_tb else []
    locations = [f"{os.path.basename(frame.filename)}:{frame.lineno}:{frame.name}"
                 for frame in frames]
    summary = f"{exc_type.__name__}; stack={locations}"
    # Keep the response body of an HTTP error for diagnostics.  The exception
    # text itself can contain a request URL and is intentionally not included.
    if isinstance(exc_value, requests.HTTPError) and exc_value.response is not None:
        summary += f"; HTTP status={exc_value.response.status_code} response={exc_value.response.text}"
    return summary


def _global_excepthook(exc_type, exc_value, exc_tb):
    """处理主线程中未捕获的异常"""
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_tb)
        return
    tb_str = _safe_exception_summary(exc_type, exc_tb, exc_value)
    if logger:
        logger.critical(f"未捕获的异常:\n{tb_str}")
    else:
        print(f"未捕获的异常:\n{tb_str}", file=sys.stderr)

sys.excepthook = _global_excepthook

def _threading_excepthook(args):
    """处理子线程中未捕获的异常 (Python 3.8+)"""
    if args.exc_type is SystemExit:
        return
    tb_str = _safe_exception_summary(args.exc_type, args.exc_traceback, args.exc_value)
    thread_name = args.thread.name if args.thread else "Unknown"
    if logger:
        logger.critical(f"线程 '{thread_name}' 中未捕获的异常:\n{tb_str}")
    else:
        print(f"线程 '{thread_name}' 中未捕获的异常:\n{tb_str}", file=sys.stderr)

import threading
threading.excepthook = _threading_excepthook


# ------------------------------------------------------------------
# 用户级代理环境变量管理 (Windows)
# 全局标志，防止handle_exit被多次调用
_exit_handled = False
_exit_lock = threading.Lock()
_qt_exit_request = None
_qt_exit_finished = threading.Event()

def handle_exit():
    global _exit_handled, _dns_policy_mgr, _dns_server
    with _exit_lock:
        if _exit_handled:
            return
        _exit_handled = True
    
    # Assuming logger is initialized by the time this is called via atexit or signal
    # hotfix: if user quits during countdown, persist skip permanently
    try:
        hotfixmgr.handle_exit_skip_if_active()
    except Exception:
        pass

    # mark clean exit unless already marked as crash
    try:
        if genv.get("last_run_state", "") != "crash":
            genv.set("last_run_state", "ok", True)
            genv.set("last_run_state_ts", int(time.time()), True)
    except Exception:
        pass

    if logger:
        logger.info("程序关闭，正在清理！")
    else:
        print("程序关闭，正在清理！ (logger 未初始化)")

    browser_module = sys.modules.get("browser_runtime")
    if browser_module is not None:
        try:
            browser_module.BrowserRuntime.shutdown()
        except Exception:
            if logger:
                logger.warning("独立登录窗口清理未完成")

    webview_module = sys.modules.get("webview2_host")
    if webview_module is not None:
        try:
            webview_module.shutdown_hosts()
        except Exception:
            if logger:
                logger.warning("WebView2 独立资料释放尚未确认")

    if app_state.fever_bridge is not None:
        try:
            app_state.fever_bridge.stop()
        except Exception:
            if logger:
                from logutil import safe_exception
                safe_exception(logger, "停止平台托管登录失败")
        app_state.fever_bridge = None

    if app_state.channels_helper:
        app_state.channels_helper.stop_credential_refresh()
    if app_state.channels_helper and app_state.channels_helper.db_sync:
        try:
            app_state.channels_helper.db_sync.shutdown()
        except Exception as error:
            from mpay_db_sync import log_failure
            log_failure(logger, "[mpay-db] 退出前核对账号库失败；没有据此删除账号", error)

    # 停止 mitmproxy 代理
    proxy_mgr = app_state.proxy_mgr
    if proxy_mgr:
        if logger: 
            logger.info("正在停止 mitmproxy 代理...")
        else: 
            print("正在停止 mitmproxy 代理...")
            sys.stdout.flush()
        proxy_mgr.stop()
        if logger:
            logger.info("mitmproxy 代理已停止")
        else:
            print("mitmproxy 代理已停止")
            sys.stdout.flush()

    # 兼容模式清理：停止 DNS 服务器和清理 DNS 策略
    if _dns_server:
        try:
            _dns_server.stop()
            _dns_server = None
        except Exception as e:
            if logger:
                logger.warning(f"停止 DNS 服务器失败: {e}")

    if _dns_policy_mgr:
        try:
            _dns_policy_mgr.cleanup()
            _dns_policy_mgr = None
        except Exception as e:
            if logger:
                logger.warning(f"清理 DNS 策略失败: {e}")

    # 清理自定义 DNS 缓存
    try:
        from mitm_proxy import clear_custom_dns, cleanup_compat_loopback
        clear_custom_dns()
        cleanup_compat_loopback()
    except Exception:
        pass

    # 恢复代理设置（Windows 环境变量 / macOS networksetup / Linux gsettings）
    try:
        if logger:
            logger.info("正在恢复代理设置...")
        _unset_proxy()
        if logger:
            logger.info("代理设置已恢复")
    except Exception as e:
        if logger:
            logger.warning(f"恢复代理设置失败: {e}")
            import traceback
            logger.debug("异常详情已省略")

    # 注销 URI Scheme（减少痕迹）
    try:
        if logger:
            logger.info("正在注销 URI Scheme...")
        from uri_scheme import unregister_uri_scheme
        unregister_uri_scheme()
        if logger:
            logger.info("URI Scheme 已注销")
    except Exception as e:
        if logger:
            logger.warning(f"注销 URI Scheme 失败: {e}")
            import traceback
            logger.debug("异常详情已省略")
    print("再见!")

def handle_update():
    version = str(genv.get("VERSION", "") or "").strip().lower()
    if not version or "dev" in version or "main" in version:
        print("【在线更新】当前版本为开发版本，更新功能已关闭。")
        return
    from update_version import is_newer_release

    newer = is_newer_release(genv.get("VERSION"), genv.get("CLOUD_VERSION"))
    if newer is None:
        print("【在线更新】版本格式无法识别，跳过更新检查。")
        return
    if not newer:
        print("【在线更新】当前版本不低于云端版本。")
        return
    # 延后导入：避免在工作目录切换前导入 cloudRes/logutil 导致 log.txt 写入启动目录（如 bat 文件夹）
    from cloudRes import CloudRes

    from PyQt6.QtWidgets import QDialog
    from native_ui.dialogs import MessageBox as QMessageBox
    from updater_dialog import UpdateDialog, web_url

    ignoredVersions=genv.get("ignoredVersions",[])
    if not genv.get("CLOUD_VERSION") in ignoredVersions:
        print(f"【在线更新】工具有新版本：{genv.get('CLOUD_VERSION')}。")
        cloud = CloudRes()
        dialog = UpdateDialog(
            genv.get("VERSION"), genv.get("CLOUD_VERSION"),
            html=cloud.local_data.get("detail_html", ""), markdown=cloud.get_detail(),
            download_url=cloud.get_downloadUrl(), critical=cloud.is_update_critical(),
        )
        result = dialog.exec()
        if dialog.ignore_version:
            print(f"【在线更新】用户选择忽略版本{genv.get('CLOUD_VERSION')}。")
            ignoredVersions.append(genv.get("CLOUD_VERSION"))
            genv.set("ignoredVersions", ignoredVersions, True)

        def go_to_update():
            url = web_url(cloud.get_downloadUrl())
            import webbrowser
            try:
                opened = url.isValid() and webbrowser.open(url.toString())
            except (webbrowser.Error, OSError):
                opened = False
            if not opened:
                QMessageBox.warning(None, "无法打开更新页面", "下载地址不可用，或系统浏览器未能打开。请稍后重试。")
                return
            QMessageBox.information(None, "提示", "请按照打开的网页指引下载更新。\n程序将自动退出。")
            sys.exit(0)
        if result == QDialog.DialogCode.Accepted:
            go_to_update()
        else:
            if CloudRes().is_update_critical():
                info_box = QMessageBox()
                info_box.setWindowTitle("提示")
                info_box.setText("本次更新为安全相关更新，为了保护你的账号安全，请及时更新。")
                update_btn = info_box.addButton("现在更新", QMessageBox.ButtonRole.AcceptRole)
                remind_btn = info_box.addButton("我知道了，下次提醒我", QMessageBox.ButtonRole.RejectRole)
                update_btn.setEnabled(dialog.update_button.isEnabled())
                info_box.setDefaultButton(update_btn if update_btn.isEnabled() else remind_btn)
                info_box.exec()
                if info_box.clickedButton() == update_btn:
                    go_to_update()
                else:
                    # 用户选择下次提醒，什么都不做
                    pass
            return
    else:
        print(f"【在线更新】检测到新版本{genv.get('CLOUD_VERSION')}，但已被用户永久跳过。")
        return

def _run_qt_main_loop(app):
    global _qt_exit_request
    from PyQt6.QtCore import QMetaObject, Qt

    def request_exit():
        QMetaObject.invokeMethod(app, "quit", Qt.ConnectionType.QueuedConnection)

    app.aboutToQuit.connect(handle_exit)
    app.setProperty("_main_loop_running", True)
    _qt_exit_finished.clear()
    _qt_exit_request = request_exit
    try:
        return app.exec()
    finally:
        _qt_exit_finished.set()
        _qt_exit_request = None


def ctrl_handler(ctrl_type):
    request_exit = _qt_exit_request
    if ctrl_type == 2 and request_exit is not None:  # CTRL_CLOSE_EVENT
        try:
            request_exit()
        except RuntimeError:
            # Qt can already be leaving its event loop.
            pass
        # Windows may terminate the process as soon as this handler returns.
        # Leave headroom under the default five-second console-close deadline.
        _qt_exit_finished.wait(4.5)
        return True

    if ctrl_type in (0, 1, 2, 5, 6):
        handle_exit()
        # 强制结束进程，防止主线程阻塞在 Qt 事件循环 (app.exec()) 中导致程序假死
        # 等待足够时间以确保清理操作（NRPT 规则删除、WM_SETTINGCHANGE 广播等）完成
        import time, os
        time.sleep(3.0)
        os._exit(0)
        return True
    return True


def initialize():
    # if we don't have enough privileges, relaunch as administrator
    if sys.platform=='win32':
        if ctypes.windll.shell32.IsUserAnAdmin() == 0:
            # 获取正确的可执行文件路径
            if getattr(sys, 'frozen', False):
                # 如果是PyInstaller打包的exe文件，使用sys.argv[0]
                executable = sys.argv[0]
            else:
                # 如果是Python脚本，使用sys.executable
                executable = sys.executable
            
            # 解决含空格的目录，准备命令行参数
            # 对于exe文件，不需要包含sys.argv[0]在参数中
            if getattr(sys, 'frozen', False):
                # exe文件：只传递从argv[1]开始的参数
                args = sys.argv[1:] if len(sys.argv) > 1 else []
                argvs = [f'"{arg}"' for arg in args]
            else:
                # Python脚本：需要传递完整的argv，argv[0] 转为绝对路径
                abs_argv0 = os.path.abspath(sys.argv[0])
                argvs = [f'"{abs_argv0}"'] + [f'"{a}"' for a in sys.argv[1:]]
            
            ctypes.windll.shell32.ShellExecuteW(
                None, "runas", executable, " ".join(argvs), script_dir, 1
            )
            sys.exit()
    else:
        #check if we have root privileges
        if os.geteuid() != 0:
            print("sudo required.")
            sys.exit(1)
    #全局变量声明
    global m_certmgr, m_proxy, m_cloudres

        # initialize workpath
    if not os.path.exists(genv.get("FP_WORKDIR")):
        os.mkdir(genv.get("FP_WORKDIR"))
    os.chdir(os.path.join(genv.get("FP_WORKDIR")))


    # initialize the global vars at first
    # 全局禁用 requests 库的环境变量代理 (HTTP_PROXY 等),
    # 防止本工具设置的系统代理影响 Python 侧的 HTTP 请求
    import requests as _requests_mod
    _orig_session_init = _requests_mod.Session.__init__

    def _no_trust_env_init(self, *a, **kw):
        _orig_session_init(self, *a, **kw)
        self.trust_env = False

    _requests_mod.Session.__init__ = _no_trust_env_init
    if sys.platform != "win32":
        os.environ["QTWEBENGINE_DISABLE_SANDBOX"] = "1"
    genv.set("DOMAIN_TARGET", "service.mkey.163.com")
    genv.set("DOMAIN_TARGET_OVERSEA","sdk-os.mpsdk.easebar.com")
    genv.set("DOMAIN_TARGET_AUTH_STATUS", "mgbsdk.matrix.netease.com")
    genv.set("COMPAT_LISTEN_HOST", "127.0.0.2" if sys.platform == "darwin" else "127.0.0.1")
    genv.set("COMPAT_UI_ORIGIN", "https://127.0.0.2" if sys.platform == "darwin" else "https://localhost")
    genv.set("FP_FAKE_DEVICE", os.path.join(genv.get("FP_WORKDIR"), "fakeDevice.json"))
    genv.set("FP_WEBCERT", os.path.join(genv.get("FP_WORKDIR"), "domain_cert_4.pem"))
    genv.set("FP_WEBKEY", os.path.join(genv.get("FP_WORKDIR"), "domain_key_4.pem"))
    genv.set("FP_CACERT", os.path.join(genv.get("FP_WORKDIR"), "root_ca_oversea_0213.pem"))
    genv.set("FP_CHANNEL_RECORD", os.path.join(genv.get("FP_WORKDIR"), "channels-v2.json"))
    genv.set("CHANNEL_ACCOUNT_SELECTED", "")
    genv.set("GLOB_LOGIN_PROFILE_PATH", os.path.join(genv.get("FP_WORKDIR"), "profile"))
    genv.set("GLOB_LOGIN_CACHE_PATH", os.path.join(genv.get("FP_WORKDIR"), "cache"))
    genv.set("SCRIPT_DIR", os.path.dirname(os.path.abspath(__file__)))
    CloudPaths = [
        "https://git.snakekiss.com/keygen/idv-login/raw/branch/main/assets/cloudRes.json",
        "https://git.keygen.eu.org/keygen/idv-login/raw/branch/main/assets/cloudRes.json",
        "https://gitee.com/opguess/idv-login/raw/main/assets/cloudRes.json",
        "https://cdn.jsdelivr.net/gh/KKeygen/idv-login@main/assets/cloudRes.json",
        "https://raw.githubusercontent.com/KKeygen/idv-login/refs/heads/main/assets/cloudRes.json",
        "https://gh-proxy.org/https://raw.githubusercontent.com/KKeygen/idv-login/refs/heads/main/assets/cloudRes.json",
        "https://gh.monlor.com/https://raw.githubusercontent.com/KKeygen/idv-login/refs/heads/main/assets/cloudRes.json",
        "https://hk.gh-proxy.org/https://raw.githubusercontent.com/KKeygen/idv-login/refs/heads/main/assets/cloudRes.json",
    ]

    # 无版本信息时：优先使用本地 assets\cloudRes.json；仅当本地不存在时才使用云端
    try:
        version = genv.get("VERSION", "")
        version_missing = (not isinstance(version, str)) or (not version.strip())
        if version_missing:
            local_cloudres_path = os.path.normpath(
                os.path.join(genv.get("SCRIPT_DIR") or script_dir, "..", "assets", "cloudRes.json")
            )
            if os.path.exists(local_cloudres_path):
                try:
                    with open(local_cloudres_path, "rb") as f:
                        payload = f.read()
                    from cloud_signature import verify_cloud_config
                    if not verify_cloud_config(payload):
                        raise ValueError("本地云配置签名无效")
                    local_cloudres = {"payload": base64.b64encode(payload).decode('ascii')}
                    cache_path = os.path.join(genv.get("FP_WORKDIR"), "cache.signed.json")
                    from secure_write import write_json_restricted
                    write_json_restricted(cache_path, local_cloudres)
                    CloudPaths = []
                    print("【云端配置】未检测到版本信息，已使用本地 assets\\cloudRes.json。")
                except Exception as e:
                    print(f"【云端配置】读取本地 assets\\cloudRes.json 失败，将继续使用云端配置: {e}")
            else:
                print("【云端配置】未检测到版本信息，且本地 assets\\cloudRes.json 不存在，将使用云端配置。")
    except Exception:
        pass

    # handle exit
    atexit.register(handle_exit)

    from cloudRes import CloudRes
    m_cloudres=CloudRes(CloudPaths,genv.get('FP_WORKDIR'))
    m_cloudres.update_cache_if_needed()
    app_state.cloud_res = m_cloudres
    genv.set("CLOUD_VERSION",m_cloudres.get_version())
    genv.set("CLOUD_ANNO",m_cloudres.get_announcement())
    m_cloudres.start_dynamic_game_catalog_update()

    # disable warnings for requests
    requests.packages.urllib3.disable_warnings()



    if not os.path.exists(genv.get("FP_FAKE_DEVICE")):
        udid = "".join(random.choices(string.hexdigits, k=16))
        sdkDevice = {
            "device_model": "M2102K1AC",
            "os_name": "android",
            "os_ver": "12",
            "udid": udid,
            "app_ver": "157",
            "imei": "".join(random.choices(string.digits, k=15)),
            "country_code": "CN",
            "is_emulator": 0,
            "is_root": 0,
            "oaid": "",
        }
        from secure_write import write_json_restricted
        write_json_restricted(genv.get("FP_FAKE_DEVICE"), sdkDevice)
    else:
        with open(genv.get("FP_FAKE_DEVICE"), "r", encoding="utf-8") as f:
            sdkDevice = json.load(f)
    app_state.fake_device = sdkDevice
    
    if not os.path.exists(genv.get("GLOB_LOGIN_PROFILE_PATH")):
        os.makedirs(genv.get("GLOB_LOGIN_PROFILE_PATH"))
    
    from certmgr import certmgr
    
    
    from channelmgr import ChannelManager
    m_certmgr = certmgr()
    # Proxy manager is created later during setup_network_proxy()
    m_proxy = None
    # 账号迁移必须早于首次加载；其余一次性任务保持原来的启动顺序。
    from run_once import migrate_channel_records
    migrate_channel_records()
    app_state.channels_helper = ChannelManager()

    logger.info("初始化原生界面" if sys.platform == "win32" else "初始化内置浏览器")
    os.environ.pop('QT_QPA_PLATFORM_PLUGIN_PATH', None)
    os.environ.pop('QT_PLUGIN_PATH', None)
    os.environ.pop('LD_LIBRARY_PATH', None)   # Linux/macOS 下动态库搜索路径
    # 移除进程环境中的代理变量，防止 QtWebEngine (Chromium 子进程) 继承后
    # 将 OAuth 登录页面等 HTTPS 流量路由到 mitmproxy 导致加载失败。
    # 游戏子进程通过 mitm_proxy.get_proxy_env() 获取独立的代理配置。
    for _pvar in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy",
                  "NO_PROXY", "no_proxy"):
        os.environ.pop(_pvar, None)
    if sys.platform != "win32":
        _chromium_flags = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
        if "--no-proxy-server" not in _chromium_flags:
            os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = (
                (_chromium_flags + " " if _chromium_flags else "") + "--no-proxy-server"
            )
        from PyQt6.QtNetwork import QNetworkProxyFactory, QNetworkProxy
    from PyQt6.QtWidgets import QApplication
    from uimgr import (
        configure_application_icon,
        configure_windows_app_identity,
        register_url_scheme,
    )
    # Register custom URL schemes before creating QApplication
    register_url_scheme()
    configure_windows_app_identity()

    argv = sys.argv if sys.argv else ["idv-login"]
    app = QApplication(argv)
    configure_application_icon(app)
    app_state.app = app
    # 初始化主线程调度器，必须在 app 设置后、其他线程启动前调用
    app_state._ensure_invoker()

    # 关闭所有窗口后不退出应用 —— 本工具是后台代理服务，应持续运行。
    app.setQuitOnLastWindowClosed(False)
    # 标记主事件循环即将运行，让 WebBrowser.run() 使用局部 QEventLoop
    # 而非再次调用 app.exec()。否则登录窗口关闭时 cleanup() 会调用
    # app.quit() 导致整个应用退出，管理页面无法收到登录结果。
    app.setProperty("_main_loop_running", True)

    # 显式告知 Qt (及其内嵌 Chromium) 不使用任何代理。
    # Qt 文档: "If QNetworkProxy::applicationProxy is set, it will also be
    # used for Qt WebEngine." 这是控制 Chromium 代理行为的官方 API。
    if sys.platform != "win32":
        QNetworkProxyFactory.setUseSystemConfiguration(False)
        QNetworkProxy.setApplicationProxy(
            QNetworkProxy(QNetworkProxy.ProxyType.NoProxy)
        )

    if genv.get(f"{genv.get('VERSION')}_first_use",True):
        # 记录安装根目录
        record_install_root()
        #该版本首次使用会弹出教程
        #import webbrowser
        #url=CloudRes().get_guideUrl()
        #genv.set("httpdns_blocking_enabled",False,True)
        #webbrowser.open(url)
        genv.set(f"{genv.get('VERSION')}_first_use",False,True)
        from hostmgr import hostmgr
        try:
            h_mgr=hostmgr()
            if h_mgr.isExist(genv.get("DOMAIN_TARGET")):
                logger.warning(f"Hosts文件中已存在{genv.get('DOMAIN_TARGET')}的记录，正在尝试删除旧记录...")
                h_mgr.remove(genv.get("DOMAIN_TARGET"))
            if h_mgr.isExist(genv.get("DOMAIN_TARGET_OVERSEA")):
                logger.warning(f"Hosts文件中已存在{genv.get('DOMAIN_TARGET_OVERSEA')}的记录，正在尝试删除旧记录...")
                h_mgr.remove(genv.get("DOMAIN_TARGET_OVERSEA"))
        except Exception as e:
            logger.error(f"删除可能存在的旧Hosts记录失败: {e}")
        
        # v6.0.0 新增：首次启动时清理孤立的 weblogin profile/cache 文件夹
        try:
            from channelmgr import ChannelManager
            channel_mgr = ChannelManager()
            channel_mgr.cleanup_orphaned_weblogin_profiles()
        except Exception as e:
            logger.error(f"清理孤立 weblogin profile/cache 失败: {e}")
        
        #from gamemgr import GameManager
        #try:
        #    game_mgr = GameManager()
        #    for game in game_mgr.games.values():
        #        logger.info(f"新建快捷方式: {game.path}")
        #        game.create_tool_launch_shortcut(game.path or "")
                
        #except Exception as e:
        #    logger.error(f"首次使用创建快捷方式失败: {e}")
            
    from run_once import run_once
    try:
        run_once()
    except Exception as e:
        logger.error(f"运行一次性任务失败: {e}")
    #如果是windows，清空DNS缓存
    #if sys.platform=='win32':
    #    subprocess.call(
    #        "ipconfig /flushdns",
    #        shell=True,
    #        stdout=subprocess.DEVNULL,
    #        stderr=subprocess.DEVNULL,
    #    )

def welcome():
    print(f"[+] 欢迎使用第五人格登陆助手 {genv.get('VERSION')}!")
    print(" - 官方项目地址 : https://github.com/KKeygen/idv-login/")
    print(" - 如果你的这个工具不能用了，请前往仓库检查是否有新版本发布或加群询问！")
    print(" - 本程序使用GNU GPLv3协议开源，完全免费，严禁倒卖！")
    print(" - This program is free software: you can redistribute it and/or modify")
    print(" - it under the terms of the GNU General Public License as published by")
    print(" - the Free Software Foundation, either version 3 of the License, or")
    print(" - (at your option) any later version.")
def handle_announcement():
    if genv.get("CLOUD_ANNO")!="":
        print(f"【公告】{genv.get('CLOUD_ANNO')}")
def cloudBuildInfo():
    genv.set("VERSION", "")
    try:
        from buildinfo import BUILD_INFO,VERSION
        message=BUILD_INFO
        genv.set("VERSION",VERSION)
        print(f"构建信息：{message}。如需校验此版本是否被篡改，请前往官方项目地址。")
    except:
        print("警告：没有找到校验信息，请不要使用本工具，以免被盗号。")

def prepare_platform_workdir():
    if sys.platform=='win32':
        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.GetStdHandle.restype = ctypes.c_void_p
        kernel32.GetConsoleMode.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint),
        ]
        kernel32.SetConsoleMode.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        HandlerRoutine = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_uint)
        global _console_ctrl_handler
        _console_ctrl_handler = HandlerRoutine(ctrl_handler)
        kernel32.SetConsoleCtrlHandler(_console_ctrl_handler, True)
        kernel32.SetConsoleMode(kernel32.GetStdHandle(-10), (0x4|0x80|0x20|0x2|0x10|0x1|0x00|0x100))
        # ENABLE_VIRTUAL_TERMINAL_PROCESSING belongs to the output handles.
        # Preserve their existing modes and only add ANSI support.
        for std_handle_id in (-11, -12):
            output_handle = kernel32.GetStdHandle(std_handle_id)
            output_mode = ctypes.c_uint()
            if output_handle and kernel32.GetConsoleMode(
                output_handle, ctypes.byref(output_mode)
            ):
                kernel32.SetConsoleMode(output_handle, output_mode.value | 0x0004)
        genv.set("FP_WORKDIR", os.path.join(os.environ["PROGRAMDATA"], "idv-login"))
    elif sys.platform=='darwin':
        setup_signal_handlers()
        from macos_desktop import work_directory
        mac_workdir = work_directory()
        genv.set("FP_WORKDIR", str(mac_workdir))
        os.environ["PROGRAMDATA"] = str(mac_workdir.parent)
    elif sys.platform=='linux':
        setup_signal_handlers()
        home = os.path.expanduser("~")
        genv.set("FP_WORKDIR", os.path.join(home, ".idv-login"))
        os.environ["PROGRAMDATA"] = genv.get("FP_WORKDIR")





def setup_work_directory():
    """设置和创建工作目录"""
    # 确保工作目录存在，使用makedirs可以创建多级目录
    if not os.path.exists(genv.get("FP_WORKDIR")):
        try:
            os.makedirs(genv.get("FP_WORKDIR"), exist_ok=True)
        except Exception as e:
            print(f"创建工作目录失败: {e}")
            # 如果无法创建标准目录，则尝试使用当前目录
            genv.set("FP_WORKDIR", os.path.join(os.getcwd(), "idv-login"))
            os.makedirs(genv.get("FP_WORKDIR"), exist_ok=True)
    
    # 切换到工作目录
    try:
        os.chdir(genv.get("FP_WORKDIR"))
        print(f"已将工作目录设置为 -> {genv.get('FP_WORKDIR')}")
    except Exception as e:
        print(f"切换到工作目录失败: {e}")

def record_install_root():
    try:
        install_root = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir))
        program_data = os.environ.get("PROGRAMDATA", "")
        if not program_data:
            return
        flag_dir = os.path.join(program_data, "idv-login")
        os.makedirs(flag_dir, exist_ok=True)
        flag_path = os.path.join(flag_dir, "install_root.flag")
        with open(flag_path, "w", encoding="utf-8") as f:
            f.write(install_root)
    except Exception:
        pass

def _encode_download_path(path):
    if not path:
        return ""
    if sys.platform == "win32":
        path = path.replace("/", "\\")
    return base64.b64encode(path.encode("utf-8")).decode("utf-8")

def _encode_repair_list_path(path):
    if not path:
        return ""
    from pathlib import PureWindowsPath
    if not PureWindowsPath(path).is_absolute():
        path = os.path.abspath(path)
    path = path.replace("\\", "/")
    return base64.b64encode(path.encode("utf-8")).decode("utf-8")


def _download_core_log_path(game_id="", installation_id=""):
    log_dir = os.path.join(
        genv.get("FP_WORKDIR", os.getcwd()),
        "download-core-logs",
    )
    os.makedirs(log_dir, exist_ok=True)
    identity = f"{game_id}_{installation_id}" or "unknown"
    safe_identity = "".join(
        char if char.isalnum() or char in ("-", "_") else "_"
        for char in identity
    ).strip("_") or "unknown"
    stamp = int(time.time() * 1000)
    return os.path.join(
        log_dir,
        f"download_core_{safe_identity}_{stamp}_{os.getpid()}.log",
    )


_download_status_lock = threading.Lock()


def _write_download_status(status_file, values):
    if not status_file:
        return
    try:
        with _download_status_lock:
            current = {}
            try:
                with open(status_file, "r", encoding="utf-8") as status_handle:
                    current = json.load(status_handle)
            except (FileNotFoundError, OSError, ValueError, TypeError):
                current = {}
            if not isinstance(current, dict):
                current = {}
            current.update(values)
            current["updated_at"] = int(time.time())
            temp_file = status_file + ".tmp"
            with open(temp_file, "w", encoding="utf-8") as status_handle:
                json.dump(current, status_handle, ensure_ascii=False)
            os.replace(temp_file, status_file)
    except Exception:
        # Progress reporting must never terminate the download itself.
        pass

def handle_download_task(task_file_path):
    if not task_file_path:
        print("缺少下载任务文件路径")
        return False
    task_file_path = os.path.abspath(task_file_path)
    if not os.path.exists(task_file_path):
        print(f"下载任务文件不存在: {task_file_path}")
        return False
    prepare_platform_workdir()
    setup_work_directory()
    from logutil import setup_logger, safe_exception
    logger_local = setup_logger()
    try:
        with open(task_file_path, "r", encoding="utf-8") as f:
            task_data = json.load(f)
    except Exception:
        safe_exception(logger_local, '读取下载任务文件失败')
        return False
    download_root = task_data.get("download_root", "")
    game_id = task_data.get("game_id", "")
    installation_id = task_data.get("installation_id", "")
    version_code = task_data.get("version_code", "")
    distribution_id = int(task_data.get("distribution_id", -1))
    content_id = task_data.get("content_id")
    oversea = bool(task_data.get("oversea", False))
    original_version = task_data.get("original_version", "")
    repair_list_path = task_data.get("repair_list_path", "")
    progress_file = task_data.get("progress_file", "")
    control_file = task_data.get("control_file", "")
    start_args = task_data.get("start_args", "")
    is_update = task_data.get("is_update", False)
    result = False
    post_update_actions = None
    ui_server_thread = None
    core_error = ""
    _write_download_status(progress_file, {
        "status": "pending",
        "phase": "preparing",
        "progress_percent": 0,
    })
    try:
        if content_id and distribution_id != -1 and download_root:
            from download_binary import allocate_ipc_ports, ensure_binary, main_ui_server

            core_directory = os.getcwd()
            if sys.platform == "darwin":
                from macos_wine import _make_user_directory, user_home
                core_directory = str(_make_user_directory(user_home() / "Library/Application Support/idv-login/wine-download-core"))
            if ensure_binary(core_directory):
                heartbeat_port, progress_port = allocate_ipc_ports()
                stop_event = threading.Event()
                topic_bytes = str(content_id).encode("utf-8")

                def publish_progress(event):
                    nonlocal core_error
                    if event.get("success") is False:
                        core_error = str(event.get("error") or "下载失败")
                    _write_download_status(progress_file, event)

                ui_server_thread = threading.Thread(
                    target=main_ui_server,
                    daemon=True,
                    kwargs={
                        "topic": topic_bytes,
                        "sub_port": heartbeat_port,
                        "pub_port": progress_port,
                        "stop_event": stop_event,
                        "on_event": publish_progress,
                        "control_file": control_file,
                    }
                )
                ui_server_thread.start()
                # 给 IPC 监听留出原有的启动时间。
                time.sleep(5)
                if repair_list_path:
                    scene = 3
                elif is_update:
                    scene = 2
                else:
                    scene = 1
                wine_runtime = task_data.get("macos_wine")
                core_download_root = download_root
                core_repair_path = repair_list_path
                if sys.platform == "darwin":
                    from macos_wine import windows_path
                    if not isinstance(wine_runtime, dict):
                        raise ValueError("该安装缺少 Wine 运行时，请通过 Wine 向导重新导入")
                    core_download_root = windows_path(wine_runtime, download_root)
                    if repair_list_path:
                        core_repair_path = windows_path(wine_runtime, repair_list_path)
                download_cmd = [
                    os.path.join(core_directory, "downloadIPC.exe"),
                    f"--gameid:{distribution_id}",
                    f"--env:live",
                    f"--oversea:{1 if oversea else 0}",
                    f"--scene:{scene}",
                    f"--rateLimit:0",
                    f"--channel:platform",
                    f"--locale:zh_Hans",
                    f"--isSSD:1",
                    f"--isRepairMode:{int(bool(repair_list_path))}",
                    f"--contentid:{content_id}",
                    f"--subport:{heartbeat_port}",
                    f"--pubport:{progress_port}",
                    f"--path:{_encode_download_path(core_download_root)}",
                ]
                if repair_list_path:
                    download_cmd.append(f"--repairListPath:{_encode_repair_list_path(core_repair_path)}")
                if version_code:
                    download_cmd.append(f"--targetVersion:{version_code}")
                download_cmd.append(f"--originVersion:{original_version or ''}")
                core_log_path = _download_core_log_path(game_id, installation_id)
                _write_download_status(progress_file, {
                    "core_log_path": core_log_path,
                })
                creationflags = (
                    getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    if sys.platform == "win32"
                    else 0
                )
                logger_local.info("下载核心输出日志已创建")
                with open(core_log_path, "ab", buffering=0) as core_log:
                    if sys.platform == "darwin":
                        from macos_wine import command_options
                        download_cmd, wine_options = command_options(
                            wine_runtime, download_cmd[0], download_cmd[1:], cwd=core_directory,
                        )
                    else:
                        wine_options = {}
                    download_process = subprocess.Popen(
                        download_cmd, **wine_options,
                        stdin=subprocess.DEVNULL,
                        stdout=core_log,
                        stderr=subprocess.STDOUT,
                        creationflags=creationflags,
                    )
                    exit_code = download_process.wait()
                result = exit_code == 0 and not core_error

        if result and game_id and version_code:
            from gamemgr import GameManager

            game_mgr = GameManager()
            game = game_mgr.get_game(game_id)
            installation = game.get_installation(installation_id) if game else None
            result = False
            if installation is None:
                logger_local.error(
                    f"下载完成但安装记录不存在，拒绝覆盖其他安装: {installation_id}"
                )
            elif installation.distribution_id not in (-1, distribution_id):
                logger_local.error(
                    "下载结果与安装记录分发不匹配，拒绝回写: "
                    f"installation={installation.distribution_id}, task={distribution_id}"
                )
            elif os.path.normcase(
                os.path.realpath(game.get_root_path(installation_id))
            ) != os.path.normcase(os.path.realpath(download_root)):
                logger_local.error("下载期间安装根目录已变更，拒绝执行收尾和回写")
                core_error = "安装根目录已变更，请重新发起更新"
            else:
                if is_update:
                    from install_actions import apply_post_update_actions

                    post_update_actions = apply_post_update_actions(
                        download_root, task_data.get("install_script"), logger_local
                    )
                installation.installed_version = version_code
                installation.distribution_id = distribution_id
                installation.content_id = content_id
                installation.source = "download"
                installation.startup_args = start_args or installation.startup_args
                installation.updated_at = int(time.time())
                if not installation.write_marker(game_id):
                    logger_local.warning("下载完成，但写入安装标记文件失败")
                game.should_auto_start = True
                game_mgr._save_games()
                print(f"下载任务完成，准备创建游戏启动快捷方式，启动参数: {start_args}")
                game.create_tool_launch_shortcut(
                    installation.path, installation.installation_id
                )
                result = True

        if ui_server_thread is not None:
            stop_event.set()
            ui_server_thread.join(timeout=2)
        for path, kind, allow_missing in (
            (task_file_path, "任务", False),
            (control_file, "控制", True),
        ):
            if not path:
                continue
            try:
                os.remove(path)
            except Exception as error:
                if not (allow_missing and isinstance(error, FileNotFoundError)):
                    safe_exception(logger_local, f"删除下载{kind}文件失败")
        try:
            if download_root and os.path.exists(download_root):
                download_root = os.path.abspath(download_root)
                opener = {"darwin": "open", "linux": "xdg-open"}.get(sys.platform)
                if sys.platform == "win32" and not result:
                    logger_local.info(f"下载任务失败，请检查日志。如需重新下载，请重新发起下载任务。下载目录: {download_root}")
                    opener = "explorer"
                if opener:
                    subprocess.Popen([opener, download_root])
        except Exception:
            safe_exception(logger_local, '打开下载目录失败')
        _write_download_status(progress_file, {
            "status": "done",
            "success": bool(result),
            "phase": "finished" if result else "failed",
            "progress_percent": 100 if result else 0,
            "error": "" if result else (core_error or "下载核心异常退出"),
            "game_id": game_id,
            "installation_id": installation_id,
            "distribution_id": distribution_id,
            "target_version": version_code,
            "content_id": content_id,
            "post_update_actions": post_update_actions,
        })
        return result
    except Exception as e:
        safe_exception(logger_local, '下载任务执行失败')
        _write_download_status(progress_file, {
            "status": "done",
            "success": False,
            "phase": "failed",
            "error": str(e),
        })
        return False
    finally:
        if ui_server_thread is not None:
            stop_event.set()
            if ui_server_thread.is_alive():
                ui_server_thread.join(timeout=2)

def cleanup_expired_certificates():
    """清理过期的证书文件"""
    from mitm_proxy import MitmProxyManager

    # 检查证书是否过期
    web_cert_expired = m_certmgr.is_certificate_expired(genv.get("FP_WEBCERT"))
    ca_cert_expired = m_certmgr.is_certificate_expired(genv.get("FP_CACERT"))

    if web_cert_expired or ca_cert_expired:
        logger.info("一个或多个证书已过期或不存在，正在重新生成...")
        confdir = MitmProxyManager.get_confdir()
        # 删除旧证书文件（如果存在）
        cert_files = [
            (genv.get("FP_WEBCERT"), "网站证书"),
            (genv.get("FP_WEBKEY"), "网站密钥"),
            (genv.get("FP_CACERT"), "CA证书"),
            (os.path.join(confdir, "mitmproxy-ca.pem"), "mitmproxy CA密钥+证书"),
            (os.path.join(confdir, "mitmproxy-ca-cert.pem"), "mitmproxy CA证书"),
        ]
        
        for cert_path, cert_name in cert_files:
            if cert_path and os.path.exists(cert_path):
                os.remove(cert_path)
                logger.info(f"已删除旧的{cert_name}")
    
    return web_cert_expired, ca_cert_expired


def generate_certificates_if_needed():
    """检查并生成必要的证书文件, 同时为 mitmproxy 准备 CA 密钥+证书。

    CA 私钥保存在 mitmproxy confdir 内部的 ``mitmproxy-ca.pem`` 中，
    并通过文件系统权限限制只允许当前用户读取。公钥证书导出到
    ``FP_CACERT`` 并导入系统根证书存储。
    """
    from mitm_proxy import MitmProxyManager
    from cryptography.hazmat.primitives import serialization

    web_cert_expired, ca_cert_expired = cleanup_expired_certificates()

    confdir = MitmProxyManager.get_confdir()
    os.makedirs(confdir, exist_ok=True)
    mitm_ca_pem = os.path.join(confdir, "mitmproxy-ca.pem")
    mitm_ca_cert_pem = os.path.join(confdir, "mitmproxy-ca-cert.pem")

    need_regen = (
        not os.path.exists(genv.get("FP_CACERT"))
        or not os.path.exists(mitm_ca_pem)
        or not os.path.exists(mitm_ca_cert_pem)
        or web_cert_expired
        or ca_cert_expired
    )

    if need_regen:
        logger.info("正在生成必要的证书文件...")

        ca_key = m_certmgr.generate_private_key(bits=2048)
        ca_cert = m_certmgr.generate_ca(ca_key)
        m_certmgr.export_cert(genv.get("FP_CACERT"), ca_cert)

        # ── 保存 CA 私钥+证书供 mitmproxy 使用 ──
        key_pem = ca_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
        cert_pem = ca_cert.public_bytes(serialization.Encoding.PEM)

        # mitmproxy-ca.pem = key + cert (mitmproxy 需要)
        # 使用 os.open 以限制权限创建文件 (避免短暂的权限窗口)
        from secure_write import write_file_restricted
        write_file_restricted(mitm_ca_pem, key_pem + cert_pem)
        # mitmproxy-ca-cert.pem = cert only (公钥，无需限制权限)
        with open(mitm_ca_cert_pem, "wb") as f:
            f.write(cert_pem)

        # ── 生成服务器证书 (仍用于某些内部流程) ──
        srv_key = m_certmgr.generate_private_key(bits=2048)
        srv_cert = m_certmgr.generate_cert(
            [*_configured_target_domains(), "localhost"], srv_key, ca_cert, ca_key,
        )
        m_certmgr.export_cert(genv.get("FP_WEBCERT"), srv_cert)
        m_certmgr.export_key(genv.get("FP_WEBKEY"), srv_key)
    else:
        logger.info("证书已存在且有效，跳过生成。")

    if not m_certmgr.ensure_root_installed(genv.get("FP_CACERT")):
        logger.error("导入或检查CA证书失败!")
        if sys.platform == 'win32':
            os.system("pause")
        else:
            input("导入或检查CA证书失败，请按回车键退出。")
        sys.exit(-1)
    if need_regen:
        logger.info("证书初始化成功!")


def setup_network_proxy(proxy_port):
    """Set up the mitmproxy-based network proxy.

    Supports three modes:
    - "global": Sets system-level HTTP_PROXY/HTTPS_PROXY environment variables
    - "process": Sets proxy variables only for game subprocess
    - "compat": Uses DNS hijacking (NRPT/Hosts) + local DNS server + mitmproxy reverse proxy

    In compat mode, the workflow is:
    1. Redirect target domains to COMPAT_LISTEN_HOST through NRPT or Hosts
    2. When using NRPT, serve DNS on 127.0.0.1:53 with COMPAT_LISTEN_HOST replies
    3. Start mitmproxy in reverse proxy mode on port 443 to handle incoming HTTPS requests
    """
    global m_proxy, _dns_policy_mgr, _dns_server

    from gamemgr import GameManager
    from cloudRes import CloudRes

    game_helper = GameManager()
    app_state.channels_helper.game_helper = game_helper
    CloudRes().set_high_dpi_defaults_handler(game_helper.initialize_high_dpi_defaults)
    login_style = 2 if sys.platform == "darwin" else 1
    qrcode_app_channel_provider = CloudRes().get_qrcode_app_channel
    allowed_login_keys = frozenset({
        "app_channel", "qrcode_channel_type", "gv", "gvn", "cv", "sv",
        "app_type", "app_mode", "_cloud_extra_base64", "sc",
    })

    def _create_login_query_hook(query, game_id):
        config = CloudRes().get_qrcode_login_config(game_id)
        if config:
            for key, value in config.items():
                if key in allowed_login_keys:
                    query[key] = str(value)

    # Create the UI manager for the Qt window
    from uimgr import UIManager
    ui_mgr = UIManager(game_helper=game_helper, ui_logger=logger)
    app_state.ui_mgr = ui_mgr
    # Create the mitmproxy addon
    from mitm_addon import IDVLoginAddon
    addon = IDVLoginAddon(
        cv="a5.10.0",
        login_style=login_style,
        game_helper=game_helper,
        logger=logger,
        app_channel_default="netease.wyzymnqsd_cps_dev",
        qrcode_app_channel_provider=qrcode_app_channel_provider,
        create_login_query_hook=_create_login_query_hook,
        use_login_mapping_always=False,
        ui_manager=ui_mgr,
    )

    # 获取代理模式
    uri_action = genv.get("URI_STARTUP_ACTION", "")
    uri_game_id = genv.get("URI_STARTUP_GAME_ID", "")
    uri_installation_id = genv.get("URI_STARTUP_INSTALLATION_ID", "")
    uri_initial_view = genv.get("URI_STARTUP_VIEW", "")
    auto_games = game_helper.list_auto_start_games()
    proxy_mode = genv.get("proxy_mode", "")
    if not proxy_mode:
        proxy_mode = "compat"
        genv.set("proxy_mode", "compat", True)

    # 兼容模式特殊处理
    if proxy_mode == "compat":
        # 兼容模式不使用代理环境变量，清理上次可能残留的设置
        try:
            _unset_proxy()
        except Exception:
            pass
        logger.info("正在启动兼容模式...")
        try:
            _setup_compat_mode(addon)
        except Exception as e:
            logger.error(f"兼容模式启动失败: {e}，回退到常规代理模式")
            # 清理可能已部分设置的资源
            if _dns_policy_mgr:
                try:
                    _dns_policy_mgr.cleanup()
                except Exception:
                    pass
                _dns_policy_mgr = None
            if _dns_server:
                try:
                    _dns_server.stop()
                except Exception:
                    pass
                _dns_server = None
            from mitm_proxy import clear_custom_dns, cleanup_compat_loopback
            clear_custom_dns()
            cleanup_compat_loopback()
            # 回退到常规模式（不持久化，下次启动仍尝试兼容模式）
            proxy_mode = "process" if auto_games else "global"
    if proxy_mode != "compat":
        # 常规代理模式（global、process 或兼容模式回退）
        from mitm_proxy import MitmProxyManager
        proxy_mgr = MitmProxyManager(addon=addon, port=proxy_port, mode="regular", debug=bool(CLI_ARGS.debug))
        proxy_mgr.start()
        m_proxy = proxy_mgr
        app_state.proxy_mgr = proxy_mgr

    shortcut_start = uri_action == "start" and uri_game_id
    if shortcut_start:
        shortcut_game = game_helper.get_game(uri_game_id)
        launch_plan = [(shortcut_game, uri_installation_id)] if shortcut_game else []
    else:
        launch_plan = []
        for game in auto_games:
            installation = game.get_auto_start_installation()
            launch_plan.append((game, installation.installation_id if installation else ""))

    if sys.platform == "win32":
        from pathlib import Path
        from mpay_db_sync import MpayDBSync
        try:
            db_sync = MpayDBSync(app_state.channels_helper, Path(__file__).parent / "resources" / "idv-db.wasm", game_helper=game_helper)
        except Exception as error:
            from mpay_db_sync import log_failure
            log_failure(logger, "游戏内账号列表工件不可用；保留原渠道登录功能，等待匹配的工件", error)
        else:
            app_state.channels_helper.db_sync = db_sync
            # DNS overrides must exist before any automatic game launch.
            try:
                # Each valid planned launch already syncs through Game.start.
                launch_games = []
                for game, installation_id in launch_plan:
                    installation = game.get_installation(installation_id)
                    if installation and installation.path and os.path.exists(installation.path):
                        launch_games.append(game.game_id)
                db_sync.refresh_startup(exclude_games=launch_games)
            except Exception as error:
                from mpay_db_sync import log_failure
                log_failure(logger, "游戏内账号列表启动更新未完成；保留退出清理和原登录功能", error)
    app_state.channels_helper.start_credential_refresh()
    game_helper.start_fever_auto_import()

    # Register the URI scheme so QR code redirects open our Qt window
    from uri_scheme import register_uri_scheme, start_uri_listener
    register_uri_scheme()

    def _start_uri_game(game_id, installation_id, *, from_signal=False):
        game = game_helper.get_game(game_id)
        if not game:
            missing = "信号指定的游戏未找到" if from_signal else "未找到游戏"
            logger.warning(f"{missing}: {game_id}")
            return
        via = "信号" if from_signal else "快捷方式"
        logger.info(f"通过{via}启动游戏: {game.get_installation_display_name(installation_id)}")
        game_helper.initialize_high_dpi_defaults()
        game.start(installation_id)

    # Start the URI listener so that new --uri invocations signal this instance
    def _on_uri_signal(
        action: str,
        game_id: str,
        installation_id: str = "",
        initial_view: str = "",
    ):
        logger.info(
            f"收到 URI 信号: action={action}, game_id={game_id}, "
            f"installation_id={installation_id}, view={initial_view}"
        )
        if action == "fever-channel-accounts":
            bridge = app_state.fever_bridge
            target_game_id = game_id or getattr(
                bridge, "active_target_game_id", ""
            )
            ui_mgr.open_for_game(target_game_id, "accounts")
        elif action == "start" and game_id:
            _start_uri_game(game_id, installation_id, from_signal=True)
        else:
            ui_mgr.open_for_game(game_id, initial_view)

    start_uri_listener(_on_uri_signal)

    # If we were launched via --uri / --open-ui, open the UI
    if genv.get("URI_STARTUP_OPEN_UI"):
        startup_game_id = genv.get("URI_STARTUP_GAME_ID", "")
        ui_mgr.open_for_game(startup_game_id, uri_initial_view)
        genv.set("URI_STARTUP_OPEN_UI", "")
        genv.set("URI_STARTUP_VIEW", "")

    from run_once import run_once_after_qt
    run_once_after_qt(ui_mgr)

    from logutil import user_notice

    if proxy_mode == "compat":
        user_notice("提示：当前使用兼容模式，通过 DNS 劫持拦截游戏流量。")

    # 快捷方式启动优先，只启动所选安装，不为它设置全局代理。
    if uri_action == "start" and uri_game_id:
        _start_uri_game(uri_game_id, uri_installation_id)
        for key in ("URI_STARTUP_ACTION", "URI_STARTUP_GAME_ID",
                    "URI_STARTUP_INSTALLATION_ID", "URI_STARTUP_VIEW"):
            genv.set(key, "")
    else:
        if proxy_mode == "global":
            _set_proxy(app_state.proxy_mgr.port)
            user_notice("提示：当前使用全局代理模式，会处理本机所有网络连接。")

        if auto_games:
            names = ", ".join(game.name for game in auto_games)
            if proxy_mode in ("compat", "global"):
                logger.info(f"同时启动自启游戏: {names}")
            else:
                logger.info(f"进程代理模式，启动自启游戏: {names}")
            game_helper.initialize_high_dpi_defaults()
            for game, installation_id in launch_plan:
                game.start(installation_id)
        elif proxy_mode == "global":
            user_notice("如果出现其他程序无法联网问题，可在管理页面切换为进程代理模式。")
        elif proxy_mode != "compat":
            user_notice("当前使用进程代理模式，请通过桌面快捷方式启动游戏。")
            user_notice("如需设置全局代理，可在管理页面切换为全局模式。")

    if proxy_mode == "compat":
        logger.info("兼容模式已就绪！DNS 劫持和反向代理已启动。")
    else:
        logger.info(f"mitmproxy 代理模式已就绪！监听端口: {app_state.proxy_mgr.port}")
    logger.info("代理已就绪，等待游戏请求；尚未确认游戏流量拦截或响应改写。")
    user_notice("如果您在之前已经打开了游戏，请关闭游戏后重新打开，否则工具不会生效！", level="WARNING")
    user_notice("登入账号且已经··进入游戏··后，您可以关闭本工具。")


def _setup_compat_mode(addon):
    """设置兼容模式：DNS 劫持 + 本地 DNS 服务器 + 反向代理。"""
    global m_proxy, _dns_policy_mgr, _dns_server

    # 目标域名
    target_domains = _configured_target_domains()

    # 0. 检测并处理 443 端口占用
    from mitm_proxy import prepare_compat_loopback
    listen_host = genv.get("COMPAT_LISTEN_HOST")
    prepare_compat_loopback()
    _check_and_handle_port_443()

    # 1. 并行预解析目标域名的真实 IP（防止 DNS 回环）
    from mitm_proxy import resolve_domain_ip, add_custom_dns
    from concurrent.futures import ThreadPoolExecutor, as_completed

    resolved_ips = {}
    with ThreadPoolExecutor(max_workers=len(target_domains)) as executor:
        futures = {
            executor.submit(resolve_domain_ip, domain, True): domain
            for domain in target_domains
        }
        for future in as_completed(futures, timeout=15):
            domain = futures[future]
            try:
                ip = future.result()
                if ip:
                    resolved_ips[domain] = ip
                    add_custom_dns(domain, 443, ip)
                    logger.debug(f"目标服务器: {domain} -> {ip}")
                else:
                    logger.warning(f"无法解析 {domain}，兼容模式可能无法正常工作")
            except Exception as e:
                logger.warning(f"解析 {domain} 失败: {e}")

    if not resolved_ips:
        logger.error("所有目标域名解析失败，无法启动兼容模式")
        raise RuntimeError("Failed to resolve any target domain for compat mode")

    # 保存解析结果供其他模块使用
    genv.set("COMPAT_RESOLVED_IPS", resolved_ips)

    # 2. 设置 DNS 策略（NRPT 或 Hosts）
    from mitm_proxy import DnsPolicyManager
    _dns_policy_mgr = DnsPolicyManager(domains=target_domains, target_ip=listen_host)
    if not _dns_policy_mgr.setup():
        logger.error("DNS 策略设置失败，无法启动兼容模式")
        raise RuntimeError("Failed to setup DNS policy for compat mode")

    method = "NRPT" if _dns_policy_mgr.is_using_nrpt else "Hosts 文件"
    logger.debug(f"DNS 策略已设置 (方式: {method})")

    # 3. 启动本地 DNS 服务器。Hosts 文件方式已经直接写入解析结果，
    # 无需再占用 53 端口。
    if _dns_policy_mgr.is_using_nrpt:
        from mitm_proxy import LocalDnsServer
        _dns_server = LocalDnsServer(
            intercept_domains=set(target_domains),
            target_ip=listen_host,
            listen_host="127.0.0.1",
            listen_port=53,
        )
        if not _dns_server.start():
            logger.error("本地 DNS 服务器启动失败")
            _dns_policy_mgr.cleanup()
            _dns_policy_mgr = None
            raise RuntimeError("Failed to start local DNS server for compat mode")

        logger.debug("本地 DNS 服务器已启动 (127.0.0.1:53)")
    else:
        _dns_server = None
        logger.debug("Hosts 文件方式无需启动本地 DNS 服务器")

    # 4. 启动 mitmproxy 反向代理
    from mitm_proxy import MitmProxyManager
    proxy_mgr = MitmProxyManager(addon=addon, mode="compat", debug=bool(CLI_ARGS.debug))
    proxy_mgr.start()
    m_proxy = proxy_mgr
    app_state.proxy_mgr = proxy_mgr


def _ask_user_confirmation(title: str, message: str) -> bool:
    """向用户询问确认，优先使用 Qt 对话框，回退到 Windows API，最后使用控制台。
    
    Args:
        title: 对话框标题
        message: 对话框消息
        
    Returns:
        用户是否确认（是/否）
    """
    # 1. 尝试使用 Qt 对话框（如果已初始化）
    try:
        if app_state.app is not None:
            from native_ui.dialogs import MessageBox as QMessageBox
            reply = QMessageBox.question(
                None, title, message,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No
            )
            return reply == QMessageBox.StandardButton.Yes
    except Exception:
        pass
    
    # 2. 尝试使用 Windows API（仅 Windows）
    if sys.platform == "win32":
        try:
            import ctypes
            MB_YESNO = 0x04
            MB_ICONQUESTION = 0x20
            IDYES = 6
            result = ctypes.windll.user32.MessageBoxW(
                0, message, title, MB_YESNO | MB_ICONQUESTION
            )
            return result == IDYES
        except Exception:
            pass
    
    # 3. 回退到控制台输入（回车为肯定）
    print(f"\n{title}")
    print(message)
    user_input = input("按回车键确认，输入其他内容取消: ")
    return user_input == ""


def _check_and_handle_port_443():
    """检测并处理 443 端口占用。"""
    if sys.platform == "darwin":
        import errno
        listen_host = genv.get("COMPAT_LISTEN_HOST")
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
                listener.bind((listen_host, 443))
            return
        except OSError as error:
            if error.errno != errno.EADDRINUSE:
                raise
    import psutil

    def is_port_in_use(port: int, host: str = "127.0.0.1") -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind((host, port))
                return False
            except socket.error:
                return True

    if sys.platform != "darwin" and not is_port_in_use(443):
        return

    endpoint = f"{listen_host}:443" if sys.platform == "darwin" else "443 端口"
    logger.warning(f"检测到 {endpoint} 被占用，正在查找占用进程...")

    # 查找占用 443 端口的进程
    occupying_pids = []
    if sys.platform == "win32":
        try:
            result = subprocess.run(
                ["netstat", "-ano"],
                capture_output=True,
                text=True,
                timeout=10,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            for line in result.stdout.splitlines():
                if ":443 " in line and "LISTENING" in line:
                    parts = line.split()
                    if len(parts) >= 5:
                        pid = parts[-1]
                        if pid.isdigit():
                            occupying_pids.append(int(pid))
        except Exception as e:
            logger.warning(f"查找占用进程失败: {e}")
    elif sys.platform == "darwin":
        try:
            # A different loopback address is not a conflict. Include IPv4
            # wildcard listeners; do not include UDP or outbound HTTPS sockets.
            result = subprocess.run(
                ['/usr/sbin/lsof', '-nP', '-a', '-i4TCP:443', '-sTCP:LISTEN', '-Fpn'],
                capture_output=True, text=True, timeout=10,
            )
            pid = None
            for line in result.stdout.splitlines():
                if line.startswith('p') and line[1:].isdigit():
                    pid = int(line[1:])
                elif pid is not None and line.startswith('n'):
                    if line[1:] in (f'{listen_host}:443', '*:443', '0.0.0.0:443'):
                        occupying_pids.append(pid)
        except Exception as e:
            logger.warning(f"查找占用进程失败: {e}")
    else:
        try:
            result = subprocess.run(
                ["lsof", "-i", ":443", "-sTCP:LISTEN"],
                capture_output=True,
                text=True,
                timeout=10
            )
            for line in result.stdout.splitlines()[1:]:  # Skip header
                parts = line.split()
                if len(parts) >= 2:
                    pid = parts[1]
                    if pid.isdigit():
                        occupying_pids.append(int(pid))
        except Exception as e:
            logger.warning(f"查找占用进程失败: {e}")

    if not occupying_pids:
        logger.warning("无法确定占用 443 端口的进程")
        _ask_user_confirmation("端口占用", f"无法确定占用 {endpoint} 的进程。\n请手动关闭相关进程后按确认继续。")
        return

    # 获取进程信息并提示用户
    for pid in set(occupying_pids):
        try:
            proc = psutil.Process(pid)
            exe_name = proc.exe()
            logger.warning(f"进程 {exe_name} (PID={pid}) 正在占用 {endpoint}")

            # Windows PID 4 是 System 进程（HTTP.sys 服务）
            if sys.platform == "win32" and pid == 4:
                logger.warning("这是 Windows HTTP 服务 (PID=4)，将尝试停止 http 服务")
                if _ask_user_confirmation(
                    "停止 Windows HTTP 服务",
                    "Windows HTTP 服务 (PID=4) 正在占用 443 端口。\n"
                    "这通常由 IIS、SQL Server Reporting Services 等引起。\n\n"
                    "是否停止 Windows HTTP 服务？"
                ):
                    try:
                        subprocess.run(
                            ["net", "stop", "http", "/y"],
                            check=True, timeout=30,
                            capture_output=True,
                            creationflags=subprocess.CREATE_NO_WINDOW,
                        )
                        logger.info("HTTP 服务已停止")
                        time.sleep(2)
                    except Exception as e:
                        logger.error(f"停止 HTTP 服务失败: {e}")
            else:
                if _ask_user_confirmation(
                    "终止占用端口的进程",
                    f"进程 {exe_name}\n(PID={pid}) 正在占用 {endpoint}。\n\n"
                    f"是否终止该进程？"
                ):
                    try:
                        if sys.platform == "win32":
                            subprocess.run(
                                ["taskkill", "/f", "/pid", str(pid)],
                                check=True, timeout=10,
                                capture_output=True,
                                creationflags=subprocess.CREATE_NO_WINDOW,
                            )
                        else:
                            subprocess.run(["kill", "-9", str(pid)], check=True, timeout=10)
                        logger.info(f"进程 {pid} 已终止")
                        time.sleep(2)
                    except Exception as e:
                        logger.error(f"终止进程失败: {e}")
        except psutil.AccessDenied:
            logger.warning(f"无权限访问进程 {pid}")
            from logutil import user_notice
            user_notice(f"无权限访问进程 {pid}，请以管理员身份运行", level="WARNING")
        except psutil.NoSuchProcess:
            pass
        except Exception as e:
            logger.warning(f"获取进程 {pid} 信息失败: {e}")


def handle_error_and_exit(e):
    """处理异常并退出程序"""
    # hotfix: mark crash so next run can rollback pending hotfix
    try:
        genv.set("last_run_state", "crash", True)
        genv.set("last_run_state_ts", int(time.time()), True)
        genv.set("last_run_error", str(e), True)
    except Exception:
        pass
    if logger: # Check if logger was initialized
        from logutil import user_notice
        logger.error(f"发生未处理的异常: {_safe_exception_summary(type(e), e.__traceback__, e)}")
        user_notice("发生未处理的异常，请反馈日志。", level="ERROR")
    else:
        print(f"发生未处理的异常:{e}. 日志记录器未初始化。")
        # Try to provide workdir info if genv is available
        workdir_path = genv.get('FP_WORKDIR', '未知') if 'genv' in locals() else '未知'
        print(f"工作目录: {workdir_path}")

    # Original logic to open explorer, with safeguards
    try:
        log_file_path = os.path.join(genv.get("FP_WORKDIR"), "log.txt")
        if sys.platform == 'win32' and os.path.exists(log_file_path):
            # Ensure the path is quoted for explorer if it contains spaces
            os.system(f'explorer /select,"{log_file_path}"')
        input_message = "发生错误。如果可能，已尝试打开日志文件所在目录。按回车键退出。"
    except Exception: # Fallback if genv or FP_WORKDIR is not set
        input_message = "发生严重错误，无法获取日志路径。按回车键退出。"

    input(input_message)

def setup_signal_handlers():
    import signal
    
    def signal_handler(sig, frame):
        print(f"捕获到信号 {sig}，正在执行清理...")
        sys.stdout.flush()
        handle_exit()
        # 等待足够时间以确保清理操作（NRPT 规则删除、WM_SETTINGCHANGE 广播等）完成
        time.sleep(3.0)
        import os
        os._exit(0)
    # 捕获常见的终止信号
    signal.signal(signal.SIGINT, signal_handler)   # Ctrl+C
    signal.signal(signal.SIGTERM, signal_handler)  # kill 命令
    if sys.platform!='win32':
        signal.signal(signal.SIGHUP, signal_handler)   # 终端关闭
def main(cli_args=None):


    """主函数入口"""
    global logger
    if cli_args is None:
        cli_args = CLI_ARGS
    from console_capture import install_console_capture
    install_console_capture()
    prepare_platform_workdir()
    
    # 设置工作目录
    setup_work_directory()
    

    # Initialize logger (assign to global logger variable)
    from logutil import setup_logger
    logger = setup_logger() 
    if NATIVE_CRASH_LOG_PATH:
        logger.info(f"原生故障记录文件: {NATIVE_CRASH_LOG_PATH}")
    else:
        logger.warning("无法启用原生故障文件记录")
        from logutil import user_notice
        user_notice("无法启用原生故障文件记录，请检查用户目录/临时目录是否可写", level="WARNING")

    try:
        cloudBuildInfo()
        from telemetry import configure as configure_debug_mode
        # The persisted UI choice behaves like the existing --debug flag.
        # An explicit --debug on a versioned build also opts in to telemetry.
        configure_debug_mode(cli_args)
        CLI_ARGS.debug = cli_args.debug
        from telemetry import start_telemetry, collect_proxy_state
        if start_telemetry(cli_args.debug, genv.get('VERSION', '')):
            logger.info('调试遥测已启动')
        if cli_args.debug:
            proxy_state = collect_proxy_state(cli_args.proxy_port)
            logger.info('启动前代理状态: {}', proxy_state)
        genv.set("MOCK_VERSION", getattr(cli_args, "mock_version", None))
        # hotfix gate: verify config cache can be written before importing most app modules.
        # macOS PyInstaller hotfixes are loaded via an import hook, so it must be installed
        # before initialize() pulls in channel/proxy/UI modules.
        # 版本号为空视为开发环境，不应用任何热更新。
        is_debug = not genv.get("VERSION", "")
        can_run_hotfix = (not is_debug) and hotfixmgr.probe_cache_write_once()
        if not can_run_hotfix:
            if is_debug:
                print("【热更新】开发环境（版本号为空），已跳过本次所有热更新逻辑。")
            else:
                print("【热更新】探测到配置缓存写入失败：已跳过本次所有热更新逻辑（避免无限重启）。")
        else:
            try:
                hotfixmgr.pre_start_check_and_rollback_if_needed()
            except Exception:
                pass
            try:
                hotfixmgr.install_import_hook()
            except Exception:
                pass

        initialize() # This sets up atexit(handle_exit) among other things


        genv.set("last_run_state", "running", True)
        genv.set("last_run_state_ts", int(time.time()), True)


        # hotfix: apply if needed (may restart process)
        if can_run_hotfix:
            hotfixmgr.handle_if_needed(m_cloudres, finish_hotfix=cli_args.finish_hotfix)
        # The argument follows the startup relaunch, then clears on normal entry.
        if cli_args.finish_hotfix:
            sys.argv[:] = [arg for arg in sys.argv if arg != "--finish-hotfix"]

        welcome()
        handle_update()
        handle_announcement()
        
        # 证书管理: 生成 CA + 服务器证书并导入系统信任存储
        generate_certificates_if_needed()

        # 网络代理设置 (mitmproxy normal mode)
        proxy_port = cli_args.proxy_port
        setup_network_proxy(proxy_port)

        # setup_network_proxy → _set_proxy → _broadcast_env_change 可能导致
        # Qt 重新读取系统代理。必须在此之后再次显式设置 NoProxy。
        if sys.platform != "win32":
            from PyQt6.QtNetwork import QNetworkProxy
            QNetworkProxy.setApplicationProxy(
                QNetworkProxy(QNetworkProxy.ProxyType.NoProxy)
            )
        
        # The proxy runs in a background thread.
        # Keep the main thread alive (for Qt event loop or simple wait).
        app = app_state.app
        if app is not None:
            _run_qt_main_loop(app)
            # Qt已退出，但handle_exit可能还没完成，稍等一下
            time.sleep(0.2)
        else:
            # No Qt app – just block the main thread.
            import threading
            stop_event = threading.Event()
            try:
                stop_event.wait()
            except KeyboardInterrupt:
                pass
    except Exception as e:
        handle_error_and_exit(e)


if __name__ == "__main__":
    try:
        if CLI_ARGS.download:
            success = handle_download_task(CLI_ARGS.download)
            sys.exit(0 if success else 1)
        # --open-ui 是 --uri "idvlogin://open" 的简写，用于快捷方式
        if CLI_ARGS.open_ui and not CLI_ARGS.uri:
            CLI_ARGS.uri = "idvlogin://open"
        if CLI_ARGS.uri:
            # URI scheme invocation (e.g. idvlogin://open?game_id=xxx or idvlogin://start?game_id=xxx)
            # 如果当前进程没有管理员权限，先提权再处理 URI
            if sys.platform == "win32" and ctypes.windll.shell32.IsUserAnAdmin() == 0:
                if getattr(sys, 'frozen', False):
                    exe = sys.argv[0]
                    args = sys.argv[1:] if len(sys.argv) > 1 else []
                    argvs = [f'"{a}"' for a in args]
                else:
                    exe = sys.executable
                    # argv[0] 转为绝对路径，避免提权后工作目录变化导致找不到脚本
                    abs_argv0 = os.path.abspath(sys.argv[0])
                    argvs = [f'"{abs_argv0}"'] + [f'"{a}"' for a in sys.argv[1:]]
                ctypes.windll.shell32.ShellExecuteW(
                    None, "runas", exe, " ".join(argvs), script_dir, 1
                )
                sys.exit(0)
            # Try to signal the already-running instance via named pipe.
            from uri_scheme import parse_uri, signal_running_instance
            params = parse_uri(CLI_ARGS.uri)
            action = params.get("action", "open")
            game_id = params.get("game_id", "")
            installation_id = params.get("installation_id", "")
            initial_view = params.get("view", "")
            
            # idvlogin://start?game_id=xxx - 启动工具并仅启动该游戏（进程代理模式）
            # idvlogin://open?game_id=xxx - 打开 UI
            # idvlogin://fever-channel-accounts - 打开当前游戏的渠道账号管理
            # 两种 action 都先尝试信号已运行实例
            if signal_running_instance(
                game_id, action, installation_id, initial_view
            ):
                # 已运行实例收到信号，退出本进程
                sys.exit(0)
            # 无已运行实例，作为新实例启动
            if action == "start" and game_id:
                genv.set("URI_STARTUP_ACTION", "start")
                genv.set("URI_STARTUP_GAME_ID", game_id)
                genv.set("URI_STARTUP_INSTALLATION_ID", installation_id)
            else:
                # No running instance — fall through and start normally.
                # Store the game_id so the UI opens for it after startup.
                genv.set("URI_STARTUP_GAME_ID", game_id)
                genv.set("URI_STARTUP_VIEW", initial_view)
                genv.set("URI_STARTUP_OPEN_UI", "1")
    except SystemExit:
        raise
    except Exception:
        import traceback
        traceback.print_exc()
    main(CLI_ARGS)
