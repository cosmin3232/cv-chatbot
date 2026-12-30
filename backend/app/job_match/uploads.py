import asyncio
import logging
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from ..ingest import extract_document
from ..runtime import enforce_rate_limit, enforce_upload_limits, record_upload

MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_REQUEST_BYTES = MAX_FILE_BYTES + 65536
# Comfortably above the longest accepted JSON text, even when every character is escaped.
MAX_JSON_BYTES = 256 * 1024
UPLOAD_PATH = "/api/job-description/extract"
router = APIRouter(tags=["Job match"])
logger = logging.getLogger(__name__)


class RequestBodyLimit:
    """Bound every streamed body before a parser can hold it in memory or spool it to disk."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        limit, message_text = ((MAX_REQUEST_BYTES, "Upload exceeds the 5 MB file limit.")
                               if scope["path"] == UPLOAD_PATH else (MAX_JSON_BYTES, "The request is too large."))
        total = 0

        async def limited_receive():
            nonlocal total
            message = await receive()
            total += len(message.get("body", b""))
            if total > limit:
                raise HTTPException(413, message_text)
            return message

        await self.app(scope, limited_receive, send)


class ExtractedDescription(BaseModel):
    documentId: str
    text: str
    warnings: list[str]


def extract_upload(data: bytes, suffix: str) -> str:
    with TemporaryDirectory(prefix="cv-chatbot-jd-") as directory:
        path = Path(directory) / ("job-description" + suffix)
        path.write_bytes(data)
        if suffix == ".docx":
            with ZipFile(path) as archive:
                files = archive.infolist()
                if len(files) > 1000 or sum(item.file_size for item in files) > 10 * 1024 * 1024:
                    raise ValueError("Expanded Word document is too large.")
        return extract_document(path, pdf_label="Job description", docx_label="Job description", max_pages=10, max_characters=8000)


@router.post(UPLOAD_PATH, response_model=ExtractedDescription, openapi_extra={
    "requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
        "type": "object", "required": ["file"], "properties": {"file": {"type": "string", "format": "binary"}},
    }}}},
})
async def extract_description(request: Request):
    enforce_rate_limit(request)
    if request.app.state.document_lock.locked():
        raise HTTPException(503, "Another document is being processed. Please try again shortly.")
    async with request.app.state.document_lock:
        await enforce_upload_limits(request)
        try:
            async with request.form(max_files=1, max_fields=0) as form:
                file = form.get("file")
                # Starlette creates the underlying UploadFile instance.
                if file is None or not hasattr(file, "filename"):
                    raise HTTPException(422, "Provide one PDF or DOCX in the file field.")
                suffix = Path(file.filename or "").suffix.lower()
                if suffix not in (".pdf", ".docx"):
                    raise HTTPException(415, "Only PDF and DOCX files are supported.")
                data = await file.read(MAX_FILE_BYTES + 1)
                if len(data) > MAX_FILE_BYTES:
                    raise HTTPException(413, "Upload exceeds 5 MB.")
                if not data:
                    raise HTTPException(422, "The uploaded file is empty.")
                await record_upload(request)
                try:
                    text = await asyncio.to_thread(extract_upload, data, suffix)
                except ValueError as exc:
                    raise HTTPException(422, str(exc)) from exc
                except Exception as exc:
                    raise HTTPException(422, "Could not extract this document. Try a text-based PDF, DOCX, or paste the description.") from exc
                try:
                    document_id = await asyncio.to_thread(request.app.state.job_store.save_upload, file.filename, data, text)
                except (sqlite3.Error, OSError) as exc:
                    logger.exception("Failed to archive an extracted job description")
                    raise HTTPException(503, "The upload could not be saved. Please try again later.") from exc
        except HTTPException:
            raise
        return ExtractedDescription(documentId=document_id, text=text, warnings=["Review the extracted text, reading order, and tables before analysis. Image-only PDFs require OCR."])
