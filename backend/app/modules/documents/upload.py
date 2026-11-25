from typing import Annotated

from fastapi import Depends, HTTPException, Request
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from app.core.security import Buyer, User
from app.modules.documents.parsers import MAX_UPLOAD


MAX_MULTIPART_BYTES = MAX_UPLOAD + 64 * 1024


class InMemoryMultipartParser(MultiPartParser):
    spool_max_size = MAX_MULTIPART_BYTES


async def bounded_form(request: Request, *, max_fields=0):
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "multipart/form-data":
        raise HTTPException(415, "请以 multipart/form-data 上传文件")

    async def bounded_stream():
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > MAX_MULTIPART_BYTES:
                raise HTTPException(413, "文件不得超过 10 MB")
            yield chunk

    parser = InMemoryMultipartParser(request.headers, bounded_stream(), max_files=1, max_fields=max_fields)
    try:
        form = await parser.parse()
    except MultiPartException as exc:
        raise HTTPException(422, "请选择一个有效的上传文件") from exc
    return form


def file_from(form):
    file = form.get("file")
    if not isinstance(file, UploadFile):
        raise HTTPException(422, "请选择上传文件")
    return file


async def uploaded_file(request: Request, actor: Buyer):
    form = await bounded_form(request)
    try:
        yield file_from(form)
    finally:
        await form.close()


QuotationUpload = Annotated[UploadFile, Depends(uploaded_file)]


async def evidence_form(request: Request, actor: User):
    form = await bounded_form(request, max_fields=2)
    try:
        yield file_from(form), form.get("version"), form.get("note")
    finally:
        await form.close()


EvidenceSubmission = Annotated[tuple, Depends(evidence_form)]
