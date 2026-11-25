from dataclasses import dataclass
import os
from pathlib import Path

from dotenv import load_dotenv


def load_project_environment() -> None:
    env_file = Path(__file__).resolve().parents[2] / ".env"
    load_dotenv(env_file, override=False, interpolate=False)


@dataclass(frozen=True)
class Settings:
    database_url: str
    buyer_key: str
    requester_key: str
    approver_key: str = ""
    admin_key: str = ""
    redis_url: str = ""
    queue_namespace: str = "smartprocure"
    report_oss: bool = False
    alert_webhook: str = ""

    @classmethod
    def from_environment(cls):
        load_project_environment()
        settings = cls(
            database_url=os.getenv("DATABASE_URL", "sqlite:///./smartprocure.sqlite3"),
            buyer_key=os.getenv("SMARTPROCURE_BUYER_KEY", ""),
            requester_key=os.getenv("SMARTPROCURE_REQUESTER_KEY", ""),
            approver_key=os.getenv("SMARTPROCURE_APPROVER_KEY", ""),
            admin_key=os.getenv("SMARTPROCURE_ADMIN_KEY", ""),
            redis_url=os.getenv("SMARTPROCURE_REDIS_URL", ""),
            queue_namespace=os.getenv("SMARTPROCURE_QUEUE_NAMESPACE", "smartprocure"),
            report_oss=os.getenv("SMARTPROCURE_REPORT_STORAGE", "").lower() == "oss",
            alert_webhook=os.getenv("SMARTPROCURE_ALERT_WEBHOOK", ""),
        )
        keys = [key for key in (settings.buyer_key, settings.requester_key, settings.approver_key, settings.admin_key) if key]
        if len(set(keys)) != len(keys):
            raise ValueError("配置的角色密钥必须互不相同")
        return settings
