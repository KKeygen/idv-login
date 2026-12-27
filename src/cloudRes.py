import sys
import threading
import queue
import time
import hashlib
import os
import queue
import threading
import time
import sys
import json
import re
import requests
from envmgr import genv
from logutil import setup_logger
from ssl_utils import should_verify_ssl
from channelHandler.channelUtils import cmp_game_id

logger = setup_logger()

# fetch_json_from_url 返回状态
_MODIFIED = "modified"
_NOT_MODIFIED = "not_modified"
_ERROR = "error"


# Self-contained: historical updaters cannot add a new module.
"""Verify cloud configurations through the pinned recovery root."""
import base64
import binascii
import json
import os
import tempfile

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec


RECOVERY_ROOT_PUBLIC_KEY_PEM = b'-----BEGIN PUBLIC KEY-----\nMFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEeJIRgqVMJv4Eru/C+2pn8jgb2ZUZ\n5RRz/+5+hg6c6BZC8ZcFr7ezY3fgDmpoV7S8pyMQuDUUhp/+pZuscLXy+w==\n-----END PUBLIC KEY-----\n'
KEYRING_DOMAIN = b'IDV-CLOUD-KEYRING-V1\0'

SIGNATURE_DOMAIN = b'IDV-CLOUD-CONFIG-V1\0'


def signatures_required():
    return True


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate JSON key')
        result[key] = value
    return result


def _reject_number(_value):
    raise ValueError('non-finite JSON number')


def canonical_cloud_config(data):
    """Parse strict JSON and return the signature record and canonical bytes."""
    parsed = json.loads(data.decode('utf-8'), object_pairs_hook=_unique_object,
                        parse_constant=_reject_number)
    if not isinstance(parsed, dict):
        raise ValueError('cloud configuration must be an object')
    record = parsed.pop('_signature')
    if not isinstance(record, dict) or set(record) != {'alg', 'value'} or record['alg'] != 'ECDSA-P256-SHA256-DER':
        raise ValueError('invalid cloud signature record')
    if not isinstance(record['value'], str):
        raise ValueError('invalid cloud signature value')
    canonical = json.dumps(parsed, sort_keys=True, separators=(',', ':'),
                           ensure_ascii=False, allow_nan=False).encode('utf-8')
    return record['value'], canonical


def _public_key(pem):
    if isinstance(pem, str):
        pem = pem.encode('ascii')
    key = serialization.load_pem_public_key(pem)
    if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve, ec.SECP256R1):
        raise ValueError('expected a P-256 public key')
    return key


def verified_keyring(record, previous=None):
    """A root-signed, complete replacement of the authorized signing keys."""
    if not isinstance(record, dict) or set(record) != {'version', 'keys', '_signature'}:
        raise ValueError('invalid signing keyring')
    if type(record['version']) is not int or record['version'] < 1:
        raise ValueError('invalid keyring version')
    keys = record['keys']
    if not isinstance(keys, list) or not 1 <= len(keys) <= 16 or not all(isinstance(k, str) for k in keys):
        raise ValueError('invalid authorized keys')
    signature, canonical = canonical_cloud_config(json.dumps(record, ensure_ascii=False).encode('utf-8'))
    _public_key(RECOVERY_ROOT_PUBLIC_KEY_PEM).verify(
        base64.b64decode(signature, validate=True), KEYRING_DOMAIN + canonical, ec.ECDSA(hashes.SHA256()))
    parsed = [_public_key(pem) for pem in keys]
    identifiers = [key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
                   for key in parsed]
    if len(set(identifiers)) != len(identifiers):
        raise ValueError('duplicate authorized key')
    if previous is not None:
        if record['version'] < previous['version']:
            raise ValueError('signing keyring rollback')
        if record['version'] == previous['version'] and canonical != canonical_cloud_config(
                json.dumps(previous, ensure_ascii=False).encode('utf-8'))[1]:
            raise ValueError('conflicting signing keyring at the same version')
    return parsed


def verify_cloud_config(data, *, trusted_keyring=None):
    """Verify the complete configuration using root-authorized signing keys."""
    try:
        if not isinstance(data, bytes):
            return False
        signature, canonical = canonical_cloud_config(data)
        keys = verified_keyring(json.loads(canonical)['signing_keys'], trusted_keyring)
        decoded = base64.b64decode(signature, validate=True)
        for key in keys:
            try:
                key.verify(decoded, SIGNATURE_DOMAIN + canonical, ec.ECDSA(hashes.SHA256()))
                return True
            except InvalidSignature:
                pass
        return False
    except (ValueError, TypeError, KeyError, UnicodeError, binascii.Error, InvalidSignature):
        return False


def write_signed_json(path, value):
    """Atomic public metadata writes, also usable by the historical backports."""
    directory = os.path.dirname(os.path.abspath(path))
    fd, temporary = tempfile.mkstemp(prefix='.cloud-', dir=directory)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(value, stream, ensure_ascii=False, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class CloudRes:
    # 单例实例
    _instance = None
    # 初始化标记
    _initialized = False
    
    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance
    
    def __init__(self, urls=[], cache_dir='./'):
        # 防止重复初始化
        if not self._initialized:
            # On macOS, hotfixmgr was imported before the overlay hook was installed.
            if sys.platform == 'darwin' and getattr(sys, 'frozen', False):
                import importlib
                import hotfixmgr
                if 'hotfixmgr' in getattr(hotfixmgr, '_get_active_overlay_paths', lambda: {})():
                    importlib.reload(hotfixmgr)
            self.urls = urls
            self.cache_dir = cache_dir
            self.cache_file = os.path.join(cache_dir, 'cache.json')
            self.signed_cache_file = os.path.join(cache_dir, 'cache.signed.json')
            self._trusted_keyring = None
            self._apply_lock = threading.RLock()
            self.signatures_required = True
            self._verified_payload = None
            self.local_data = self.load_local_cache()
            self.session = requests.Session()
            self.session.trust_env = False
            self._meta_lock = threading.Lock()
            from gamecatalog import DynamicGameCatalog
            self.dynamic_game_catalog = DynamicGameCatalog(cache_dir=self.cache_dir)
            self._initialized = True

    def _get_url_meta(self, url):
        """获取指定 URL 的 HTTP 缓存验证器"""
        all_meta = genv.get("_cloud_http_meta", {})
        return all_meta.get(url, {})

    def _set_url_meta(self, url, meta):
        """保存指定 URL 的 HTTP 缓存验证器"""
        with self._meta_lock:
            all_meta = dict(genv.get("_cloud_http_meta", {}))
            all_meta[url] = meta
            genv.set("_cloud_http_meta", all_meta, True)

    def fetch_json_from_url(self, urls=None, snapshot=None):
        return self._fetch_verified_json(urls, snapshot)

    def load_local_cache(self):
        import base64
        try:
            with open(self.signed_cache_file, 'r', encoding='utf-8') as stream:
                entry = json.load(stream)
            payload = base64.b64decode(entry['payload'], validate=True)
            if verify_cloud_config(payload, trusted_keyring=self._trusted_keyring):
                data = json.loads(payload)
                if type(data.get('lastModified')) is int and data['lastModified'] > 0:
                    self._trusted_keyring = data['signing_keys']
                    self._verified_payload = entry
                    return data
        except (OSError, ValueError, KeyError, TypeError, UnicodeError):
            pass
        logger.warning('没有有效签名的云配置缓存')
        return {}

    def update_cache_if_needed(self):
        results = queue.Queue()
        ready = threading.Event()
        deadline = time.monotonic() + 60
        snapshot = (self._verified_payload, self.local_data)
        urls = tuple(self.urls)

        def fetch(url):
            try:
                result = self.fetch_json_from_url([url], snapshot)
            except Exception:
                result = (_ERROR, None)
            results.put(result)

        def collect():
            applied = False
            try:
                for _ in urls:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    try:
                        status, data = results.get(timeout=remaining)
                    except queue.Empty:
                        break
                    if status == _ERROR:
                        continue
                    try:
                        self._apply_fetch_result(status, data, background=applied)
                    except OSError:
                        continue
                    applied = True
                    ready.set()
                if not applied:
                    self._apply_fetch_result(_ERROR, None)
            finally:
                ready.set()

        for url in urls:
            threading.Thread(target=fetch, args=(url,), daemon=True).start()
        threading.Thread(target=collect, daemon=True).start()
        ready.wait(max(0, deadline - time.monotonic()))

    def _apply_fetch_result(self, status, cloud_data, background=False):
        import base64
        if status == _ERROR or cloud_data is None:
            if status == _ERROR and not background:
                logger.warning('获取已签名云配置失败，将继续使用已验证缓存')
            return
        signed_cache = cloud_data if status == _NOT_MODIFIED else cloud_data[1]
        payload = base64.b64decode(signed_cache['payload'], validate=True)
        # Mirror downloads run concurrently: recheck trust and revision at commit time.
        with self._apply_lock:
            if not verify_cloud_config(payload, trusted_keyring=self._trusted_keyring):
                return
            data = json.loads(payload)
            revision = data.get('lastModified')
            current_revision = self.local_data.get('lastModified', 0)
            if type(revision) is not int or revision <= 0 or revision < current_revision:
                return
            if revision == current_revision:
                current = base64.b64decode(self._verified_payload['payload'], validate=True) if self._verified_payload else None
                if current is None or canonical_cloud_config(current)[1] != canonical_cloud_config(payload)[1]:
                    return
            write_signed_json(self.signed_cache_file, signed_cache)
            self._trusted_keyring = data['signing_keys']
            self._verified_payload = signed_cache
            self.local_data = data
            if not background:
                logger.info('已验证并保存云配置')

    def get_channelData(self, channelName,shortGameId):
        data=self.local_data.get('data', [])
        for item in data:
            if item.get('app_channel') == channelName and item.get('game_id') == shortGameId:
                return item
        return None

    def get_by_game_id(self,shortGameId):
        data=self.local_data.get('data', [])
        for item in data:
            if item.get('game_id') == shortGameId:
                return item
        return self.dynamic_game_catalog.get_cloud_config(shortGameId)
    
    def get_netease_style_pkgname_by_game_id(self,shortGameId):
        data=self.local_data.get('data', [])
        #正则匹配，netease style指的是package_name字段包含com.netease.A或者com.netease.A.B中的com.netease.A部分，且game_id匹配
        pattern = f"com\\.netease\\.[^.]+"
        for item in data:
            if item.get('game_id') == shortGameId and item.get('package_name') and re.match(pattern, item.get('package_name')):
                return item.get('package_name')
        return None
    
    #same with data, but key is feature_game_short_ids
    def get_feature_by_game_id(self,shortGameId):
        data=self.local_data.get('feature_game_short_ids', [])
        manual_feature = None
        for item in data:
            if item.get('game_id') == shortGameId:
                manual_feature = item
                break
        dynamic_feature = self.dynamic_game_catalog.get_feature(shortGameId)
        if manual_feature is None:
            return dynamic_feature
        if not dynamic_feature:
            return manual_feature
        if dynamic_feature.get('platform_type') == 'native':
            # Public visual metadata never grants a Fever distribution or
            # download capability, even if a manual feature has old defaults.
            return {**manual_feature, **dynamic_feature}

        # Keep hand-maintained behavior authoritative, but append distributions
        # discovered from LoadingBay (including the international catalog).
        merged = dict(manual_feature)
        merged_distributions = list(manual_feature.get('download_distributions', []))
        seen = set()
        for item in merged_distributions:
            value = item.get('distribution_id') if isinstance(item, dict) else item
            if isinstance(item, dict) and value is None:
                value = item.get('app_id')
            try:
                seen.add(int(value))
            except (TypeError, ValueError):
                pass
        for item in dynamic_feature.get('download_distributions', []):
            value = item.get('distribution_id') if isinstance(item, dict) else item
            if isinstance(item, dict) and value is None:
                value = item.get('app_id')
            try:
                normalized = int(value)
            except (TypeError, ValueError):
                continue
            if normalized not in seen:
                merged_distributions.append(item)
                seen.add(normalized)
        merged['download_distributions'] = merged_distributions
        distribution_sources = dict(manual_feature.get('distribution_sources', {}))
        for key, value in dynamic_feature.get('distribution_sources', {}).items():
            distribution_sources.setdefault(str(key), value)
        if distribution_sources:
            merged['distribution_sources'] = distribution_sources
        return merged

    def has_manual_game_feature(self, shortGameId):
        """Whether launcher behavior is explicitly maintained in cloudRes."""
        for item in self.local_data.get('feature_game_short_ids', []):
            if isinstance(item, dict) and cmp_game_id(item.get('game_id'), shortGameId):
                return True
        return False

    def is_fever_managed_game(self, shortGameId, distribution_id=-1):
        catalog_item = self.dynamic_game_catalog.get_game(shortGameId) or {}
        platform_type = catalog_item.get('platform_type')
        if platform_type:
            return platform_type == 'fever'
        feature = next((
            item for item in self.local_data.get('feature_game_short_ids', [])
            if isinstance(item, dict) and cmp_game_id(item.get('game_id'), shortGameId)
        ), None)
        distributions = feature.get('download_distributions', []) if feature else []
        normalized = []
        for item in distributions:
            value = item.get('distribution_id') if isinstance(item, dict) else item
            try:
                normalized.append(int(value))
            except (TypeError, ValueError):
                continue
        try:
            requested = int(distribution_id)
        except (TypeError, ValueError):
            requested = -1
        return requested in normalized if requested != -1 else bool(normalized)
    
    def get_all_by_game_id(self,shortGameId):
        data=self.local_data.get('data', [])
        result = []
        for item in data:
            if item.get('game_id') == shortGameId:
                result.append(item)
        return result

    def get_by_game_id_and_key(self,shortGameId,key):
        data=self.local_data.get('data', [])
        for item in data:
            if item.get('game_id') == shortGameId and item.get(key) != "" and item.get(key) != None:
                return item.get(key)
        dynamic_item = self.dynamic_game_catalog.get_cloud_config(shortGameId)
        if dynamic_item and dynamic_item.get(key) not in ("", None):
            return dynamic_item.get(key)
        return None

    def start_dynamic_game_catalog_update(self):
        """后台刷新可下载游戏与云端游戏 ID 映射。"""
        return self.dynamic_game_catalog.start_background_refresh()

    def get_dynamic_game_catalog(self):
        return self.dynamic_game_catalog.get_games()

    def get_dynamic_game_catalog_status(self):
        return self.dynamic_game_catalog.get_status()

    def resolve_cloud_game_id(self, game_id):
        """将 h55 类短代号转为 aec...-g-h55 形式。"""
        return self.dynamic_game_catalog.resolve_cloud_game_id(game_id)

    def get_version(self):
        return self.local_data.get('version', genv.get('VERSION'))

    def get_netease_qrcode_login_game_list(self):
        return self.local_data.get('netease_qrcode_login_game_list', [])

    def get_qrcode_app_channel(self,game_id):
        config = self.get_qrcode_login_config(game_id)
        return config.get('app_channel') if config else None

    def get_qrcode_login_config(self, game_id):
        """返回 netease_qrcode_login_game_list 中指定 game_id 的完整配置字典，
        包含 app_channel 以及 qrcode_channel_type、dst_jf_game_id、is_remember 等额外参数。"""
        game_list = self.get_netease_qrcode_login_game_list()
        for item in game_list:
            if cmp_game_id(item.get('game_id'), game_id):
                return item
        return None

    def get_announcement(self):
        return self.local_data.get('announcement', '')

    def get_downloadUrl(self):
        return self.local_data.get('downloadUrl', '')
    
    def get_detail(self):
        return self.local_data.get('detail', '')
    
    def get_detail_html(self):
        return self.local_data.get('detail_html', self.get_detail())
    
    def get_risk_wm(self):
        return self.local_data.get('risk_wm', '')
    
    def get_login_page(self):
        import base64
        import binascii
        for key in ('login_base64_page_fever', 'login_base64_page'):
            encoded = self.local_data.get(key, '')
            if not encoded:
                continue
            try:
                return base64.b64decode(encoded, validate=True).decode()
            except (binascii.Error, UnicodeDecodeError, TypeError, ValueError):
                logger.warning(f"云端页面字段无效，尝试兼容回退: {key}")
        return ""
    
    def get_shortcuts(self):
        return self.local_data.get('shortcuts', [])
    
    def is_update_critical(self):
        return self.local_data.get('critical_update', False)
    
    def get_start_argument(self,shortGameId):
        features = self.get_feature_by_game_id(shortGameId)
        if not features:
            return ""
        return features.get('start_argument', "")

    def get_download_distributions(self,shortGameId):
        features = self.get_feature_by_game_id(shortGameId)
        if not features:
            return []
        return features.get('download_distributions', [])

    def get_distribution_source(self, shortGameId, distribution_id):
        """Return ``cn`` or ``oversea`` for a LoadingBay distribution."""
        features = self.get_feature_by_game_id(shortGameId) or {}
        try:
            target_id = int(distribution_id)
        except (TypeError, ValueError):
            return "cn"
        for item in features.get('download_distributions', []):
            if not isinstance(item, dict):
                continue
            value = item.get('distribution_id', item.get('app_id'))
            try:
                if int(value) == target_id and item.get('source'):
                    return str(item.get('source'))
            except (TypeError, ValueError):
                continue
        sources = features.get('distribution_sources', {})
        if isinstance(sources, dict):
            source = str(sources.get(str(target_id)) or "").strip().lower()
            if source in ("cn", "oversea"):
                return source
        return "cn"
    
    def is_convert_to_normal(self,shortGameId):
        features = self.get_feature_by_game_id(shortGameId)
        if not features:
            return False
        return features.get('convert_to_normal', False)
    
    def is_downloadable(self,shortGameId):
        features = self.get_feature_by_game_id(shortGameId)
        if not features:
            return True
        return features.get('downloadable', True)

    def get_hotfixes(self):
        """返回云端下发的热更新配置列表。

        兼容字段名：hotfix。
        期望每个元素包含：need_hotfix_version, target_module, target_commit, note。
        """
        data = self.local_data or {}
        hotfixes = data.get("hotfix") or []
        if not isinstance(hotfixes, list):
            return []
        return hotfixes

    def get_no_proxy_domains(self):
        """返回云端下发的 NO_PROXY 域名列表。

        每个域名应以 '.' 开头以支持子域名匹配。
        例如：['.gameyw.netease.com', '.ps.netease.com']
        """
        data = self.local_data or {}
        domains = data.get("no_proxy_domains") or []
        if not isinstance(domains, list):
            return []
        return domains

    def should_start_from_exe_path(self):
        """返回需要从 exe 所在目录启动的 game_id 名单。

        名单记录的是游戏库接口反推出来的 game_id 字段（如 "h74"）。
        模拟发烧平台托管启动时，名单内的游戏继续以 exe 所在目录为工作目录，
        其余游戏以安装目录作为启动路径。
        """
        data = self.local_data or {}
        names = data.get("should_start_from_exe_path") or []
        if not isinstance(names, list):
            return []
        return [str(name) for name in names]

    def is_should_start_from_exe_path(self, shortGameId):
        return any(
            cmp_game_id(item, str(shortGameId))
            for item in self.should_start_from_exe_path()
        )

    def _fetch_verified_json(self, urls=None, snapshot=None):
        """Use only validators tied to the exact, previously verified cache."""
        import base64
        cache, local_data = snapshot if snapshot is not None else (self._verified_payload, self.local_data)
        current_version = local_data.get('lastModified', 0)
        cached_bytes = base64.b64decode(cache['payload'], validate=True) if cache else None
        current_payload = canonical_cloud_config(cached_bytes)[1] if cached_bytes else None
        cached_hash = hashlib.sha256(cached_bytes).hexdigest() if cached_bytes else None
        validators = cache.get('validators', {}) if cache else {}
        if not isinstance(validators, dict):
            validators = {}
        for url in self.urls if urls is None else urls:
            try:
                meta = validators.get(url, {})
                etag = (meta.get('etag') if isinstance(meta, dict)
                        and meta.get('payload_sha256') == cached_hash else None)
                headers = {'If-None-Match': etag} if cached_bytes and isinstance(etag, str) and etag else {}
                response = self.session.get(url, timeout=60, verify=should_verify_ssl(), headers=headers)
                if getattr(response, 'status_code', 200) == 304:
                    if headers:
                        return (_NOT_MODIFIED, None)
                    # A 304 without a matching validated cache is unusable.
                    response = self.session.get(url, timeout=60, verify=should_verify_ssl(), headers={})
                    if getattr(response, 'status_code', 200) == 304:
                        continue
                response.raise_for_status()
                payload = response.content
                if not verify_cloud_config(payload, trusted_keyring=self._trusted_keyring):
                    continue
                data = json.loads(payload)
                version = data.get('lastModified')
                if type(version) is not int or version <= 0:
                    continue
                if version < current_version:
                    continue
                if version == current_version and current_payload != canonical_cloud_config(payload)[1]:
                    continue
                # Store the ETag alongside the exact bytes it describes.
                etag = getattr(response, 'headers', {}).get('ETag')
                candidate = {'payload': base64.b64encode(payload).decode('ascii')}
                kept = dict(validators) if payload == cached_bytes else {}
                if isinstance(etag, str) and etag:
                    kept[url] = {'etag': etag, 'payload_sha256': hashlib.sha256(payload).hexdigest()}
                else:
                    kept.pop(url, None)
                if kept:
                    candidate['validators'] = kept
                if version == current_version:
                    return (_NOT_MODIFIED, candidate if candidate != cache else None)
                return (_MODIFIED, (data, candidate))
            except (requests.RequestException, ValueError, UnicodeError) as e:
                logger.debug(f'获取已签名云配置失败: {type(e).__name__}')
        return (_ERROR, None)
