"""清洗：去页眉页脚、页码、目录页、水印，统一全半角与空行。"""

import re

from app.ingest.parse import Block

PAGE_NUMBER_RE = re.compile(r"^[\s\-—–_·|]*\d{1,3}[\s\-—–_·|]*$")
TOC_LINE_RE = re.compile(r"(\.{3,}|…{2,}|·{3,})\s*\d{1,3}\s*$")
WATERMARK_RE = re.compile(r"^(内部资料|仅供参考|下载后请删除|本文档来自.{0,20})$")


def normalize_text(text: str) -> str:
    """折叠全角数字 / 字母 / 百分号，保留中文标点原样（原文可溯源性优先）。"""
    folded = []
    for char in text:
        code = ord(char)
        if (
            0xFF10 <= code <= 0xFF19
            or 0xFF21 <= code <= 0xFF3A
            or 0xFF41 <= code <= 0xFF5A
            or char == "％"
        ):
            folded.append(chr(code - 0xFEE0))
        else:
            folded.append(char)
    text = "".join(folded)
    text = text.replace("\u00a0", " ").replace("\u3000", " ")
    text = re.sub(r"[ \t]+", " ", text)
    # PDF 抽取可能把同一日期拆成“2030 年9 月1 日”；只粘连数字与日期单位。
    text = re.sub(r"(?<=\d)[ \t]+(?=[\d年月日])", "", text)
    text = re.sub(r"(?<=[年月日])[ \t]+(?=\d)", "", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _split_lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip()]


def _repeated_lines(blocks: list[Block], total_pages: int) -> set[str]:
    """同一短文本在 >=60% 页面重复出现，判为页眉页脚。"""
    if total_pages < 3:
        return set()
    seen: dict[str, set[int]] = {}
    for block in blocks:
        if block.is_table or block.page <= 0:
            continue
        for line in _split_lines(block.text):
            if len(line) <= 40:
                seen.setdefault(line, set()).add(block.page)
    threshold = max(2, int(total_pages * 0.6))
    return {line for line, pages in seen.items() if len(pages) >= threshold}


def clean_blocks(blocks: list[Block], total_pages: int = 0) -> list[Block]:
    repeated = _repeated_lines(blocks, total_pages)
    cleaned: list[Block] = []

    for block in blocks:
        text = normalize_text(block.text)
        if not text:
            continue
        lines = _split_lines(text)
        if block.is_table:
            cleaned.append(Block(text=text, level=0, page=block.page, is_table=True))
            continue

        kept: list[str] = []
        toc_lines = 0
        for line in lines:
            if repeated and line in repeated:
                continue
            if PAGE_NUMBER_RE.match(line) or WATERMARK_RE.match(line):
                continue
            if TOC_LINE_RE.search(line):
                toc_lines += 1
                continue
            kept.append(line)

        # 整块判定为目录页：多数行是「标题 …… 页码」
        if lines and toc_lines / len(lines) >= 0.6:
            continue
        if not kept:
            continue
        if kept == ["目录"] or kept == ["目 录"]:
            continue

        cleaned.append(
            Block(text="\n".join(kept), level=block.level, page=block.page, is_table=False)
        )
    return cleaned
