"""单元回归：清洗、HTML 解析、引用校验、元数据识别 —— 覆盖本项目修过的真实问题。"""

from app.answer.verify import verify_citations
from app.config import Settings
from app.ingest.chunk import build_chunks
from app.ingest.clean import normalize_text
from app.ingest.parse import parse_document, parse_html


def test_normalize_date_linebreak():
    # T30 的 PDF 断行：2030 年9 月1 日 → 2030年9月1日
    assert normalize_text("有效期延长至2030 年9 月1 日") == "有效期延长至2030年9月1日"


def test_normalize_keeps_other_spaces():
    assert normalize_text("缴费 满 3 个月") == "缴费 满 3 个月"


def test_normalize_fullwidth_percent_and_digits():
    assert normalize_text("按80％的比例救助") == "按80%的比例救助"


def test_html_premature_close_keeps_body_text():
    # 国务院公报 G18 在正文前多一个 </html>，曾导致容器内只抽到导航
    raw = (
        "<html><head><title>测试公报</title></head><body><p>导航首页</p></html>"
        "<div><p>国务院决定对《住房公积金管理条例》作如下修改：</p>"
        "<p>职工和单位住房公积金的缴存比例均不得低于5%。</p></div></body></html>"
    ).encode("utf-8")
    parsed = parse_html(raw)
    text = "\n".join(block.text for block in parsed.blocks)
    assert "国务院决定对《住房公积金管理条例》作如下修改" in text
    assert "缴存比例均不得低于5%" in text


def test_verify_citations_accepts_valid_index():
    assert verify_citations("答案见 [1][2]。", 2) is None


def test_verify_citations_rejects_out_of_range():
    reason = verify_citations("答案见 [3]。", 2)
    assert reason and "越界" in reason


def test_verify_citations_rejects_missing_citation():
    reason = verify_citations("答案没有引用编号。", 2)
    assert reason and "没有任何引用编号" in reason


def test_build_chunks_detects_doc_number_and_effective_date():
    raw = (
        "成都市某实施细则\n（成人社发〔2026〕9号）\n\n"
        "一、申请条件\n申请人应连续经营满36个月。\n"
        "本细则自2026年10月1日起施行。\n"
    ).encode("utf-8")
    parsed = parse_document(raw, "policy.txt")
    chunks = build_chunks(parsed, "doc-test", {"title": "成都市某实施细则"}, Settings())
    assert chunks
    assert chunks[0]["doc_number"] == "成人社发〔2026〕9号"
    assert chunks[0]["effective_date"] == "2026-10-01"
    assert all(chunk["chunk_id"].startswith("doc-test-") for chunk in chunks)
    assert all(chunk["char_end"] > chunk["char_start"] for chunk in chunks)
