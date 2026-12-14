"""L3 引用校验：答案中的 [n] 必须存在于本次上下文。"""

import re

CITATION_RE = re.compile(r"\[(\d{1,2})\]")


def verify_citations(answer: str, citation_count: int) -> str | None:
    found = [int(value) for value in CITATION_RE.findall(answer)]
    if not found:
        return "L3: 答案没有任何引用编号"
    invalid = sorted({value for value in found if value < 1 or value > citation_count})
    if invalid:
        return f"L3: 引用编号越界 {invalid}（本次上下文共 {citation_count} 条）"
    return None
