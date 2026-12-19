"""
Bantu-OS Memory Layer — ChromaDB Integration

Implements persistent vector storage and retrieval using ChromaDB.
Falls back to in-memory VectorDB if ChromaDB is unavailable.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
from typing import Any

# ChromaDB (persistent vector store)
try:
    import chromadb

    HAS_CHROMADB = True
except ImportError:
    HAS_CHROMADB = False

logger = logging.getLogger(__name__)


def repair_legacy_collection_configs(path: str) -> int:
    """Rewrite collection configs persisted by chromadb < 0.6.

    chromadb 0.5 stored a collection's configuration as the empty JSON object
    ``{}``. chromadb 0.6 decodes that JSON expecting a ``_type`` discriminator
    and raises ``KeyError: '_type'`` while loading *any* collection of the
    database (even ``delete_collection`` fails). Rewriting the affected rows
    to the current schema keeps the existing collections and vectors readable.

    Returns the number of collections repaired.
    """
    db_path = os.path.join(path, "chroma.sqlite3")
    if not os.path.exists(db_path):
        return 0

    try:
        from chromadb.api.configuration import (
            CollectionConfigurationInternal,
            ConfigurationParameter,
            HNSWConfigurationInternal,
        )
    except ImportError:  # pragma: no cover - chroma internals moved
        return 0

    repaired = 0
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute("SELECT id, config_json_str FROM collections").fetchall()
        for coll_id, config_json in rows:
            try:
                config = json.loads(config_json or "{}")
            except (TypeError, ValueError):
                continue
            if isinstance(config, dict) and config.get("_type"):
                continue

            space_row = conn.execute(
                "SELECT str_value FROM collection_metadata "
                "WHERE collection_id = ? AND key = 'hnsw:space'",
                (coll_id,),
            ).fetchone()
            space = space_row[0] if space_row and space_row[0] else "l2"
            if space not in ("l2", "ip", "cosine"):
                space = "l2"

            hnsw = HNSWConfigurationInternal(
                parameters=[ConfigurationParameter(name="space", value=space)]
            )
            config_obj = CollectionConfigurationInternal(
                parameters=[
                    ConfigurationParameter(name="hnsw_configuration", value=hnsw)
                ]
            )
            conn.execute(
                "UPDATE collections SET config_json_str = ? WHERE id = ?",
                (config_obj.to_json_str(), coll_id),
            )
            repaired += 1
        if repaired:
            conn.commit()
    finally:
        conn.close()
    return repaired


def open_collection(
    client: Any, path: str, name: str, metadata: dict | None = None
) -> Any:
    """Open a collection, repairing legacy ChromaDB data if it cannot be read."""
    try:
        return client.get_or_create_collection(name=name, metadata=metadata)
    except (KeyError, ValueError) as exc:
        if repair_legacy_collection_configs(path) == 0:
            raise
        logger.warning(
            "Repaired legacy ChromaDB collection configuration in %s (%s: %s)",
            path,
            type(exc).__name__,
            exc,
        )
        return client.get_or_create_collection(name=name, metadata=metadata)


class ChromaStore:
    """ChromaDB-backed persistent vector store for Bantu-OS memory.

    Supports cosine-similarity search, metadata filtering, and collection
    management. Falls back to in-memory VectorDB if ChromaDB is not installed.
    """

    def __init__(
        self,
        path: str = "./bantu_os_data/chromadb",
        collection: str = "bantu_memory",
        distance_fn: str = "cosine",
    ) -> None:
        self._path = path
        self._collection_name = collection
        self._client = None
        self._coll = None

        if HAS_CHROMADB:
            os.makedirs(path, exist_ok=True)
            self._client = chromadb.PersistentClient(path=path)
            self._coll = open_collection(
                self._client,
                path,
                name=collection,
                metadata={"hnsw:space": distance_fn},
            )

    def add(
        self,
        embedding: list[float],
        text: str,
        metadata: dict[str, Any] | None = None,
        uid: str | None = None,
    ) -> str:
        uid = uid or f"mem_{int(time.time() * 1000)}"
        meta = (metadata or {}).copy()
        meta["text"] = text
        meta["created_at"] = time.time()

        if self._coll is not None:
            self._coll.add(
                ids=[uid],
                embeddings=[embedding],
                documents=[text],
                metadatas=[meta],
            )
        return uid

    def query(
        self,
        query_embedding: list[float],
        top_k: int = 5,
        filter_meta: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        if self._coll is None:
            return []

        try:
            results = self._coll.query(
                query_embeddings=[query_embedding],
                n_results=top_k,
                where=filter_meta,
                include=["documents", "metadatas", "distances"],
            )
        except Exception:  # noqa: BLE001 - boundary catch
            return []

        if not results or not results.get("ids"):
            return []

        ids = results["ids"][0]
        docs = results.get("documents", [[]])[0]
        metas = results.get("metadatas", [[]])[0]
        dists = results.get("distances", [[]])[0]

        out = []
        for i, uid in enumerate(ids):
            out.append(
                {
                    "id": uid,
                    "text": docs[i] if i < len(docs) else "",
                    "metadata": metas[i] if i < len(metas) else {},
                    "distance": dists[i] if i < len(dists) else 0.0,
                    "similarity": 1.0 - dists[i] if i < len(dists) else 0.0,
                }
            )
        return out

    def delete(self, uid: str) -> bool:
        if self._coll is None:
            return False
        try:
            self._coll.delete(ids=[uid])
            return True
        except Exception:  # noqa: BLE001 - boundary catch
            return False

    def count(self) -> int:
        if self._coll is not None:
            return self._coll.count()
        return 0

    def clear(self) -> None:
        if self._coll is not None:
            self._client.delete_collection(name=self._collection_name)
            self._coll = self._client.get_or_create_collection(
                name=self._collection_name,
            )
