"""Evaluate production retrieval using only the bundled synthetic contract excerpts."""

import argparse
from datetime import date
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
from time import perf_counter
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.infra.database import make_engine
from app.modules.compliance import retrieval
from app.modules.compliance.models import PolicyClause, PolicyVersion
from app.modules.procurement.models import Project


def identifier(key):
    return str(uuid5(NAMESPACE_URL, "smartprocure-rag-eval:" + key))


def make_snapshot(corpus):
    clauses = [{"id": identifier(row["key"]), "title": row["title"], "text": row["text"]} for row in corpus["clauses"]]
    candidates = []
    labels = {}
    for contract in corpus["contracts"]:
        version_id = identifier(contract["key"])
        candidates.append({
            "quotation_version_id": version_id,
            "evidence": [{**row, "id": identifier(row["key"])} for row in contract["excerpts"]],
        })
        labels[version_id] = {
            identifier(clause["key"]): {identifier(key) for key in contract["relevant"].get(clause["key"], [])}
            for clause in corpus["clauses"]
        }
    return {"clauses": clauses, "candidates": candidates, "model": None, "embedding": None}, labels


def score(result, labels):
    recall, reciprocal = [], []
    correct = returned = negatives = false_hits = definitive = 0
    for candidate in result["candidates"]:
        for finding in candidate["findings"]:
            relevant = labels[candidate["quotation_version_id"]][finding["clause_id"]]
            retrieved = finding["candidate_evidence_ids"]
            hits = set(retrieved) & relevant
            correct += len(hits)
            returned += len(retrieved)
            definitive += finding["status"] != "UNKNOWN"
            if relevant:
                recall.append(len(hits) / len(relevant))
                reciprocal.append(next((1 / rank for rank, item in enumerate(retrieved, 1) if item in relevant), 0))
            else:
                negatives += 1
                false_hits += bool(retrieved)
    return {
        "queries": len(recall) + negatives, "positive_queries": len(recall), "no_answer_queries": negatives,
        "recall_at_3": round(sum(recall) / len(recall), 4),
        "mrr_at_3": round(sum(reciprocal) / len(reciprocal), 4),
        "retrieved_evidence_precision": round(correct / returned, 4) if returned else None,
        "no_answer_with_hits": false_hits, "automatic_definitive_findings": definitive,
    }


@contextmanager
def evaluation_database(url, snapshot):
    from alembic import command
    from alembic.config import Config
    from psycopg import connect
    from psycopg.sql import Identifier, SQL

    parsed = make_url(url)
    if parsed.get_backend_name() != "postgresql":
        raise ValueError("向量评测需要 PostgreSQL")
    schema = "rag_eval_" + uuid4().hex
    dsn = parsed.set(drivername="postgresql").render_as_string(hide_password=False)
    with connect(dsn, autocommit=True) as connection:
        # Isolate synthetic rows and migrations from the business schema.
        if connection.execute("SELECT 1 FROM pg_extension WHERE extname = 'vector'").fetchone() is None:
            raise ValueError("请在测试库预先安装 pgvector 扩展")
        connection.execute(SQL("CREATE SCHEMA {}").format(Identifier(schema)))
        engine = make_engine(parsed.update_query_dict({"options": f"-c search_path={schema},public"}))
        try:
            config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
            with engine.begin() as migration_connection:
                config.attributes["connection"] = migration_connection
                config.attributes["version_table_schema"] = schema
                command.upgrade(config, "head")
            with Session(engine) as session:
                project = Project(name="RAG 合成标注集", category="离线评测")
                session.add(project)
                session.flush()
                policy = PolicyVersion(project_id=project.id, code="RAG-EVAL", title="合成制度",
                                       version=1, source="合成标注", created_by="evaluation", effective_from=date(2026, 1, 1))
                policy.clauses = [
                    PolicyClause(id=UUID(row["id"]), position=position, number=str(position), title=row["title"], text=row["text"])
                    for position, row in enumerate(snapshot["clauses"], 1)
                ]
                session.add(policy)
                session.commit()
            yield engine
        finally:
            engine.dispose()
            # The name is generated here and outside the business schema.
            connection.execute(SQL("DROP SCHEMA {} CASCADE").format(Identifier(schema)))


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--embedding", action="store_true", help="用真实嵌入服务测试向量和混合检索")
    args = parser.parse_args()
    raw = Path(__file__).with_name("rag_cases.json").read_bytes()
    corpus = json.loads(raw)
    snapshot, labels = make_snapshot(corpus)
    comparisons = {}

    def calculate(name, engine, *, vector_only=False):
        start = perf_counter()
        outcome = retrieval.calculate_review(engine, snapshot, vector_only=vector_only)
        if outcome["retrieval_mode"] != name:
            raise RuntimeError(f"请求 {name} 模式，实际为 {outcome['retrieval_mode']}")
        comparisons[name] = {**score(outcome, labels), "elapsed_ms": round((perf_counter() - start) * 1000, 2)}

    calculate("LEXICAL", None)
    if args.embedding:
        from app.core.config import load_project_environment
        load_project_environment()
        service = retrieval.embedding_configuration()
        url = os.getenv("SMARTPROCURE_RAG_EVAL_DATABASE_URL")
        if not url or not service:
            parser.error("需要 SMARTPROCURE_RAG_EVAL_DATABASE_URL 和 SMARTPROCURE_RAG_EMBED_*")
        snapshot["embedding"] = service.profile()
        with evaluation_database(url, snapshot) as engine:
            calculate("VECTOR", engine, vector_only=True)
            calculate("HYBRID", engine)
    print(json.dumps({
        "dataset": corpus["version"], "dataset_sha256": sha256(raw).hexdigest(),
        "comparisons": comparisons,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    run()
