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


def fetch(chunks, parts):
    command = ['/usr/bin/curl', '--disable', '--parallel', '--parallel-max', '4', '--parallel-immediate']
    for index, item in enumerate(chunks):
        if index:
            command.append('--next')
        command += ['--fail', '--location', '--globoff', '--show-error',
                    '--proto', '=https', '--proto-redir', '=https', '--tlsv1.2',
                    '--retry', '3', '--connect-timeout', '20', '--max-time', '600',
                    '--max-filesize', str(item['size']), '--output', str(parts / str(item['index'])),
                    '--url', item['url']]
        if not sys.stderr.isatty():
            command.append('--no-progress-meter')
    # curl owns parallelism and its single-line terminal progress meter.
    # Inspect every result below, even when another transfer failed.
    subprocess.run(command, check=False)


def download(component, cache, fetcher=fetch):
    validate(component)
    cache = Path(cache)
    cache.mkdir(parents=True, exist_ok=True, mode=0o700)
    destination = cache / component['sha256']
    partial = destination.with_suffix('.partial')
    parts = destination.with_suffix('.parts')
    if any(path.is_symlink() for path in (destination, partial, parts)):
        raise ValueError('缓存文件不能是符号链接')
    if destination.exists():
        if destination.stat().st_size == component['size'] and digest(destination) == component['sha256']:
            return destination
        destination.unlink()
    parts.mkdir(exist_ok=True, mode=0o700)
    chunks = component['chunks']
    with partial.open('r+b' if partial.exists() else 'w+b') as output:
        offset, resumed = 0, 0
        for item in chunks:
            current = output.read(item['size'])
            if len(current) != item['size'] or hashlib.sha256(current).hexdigest() != item['sha256']:
                break
            offset += item['size']
            resumed += 1
        output.seek(offset)
        output.truncate()
        pending = []
        for item in chunks[resumed:]:
            part = parts / str(item['index'])
            if part.is_symlink():
                raise ValueError('分块缓存不能是符号链接')
            if part.is_file() and part.stat().st_size == item['size'] and digest(part) == item['sha256']:
                continue
            part.unlink(missing_ok=True)
            pending.append(item)
        if pending:
            print(f'{component["filename"]}：并行下载 {len(pending)} 个分块（最多 4 路），'
                  f'已复用 {len(chunks) - len(pending)} 个分块', file=sys.stderr)
            fetcher(pending, parts)
        # Verify out-of-order completions too, so retries keep all good chunks.
        failed = []
        for item in chunks[resumed:]:
            part = parts / str(item['index'])
            if part.is_symlink():
                raise ValueError('分块缓存不能是符号链接')
            if not part.is_file() or part.stat().st_size != item['size'] or digest(part) != item['sha256']:
                part.unlink(missing_ok=True)
                failed.append(item['index'])
        for item in chunks[resumed:]:
            if item['index'] in failed:
                break
            part = parts / str(item['index'])
            with part.open('rb') as source:
                while data := source.read(1024**2):
                    output.write(data)
            output.flush()
            os.fsync(output.fileno())
            part.unlink()
        if failed:
            raise ValueError(f'有 {len(failed)} 个分块下载或校验失败；已保留通过校验的分块，请重试')
    if digest(partial) != component['sha256']:
        partial.unlink()
        raise ValueError('完整组件 SHA-256 不匹配')
    partial.replace(destination)
    # An interrupted assembly can leave a now-redundant part behind.
    for item in chunks:
        (parts / str(item['index'])).unlink(missing_ok=True)
    if not any(parts.iterdir()):
        parts.rmdir()
    print(f'{component["filename"]}：{len(chunks)} 个分块及整包校验通过', file=sys.stderr)
    return destination


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', required=True)
    parser.add_argument('--index', type=int, required=True)
    parser.add_argument('--component', choices=('python', 'deps', 'wine', 'wine_x86_64'), required=True)
    parser.add_argument('--cache', required=True)
    args = parser.parse_args()
    try:
        manifest = json.loads(Path(args.manifest).read_text())
        component = manifest['bundles'][args.index]['components'][args.component]
        print(download(component, args.cache))
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as error:
        print(f'下载失败：{error}', file=sys.stderr)
        sys.exit(1)
