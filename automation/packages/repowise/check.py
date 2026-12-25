#!/usr/bin/env python3
"""Validate the complete payload and run smoke tests before trial installation."""

import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile


COMMANDS = ('repowise', 'repowise-augment', 'repowise-rewrite')
WEB_BUNDLE = 'usr/lib/repowise/repowise-web.tar.gz'
WRAPPER_SOURCE = Path(__file__).resolve().parents[3] / 'repowise/repowise-launcher'


def check_web_contents(bundle):
    if not bundle.is_file() or bundle.is_symlink():
        raise ValueError('Packaged dashboard archive is missing')
    with tarfile.open(bundle, 'r:gz') as archive:
        files = {member.name.removeprefix('./') for member in archive if member.isfile()}
    for required in ('server.js', '.next/BUILD_ID', 'node_modules/next/package.json'):
        if required not in files:
            raise ValueError(f'Missing dashboard asset: {required}')
    if not any(name.startswith('.next/static/') for name in files):
        raise ValueError('Dashboard static assets are missing')


def check_contents(root, wrapper_source=WRAPPER_SOURCE):
    root = Path(root).resolve()
    wrapper = root / 'usr/bin/repowise'
    if not wrapper.is_file() or wrapper.is_symlink() or not os.access(wrapper, os.X_OK):
        raise ValueError('Invalid system wrapper: repowise')
    if wrapper.read_bytes() != wrapper_source.read_bytes():
        raise ValueError('Packaged repowise wrapper differs from the recipe')
    for command in COMMANDS:
        launcher = root / 'usr/bin' / command
        target = root / 'usr/lib/repowise/bin' / command
        if command != 'repowise' and (not launcher.is_symlink() or launcher.resolve() != target):
            raise ValueError(f'Invalid system launcher: {command}')
        if not target.is_file() or not os.access(target, os.X_OK):
            raise ValueError(f'Missing executable: {command}')
        if target.read_bytes().splitlines()[:1] != [b'#!/usr/lib/repowise/bin/python']:
            raise ValueError(f'Launcher does not use the private runtime: {command}')
    check_web_contents(root / WEB_BUNDLE)
    license_file = root / 'usr/share/licenses/repowise/LICENSE'
    if not license_file.is_file() or 'GNU AFFERO GENERAL PUBLIC LICENSE' not in license_file.read_text():
        raise ValueError('Repowise license is missing')
    for name in ('next/license.md', 'react/LICENSE', 'sharp/LICENSE',
                 '@img/sharp-libvips-linux-x64/README.md'):
        notice = license_file.parent / 'web' / name
        if not notice.is_file() or not notice.stat().st_size:
            raise ValueError(f'Missing dashboard dependency notice: {name}')
    python = root / 'usr/lib/repowise/bin/python'
    if not python.is_file() or not os.access(python, os.X_OK):
        raise ValueError('Private runtime interpreter link is missing')
    if next((root / 'usr/lib/repowise/lib').rglob('*.pyc'), None) is not None:
        raise ValueError('Private runtime contains build-time bytecode')
    return python


def check(archive, recipe):
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        subprocess.run(['bsdtar', '-xf', str(Path(archive).resolve()), '-C', str(root)], check=True)
        python = check_contents(root, Path(recipe) / 'repowise-launcher')
        home = root / 'home'
        home.mkdir()
        environment = dict(os.environ, HOME=str(home), XDG_CACHE_HOME=str(home / '.cache'),
                           PYTHONDONTWRITEBYTECODE='1', UV_PYTHON_DOWNLOADS='never')
        subprocess.run(['uv', 'pip', 'check', '--python', str(python)],
                       env=environment, cwd=home, check=True)
        subprocess.run([str(python), str(root / 'usr/lib/repowise/bin/repowise'), '--version'],
                       env=environment, cwd=home, check=True)
        subprocess.run([str(python), str(Path(__file__).with_name('smoke.py').resolve())],
                       env=environment, cwd=home, check=True)
        web = root / 'web'
        with tarfile.open(root / WEB_BUNDLE, 'r:gz') as bundle:
            bundle.extractall(web, filter='data')
        # Namcap sees the outer package, not native modules in this archive.
        subprocess.run(['node', '-e', '''
const sharp = require('./node_modules/sharp');
sharp({create:{width:1,height:1,channels:3,background:'red'}}).png().toBuffer()
  .catch(error => { console.error(error); process.exitCode = 1; });
'''], env=environment, cwd=web, check=True)


if __name__ == '__main__':
    try:
        check(sys.argv[1], sys.argv[2])
    except (ValueError, OSError, tarfile.TarError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error)) from error
