"""对真实生成结果做引用级数字审计。

必须在生成时相同的语料与索引上重放检索，不能用生产索引核对评测答案。
只检查「答案里的数字是否能由其标注的引用片段支持」，不替代人工事实审校。
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import sys
import unicodedata
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
ROOT = EVAL_DIR.parent
sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402
from app.retrieve.service import RetrievalService  # noqa: E402
from eval.run_eval import build_corpus  # noqa: E402

CITATION_RE = re.compile(r"\[(\d{1,2})\]")
NUMBER_RE = re.compile(r"(?<![A-Za-z0-9])(\d+(?:\.\d+)?)(%?)")
NUMBER_UNIT_RE = re.compile(r"^(?:\d+(?:\.\d+)?)(?:年|月|日|元|岁|天|次|个|倍|平方米|㎡|人|家|项)")


def normalize(text: str) -> str:
    """统一全半角并去空白，吸收 PDF 数字断行（如 2030 年9 月1 日）。"""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


def numeric_claims(text: str) -> list[str]:
    claims = []
    for match in NUMBER_RE.finditer(text):
        value, percent = match.group(1), match.group(2)
        suffix = text[match.end():]
        if (
            percent
            or "." in value
            or int(float(value)) >= 10
            or NUMBER_UNIT_RE.match(value + suffix)
        ):
            claims.append(value + percent)
    return claims


def contains_claim(evidence: str, claim: str) -> bool:
    value = claim.rstrip("%")
    pattern = rf"(?<!\d){re.escape(value)}{'%' if claim.endswith('%') else ''}(?!\d)"
    return re.search(pattern, evidence) is not None


def split_segments(answer: str) -> list[str]:
    parts = [part.strip() for part in re.split(r"(?<=[。；！？\n])", answer) if part.strip()]
    segments = []
    for part in parts:
        # “……500元。[1][2]”的引用在句号后，仍属于前一句，不能判成未标注。
        if segments and re.fullmatch(r"(?:\[\d{1,2}\]|[\s。；，,])+", part):
            segments[-1] += part
        else:
            segments.append(part)
    return segments


def audit_answer(answer: str, evidence: list[str]) -> dict:
    normalized = [normalize(item) for item in evidence]
    citation_errors = []
    misattributed = []
    unsupported = []
    uncited = []
    total_claims = 0

    for segment in split_segments(answer):
        citations = sorted({int(value) for value in CITATION_RE.findall(segment)})
        for value in citations:
            if value < 1 or value > len(evidence):
                citation_errors.append(value)
        claims = numeric_claims(CITATION_RE.sub("", segment))
        total_claims += len(claims)
        for claim in claims:
            if citations:
                cited_text = "".join(
                    normalized[value - 1] for value in citations if 1 <= value <= len(evidence)
                )
                if contains_claim(cited_text, claim):
                    continue
                elsewhere = [
                    index + 1 for index, text in enumerate(normalized)
                    if contains_claim(text, claim)
                ]
                item = {"claim": claim, "citations": citations, "segment": segment}
                if elsewhere:
                    misattributed.append({**item, "actual_citations": elsewhere})
                else:
                    unsupported.append(item)
            else:
                elsewhere = [
                    index + 1 for index, text in enumerate(normalized)
                    if contains_claim(text, claim)
                ]
                uncited.append({
                    "claim": claim, "segment": segment,
                    "actual_citations": elsewhere, "supported": bool(elsewhere),
                })

    return {
        "citation_errors": sorted(set(citation_errors)),
        "misattributed": misattributed,
        "unsupported": unsupported,
        "uncited": uncited,
        "numeric_claims": total_claims,
        "status": "fail" if citation_errors or misattributed or unsupported else "pass",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="引用级数字审计")
    parser.add_argument("csv", type=Path, help="run_eval.py --generate 生成的 CSV")
    parser.add_argument("--corpus-dir", type=Path, default=EVAL_DIR / "official/raw")
    parser.add_argument("--manifest", type=Path, default=EVAL_DIR / "official/manifest.json")
    parser.add_argument("--mode", default="hybrid_rerank")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--out", type=Path, default=EVAL_DIR / "official/answer_audit_report.json")
    parser.add_argument("--review-out", type=Path, default=None, help="可选：人工复核材料")
    args = parser.parse_args()

    with args.csv.open(encoding="utf-8-sig", newline="") as handle:
        rows = [row for row in csv.DictReader(handle) if row["mode"] == args.mode]
    settings = Settings()
    store, name_by_doc, workdir = build_corpus(settings, args.corpus_dir, args.manifest)
    service = RetrievalService(store, settings)
    review_lines = []

    try:
        for row in rows:
            if row["refused"] == "Y" or not row["answer"].strip():
                continue
            hits, _ = service.search(row["question"], args.mode, args.top_k)
            evidence = [
                "\n".join([
                    hit.chunk.get("title", ""), hit.chunk.get("doc_number", ""),
                    hit.chunk.get("effective_date", ""), hit.chunk.get("publish_date", ""),
                    hit.chunk.get("issuing_agency", ""), hit.chunk["text"],
                ])
                for hit in hits[:args.top_k]
            ]
            result = audit_answer(row["answer"], evidence)
            result.update({
                "id": row["id"], "split": row["split"], "question": row["question"],
                "answer": row["answer"],
                "documents": [name_by_doc.get(hit.chunk["doc_id"], "") for hit in hits[:args.top_k]],
            })
            row["_audit"] = result
            if args.review_out:
                review_lines.extend([
                    f"===== {row['id']} [{row['split']}] {row['question']}",
                    f"答案：{row['answer']}",
                    f"机审：{result['status']}；数字 {result['numeric_claims']} 个；"
                    f"错位 {len(result['misattributed'])}；无依据 {len(result['unsupported'])}；"
                    f"未标注 {len(result['uncited'])}",
                ])
                for index, hit in enumerate(hits[:args.top_k], 1):
                    review_lines.append(
                        f"[{index}] {name_by_doc.get(hit.chunk['doc_id'], '')} / "
                        f"{hit.chunk.get('section', '')}\n{hit.chunk['text']}"
                    )
                review_lines.append("")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    audited = [row["_audit"] for row in rows if "_audit" in row]
    summary = {
        "source_csv": str(args.csv),
        "mode": args.mode,
        "top_k": args.top_k,
        "answered": len(audited),
        "passed": sum(item["status"] == "pass" for item in audited),
        "citation_errors": sum(len(item["citation_errors"]) for item in audited),
        "misattributed_claims": sum(len(item["misattributed"]) for item in audited),
        "unsupported_claims": sum(len(item["unsupported"]) for item in audited),
        "uncited_claims": sum(len(item["uncited"]) for item in audited),
        "numeric_claims": sum(item["numeric_claims"] for item in audited),
        "note": "机器只核对数字与引用片段；语义、条件和结论仍需人工逐题复核",
    }
    report = {"summary": summary, "answers": audited}
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.review_out:
        args.review_out.write_text("\n".join(review_lines), encoding="utf-8")

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    for item in audited:
        if item["status"] == "fail" or item["uncited"]:
            print(
                f"{item['id']} {item['status']} 错位={len(item['misattributed'])} "
                f"无依据={len(item['unsupported'])} 未标注={len(item['uncited'])}"
            )
            for key in ("misattributed", "unsupported", "uncited"):
                for issue in item[key]:
                    print(f"  {key}: {issue['claim']} :: {issue['segment'][:100]}")
    print(f"报告：{args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
