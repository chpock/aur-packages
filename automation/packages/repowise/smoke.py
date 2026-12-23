#!/usr/bin/env python3
"""Exercise distribution integration using the packaged isolated Python runtime."""

# These imports belong to the package-private runtime, not the repository Python.
# pyright: reportMissingImports=false

import asyncio
from pathlib import Path
import tempfile
import unittest


class DistributionRuntimeTests(unittest.TestCase):
    def test_cpp_query_captures_are_readable(self):
        from tree_sitter import Language, Parser, Query, QueryCursor
        import tree_sitter_cpp

        language = Language(tree_sitter_cpp.language())
        tree = Parser(language).parse(b'int value() { return 1; }')
        query = Query(language, '(function_definition declarator: (function_declarator declarator: (identifier) @name)) @function')
        matches = QueryCursor(query).matches(tree.root_node)
        self.assertEqual(matches[0][1]['name'][0].text, b'value')

    def test_packaged_grammars_parse_without_downloads(self):
        from unittest.mock import patch

        from repowise.core.ingestion.parser.grammars import _get_language, get_embedded_grammar
        from tree_sitter import Parser

        snippets = {
            'apex': 'public class Hello {}',
            'cobol': '       IDENTIFICATION DIVISION.\n       PROGRAM-ID. HELLO.\n'
                     '       PROCEDURE DIVISION.\n           STOP RUN.\n',
            'perl': 'print "Hello";',
            'soql': 'SELECT Id FROM Account',
            'sosl': 'FIND {hello} IN ALL FIELDS RETURNING Account(Id)',
            'tcl': 'puts "Hello"\n',
        }
        # Select Repowise's own bundled-cache path, never a pre-staged or user cache.
        with patch.dict('os.environ', {'REPOWISE_OFFLINE': '1'}):
            import os
            os.environ.pop('REPOWISE_GRAMMAR_DIR', None)
            for name, code in snippets.items():
                with self.subTest(language=name):
                    loader = get_embedded_grammar if name in ('soql', 'sosl') else _get_language
                    language = loader(name)
                    self.assertIsNotNone(language, 'Packaged grammar not available offline')
                    self.assertFalse(Parser(language).parse(code.encode()).root_node.has_error)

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

    def test_packaged_analysis_and_agent_resources_are_present(self):
        from importlib.resources import files
        from repowise.cli.augment_hook import main as augment
        from repowise.cli.rewrite_hook import main as rewrite

        self.assertTrue(callable(augment))
        self.assertTrue(callable(rewrite))
        self.assertTrue(any(files('repowise.core.ingestion').joinpath('queries').iterdir()))
        self.assertTrue(any(files('repowise.core.generation').joinpath('templates').iterdir()))
        prompt = files('repowise.cli.agent_targets').joinpath('_data/codex_prompts/repowise-doctor.md')
        self.assertTrue(prompt.read_text(encoding='utf-8').strip())


if __name__ == '__main__':
    unittest.main(verbosity=2)
