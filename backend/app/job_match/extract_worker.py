"""Reads one uploaded document in its own process: python -m app.job_match.extract_worker .pdf < file

The server runs this so that it can stop a document that takes too long to read.
Prints {"text": ...}, or {"error": ...} with a message the visitor may see.
"""

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from ..ingest import extract_document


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


if __name__ == "__main__":
    try:
        result = {"text": extract_upload(sys.stdin.buffer.read(), sys.argv[1])}
    except ValueError as exc:
        result = {"error": str(exc)}
    # ASCII only, so the console encoding cannot change the text.
    print(json.dumps(result))
