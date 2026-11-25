"""Read-only readiness and schema checks for an isolated Compose deployment."""
import argparse
import os
from urllib.parse import urlsplit

import httpx
from sqlalchemy import text

from app.core.config import Settings
from app.infra.database import make_engine
from app.modules.operations.queue import QUEUES


def verify(url, admin_key):
    target = urlsplit(url)
    if target.scheme != "http" or target.hostname not in {"127.0.0.1", "::1", "localhost"}:
        raise ValueError("验收入口必须是本机 HTTP 地址")
    settings = Settings.from_environment()
    engine = make_engine(os.getenv('SMARTPROCURE_ACCEPTANCE_DATABASE_URL') or settings.database_url)
    try:
        with engine.connect() as db:
            if engine.dialect.name != "postgresql":
                raise ValueError("Compose 验收需要指向同一 PostgreSQL 实例的 DATABASE_URL")
            pgvector = db.execute(text("SELECT extversion FROM pg_extension WHERE extname='vector'")).scalar_one()
            revision = db.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        with httpx.Client(base_url=url, timeout=6, trust_env=False, headers={"Authorization": "Bearer " + admin_key}) as client:
            assert client.get("/api/v1/health").raise_for_status().json()["status"] == "ok"
            metrics = client.get("/api/v1/operations").raise_for_status().json()
        workers = metrics["workers"]
        if {worker["queue"] for worker in workers if not worker["stale"] and worker["transport"] == "REDIS"} != set(QUEUES):
            raise RuntimeError("尚未收到两个 Worker 的 Redis 心跳")
        print(f"revision={revision} pgvector={pgvector} workers=redis")
    finally:
        engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    args = parser.parse_args()
    config = Settings.from_environment()
    if not config.admin_key:
        parser.error("需要 SMARTPROCURE_ADMIN_KEY")
    verify(args.url, config.admin_key)
