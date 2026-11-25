"""Measure loopback health URL latency and validate SQLite backup/restore."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from math import ceil
from shutil import copytree
from pathlib import Path
import sqlite3
from time import perf_counter
from urllib.parse import urlsplit

import httpx


def latency(url, requests, concurrency):
    parsed = urlsplit(url)
    if parsed.scheme != "http" or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("只允许压测本机 HTTP 实例")
    with httpx.Client(timeout=5, trust_env=False) as client, ThreadPoolExecutor(concurrency) as pool:
        def probe(_):
            started = perf_counter()
            response = client.get(url.rstrip("/") + "/api/v1/health")
            response.raise_for_status()
            return (perf_counter() - started) * 1000

        values = sorted(pool.map(probe, range(requests)))
    print(f"requests={requests} concurrency={concurrency} p50_ms={values[ceil(requests*0.5)-1]:.2f} "
          f"p95_ms={values[ceil(requests*0.95)-1]:.2f}")


def copy_database(source: Path, target: Path):
    if not source.is_file() or target.exists():
        raise ValueError("源文件应存在，目标文件应为新路径")
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as db, closing(sqlite3.connect(target)) as copy:
        db.backup(copy)
        if copy.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise RuntimeError(f"备份完整性校验失败: {target}")


def verify_restore(source: Path, backup: Path, restored: Path):
    if any(path.exists() for path in (backup, restored)) or len({source, backup, restored}) != 3:
        raise ValueError("备份和恢复目标应为两个不同的新路径")
    source_checkpoint = source.with_name(source.name + ".langgraph")
    objects = source.with_name(source.name + '.objects')
    if objects.exists() and any(path.with_name(path.name + '.objects').exists() for path in (backup, restored)):
        raise ValueError('目标附件目录已存在')
    if source_checkpoint.exists():
        if any(path.with_name(path.name + ".langgraph").exists() for path in (backup, restored)):
            raise ValueError("目标检查点文件已存在")
    copy_database(source, backup)
    copy_database(backup, restored)
    if source_checkpoint.is_file():
        backup_checkpoint = backup.with_name(backup.name + ".langgraph")
        copy_database(source_checkpoint, backup_checkpoint)
        copy_database(backup_checkpoint, restored.with_name(restored.name + ".langgraph"))
    if objects.is_dir():
        backup_objects = backup.with_name(backup.name + '.objects')
        copytree(objects, backup_objects)
        copytree(backup_objects, restored.with_name(restored.name + '.objects'))
    with closing(sqlite3.connect(restored.as_uri() + "?mode=ro", uri=True)) as db:
        revision = db.execute('SELECT version_num FROM alembic_version').fetchone()[0]
        projects = db.execute('SELECT COUNT(*) FROM procurement_project').fetchone()[0]
        reports = db.execute('SELECT COUNT(*) FROM procurement_report').fetchone()[0]
        print(f'restored_revision={revision} projects={projects} reports={reports}')


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="operation", required=True)
    load = sub.add_parser("load")
    load.add_argument("url")
    load.add_argument("--requests", type=int, default=100, choices=range(1, 1001), metavar="1–1000")
    load.add_argument("--concurrency", type=int, default=8, choices=range(1, 33), metavar="1–32")
    backup = sub.add_parser("restore-test")
    for name in ("source", "backup", "restored"):
        backup.add_argument(name, type=Path)
    args = parser.parse_args()
    if args.operation == "load":
        latency(args.url, args.requests, args.concurrency)
    else:
        verify_restore(args.source.resolve(), args.backup.resolve(), args.restored.resolve())
