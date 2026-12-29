"""Prepare reviewable, version-specific trust backports without publishing them.

The delivery branch contains historical modules and MUST NOT be merged into main.
Its fixed commits are needed because old downloaders only understand src/<module>.py.
"""
import argparse
import ast
import difflib
import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]


def git(*args, data=None, env=None):
    return subprocess.run(['git', '-C', str(ROOT), *args], input=data, env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True).stdout


def function(source, name, class_name=None):
    nodes = ast.parse(source).body
    if class_name:
        nodes = next(n for n in nodes if isinstance(n, ast.ClassDef) and n.name == class_name).body
    return next((n for n in nodes if isinstance(n, ast.FunctionDef) and n.name == name), None)


def code(source, node):
    return ''.join(source.splitlines(True)[node.lineno - 1:node.end_lineno])


def replace_function(source, name, replacement, class_name=None):
    node = function(source, name, class_name)
    lines = source.splitlines(True)
    if node:
        lines[node.lineno - 1:node.end_lineno] = [replacement.rstrip() + '\n']
    elif class_name:
        cls = next(n for n in ast.parse(source).body if isinstance(n, ast.ClassDef) and n.name == class_name)
        lines[cls.end_lineno:cls.end_lineno] = ['\n' + replacement.rstrip() + '\n']
    else:
        # Insert before executable entry-point code, never after __main__ starts.
        first = next(n for n in ast.parse(source).body if isinstance(n, (ast.FunctionDef, ast.ClassDef)))
        lines[first.lineno - 1:first.lineno - 1] = [replacement.rstrip() + '\n\n']
    return ''.join(lines)


def cloud_backport(source, current, verifier):
    for node in reversed(ast.parse(source).body):
        if isinstance(node, ast.ImportFrom) and node.module == 'cloud_signature':
            lines = source.splitlines(True)
            del lines[node.lineno - 1:node.end_lineno]
            source = ''.join(lines)
    cls = next(n for n in ast.parse(source).body if isinstance(n, ast.ClassDef) and n.name == 'CloudRes')
    lines = source.splitlines(True)
    lines[cls.lineno - 1:cls.lineno - 1] = ['\n# Self-contained: historical updaters cannot add a new module.\n' + verifier + '\n\n']
    source = ''.join(lines)
    init = code(source, function(source, '__init__', 'CloudRes'))
    attributes = ('self.signed_cache_file =', 'self.signatures_required =', 'self._verified_payload =')
    init = ''.join(line for line in init.splitlines(True) if not line.strip().startswith(attributes))
    init = init.replace('            self.local_data = self.load_local_cache()', '''            self.signed_cache_file = os.path.join(cache_dir, 'cache.signed.json')
            self._trusted_keyring = None
            self._apply_lock = threading.RLock()
            self.signatures_required = True
            self._verified_payload = None
            self.local_data = self.load_local_cache()''')
    if "importlib.reload(hotfixmgr)" not in init:
        init = init.replace('        if not self._initialized:', '''        if not self._initialized:
            if sys.platform == 'darwin' and getattr(sys, 'frozen', False):
                import importlib
                import hotfixmgr
                if 'hotfixmgr' in getattr(hotfixmgr, '_get_active_overlay_paths', lambda: {})():
                    importlib.reload(hotfixmgr)''')
    source = replace_function(source, '__init__', init, 'CloudRes')
    for name in ('fetch_json_from_url', '_fetch_verified_json', 'load_local_cache',
                 'update_cache_if_needed', '_apply_fetch_result', 'get_hotfixes'):
        replacement = code(current, function(current, name, 'CloudRes'))
        if name == '_apply_fetch_result' and not function(source, '_apply_high_dpi_defaults', 'CloudRes'):
            replacement = replacement.replace('            if revision > current_revision:\n                self._apply_high_dpi_defaults()\n', '')
        source = replace_function(source, name, replacement, 'CloudRes')
    # These imports existed in later backports, but not all original releases.
    return 'import sys\nimport threading\nimport queue\nimport time\nimport hashlib\n' + source


def engine_backport(source, current, inline):
    source = source.replace('    if not source and not required:\n        return \'\'\n', '')
    source = 'import hashlib\nimport hmac\nimport re\n' + source
    download_name = '_hotfix_download_text' if inline else '_download_text'
    download = code(current, function(current, '_download_text')).replace('def _download_text(', 'def ' + download_name + '(')
    source = replace_function(source, download_name, download)
    source = replace_function(source, '_hotfix_source_hash', code(current, function(current, '_hotfix_source_hash')))
    apply_names = ['_hotfix_apply_one'] if inline else ['_apply_one', '_apply_one_overlay']
    for name in apply_names:
        node = function(source, name)
        if node is None:
            continue
        body = code(source, node)
        body = re.sub(r'(\b' + re.escape(download_name) + r'\(url,)\s*fallbacks\)', r'\1 fallbacks)', body)
        original = f'    ok, content, err = {download_name}(url, fallbacks)'
        fallbacks = 'fallbacks'
        if original not in body and f'    ok, content, err = {download_name}(url)' in body:
            original = f'    ok, content, err = {download_name}(url)'
            fallbacks = '[]'
        if original in body:
            body = body.replace(original, '''    try:
        expected_sha256 = _hotfix_source_hash(item, True)
    except ValueError as error:
        return False, str(error)
''' + f'    ok, content, err = {download_name}(url, {fallbacks}, expected_sha256)')
        elif '_get_verified_hotfix(' not in body:
            raise ValueError('unrecognized historical downloader: ' + name)
        if '        content = staged_source\n' in body:
            body = body.replace('        content = staged_source\n', '''        content = staged_source
    try:
        if hashlib.sha256(content).hexdigest() != _hotfix_source_hash(item, True):
            return False, '热更新源码 SHA-256 不匹配'
    except ValueError as error:
        return False, str(error)
''')
        source = replace_function(source, name, body)
    return source



def prepare(output, delivery_branch=None):
    output.mkdir(parents=True, exist_ok=False)
    config = json.loads((ROOT / 'assets/cloudRes.json').read_text())
    current_cloud = (ROOT / 'src/cloudRes.py').read_text()
    current_engine = (ROOT / 'src/hotfixmgr.py').read_text()
    verifier = (ROOT / 'src/cloud_signature.py').read_text()
    versions = sorted({v for item in config['hotfix'] for v in item['need_hotfix_version']})
    groups = {}
    for version in versions:
        inline = version.startswith(('v5.8.', 'v5.9.'))
        engine = 'main' if inline else 'hotfixmgr'
        refs = {'cloudRes': version, engine: version}
        for item in config['hotfix']:
            if version in item['need_hotfix_version'] and item['target_module'] in refs:
                refs[item['target_module']] = item['target_commit']
        groups.setdefault((inline, tuple(refs.items())), []).append(version)
    parent = git('rev-parse', 'HEAD').decode().strip()
    if delivery_branch:
        git('check-ref-format', 'refs/heads/' + delivery_branch)
        exists = subprocess.run(['git', '-C', str(ROOT), 'show-ref', '--verify', '--quiet', 'refs/heads/' + delivery_branch]).returncode == 0
        if exists:
            raise ValueError('delivery branch already exists; refusing replacement')
    entries, matrix = [], []
    for index, ((inline, pairs), targets) in enumerate(groups.items(), 1):
        directory = output / f'{index:02d}'
        directory.mkdir()
        generated = {}
        for module, ref in pairs:
            path = f'src/{module}.py'
            original = git('show', ref + ':' + path).decode()
            changed = (cloud_backport(original, current_cloud, verifier) if module == 'cloudRes'
                       else engine_backport(original, current_engine, inline))
            compile(changed, path, 'exec')
            (directory / (module + '.py')).write_text(changed)
            (directory / (module + '.diff')).write_text(''.join(difflib.unified_diff(
                original.splitlines(True), changed.splitlines(True), fromfile=ref + ':' + path, tofile=path)))
            generated[path] = changed.encode()
        commit = None
        if delivery_branch:
            with tempfile.TemporaryDirectory(prefix='cloud-migration-index-') as temp:
                env = dict(os.environ, GIT_INDEX_FILE=str(Path(temp) / 'index'))
                git('read-tree', parent, env=env)
                for path, value in generated.items():
                    blob = git('hash-object', '-w', '--stdin', data=value).decode().strip()
                    git('update-index', '--add', '--cacheinfo', '100644,' + blob + ',' + path, env=env)
                tree = git('write-tree', env=env).decode().strip()
                commit = git('commit-tree', tree, '-p', parent, data=('Backport cloud trust and SHA-256: ' + ', '.join(targets) + '\n').encode()).decode().strip()
                parent = commit
        for path, value in generated.items():
            entries.append({'need_hotfix_version': targets, 'target_module': Path(path).stem,
                            'target_commit': commit, 'source_sha256': hashlib.sha256(value).hexdigest(),
                            'note': '迁移云配置信任根并强制校验热更新源码 SHA-256'})
        matrix.append({'versions': targets, 'base_sources': dict(pairs), 'review_directory': directory.name,
                       'target_commit': commit, 'inline_updater': inline})
    if delivery_branch:
        git('update-ref', 'refs/heads/' + delivery_branch, parent, '0' * 40)
    # Keep existing compatible fixes: a skipped migration must not hide old updates.
    live = dict(config)
    live.pop('_signature', None)
    live['lastModified'] = max(int(time.time()), config['lastModified'] + 1)
    replaced = {(v, item['target_module']) for item in entries for v in item['need_hotfix_version']}
    live['hotfix'] = []
    for item in config['hotfix']:
        remaining = [v for v in item['need_hotfix_version'] if (v, item['target_module']) not in replaced]
        if remaining:
            live['hotfix'].append(dict(item, need_hotfix_version=remaining))
    live['hotfix'].extend(entries)
    for name, value in [('coverage.json', matrix), ('cloudRes.unsigned.json', live)]:
        (output / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
    print(f'Prepared {len(versions)} versions in {len(groups)} source groups. Review: {output}')
    print('Unsigned candidate only. Include the root-signed signing_keys, then sign and publish assets/cloudRes.json.')
    if delivery_branch:
        print(f'Local delivery branch: {delivery_branch}. Not pushed; never merge it into main.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--delivery-branch', help='optionally create local delivery commits; never pushes')
    args = parser.parse_args()
    prepare(args.output.resolve(), args.delivery_branch)
