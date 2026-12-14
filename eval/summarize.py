"""汇总 eval/run_eval.py 的 CSV：A/B/C 消融表 + dev 集阈值标定。

用法：
  .\\.venv\\Scripts\\python.exe eval\\summarize.py                       # 汇总最新一份 CSV
  .\\.venv\\Scripts\\python.exe eval\\summarize.py results/dev-xxx.csv
  .\\.venv\\Scripts\\python.exe eval\\summarize.py --calibrate dev        # 在 dev 集上扫 τ / τ′ / 覆盖率
"""

from __future__ import annotations

import argparse
import csv
from itertools import product
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
RESULT_DIR = EVAL_DIR / "results"


def read_rows(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def latest_csv() -> Path:
    files = sorted(RESULT_DIR.glob("*.csv"), key=lambda item: item.stat().st_mtime)
    if not files:
        raise SystemExit(f"{RESULT_DIR} 下没有 CSV，先跑 eval/run_eval.py")
    return files[-1]


def as_float(value: str) -> float | None:
    return None if value in ("", None) else float(value)


def ratio(numerator: int, denominator: int) -> float:
    return numerator / denominator if denominator else 0.0


def summarize(rows: list[dict], modes: list[str]) -> str:
    header = (
        "| 模式 | 有答案题 | Recall@K | MRR@K | 证据命中率 | 误拒率 "
        "| 无答案题 | 正确拒答率 | 拒答精确率 | 拒答 F1 | 平均检索耗时 |"
    )
    lines = [
        header,
        "|" + "---|" * 10,
    ]
    for mode in modes:
        subset = [row for row in rows if row["mode"] == mode]
        if not subset:
            continue
        answerable = [row for row in subset if row["answerable"] == "Y"]
        unanswerable = [row for row in subset if row["answerable"] == "N"]

        recalls = [as_float(row["recall_at_k"]) for row in answerable]
        mrrs = [as_float(row["mrr_at_k"]) for row in answerable]
        recalls = [value for value in recalls if value is not None]
        mrrs = [value for value in mrrs if value is not None]
        evidence = [
            as_float(row["evidence_hit"])
            for row in answerable
            if row["evidence_hit"] != ""
        ]

        false_refusals = sum(1 for row in answerable if row["refused"] == "Y")
        correct_refusals = sum(1 for row in unanswerable if row["refused"] == "Y")
        total_refusals = sum(1 for row in subset if row["refused"] == "Y")
        precision = ratio(correct_refusals, total_refusals)
        recall = ratio(correct_refusals, len(unanswerable))
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        latency = sum(
            int(row["retrieve_ms"]) + int(row["rerank_ms"]) for row in subset
        ) / len(subset)

        lines.append(
            f"| {mode} | {len(answerable)} | {sum(recalls) / len(recalls):.3f} "
            f"| {sum(mrrs) / len(mrrs):.3f} "
            f"| {(sum(evidence) / len(evidence) if evidence else 0):.1%} "
            f"| {ratio(false_refusals, len(answerable)):.1%} "
            f"| {len(unanswerable)} | {recall:.1%} | {precision:.1%} | {f1:.3f} "
            f"| {latency:.1f}ms |"
        )
    return "\n".join(lines)


def confusion(
    subset: list[dict], tau: float, tau_avg: float, coverage: float
) -> tuple[float, float, float, int, int, int]:
    """按给定阈值重放三层拒答，返回 (F1, 精确率, 召回率, 误拒数, 正确拒答数, 拒答总数)。"""
    correct = false_refusal = total = 0
    for row in subset:
        refused = (
            float(row["top1_evidence"]) < tau
            or float(row["top5_avg_evidence"]) < tau_avg
            or float(row["best_coverage"]) < coverage
        )
        total += refused
        if refused and row["answerable"] == "N":
            correct += 1
        if refused and row["answerable"] == "Y":
            false_refusal += 1
    unanswerable = sum(1 for row in subset if row["answerable"] == "N")
    precision = ratio(correct, total)
    recall = ratio(correct, unanswerable)
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return f1, precision, recall, false_refusal, correct, total


def calibrate(rows: list[dict], mode: str, split: str) -> str:
    subset = [row for row in rows if row["mode"] == mode and row["split"] == split]
    if not subset:
        raise SystemExit(f"没有 mode={mode} split={split} 的评测行")

    taus = [round(0.10 + 0.025 * index, 3) for index in range(21)]
    tauts = [round(0.05 + 0.025 * index, 3) for index in range(15)]
    coverages = [round(0.10 + 0.05 * index, 2) for index in range(9)]

    def evaluate(tau: float, tau_avg: float, coverage: float) -> tuple[float, ...]:
        return confusion(subset, tau, tau_avg, coverage)

    scored = []
    for tau, tau_avg, coverage in product(taus, tauts, coverages):
        scored.append((evaluate(tau, tau_avg, coverage), (tau, tau_avg, coverage)))
    scored.sort(key=lambda item: (item[0][0], -item[0][3]), reverse=True)

    def render(title: str, entry) -> str:
        (f1, precision, recall, false_refusal, correct, total), (tau, tau_avg, coverage) = entry
        return (
            f"- {title}：τ={tau:.3f}，τ′={tau_avg:.3f}，覆盖率下限={coverage:.2f} "
            f"→ F1={f1:.3f}，精确率={precision:.1%}，召回率={recall:.1%}，"
            f"误拒={false_refusal}，正确拒答={correct}/{total}"
        )

    best = scored[0]
    no_false = next(
        (entry for entry in scored if entry[0][3] == 0), None
    )
    high_recall = max(scored, key=lambda entry: (entry[0][2], -entry[0][3]))

    lines = [
        f"### 阈值标定（mode={mode}，split={split}，{len(subset)} 题）",
        "",
        render("F1 最优", best),
    ]
    if no_false:
        lines.append(render("误拒为 0 时最优", no_false))
    if high_recall[1] != best[1]:
        lines.append(render("拒答召回最高", high_recall))
    lines += [
        "",
        "本次评测运行阈值下的混淆情况：",
        "",
    ]
    for row in subset:
        if row["answerable"] == "N" and row["refused"] == "N":
            lines.append(
                f"- 漏拒 {row['id']}「{row['question']}」："
                f"Top1={row['top1_evidence']}，Top5 均分={row['top5_avg_evidence']}，"
                f"覆盖={row['best_coverage']}，Top1 命中 {row['top1_doc']}"
            )
    for row in subset:
        if row["answerable"] == "Y" and row["refused"] == "Y":
            lines.append(
                f"- 误拒 {row['id']}「{row['question']}」：{row['refuse_reason']}"
            )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="蓉答评测汇总与阈值标定")
    parser.add_argument("csv", nargs="?", default="")
    parser.add_argument("--calibrate", default="", choices=["", "dev", "test", "all"])
    parser.add_argument("--mode", default="hybrid_rerank", help="标定所用的检索模式")
    parser.add_argument("--tau", type=float, default=None, help="用指定阈值重放拒答判定")
    parser.add_argument("--tau-avg", type=float, default=None)
    parser.add_argument("--coverage", type=float, default=None)
    parser.add_argument("--split", default="dev", choices=["dev", "test", "all"])
    args = parser.parse_args()

    path = Path(args.csv) if args.csv else latest_csv()
    rows = read_rows(path)
    modes = list(dict.fromkeys(row["mode"] for row in rows))

    report = [f"## 评测汇总（{path.name}，{len(rows)} 行）", "", summarize(rows, modes)]

    by_split = {}
    for row in rows:
        by_split.setdefault(row["split"], 0)
        by_split[row["split"]] += 1
    report += ["", "覆盖：" + "，".join(f"{key} {value} 行" for key, value in by_split.items())]

    generated = [
        row for row in rows if row.get("answer_mode", "retrieval_only") != "retrieval_only"
    ]
    if generated:
        facts = [
            int(row["answer_fact_hit"])
            for row in generated
            if row.get("answer_fact_hit", "") != ""
        ]
        generate_times = [
            int(row["generate_ms"]) for row in generated if int(row["generate_ms"]) > 0
        ]
        errors = [row for row in generated if row.get("generation_error")]
        layers = {}
        for row in generated:
            if row["refused"] == "Y":
                layer = row["refuse_layer"] or "未知"
                layers[layer] = layers.get(layer, 0) + 1
        details = [
            f"- 真实生成：{len(generated)} 行，答案事实命中率 "
            f"{(sum(facts) / len(facts) if facts else 0):.1%}，"
            f"平均生成耗时 {(sum(generate_times) / len(generate_times) if generate_times else 0):.0f} ms，"
            f"生成失败 {len(errors)} 行",
            "- 拒答分层："
            + ("，".join(f"{key} {value} 题" for key, value in layers.items()) or "无"),
        ]
        report += ["", "\n".join(details)]

    if args.calibrate:
        report += ["", calibrate(rows, args.mode, args.calibrate)]

    if args.tau is not None:
        tau = args.tau
        tau_avg = args.tau_avg if args.tau_avg is not None else tau
        coverage = args.coverage if args.coverage is not None else 0.0
        lines = [
            f"### 指定阈值校验（split={args.split}，τ={tau:.3f}，τ′={tau_avg:.3f}，覆盖率下限={coverage:.2f}）",
            "",
        ]
        for mode in modes:
            subset = [
                row
                for row in rows
                if row["mode"] == mode
                and (args.split == "all" or row["split"] == args.split)
            ]
            if not subset:
                continue
            f1, precision, recall, false_refusal, correct, total = confusion(
                subset, tau, tau_avg, coverage
            )
            lines.append(
                f"- {mode}：F1={f1:.3f}，精确率={precision:.1%}，召回率={recall:.1%}，"
                f"误拒={false_refusal}，正确拒答={correct}/{total}"
            )
        report += ["", "\n".join(lines)]

    text = "\n".join(report)
    print(text)
    out_path = path.with_name(f"summary-{path.stem}.md")
    out_path.write_text(text + "\n", encoding="utf-8")
    print(f"\n已写入 {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
