import json
from io import BytesIO
from urllib.parse import urlsplit
from zipfile import ZipFile

import httpx

from app.modules.documents.parsers import ParseError


class MinerU:
    base_url = "https://mineru.net/api/v4"
    max_result_size = 25 * 1024 * 1024

    def __init__(self, token: str, client: httpx.Client):
        self.headers = {"Authorization": f"Bearer {token}"}
        self.client = client

    def _data(self, response: httpx.Response):
        response.raise_for_status()
        payload = response.json()
        if payload.get("code") != 0:
            raise ParseError("MinerU 拒绝了解析请求，请检查令牌及任务配额")
        return payload["data"]

    @staticmethod
    def _service_url(url: str) -> str:
        target = urlsplit(url)
        domain = target.hostname or ""
        allowed = domain == "cdn-mineru.openxlab.org.cn" or domain.endswith(".aliyuncs.com")
        if target.scheme != "https" or not allowed or target.username or target.password or target.port not in (None, 443):
            raise ParseError("MinerU 返回了未知的文件地址")
        return url

    def submit(self, attachment_id, raw: bytes) -> str:
        data = self._data(self.client.post(
            f"{self.base_url}/file-urls/batch",
            headers=self.headers,
            json={"files": [{"name": "quotation.pdf", "data_id": str(attachment_id)}], "model_version": "vlm"},
        ))
        self.client.put(self._service_url(data["file_urls"][0]), content=raw).raise_for_status()
        return data["batch_id"]

    def poll(self, batch_id: str, attachment_id):
        data = self._data(self.client.get(
            f"{self.base_url}/extract-results/batch/{batch_id}", headers=self.headers,
        ))
        for result in data["extract_result"]:
            if result.get("data_id") != str(attachment_id):
                continue
            if result["state"] == "failed":
                raise ParseError("MinerU 解析失败，请检查 PDF 或重试")
            if result["state"] == "done":
                return self._download(result["full_zip_url"])
        return None

    def _download(self, url: str):
        with self.client.stream("GET", self._service_url(url)) as response:
            response.raise_for_status()
            archive = BytesIO()
            for chunk in response.iter_bytes():
                if archive.tell() + len(chunk) > self.max_result_size:
                    raise ParseError("MinerU 解析结果超出大小限制")
                archive.write(chunk)
        with ZipFile(archive) as package:
            for member in package.infolist():
                if not member.filename.endswith("_content_list.json"):
                    continue
                if member.file_size > self.max_result_size:
                    raise ParseError("MinerU 文本结果超出大小限制")
                payload = json.loads(package.read(member))
                if isinstance(payload, list):
                    return payload, archive.getvalue()
                break
        raise ParseError("MinerU 返回的结果缺少有效页码内容")
