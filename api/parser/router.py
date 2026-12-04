import os
import tempfile

from fastapi import APIRouter, Depends, HTTPException, UploadFile, status
from fastapi.concurrency import run_in_threadpool

from api.deps import Principal, require_principal
from api.uploads import MB, read_limited
from infrastructure.parser.resume import ResumeParser

router = APIRouter(tags=["misc"])

MAX_FILES = 10
MAX_FILE_BYTES = 10 * MB


def _parse(data: bytes) -> dict:
    fd, tmp_path = tempfile.mkstemp(suffix=".pdf")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        return ResumeParser(tmp_path).get_extracted_data()
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


@router.post("/parser")
async def parse_resumes(
    files: list[UploadFile], principal: Principal = Depends(require_principal)
):
    if not files:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "No file uploaded. Send multipart 'files'."
        )
    if len(files) > MAX_FILES:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, f"At most {MAX_FILES} files per request."
        )
    results = []
    for upload in files:
        data = await read_limited(upload, MAX_FILE_BYTES)
        if not data.startswith(b"%PDF-"):
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, f"{upload.filename} is not a PDF."
            )
        # PDF parsing is CPU-bound: keep it off the event loop
        results.append({"name": upload.filename, "data": await run_in_threadpool(_parse, data)})
    return {"results": results}
