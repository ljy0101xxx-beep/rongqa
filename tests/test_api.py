"""API 冒烟测试：健康检查、上传与去重、三种检索模式、拒答、SSE 事件顺序。"""

import json

import pytest

from app.answer.prompt import REFUSAL_TEXT
from tests.conftest import DOC_TEXT, DOC_URL

ANSWERABLE = "高校毕业生在成都创办企业，连续正常经营多久、吸纳几人可以申请创业补贴？补贴多少元？"
UNANSWERABLE = "成都地铁18号线首班车几点发车？"


def test_health_reports_empty_index(client):
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["documents"] == 0
    assert body["chunks"] == 0
    assert set(body["modes"]) == {"vector", "hybrid", "hybrid_rerank"}
    assert set(body["supported_formats"]) >= {".pdf", ".html", ".txt", ".md"}


def test_upload_returns_chunks_and_detected_metadata(client, uploaded):
    assert uploaded["chunks"] >= 1
    assert uploaded["source_url"] == DOC_URL
    assert uploaded["doc_number"] == "成人社发〔2026〕9号"
    assert uploaded["effective_date"] == "2026-10-01"

    health = client.get("/health").json()
    assert health["documents"] == 1
    assert health["chunks"] == uploaded["chunks"]


def test_duplicate_upload_returns_409(client, uploaded):
    response = client.post(
        "/upload",
        files={"file": ("policy-copy.txt", DOC_TEXT.encode("utf-8"), "text/plain")},
    )
    assert response.status_code == 409
    assert "正文内容重复" in response.json()["detail"]
    assert client.get("/health").json()["documents"] == 1


def test_unsupported_extension_returns_415(client):
    response = client.post(
        "/upload",
        files={"file": ("policy.docx", b"binary", "application/octet-stream")},
    )
    assert response.status_code == 415


def test_empty_file_returns_400(client):
    response = client.post(
        "/upload", files={"file": ("empty.txt", b"   ", "text/plain")}
    )
    assert response.status_code == 400


def test_batch_upload_reports_per_file_result(client):
    response = client.post(
        "/upload/batch",
        files=[
            ("files", ("a.txt", DOC_TEXT.encode("utf-8"), "text/plain")),
            ("files", ("b.docx", b"binary", "application/octet-stream")),
        ],
    )
    assert response.status_code == 200
    body = response.json()
    assert len(body["succeeded"]) == 1
    assert len(body["failed"]) == 1
    assert body["failed"][0]["filename"] == "b.docx"


@pytest.mark.parametrize("mode", ["vector", "hybrid", "hybrid_rerank"])
def test_all_modes_answer_with_citations(client, uploaded, mode):
    response = client.post(
        "/query", json={"question": ANSWERABLE, "mode": mode, "top_k": 5}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["refused"] is False, body["refuse_reason"]
    assert 1 <= len(body["citations"]) <= 5

    citation = body["citations"][0]
    assert citation["source_url"] == DOC_URL
    assert citation["doc_number"] == "成人社发〔2026〕9号"
    assert citation["char_end"] > citation["char_start"]
    assert citation["text"].strip()

    # L3：答案里的 [n] 必须落在本次 citations 范围内
    assert "[1]" in body["answer"]


def test_unrelated_question_is_refused(client, uploaded):
    response = client.post(
        "/query", json={"question": UNANSWERABLE, "mode": "hybrid_rerank", "top_k": 5}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["refused"] is True
    assert body["refuse_reason"].startswith("L")
    assert body["citations"] == []
    assert body["answer"] == REFUSAL_TEXT


def test_invalid_mode_is_rejected(client):
    response = client.post(
        "/query", json={"question": ANSWERABLE, "mode": "semantic", "top_k": 5}
    )
    assert response.status_code == 422


def _read_sse(response) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    event = ""
    for line in response.iter_lines():
        if line.startswith("event: "):
            event = line[len("event: ") :]
        elif line.startswith("data: ") and event:
            events.append((event, json.loads(line[len("data: ") :])))
            event = ""
    return events


def test_stream_event_order(client, uploaded):
    with client.stream(
        "POST",
        "/query",
        json={"question": ANSWERABLE, "mode": "hybrid_rerank", "top_k": 5, "stream": True},
    ) as response:
        assert response.status_code == 200
        events = _read_sse(response)

    names = [name for name, _ in events]
    assert names[-1] == "done"
    assert names.count("citations") == 1
    assert "token" in names
    assert names.index("citations") < names.index("done")
    assert all(name in {"token", "citations", "done"} for name in names)

    assert events[-1][1]["refused"] is False
    assert events[-1][1]["citations"]
    answer = "".join(payload["text"] for name, payload in events if name == "token")
    assert "[1]" in answer


def test_stream_refusal_has_no_token_events(client, uploaded):
    with client.stream(
        "POST",
        "/query",
        json={"question": UNANSWERABLE, "mode": "hybrid_rerank", "top_k": 5, "stream": True},
    ) as response:
        events = _read_sse(response)

    names = [name for name, _ in events]
    assert names == ["refusal", "done"]
    assert events[0][1]["answer"] == REFUSAL_TEXT
    assert events[-1][1]["refused"] is True
