import io
import logging
from pathlib import Path
from docx import Document  # Reads Word (.docx) files
from pypdf import PdfReader  # Reads PDF (.pdf) files
from app.aws import client, embed  # AWS service client helper and text-to-vector embedder
from app.vector import upsert  # Saves embedding vectors into Pinecone
from app.config import settings  # Cached application settings
from app.db import connection, audit  # Database connection context manager and audit log writer
from app.observability import trace, initialize  # Tracing decorator and telemetry initializer

# Set up tracing/observability before running worker logic
initialize()

# Configure console/log formatting with timestamps and log levels
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("nexora.worker")  # Named logger for background ingestion worker


def parse(blob: bytes, suffix: str):
    # Extract text from PDF bytes page by page (1-indexed page numbers)
    if suffix == ".pdf":
        reader = PdfReader(io.BytesIO(blob))
        return [(i + 1, page.extract_text() or "") for i, page in enumerate(reader.pages)]
    # Extract all paragraph text from a Word document as a single section (page 1)
    if suffix == ".docx":
        doc = Document(io.BytesIO(blob))
        return [(1, "\n".join(p.text for p in doc.paragraphs))]
    # Treat other file types as plain UTF-8 text (page 1)
    return [(1, blob.decode("utf-8"))]


def chunks(text, size=1200, overlap=180):
    # Collapse extra whitespace/newlines into single spaces
    text = " ".join(text.split())
    pos = 0
    # Slide a window of `size` characters across the text, stepping forward by `size - overlap`
    # so adjacent chunks share `overlap` characters of context
    while pos < len(text):
        yield text[pos : pos + size]
        if pos + size >= len(text):
            break
        pos += size - overlap


@trace("process_s3_key")  # Record trace span for processing an S3 file
def process_s3_key(key):
    s = settings()
    # Lock the document row briefly to check status and mark it as actively processing
    with connection() as conn:
        doc = conn.execute(
            "SELECT * FROM documents WHERE s3_key=%s FOR UPDATE", (key,)
        ).fetchone()
        # Skip if the document record is missing, already ready, or not in a processable state
        if not doc or doc["status"] == "ready":
            return
        if doc["status"] not in ("pending", "failed"):
            return
        conn.execute("UPDATE documents SET status='processing' WHERE id=%s", (doc["id"],))

    try:
        # Download the file from S3 and enforce the max upload size limit
        obj = client("s3").get_object(Bucket=s.s3_bucket, Key=key)
        if obj["ContentLength"] > s.max_upload_bytes:
            raise ValueError("Upload too large")
        # Read up to max_upload_bytes + 1 so we catch oversized files even if ContentLength lied
        blob = obj["Body"].read(s.max_upload_bytes + 1)
        if len(blob) > s.max_upload_bytes:
            raise ValueError("Upload too large")

        # Basic check that a .pdf file actually starts with the PDF header signature
        if Path(key).suffix.lower() == ".pdf" and not blob.startswith(b"%PDF"):
            raise ValueError("Invalid PDF")

        # Extract text by page and split each page's text into overlapping chunks
        pages = parse(blob, Path(key).suffix.lower())
        parts = [(page, part) for page, text in pages for part in chunks(text)]
        if not parts:
            raise ValueError("No extractable text; scanned PDFs need Textract OCR")

        # Turn each text chunk into an embedding vector with metadata and access-control fields
        vectors = []
        for i, (page, part) in enumerate(parts):
            vectors.append({
                "id": f'{doc["id"]}:{doc["current_version"]}:{i}',
                "values": embed(part),
                "metadata": {
                    "document_id": str(doc["id"]),
                    "title": doc["title"],
                    "page": page,
                    "text": part,
                    "owner_sub": doc["owner_sub"],
                    "allowed_groups": doc["allowed_groups"],
                },
            })

        # Upload vectors to Pinecone in batches of 50 to respect payload/metadata limits
        for i in range(0, len(vectors), 50):
            upsert(doc["tenant_id"], vectors[i : i + 50])

        # Mark the document as 'ready' and write an audit event in the database
        with connection() as conn:
            conn.execute("UPDATE documents SET status='ready' WHERE id=%s", (doc["id"],))
            audit(
                conn,
                doc["owner_sub"],
                doc["tenant_id"],
                "ingest_ready",
                {"document_id": str(doc["id"]), "chunks": len(parts)},
            )
        log.info("Ingested document %s chunks=%d", doc["id"], len(parts))

    except Exception:
        # Log the failure and mark the document status as 'failed' before re-raising
        log.exception("Ingestion failed for key %s", key)
        with connection() as conn:
            conn.execute("UPDATE documents SET status='failed' WHERE id=%s", (doc["id"],))
        raise