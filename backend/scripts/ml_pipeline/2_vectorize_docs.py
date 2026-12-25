import os
import sys
from tqdm import tqdm
import chromadb
from chromadb.utils import embedding_functions

# Add backend root (project_root) to path
project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from app import create_app
from models import Bill, BillContent

CHROMA_DB_PATH = os.path.join(project_root, "instance", "chroma_db")
COLLECTION_NAME = "legal_bills"
EMBEDDING_MODEL_NAME = "all-MiniLM-L6-v2"
MIN_TEXT_CHARS = 100


def chunk_text(text, chunk_size=1000, overlap=200):
    """Simple chunking function to split text into overlapping chunks."""
    if not text:
        return []

    words = text.split()
    chunks = []
    for i in range(0, len(words), chunk_size - overlap):
        chunk = " ".join(words[i:i + chunk_size])
        if chunk.strip():
            chunks.append(chunk)
    return chunks


def vectorize_bills(chunk_size=1000, overlap=200):
    """Read bills + full text from SQLite and incrementally store embeddings in ChromaDB."""
    print("Starting vectorization pipeline...")
    os.makedirs(CHROMA_DB_PATH, exist_ok=True)

    # Initialize ChromaDB client and preserve any existing collection/vectors
    client = chromadb.PersistentClient(path=CHROMA_DB_PATH)
    sentence_transformer_ef = embedding_functions.SentenceTransformerEmbeddingFunction(
        model_name=EMBEDDING_MODEL_NAME
    )
    collection = client.get_or_create_collection(
        name=COLLECTION_NAME,
        embedding_function=sentence_transformer_ef,
    )

    # Load existing IDs and bill_ids so re-runs never duplicate vectors
    existing = collection.get(include=["metadatas"])
    existing_ids = set(existing.get("ids") or [])
    existing_bill_ids = {
        meta.get("bill_id")
        for meta in (existing.get("metadatas") or [])
        if isinstance(meta, dict) and meta.get("bill_id")
    }

    app = create_app()
    stats = {
        "total_bills_in_db": 0,
        "bills_processed_new": 0,
        "bills_skipped_existing": 0,
        "bills_skipped_empty_or_invalid": 0,
        "bills_failed": 0,
        "chunks_generated": 0,
        "embeddings_added": 0,
        "collection_total_vectors": 0,
    }

    with app.app_context():
        bills = (
            Bill.query
            .outerjoin(BillContent, Bill.id == BillContent.bill_id)
            .order_by(Bill.id.asc())
            .all()
        )
        stats["total_bills_in_db"] = len(bills)
        print(f"Loaded {len(bills)} bills from SQLite; {len(existing_bill_ids)} bills already in ChromaDB.")

        for bill in tqdm(bills, desc="Vectorizing bills"):
            bill_id = (bill.bill_id or "").strip()
            if not bill_id:
                stats["bills_skipped_empty_or_invalid"] += 1
                continue

            if bill_id in existing_bill_ids:
                stats["bills_skipped_existing"] += 1
                continue

            full_text = (bill.content.full_text if bill.content else "") or ""
            if len(full_text.strip()) < MIN_TEXT_CHARS:
                stats["bills_skipped_empty_or_invalid"] += 1
                continue

            title = (bill.title or "").strip() or f"Bill {bill.id}"
            url = (bill.url or "").strip()
            if not url:
                print(f"Warning: Missing URL for bill_id={bill_id}; storing empty URL metadata.")

            chunks = chunk_text(full_text, chunk_size=chunk_size, overlap=overlap)
            if not chunks:
                stats["bills_skipped_empty_or_invalid"] += 1
                continue

            ids = [f"{bill_id}__chunk_{j}" for j in range(len(chunks))]
            # Guard against partial prior writes if chunk IDs already exist
            if all(cid in existing_ids for cid in ids):
                stats["bills_skipped_existing"] += 1
                existing_bill_ids.add(bill_id)
                continue

            metadatas = [
                {
                    "bill_id": bill_id,
                    "title": title,
                    "url": url,
                    "chunk_index": j,
                }
                for j in range(len(chunks))
            ]

            stats["chunks_generated"] += len(chunks)
            try:
                collection.upsert(
                    documents=chunks,
                    metadatas=metadatas,
                    ids=ids,
                )
                existing_ids.update(ids)
                existing_bill_ids.add(bill_id)
                stats["bills_processed_new"] += 1
                stats["embeddings_added"] += len(chunks)
            except Exception as e:
                stats["bills_failed"] += 1
                print(f"Error adding to collection for bill {bill_id} ({title}): {e}")

    stats["collection_total_vectors"] = collection.count()
    print(f"Vectorization complete! Data saved to {CHROMA_DB_PATH}")
    print("===== VECTORIZATION SUMMARY =====")
    for k, v in stats.items():
        print(f"  {k}: {v}")
    print("=================================")
    return stats


def main():
    vectorize_bills()


if __name__ == "__main__":
    main()
