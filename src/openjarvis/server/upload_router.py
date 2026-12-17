"""Upload / Paste router for ingesting documents into the knowledge store."""

from __future__ import annotations

import io
import logging
import uuid
from typing import List, Optional

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel

from openjarvis.connectors.store import KnowledgeStore
from openjarvis.core.config import DEFAULT_CONFIG_DIR

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/connectors/upload", tags=["upload"])


def _upload_namespace(request: Request, explicit_namespace: str = "") -> str:
    requester_id = str(
        getattr(getattr(request, "state", None), "requester_id", "") or ""
    ).strip()
    owner_id = str(
        getattr(getattr(request, "state", None), "owner_id", "") or ""
    ).strip()
    if requester_id:
        try:
            from openjarvis.tools.request_context import (
                is_explicit_shared_namespace,
                is_shared_personal_principal,
            )

            if is_shared_personal_principal(requester_id):
                explicit_candidates = [
                    str(explicit_namespace or "").strip(),
                    str(
                        getattr(
                            getattr(request, "state", None),
                            "explicit_shared_namespace",
                            "",
                        )
                        or ""
                    ).strip(),
                    str(
                        getattr(
                            getattr(request, "state", None),
                            "shared_namespace",
                            "",
                        )
                        or ""
                    ).strip(),
                    str(
                        getattr(
                            getattr(request, "state", None),
                            "namespace",
                            "",
                        )
                        or ""
                    ).strip(),
                ]
                try:
                    headers = getattr(request, "headers", {}) or {}
                    explicit_candidates.extend(
                        [
                            str(
                                headers.get("X-OpenJarvis-Shared-Namespace") or ""
                            ).strip(),
                            str(headers.get("X-OpenJarvis-Namespace") or "").strip(),
                        ]
                    )
                except Exception:
                    pass
                shared_namespace = next(
                    (
                        candidate
                        for candidate in explicit_candidates
                        if is_explicit_shared_namespace(
                            candidate,
                            requester_id=requester_id,
                            owner_id=owner_id,
                        )
                    ),
                    "",
                )
                if not shared_namespace:
                    raise HTTPException(
                        status_code=403,
                        detail=(
                            "Shared or synthetic principals cannot ingest "
                            "personal knowledge without an explicit shared namespace"
                        ),
                    )
                return shared_namespace
        except HTTPException:
            raise
        except Exception:
            if requester_id.startswith("rest:key:"):
                raise HTTPException(
                    status_code=403,
                    detail="Shared API-key principals cannot ingest personal knowledge",
                )
        return requester_id
    app_state = getattr(getattr(request, "app", None), "state", None)
    api_key = str(getattr(app_state, "api_key", "") or "").strip()
    if api_key:
        raise HTTPException(
            status_code=403,
            detail="Authenticated requester identity is required",
        )
    return "rest:local"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_ALLOWED_EXTENSIONS = {".txt", ".md", ".csv", ".pdf", ".docx"}


def _chunk_text(text: str, max_chars: int = 1000) -> List[str]:
    """Split *text* into ~max_chars pieces at paragraph boundaries."""
    paragraphs = text.split("\n\n")
    chunks: List[str] = []
    current = ""
    for para in paragraphs:
        para = para.strip()
        if not para:
            continue
        if current and len(current) + len(para) + 2 > max_chars:
            chunks.append(current.strip())
            current = para
        else:
            current = f"{current}\n\n{para}" if current else para
    if current.strip():
        chunks.append(current.strip())
    # Guard against very large paragraphs that exceed max_chars
    final: List[str] = []
    for chunk in chunks:
        while len(chunk) > max_chars:
            # Find last space within limit
            split_at = chunk.rfind(" ", 0, max_chars)
            if split_at == -1:
                split_at = max_chars
            final.append(chunk[:split_at].strip())
            chunk = chunk[split_at:].strip()
        if chunk:
            final.append(chunk)
    return final


def _extract_text_from_pdf(data: bytes) -> str:
    """Extract text from a PDF using pdfplumber or PyPDF2."""
    # Try pdfplumber first
    try:
        import pdfplumber  # type: ignore[import-untyped]

        with pdfplumber.open(io.BytesIO(data)) as pdf:
            pages = [p.extract_text() or "" for p in pdf.pages]
        return "\n\n".join(pages)
    except ImportError:
        pass

    # Fall back to PyPDF2
    try:
        from PyPDF2 import PdfReader  # type: ignore[import-untyped]

        reader = PdfReader(io.BytesIO(data))
        pages = [p.extract_text() or "" for p in reader.pages]
        return "\n\n".join(pages)
    except ImportError:
        raise HTTPException(
            status_code=500,
            detail=(
                "PDF parsing requires pdfplumber or PyPDF2. "
                "Install one with: pip install pdfplumber"
            ),
        )


def _extract_text_from_docx(data: bytes) -> str:
    """Extract text from a .docx file using python-docx."""
    try:
        from docx import Document  # type: ignore[import-untyped]

        doc = Document(io.BytesIO(data))
        return "\n\n".join(p.text for p in doc.paragraphs if p.text.strip())
    except ImportError:
        raise HTTPException(
            status_code=500,
            detail=(
                "DOCX parsing requires python-docx. "
                "Install with: pip install python-docx"
            ),
        )


def _get_store() -> KnowledgeStore:
    """Return a KnowledgeStore pointing at the default knowledge DB."""
    db_path = DEFAULT_CONFIG_DIR / "knowledge.db"
    return KnowledgeStore(db_path=db_path)


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class PasteRequest(BaseModel):
    title: str = ""
    content: str
    namespace: str = ""
    shared_namespace: str = ""


class IngestResponse(BaseModel):
    chunks_added: int
    source: str = "upload"


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@router.post("/ingest", response_model=IngestResponse)
async def ingest_paste(body: PasteRequest, request: Request) -> IngestResponse:
    """Ingest pasted text into the knowledge store."""
    text = body.content.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Content is empty")

    store = _get_store()
    doc_id = str(uuid.uuid4())
    chunks = _chunk_text(text)
    namespace = _upload_namespace(
        request,
        explicit_namespace=body.shared_namespace or body.namespace,
    )
    requester_id = str(
        getattr(getattr(request, "state", None), "requester_id", "") or ""
    ).strip()
    owner_id = str(
        getattr(getattr(request, "state", None), "owner_id", "") or requester_id
    ).strip()

    for idx, chunk in enumerate(chunks):
        store.store(
            chunk,
            source="upload",
            doc_type="paste",
            doc_id=doc_id,
            title=body.title or "Pasted text",
            chunk_index=idx,
            metadata={
                "_openjarvis_namespace": namespace,
                "_openjarvis_requester_id": requester_id,
                "_openjarvis_owner_id": owner_id,
            },
        )

    logger.info("Ingested %d chunks from pasted text (doc_id=%s)", len(chunks), doc_id)
    return IngestResponse(chunks_added=len(chunks))


@router.post("/ingest/files", response_model=IngestResponse)
async def ingest_files(
    request: Request,
    files: List[UploadFile] = File(...),
    title: Optional[str] = Form(None),
    namespace: Optional[str] = Form(None),
    shared_namespace: Optional[str] = Form(None),
) -> IngestResponse:
    """Ingest uploaded files into the knowledge store."""
    store = _get_store()
    total_chunks = 0
    namespace = _upload_namespace(
        request,
        explicit_namespace=shared_namespace or namespace or "",
    )
    requester_id = str(
        getattr(getattr(request, "state", None), "requester_id", "") or ""
    ).strip()
    owner_id = str(
        getattr(getattr(request, "state", None), "owner_id", "") or requester_id
    ).strip()

    for upload in files:
        filename = upload.filename or "untitled"
        ext = ""
        if "." in filename:
            ext = "." + filename.rsplit(".", 1)[-1].lower()

        if ext not in _ALLOWED_EXTENSIONS:
            allowed = ", ".join(sorted(_ALLOWED_EXTENSIONS))
            raise HTTPException(
                status_code=400,
                detail=(f"Unsupported file type: {ext}. Allowed: {allowed}"),
            )

        data = await upload.read()

        # Parse content based on extension
        if ext in (".txt", ".md", ".csv"):
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                text = data.decode("latin-1")
        elif ext == ".pdf":
            text = _extract_text_from_pdf(data)
        elif ext == ".docx":
            text = _extract_text_from_docx(data)
        else:
            continue

        text = text.strip()
        if not text:
            continue

        doc_id = str(uuid.uuid4())
        doc_title = title or filename
        chunks = _chunk_text(text)

        for idx, chunk in enumerate(chunks):
            store.store(
                chunk,
                source="upload",
                doc_type=ext.lstrip("."),
                doc_id=doc_id,
                title=doc_title,
                chunk_index=idx,
                metadata={
                    "_openjarvis_namespace": namespace,
                    "_openjarvis_requester_id": requester_id,
                    "_openjarvis_owner_id": owner_id,
                },
            )

        total_chunks += len(chunks)
        logger.info(
            "Ingested %d chunks from file %s (doc_id=%s)",
            len(chunks),
            filename,
            doc_id,
        )

    return IngestResponse(chunks_added=total_chunks)
