#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Build a verified staging bundle for publish_macos_cdn.py (not a user download)."""
import argparse
import hashlib
import json
import os
import platform
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

from macos_cdn_download import download, validate

PYTHON_URL = "https://github.com/macadmins/python/releases/download/v3.12.10.80795/python_recommended_signed-3.12.10.80795.pkg"
PYTHON_SHA256 = "9047c6f802fb5fa60c95b466a4425263a0eaeeb804f1f42dfa75c3a01db17ff9"
ROOT = Path(__file__).resolve().parents[1]
WINE_RELEASES = {
    "58cf423adc02731d9ab285d2b47c30d16eb6826c834c2f0e4ba512dba08fe6a9": {
        "variant": "arm64", "filename": "MetalSharp-Wine-17.0-arm64.zip",
        "app_name": "MetalSharp-Wine.app", "min_macos": 27,
    },
    "90d4d326346b6c9e8c1d094860b0e2b20d32c6ca48a918bf9761c71550833801": {
        "variant": "x86_64", "filename": "MetalSharp-Wine-17.0-x86_64.zip",
        "app_name": "MetalSharp-Wine-x86_64.app", "min_macos": 15,
    },
}


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def stage_archive(source, destination):
    try:
        os.link(source, destination)
    except OSError:
        shutil.copy2(source, destination)


def include_notices(app):
    destination = app / "THIRD_PARTY_NOTICES"
    destination.mkdir()
    resources = {
        "macadmins-python-Apache-2.0.txt": "https://raw.githubusercontent.com/macadmins/python/v3.12.10.80795/LICENSE",
        "MetalSharp-Wine-AGPL-3.0.txt": "https://raw.githubusercontent.com/metalsharp/MetalSharp-Wine/v17.0/LICENSE",
        "MetalSharp-components.md": "https://raw.githubusercontent.com/metalsharp/MetalSharp-Wine/v17.0/docs/LICENSES.md",
        "MetalSharp-provenance.md": "https://raw.githubusercontent.com/metalsharp/MetalSharp-Wine/v17.0/docs/PROVENANCE.md",
    }
    for name, url in resources.items():
        urllib.request.urlretrieve(url, destination / name)
    (destination / "SOURCES.md").write_text(
        "# Unmodified runtime redistribution\n\n"
        "Python package: https://github.com/macadmins/python/tree/v3.12.10.80795\n\n"
        "CPython: https://github.com/python/cpython/tree/v3.12.10\n\n"
        "Wine source/build scripts: https://github.com/metalsharp/MetalSharp-Wine/tree/v17.0\n"
        "Clone that tag with --recurse-submodules to obtain its pinned component sources. "
        "Component source origins and licenses are listed in MetalSharp-provenance.md and "
        "MetalSharp-components.md. Preserve the upstream share/licenses directories.\n\n"
        "This bundle is for non-commercial redistribution on Apple hardware. "
        "Apple's D3DMetal/Metal Shader Converter licenses remain in the unmodified Wine app. "
        "Their distribution permission does not remove their other use restrictions. "
        "Original authors do not endorse this launcher.\n"
    )


def run(*command, **kwargs):
    subprocess.run([str(item) for item in command], check=True, **kwargs)


def build(output, version, package=None, wine_zip=None, allow_dirty=False, reuse_runtime=None, cache=None):
    if sys.platform != "darwin" or platform.machine() != "arm64":
        raise SystemExit("Build on an Apple Silicon Mac using native arm64 Python")
    if not re.fullmatch(r'v?\d+\.\d+\.\d+-(?:beta|rc|stable)(?:[.-]\d+)?(?:\+[\w.-]+)?', version):
        raise ValueError('Use a UI-compatible version, e.g. v6.3.4-stable+mac.dev')
    dirty = bool(subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT))
    if dirty and "dev" not in version and not allow_dirty:
        raise ValueError("Commit application changes before building a release; use a dev version for local checks")
    output = Path(output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    components = None
    if reuse_runtime:
        catalog = json.loads(Path(reuse_runtime).read_text())
        if catalog['schema_version'] != 1:
            raise ValueError('Unsupported runtime catalog')
        components = catalog['components']
        for component in components.values():
            validate(component)
        requirements = {name: digest(ROOT / name) for name in ('requirements.txt', 'tools/requirements-macos.txt')}
        if components['deps']['requirements_sha256'] != requirements:
            raise ValueError('Dependencies changed; update the published runtime catalog before releasing')
        if components['python']['sha256'] != PYTHON_SHA256:
            raise ValueError('Published Python does not match the pinned runtime')
        if (components['deps']['python_version'], components['deps']['architecture']) != ('3.12.10', 'arm64'):
            raise ValueError('Published dependencies do not match this interpreter/architecture')
        wines = [components[name] for name in ('wine', 'wine_x86_64') if name in components]
        for wine in wines:
            if any(wine.get(key) != value for key, value in WINE_RELEASES[wine['sha256']].items()):
                raise ValueError('Published Wine does not match the approved runtime')
        wine = components['wine']
        wine_expanded = max(item['expanded_size'] for item in wines)
    else:
        wine_zip = Path(wine_zip).resolve(strict=True)
        wine_hash = digest(wine_zip)
        if wine_hash not in WINE_RELEASES:
            raise ValueError("Wine ZIP is not an approved unmodified MetalSharp 17.0 release")
        wine = dict(WINE_RELEASES[wine_hash], sha256=wine_hash, size=wine_zip.stat().st_size,
                    source="https://github.com/metalsharp/MetalSharp-Wine/releases/tag/v17.0")
        with zipfile.ZipFile(wine_zip) as archive:
            wine_expanded = sum(item.file_size for item in archive.infolist())
        wine["expanded_size"] = wine_expanded
    with tempfile.TemporaryDirectory(prefix="idv-macos-build-") as scratch:
        work = Path(scratch)
        cache = Path(cache).resolve() if cache else work / 'downloads'
        package = (download(components['python'], cache) if components else
                   Path(package).resolve() if package else work / "python.pkg")
        if not package.is_file():
            urllib.request.urlretrieve(PYTHON_URL, package)
        if digest(package) != PYTHON_SHA256:
            raise ValueError("Python package SHA256 mismatch")
        run("/usr/sbin/pkgutil", "--check-signature", package)
        run("/usr/sbin/pkgutil", "--expand-full", package, work / "expanded")
        frameworks = list((work / "expanded").rglob("Python3.framework"))
        if len(frameworks) != 1:
            raise ValueError("Unexpected Python package layout")
        app = work / "idv-login"
        (app / "runtime").mkdir(parents=True)
        framework = app / "runtime/Python3.framework"
        run("/usr/bin/ditto", frameworks[0], framework)
        run("/usr/bin/codesign", "--verify", "--deep", "--strict", framework)
        run("/usr/sbin/spctl", "--assess", "--type", "execute",
            framework / "Versions/Current/Resources/Python.app")
        python = framework / "Versions/Current/bin/python3"
        environment = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONPYCACHEPREFIX=str(work / "cache"))
        if components:
            deps_zip = download(components['deps'], cache)
            run('/usr/bin/ditto', '-x', '-k', deps_zip, app)
        else:
            run(python, "-I", "-B", "-m", "pip", "install", "--disable-pip-version-check",
                "--target", app / "deps", "-r", ROOT / "requirements.txt", "-r", ROOT / "tools/requirements-macos.txt",
                "--report", app / "dependency-report.json",
                env=environment)
        shutil.copytree(ROOT / "src", app / "src", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        shutil.copytree(ROOT / "assets", app / "assets", ignore=shutil.ignore_patterns("macos-runtime-manifest.json", "macos-runtime-components.json"))
        for license_file in ROOT.glob("LICENSE*"):
            if license_file.is_dir():
                shutil.copytree(license_file, app / license_file.name)
            else:
                shutil.copy2(license_file, app / license_file.name)
        shutil.copy2(ROOT / "tools/launch-mac.command", app / "launch.command")
        (app / "launch.command").chmod(0o755)
        shutil.copy2(ROOT / "tools/macos_bootstrap.py", app / "bootstrap.py")
        shutil.copy2(ROOT / "tools/macos_cdn_download.py", app / "cdn_download.py")
        include_notices(app)
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        (app / "src/buildinfo.py").write_text(f"BUILD_INFO={('Mac portable ' + commit)!r}\nVERSION={version!r}\n")
        # Record application code using the actual shipped interpreter; keep source for hotfixes.
        run(python, "-I", "-m", "compileall", "-b", "-q", app / "src", env=environment)
        run(python, "-B", ROOT / "tools/generate_verification.py", "--src-root", app / "src",
            "--staged-root", app / "src",
            "--start-bat", app / "launch.command", "--verification-file", app / "verification.json",
            "--extra-file", app / "bootstrap.py",
            "--extra-file", app / "cdn_download.py",
            "--commit-sha", commit, env=environment)
        run(python, "-I", "-B", "-c",
            "import sys; sys.path.insert(0, sys.argv[1]); import requests, ssl, zmq, pyexpat, AppKit; from PyQt6 import QtCore, QtWebEngineCore; print(sys.version); print(ssl.OPENSSL_VERSION); print(pyexpat.EXPAT_VERSION)",
            app / "deps", env=environment)
        (app / "build-manifest.json").write_text(json.dumps({
            "python_package": PYTHON_URL, "python_sha256": PYTHON_SHA256,
            "commit": commit, "dirty": dirty, "version": version,
        }, indent=2) + "\n")
        # Installing third-party packages must not have changed the sealed runtime.
        run("/usr/bin/codesign", "--verify", "--deep", "--strict", framework)
        # Ship upstream archives byte-for-byte. The standalone SH expands them
        # into private directories only after validating both hash layers.
        expanded_python = sum(p.stat().st_size for p in framework.rglob("*") if p.is_file())
        shutil.rmtree(app / "runtime")
        (app / "packages").mkdir()
        shutil.copy2(ROOT / "run-mac-staging.sh", app / "packages/run-mac-staging.sh")
        python_name = PYTHON_URL.rsplit("/", 1)[-1]
        deps_metadata = {
            'filename': 'python-deps.zip', 'python_version': '3.12.10', 'architecture': 'arm64',
            'expanded_size': sum(p.stat().st_size for p in (app / 'deps').rglob('*') if p.is_file()),
            'requirements_sha256': {name: digest(ROOT / name) for name in ('requirements.txt', 'tools/requirements-macos.txt')},
        }
        if components:
            shutil.rmtree(app / 'deps')
        else:
            stage_archive(package, app / "packages" / python_name)
            stage_archive(wine_zip, app / "packages" / wine["filename"])
        expanded_app = sum(p.stat().st_size for p in app.rglob("*") if p.is_file())
        archive_stage = output.with_suffix(".zip.building")
        try:
            run("/usr/bin/ditto", "-c", "-k", "--keepParent", app, archive_stage)
            archive_stage.replace(output)
        finally:
            archive_stage.unlink(missing_ok=True)
        entry = {
            "version": version, "architecture": "arm64", "archive": output.name,
            "sha256": digest(output), "size": output.stat().st_size,
            "min_macos": wine["min_macos"],
            "installation_space_bytes": expanded_app + expanded_python * 2 + wine_expanded + 512 * 1024**2,
            "python": {"filename": python_name, "sha256": PYTHON_SHA256,
                       "size": package.stat().st_size, "source": PYTHON_URL},
            "wine": wine, "deps": deps_metadata,
            "commit": commit, "development_build": dirty,
        }
        if components:
            entry['components'] = components
            entry['min_macos'] = min(item['min_macos'] for item in wines)
            entry['installation_space_bytes'] += (components['python']['size'] + components['deps']['size']
                                                   + max(item['size'] for item in wines)
                                                   + components['deps']['expanded_size'])
        # The publisher emits the distribution manifest and installer from this snapshot.
        manifest = {"schema_version": 1, "bundles": [entry]}
        manifest_text = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
        output.with_suffix(".manifest.json").write_text(manifest_text)
        records = json.loads((app / "verification.json").read_text())
        output.with_suffix(".verification.json").write_text(json.dumps(records, ensure_ascii=False, indent=2) + "\n")
        print(f"Built staging bundle {output}; run publish_macos_cdn.py for distribution")
        print("SHA256 " + entry["sha256"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--python-pkg")
    runtime = parser.add_mutually_exclusive_group(required=True)
    runtime.add_argument("--wine-zip", help="Build new dependencies for upload")
    runtime.add_argument("--reuse-runtime", help="Build code using an already published runtime catalog")
    parser.add_argument("--cache", help="Reuse verified Python/dependency downloads")
    parser.add_argument("--allow-dirty", action="store_true", help="Allow a user-authorized local test build with a stable version")
    args = parser.parse_args()
    build(args.output, args.version, args.python_pkg, args.wine_zip, args.allow_dirty, args.reuse_runtime, args.cache)
