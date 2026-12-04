"""Bounded reads for multipart uploads."""
from fastapi import HTTPException, UploadFile

MB = 1024 * 1024
_CHUNK = 64 * 1024


async def read_limited(upload: UploadFile, max_bytes: int) -> bytes:
	"""Read an upload, refusing it with 413 once it passes max_bytes."""
	buf = bytearray()
	while chunk := await upload.read(_CHUNK):
		buf += chunk
		if len(buf) > max_bytes:
			raise HTTPException(
				413,
				f"{upload.filename or 'file'} is larger than {max_bytes // MB} MB",
			)
	return bytes(buf)
