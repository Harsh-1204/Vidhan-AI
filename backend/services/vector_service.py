"""Version-aware ChromaDB indexing and retrieval helper.

Preserves existing 224 vectors in ``legal_bills`` while supporting:
    - Versioned chunk IDs ({bill_id}__v{version_number}__chunk_{idx})
    - Marking superseded chunks as is_current=False (retained for historical search)
    - Section, version_id, source_url, and bill_id metadata on new/updated chunks
    - Isolated test collections/paths via explicit parameters
"""
from __future__ import annotations

import logging
import os
from typing import Any

import chromadb
from chromadb.utils import embedding_functions

from services.amendment_service import split_into_sections

logger = logging.getLogger(__name__)

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_CHROMA_PATH = os.path.join(BACKEND_DIR, "instance", "chroma_db")
DEFAULT_COLLECTION_NAME = "legal_bills"
EMBEDDING_MODEL_NAME = "all-MiniLM-L6-v2"

_EF_CACHE: dict[str, Any] = {}


def get_embedding_function(model_name: str = EMBEDDING_MODEL_NAME):
    """Cache SentenceTransformerEmbeddingFunction to avoid redundant reloads."""
    if model_name not in _EF_CACHE:
        # Use local cache immediately if HF_HUB_OFFLINE isn't explicitly disabled.
        kwargs: dict[str, Any] = {}
        if os.environ.get("VIDHANAI_HF_LOCAL_ONLY", "0") == "1":
            kwargs["local_files_only"] = True
        try:
            _EF_CACHE[model_name] = embedding_functions.SentenceTransformerEmbeddingFunction(
                model_name=model_name,
                **kwargs,
            )
        except Exception:
            _EF_CACHE[model_name] = embedding_functions.SentenceTransformerEmbeddingFunction(
                model_name=model_name
            )
    return _EF_CACHE[model_name]


def get_vector_count(
    chroma_path: str | None = None,
    collection_name: str = DEFAULT_COLLECTION_NAME,
) -> int:
    """Return ChromaDB vector count without loading the SentenceTransformer model."""
    path = chroma_path or DEFAULT_CHROMA_PATH
    if not os.path.isdir(path):
        return 0
    client = chromadb.PersistentClient(path=path)
    return int(client.get_collection(name=collection_name).count())


def get_collection(
    chroma_path: str | None = None,
    collection_name: str = DEFAULT_COLLECTION_NAME,
    create_if_missing: bool = False,
):
    """Open ChromaDB PersistentClient and return target collection."""
    path = chroma_path or DEFAULT_CHROMA_PATH
    client = chromadb.PersistentClient(path=path)
    ef = get_embedding_function()
    if create_if_missing:
        return client.get_or_create_collection(name=collection_name, embedding_function=ef)
    return client.get_collection(name=collection_name, embedding_function=ef)


def chunk_bill_with_sections(
    full_text: str,
    chunk_size: int = 1000,
    overlap: int = 200,
) -> list[dict[str, Any]]:
    """Split text into overlapping word chunks annotated with section heading."""
    if not full_text or not full_text.strip():
        return []

    sections = split_into_sections(full_text)
    if not sections:
        sections = [{"title": "(full text)", "content": full_text.strip()}]

    step = max(1, chunk_size - overlap)
    chunk_records: list[dict[str, Any]] = []
    global_idx = 0

    for sec in sections:
        sec_title = (sec.get("title") or "(full text)").strip() or "(full text)"
        sec_body = (sec.get("content") or "").strip()
        combined = f"{sec_title}\n{sec_body}".strip() if sec_title != "(full text)" else sec_body
        words = combined.split()
        if not words:
            continue
        for i in range(0, len(words), step):
            piece = " ".join(words[i : i + chunk_size]).strip()
            if not piece:
                continue
            chunk_records.append({
                "chunk_index": global_idx,
                "section": sec_title[:200],
                "text": piece,
            })
            global_idx += 1
            if i + chunk_size >= len(words):
                break

    return chunk_records


def upsert_bill_version_vectors(
    *,
    bill_id: str,
    title: str,
    source_url: str,
    full_text: str,
    version_number: int = 1,
    version_id: int | None = None,
    document_stage: str = "introduced",
    chroma_path: str | None = None,
    collection_name: str = DEFAULT_COLLECTION_NAME,
) -> dict[str, Any]:
    """Index a bill version without deleting historical chunks or creating duplicates."""
    if not bill_id or not full_text or len(full_text.strip()) < 80:
        return {"indexed_chunks": 0, "marked_outdated": 0, "skipped": True}

    col = get_collection(
        chroma_path=chroma_path,
        collection_name=collection_name,
        create_if_missing=True,
    )

    chunks = chunk_bill_with_sections(full_text)
    if not chunks:
        return {"indexed_chunks": 0, "marked_outdated": 0, "skipped": True}

    new_ids = [f"{bill_id}__v{version_number}__chunk_{c['chunk_index']}" for c in chunks]
    new_id_set = set(new_ids)

    # Mark prior chunks for this bill_id as historical (is_current=False) rather than deleting them.
    marked_outdated = 0
    existing = col.get(where={"bill_id": bill_id}, include=["metadatas"])
    old_ids_to_update: list[str] = []
    old_metas_to_update: list[dict[str, Any]] = []
    for eid, emeta in zip(existing.get("ids") or [], existing.get("metadatas") or []):
        if eid in new_id_set:
            continue
        meta_copy = dict(emeta) if isinstance(emeta, dict) else {"bill_id": bill_id}
        if meta_copy.get("is_current") is not False:
            meta_copy["is_current"] = False
            old_ids_to_update.append(eid)
            old_metas_to_update.append(meta_copy)

    if old_ids_to_update:
        col.update(ids=old_ids_to_update, metadatas=old_metas_to_update)
        marked_outdated = len(old_ids_to_update)

    metadatas = []
    for c in chunks:
        meta: dict[str, Any] = {
            "bill_id": bill_id,
            "title": (title or "")[:300],
            "url": (source_url or "")[:500],
            "source_url": (source_url or "")[:500],
            "section": c["section"],
            "version_number": int(version_number),
            "document_stage": document_stage or "introduced",
            "is_current": True,
            "chunk_index": int(c["chunk_index"]),
        }
        if version_id is not None:
            meta["version_id"] = int(version_id)
        metadatas.append(meta)

    col.upsert(
        ids=new_ids,
        documents=[c["text"] for c in chunks],
        metadatas=metadatas,
    )

    return {
        "indexed_chunks": len(new_ids),
        "marked_outdated": marked_outdated,
        "collection_count": col.count(),
        "skipped": False,
    }


def query_bill_vectors(
    query: str,
    *,
    n_results: int = 5,
    include_historical: bool = False,
    bill_id: str | None = None,
    chroma_path: str | None = None,
    collection_name: str = DEFAULT_COLLECTION_NAME,
) -> dict[str, Any]:
    """Query ChromaDB collection, excluding outdated chunks by default."""
    col = get_collection(
        chroma_path=chroma_path,
        collection_name=collection_name,
        create_if_missing=False,
    )

    where_clauses: list[dict[str, Any]] = []
    if not include_historical:
        where_clauses.append({"is_current": {"$ne": False}})
    if bill_id:
        where_clauses.append({"bill_id": bill_id})

    where: dict[str, Any] | None = None
    if len(where_clauses) == 1:
        where = where_clauses[0]
    elif len(where_clauses) > 1:
        where = {"$and": where_clauses}

    kwargs: dict[str, Any] = {"query_texts": [query], "n_results": n_results}
    if where is not None:
        kwargs["where"] = where

    return col.query(**kwargs)
