import hashlib
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
UPDATE = runpy.run_path(str(ROOT / 'automation/packages/repowise/update'))['update']
TAG = '0.66.0'
VERSION = '0.2.0'
PROJECT_URL = f'https://raw.githubusercontent.com/repowise-dev/repowise/v{TAG}/pyproject.toml'
PYPI_URL = f'https://pypi.org/pypi/repowise-grammars/{VERSION}/json'


def wheel(platform='manylinux_2_17_x86_64', *, yanked=False):
    name = f'repowise_grammars-{VERSION}-py3-none-{platform}.whl'
    return {
        'packagetype': 'bdist_wheel', 'filename': name, 'yanked': yanked,
        'url': f'https://files.pythonhosted.org/packages/11/98/abc/{name}',
        'digests': {'sha256': '23' * 32},
    }


def prepare_update(path, urls, *requirements):
    responses = {
        PROJECT_URL: f'[project]\ndependencies = {json.dumps(requirements or [f"repowise-grammars=={VERSION}"])}\n'.encode(),
        PYPI_URL: json.dumps({'urls': urls}).encode(),
    }
    UPDATE(path, TAG, fetch=responses.__getitem__)


class RepowiseUpdateTests(unittest.TestCase):
    def test_new_release_selects_only_its_compatible_linux_wheel(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary)
            shutil.copytree(ROOT / 'repowise', path, dirs_exist_ok=True)
            selected = wheel()
            prepare_update(path, [wheel('any'), wheel('manylinux_2_17_aarch64'), selected],
                           f'Repowise.Grammars == {VERSION}; sys_platform == "linux"')
            srcinfo = subprocess.check_output(['makepkg', '--printsrcinfo'], cwd=path, text=True)
            self.assertIn(f'pkgver = {TAG}\n\tpkgrel = 1\n', srcinfo)
            self.assertIn('depends = libgcc\n', srcinfo)
            self.assertIn('depends = libstdc++\n', srcinfo)
            self.assertNotIn('depends = gcc-libs\n', srcinfo)
            self.assertIn(f'source = {selected["url"]}', srcinfo)
            self.assertNotIn('repowise_grammars-0.1.0', srcinfo)

    def test_unsafe_or_missing_wheel_fails_without_mutating_recipe(self):
        for urls in ([wheel('any')], [wheel(yanked=True)], [dict(wheel(), yanked=None)],
                     [wheel(), wheel('manylinux_2_28_x86_64')],
                     [dict(wheel(), url='https://example.invalid/file.whl')],
                     [dict(wheel(), digests={'sha256': 'broken'})]):
            with self.subTest(urls=urls), tempfile.TemporaryDirectory() as temporary:
                path = Path(temporary)
                recipe = path / 'PKGBUILD'
                shutil.copy(ROOT / 'repowise/PKGBUILD', recipe)
                before = recipe.read_bytes()
                with self.assertRaises(ValueError):
                    prepare_update(path, urls)
                self.assertEqual(recipe.read_bytes(), before)

    def test_does_not_guess_when_upstream_does_not_pin_a_linux_version(self):
        for requirement in ('repowise-grammars>=0.2', 'repowise-grammars==0.2.*',
                            'repowise-grammars==0.2.0; sys_platform == "darwin"'):
            with self.subTest(requirement=requirement), tempfile.TemporaryDirectory() as temporary:
                with self.assertRaises(ValueError):
                    prepare_update(Path(temporary), [wheel()], requirement)

    def test_equivalent_applicable_pins_are_ambiguous(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary)
            shutil.copy(ROOT / 'repowise/PKGBUILD', path)
            with self.assertRaisesRegex(ValueError, 'exactly one applicable'):
                prepare_update(path, [wheel()], f'repowise-grammars=={VERSION}', 'repowise.grammars==0.1.0')

    def test_independent_digest_rejects_a_changed_wheel(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary)
            source = b'published wheel'
            digest = hashlib.sha256(source).hexdigest()
            shutil.copy(ROOT / 'repowise/PKGBUILD', path)
            prepare_update(path, [dict(wheel(), digests={'sha256': digest})])
            archive = path / wheel()['filename']
            for payload, code in ((source, 0), (b'changed wheel', 1)):
                archive.write_bytes(payload)
                result = subprocess.run(['bash', '-ec', 'source PKGBUILD; srcdir=$PWD; prepare'],
                                        cwd=path, capture_output=True, text=True)
                self.assertEqual(result.returncode, code, result.stderr)
