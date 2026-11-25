from hashlib import sha256
from pathlib import PurePosixPath

from fastapi import HTTPException, Response
from urllib.parse import quote

from app.modules.documents.parsers import MAX_UPLOAD, PDF


def pdf_upload(file):
    data = file.file.read(MAX_UPLOAD + 1)
    if not data or len(data) > MAX_UPLOAD:
        raise HTTPException(413, "PDF 不能为空且不得超过 10 MB")
    name = PurePosixPath((file.filename or "").replace(chr(92), "/")).name
    if not name.lower().endswith(".pdf") or len(name) > 180 or not all(c.isprintable() for c in name) or not data.startswith(b"%PDF-"):
        raise HTTPException(422, "请选择有效的 PDF 文件")
    return name, data, sha256(data).hexdigest()


def store_pdf(storage, prefix, key, data):
    try:
        storage.put(key, data, PDF, prefix=prefix)
    except Exception as exc:
        raise HTTPException(503, "OSS 写入失败，请检查对应目录的访问权限") from exc


def download_pdf(storage, prefix, key, digest, filename):
    try:
        data = storage.get(key, prefix=prefix)
    except Exception as exc:
        raise HTTPException(503, "原件暂无法读取") from exc
    if sha256(data).hexdigest() != digest:
        raise HTTPException(503, "原件完整性校验失败")
    return Response(data, media_type=PDF, headers={
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(filename, safe=""),
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
    })
