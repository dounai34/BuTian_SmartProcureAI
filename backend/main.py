"""Start the loopback-only development server."""

import os
from pathlib import Path

from app.core.config import load_project_environment


def run() -> None:
    import uvicorn

    load_project_environment()
    database = Path(__file__).resolve().with_name("smartprocure.sqlite3")
    os.environ.setdefault("DATABASE_URL", f"sqlite:///{database.as_posix()}")
    if "SMARTPROCURE_BUYER_KEY" not in os.environ and "SMARTPROCURE_REQUESTER_KEY" not in os.environ:
        os.environ["SMARTPROCURE_BUYER_KEY"] = "local-buyer-demo"
        os.environ["SMARTPROCURE_REQUESTER_KEY"] = "local-requester-demo"
        os.environ.setdefault("SMARTPROCURE_APPROVER_KEY", "local-approver-demo")
        os.environ.setdefault("SMARTPROCURE_ADMIN_KEY", "local-admin-demo")

    uvicorn.run("app.main:app", host="127.0.0.1", port=8000)


if __name__ == "__main__":
    run()
