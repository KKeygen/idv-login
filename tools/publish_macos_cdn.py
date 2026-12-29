#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Publish a build_macos_portable.py bundle: upload dependencies, emit code ZIP and installer.

Version, source and verification records belong to the build. This step preserves
them and writes only to --output. Reuse that directory to resume verified uploads.
"""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
from urllib.parse import urlsplit
import zipfile

CHUNK_SIZE = 32 * 1024**2


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def write_json(path, data):
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
    temporary.replace(path)


def publish(bundle, manifest_path, output, adapter=None):
    bundle, output = Path(bundle).resolve(), Path(output).resolve()
    adapter = Path(adapter).resolve(strict=True) if adapter else None
    original = json.loads(Path(manifest_path).read_text())
    if original['schema_version'] != 1:
        raise ValueError('Use the staging bundle and manifest from build_macos_portable.py')
    bundle_hash = digest(bundle)
    entry = next((item for item in original['bundles'] if item['sha256'] == bundle_hash), None)
    if entry is None:
        raise ValueError('Build bundle hash mismatch')
    output.mkdir(parents=True, exist_ok=True)
    receipts_path = output / 'upload-receipts.json'
    receipts = json.loads(receipts_path.read_text()) if receipts_path.exists() else {}

    with tempfile.TemporaryDirectory(prefix='.publish-', dir=output) as temporary, zipfile.ZipFile(bundle) as archive:
        work = Path(temporary)
        # Freeze the installer with the build, rather than mixing in the current checkout.
        installer = archive.read('idv-login/packages/run-mac-staging.sh').decode()
        if installer.count('BUNDLED_MANIFEST_B64=""') != 1:
            raise ValueError('Build must contain an installer template without an embedded manifest')
        subprocess.run(['/usr/bin/tar', '-xf', str(bundle), '-C', str(work),
                        '--exclude=idv-login/packages'], check=True)
        app = work / 'idv-login'
        if not (app / 'cdn_download.py').is_file():
            raise ValueError('Build is missing cdn_download.py; rebuild the staging bundle')
        records = json.loads((app / 'verification.json').read_text())

        components = entry.get('components')
        if components is None:
            deps = work / 'python-deps.zip'
            subprocess.run(['/usr/bin/ditto', '-c', '-k', '--keepParent', str(app / 'deps'), str(deps)], check=True)
            shutil.rmtree(app / 'deps')
            components = {}
            if adapter is None:
                raise ValueError('New runtimes require --upload-adapter; use --reuse-runtime when building to avoid uploads')
            for kind in ('python', 'wine', 'deps'):
                metadata = dict(entry[kind]) if kind != 'deps' else dict(entry['deps'], sha256=digest(deps))
                print(f'Publishing {metadata["filename"]}', flush=True)
                stream = archive.open('idv-login/packages/' + metadata['filename']) if kind != 'deps' else deps.open('rb')
                whole, chunks, size = hashlib.sha256(), [], 0
                with stream:
                    while data := stream.read(CHUNK_SIZE):
                        whole.update(data)
                        size += len(data)
                        sha = hashlib.sha256(data).hexdigest()
                        receipt = receipts.get(sha)
                        if receipt is None:
                            part = work / 'chunk.bin'
                            part.write_bytes(data)
                            result = subprocess.run(['node', str(adapter), '--file', str(part), '--file-ext', 'bin', '--verify'],
                                                    capture_output=True, text=True, timeout=900, check=True)
                            result = json.loads(result.stdout)
                            verified = result.get('verify', {})
                            if verified.get('matches') is not True or verified.get('sha256') != sha:
                                raise ValueError('CDN round-trip verification failed; rerun to resume')
                            receipt = {'sha256': sha, 'size': len(data), 'url': result['url']}
                        url = urlsplit(receipt['url'])
                        if (receipt['sha256'] != sha or receipt['size'] != len(data)
                                or url.scheme != 'https' or not url.hostname or url.username or url.password):
                            raise ValueError('Invalid upload receipt')
                        if sha not in receipts:
                            receipts[sha] = receipt
                            write_json(receipts_path, receipts)
                        chunks.append(dict(receipt, index=len(chunks)))
                        print(f'  chunk {len(chunks)} verified', flush=True)
                if not chunks or whole.hexdigest() != metadata['sha256'] or metadata.get('size', size) != size:
                    raise ValueError(f'{kind} component does not match the build manifest')
                components[kind] = dict(metadata, size=size, chunks=chunks)

        # No source changes or second compilation: keep the build's verification records.
        code = work / f'idv-login-{entry["version"]}-mac-code.zip'
        subprocess.run(['/usr/bin/ditto', '-c', '-k', '--keepParent', str(app), str(code)], check=True)
        new_entry = {key: entry[key] for key in ('version', 'architecture', 'commit', 'development_build',
                                                'min_macos', 'installation_space_bytes')}
        new_entry.update(archive=code.name, sha256=digest(code), size=code.stat().st_size, components=components)
        manifest = {'schema_version': 2, 'bundles': [new_entry]}
        payload = base64.b64encode(json.dumps(manifest).encode()).decode()
        script = work / 'run-mac-staging.sh'
        script.write_text(installer.replace('BUNDLED_MANIFEST_B64=""', f'BUNDLED_MANIFEST_B64="{payload}"', 1))
        script.chmod(0o755)
        records.append({'module': script.name, 'source_sha256': digest(script), 'commit_sha': entry['commit']})
        code.replace(output / code.name)
        script.replace(output / script.name)
        write_json(output / (code.stem + '.verification.json'), records)
        write_json(output / 'macos-runtime-manifest.json', manifest)
        write_json(output / 'macos-runtime-components.json', {'schema_version': 1, 'components': components})
        print(f'Ready: {output / code.name}', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle', required=True)
    parser.add_argument('--manifest', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--upload-adapter', help='Only needed when publishing new runtime components')
    args = parser.parse_args()
    publish(args.bundle, args.manifest, args.output, args.upload_adapter)
