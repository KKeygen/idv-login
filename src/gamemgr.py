# coding=UTF-8
"""
 Copyright (c) 2025 KKeygen & fwilliamhe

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
import ctypes
import shutil
import subprocess
import os
import sys
import time
import json
import base64
from pathlib import Path, PureWindowsPath
import shlex
import threading
import uuid
from functools import wraps
from typing import Optional, List, Dict, Tuple, Any
import xxhash
from envmgr import genv
import app_state
from logutil import setup_logger, safe_exception
from cloudRes import CloudRes
from channelHandler.channelUtils import getShortGameId, cmp_game_id

_FEVER_GAMES_CACHE_KEY = "_fever_games_registry_cache_v1"
_FEVER_GAMES_CACHE_LOCK = threading.RLock()
_FEVER_APP_STATE_DIRECTORY = Path(".dlstorage") / "downloading"


# D3D_FEATURE_LEVEL
_FEATURE_LEVEL_NAMES = {
    0x9100: "9_1",
    0x9200: "9_2",
    0x9300: "9_3",
    0xA000: "10_0",
    0xA100: "10_1",
    0xB000: "11_0",
    0xB100: "11_1",
    0xC000: "12_0",
    0xC100: "12_1",
    0xC200: "12_2",
}

_D3D_DRIVER_TYPE_HARDWARE = 1
_D3D11_SDK_VERSION = 7
_E_INVALIDARG = 0x80070057


def _hresult_hex(hr: int) -> str:
    return f"0x{hr & 0xFFFFFFFF:08X}"


class _D3D12GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_string(cls, value: str) -> "_D3D12GUID":
        u = uuid.UUID(value)
        return cls(
            u.time_low,
            u.time_mid,
            u.time_hi_version,
            (ctypes.c_ubyte * 8)(*u.bytes[8:]),
        )


def check_dx11() -> "dict[str, Any] | bool":
    """
    检查默认硬件显卡是否支持 Direct3D 11，
    并返回它能使用的最高 Feature Level。

    非 Windows 平台直接返回 True（视为支持）。
    """
    if os.name != "nt":
        return True

    try:
        d3d11 = ctypes.WinDLL("d3d11.dll")
    except OSError as exc:
        return {
            "runtime_available": False,
            "supported": False,
            "feature_level": None,
            "reason": str(exc),
        }

    create_device = d3d11.D3D11CreateDevice
    create_device.argtypes = [
        ctypes.c_void_p,                  # pAdapter
        ctypes.c_uint32,                  # DriverType
        ctypes.c_void_p,                  # Software
        ctypes.c_uint32,                  # Flags
        ctypes.POINTER(ctypes.c_uint32),  # pFeatureLevels
        ctypes.c_uint32,                  # FeatureLevels
        ctypes.c_uint32,                  # SDKVersion
        ctypes.POINTER(ctypes.c_void_p),  # ppDevice
        ctypes.POINTER(ctypes.c_uint32),  # pFeatureLevel
        ctypes.POINTER(ctypes.c_void_p),  # ppImmediateContext
    ]
    create_device.restype = ctypes.c_long

    # 某些旧版 D3D11 运行时不认识 11_1。
    # 因此先带 11_1 测试，收到 E_INVALIDARG 后去掉 11_1 重试。
    attempts = [
        [0xB100, 0xB000, 0xA100, 0xA000, 0x9300, 0x9200, 0x9100],
        [0xB000, 0xA100, 0xA000, 0x9300, 0x9200, 0x9100],
    ]

    last_hr = -1

    for index, values in enumerate(attempts):
        levels = (ctypes.c_uint32 * len(values))(*values)
        selected_level = ctypes.c_uint32(0)

        hr = create_device(
            None,                         # 默认适配器
            _D3D_DRIVER_TYPE_HARDWARE,
            None,
            0,
            levels,
            len(values),
            _D3D11_SDK_VERSION,
            None,                         # 只探测，不创建设备
            ctypes.byref(selected_level),
            None,
        )

        last_hr = hr

        if hr >= 0:
            level = selected_level.value
            return {
                "runtime_available": True,
                # 这里把 FL 11_0 以上定义为“完整支持 DX11”
                "supported": level >= 0xB000,
                "feature_level": _FEATURE_LEVEL_NAMES.get(
                    level, f"unknown ({level:#x})"
                ),
                "hresult": _hresult_hex(hr),
            }

        if index == 0 and (hr & 0xFFFFFFFF) == _E_INVALIDARG:
            continue

        break

    return {
        "runtime_available": True,
        "supported": False,
        "feature_level": None,
        "hresult": _hresult_hex(last_hr),
    }


def check_dx12() -> "dict[str, Any] | bool":
    """
    检查默认显卡是否可以创建 Direct3D 12 设备，
    并返回它支持的最高 Feature Level。

    非 Windows 平台直接返回 True（视为支持）。
    """
    if os.name != "nt":
        return True

    try:
        d3d12 = ctypes.WinDLL("d3d12.dll")
    except OSError as exc:
        return {
            "runtime_available": False,
            "supported": False,
            "feature_level": None,
            "reason": str(exc),
        }

    create_device = d3d12.D3D12CreateDevice
    create_device.argtypes = [
        ctypes.c_void_p,                  # pAdapter
        ctypes.c_uint32,                  # MinimumFeatureLevel
        ctypes.POINTER(_D3D12GUID),       # riid
        ctypes.POINTER(ctypes.c_void_p),  # ppDevice
    ]
    create_device.restype = ctypes.c_long

    # IID_ID3D12Device
    iid_d3d12_device = _D3D12GUID.from_string(
        "189819F1-1DB6-4B57-BE54-1821339B85F7"
    )

    # 从高到低测试。
    # D3D12 本身最低允许 Feature Level 11_0。
    levels = [0xC200, 0xC100, 0xC000, 0xB100, 0xB000]

    last_hr = -1

    for level in levels:
        hr = create_device(
            None,                         # 默认适配器
            level,
            ctypes.byref(iid_d3d12_device),
            None,                         # 只探测，不创建设备
        )

        last_hr = hr

        # ppDevice=None 时，成功通常返回 S_FALSE，也就是 1。
        # HRESULT >= 0 均代表成功。
        if hr >= 0:
            return {
                "runtime_available": True,
                "supported": True,
                "feature_level": _FEATURE_LEVEL_NAMES[level],
                "hresult": _hresult_hex(hr),
            }

    return {
        "runtime_available": True,
        "supported": False,
        "feature_level": None,
        "hresult": _hresult_hex(last_hr),
    }


def _dx_supported(result: "dict[str, Any] | bool") -> bool:
    """把 check_dx11/check_dx12 的返回值归一化为是否支持。"""
    if isinstance(result, bool):
        return result
    return bool(result.get("supported", False))


def _append_dx_startup_params(
    start_args: str, launcher_data: Optional[dict]
) -> str:
    """根据客户端最高 Direct3D 能力，从云端 launcher_data.extend_data 追加 dx 启动参数。

    云配置示例（game_library/app?app_id=...）::

        "extend_data": {
            "hide_game_store_free_gain_button": false,
            "dx11_startup_params": "--dx11",
            "dx12_startup_params": "--dx12",
        }

    客户端支持 DX12 时追加 ``dx12_startup_params``，否则支持 DX11 时追加
    ``dx11_startup_params``；两者都不支持或配置缺失则原样返回。
    """
    extend_data = (launcher_data or {}).get("extend_data") or {}
    if not isinstance(extend_data, dict):
        return start_args
    dx12_params = str(extend_data.get("dx12_startup_params") or "")
    dx11_params = str(extend_data.get("dx11_startup_params") or "")
    if not dx12_params and not dx11_params:
        return start_args
    if os.name != "nt":
        print(
            "正在检测本机DX11/12配置，当前设备非Windows，请确保您的Wine/Crossover兼容层正常设置"
        )
    if _dx_supported(check_dx12()):
        params = dx12_params
    elif _dx_supported(check_dx11()):
        params = dx11_params
    else:
        return start_args
    if not params:
        return start_args
    return (start_args + " " + params).strip()


def calculate_xxh64(file_path, cancel_check=None):
    h = xxhash.xxh64() # 初始化 64位 对象
    with open(file_path, "rb") as f:
        while chunk := f.read(1024 * 1024):
            if cancel_check:
                cancel_check()
            h.update(chunk)
    return h.hexdigest()


class GameInstallation:
    """A concrete local installation of a game.

    A game may have multiple distributions and multiple local paths.  Runtime
    state that belongs to one concrete installation must live here instead of
    on the title-level ``Game`` record.
    """

    MARKER_FILENAME = ".idv-login-installation.json"

    def __init__(
        self,
        installation_id: str,
        path: str = "",
        distribution_id: int = -1,
        installed_version: str = "",
        source: str = "manual",
        content_id=None,
        startup_path: str = "",
        startup_args: str = "",
        settings=None,
        created_at: int = 0,
        updated_at: int = 0,
    ) -> None:
        self.installation_id = str(installation_id or uuid.uuid4())
        self.path = self._normalize_path(path)
        try:
            self.distribution_id = int(distribution_id)
        except (TypeError, ValueError):
            self.distribution_id = -1
        self.installed_version = str(installed_version or "")
        self.source = str(source or "manual")
        self.content_id = content_id
        self.startup_path = str(startup_path or "")
        self.startup_args = str(startup_args or "")
        self.settings = dict(settings) if isinstance(settings, dict) else {}
        now = int(time.time())
        self.created_at = int(created_at or now)
        self.updated_at = int(updated_at or self.created_at)

    @staticmethod
    def _normalize_path(path: str) -> str:
        value = str(path or "")
        if sys.platform == "win32":
            return value.replace("\\", "/")
        return value

    @classmethod
    def from_dict(cls, data: dict):
        return cls(
            installation_id=data.get("installation_id", ""),
            path=data.get("path", ""),
            distribution_id=data.get("distribution_id", -1),
            installed_version=data.get("installed_version", data.get("version", "")),
            source=data.get("source", "manual"),
            content_id=data.get("content_id"),
            startup_path=data.get("startup_path", ""),
            startup_args=data.get("startup_args", ""),
            settings=data.get("settings"),
            created_at=data.get("created_at", 0),
            updated_at=data.get("updated_at", 0),
        )

    def to_dict(self) -> dict:
        return {
            "installation_id": self.installation_id,
            "path": self.path,
            "distribution_id": self.distribution_id,
            "installed_version": self.installed_version,
            "source": self.source,
            "content_id": self.content_id,
            "startup_path": self.startup_path,
            "startup_args": self.startup_args,
            "settings": dict(self.settings),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    def get_non_sensitive_data(self) -> dict:
        data = self.to_dict()
        data["installed"] = bool(self.path and os.path.exists(self.path))
        return data

    @classmethod
    def read_marker(cls, executable_path: str) -> Optional[dict]:
        root = os.path.dirname(str(executable_path or ""))
        marker_path = os.path.join(root, cls.MARKER_FILENAME)
        if not root or not os.path.isfile(marker_path):
            return None
        try:
            with open(marker_path, "r", encoding="utf-8") as marker_file:
                data = json.load(marker_file)
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def write_marker(self, game_id: str) -> bool:
        root = os.path.dirname(self.path or "")
        if not root or not os.path.isdir(root):
            return False
        marker_path = os.path.join(root, self.MARKER_FILENAME)
        temp_path = marker_path + ".tmp"
        payload = {
            "schema_version": 1,
            "game_id": game_id,
            **self.to_dict(),
        }
        try:
            with open(temp_path, "w", encoding="utf-8") as marker_file:
                json.dump(payload, marker_file, ensure_ascii=False, indent=2)
                marker_file.write("\n")
            os.replace(temp_path, marker_path)
            return True
        except Exception:
            try:
                if os.path.exists(temp_path):
                    os.remove(temp_path)
            except Exception:
                pass
            return False

class Game:
    def __init__(
        self,
        game_id: str,
        name: str = "",
        path: str = "",
        should_auto_start: bool = False,
        auto_close_after_login: bool = False,
        login_delay: int = 6,
        last_used_time: int = 0,
        version: str = "",
        default_distribution: int = -1,
        installation_state=None,
        installations=None,
        force_fever_bridge_distributions=None,
        account_switching=None,
    ) -> None:
        self.game_id = game_id
        self.is_running = False  # Runtime-only, shared by every distribution of this game.
        self.account_switching = dict(account_switching) if isinstance(account_switching, dict) else {}
        self.name = name if name else game_id
        self.should_auto_start = should_auto_start
        self.auto_close_after_login = auto_close_after_login
        self.login_delay = login_delay
        self.last_used_time = last_used_time or int(time.time())
        self.logger = setup_logger()
        self.legacy_projection_merged = False
        self.installations: Dict[str, GameInstallation] = {}
        if isinstance(installation_state, dict):
            installations = installation_state.get("installations", {})
            force_fever_bridge_distributions = installation_state.get(
                "force_fever_bridge_distributions", []
            )
        self.force_fever_bridge_distributions = {
            self._coerce_distribution_id(item)
            for item in (force_fever_bridge_distributions or [])
            if self._coerce_distribution_id(item) != -1
        }
        if isinstance(installations, dict):
            raw_installations = installations.values()
        elif isinstance(installations, list):
            raw_installations = installations
        else:
            raw_installations = []
        for raw in raw_installations:
            if not isinstance(raw, dict):
                continue
            installation = GameInstallation.from_dict(raw)
            self.installations[installation.installation_id] = installation

        # Migrate the legacy single-path record once.  The deterministic UUID
        # prevents duplicate installations if an old cache is loaded again.
        if not self.installations and path:
            legacy_id = str(uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"idv-login:{game_id}:{default_distribution}:{GameInstallation._normalize_path(path)}",
            ))
            legacy = GameInstallation(
                installation_id=legacy_id,
                path=path,
                distribution_id=default_distribution,
                installed_version=version,
                source="legacy",
            )
            self.installations[legacy.installation_id] = legacy

        self._enforce_distribution_uniqueness()
        if isinstance(installation_state, dict):
            self.legacy_projection_merged = self._merge_legacy_projection(
                path,
                version,
                default_distribution,
                installation_state.get("legacy_projection"),
            )
        self.last_update_async = False
        self.last_start_error = ""

    @staticmethod
    def _coerce_distribution_id(value) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return -1

    def get_installation(self, installation_id: str = "") -> Optional[GameInstallation]:
        if installation_id:
            return self.installations.get(str(installation_id))
        for distribution_id in self.get_distributions():
            matching = self.get_installation_for_distribution(distribution_id)
            if matching is not None:
                return matching
        return next(iter(self.installations.values()), None)

    def get_installation_display_name(self, installation_id: str = "") -> str:
        """Use the selected distribution's name without delaying launch for a fetch."""
        installation = self.get_installation(installation_id)
        if installation is None or installation.distribution_id == -1:
            return self.name or self.game_id
        dist_id = installation.distribution_id
        cache = genv.get("launcher_data_cache", {})
        launcher_data = {}
        if isinstance(cache, dict):
            launcher_data = cache.get(self._distribution_cache_key(dist_id), {})
            if not launcher_data and self._distribution_source(dist_id) == "cn":
                launcher_data = cache.get(str(dist_id), {})
        if isinstance(launcher_data, dict):
            name = launcher_data.get("display_name") or launcher_data.get("app_name")
            if name:
                return name
        # The shared game name may belong to another distribution imported last.
        return f"{self.game_id}（分发 {dist_id}）"

    def _merge_legacy_projection(
        self,
        path: str,
        version: str,
        distribution_id: int,
        previous_projection=None,
    ) -> bool:
        """Merge changes made by a downgraded client into installation state.

        The legacy fields are a writable projection of the cloud-preferred
        installation, or the first local installation when no cloud mapping exists.
        If an old release changes them, the next new release adopts those changes
        instead of silently restoring stale installation data.
        """
        legacy_path = GameInstallation._normalize_path(path)
        legacy_dist = self._coerce_distribution_id(distribution_id)
        previous = previous_projection if isinstance(previous_projection, dict) else None
        previous_path = GameInstallation._normalize_path(
            previous.get("path", "") if previous else ""
        )
        path_changed = previous is None or legacy_path != previous_path
        version_changed = previous is None or str(version or "") != str(
            previous.get("version", "") or ""
        )
        distribution_changed = previous is None or legacy_dist != self._coerce_distribution_id(
            previous.get("default_distribution", -1)
        )
        if not (path_changed or version_changed or distribution_changed):
            return False
        target = self.get_installation()
        changed = False
        if path_changed and legacy_path:
            matching = next(
                (
                    item for item in self.installations.values()
                    if os.path.normcase(os.path.normpath(item.path or ""))
                    == os.path.normcase(os.path.normpath(legacy_path))
                ),
                None,
            )
            if matching is not None:
                target = matching
                changed = True
            else:
                invalid_ids = [
                    item.installation_id
                    for item in self.installations.values()
                    if not item.path or not os.path.exists(item.path)
                ]
                for installation_id in invalid_ids:
                    self.remove_installation(installation_id)
                target = self.add_installation(legacy_path, source="manual")
                changed = True
        elif path_changed and not legacy_path and target is not None:
            self.remove_installation(target.installation_id)
            target = self.get_installation()
            changed = True
        if target is None:
            return changed
        if version_changed and target.installed_version != str(version or ""):
            target.installed_version = str(version or "")
            changed = True
        if distribution_changed and target.distribution_id != legacy_dist:
            self._claim_distribution(target, legacy_dist)
            changed = True
        return changed

    def get_installation_for_distribution(self, distribution_id: int) -> Optional[GameInstallation]:
        dist_id = self._coerce_distribution_id(distribution_id)
        return next(
            (item for item in self.installations.values() if item.distribution_id == dist_id),
            None,
        )

    def resolve_installation(
        self, installation_id: str = "", distribution_id: int = -1
    ) -> Optional[GameInstallation]:
        if installation_id:
            return self.installations.get(str(installation_id))
        dist_id = self._coerce_distribution_id(distribution_id)
        if dist_id != -1:
            return self.get_installation_for_distribution(dist_id)
        return self.get_installation()

    def get_installation_setting(
        self,
        key: str,
        legacy_value,
        installation_id: str = "",
        distribution_id: int = -1,
    ):
        installation = self.resolve_installation(installation_id, distribution_id)
        if installation and key in installation.settings:
            return installation.settings[key]
        return legacy_value

    def set_installation_setting(
        self,
        key: str,
        value,
        installation_id: str = "",
        distribution_id: int = -1,
    ) -> Optional[GameInstallation]:
        installation = self.resolve_installation(installation_id, distribution_id)
        if installation is None:
            return None
        installation.settings[key] = value
        installation.updated_at = int(time.time())
        return installation

    def get_auto_start_installation(self) -> Optional[GameInstallation]:
        configured = next(
            (
                item for item in self.installations.values()
                if item.settings.get("auto_start") is True
            ),
            None,
        )
        if configured is not None:
            return configured
        return self.get_installation() if self.should_auto_start else None

    def _enforce_distribution_uniqueness(self) -> None:
        """Collapse historical duplicates for concrete cloud distributions."""
        by_distribution = {}
        for item in list(self.installations.values()):
            if item.distribution_id == -1:
                continue
            by_distribution.setdefault(item.distribution_id, []).append(item)
        for records in by_distribution.values():
            if len(records) < 2:
                continue
            keeper = max(
                records,
                key=lambda item: (item.updated_at, item.created_at),
            )
            for item in records:
                if item is keeper:
                    continue
                self.installations.pop(item.installation_id, None)

    def _claim_distribution(
        self, installation: GameInstallation, distribution_id: int
    ) -> None:
        """Assign a concrete distribution exclusively to *installation*."""
        dist_id = self._coerce_distribution_id(distribution_id)
        if dist_id != -1:
            for item in list(self.installations.values()):
                if item is installation or item.distribution_id != dist_id:
                    continue
                self.installations.pop(item.installation_id, None)
        installation.distribution_id = dist_id

    def add_installation(
        self,
        path: str,
        distribution_id: int = -1,
        installed_version: str = "",
        source: str = "manual",
        content_id=None,
        startup_path: str = "",
        startup_args: str = "",
        installation_id: str = "",
    ) -> GameInstallation:
        normalized_path = GameInstallation._normalize_path(path)
        dist_id = self._coerce_distribution_id(distribution_id)
        existing = None
        if installation_id:
            existing = self.installations.get(str(installation_id))
        if existing is None and normalized_path:
            existing = next(
                (
                    item for item in self.installations.values()
                    if os.path.normcase(os.path.normpath(item.path or ""))
                    == os.path.normcase(os.path.normpath(normalized_path))
                ),
                None,
            )
        if existing is None and dist_id != -1:
            existing = self.get_installation_for_distribution(dist_id)
        now = int(time.time())
        if existing is None:
            existing = GameInstallation(
                installation_id=installation_id or str(uuid.uuid4()),
                path=normalized_path,
                distribution_id=dist_id,
                installed_version=installed_version,
                source=source,
                content_id=content_id,
                startup_path=startup_path,
                startup_args=startup_args,
            )
            self.installations[existing.installation_id] = existing
        else:
            existing.path = normalized_path or existing.path
            if dist_id != -1:
                self._claim_distribution(existing, dist_id)
            if installed_version:
                existing.installed_version = str(installed_version)
            if source:
                existing.source = str(source)
            if content_id is not None:
                existing.content_id = content_id
            if startup_path:
                existing.startup_path = str(startup_path)
            if startup_args:
                existing.startup_args = str(startup_args)
            existing.updated_at = now
        self.last_used_time = now
        return existing

    def remove_installation(self, installation_id: str) -> bool:
        target_id = str(installation_id or "")
        if target_id not in self.installations:
            return False
        del self.installations[target_id]
        return True

    @property
    def path(self) -> str:
        installation = self.get_installation()
        return installation.path if installation else ""

    @path.setter
    def path(self, value: str) -> None:
        installation = self.get_installation()
        if installation:
            installation.path = GameInstallation._normalize_path(value)
            installation.updated_at = int(time.time())
        elif value:
            self.add_installation(value, source="manual")

    @property
    def version(self) -> str:
        installation = self.get_installation()
        return installation.installed_version if installation else ""

    @version.setter
    def version(self, value: str) -> None:
        installation = self.get_installation()
        if installation:
            installation.installed_version = str(value or "")
            installation.updated_at = int(time.time())

    @property
    def default_distribution(self) -> int:
        installation = self.get_installation()
        return installation.distribution_id if installation else -1

    @default_distribution.setter
    def default_distribution(self, value: int) -> None:
        installation = self.get_installation()
        if installation:
            self._claim_distribution(
                installation, self._coerce_distribution_id(value)
            )
            installation.updated_at = int(time.time())

    @classmethod
    def from_dict(cls, data: dict, installation_state=None):
        if installation_state is None:
            installation_state = data.get("installation_state_v1")
        return cls(
            game_id=data.get("game_id", ""),
            name=data.get("name", ""),
            path=data.get("path", ""),
            should_auto_start=data.get("should_auto_start", False),
            auto_close_after_login=data.get("auto_close_after_login", True),
            last_used_time=data.get("last_used_time", int(time.time())),
            login_delay=data.get("login_delay", 6),
            version=data.get("version", ""),
            default_distribution=data.get("default_distribution", -1),
            installation_state=installation_state,
            # Compatibility with development builds that briefly wrote these
            # fields at the game-record root.
            installations=data.get("installations"),
            account_switching=data.get("account_switching"),
        )

    def to_dict(self) -> dict:
        return {
            "game_id": self.game_id,
            "name": self.name,
            "path": self.path,
            "account_switching": dict(self.account_switching),
            "should_auto_start": self.should_auto_start,
            "auto_close_after_login": self.auto_close_after_login,
            "last_used_time": self.last_used_time,
            "login_delay": self.login_delay,
            "version": self.version,
            "default_distribution": self.default_distribution,
        }

    def to_installation_state(self) -> dict:
        return {
            "schema_version": 1,
            "legacy_projection": {
                "path": self.path,
                "version": self.version,
                "default_distribution": self.default_distribution,
            },
            "installations": {
                installation_id: installation.to_dict()
                for installation_id, installation in self.installations.items()
            },
            "force_fever_bridge_distributions": sorted(
                self.force_fever_bridge_distributions
            ),
        }

    def get_non_sensitive_data(self) -> dict:
        return {
            "game_id": self.game_id,
            "is_running": self.is_running,
            "name": self.name,
            "last_used_time": self.last_used_time,
            "should_auto_start": self.should_auto_start,
            "path": self.path,
            "installations": [
                installation.get_non_sensitive_data()
                for installation in self.installations.values()
            ],
            "force_fever_bridge_distributions": sorted(
                self.force_fever_bridge_distributions
            ),
        }

    def is_fever_bridge_forced(self, distribution_id: int) -> bool:
        return self._coerce_distribution_id(
            distribution_id
        ) in self.force_fever_bridge_distributions

    def set_fever_bridge_forced(self, distribution_id: int, forced: bool) -> bool:
        dist_id = self._coerce_distribution_id(distribution_id)
        if dist_id == -1:
            return False
        if forced:
            self.force_fever_bridge_distributions.add(dist_id)
        else:
            self.force_fever_bridge_distributions.discard(dist_id)
        return True

    def should_use_fever_bridge(self, installation: GameInstallation) -> bool:
        forced = self.is_fever_bridge_forced(installation.distribution_id)
        cloud_res = CloudRes()
        short_game_id = getShortGameId(self.game_id)
        return bool(
            cloud_res.is_fever_managed_game(
                short_game_id, installation.distribution_id
            )
            and (
                forced
                or not cloud_res.has_manual_game_feature(short_game_id)
            )
        )

    def high_dpi_state(self, installation: GameInstallation) -> dict:
        configurable = sys.platform == "win32" and bool(
            installation.path and os.path.isfile(installation.path)
        )
        enabled = installation.settings.get("high_dpi") is True
        return {"configurable": configurable, "enabled": configurable and enabled}

    def start(self, installation_id: str = ""):
        self.last_start_error = ""
        installation = self.get_installation(installation_id)
        game_path = installation.path if installation else ""
        if not game_path or not os.path.exists(game_path):
            self.logger.error("游戏路径无效或不存在")
            self.last_start_error = "游戏路径无效或不存在"
            return False
        if app_state.channels_helper and app_state.channels_helper.db_sync:
            # Account settings take effect before the native SDK reads its list.
            try:
                app_state.channels_helper.db_sync.refresh_before_game(self.game_id)
            except Exception as error:
                from mpay_db_sync import log_failure
                log_failure(self.logger, f'[game] game={self.game_id} installation={installation.installation_id} stage=launch.account_sync 启动前账号准备失败', error)
                # Account-list refresh is best effort; always continue this launch.
        cloud_res = CloudRes()
        short_game_id = getShortGameId(self.game_id)
        has_manual_feature = cloud_res.has_manual_game_feature(short_game_id)
        use_fever_bridge = sys.platform == "win32" and self.should_use_fever_bridge(installation)
        if use_fever_bridge:
            from fever_bridge import FeverBridge
            if app_state.fever_bridge is None:
                app_state.fever_bridge = FeverBridge(self.logger)
            try:
                if not app_state.fever_bridge.activate(self.game_id):
                    self.logger.error("平台托管登录仅支持 Windows")
                    self.last_start_error = "平台托管登录仅支持 Windows"
                    return False
            except Exception:
                safe_exception(self.logger, "启动平台托管登录失败")
                self.last_start_error = "平台托管登录启动失败；请确认真实发烧平台未在运行且 mpay 资源完整"
                return False
        elif app_state.fever_bridge is not None:
            app_state.fever_bridge.note_native_launch(self.game_id)
        start_args = ""
        if use_fever_bridge and installation.distribution_id != -1:
            # A Fever-hosted launch must use the distribution's launcher
            # parameters.  The installation record may contain the manually
            # maintained standalone parameters (including --is_multi_start)
            # from an older hotfix; those parameters deliberately bypass the
            # Fever IPC path and must not leak into a hosted launch.
            launcher_data = self.get_launcher_data_for_distribution(
                installation.distribution_id
            ) or {}
            start_args = str(launcher_data.get("startup_params") or "")
            start_args = _append_dx_startup_params(start_args, launcher_data)
        elif not use_fever_bridge and has_manual_feature:
            # Even an empty manual cloud entry takes precedence over arguments
            # imported from Fever, which could claim the platform is present.
            start_args = str(cloud_res.get_start_argument(short_game_id) or "")
        elif not use_fever_bridge:
            start_args = installation.startup_args

        proxy_mgr = app_state.proxy_mgr
        if sys.platform != "win32":
            env = os.environ.copy()
            if proxy_mgr:
                env.update(proxy_mgr.get_proxy_env())
            if sys.platform == "darwin" and game_path.lower().endswith(".exe"):
                from macos_wine import launch
                try:
                    launch(installation, start_args, env)
                except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
                    self.last_start_error = str(error)
                    return False
                return True
            cmd = [game_path] + (shlex.split(start_args) if start_args else [])
            subprocess.Popen(cmd, env=env, shell=False)
            return True

        game_path = os.path.normpath(game_path)
        game_dir = os.path.dirname(game_path)
        if use_fever_bridge and not cloud_res.is_should_start_from_exe_path(short_game_id):
            game_dir = self._root_from_executable(game_path, installation.startup_path) or game_dir

        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 1  # SW_SHOWNORMAL

        env = os.environ.copy()
        env['COMSPEC'] = os.environ.get('COMSPEC', '%SystemRoot%\\system32\\cmd.exe')
        env['SYSTEMROOT'] = os.environ.get('SYSTEMROOT', '%SystemRoot%')
        if proxy_mgr:
            env.update(proxy_mgr.get_proxy_env())
        from windows_game_launch import with_high_dpi, shell_execute_with_environment
        high_dpi = self.high_dpi_state(installation)["enabled"]
        if high_dpi:
            env = with_high_dpi(env)
        self.logger.info(f"游戏高 DPI 启动覆盖: {'开启' if high_dpi else '关闭'}")
        launch_options = {
            "cwd": game_dir, "env": env, "shell": False, "startupinfo": startupinfo,
            "creationflags": 0x00000008 | 0x00000200,  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        }

        try:
            cmd_line = f'cmd.exe /s /c "start "" /d "{game_dir}" "{game_path}"'
            if start_args:
                cmd_line += f" {start_args}"
            subprocess.Popen(cmd_line + '"', **launch_options)
        except Exception:
            safe_exception(self.logger, "cmd start启动失败，尝试使用ShellExecuteEx作为备选方案1")
        else:
            self.logger.info(f"成功使用 cmd start 启动游戏: {game_path}")
            return True

        try:
            if high_dpi:
                shell_execute_with_environment(game_path, start_args, game_dir, env)
                self.logger.info(f"成功使用ShellExecuteEx启动游戏: {game_path}")
            else:
                proxy_env = proxy_mgr.get_proxy_env() if proxy_mgr else {}
                original_env = {}
                try:
                    for key, value in proxy_env.items():
                        original_env[key] = os.environ.get(key)
                        os.environ[key] = value

                    import ctypes
                    SEE_MASK_NOASYNC = 0x00000100

                    class SHELLEXECUTEINFO(ctypes.Structure):
                        _fields_ = [
                            ("cbSize", ctypes.c_uint32),
                            ("fMask", ctypes.c_ulong),
                            ("hwnd", ctypes.c_void_p),
                            ("lpVerb", ctypes.c_wchar_p),
                            ("lpFile", ctypes.c_wchar_p),
                            ("lpParameters", ctypes.c_wchar_p),
                            ("lpDirectory", ctypes.c_wchar_p),
                            ("nShow", ctypes.c_int),
                            ("hInstApp", ctypes.c_void_p),
                            ("lpIDList", ctypes.c_void_p),
                            ("lpClass", ctypes.c_wchar_p),
                            ("hkeyClass", ctypes.c_void_p),
                            ("dwHotKey", ctypes.c_uint32),
                            ("hIcon", ctypes.c_void_p),
                            ("hProcess", ctypes.c_void_p)
                        ]

                    shell_info = SHELLEXECUTEINFO()
                    shell_info.cbSize = ctypes.sizeof(shell_info)
                    shell_info.fMask = SEE_MASK_NOASYNC
                    shell_info.lpVerb = "open"
                    shell_info.lpFile = game_path
                    shell_info.lpDirectory = game_dir
                    shell_info.lpParameters = start_args if start_args else None
                    shell_info.nShow = 1  # SW_SHOWNORMAL

                    shell32 = ctypes.WinDLL('shell32.dll')
                    result = shell32.ShellExecuteExW(ctypes.byref(shell_info))

                    if not result:
                        raise Exception("ShellExecuteExW返回失败")
                    self.logger.info(f"成功使用ShellExecuteEx启动游戏: {game_path}")
                finally:
                    for key, value in original_env.items():
                        if value is None:
                            os.environ.pop(key, None)
                        else:
                            os.environ[key] = value
        except Exception:
            safe_exception(self.logger, "ShellExecuteEx启动失败，使用普通 Popen 备选启动2")
        else:
            return True

        cmd = [game_path] + (shlex.split(start_args) if start_args else [])
        subprocess.Popen(cmd, **launch_options)
        return True

    def _build_unique_shortcut_path(self, shortcut_dir: str, base_name: str) -> str:
        safe_name = str(base_name or "").strip() or self.game_id
        candidate = os.path.join(shortcut_dir, f"{safe_name}.lnk")
        if not os.path.exists(candidate):
            return candidate
        suffix = 2
        while True:
            candidate = os.path.join(shortcut_dir, f"{safe_name}-{suffix}.lnk")
            if not os.path.exists(candidate):
                return candidate
            suffix += 1

    def _find_existing_tool_launch_shortcut(self, shortcut_dir: str, expected_target: str, expected_args: str) -> str:
        try:
            import win32com.client
            shell = win32com.client.Dispatch("WScript.Shell")
            expected_target_norm = os.path.normcase(os.path.normpath(expected_target or ""))
            expected_args_normalized = (expected_args or "").strip()
            for name in os.listdir(shortcut_dir):
                if not name.lower().endswith(".lnk"):
                    continue
                shortcut_path = os.path.join(shortcut_dir, name)
                try:
                    shortcut = shell.CreateShortcut(shortcut_path)
                    actual_target = os.path.normcase(os.path.normpath((shortcut.Targetpath or "").strip()))
                    actual_args = (shortcut.Arguments or "").strip()
                    if actual_target == expected_target_norm and actual_args == expected_args_normalized:
                        return shortcut_path
                except Exception:
                    continue
        except Exception as e:
            safe_exception(self.logger, "扫描已有工具快捷方式失败")
        return ""

    def create_tool_launch_shortcut(
        self, icon_source_path: str = "", installation_id: str = ""
    ) -> bool:
        """创建通过工具启动游戏的桌面快捷方式。
        
        快捷方式目标为工具启动脚本，参数为 --uri "idvlogin://start?game_id=xxx"，
        Windows 图标来自游戏 exe；macOS 使用启动器目录中的游戏图标。
        """
        if sys.platform == "darwin":
            from macos_desktop import create_shortcut
            installation = self.get_installation(installation_id)
            try:
                catalog = CloudRes().dynamic_game_catalog.get_game(self.game_id) or {}
                icon_url = catalog.get("icon") or ""
                if not icon_url and installation and installation.distribution_id != -1:
                    launcher = self.get_launcher_data_for_distribution(installation.distribution_id) or {}
                    icon_url = launcher.get("icon") or launcher.get("logo") or ""
                _, icon_set = create_shortcut(
                    f"{self.get_installation_display_name(installation_id)}(IDV-LOGIN)",
                    self.game_id, installation.installation_id if installation else "",
                    icon_url=icon_url,
                )
                if not icon_set:
                    self.logger.warning("快捷方式已创建，但未能取得或设置游戏图标；可联网后重新创建")
                return True
            except (OSError, ValueError):
                safe_exception(self.logger, "创建 Mac 游戏快捷方式失败")
                return False
        if sys.platform != "win32":
            return False
        
        # 查找 点我启动工具.bat：从当前脚本目录开始，向上最多找 3 层
        # 打包后布局: {app}/python-embed/python.exe, {app}/src/*, {app}/点我启动工具.bat
        # 开发环境布局: {dev}/src/*, {dev}/tools/点我启动工具.bat
        script_dir = os.path.dirname(os.path.abspath(__file__))
        bat_path = ""
        search_dir = script_dir
        for _ in range(4):
            candidate = os.path.join(search_dir, "点我启动工具.bat")
            if os.path.exists(candidate):
                bat_path = candidate
                break
            # 也检查 tools/ 子目录（开发环境）
            candidate_tools = os.path.join(search_dir, "tools", "点我启动工具.bat")
            if os.path.exists(candidate_tools):
                bat_path = candidate_tools
                break
            search_dir = os.path.dirname(search_dir)
        
        if not bat_path:
            self.logger.error("未找到 点我启动工具.bat")
            return False
        
        # 桌面路径
        try:
            import ctypes.wintypes
            CSIDL_DESKTOP = 0
            buf = ctypes.create_unicode_buffer(260)
            ctypes.windll.shell32.SHGetFolderPathW(0, CSIDL_DESKTOP, 0, 0, buf)
            desktop_path = buf.value
        except Exception:
            desktop_path = os.path.join(os.path.expanduser("~"), "Desktop")
        
        if not os.path.exists(desktop_path):
            self.logger.error("桌面路径不存在")
            return False
        
        try:
            import win32com.client
            
            installation = self.get_installation(installation_id)
            name = f"{self.get_installation_display_name(installation_id)}(IDV-LOGIN)"
            
            shell = win32com.client.Dispatch("WScript.Shell")
            if installation:
                uri_arg = (
                    f'idvlogin://start?game_id={self.game_id}'
                    f'&installation_id={installation.installation_id}'
                )
            else:
                uri_arg = f'idvlogin://start?game_id={self.game_id}'
            expected_args = f'--uri "{uri_arg}"'
            existing_shortcut = self._find_existing_tool_launch_shortcut(desktop_path, bat_path, expected_args)
            if existing_shortcut:
                self.logger.info("已存在工具启动快捷方式，跳过创建")
                return True

            shortcut_path = self._build_unique_shortcut_path(desktop_path, name)
            shortcut = shell.CreateShortCut(shortcut_path)
            
            # 目标和参数 - 使用 bat 文件
            shortcut.Targetpath = bat_path
            shortcut.Arguments = expected_args
            shortcut.WorkingDirectory = os.path.dirname(bat_path)
            shortcut.Description = f"通过登录助手启动 {name}"
            
            # 图标：优先使用游戏 exe，否则使用 icon.ico
            icon_ico = os.path.join(os.path.dirname(bat_path), "icon.ico")
            if icon_source_path and os.path.exists(icon_source_path):
                icon_path = icon_source_path
            elif os.path.exists(icon_ico):
                icon_path = icon_ico
            else:
                icon_path = bat_path
            shortcut.IconLocation = f"{icon_path},0"
            
            shortcut.save()
            self.logger.info("创建工具启动快捷方式成功")
            return True
        except Exception as e:
            safe_exception(self.logger, "创建工具启动快捷方式失败")
            return False

    def get_root_path(self, installation_id: str = "") -> str:
        """获取游戏根目录"""
        installation = self.get_installation(installation_id)
        if not installation or not installation.path:
            return ""
        startup_path = str(installation.startup_path or "").replace("\\", "/")
        relative_parts = [
            part for part in startup_path.split("/")
            if part not in ("", ".")
        ]
        if relative_parts and ".." not in relative_parts:
            root = installation.path
            for _part in relative_parts:
                root = os.path.dirname(root)
            return root
        return os.path.dirname(installation.path)
    
    def _normalize_distribution_ids(self, distributions: List) -> List[int]:
        result = []
        for dist in distributions:
            dist_id = None
            if isinstance(dist, dict):
                dist_id = dist.get("distribution_id")
                if dist_id is None:
                    dist_id = dist.get("app_id")
            else:
                dist_id = dist
            if dist_id is None:
                continue
            try:
                result.append(int(dist_id))
            except (TypeError, ValueError):
                continue
        return result

    def identify_installation_distribution(
        self,
        installation_id: str,
        distribution_options: List,
        file_info_by_distribution: Dict[int, dict],
        launcher_data_by_distribution: Optional[Dict[int, dict]] = None,
        force: bool = False,
        progress_callback=None,
        cancel_check=None,
    ) -> int:
        """Identify and apply the closest cloud distribution for an install.

        The closest manifest wins by mismatched-file count.  Ties use the
        first cloud-configured distribution.  When manifests cannot be scored,
        the first distribution is still selected.  The owning ``GameManager``
        is responsible for persisting the mutated installation.
        """
        installation = self.get_installation(installation_id)
        if installation is None or (installation.distribution_id != -1 and not force):
            return installation.distribution_id if installation else -1
        if not installation.path or not os.path.exists(installation.path):
            return -1

        ordered_distribution_ids = list(dict.fromkeys(
            self._normalize_distribution_ids(distribution_options or [])
        ))
        if not ordered_distribution_ids:
            return installation.distribution_id

        candidates = []
        for dist_id in ordered_distribution_ids:
            file_info = file_info_by_distribution.get(dist_id)
            files = file_info.get("files", []) if isinstance(file_info, dict) else []
            if not isinstance(files, list):
                continue
            relevant_files = [item for item in files if isinstance(item, dict) and item.get("op", 1) == 1]
            if relevant_files:
                candidates.append((dist_id, relevant_files))

        launcher_data_by_distribution = launcher_data_by_distribution or {}
        first_distribution_id = ordered_distribution_ids[0]
        selected_distribution_id = first_distribution_id
        mismatch_count = None
        hash_cache = {}
        total_files = sum(len(files) for _, files in candidates)
        checked_files = 0

        def report_file():
            nonlocal checked_files
            checked_files += 1
            progress_callback(checked_files, total_files)

        try:
            for dist_id, files in candidates:
                launcher_data = launcher_data_by_distribution.get(dist_id, {})
                startup_path = str(
                    launcher_data.get("startup_path")
                    or installation.startup_path
                    or os.path.basename(installation.path)
                )
                _, mismatched = self.version_check(
                    files,
                    installation.installation_id,
                    hash_cache,
                    root_path=self._root_from_executable(installation.path, startup_path),
                    progress_callback=report_file if progress_callback else None,
                    cancel_check=cancel_check,
                )
                # Strictly smaller scores win; equal scores keep cloud order.
                count = len(mismatched)
                if mismatch_count is None or count < mismatch_count:
                    mismatch_count = count
                    selected_distribution_id = dist_id
        except InterruptedError:
            raise
        except OSError:
            safe_exception(self.logger, "识别游戏分发时读取文件失败")
            selected_distribution_id = first_distribution_id
            mismatch_count = None

        selected_file_info = file_info_by_distribution.get(
            selected_distribution_id, {}
        )
        selected_launcher_data = launcher_data_by_distribution.get(
            selected_distribution_id, {}
        )
        self._claim_distribution(installation, selected_distribution_id)
        if mismatch_count == 0 and isinstance(selected_file_info, dict):
            if selected_file_info.get("version_code") is not None:
                installation.installed_version = str(
                    selected_file_info.get("version_code") or ""
                )
            if selected_file_info.get("app_content_id") is not None:
                installation.content_id = selected_file_info.get("app_content_id")
        if isinstance(selected_launcher_data, dict):
            startup_path = str(selected_launcher_data.get("startup_path") or "")
            if self._is_safe_startup_path_for_executable(
                installation.path, startup_path
            ):
                installation.startup_path = startup_path
            elif not installation.startup_path:
                installation.startup_path = os.path.basename(installation.path)
            installation.startup_args = str(
                selected_launcher_data.get("startup_params") or ""
            )
        installation.updated_at = int(time.time())
        score_text = (
            f"{mismatch_count} 个文件不匹配"
            if mismatch_count is not None
            else "无法比较清单，使用首个分发"
        )
        self.logger.info(
            f"已识别安装记录 {installation.installation_id} 的分发: "
            f"{selected_distribution_id}（{score_text}）"
        )
        return selected_distribution_id

    @staticmethod
    def _is_safe_startup_path_for_executable(
        executable_path: str, startup_path: str
    ) -> bool:
        parts = [
            part for part in str(startup_path or "").replace("\\", "/").split("/")
            if part not in ("", ".")
        ]
        return bool(
            parts
            and ".." not in parts
            and not os.path.isabs(startup_path)
            and os.path.normcase(parts[-1])
            == os.path.normcase(os.path.basename(executable_path))
        )

    @classmethod
    def _root_from_executable(cls, executable_path: str, startup_path: str) -> str:
        if not cls._is_safe_startup_path_for_executable(
            executable_path, startup_path
        ):
            return os.path.dirname(executable_path)
        root_path = executable_path
        parts = [
            part for part in str(startup_path).replace("\\", "/").split("/")
            if part not in ("", ".")
        ]
        for _part in parts:
            root_path = os.path.dirname(root_path)
        return root_path

    @staticmethod
    def read_fever_version(root: str, content_id) -> str:
        if not root or not content_id:
            return ""
        versions = set()
        for state in (Path(root) / _FEVER_APP_STATE_DIRECTORY).glob("*_app.state"):
            try:
                with state.open(encoding="utf-8-sig") as handle:
                    version = json.load(handle).get("installed_contents", {}).get(str(content_id), {}).get("Version")
            except (OSError, ValueError, AttributeError):
                continue
            if isinstance(version, str) and version.strip():
                versions.add(version.strip())
        return versions.pop() if len(versions) == 1 else ""

    def get_fever_origin(self, installation: GameInstallation, file_info: dict) -> str:
        local = self.read_fever_version(
            self.get_root_path(installation.installation_id), file_info.get("app_content_id"),
        )
        if local or installation.source == "fever":
            return local
        return installation.installed_version

    def get_distributions(self) -> List[int]:
        """获取游戏可用的分发ID列表"""
        cloud_res = CloudRes()
        short_game_id = getShortGameId(self.game_id)
        distributions = cloud_res.get_download_distributions(short_game_id)
        return self._normalize_distribution_ids(distributions)

    def _distribution_source(self, distribution_id: int) -> str:
        cloud_res = CloudRes()
        return cloud_res.get_distribution_source(
            getShortGameId(self.game_id), distribution_id
        )

    def _distribution_cache_key(self, distribution_id: int) -> str:
        return f"{self._distribution_source(distribution_id)}:{int(distribution_id)}"
        
    def get_launcher_data_for_distribution(self, distribution_id: int) -> Optional[dict]:
        """获取指定分发ID的启动器数据"""
        cache = genv.get("launcher_data_cache", {})
        source = self._distribution_source(distribution_id)
        cache_key = self._distribution_cache_key(distribution_id)
        if isinstance(cache, dict):
            cached_data = cache.get(cache_key)
            if not cached_data and source == "cn":
                cached_data = cache.get(str(distribution_id))
            if isinstance(cached_data, dict) and cached_data:
                return cached_data
        cloud_res = CloudRes()
        short_game_id = getShortGameId(self.game_id)
        distributions = cloud_res.get_download_distributions(short_game_id)
        distribution_ids = self._normalize_distribution_ids(distributions)
        if distribution_ids and distribution_id not in distribution_ids:
            return None
        import requests
        try:
            if source == "oversea":
                url = (
                    "https://api.loadingbay.com/app/v1/game_library/app"
                    f"?force=1&app_id={distribution_id}"
                )
                headers = None
            else:
                url = (
                    "https://loadingbaycn.webapp.163.com/app/v1/game_library/app"
                    f"?force=1&app_id={distribution_id}"
                )
                headers = {"User-Agent": "", "channel": "mkt-h55"}
            session = requests.Session()
            session.trust_env = False
            response=session.get(url,headers=headers,timeout=10)
            if response.status_code!=200 or response.json().get("code")!=200:
                self.logger.error(f"请求启动器信息失败，状态码: {response.status_code}")
                return None
            data = response.json().get("data", {})
            if isinstance(cache, dict) and isinstance(data, dict) and data:
                cache[cache_key] = data
                genv.set("launcher_data_cache", cache, cached=False)
            return data
        except Exception as e:
            safe_exception(self.logger, "请求启动器信息失败")
        return None
    
    def get_file_distribution_info(self, distribution_id: int) -> Optional[dict]:
        """获取指定分发ID的文件分发信息"""
        cache = genv.get("file_distribution_info_cache", {})
        if not isinstance(cache, dict):
            cache = {}
        source = self._distribution_source(distribution_id)
        cache_key = self._distribution_cache_key(distribution_id)
        cached_data = cache.get(cache_key)
        if not cached_data and source == "cn":
            cached_data = cache.get(str(distribution_id))
        if isinstance(cached_data, dict) and cached_data:
            return cached_data
        try:
            import requests
            if source == "oversea":
                url = (
                    "https://api.loadingbay.com/app/v1/file_distribution/download_app"
                    f"?app_id={distribution_id}"
                )
                headers = None
            else:
                url = (
                    "https://loadingbaycn.webapp.163.com/app/v1/file_distribution/download_app"
                    f"?app_id={distribution_id}"
                )
                headers = {"User-Agent": "", "channel": "mkt-h55"}
            session = requests.Session()
            session.trust_env = False
            response=session.get(url,headers=headers,timeout=10)
            if response.status_code!=200 or response.json().get("code")!=200:
                return None
            data = response.json().get("data", {}).get("main_content", {})
            if isinstance(data, dict) and data:
                cache[cache_key] = data
                # Remote launcher data is immutable for one tool process.  Do
                # not persist it across launches, where a newer cloud version
                # may legitimately exist.
                genv.set("file_distribution_info_cache", cache, cached=False)
            return data
        except Exception as e:
            safe_exception(self.logger, "请求文件分发信息失败")
            return None
            
    def try_update(
        self,
        distribution_id: int,
        max_concurrent_files: int,
        installation_id: str = "",
        progress_file: str = "",
        control_file: str = "",
        is_update: bool = True,
        *,
        repair: bool = True,
        origin_version: Optional[str] = None,
    ) -> bool:
        """Install through the download core; hash local files only for repair."""
        self.last_update_async = False
        self.last_post_update_actions = None
        installation = self.get_installation(installation_id)
        if installation is None:
            self.logger.error("未找到要更新的游戏安装记录")
            return False
        dist_id = self._coerce_distribution_id(distribution_id)
        if installation.distribution_id not in (-1, dist_id):
            self.logger.error(
                f"安装记录分发不匹配: installation={installation.distribution_id}, request={dist_id}"
            )
            return False
        download_root = self.get_root_path(installation.installation_id)
        if not download_root or not os.path.exists(download_root):
            self.logger.error("游戏路径无效或不存在")
            return False
        file_distribution_info = self.get_file_distribution_info(dist_id)
        if not file_distribution_info:
            self.logger.error(f"未找到分发ID {dist_id} 的文件分发信息")
            return False
        target_version = file_distribution_info.get("version_code")
        content_id = file_distribution_info.get("app_content_id")
        if is_update:
            if origin_version is None:
                origin_version = installation.installed_version if repair else self.get_fever_origin(
                    installation, file_distribution_info,
                )
            repair = repair or not origin_version or not os.path.isfile(installation.path)
        else:
            repair = False
            origin_version = ""
        if not repair and not (target_version and content_id):
            return False

        repair_list_path = ""
        to_update = []
        if repair:
            files = file_distribution_info.get("files")
            if not files:
                return False
            _, to_update = self.version_check(files, installation.installation_id)
        if is_update and ((repair and not to_update) or (not repair and origin_version == target_version)):
            if repair:
                from install_actions import apply_post_update_actions
                self.last_post_update_actions = apply_post_update_actions(
                    download_root, file_distribution_info.get("install_script"), self.logger,
                )
            installation.distribution_id = dist_id
            installation.installed_version = target_version or installation.installed_version
            installation.content_id = content_id or installation.content_id
            installation.updated_at = int(time.time())
            installation.write_marker(self.game_id)
            self.logger.info("游戏已是最新版本，无需更新")
            return True

        if repair:
            repair_paths = [
                PureWindowsPath(item["path"]).as_posix() for item in to_update if item.get("path")
            ]
            repair_list_path = self._create_repair_list_file(repair_paths)
            if not repair_list_path:
                self.logger.error("创建 repair 列表文件失败")
                return False

        wine_settings = None
        if sys.platform == "darwin":
            from macos_wine import settings_for_installation
            wine_settings = settings_for_installation(installation)
        task_data = {
            "download_root": download_root,
            "macos_wine": wine_settings,
            "concurrent_files": max_concurrent_files,
            "directories": file_distribution_info.get("directories", []),
            "files": to_update,
            "version_code": file_distribution_info.get(
                "version_code", installation.installed_version
            ),
            "game_id": self.game_id,
            "installation_id": installation.installation_id,
            "distribution_id": dist_id,
            "content_id":file_distribution_info.get("app_content_id"),
            "oversea": self._distribution_source(dist_id) == "oversea",
            "repair_list_path": repair_list_path,
            "progress_file": os.path.abspath(progress_file) if progress_file else "",
            "control_file": os.path.abspath(control_file) if control_file else "",
            "original_version": origin_version,
            "is_update": bool(is_update),
            "install_script": file_distribution_info.get("install_script"),
            "start_args": installation.startup_args
            or CloudRes().get_start_argument(getShortGameId(self.game_id))
            or ""
        }
        task_file_path = self._create_download_task_file(task_data)
        if not task_file_path:
            self.logger.error("创建下载任务文件失败")
            return False
        if not self._spawn_download_process(task_file_path):
            self.logger.error("启动下载子进程失败")
            return False
        self.last_update_async = True
        return True

    def _create_download_task_file(self, task_data: dict) -> Optional[str]:
        try:
            workdir = genv.get("FP_WORKDIR", os.getcwd())
            os.makedirs(workdir, exist_ok=True)
            token = base64.urlsafe_b64encode(os.urandom(6)).decode("utf-8").rstrip("=")
            filename = f"download_task_{self.game_id}_{int(time.time())}_{token}.json"
            task_file_path = os.path.join(workdir, filename)
            with open(task_file_path, "w", encoding="utf-8") as f:
                json.dump(task_data, f, ensure_ascii=False)
            return task_file_path
        except Exception as e:
            safe_exception(self.logger, "创建下载任务文件失败")
            return None

    def _create_repair_list_file(self, repair_paths: List[str]) -> Optional[str]:
        try:
            workdir = genv.get("FP_WORKDIR", os.getcwd())
            if sys.platform == "darwin":
                # The Wine worker runs as the user and cannot enter root's state.
                from macos_wine import _make_user_directory, user_home
                workdir = str(_make_user_directory(user_home() / "Library/Application Support/idv-login/wine-download-core"))
            os.makedirs(workdir, exist_ok=True)
            token = base64.urlsafe_b64encode(os.urandom(6)).decode("utf-8").rstrip("=")
            filename = f"repair_{self.game_id}_{int(time.time())}_{token}.txt"
            file_path = os.path.join(workdir, filename)
            with open(file_path, "w", encoding="utf-8") as f:
                f.write("\n".join(repair_paths))
            if sys.platform == "darwin" and os.geteuid() == 0:
                from macos_desktop import desktop_user
                owner = desktop_user()
                os.chown(file_path, owner.pw_uid, owner.pw_gid)
            return file_path
        except Exception as e:
            safe_exception(self.logger, "创建repair列表文件失败")
            return None

    def _spawn_download_process(self, task_file_path: str) -> bool:
        try:
            command = genv.get("TOOL_COMMAND") + ["--download", task_file_path]
            script_dir = genv.get("SCRIPT_DIR", os.path.dirname(os.path.abspath(__file__)))
            creationflags = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0)
                if sys.platform == "win32"
                else 0
            )
            # The main process is already elevated during initialize().  A
            # second ShellExecute("runas") only creates a visible supervisor
            # console, so launch the download supervisor directly and silent.
            subprocess.Popen(
                command,
                cwd=script_dir,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
            return True
        except Exception as e:
            safe_exception(self.logger, "启动下载子进程失败")
            return False
    def version_check(
        self,
        files: List[dict],
        installation_id: str = "",
        hash_cache: Optional[Dict[str, str]] = None,
        root_path: str = "",
        progress_callback=None,
        cancel_check=None,
    ) -> Tuple[bool, List[dict]]:
        """检查游戏版本是否匹配, 返回需要更新的文件列表"""
        root_path = root_path or self.get_root_path(installation_id)
        if not root_path or not os.path.exists(root_path):
            return False, files
        to_update = []
        for file_info in files:
            if cancel_check:
                cancel_check()
            if file_info.get("op", 1) != 1:
                continue
            file_path = os.path.normpath(os.path.join(root_path, file_info.get("path", "")))
            if not os.path.exists(file_path):
                to_update.append(file_info)
            else:
                if hash_cache is not None and file_path in hash_cache:
                    local_xxh64 = hash_cache[file_path]
                else:
                    local_xxh64 = (
                        calculate_xxh64(file_path, cancel_check=cancel_check)
                        if cancel_check else calculate_xxh64(file_path)
                    )
                    if hash_cache is not None:
                        hash_cache[file_path] = local_xxh64
                if local_xxh64 != file_info.get("xxh", ""):
                    to_update.append(file_info)
            if progress_callback:
                progress_callback()
        return len(to_update) == 0, to_update

    def _extract_file_size(self, file_info: dict) -> int:
        for key in ["size", "file_size", "filesize", "length", "fileSize"]:
            value = file_info.get(key)
            if isinstance(value, (int, float)) and value >= 0:
                return int(value)
            if isinstance(value, str):
                try:
                    return int(value)
                except ValueError:
                    continue
        return 0

    def get_update_stats(
        self, distribution_id: int, installation_id: str = "", *, estimate_repair: bool = True,
    ) -> Optional[dict]:
        installation = self.get_installation(installation_id)
        if installation is None:
            return None
        dist_id = self._coerce_distribution_id(distribution_id)
        if installation.distribution_id not in (-1, dist_id):
            return None
        download_root = self.get_root_path(installation.installation_id)
        if not download_root or not os.path.exists(download_root):
            return None
        file_distribution_info = self.get_file_distribution_info(dist_id)
        if not file_distribution_info:
            return None
        target_version = str(file_distribution_info.get("version_code") or "")
        origin = installation.installed_version if estimate_repair else self.get_fever_origin(
            installation, file_distribution_info,
        )
        needs_update = bool(target_version and origin != target_version)
        if estimate_repair or not origin:
            _, to_update = self.version_check(
                file_distribution_info.get("files", []), installation.installation_id,
            )
            download_bytes = sum(self._extract_file_size(item) for item in to_update)
            file_count = len(to_update)
            needs_update = needs_update or bool(to_update)
        else:
            download_bytes = file_count = None if needs_update else 0
        usage = shutil.disk_usage(download_root)
        return {
            "needs_update": needs_update,
            "download_bytes": download_bytes,
            "file_count": file_count,
            "disk_free_bytes": usage.free,
            "disk_total_bytes": usage.total,
            "target_version": target_version,
        }

    def get_distribution_options(self) -> List[dict]:
        """获取游戏的分发选项"""
        cloud_res = CloudRes()
        short_game_id = getShortGameId(self.game_id)
        return cloud_res.get_download_distributions(short_game_id)
    
    def get_default_distribution(self) -> int:
        """优先使用云配置中的首个分发，否则使用首条本地安装。"""
        distributions = self.get_distributions()
        if distributions:
            return distributions[0]
        installation = self.get_installation()
        return installation.distribution_id if installation else -1

def _installation_change_locked(method):
    @wraps(method)
    def locked(self, *args, **kwargs):
        with self._save_lock:
            return method(self, *args, **kwargs)
    return locked


def _running_process_ids():
    """EnumProcesses returns IDs only; it does not open any process handle."""
    if sys.platform != 'win32':
        return set()
    enum = ctypes.WinDLL('psapi', use_last_error=True).EnumProcesses
    dword = ctypes.c_uint32
    enum.argtypes = [ctypes.POINTER(dword), dword, ctypes.POINTER(dword)]
    enum.restype = ctypes.c_int
    size = 1024
    while True:
        buffer = (dword * size)()
        needed = dword()
        if not enum(buffer, ctypes.sizeof(buffer), ctypes.byref(needed)):
            raise ctypes.WinError(ctypes.get_last_error())
        if needed.value < ctypes.sizeof(buffer):
            return set(buffer[:needed.value // ctypes.sizeof(dword)])
        size *= 2



class GameManager:
    GAMES_CACHE_KEY = "game_settings"
    INSTALLATIONS_CACHE_KEY = "game_installation_settings_v1"
    
    def __init__(self):
        self.logger = setup_logger()
        self._sdk_processes = {}
        self._sdk_process_lock = threading.Lock()
        self.games: Dict[str, Game] = {}
        self._save_lock = threading.RLock()
        self._fever_import_thread = None
        self._load_games()
        self.initialize_high_dpi_defaults()

    def _load_games(self):
        """从缓存中加载游戏设置"""
        try:
            game_settings = genv.get(self.GAMES_CACHE_KEY, {})
            installation_settings = genv.get(self.INSTALLATIONS_CACHE_KEY, {})
            if not isinstance(installation_settings, dict):
                installation_settings = {}
            migrated = False
            if game_settings and isinstance(game_settings, dict):
                for game_id, game_data in game_settings.items():
                    if not isinstance(game_data, dict):
                        continue
                    installation_state = installation_settings.get(game_id)
                    if installation_state is None:
                        installation_state = game_data.get("installation_state_v1")
                    if installation_state is None and game_data.get("installations"):
                        installation_state = {
                            "schema_version": 1,
                            "installations": game_data.get("installations", {}),
                        }
                    if installation_state is None and game_data.get("path"):
                        migrated = True
                    game = Game.from_dict(game_data, installation_state)
                    if game.legacy_projection_merged:
                        migrated = True
                    if (
                        isinstance(installation_state, dict)
                        and "legacy_projection" not in installation_state
                    ):
                        migrated = True
                    if game_data.get("installation_state_v1") or game_data.get("installations"):
                        migrated = True
                    self.games[game_id] = game
            if migrated:
                self._save_games()
                self.logger.info("已将旧版单路径游戏记录迁移为安装实例模型")
        except Exception as e:
            safe_exception(self.logger, "加载游戏设置失败")
            # 初始化空数据以恢复
            genv.set(self.GAMES_CACHE_KEY, {}, cached=True)

    def _pending_high_dpi_defaults(self):
        if sys.platform != "win32":
            return []
        default_games = CloudRes().get_high_dpi_default_game_ids()
        return [
            installation
            for game in self.games.values()
            if getShortGameId(game.game_id) in default_games
            for installation in game.installations.values()
            if "high_dpi" not in installation.settings
            and installation.path and os.path.isfile(installation.path)
        ]

    def initialize_high_dpi_defaults(self):
        """Persist an initial choice once, without replacing an existing setting."""
        with self._save_lock:
            if not self._pending_high_dpi_defaults():
                return 0
            try:
                return self._save_games(require_saved=True)
            except Exception:
                safe_exception(self.logger, "初始化高 DPI 默认设置失败，将在下次保存时重试")
                return 0

    def _save_games(self, *, require_saved=False):
        """保存游戏设置到缓存"""
        with self._save_lock:
            initialized = []
            try:
                for installation in self._pending_high_dpi_defaults():
                    initialized.append((installation, installation.settings, installation.updated_at))
                    installation.settings = {**installation.settings, "high_dpi": True}
                    installation.updated_at = int(time.time())
                game_settings = {game_id: game.to_dict() for game_id, game in self.games.items()}
                installation_settings = {
                    game_id: game.to_installation_state()
                    for game_id, game in self.games.items()
                }
                saved = genv.update_cached({
                    self.GAMES_CACHE_KEY: game_settings,
                    self.INSTALLATIONS_CACHE_KEY: installation_settings,
                })
                if saved is False and (require_saved or initialized):
                    raise OSError("无法保存游戏配置")
                return len(initialized)
            except Exception:
                for installation, settings, updated_at in initialized:
                    installation.settings = settings
                    installation.updated_at = updated_at
                if require_saved:
                    raise
                safe_exception(self.logger, "保存游戏设置失败")
                return 0

    def save_account_switching(self, settings, choices):
        """Game owns its list; global preferences and game choices commit together."""
        with self._save_lock:
            games = list(self.games.items())
            game_settings = {game_id: game.to_dict() for game_id, game in games}
            for game_id, data in game_settings.items():
                short = getShortGameId(game_id)
                if short in choices:
                    data['account_switching'] = choices[short]
            if genv.update_cached({
                'account_switching_settings': settings,
                self.GAMES_CACHE_KEY: game_settings,
            }, remove=('account_switching_active_installations',)) is False:
                raise OSError("无法保存游戏账号切换设置")
            for game_id, game in games:
                game.account_switching = dict(game_settings[game_id]['account_switching'])

    def migrate_account_switching(self):
        with self._save_lock:
            saved = genv.get('account_switching_settings', {})
            active = genv.get('account_switching_active_installations')
            if 'games' not in saved and active is None:
                return
            active = active or {}
            legacy = saved.get('games', {})
            choices = {}
            for game in self.games.values():
                if game.account_switching:
                    continue
                short = getShortGameId(game.game_id)
                installations = [item for item in game.installations.values() if item.path]
                preferred = next((item for item in installations
                                  if item.installation_id == active.get(short)), None)
                entries = [legacy.get(f'{short}:{item.installation_id}', {}) for item in installations]
                # Preserve the old effective list: active installation (including off),
                # otherwise the first enabled installation. Never union selections.
                choice = (legacy.get(f'{short}:{preferred.installation_id}', {}) if preferred else
                          next((entry for entry in entries if entry.get('enabled')), None))
                if choice is None:
                    choice = next((entry for entry in entries if entry), {})
                choices[short] = {'enabled': bool(choice.get('enabled', False)),
                                  'account_uuids': list(choice.get('account_uuids', []))}
            self.save_account_switching({key: value for key, value in saved.items() if key != 'games'}, choices)

    def get_game(self, game_id: str) -> Optional[Game]:
        """获取指定游戏ID的游戏信息"""
        if not game_id:
            return None
        if game_id not in self.games:
            for key in self.games.keys():
                if cmp_game_id(key, game_id):
                    return self.games.get(key)
        # 如果游戏ID不存在，则创建一个新的游戏记录
        if game_id not in self.games:
            with self._save_lock:
                existing = self.get_existing_game(game_id)
                if existing:
                    return existing
                self.games[game_id] = Game(game_id=game_id)
                self._save_games()
        return self.games.get(game_id)

    def get_existing_game(self, game_id: str) -> Optional[Game]:
        if not game_id:
            return None
        if game_id in self.games:
            return self.games.get(game_id)
        for key in self.games.keys():
            if cmp_game_id(key, game_id):
                return self.games.get(key)
        return None

    def find_matching_game_id(self, game_id: str) -> Optional[str]:
        if not game_id:
            return None
        for key in self.games.keys():
            if cmp_game_id(key, game_id):
                return key
        return None

    def get_game_or_temp(self, game_id: str) -> Optional[Game]:
        game = self.get_existing_game(game_id)
        if game:
            return game
        return Game(game_id=game_id)

    def note_sdk_process(self, game_id, process_id):
        """Track the PID reported by the SDK against the shared game title."""
        short = getShortGameId(game_id)
        try:
            pid = int(process_id)
        except (TypeError, ValueError):
            return
        if not short or pid <= 0 or pid == os.getpid():
            return
        with self._sdk_process_lock:
            self._sdk_processes[pid] = short
        game = self.get_existing_game(short)
        if game is not None:
            game.is_running = True

    def update_running_state(self):
        with self._sdk_process_lock:
            observed = dict(self._sdk_processes)
        running = set()
        if observed:
            try:
                alive = _running_process_ids()
            except Exception as error:
                self.logger.debug(
                    '无法确认原生游戏是否仍在运行，本轮不刷新其凭据: {}', type(error).__name__)
            else:
                with self._sdk_process_lock:
                    for pid, title in observed.items():
                        if pid in alive:
                            running.add(title)
                        elif self._sdk_processes.get(pid) == title:
                            self._sdk_processes.pop(pid, None)
        if app_state.fever_bridge is not None:
            running.update(app_state.fever_bridge.running_game_ids())
        with self._save_lock:
            for game in self.games.values():
                game.is_running = getShortGameId(game.game_id) in running

    def list_games(self) -> List[dict]:
        """列出所有已保存的游戏信息"""
        self.update_running_state()
        return sorted(
            [game.get_non_sensitive_data() for game in self.games.values()],
            key=lambda x: x["last_used_time"],
            reverse=True
        )

    @_installation_change_locked
    def add_game_installation(
        self,
        game_id: str,
        path: str,
        distribution_id: int = -1,
        installed_version: str = "",
        source: str = "manual",
        content_id=None,
        startup_path: str = "",
        startup_args: str = "",
        installation_id: str = "",
        *,
        game_name: str = "",
        installation_settings=None,
    ) -> Optional[GameInstallation]:
        if not game_id or not path:
            return None
        game = self.get_existing_game(game_id)
        created_game = game is None
        if created_game:
            game = Game(game_id=game_id)
        previous_name, previous_last_used = game.name, game.last_used_time
        previous_installations = game.installations.copy()
        previous_fields = [(item, vars(item).copy()) for item in previous_installations.values()]
        try:
            if game_name:
                game.name = game_name
            installation = game.add_installation(
                path=path,
                distribution_id=distribution_id,
                installed_version=installed_version,
                source=source,
                content_id=content_id,
                startup_path=startup_path,
                startup_args=startup_args,
                installation_id=installation_id,
            )
            if installation_settings:
                installation.settings = {**installation.settings, **installation_settings}
            if created_game:
                self.games[game_id] = game
            # The downloader reopens the recorded installation in another process.
            self._save_games(require_saved=True)
            return installation
        except Exception:
            if created_game:
                self.games.pop(game_id, None)
            else:
                game.name, game.last_used_time = previous_name, previous_last_used
                game.installations.clear()
                game.installations.update(previous_installations)
                for item, fields in previous_fields:
                    vars(item).update(fields)
            raise

    def identify_game_installation(
        self,
        game_id: str,
        installation_id: str,
        *,
        force: bool = False,
        persist: bool = True,
        progress_callback=None,
        cancel_check=None,
    ) -> int:
        """Classify one local install against every cloud distribution."""
        game = self.get_existing_game(game_id)
        installation = game.get_installation(installation_id) if game else None
        if installation is None:
            return -1
        if installation.distribution_id != -1 and not force:
            return installation.distribution_id
        distribution_options = game.get_distribution_options()
        distribution_ids = game._normalize_distribution_ids(distribution_options)
        if not distribution_ids:
            return installation.distribution_id
        file_info_by_distribution = {}
        launcher_data_by_distribution = {}
        for dist_id in distribution_ids:
            if cancel_check:
                cancel_check()
            launcher_data_by_distribution[dist_id] = (
                game.get_launcher_data_for_distribution(dist_id) or {}
            )
            file_info_by_distribution[dist_id] = (
                game.get_file_distribution_info(dist_id) or {}
            )
        before = installation.to_dict()
        result = game.identify_installation_distribution(
            installation.installation_id,
            distribution_options,
            file_info_by_distribution,
            launcher_data_by_distribution,
            force=force,
            progress_callback=progress_callback,
            cancel_check=cancel_check,
        )
        if persist and installation.to_dict() != before:
            self._save_games()
        return result

    @_installation_change_locked
    def set_game_path(
        self, game_id: str, path: str, *, identify=True, preserve_missing=False,
        progress_callback=None, cancel_check=None, read_marker=True,
    ) -> bool:
        if not game_id:
            return False
        game = self.get_game(game_id)
        if game is None:
            return False
        normalized = GameInstallation._normalize_path(path)
        marker = GameInstallation.read_marker(normalized) if read_marker else None
        installation = None
        if marker and cmp_game_id(marker.get("game_id", ""), game_id):
            installation = game.add_installation(
                path=normalized,
                distribution_id=marker.get("distribution_id", -1),
                installed_version=marker.get("installed_version", ""),
                source=marker.get("source", "download"),
                content_id=marker.get("content_id"),
                startup_path=marker.get("startup_path", os.path.basename(normalized)),
                startup_args=marker.get("startup_args", ""),
                installation_id=marker.get("installation_id", ""),
            )
        else:
            matching = next(
                (
                    item for item in game.installations.values()
                    if os.path.normcase(os.path.normpath(item.path or ""))
                    == os.path.normcase(os.path.normpath(normalized or ""))
                ),
                None,
            )
            if matching:
                installation = matching
            elif normalized:
                invalid_ids = [
                    item.installation_id
                    for item in game.installations.values()
                    if not item.path or not os.path.exists(item.path)
                ]
                if not preserve_missing:
                    for installation_id in invalid_ids:
                        game.remove_installation(installation_id)
                installation = game.add_installation(
                    normalized,
                    source="manual",
                    startup_path=os.path.basename(normalized),
                )
            else:
                default = game.get_installation()
                if default:
                    default.path = ""
                    default.updated_at = int(time.time())
        if installation is not None:
            if not installation.startup_path:
                installation.startup_path = os.path.basename(normalized)
            # A concrete distribution on an existing path is the persisted
            # result of an earlier classification.  Trust it instead of
            # hashing the game again whenever the same path is selected or
            # reconciled by launcher-status.
            if identify and installation.distribution_id == -1:
                self.identify_game_installation(
                    game_id,
                    installation.installation_id,
                    force=False,
                    persist=False,
                    progress_callback=progress_callback,
                    cancel_check=cancel_check,
                )
        game.last_used_time = int(time.time())
        self._save_games()
        return True

    def _high_dpi_target(self, game_id, installation_id, distribution_id):
        game = self.get_existing_game(game_id)
        installation = game.resolve_installation(
            installation_id, distribution_id
        ) if game else None
        if installation is None or (
            distribution_id != -1
            and installation.distribution_id != distribution_id
        ):
            raise ValueError("游戏安装记录已失效，请刷新后重试")
        return game, installation

    @_installation_change_locked
    def get_game_high_dpi(self, game_id, installation_id="", distribution_id=-1):
        game, installation = self._high_dpi_target(
            game_id, installation_id, distribution_id
        )
        return {
            **game.high_dpi_state(installation),
            "game_id": game.game_id,
            "installation_id": installation.installation_id,
            "distribution_id": installation.distribution_id,
        }

    @_installation_change_locked
    def set_game_high_dpi(self, game_id, enabled, installation_id="", distribution_id=-1):
        if type(enabled) is not bool:
            raise ValueError("高 DPI 设置必须为布尔值")
        game, installation = self._high_dpi_target(
            game_id, installation_id, distribution_id
        )
        if not game.high_dpi_state(installation)["configurable"]:
            raise ValueError("当前平台或安装记录不支持高 DPI 设置")
        previous_settings = dict(installation.settings)
        previous_updated = installation.updated_at
        try:
            game.set_installation_setting(
                "high_dpi", enabled, installation.installation_id,
                installation.distribution_id,
            )
            self._save_games(require_saved=True)
        except Exception:
            installation.settings = previous_settings
            installation.updated_at = previous_updated
            raise
        return self.get_game_high_dpi(
            game.game_id, installation.installation_id, installation.distribution_id
        )

    def set_game_auto_start(
        self,
        game_id: str,
        should_auto_start: bool,
        installation_id: str = "",
        distribution_id: int = -1,
    ) -> bool:
        """Set auto-start for one distribution installation."""
        if not game_id:
            return False
            
        game = self.get_game(game_id)
        if game:
            installation = game.resolve_installation(
                installation_id, distribution_id
            )
            explicit_scope = bool(installation_id) or (
                Game._coerce_distribution_id(distribution_id) != -1
            )
            if explicit_scope and installation is None:
                return False
            if installation is not None:
                for item in game.installations.values():
                    if item is not installation:
                        item.settings["auto_start"] = False
                        item.updated_at = int(time.time())
                installation.settings["auto_start"] = bool(should_auto_start)
                installation.updated_at = int(time.time())
            game.should_auto_start = should_auto_start
            game.last_used_time = int(time.time())
            self._save_games()
            return True
        return False

    def get_game_auto_start(
        self,
        game_id: str,
        installation_id: str = "",
        distribution_id: int = -1,
    ) -> dict:
        """Get auto-start for one distribution installation."""
        game = self.get_game(game_id)
        if game:
            installation = game.resolve_installation(
                installation_id, distribution_id
            )
            explicit_scope = bool(installation_id) or (
                Game._coerce_distribution_id(distribution_id) != -1
            )
            if explicit_scope and installation is None:
                return {"enabled": False, "path": "", "installation_id": ""}
            return {
                "enabled": bool(game.get_installation_setting(
                    "auto_start",
                    game.should_auto_start,
                    installation_id,
                    distribution_id,
                )),
                "path": installation.path if installation else "",
                "installation_id": (
                    installation.installation_id if installation else ""
                ),
            }
        return {"enabled": False, "path": "", "installation_id": ""}

    def rename_game(self, game_id: str, new_name: str) -> bool:
        """重命名游戏"""
        if not game_id or not new_name:
            return False
            
        game = self.get_game(game_id)
        if game:
            game.name = new_name
            game.last_used_time = int(time.time())
            self._save_games()
            return True
        return False

    @_installation_change_locked
    def remove_game_installation(self, game_id: str, installation_id: str) -> bool:
        game = self.get_existing_game(game_id)
        if not game or not game.remove_installation(installation_id):
            return False
        scoped_auto_start = [
            item.settings.get("auto_start")
            for item in game.installations.values()
            if "auto_start" in item.settings
        ]
        if scoped_auto_start:
            game.should_auto_start = any(scoped_auto_start)
        elif not game.installations:
            game.should_auto_start = False
        self._save_games()
        return True

    def set_fever_bridge_forced(
        self, game_id: str, distribution_id: int, forced: bool
    ) -> bool:
        game = self.get_existing_game(game_id)
        if not game or not game.set_fever_bridge_forced(
            distribution_id, forced
        ):
            return False
        self._save_games()
        return True

    def set_auto_close_setting(
        self,
        game_id: str,
        auto_close: bool,
        installation_id: str = "",
        distribution_id: int = -1,
    ) -> bool:
        """Set post-login auto-close for one distribution installation."""
        if not game_id:
            return False
            
        game = self.get_game(game_id)
        if game:
            installation = game.set_installation_setting(
                "auto_close_after_login",
                bool(auto_close),
                installation_id,
                distribution_id,
            )
            explicit_scope = bool(installation_id) or (
                Game._coerce_distribution_id(distribution_id) != -1
            )
            if explicit_scope and installation is None:
                return False
            game.auto_close_after_login = auto_close
            game.last_used_time = int(time.time())
            self._save_games()
            return True
        return False
    
    def get_auto_close_setting(
        self,
        game_id: str,
        installation_id: str = "",
        distribution_id: int = -1,
    ) -> bool:
        """Get post-login auto-close for one distribution installation."""
        game = self.get_game(game_id)
        if game:
            if (
                (installation_id or Game._coerce_distribution_id(distribution_id) != -1)
                and game.resolve_installation(installation_id, distribution_id) is None
            ):
                return False
            return bool(game.get_installation_setting(
                "auto_close_after_login",
                game.auto_close_after_login,
                installation_id,
                distribution_id,
            ))
        return False

    def list_auto_start_games(self) -> List[Game]:
        """列出所有设置为自动启动的游戏"""
        return [
            game for game in self.games.values()
            if game.get_auto_start_installation() is not None
        ]
    
    def set_login_delay(
        self,
        game_id: str,
        delay: int,
        installation_id: str = "",
        distribution_id: int = -1,
    ) -> bool:
        """Set login delay for one distribution installation."""
        if not game_id:
            return False
            
        game = self.get_game(game_id)
        if game:
            installation = game.set_installation_setting(
                "login_delay",
                int(delay),
                installation_id,
                distribution_id,
            )
            explicit_scope = bool(installation_id) or (
                Game._coerce_distribution_id(distribution_id) != -1
            )
            if explicit_scope and installation is None:
                return False
            game.login_delay = delay
            game.last_used_time = int(time.time())
            self._save_games()
            return True
        return False
    
    def get_login_delay(
        self,
        game_id: str,
        installation_id: str = "",
        distribution_id: int = -1,
    ) -> int:
        """Get login delay for one distribution installation."""
        game = self.get_game(game_id)
        if game:
            if (
                (installation_id or Game._coerce_distribution_id(distribution_id) != -1)
                and game.resolve_installation(installation_id, distribution_id) is None
            ):
                return 6
            return int(game.get_installation_setting(
                "login_delay",
                game.login_delay,
                installation_id,
                distribution_id,
            ))
        return 6

    def list_fever_games(self) -> List[dict]:
        if sys.platform != "win32":
            return []
        cached_games = genv.get(_FEVER_GAMES_CACHE_KEY, None)
        if isinstance(cached_games, list):
            return [dict(item) for item in cached_games if isinstance(item, dict)]

        with _FEVER_GAMES_CACHE_LOCK:
            # The startup import worker and the UI may arrive here together.
            # Only the first caller should enumerate the registry; all other
            # callers reuse this process-local genv snapshot.
            cached_games = genv.get(_FEVER_GAMES_CACHE_KEY, None)
            if isinstance(cached_games, list):
                return [
                    dict(item) for item in cached_games if isinstance(item, dict)
                ]

            result = self._read_fever_games_registry()
            genv.set(_FEVER_GAMES_CACHE_KEY, result, cached=False)
            return [dict(item) for item in result]

    def _read_fever_games_registry(self) -> List[dict]:
        """Read a fresh Fever registry snapshot without consulting the cache."""
        import winreg
        result = []
        try:
            base_path = r"Software\FeverGames\FeverGamesInstaller\game"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base_path) as key:
                index = 0
                while True:
                    try:
                        subkey_name = winreg.EnumKey(key, index)
                        subkey_path = f"{base_path}\\{subkey_name}"
                        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey_path) as subkey:
                            def read_value(name, default=None):
                                try:
                                    return winreg.QueryValueEx(subkey, name)[0]
                                except FileNotFoundError:
                                    return default

                            game_info_value = read_value("GameInfo")
                            install_path = read_value("LastInstallPath")
                            running_process_name = read_value("RunningProcessName")
                            startup_path = read_value("StartupPath")
                            version_code = read_value("VersionCode")
                            if not all([
                                game_info_value,
                                install_path,
                                running_process_name,
                                startup_path,
                            ]):
                                index += 1
                                continue
                            game_info_value = str(game_info_value)
                            if game_info_value.startswith("@ByteArray(") and game_info_value.endswith(")"):
                                game_info_value = game_info_value[11:-1]
                            decoded_bytes = base64.b64decode(game_info_value)
                            decoded_str = decoded_bytes.decode('utf-8')
                            game_info_json = json.loads(decoded_str)
                            game_id = game_info_json.get('game_id')
                            display_name = (
                                read_value("DisplayName")
                                or game_info_json.get('display_name')
                            )
                            if not game_id:
                                index += 1
                                continue
                            startup_path = str(startup_path)
                            executable_path = os.path.join(
                                install_path, str(running_process_name)
                            )
                            if not os.path.isfile(executable_path):
                                index += 1
                                continue
                            content_id = read_value("AppContentId")
                            result.append({
                                "fever_id": f"{game_id}:{subkey_name}",
                                "game_id": game_id,
                                "display_name": display_name,
                                "path": executable_path,
                                "install_root": str(install_path),
                                "distribution_id": int(subkey_name),
                                "version_code": str(version_code or ""),
                                "content_id": content_id,
                                "startup_path": startup_path,
                                "startup_args": str(
                                    read_value("StartupParams") or ""
                                ),
                            })
                            index += 1
                    except OSError:
                        break
        except Exception:
            self.logger.debug("读取Fever游戏列表失败")
        return result

    def initialize_downloadable_installation_versions(
        self, *, write_markers=True, progress_callback=None, cancel_check=None
    ) -> int:
        cloud = CloudRes()
        changed_count = 0
        for game in self.games.values():
            short_game_id = getShortGameId(game.game_id)
            if not cloud.is_downloadable(short_game_id):
                continue
            pending = [
                item for item in game.installations.values()
                if item.path
                and os.path.isfile(item.path)
                and not item.installed_version
            ]
            if not pending:
                continue
            distribution_options = game.get_distribution_options()
            distribution_ids = game._normalize_distribution_ids(
                distribution_options
            )
            if not distribution_ids:
                continue
            file_info_by_distribution = {}
            launcher_data_by_distribution = {}
            for dist_id in distribution_ids:
                if cancel_check:
                    cancel_check()
                file_info_by_distribution[dist_id] = game.get_file_distribution_info(dist_id) or {}
                launcher_data_by_distribution[dist_id] = game.get_launcher_data_for_distribution(dist_id) or {}
            for installation in pending:
                if cancel_check:
                    cancel_check()
                before = (
                    installation.distribution_id,
                    installation.installed_version,
                    installation.content_id,
                    installation.startup_path,
                    installation.startup_args,
                )
                game.identify_installation_distribution(
                    installation.installation_id,
                    ([installation.distribution_id] if installation.distribution_id != -1
                     else distribution_options),
                    file_info_by_distribution,
                    launcher_data_by_distribution,
                    force=True,
                    progress_callback=progress_callback,
                    cancel_check=cancel_check,
                )
                after = (
                    installation.distribution_id,
                    installation.installed_version,
                    installation.content_id,
                    installation.startup_path,
                    installation.startup_args,
                )
                if after == before:
                    continue
                changed_count += 1
                if write_markers:
                    installation.write_marker(game.game_id)
                self.logger.info(
                    f"已检查本地游戏版本: {game.game_id}, installation={installation.installation_id}"
                )
        if changed_count:
            self._save_games()
        return changed_count

    def start_fever_auto_import(self) -> bool:
        from game_import import start_import
        start_import(self, source="startup")
        return True

    @_installation_change_locked
    def import_missing_fever_games(self, *, write_markers=True, cancel_check=None) -> List[str]:
        """Synchronously import complete Fever installs without local records."""
        imported = []
        changed = False
        for record in self.list_fever_games():
            if cancel_check:
                cancel_check()
            target_game_id = str(record.get("game_id") or "")
            target_path = str(record.get("path") or "")
            if not target_game_id or not target_path or not os.path.isfile(target_path):
                continue
            final_game_id = self.find_matching_game_id(target_game_id) or target_game_id
            game = self.get_existing_game(final_game_id)
            if game:
                normalized_target = os.path.normcase(os.path.normpath(target_path))
                path_record = next((
                    item for item in game.installations.values()
                    if os.path.normcase(os.path.normpath(item.path or ""))
                    == normalized_target
                ), None)
                record_distribution_id = game._coerce_distribution_id(
                    record.get("distribution_id", -1)
                )
                distribution_record = game.get_installation_for_distribution(
                    record_distribution_id
                )
                if path_record is not None:
                    compatible_distribution = path_record.distribution_id in (
                        -1,
                        record_distribution_id,
                    )
                    record_version = str(record.get("version_code") or "")
                    hydrated = False
                    if compatible_distribution:
                        if (
                            path_record.distribution_id == -1
                            and record_distribution_id != -1
                        ):
                            game._claim_distribution(
                                path_record, record_distribution_id
                            )
                            hydrated = True
                        if not path_record.installed_version and record_version:
                            path_record.installed_version = record_version
                            hydrated = True
                        if (
                            path_record.content_id is None
                            and record.get("content_id") is not None
                        ):
                            path_record.content_id = record.get("content_id")
                            hydrated = True
                        if not path_record.startup_path and record.get("startup_path"):
                            path_record.startup_path = str(record["startup_path"])
                            hydrated = True
                        if not path_record.startup_args and record.get("startup_args"):
                            path_record.startup_args = str(record["startup_args"])
                            hydrated = True
                    if hydrated:
                        path_record.updated_at = int(time.time())
                        if write_markers:
                            path_record.write_marker(game.game_id)
                        changed = True
                        if final_game_id not in imported:
                            imported.append(final_game_id)
                    continue
                if distribution_record is not None:
                    continue
            imported_game_id = self.import_fever_game(
                final_game_id,
                distribution_id=record.get("distribution_id", -1),
                path=target_path,
                create_shortcut=False,
                notify=False,
                refresh_registry=False,
            )
            if imported_game_id and imported_game_id not in imported:
                imported.append(imported_game_id)

        if changed:
            self._save_games()
        return imported

    @_installation_change_locked
    def import_fever_game(
        self,
        game_id: str,
        distribution_id: int = -1,
        path: str = "",
        *,
        create_shortcut: bool = True,
        notify: bool = True,
        refresh_registry: bool = True,
        return_installation: bool = False,
    ) -> Optional[str]:
        if not game_id:
            return None
        if refresh_registry:
            # An explicit import is the only in-process operation that must see
            # registry changes made after startup.  Hold the same lock used by
            # readers so concurrent launcher-status calls reuse this refresh.
            with _FEVER_GAMES_CACHE_LOCK:
                genv.set(_FEVER_GAMES_CACHE_KEY, None, cached=False)
                fever_games = self.list_fever_games()
        else:
            fever_games = self.list_fever_games()
        target = None
        for item in fever_games:
            same_game = cmp_game_id(item.get("game_id"), game_id)
            same_distribution = (
                distribution_id == -1
                or item.get("distribution_id") == int(distribution_id)
            )
            same_path = not path or os.path.normcase(os.path.normpath(item.get("path", ""))) == os.path.normcase(os.path.normpath(path))
            if same_game and same_distribution and same_path:
                target = item
                break
        if not target:
            return None
        executable_path = target.get("path", "")
        if not executable_path:
            return None
        target_game_id = target.get("game_id")
        matched_game_id = self.find_matching_game_id(target_game_id)
        final_game_id = matched_game_id or target_game_id
        game = self.games.get(final_game_id)
        display_name = target.get("display_name")
        distribution_id = target.get("distribution_id", -1)
        if game:
            if display_name:
                game.name = display_name
        else:
            game = Game(
                game_id=final_game_id,
                name=display_name if display_name else final_game_id,
            )
            self.games[final_game_id] = game
        installation = game.add_installation(
            path=executable_path,
            distribution_id=distribution_id,
            installed_version=target.get("version_code", ""),
            source="fever",
            content_id=target.get("content_id"),
            startup_path=(
                target.get("startup_path") or os.path.basename(executable_path)
            ),
            startup_args=target.get("startup_args", ""),
        )
        # Fever's registry already provides the authoritative distribution,
        # version, content id, startup path, and startup arguments.  Do not
        # re-classify this installation by hashing every cloud distribution:
        # that is both redundant and needlessly expensive during import.
        if target.get("version_code"):
            installation.installed_version = str(target["version_code"])
        if target.get("content_id") is not None:
            installation.content_id = target.get("content_id")
        if create_shortcut:
            try:
                game.create_tool_launch_shortcut(
                    installation.path, installation.installation_id
                )
                if notify:
                    app_state.toast(f"成功导入发烧平台游戏，下次启动请使用桌面上的{game.name}(IDV-LOGIN)快捷方式", duration=3000)
            except Exception:
                safe_exception(self.logger, "导入Fever游戏后创建快捷方式失败")
        self._save_games()
        return (final_game_id, installation) if return_installation else final_game_id


if __name__ == "__main__":
    game_mgr = GameManager()

    game_mgr._save_games()
    g=game_mgr.get_game("h55")
    g.try_update(g.default_distribution,max_concurrent_files=1)
    
