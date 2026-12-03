"""Verify that an installed package upgrade preserves a real 0.62 vector index."""

# The test runs with each installed package's private interpreter.
# pyright: reportMissingImports=false

import argparse
import asyncio
import os
from pathlib import Path


class FixtureEmbedder:
    dimensions = 3

    async def embed(self, texts, *, kind='document'):
        return [[1, 0, 0] if text == 'apples' else [0, 1, 0] for text in texts]


class NoEmbedding:
    dimensions = FixtureEmbedder.dimensions

    async def embed(self, *_args, **_kwargs):
        raise AssertionError('Opening an existing index must not recompute embeddings')


async def assert_search(store):
    hits = await store.search_by_vector([0, 1, 0], limit=2)
    assert [(hit.page_id, hit.target_path) for hit in hits] == [
        ('pears', 'pears.py'), ('apples', 'apples.py'),
    ], hits


async def create_legacy(index):
    from repowise.cli import __version__
    from repowise.core.persistence.vector_store import LanceDBVectorStore

    assert __version__ == '0.62.0', __version__
    index.mkdir(parents=True)
    store = LanceDBVectorStore(str(index / 'lancedb'), FixtureEmbedder())
    try:
        for page in ('apples', 'pears'):
            await store.embed_and_upsert(page, page, {'target_path': f'{page}.py', 'title': page})
        await assert_search(store)
    finally:
        await store.close()
    print(f'{__version__}: legacy index created')


async def verify_upgrade(index):
    from repowise.cli import __version__
    from repowise.core.persistence.vector_store import NumpyVectorStore

    legacy = index / 'lancedb'
    current = index / 'vectors'
    assert legacy.is_dir(), legacy
    assert not current.exists(), current
    store = NumpyVectorStore(current, NoEmbedding())
    try:
        await assert_search(store)
    finally:
        await store.close()
    assert current.is_dir(), current
    assert legacy.is_dir(), legacy
    reopened = NumpyVectorStore(current, NoEmbedding(), convert_legacy=False)
    try:
        assert await reopened.list_page_ids() == {'apples', 'pears'}
        await assert_search(reopened)
    finally:
        await reopened.close()
    print(f'{__version__}: vectors preserved without recomputing')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('repository', type=Path, help='disposable repository path')
    parser.add_argument('--create', action='store_true', help='write the fixture with the installed 0.62.0 runtime')
    args = parser.parse_args()
    if os.geteuid() == 0:
        raise SystemExit('Run as an unprivileged test user inside a disposable container')
    action = create_legacy if args.create else verify_upgrade
    asyncio.run(action(args.repository.resolve() / '.repowise'))


if __name__ == '__main__':
    main()
