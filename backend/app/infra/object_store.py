import os
from functools import cached_property
from pathlib import Path

import alibabacloud_oss_v2 as oss
from alibabacloud_oss_v2.exceptions import OperationError, ServiceError
from minio import Minio


OSS_BACKEND = "oss"
LEGACY_BACKEND = "legacy"
OSS_PREFIX = "smartprocure/quotations/"


class StorageConfigurationError(ValueError):
    pass


class ObjectStorage:
    @cached_property
    def oss_connection(self):
        names = ("OSS_REGION", "OSS_BUCKET", "OSS_ACCESS_KEY_ID", "OSS_ACCESS_KEY_SECRET")
        values = {name: os.getenv(name, "").strip() for name in names}
        missing = [name for name, value in values.items() if not value]
        if missing:
            raise StorageConfigurationError("请在 backend/.env 中填写 " + "、".join(missing) + "，然后重启 API 和 Worker")

        config = oss.config.load_default()
        config.region = values["OSS_REGION"]
        config.credentials_provider = oss.credentials.StaticCredentialsProvider(
            values["OSS_ACCESS_KEY_ID"],
            values["OSS_ACCESS_KEY_SECRET"],
            os.getenv("OSS_SECURITY_TOKEN", "").strip() or None,
        )
        endpoint = os.getenv("OSS_ENDPOINT", "").strip()
        if endpoint:
            config.endpoint = endpoint if "://" in endpoint else f"https://{endpoint}"
        return oss.Client(config), values["OSS_BUCKET"]

    @cached_property
    def legacy_minio_connection(self):
        client = Minio(
            os.environ["MINIO_ENDPOINT"],
            access_key=os.environ["MINIO_ACCESS_KEY"],
            secret_key=os.environ["MINIO_SECRET_KEY"],
            secure=os.getenv("MINIO_SECURE", "true").lower() == "true",
        )
        return client, os.getenv("MINIO_BUCKET", "smartprocure")

    def check_write_configuration(self) -> None:
        # Creating the client validates configuration without uploading or contacting the bucket.
        _ = self.oss_connection

    def exists_in_oss(self, key: str) -> bool:
        client, bucket = self.oss_connection
        return client.is_object_exist(bucket=bucket, key=OSS_PREFIX + key)

    def put(self, key: str, content: bytes, media_type: str, *, prefix: str = OSS_PREFIX):
        client, bucket = self.oss_connection
        client.put_object(oss.PutObjectRequest(
            bucket=bucket,
            key=prefix + key,
            content_type=media_type,
            body=content,
        ))

    def get(self, key: str, *, backend: str = OSS_BACKEND, prefix: str = OSS_PREFIX) -> bytes:
        if backend == OSS_BACKEND:
            client, bucket = self.oss_connection
            try:
                result = client.get_object(oss.GetObjectRequest(bucket=bucket, key=prefix + key))
            except OperationError as exc:
                cause = exc.unwrap()
                if isinstance(cause, ServiceError) and cause.code == "NoSuchKey":
                    raise FileNotFoundError("OSS 原件不存在") from exc
                raise
            try:
                return result.body.read()
            finally:
                result.body.close()
        if backend != LEGACY_BACKEND:
            raise StorageConfigurationError("附件使用了未知的存储后端")
        if os.getenv("MINIO_ENDPOINT"):
            client, bucket = self.legacy_minio_connection
            response = client.get_object(bucket, key)
            try:
                return response.read()
            finally:
                response.close()
                response.release_conn()
        default = Path(__file__).resolve().parents[2] / "var" / "objects"
        directory = Path(os.getenv("SMARTPROCURE_OBJECT_DIR", str(default)))
        return (directory / key).read_bytes()


def make_storage() -> ObjectStorage:
    return ObjectStorage()
