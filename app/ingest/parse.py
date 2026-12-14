"""文档解析：PDF（文本层 + 表格）、HTML（正文抽取 + 标题层级）、纯文本 / Markdown。"""

import html as html_lib
import re
import statistics
from dataclasses import dataclass
from pathlib import Path

import pymupdf
import trafilatura
from lxml import etree, html as lxml_html

SUPPORTED_SUFFIXES = {".pdf", ".html", ".htm", ".txt", ".md", ".markdown"}

CHAPTER_HEADING_RE = re.compile(r"^第[一二三四五六七八九十百零〇两\d]{1,4}[编章节篇]")
ARTICLE_HEADING_RE = re.compile(r"^第[一二三四五六七八九十百零〇两\d]{1,4}条")
ENUM_HEADING_RE = re.compile(r"^[一二三四五六七八九十]{1,3}、")
SENTENCE_END = ("。", "；", "，", "、", ".", ",", "：", ":")


@dataclass
class Block:
    text: str
    level: int = 0          # 0 正文；1-4 标题层级
    page: int = 0           # PDF 从 1 开始，其它来源为 0
    is_table: bool = False


@dataclass
class ParsedDoc:
    blocks: list[Block]
    title: str = ""
    source_type: str = "text"
    page_count: int = 0


def decode_bytes(raw: bytes) -> str:
    for encoding in ("utf-8", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="ignore")


def structure_level(text: str) -> int:
    """按「章 / 条 / 一、」识别结构层级；返回 0 表示不是标题。"""
    stripped = text.strip()
    if not stripped or len(stripped) > 40:
        return 0
    if CHAPTER_HEADING_RE.match(stripped):
        return 1
    if ARTICLE_HEADING_RE.match(stripped):
        return 2
    if ENUM_HEADING_RE.match(stripped):
        return 3
    return 0


def _heading_level(text: str, size: float, body_size: float) -> int:
    """条款结构优先，其次看字号相对正文的比例；返回 0 表示正文。"""
    text = text.strip()
    if not text:
        return 0
    structural = structure_level(text)
    if structural:
        return structural
    if size and body_size and size >= body_size * 1.12 and len(text) <= 40:
        if text.endswith(SENTENCE_END):
            return 0
        ratio = size / body_size
        if ratio >= 1.6:
            return 1
        if ratio >= 1.3:
            return 2
        return 3
    return 0


def _body_size(pairs: list[tuple[float, int]]) -> float:
    values: list[float] = []
    for size, chars in pairs:
        if size > 0:
            values.extend([size] * max(1, chars // 20))
    return statistics.median(values) if values else 0.0


def _table_rows(table) -> list[str]:
    lines: list[str] = []
    try:
        rows = table.extract()
    except Exception:
        return lines
    for row in rows or []:
        cells = [str(cell).strip() for cell in row if cell not in (None, "")]
        if cells:
            lines.append(" | ".join(cells))
    return lines


def _looks_like_title(text: str) -> bool:
    stripped = text.strip()
    if not 2 <= len(stripped) <= 60:
        return False
    if stripped.endswith(SENTENCE_END):
        return False
    if CHAPTER_HEADING_RE.match(stripped) or ARTICLE_HEADING_RE.match(stripped):
        return False
    if re.search(r"[〔\[［]\s*\d{4}\s*[〕\]］]", stripped):
        return False
    return bool(re.search(r"[\u4e00-\u9fff]", stripped))


def parse_pdf(raw: bytes) -> ParsedDoc:
    doc = pymupdf.open(stream=raw, filetype="pdf")
    pending: list[tuple[Block, float]] = []
    tables: list[Block] = []
    size_pairs: list[tuple[float, int]] = []

    for page_index in range(doc.page_count):
        page = doc.load_page(page_index)
        number = page_index + 1

        table_boxes: list[pymupdf.Rect] = []
        try:
            finder = page.find_tables()
            for table in finder.tables:
                table_boxes.append(pymupdf.Rect(table.bbox))
                rows = _table_rows(table)
                if rows:
                    tables.append(Block(text="\n".join(rows), page=number, is_table=True))
        except Exception:
            table_boxes = []

        for raw_block in page.get_text("dict")["blocks"]:
            if raw_block.get("type") != 0:
                continue
            box = pymupdf.Rect(raw_block["bbox"])
            if any(box.intersects(tb) for tb in table_boxes):
                continue
            lines: list[str] = []
            size = 0.0
            for line in raw_block.get("lines", []):
                piece = "".join(span.get("text", "") for span in line.get("spans", []))
                if piece.strip():
                    lines.append(piece.strip())
                for span in line.get("spans", []):
                    size = max(size, float(span.get("size", 0)))
            text = "\n".join(lines).strip()
            if not text:
                continue
            pending.append((Block(text=text, level=0, page=number), size))
            size_pairs.append((size, len(text)))

    body_size = _body_size(size_pairs)
    blocks: list[Block] = []
    for block, size in pending:
        first_line = block.text.splitlines()[0] if block.text else ""
        block.level = _heading_level(first_line, size, body_size)
        blocks.append(block)
    blocks.extend(tables)

    title = ((doc.metadata or {}).get("title") or "").strip()
    if not title:
        title = next((b.text.strip() for b in blocks[:3] if _looks_like_title(b.text)), "")
    return ParsedDoc(
        blocks=blocks, title=title, source_type="pdf", page_count=doc.page_count
    )


def _table_text(element) -> str:
    lines: list[str] = []
    for row in element.iter():
        if not isinstance(row.tag, str):
            continue
        if etree.QName(row).localname.lower() not in ("row", "tr"):
            continue
        cells: list[str] = []
        for cell in row:
            if not isinstance(cell.tag, str):
                continue
            if etree.QName(cell).localname.lower() not in ("cell", "td", "th"):
                continue
            value = " ".join("".join(cell.itertext()).split())
            if value:
                cells.append(value)
        if cells:
            lines.append(" | ".join(cells))
    if lines:
        return "\n".join(lines)
    return " ".join("".join(element.itertext()).split())


def _blocks_from_trafilatura_xml(xml_text: str) -> list[Block]:
    blocks: list[Block] = []
    root = etree.fromstring(xml_text.encode("utf-8"))
    for element in root.iter():
        if not isinstance(element.tag, str):
            continue
        tag = etree.QName(element).localname.lower()
        if tag == "table":
            text = _table_text(element)
            if text:
                blocks.append(Block(text=text, is_table=True))
            continue
        text = " ".join("".join(element.itertext()).split())
        if not text:
            continue
        if tag == "head":
            rend = (element.get("rend") or "h2").lower()
            level = int(rend[1]) if len(rend) > 1 and rend[1].isdigit() else 2
            blocks.append(Block(text=text, level=structure_level(text) or max(1, min(level, 4))))
        elif tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            blocks.append(Block(text=text, level=int(tag[1])))
        elif tag in {"p", "item", "quote", "lb"}:
            level = 2 if ENUM_HEADING_RE.match(text) else 0
            blocks.append(Block(text=text, level=level))
    return blocks


def _blocks_from_html_tree(html_text: str) -> list[Block]:
    try:
        root = lxml_html.fromstring(html_text)
    except Exception:
        plain = re.sub(r"<[^>]+>", " ", html_text)
        return [Block(text=" ".join(plain.split()))] if plain.strip() else []

    for bad in root.xpath("//script|//style|//nav|//header|//footer"):
        bad.drop_tree()

    blocks: list[Block] = []
    for element in root.iter():
        if not isinstance(element.tag, str):
            continue
        tag = element.tag.lower()
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            text = " ".join("".join(element.itertext()).split())
            if text:
                blocks.append(Block(text=text, level=int(tag[1])))
        elif tag in {"p", "li"}:
            text = " ".join("".join(element.itertext()).split())
            if text:
                level = 2 if ENUM_HEADING_RE.match(text) else 0
                blocks.append(Block(text=text, level=level))
        elif tag == "table":
            lines: list[str] = []
            for row in element.xpath(".//tr"):
                cells = [
                    " ".join("".join(cell.itertext()).split())
                    for cell in row.xpath("./td|./th")
                ]
                cells = [cell for cell in cells if cell]
                if cells:
                    lines.append(" | ".join(cells))
            if lines:
                blocks.append(Block(text="\n".join(lines), is_table=True))
    return blocks


def _html_title(html_text: str) -> str:
    match = re.search(r"<title[^>]*>(.*?)</title>", html_text, re.I | re.S)
    if not match:
        return ""
    return re.sub(r"\s+", " ", html_lib.unescape(match.group(1))).strip()


def parse_html(raw: bytes) -> ParsedDoc:
    html_text = decode_bytes(raw)
    # 部分政府公报在正文前提前输出 </html>，lxml 可能在那里截断；统一末尾闭合。
    html_text = re.sub(r"</html\s*>", "", html_text, flags=re.I).rstrip() + "\n</html>"
    extracted = None
    try:
        extracted = trafilatura.extract(
            html_text,
            output_format="xml",
            include_tables=True,
            include_comments=False,
            include_formatting=False,
            favor_recall=True,
        )
    except Exception:
        extracted = None

    blocks = _blocks_from_trafilatura_xml(extracted) if extracted else []
    if not blocks:
        blocks = _blocks_from_html_tree(html_text)
    return ParsedDoc(blocks=blocks, title=_html_title(html_text), source_type="html")


def parse_text(text: str, filename: str = "") -> ParsedDoc:
    blocks: list[Block] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        markdown = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if markdown:
            blocks.append(Block(text=markdown.group(2).strip(), level=min(len(markdown.group(1)), 4)))
            continue
        structural = structure_level(stripped)
        if structural and not stripped.endswith(SENTENCE_END):
            blocks.append(Block(text=stripped, level=structural))
            continue
        blocks.append(Block(text=stripped))

    title = ""
    if blocks and blocks[0].level == 0 and _looks_like_title(blocks[0].text):
        title = blocks[0].text
    if not title:
        title = next((b.text for b in blocks if b.level == 1), "")
    if not title and filename:
        title = Path(filename).stem
    return ParsedDoc(blocks=blocks, title=title, source_type="text")


def _clean(parsed: ParsedDoc) -> ParsedDoc:
    """统一清洗：全半角折叠、页眉页脚 / 页码 / 目录剔除。"""
    from app.ingest.clean import clean_blocks  # 局部导入，避免 clean.py 依赖 Block 形成循环

    parsed.blocks = clean_blocks(parsed.blocks, parsed.page_count)
    return parsed


def parse_document(raw: bytes, filename: str) -> ParsedDoc:
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise ValueError(f"暂不支持的格式：{suffix or '无扩展名'}")
    if suffix == ".pdf":
        parsed = parse_pdf(raw)
    elif suffix in {".html", ".htm"}:
        parsed = parse_html(raw)
    else:
        parsed = parse_text(decode_bytes(raw), filename)
    return _clean(parsed)
