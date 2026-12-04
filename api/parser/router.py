import os
import tempfile

from fastapi import APIRouter, HTTPException, UploadFile, status

from infrastructure.parser.resume import ResumeParser

router = APIRouter(tags=["misc"])


@router.post("/parser")
async def parse_resumes(files: list[UploadFile]):
    if not files:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "No file uploaded. Send multipart 'files'."
        )
    results = []
    for upload in files:
        fd, tmp_path = tempfile.mkstemp(suffix=".pdf")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(await upload.read())
            results.append(
                {
                    "name": upload.filename,
                    "data": ResumeParser(tmp_path).get_extracted_data(),
                }
            )
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    return {"results": results}
