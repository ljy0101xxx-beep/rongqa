"""测试夹具：每个用例用独立临时索引，强制禁用 LLM，避免真实调用与污染 data/。"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DOC_URL = "https://cds.sczwfw.gov.cn/art/test/policy-001.html"

DOC_TEXT = """成都市高校毕业生创业补贴实施细则
（成人社发〔2026〕9号）

一、补贴标准
高校毕业生在本市创办企业，连续正常经营满36个月、吸纳就业3人及以上的，可申请创业补贴20000元。
二、申报材料
申请人应提交营业执照、劳动合同和社会保险缴费记录。本细则自2026年10月1日起施行。
"""


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("INDEX_FILE", str(tmp_path / "index" / "chunks.json"))
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("TRACE_FILE", str(tmp_path / "logs" / "trace.jsonl"))
    monkeypatch.setenv("LLM_API_KEY", "")

    from app.api import routes
    from app.config import get_settings

    get_settings.cache_clear()
    routes._store = None
    routes._service = None

    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as test_client:
        yield test_client

    routes._store = None
    routes._service = None
    get_settings.cache_clear()


@pytest.fixture()
def uploaded(client):
    response = client.post(
        "/upload",
        files={"file": ("policy.txt", DOC_TEXT.encode("utf-8"), "text/plain")},
        data={"source_url": DOC_URL},
    )
    assert response.status_code == 201, response.text
    return response.json()
