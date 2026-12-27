"""One-time data-only migration into the protected macOS working directory."""
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile


# Keep user choices and game registrations, never executable update state,
# module paths, cloud configuration or cached system-proxy restoration commands.
PREFERENCE_KEYS = frozenset({
    'game_settings', 'game_installation_settings_v1',
    'account_switching_settings', 'account_switching_active_installations',
    'account_switching_wizard_632_offered', 'mpay_account_heads',
    'CLOUD_SYNC_SETTINGS', 'SCAN_RECORD_ENABLED', 'autoFillData',
    'ignoredVersions', 'proxy_mode', 'proxy_mode_asked_0403',
    'proxy_mode_compat_prompted_0420', 'debug_mode_enabled',
    'channel_records_v2_migrated',
})
JSON_FILES = {'config.json': dict, 'channels-v2.json': list,
              'channels.json': list, 'fakeDevice.json': dict}
CERTIFICATE_FILES = ('root_ca_oversea_0213.pem', 'domain_cert_4.pem', 'domain_key_4.pem')


def _open_directory(path):
    """Anchor reads to descriptors; reject links in the legacy directory chain."""
    fd = os.open('/', os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in Path(path).absolute().parts[1:]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def _read_file(directory_fd, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError('旧数据包含非常规文件')
        return os.fdopen(fd, 'rb')
    except BaseException:
        os.close(fd)
        raise


def _copy_profile(source_fd, destination):
    destination.mkdir(mode=0o700)
    for name in os.listdir(source_fd):
        # Chromium's process locks are transient and often symbolic links.
        if name in {'SingletonLock', 'SingletonSocket', 'SingletonCookie'}:
            continue
        info = os.stat(name, dir_fd=source_fd, follow_symlinks=False)
        target = destination / name
        if stat.S_ISDIR(info.st_mode):
            child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=source_fd)
            try:
                _copy_profile(child, target)
            finally:
                os.close(child)
        else:
            with _read_file(source_fd, name) as source:
                with target.open('xb') as output:
                    os.chmod(target, 0o600)
                    shutil.copyfileobj(source, output)


def _copy_certificate_files(source_fd, destination, names):
    for name in names:
        try:
            source = _read_file(source_fd, name)
        except FileNotFoundError:
            continue
        with source, (destination / name).open('xb') as output:
            os.chmod(destination / name, 0o600)
            shutil.copyfileobj(source, output)


def migrate_legacy_state(source, destination, *, legacy_app=None):
    """Publish a complete migration atomically, leaving legacy data untouched."""
    source, destination = Path(source), Path(destination)
    if destination.exists():
        return
    try:
        source_fd = _open_directory(source)
    except FileNotFoundError:
        destination.mkdir(mode=0o700)
        return
    except OSError:
        raise RuntimeError('旧数据目录无法安全读取，已停止迁移；请检查目录权限和符号链接，旧文件未修改。') from None
    try:
        if legacy_app is not None:
            processes = subprocess.check_output(['/bin/ps', '-axo', 'command='], text=True)
            if any(str(legacy_app / entry) in processes for entry in ('bootstrap.py', 'src/main.py')):
                raise ValueError('旧工具仍在运行')
        with tempfile.TemporaryDirectory(prefix='.migrate-', dir=destination.parent) as temporary:
            staging = Path(temporary) / 'state'
            staging.mkdir(mode=0o700)
            copied = []
            for name, expected in JSON_FILES.items():
                if name == 'channels.json' and 'channels-v2.json' in copied:
                    continue
                try:
                    stream = _read_file(source_fd, name)
                except FileNotFoundError:
                    continue
                with stream:
                    data = json.load(stream)
                if not isinstance(data, expected):
                    raise ValueError(f'{name} 格式不正确')
                if name == 'config.json':
                    data = {key: value for key, value in data.items()
                            if key in PREFERENCE_KEYS or (key.startswith('auto-') and isinstance(value, str))}
                target = staging / name
                with target.open('x', encoding='utf-8') as output:
                    os.chmod(target, 0o600)
                    json.dump(data, output, ensure_ascii=False)
                copied.append(name)
            if 'config.json' in copied and 'channels-v2.json' not in copied:
                config_path = staging / 'config.json'
                config = json.loads(config_path.read_text(encoding='utf-8'))
                config.pop('channel_records_v2_migrated', None)
                config_path.write_text(json.dumps(config, ensure_ascii=False), encoding='utf-8')
            for profile in ('profile', 'webui_profile'):
                try:
                    profile_fd = os.open(profile, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=source_fd)
                except FileNotFoundError:
                    continue
                try:
                    _copy_profile(profile_fd, staging / profile)
                    copied.append(profile)
                finally:
                    os.close(profile_fd)
            _copy_certificate_files(source_fd, staging, CERTIFICATE_FILES)
            try:
                cert_fd = os.open('mitmproxy-conf', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=source_fd)
            except FileNotFoundError:
                pass
            else:
                try:
                    (staging / 'mitmproxy-conf').mkdir(mode=0o700)
                    _copy_certificate_files(cert_fd, staging / 'mitmproxy-conf',
                                            ('mitmproxy-ca.pem', 'mitmproxy-ca-cert.pem'))
                finally:
                    os.close(cert_fd)
            (staging / 'migration.json').write_text(
                json.dumps({'source': str(source), 'copied': copied}, ensure_ascii=False), encoding='utf-8')
            os.chmod(staging / 'migration.json', 0o600)
            os.rename(staging, destination)
        if copied:
            print('已迁移旧版账号、游戏记录和偏好设置；旧目录保留不变。')
    except (OSError, ValueError) as error:
        raise RuntimeError(
            '旧数据迁移未完成，已停止启动，不会按空账号继续。'
            f'请先退出旧工具并检查 {source} 中的数据后重试；旧文件未修改。'
            f'（{type(error).__name__}）'
        ) from None
    finally:
        os.close(source_fd)
