"""
Tests for memory/chroma_store.py — ChromaStore with fallback.
"""

import os
import sqlite3
from unittest.mock import patch

import numpy as np
import pytest

from bantu_os.memory.chroma_store import HAS_CHROMADB, ChromaStore, open_collection


@pytest.fixture
def store(tmp_path):
    """ChromaStore isolated to a temporary ChromaDB directory."""
    if not HAS_CHROMADB:
        pytest.skip("chromadb is not installed")
    return ChromaStore(path=str(tmp_path / "chroma"))


def _downgrade_collection_config(path: str, collection: str) -> None:
    """Rewrite a collection's config to the chromadb 0.5 format (``{}``).

    chromadb 0.5 persisted collection configuration as an empty JSON object,
    which chromadb 0.6 cannot decode (``KeyError: '_type'``). This reproduces
    a pre-existing data directory created by an older chromadb release.
    """
    conn = sqlite3.connect(os.path.join(path, "chroma.sqlite3"))
    try:
        conn.execute(
            "UPDATE collections SET config_json_str = '{}' WHERE name = ?",
            (collection,),
        )
        conn.commit()
    finally:
        conn.close()


class TestChromaStore:
    """ChromaStore unit tests."""

    def test_add_returns_uid(self, store):
        """add() returns a uid string."""
        uid = store.add([0.1] * 768, "hello world")
        assert isinstance(uid, str)
        assert uid.startswith("mem_")

    def test_query_returns_list(self, store):
        """query() returns a list of results."""
        store.add([0.1] * 768, "hello world")
        results = store.query([0.1] * 768, top_k=3)
        assert isinstance(results, list)
        assert results and results[0]["text"] == "hello world"

    def test_delete_returns_bool(self, store):
        """delete() returns True on success or False when not available."""
        uid = store.add([0.1] * 768, "to be deleted")
        assert isinstance(store.delete(uid), bool)
        assert store.delete(uid) is True

    def test_count(self, store):
        """count() returns int and tracks adds."""
        assert isinstance(store.count(), int)
        assert store.count() == 0
        store.add([0.1] * 768, "counted")
        assert store.count() == 1

    def test_fallback_when_no_chromadb(self):
        """Store still works (in fallback mode) when ChromaDB is not installed."""
        from bantu_os.memory.chroma_store import ChromaStore

        with patch("bantu_os.memory.chroma_store.HAS_CHROMADB", False):
            store = ChromaStore()
            uid = store.add([0.1] * 768, "fallback test")
            assert uid.startswith("mem_")
            assert store.count() == 0  # no ChromaDB, returns 0

    def test_opens_legacy_chromadb_collection_config(self, tmp_path):
        """A data dir written by chromadb < 0.6 is repaired instead of crashing."""
        if not HAS_CHROMADB:
            pytest.skip("chromadb is not installed")

        path = str(tmp_path / "chroma")
        original = ChromaStore(path=path)
        original.add([0.1] * 768, "legacy memory", uid="legacy_1")
        del original

        _downgrade_collection_config(path, "bantu_memory")

        # Reopening the same directory must repair the config and keep the data.
        store = ChromaStore(path=path)
        assert store.count() == 1
        results = store.query([0.1] * 768, top_k=1)
        assert results and results[0]["id"] == "legacy_1"
        assert store.add([0.1] * 768, "new memory").startswith("mem_")
        assert store.count() == 2


class TestLegacyRepair:
    """Regression tests for chromadb 0.5 -> 0.6 collection config upgrade."""

    def test_chroma_store_rejects_broken_config_without_repair(self, tmp_path):
        """Sanity check: chromadb 0.6 itself cannot open the legacy row."""
        if not HAS_CHROMADB:
            pytest.skip("chromadb is not installed")
        import chromadb

        path = str(tmp_path / "chroma")
        ChromaStore(path=path).add([0.1] * 8, "seed")
        _downgrade_collection_config(path, "bantu_memory")

        client = chromadb.PersistentClient(path=path)
        with pytest.raises(KeyError):
            client.get_or_create_collection(name="bantu_memory")

    def test_open_collection_repairs_and_preserves_data(self, tmp_path):
        """open_collection() repairs legacy rows and returns a usable collection."""
        if not HAS_CHROMADB:
            pytest.skip("chromadb is not installed")
        import chromadb

        path = str(tmp_path / "chroma")
        ChromaStore(path=path).add([0.1] * 8, "seed", uid="seed_1")
        _downgrade_collection_config(path, "bantu_memory")

        client = chromadb.PersistentClient(path=path)
        coll = open_collection(client, path, "bantu_memory", {"hnsw:space": "cosine"})
        assert coll.count() == 1

        conn = sqlite3.connect(os.path.join(path, "chroma.sqlite3"))
        try:
            rows = conn.execute("SELECT config_json_str FROM collections").fetchall()
        finally:
            conn.close()
        assert all('"_type"' in row[0] for row in rows)

    def test_vector_store_opens_legacy_chroma_dir(self, tmp_path):
        """ChromaVectorStore also recovers from a legacy ChromaDB directory."""
        if not HAS_CHROMADB:
            pytest.skip("chromadb is not installed")
        from bantu_os.memory.vector_store import ChromaVectorStore

        path = str(tmp_path / "chroma")
        vector = np.ones(16, dtype=np.float32)
        first = ChromaVectorStore(path=path, collection="bantu_memory", dim=16)
        first.add(vector=vector, text="legacy vector", metadata={"idx": 1})
        del first

        _downgrade_collection_config(path, "bantu_memory")

        store = ChromaVectorStore(path=path, collection="bantu_memory", dim=16)
        assert store.count() == 1
        results = store.search(query_vector=vector, top_k=1)
        assert results and results[0]["text"] == "legacy vector"
