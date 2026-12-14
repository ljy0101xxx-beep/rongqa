"""结构感知分块：文档 → 章 → 条/段，目标 500 字 / 80 重叠，表格独立成块并保留表头。"""

import re
from dataclasses import dataclass

from app.config import Settings
from app.ingest.parse import ParsedDoc

CLAUSE_START_RE = re.compile(
    r"^(第[一二三四五六七八九十百零〇两\d]{1,4}条|"
    r"[一二三四五六七八九十]{1,3}、|"
    r"（[一二三四五六七八九十]{1,3}）|"
    r"\(\d{1,2}\)|"
    r"\d{1,2}[、.]\s)"
)
SENTENCE_BREAKS = "。！？；\n"

DOC_NUMBER_RE = re.compile(r"([\u4e00-\u9fa5]{2,12}[〔\[［]\s*\d{4}\s*[〕\]］]\s*\d{1,4}\s*号)")
EFFECTIVE_RE = re.compile(
    r"自\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*起"
    r"|(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*(?:起)?\s*(?:施行|执行|实施|生效)"
)
AGENCY_RE = re.compile(r"^([\u4e00-\u9fa5]{2,20}(?:局|委员会|办公室|中心|厅|部|政府))$")


@dataclass
class Segment:
    start: int
    end: int
    page: int
    section: str
    is_table: bool


def detect_metadata(text: str) -> dict[str, str]:
    """从正文里兜底识别文号、生效日期、发文机关。"""
    result = {"doc_number": "", "effective_date": "", "issuing_agency": ""}

    match = DOC_NUMBER_RE.search(text)
    if match:
        result["doc_number"] = re.sub(r"\s+", "", match.group(1))

    match = EFFECTIVE_RE.search(text)
    if match:
        parts = [group for group in match.groups() if group]
        if len(parts) >= 3:
            result["effective_date"] = (
                f"{int(parts[0]):04d}-{int(parts[1]):02d}-{int(parts[2]):02d}"
            )

    for line in text.splitlines()[:40]:
        stripped = line.strip()
        if AGENCY_RE.match(stripped):
            result["issuing_agency"] = stripped
            break
    return result


def build_segments(parsed: ParsedDoc) -> tuple[str, list[Segment]]:
    parts: list[str] = []
    segments: list[Segment] = []
    stack: list[tuple[int, str]] = []
    cursor = 0

    for block in parsed.blocks:
        text = block.text.strip()
        if not text:
            continue
        if block.level > 0:
            while stack and stack[-1][0] >= block.level:
                stack.pop()
            stack.append((block.level, text))
        section = " > ".join(title for _, title in stack)
        if parts:
            cursor += 1
        start = cursor
        parts.append(text)
        cursor += len(text)
        segments.append(
            Segment(
                start=start,
                end=cursor,
                page=block.page,
                section=section,
                is_table=block.is_table,
            )
        )
    return "\n".join(parts), segments


def _regions(segments: list[Segment]) -> list[tuple[bool, list[Segment]]]:
    regions: list[tuple[bool, list[Segment]]] = []
    current: list[Segment] = []
    for segment in segments:
        if segment.is_table:
            if current:
                regions.append((False, current))
                current = []
            regions.append((True, [segment]))
        else:
            current.append(segment)
    if current:
        regions.append((False, current))
    return regions


def _boundaries(doc_text: str, segments: list[Segment]) -> list[int]:
    points: set[int] = set()
    for segment in segments:
        points.add(segment.start)
        points.add(segment.end)
        body = doc_text[segment.start : segment.end]
        if CLAUSE_START_RE.match(body.lstrip()):
            points.add(segment.start)
        for match in re.finditer(r"[。！？；]", body):
            points.add(segment.start + match.end())
    return sorted(points)


def _soft_cut(doc_text: str, pos: int, limit: int) -> int:
    floor = max(pos + 1, limit - 120)
    for index in range(limit - 1, floor - 1, -1):
        if doc_text[index] in SENTENCE_BREAKS:
            return index + 1
    return limit


def _chunk_region(
    doc_text: str, segments: list[Segment], settings: Settings
) -> list[tuple[int, int, str]]:
    region_start = segments[0].start
    region_end = segments[-1].end
    points = _boundaries(doc_text, segments)
    pieces: list[tuple[int, int, str]] = []
    pos = region_start
    minimum_growth = max(1, min(settings.min_chunk_chars, settings.chunk_size))

    while pos < region_end:
        limit = min(pos + settings.chunk_size, region_end)
        if limit >= region_end:
            cut = region_end
        else:
            candidates = [
                point for point in points if pos + minimum_growth <= point <= limit
            ]
            cut = candidates[-1] if candidates else _soft_cut(doc_text, pos, limit)
        raw = doc_text[pos:cut]
        text = raw.strip()
        if text:
            lead = len(raw) - len(raw.lstrip())
            pieces.append((pos + lead, cut, text))
        if cut >= region_end:
            break
        pos = max(cut - settings.chunk_overlap, pos + 1)
    return pieces


def _chunk_table(
    doc_text: str, segment: Segment, settings: Settings
) -> list[tuple[int, int, str]]:
    text = doc_text[segment.start : segment.end].strip()
    if not text:
        return []
    if len(text) <= settings.max_table_chars:
        return [(segment.start, segment.end, text)]

    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) <= 1:
        return [(segment.start, segment.end, text)]

    header, rows = lines[0], lines[1:]
    pieces: list[tuple[int, int, str]] = []
    buffer: list[str] = [header]
    size = len(header)
    for row in rows:
        if size + len(row) + 1 > settings.max_table_chars and len(buffer) > 1:
            pieces.append((segment.start, segment.end, "\n".join(buffer)))
            buffer = [header, row]
            size = len(header) + len(row) + 1
        else:
            buffer.append(row)
            size += len(row) + 1
    if len(buffer) > 1:
        pieces.append((segment.start, segment.end, "\n".join(buffer)))
    return pieces


def _locate(segments: list[Segment], position: int) -> Segment | None:
    for segment in segments:
        if segment.start <= position < segment.end:
            return segment
    return segments[-1] if segments else None


def build_chunks(
    parsed: ParsedDoc, doc_id: str, meta: dict[str, str], settings: Settings
) -> list[dict]:
    doc_text, segments = build_segments(parsed)
    if not segments:
        return []

    detected = detect_metadata(doc_text)
    merged = {**detected, **{key: value for key, value in meta.items() if value}}

    chunks: list[dict] = []
    for is_table, group in _regions(segments):
        pieces = (
            _chunk_table(doc_text, group[0], settings)
            if is_table
            else _chunk_region(doc_text, group, settings)
        )
        for start, end, text in pieces:
            segment = _locate(segments, start)
            chunks.append(
                {
                    "chunk_id": f"{doc_id}-{len(chunks):04d}",
                    "doc_id": doc_id,
                    "title": merged.get("title", ""),
                    "doc_number": merged.get("doc_number", ""),
                    "issuing_agency": merged.get("issuing_agency", ""),
                    "effective_date": merged.get("effective_date", ""),
                    "publish_date": merged.get("publish_date", ""),
                    "source_url": merged.get("source_url", ""),
                    "content_hash": merged.get("content_hash", ""),
                    "source_type": parsed.source_type,
                    "section": segment.section if segment else "",
                    "page": segment.page if segment else 0,
                    "char_start": start,
                    "char_end": end,
                    "is_table": is_table,
                    "text": text,
                }
            )
    return chunks
