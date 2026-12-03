#!/usr/bin/env python3
"""Exercise distribution integration using the packaged isolated Python runtime."""

# These imports belong to the package-private runtime, not the repository Python.
# pyright: reportMissingImports=false

import asyncio
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


class DistributionRuntimeTests(unittest.TestCase):
    def test_cpp_query_captures_are_readable(self):
        from tree_sitter import Language, Parser, Query, QueryCursor
        import tree_sitter_cpp

        language = Language(tree_sitter_cpp.language())
        tree = Parser(language).parse(b'int value() { return 1; }')
        query = Query(language, '(function_definition declarator: (function_declarator declarator: (identifier) @name)) @function')
        matches = QueryCursor(query).matches(tree.root_node)
        self.assertEqual(matches[0][1]['name'][0].text, b'value')

    def test_vector_index_writes_and_searches(self):
        from repowise.core.persistence.vector_store import NumpyVectorStore

        class Embedder:
            dimensions = 3

        async def exercise(path):
            store = NumpyVectorStore(path, Embedder())
            await store.upsert_vectors([
                ('apples', [1, 0, 0], {'target_path': 'apples.py'}),
                ('pears', [0, 1, 0], {'target_path': 'pears.py'}),
            ])
            await store.close()
            store = NumpyVectorStore(path, Embedder())
            try:
                hits = await store.search_by_vector([0, 1, 0], limit=2)
                self.assertEqual([hit.page_id for hit in hits], ['pears', 'apples'])
                self.assertEqual(hits[0].target_path, 'pears.py')
            finally:
                await store.close()

        with tempfile.TemporaryDirectory() as temporary:
            asyncio.run(exercise(Path(temporary) / 'vectors'))

    def test_serve_selects_only_packaged_assets(self):
        from repowise.cli import __version__
        from repowise.cli.commands.serve_cmd import _frontend, _web_assets

        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary) / 'home'
            cache = home / '.repowise' / 'web'
            cache.mkdir(parents=True)
            cached_server = cache / 'server.js'
            cached_server.write_text('unmanaged bundle')
            marker = cache / '.version'
            marker.write_text(__version__)
            web = Path(temporary) / 'web'
            web.mkdir()
            bundle = web / 'server.js'
            bundle.touch()
            with (patch('sys.prefix', temporary),
                  patch.dict(os.environ, {'HOME': str(home)}),
                  patch.object(_web_assets, '_WEB_CACHE_DIR', cache),
                  patch.object(_web_assets, '_MARKER_FILE', marker),
                  patch.object(_web_assets, '_node_available', return_value='/usr/bin/node'),
                  patch.object(_frontend, '_node_is_usable', return_value=True),
                  patch.object(_web_assets, '_download_web', side_effect=AssertionError('unexpected download')),
                  patch.object(_frontend.subprocess, 'Popen') as start):
                for refresh in (False, True):
                    with self.subTest(refresh=refresh):
                        start.reset_mock()
                        self.assertIs(_frontend._launch_web_ui('127.0.0.1', 7337, 3000, refresh_ui=refresh),
                                      start.return_value)
                        start.assert_called_once()
                        arguments = start.call_args
                        self.assertEqual(arguments.args[0], ['/usr/bin/node', str(bundle)])
                        self.assertEqual(arguments.kwargs['cwd'], str(web))
                        self.assertEqual(arguments.kwargs['env']['HOSTNAME'], '127.0.0.1')
                        self.assertEqual(arguments.kwargs['env']['PORT'], '3000')
                        self.assertEqual(arguments.kwargs['env']['REPOWISE_API_URL'], 'http://localhost:7337')
                bundle.unlink()
                start.reset_mock()
                for refresh in (False, True):
                    with self.subTest(missing=True, refresh=refresh):
                        self.assertIsNone(_frontend._launch_web_ui('127.0.0.1', 7337, 3000, refresh_ui=refresh))
                start.assert_not_called()
            self.assertEqual(cached_server.read_text(), 'unmanaged bundle')

    def test_upgrade_and_uninstall_hints_preserve_package_ownership(self):
        from repowise.cli.update_check import get_cli_update_check
        from repowise.cli.uninstall.inventory import build_plan
        from repowise.core.upgrade.release import running_upgrade_command

        with (patch('sys.prefix', '/usr/lib/repowise'),
              patch('repowise.cli.update_check.fetch_latest_version', return_value=('999.0.0', None)),
              tempfile.TemporaryDirectory() as temporary):
            check = get_cli_update_check()
            self.assertTrue(check.update_available)
            self.assertIn('AUR', check.suggested_command)
            self.assertNotIn('pip', check.suggested_command)
            self.assertEqual(running_upgrade_command(), check.suggested_command)
            self.assertTrue(any('sudo pacman -R repowise' in line
                                for line in build_plan(Path(temporary)).advisories))

    def test_packaged_analysis_and_agent_resources_are_present(self):
        from importlib.resources import files
        from repowise.cli.augment_hook import main as augment
        from repowise.cli.rewrite_hook import main as rewrite

        self.assertTrue(callable(augment))
        self.assertTrue(callable(rewrite))
        self.assertTrue(any(files('repowise.core.ingestion').joinpath('queries').iterdir()))
        self.assertTrue(any(files('repowise.core.generation').joinpath('templates').iterdir()))
        prompt = files('repowise.cli.agent_targets').joinpath('_data/codex_prompts/repowise-doctor.md').read_text()
        self.assertIn('AUR package', prompt)
        self.assertNotIn('pip install', prompt)


if __name__ == '__main__':
    unittest.main(verbosity=2)
