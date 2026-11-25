import json
import os
from pathlib import Path

import pytest
from sqlalchemy import text

from app.modules.compliance import retrieval
from app.modules.evaluation.matcher import ModelConfiguration
from evaluation.rag_eval import evaluation_database, make_snapshot, score


def corpus_snapshot():
    path = Path(__file__).resolve().parents[1] / "evaluation" / "rag_cases.json"
    return make_snapshot(json.loads(path.read_text(encoding="utf8")))


def test_lexical_baseline_preserves_unknown():
    snapshot, labels = corpus_snapshot()
    report = score(retrieval.calculate_review(None, snapshot), labels)
    assert report["queries"] == 15
    assert report["recall_at_3"] == report["mrr_at_3"] == 0.5714
    assert report["no_answer_with_hits"] == report["automatic_definitive_findings"] == 0


def test_pgvector_ranking_and_hybrid_use_real_database(monkeypatch):
    url = os.getenv("SMARTPROCURE_RAG_EVAL_DATABASE_URL")
    if not url:
        pytest.skip("需要独立 PostgreSQL/pgvector 测试库")
    snapshot, labels = corpus_snapshot()
    profile = ModelConfiguration("test-embedding", "http://embedding.invalid", "synthetic")
    snapshot["embedding"] = profile.profile()
    monkeypatch.setattr(retrieval, "embedding_configuration", lambda: profile)
    groups = (
        ("预付款比例", "预付款", "先付"),
        ("交付时限", "交付", "送达"),
        ("保修期限", "保修", "质保"),
    )

    class SyntheticEmbeddings:
        def __init__(self, **kwargs):
            assert kwargs["dimensions"] == retrieval.EMBEDDING_DIMENSIONS

        def embed_documents(self, texts):
            vectors = []
            for text in texts:
                vector = [0.0] * retrieval.EMBEDDING_DIMENSIONS
                position = next((i for i, words in enumerate(groups) if any(word in text for word in words)), len(groups))
                vector[position] = 1.0
                vectors.append(vector)
            return vectors

    monkeypatch.setattr(retrieval, "OpenAIEmbeddings", SyntheticEmbeddings)
    with evaluation_database(url, snapshot) as engine:
        with engine.connect() as connection:
            assert connection.execute(text("SELECT current_schema()")).scalar_one().startswith("rag_eval_")
            assert connection.execute(text("SELECT to_regclass(current_schema() || '.policy_clause')")).scalar_one()
        for expected_mode in ("VECTOR", "HYBRID"):
            result = retrieval.calculate_review(engine, snapshot, vector_only=expected_mode == "VECTOR")
            assert result["retrieval_mode"] == expected_mode
            report = score(result, labels)
            assert report["recall_at_3"] == report["mrr_at_3"] == 1
            assert report["no_answer_with_hits"] == report["automatic_definitive_findings"] == 0
        monkeypatch.setattr(retrieval, "embedding_configuration", lambda: None)
        fallback = retrieval.calculate_review(engine, snapshot)
        assert fallback["retrieval_mode"] == "LEXICAL_FALLBACK"
        assert score(fallback, labels)["recall_at_3"] == 0.5714
