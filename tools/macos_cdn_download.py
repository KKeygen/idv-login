#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Download manifest-pinned components, resuming only hash-verified chunks.

Runs with the verified private Python, before third-party dependencies exist.
TLS is handled by macOS curl; no pip, global Python, or remote code is involved.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def validate(component):
    chunks = component['chunks']
    if not chunks or sum(item['size'] for item in chunks) != component['size']:
        raise ValueError('分块总大小与完整文件不符')
    for index, item in enumerate(chunks):
        if item['index'] != index or not 0 < item['size'] <= 64 * 1024**2:
            raise ValueError('分块顺序或大小无效')
        url = urlsplit(item['url'])
        if url.scheme != 'https' or not url.hostname or url.username or url.password:
            raise ValueError('下载地址必须使用 HTTPS')
    for sha in [component['sha256'], *(item['sha256'] for item in chunks)]:
        if len(sha) != 64 or any(char not in '0123456789abcdef' for char in sha):
            raise ValueError('无效的 SHA-256')


def fetch(url, destination, size):
    subprocess.run([
        '/usr/bin/curl', '--disable', '--fail', '--location', '--silent', '--show-error',
        '--proto', '=https', '--proto-redir', '=https', '--tlsv1.2',
        '--retry', '3', '--connect-timeout', '20', '--max-time', '600',
        '--max-filesize', str(size), '--output', str(destination), url,
    ], check=True)


def download(component, cache, fetcher=fetch):
    validate(component)
    cache = Path(cache)
    cache.mkdir(parents=True, exist_ok=True, mode=0o700)
    destination = cache / component['sha256']
    partial = destination.with_suffix('.partial')
    if destination.is_symlink() or partial.is_symlink():
        raise ValueError('缓存文件不能是符号链接')
    if destination.exists():
        if destination.stat().st_size == component['size'] and digest(destination) == component['sha256']:
            return destination
        destination.unlink()
    with partial.open('r+b' if partial.exists() else 'w+b') as output:
        offset = 0
        for item in component['chunks']:
            output.seek(offset)
            current = output.read(item['size'])
            if len(current) == item['size'] and hashlib.sha256(current).hexdigest() == item['sha256']:
                offset += item['size']
                continue
            # Any incomplete/corrupt tail is discarded; previously verified bytes remain.
            output.seek(offset)
            output.truncate()
            print(f'{component["filename"]}：下载分块 {item["index"] + 1}/{len(component["chunks"])}', file=sys.stderr)
            fd, name = tempfile.mkstemp(prefix='chunk-', dir=cache)
            os.close(fd)
            chunk = Path(name)
            try:
                fetcher(item['url'], chunk, item['size'])
                if chunk.stat().st_size != item['size'] or digest(chunk) != item['sha256']:
                    raise ValueError('CDN 分块校验失败，已停止安装')
                with chunk.open('rb') as source:
                    while data := source.read(1024**2):
                        output.write(data)
                output.flush()
                os.fsync(output.fileno())
            finally:
                chunk.unlink(missing_ok=True)
            offset += item['size']
        output.truncate(offset)
    if digest(partial) != component['sha256']:
        partial.unlink()
        raise ValueError('完整组件 SHA-256 不匹配')
    partial.replace(destination)
    return destination


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', required=True)
    parser.add_argument('--index', type=int, required=True)
    parser.add_argument('--component', choices=('python', 'deps', 'wine'), required=True)
    parser.add_argument('--cache', required=True)
    args = parser.parse_args()
    try:
        manifest = json.loads(Path(args.manifest).read_text())
        component = manifest['bundles'][args.index]['components'][args.component]
        print(download(component, args.cache))
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as error:
        print(f'下载失败：{error}', file=sys.stderr)
        sys.exit(1)
