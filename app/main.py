import re  # Regular expressions module (imported here, though not directly called in this file)
import uuid  # Generates and parses unique IDs (UUIDs) for documents, approvals, and chats
from pathlib import Path
from fastapi import FastAPI, Depends, HTTPException, Request  # Web framework, auth dependency, errors, and request object
from fastapi.responses import HTMLResponse  # Returns HTML pages
from fastapi.staticfiles import StaticFiles  # Serves static assets (CSS/JS)
from fastapi.templating import Jinja2Templates  # Renders HTML templates
from pydantic import BaseModel, Field  # Request payload validation and field constraints
from app.observability import initialize  # Sets up tracing/observability
from app.demo_context import principal, Principal  # Extracts current user/tenant/admin context ("principal")
from app.aws import client  # AWS service client helper (used here for S3)
from app.config import settings  # Cached application settings
from app.db import connection, audit  # Database connection helper and audit-log writer
from app.rag import chat  # Runs the RAG workflow graph to answer questions
from app.guardrails import check_input, classify_input  # Input safety checks (`check_input` imported here)
from app.memory import history, save_turn, list_messages  # Reads and writes chat history
from worker.ingest import process_s3_key  # Downloads, chunks, embeds, and indexes uploaded files

# Initialize tracing/observability once at startup
initialize()

# Locate this file's folder and create the FastAPI web application
BASE = Path(__file__).resolve().parent
app = FastAPI(title="Nexora Enterprise RAG", docs_url="/api/docs")
# Serve files under `./static` at `/static/...`
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
# Set up Jinja2 HTML templates from `./templates`
templates = Jinja2Templates(directory=BASE / "templates")


# Request body schema for starting a document upload
class Upload(BaseModel):
    filename: str = Field(min_length=1, max_length=180)


# Request body schema for asking a question in chat
class Ask(BaseModel):
    question: str = Field(min_length=3, max_length=2000)
    conversation_id: uuid.UUID | None = None  # Optional existing chat ID; creates a new one if omitted


# Request body schema for submitting user feedback
class Feedback(BaseModel):
    document_id: str | None = None  # Optional related document ID (not inserted into DB below)
    rating: int = Field(ge=-1, le=1)  # Rating between -1 and 1
    note: str = Field(default="", max_length=500)


# Serve the main web UI page
@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    return templates.TemplateResponse(
        "index.html",
        {
            "request": request,
            "region": settings().aws_region,
            "mode": "single-workspace demo",
        },
    )


# Liveness health check: confirms the web server process is running
@app.get("/health/live")
def live():
    return {"status": "alive"}


# Readiness health check: confirms the database responds to a simple query
@app.get("/health/ready")
def ready():
    try:
        with connection() as conn:
            conn.execute("SELECT 1").fetchone()
        return {"status": "ready"}
    except Exception as exc:
        raise HTTPException(503, "Database unavailable") from exc


# Create a 'pending' document record and return a short-lived S3 presigned upload URL
@app.post("/api/documents/uploads")
def create_upload(body: Upload, p: Principal = Depends(principal)):
    # Allow only supported document extensions
    suffix = Path(body.filename).suffix.lower()
    if suffix not in {".pdf", ".docx", ".txt", ".md"}:
        raise HTTPException(400, "Allowed types: PDF, DOCX, TXT, MD")

    doc_id = str(uuid.uuid4())
    # Build a unique S3 object key scoped to the user's tenant and new document ID
    key = f"tenants/{p.tenant}/incoming/{doc_id}/v1{suffix}"

    with connection() as conn:
        # Insert metadata row with status 'pending' and default access group ["workspace"]
        conn.execute(
            """INSERT INTO documents(id,tenant_id,title,owner_sub,allowed_groups,s3_key,status,current_version)
                        VALUES (%s,%s,%s,%s,%s,%s,'pending',1)""",
            (doc_id, p.tenant, body.filename, p.subject, ["workspace"], key),
        )
        # Record that an upload was requested
        audit(conn, p.subject, p.tenant, "upload_requested", {"document_id": doc_id})

    # Browser PUTs to S3; a separate completion request triggers synchronous ingestion.
    # Generate a 5-minute presigned URL so the client can upload directly to S3
    url = client("s3").generate_presigned_url(
        "put_object",
        Params={
            "Bucket": settings().s3_bucket,
            "Key": key,
            "ContentType": "application/octet-stream",
        },
        ExpiresIn=300,
    )
    return {
        "document_id": doc_id,
        "upload_url": url,
        "headers": {"Content-Type": "application/octet-stream"},
    }


# Request body schema for finishing an upload and triggering ingestion
class CompleteUpload(BaseModel):
    document_id: uuid.UUID


# Trigger ingestion after the client finishes uploading the file to S3
@app.post("/api/documents/complete")
def complete_upload(body: CompleteUpload, p: Principal = Depends(principal)):
    with connection() as conn:
        # Look up the document within the caller's tenant
        row = conn.execute(
            """SELECT s3_key,status FROM documents WHERE id=%s AND tenant_id=%s""",
            (body.document_id, p.tenant),
        ).fetchone()
    if not row:
        raise HTTPException(404, "Document not found")
    # Return immediately if already processed, or reject if another worker is actively processing it
    if row["status"] == "ready":
        return {"status": "ready"}
    if row["status"] == "processing":
        raise HTTPException(409, "Already processing")

    try:
        # Run synchronous ingestion (parse -> chunk -> embed -> upsert into Pinecone)
        process_s3_key(row["s3_key"])
    except Exception as exc:
        raise HTTPException(
            502, "Ingestion failed. Check server logs and document status."
        ) from exc
    return {"status": "ready"}


# List documents in the caller's tenant that match their allowed groups or ownership
@app.get("/api/documents")
def documents(p: Principal = Depends(principal)):
    with connection() as conn:
        rows = conn.execute(
            """SELECT id,title,status,current_version,created_at,allowed_groups FROM documents
            WHERE tenant_id=%s AND (allowed_groups && %s::text[] OR owner_sub=%s)
            ORDER BY created_at DESC LIMIT 100""",
            (p.tenant, list(p.groups), p.subject),
        ).fetchall()
    return {"documents": rows}


# Main chat endpoint: checks guardrails, handles human-in-the-loop approvals, and runs RAG
@app.post("/api/chat")
def ask(body: Ask, p: Principal = Depends(principal)):
    # Run input guardrail check and log/reject if blocked
    reason = classify_input(body.question)
    if reason:
        with connection() as conn:
            audit(
                conn,
                p.subject,
                p.tenant,
                "guardrail_input_blocked",
                {"reason": reason},
            )
        raise HTTPException(
            400, f"Input guardrail blocked this request ({reason})."
        )

    # If Human-in-the-Loop (HITL) is enabled and the prompt contains sensitive action phrases,
    # create a pending approval record instead of answering immediately
    if settings().hitl_enabled and any(
        x in body.question.lower()
        for x in ("delete", "export", "send to", "update policy")
    ):
        with connection() as conn:
            row = conn.execute(
                "INSERT INTO approvals(tenant_id,requester,question,status) VALUES (%s,%s,%s,%s) RETURNING id",
                (p.tenant, p.subject, body.question, "pending"),
            ).fetchone()
            audit(
                conn,
                p.subject,
                p.tenant,
                "approval_requested",
                {"id": str(row["id"])},
            )
        return {
            "answer": "This request requires administrator approval before any action. Open the Approvals tab to review it.",
            "sources": [],
            "status": "pending_approval",
            "approval_id": str(row["id"]),
        }

    # Reuse existing conversation ID or generate a new one, load prior turns, and run the RAG graph
    conversation_id = body.conversation_id or uuid.uuid4()
    prior = history(p.tenant, conversation_id)
    result = chat(p, body.question, prior)
    # Persist this user-assistant exchange in conversation memory
    save_turn(p.tenant, conversation_id, body.question, result["answer"])

    # If the output guardrail blocked the generated answer, log an audit event and clear sources
    if (
        result.get("answer")
        == "The response was blocked by the sensitive-data output guardrail."
    ):
        with connection() as conn:
            audit(
                conn,
                p.subject,
                p.tenant,
                "guardrail_output_blocked",
                {"conversation_id": str(conversation_id)},
            )
        result["status"] = "guardrail_blocked"
        result["sources"] = []

    return {**result, "conversation_id": str(conversation_id)}


# Fetch message history for a given conversation within the caller's tenant
@app.get("/api/conversations/{conversation_id}/messages")
def conversation_messages(
    conversation_id: uuid.UUID, p: Principal = Depends(principal)
):
    return {
        "conversation_id": str(conversation_id),
        "messages": list_messages(p.tenant, conversation_id),
    }


# Save user rating and optional note into the feedback table
@app.post("/api/feedback")
def feedback(body: Feedback, p: Principal = Depends(principal)):
    with connection() as conn:
        conn.execute(
            "INSERT INTO feedback(tenant_id,actor,rating,note) VALUES (%s,%s,%s,%s)",
            (p.tenant, p.subject, body.rating, body.note),
        )
    return {"saved": True}


# Admin/analytics endpoint returning document counts by status and feedback counts by rating
@app.get("/api/admin/metrics")
def metrics(p: Principal = Depends(principal)):
    with connection() as conn:
        docs = conn.execute(
            "SELECT status,count(*) AS total FROM documents WHERE tenant_id=%s GROUP BY status",
            (p.tenant,),
        ).fetchall()
        fb = conn.execute(
            "SELECT rating,count(*) AS total FROM feedback WHERE tenant_id=%s GROUP BY rating",
            (p.tenant,),
        ).fetchall()
    return {"documents": docs, "feedback": fb}


# Request body schema for approving or rejecting a pending item
class ApprovalDecision(BaseModel):
    approve: bool


# List approval requests for the tenant (admin users only)
@app.get("/api/approvals")
def list_approvals(p: Principal = Depends(principal)):
    if not p.admin:
        raise HTTPException(403, "Admin only")
    with connection() as conn:
        rows = conn.execute(
            "SELECT id,requester,question,status,reviewer,created_at,reviewed_at FROM approvals WHERE tenant_id=%s ORDER BY created_at DESC LIMIT 100",
            (p.tenant,),
        ).fetchall()
    return {"approvals": rows}


# Approve or reject a pending approval request (admin users only)
@app.post("/api/approvals/{approval_id}/decision")
def decide(
    approval_id: uuid.UUID,
    body: ApprovalDecision,
    p: Principal = Depends(principal),
):
    if not p.admin:
        raise HTTPException(403, "Admin only")
    with connection() as conn:
        # Update only if the approval is still 'pending' in this tenant
        row = conn.execute(
            "UPDATE approvals SET status=%s,reviewer=%s,reviewed_at=now() WHERE id=%s AND tenant_id=%s AND status='pending' RETURNING id",
            (
                "approved" if body.approve else "rejected",
                p.subject,
                approval_id,
                p.tenant,
            ),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Pending approval not found")
        audit(
            conn,
            p.subject,
            p.tenant,
            "approval_decided",
            {"id": str(approval_id), "approved": body.approve},
        )
    # Approval is a decision record only; it never automatically executes a destructive action.
    return {
        "status": "approved" if body.approve else "rejected",
        "executed": False,
    }


# Return counts of blocked input/output guardrail audit events (admin users only)
@app.get("/api/admin/guardrails")
def guardrail_metrics(p: Principal = Depends(principal)):
    if not p.admin:
        raise HTTPException(403, "Admin only")
    with connection() as conn:
        rows = conn.execute(
            """SELECT action,count(*) AS total FROM audit_events
            WHERE tenant_id=%s AND action IN ('guardrail_input_blocked','guardrail_output_blocked')
            GROUP BY action ORDER BY action""",
            (p.tenant,),
        ).fetchall()
    return {
        "events": rows,
        "mode": "deterministic_demo",
        "managed_bedrock_guardrails": False,
    }