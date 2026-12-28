"""Provider-independent, dependency-free multi-format document parser.

Supports safe, bounded parsing of:
  - Plain text (``.txt``) and Markdown (``.md``, ``.markdown``)
  - CSV (``.csv`` — both strict SPO triple bundles and general tabular sheets)
  - JSON (``.json`` — both structured KB bundles and arbitrary policy/record objects)
  - DOCX (``.docx`` — ZIP+XML with ZIP-bomb & DTD/XXE guards)
  - Excel XLSX (``.xlsx`` — ZIP+XML with sheet, row, and ZIP-bomb guards)
  - PDF (``.pdf`` — text-stream & bounded FlateDecode extraction with /Encrypt &
    scanned-PDF rejection)

Security invariants:
  - Zero external binaries or dynamic code evaluation.
  - Strict ZIP entry count, uncompressed byte limits, and compression-ratio bounds.
  - Rejects XML DTD/ENTITY declarations before parsing.
  - Rejects encrypted PDFs and scanned/image-only PDFs with clear errors.
"""

from __future__ import annotations

import base64
import csv
import io
import json
import re
import xml.etree.ElementTree as ET
import zipfile
import zlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Final, Literal

from nexa_ai.core.exceptions import ValidationError
from nexa_ai.knowledge.acquisition import MAX_DOCUMENT_BYTES
from nexa_ai.knowledge.contracts import _require_valid_utf8

SupportedUploadFormat = Literal[
    "plain_text",
    "markdown",
    "csv",
    "json",
    "pdf",
    "docx",
    "xlsx",
]
SUPPORTED_UPLOAD_FORMATS: Final[tuple[SupportedUploadFormat, ...]] = (
    "plain_text",
    "markdown",
    "csv",
    "json",
    "pdf",
    "docx",
    "xlsx",
)

MAX_RAW_UPLOAD_BYTES: Final[int] = 2_097_152  # 2 MiB binary/text container ceiling
MAX_ZIP_ENTRIES: Final[int] = 200
MAX_ZIP_UNCOMPRESSED_BYTES: Final[int] = 5_000_000
MAX_ZIP_COMPRESSION_RATIO: Final[int] = 60


def _truncate_utf8(text: str, max_bytes: int) -> str:
    """Truncate text so its UTF-8 encoding never exceeds ``max_bytes``."""
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    return raw[:max_bytes].decode("utf-8", errors="ignore")
MAX_EXCEL_SHEETS: Final[int] = 16
MAX_EXCEL_ROWS_PER_SHEET: Final[int] = 2_000
MAX_EXCEL_COLS_PER_ROW: Final[int] = 50
MAX_PDF_STREAMS: Final[int] = 500
MAX_PDF_STREAM_UNCOMPRESSED_BYTES: Final[int] = 524_288
MAX_PDF_TOTAL_TEXT_CHARS: Final[int] = MAX_DOCUMENT_BYTES

_XML_DTD_RE: Final[re.Pattern[bytes]] = re.compile(rb"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_PDF_STREAM_RE: Final[re.Pattern[bytes]] = re.compile(
    rb"<<(?P<dict>.*?)>>\s*stream\r?\n(?P<body>.*?)\r?\nendstream",
    re.DOTALL,
)
_CELL_REF_COL_RE: Final[re.Pattern[str]] = re.compile(r"^([A-Z]+)")

_WORD_NS: Final[str] = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_SHEET_NS: Final[str] = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL_NS: Final[str] = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


@dataclass(frozen=True, slots=True)
class ExtractedTable:
    """Normalized table captured from CSV, XLSX, DOCX, or JSON records."""

    name: str
    headers: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]


@dataclass(frozen=True, slots=True)
class ParsedDocumentResult:
    """Normalized output ready for KnowledgeSource persistence and extraction."""

    original_format: SupportedUploadFormat
    storage_format: Literal["plain_text", "markdown", "json_bundle", "csv_triples"]
    normalized_text: str
    tables: tuple[ExtractedTable, ...] = field(default_factory=tuple)
    key_values: tuple[tuple[str, str], ...] = field(default_factory=tuple)
    metadata: dict[str, Any] = field(default_factory=dict)


def detect_upload_format(
    *,
    filename: str | None = None,
    declared_format: str | None = None,
) -> SupportedUploadFormat:
    """Resolve and validate supported upload file format cleanly."""
    if declared_format:
        cleaned = declared_format.strip().lower()
        aliases: dict[str, SupportedUploadFormat] = {
            "txt": "plain_text",
            "text": "plain_text",
            "plain_text": "plain_text",
            "md": "markdown",
            "markdown": "markdown",
            "csv": "csv",
            "json": "json",
            "pdf": "pdf",
            "docx": "docx",
            "xlsx": "xlsx",
        }
        resolved = aliases.get(cleaned)
        if resolved is None:
            raise ValidationError(
                f"Unsupported document format '{declared_format}'.",
                details={"field": "format"},
            )
        return resolved

    if filename:
        lower = filename.strip().lower()
        if lower.endswith(".xls"):
            raise ValidationError(
                "Legacy binary .xls workbooks are not supported; please save as .xlsx or .csv.",
                details={"field": "filename"},
            )
        if lower.endswith(".doc"):
            raise ValidationError(
                "Legacy binary .doc files are not supported; please save as .docx, .pdf, or .md.",
                details={"field": "filename"},
            )
        for ext, fmt in (
            (".pdf", "pdf"),
            (".docx", "docx"),
            (".xlsx", "xlsx"),
            (".csv", "csv"),
            (".json", "json"),
            (".md", "markdown"),
            (".markdown", "markdown"),
            (".txt", "plain_text"),
        ):
            if lower.endswith(ext):
                return fmt  # type: ignore[return-value]
        raise ValidationError(
            "Unsupported file extension. Supported: .pdf, .docx, .xlsx, .csv, .json, .md, .txt.",
            details={"field": "filename"},
        )

    return "plain_text"


def _reject_dtd_xml(raw_xml: bytes, *, context: str) -> ET.Element:
    if b"\x00" in raw_xml:
        raise ValidationError(f"Malformed XML NUL byte in {context}.")
    if _XML_DTD_RE.search(raw_xml):
        raise ValidationError(
            f"Unsafe XML DTD or ENTITY declaration rejected in {context}.",
        )
    try:
        return ET.fromstring(raw_xml)
    except ET.ParseError as exc:
        raise ValidationError(f"Malformed XML content in {context}.") from exc


def _open_safe_zip(raw_bytes: bytes, *, format_label: str) -> zipfile.ZipFile:
    if len(raw_bytes) < 4 or raw_bytes[:2] != b"PK":
        raise ValidationError(f"Invalid {format_label} file header (expected ZIP container).")
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes), mode="r")
    except zipfile.BadZipFile as exc:
        raise ValidationError(f"Corrupt or malformed {format_label} archive.") from exc

    infos = zf.infolist()
    if len(infos) > MAX_ZIP_ENTRIES:
        zf.close()
        raise ValidationError(f"{format_label} archive exceeds maximum entry limit.")

    total_uncompressed = 0
    for info in infos:
        if info.flag_bits & 0x1:
            zf.close()
            raise ValidationError(f"Encrypted {format_label} files are not supported.")
        if info.file_size < 0 or info.compress_size < 0:
            zf.close()
            raise ValidationError(f"Malformed {format_label} entry sizes.")
        total_uncompressed += info.file_size
        if total_uncompressed > MAX_ZIP_UNCOMPRESSED_BYTES:
            zf.close()
            raise ValidationError(
                f"{format_label} archive exceeds maximum uncompressed content limit."
            )
        if (info.compress_size == 0 and info.file_size > 0 and not info.is_dir()) or (
            info.compress_size > 0
            and (info.file_size / info.compress_size) > MAX_ZIP_COMPRESSION_RATIO
        ):
            zf.close()
            raise ValidationError(
                f"{format_label} archive rejected due to excessive compression ratio."
            )
    return zf


def _read_zip_member(zf: zipfile.ZipFile, name: str, *, format_label: str) -> bytes:
    info = zf.getinfo(name)
    chunks: list[bytes] = []
    total = 0
    with zf.open(info, "r") as stream:
        while True:
            chunk = stream.read(65_536)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_ZIP_UNCOMPRESSED_BYTES:
                raise ValidationError(f"{format_label} member '{name}' exceeds size limit.")
            chunks.append(chunk)
    return b"".join(chunks)


def _parse_docx_bytes(raw_bytes: bytes) -> ParsedDocumentResult:
    with _open_safe_zip(raw_bytes, format_label="DOCX") as zf:
        names = set(zf.namelist())
        if "word/document.xml" not in names:
            raise ValidationError("Invalid DOCX document: missing word/document.xml.")
        root = _reject_dtd_xml(
            _read_zip_member(zf, "word/document.xml", format_label="DOCX"),
            context="DOCX document.xml",
        )

    body = root.find(f"{{{_WORD_NS}}}body")
    if body is None:
        raise ValidationError("Invalid DOCX document: missing document body.")

    lines: list[str] = []
    tables: list[ExtractedTable] = []
    table_idx = 0

    for child in body:
        tag = child.tag
        if tag == f"{{{_WORD_NS}}}p":
            texts = [node.text for node in child.iter(f"{{{_WORD_NS}}}t") if node.text]
            para_text = "".join(texts).strip()
            if not para_text:
                continue
            style_el = child.find(f"{{{_WORD_NS}}}pPr/{{{_WORD_NS}}}pStyle")
            style_val = (
                style_el.attrib.get(f"{{{_WORD_NS}}}val", "") if style_el is not None else ""
            )
            if style_val.lower().startswith("heading"):
                digits = "".join(ch for ch in style_val if ch.isdigit())
                level = max(1, min(6, int(digits))) if digits else 2
                lines.append(f"{'#' * level} {para_text}")
            elif style_val.lower().startswith("title"):
                lines.append(f"# {para_text}")
            else:
                lines.append(para_text)
        elif tag == f"{{{_WORD_NS}}}tbl":
            table_idx += 1
            rows: list[tuple[str, ...]] = []
            for row_el in child.findall(f"{{{_WORD_NS}}}tr"):
                row_cells: list[str] = []
                for cell_el in row_el.findall(f"{{{_WORD_NS}}}tc"):
                    cell_text = " ".join(
                        "".join(t.text for t in p.iter(f"{{{_WORD_NS}}}t") if t.text).strip()
                        for p in cell_el.findall(f"{{{_WORD_NS}}}p")
                    ).strip()
                    row_cells.append(cell_text.replace("|", "\\|"))
                if any(row_cells):
                    rows.append(tuple(row_cells))
            if rows:
                col_count = max(len(r) for r in rows)
                padded = [tuple(list(r) + [""] * (col_count - len(r))) for r in rows]
                headers = padded[0]
                body_rows = tuple(padded[1:])
                tables.append(
                    ExtractedTable(name=f"Table {table_idx}", headers=headers, rows=body_rows)
                )
                lines.append("")
                lines.append("| " + " | ".join(headers) + " |")
                lines.append("| " + " | ".join(["---"] * col_count) + " |")
                for br in body_rows:
                    lines.append("| " + " | ".join(br) + " |")
                lines.append("")

    normalized = "\n\n".join(line for line in lines if line is not None).strip()
    if not normalized:
        raise ValidationError("DOCX file contains no extractable text.")
    normalized = _truncate_utf8(normalized, MAX_DOCUMENT_BYTES)

    return ParsedDocumentResult(
        original_format="docx",
        storage_format="markdown",
        normalized_text=normalized,
        tables=tuple(tables),
        metadata={"file_format": "docx", "tables_extracted": len(tables)},
    )


def _col_letters_to_index(ref: str) -> int:
    match = _CELL_REF_COL_RE.match(ref.upper())
    if not match:
        return 0
    idx = 0
    for ch in match.group(1):
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def _parse_xlsx_bytes(raw_bytes: bytes) -> ParsedDocumentResult:
    with _open_safe_zip(raw_bytes, format_label="XLSX") as zf:
        names = set(zf.namelist())
        if "xl/workbook.xml" not in names:
            raise ValidationError("Invalid XLSX workbook: missing xl/workbook.xml.")

        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in names:
            ss_root = _reject_dtd_xml(
                _read_zip_member(zf, "xl/sharedStrings.xml", format_label="XLSX"),
                context="XLSX sharedStrings.xml",
            )
            for si in ss_root.findall(f"{{{_SHEET_NS}}}si"):
                text_parts = [t.text or "" for t in si.iter(f"{{{_SHEET_NS}}}t")]
                shared_strings.append("".join(text_parts))

        rel_targets: dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in names:
            rels_root = _reject_dtd_xml(
                _read_zip_member(zf, "xl/_rels/workbook.xml.rels", format_label="XLSX"),
                context="XLSX workbook.xml.rels",
            )
            for rel in rels_root:
                rid = rel.attrib.get("Id")
                target = rel.attrib.get("Target")
                if rid and target:
                    clean_target = target.lstrip("/")
                    if not clean_target.startswith("xl/"):
                        clean_target = f"xl/{clean_target}"
                    rel_targets[rid] = clean_target

        wb_root = _reject_dtd_xml(
            _read_zip_member(zf, "xl/workbook.xml", format_label="XLSX"),
            context="XLSX workbook.xml",
        )
        sheets_meta: list[tuple[str, str]] = []
        sheets_parent = wb_root.find(f"{{{_SHEET_NS}}}sheets")
        if sheets_parent is not None:
            for idx, sheet_el in enumerate(sheets_parent.findall(f"{{{_SHEET_NS}}}sheet"), start=1):
                if idx > MAX_EXCEL_SHEETS:
                    break
                sheet_name = sheet_el.attrib.get("name") or f"Sheet{idx}"
                rid = sheet_el.attrib.get(f"{{{_REL_NS}}}id")
                target = rel_targets.get(rid or "", f"xl/worksheets/sheet{idx}.xml")
                if target in names:
                    sheets_meta.append((sheet_name, target))

        if not sheets_meta:
            fallback_sheets = sorted(
                n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")
            )[:MAX_EXCEL_SHEETS]
            sheets_meta = [(f"Sheet{i + 1}", path) for i, path in enumerate(fallback_sheets)]

        if not sheets_meta:
            raise ValidationError("Invalid XLSX workbook: no readable worksheets found.")

        md_parts: list[str] = []
        extracted_tables: list[ExtractedTable] = []

        for sheet_name, target_path in sheets_meta:
            sheet_root = _reject_dtd_xml(
                _read_zip_member(zf, target_path, format_label="XLSX"),
                context=f"XLSX {target_path}",
            )
            sheet_rows: list[list[str]] = []
            sheet_data = sheet_root.find(f"{{{_SHEET_NS}}}sheetData")
            if sheet_data is None:
                continue
            for r_idx, row_el in enumerate(sheet_data.findall(f"{{{_SHEET_NS}}}row")):
                if r_idx >= MAX_EXCEL_ROWS_PER_SHEET:
                    break
                row_map: dict[int, str] = {}
                max_col = -1
                for cell_el in row_el.findall(f"{{{_SHEET_NS}}}c"):
                    ref = cell_el.attrib.get("r", "")
                    col_idx = _col_letters_to_index(ref) if ref else (max_col + 1)
                    if col_idx >= MAX_EXCEL_COLS_PER_ROW:
                        continue
                    cell_type = cell_el.attrib.get("t", "")
                    val = ""
                    if cell_type == "inlineStr":
                        is_el = cell_el.find(f"{{{_SHEET_NS}}}is")
                        if is_el is not None:
                            val = "".join(t.text or "" for t in is_el.iter(f"{{{_SHEET_NS}}}t"))
                    else:
                        v_el = cell_el.find(f"{{{_SHEET_NS}}}v")
                        raw_v = v_el.text if v_el is not None and v_el.text is not None else ""
                        if cell_type == "s":
                            try:
                                ss_idx = int(raw_v)
                                val = (
                                    shared_strings[ss_idx]
                                    if 0 <= ss_idx < len(shared_strings)
                                    else ""
                                )
                            except ValueError:
                                val = raw_v
                        elif cell_type == "b":
                            val = "true" if raw_v == "1" else "false"
                        else:
                            val = raw_v
                    cleaned_val = val.strip().replace("|", "\\|").replace("\n", " ")
                    row_map[col_idx] = cleaned_val
                    if col_idx > max_col:
                        max_col = col_idx
                if max_col >= 0 and any(row_map.values()):
                    row_list = [row_map.get(c, "") for c in range(max_col + 1)]
                    sheet_rows.append(row_list)

            if sheet_rows:
                width = max(len(r) for r in sheet_rows)
                norm_rows = [tuple(r + [""] * (width - len(r))) for r in sheet_rows]
                headers = norm_rows[0]
                body_rows = tuple(norm_rows[1:])
                extracted_tables.append(
                    ExtractedTable(name=sheet_name, headers=headers, rows=body_rows)
                )
                md_parts.append(f"## {sheet_name}")
                md_parts.append("| " + " | ".join(headers) + " |")
                md_parts.append("| " + " | ".join(["---"] * width) + " |")
                for br in body_rows:
                    md_parts.append("| " + " | ".join(br) + " |")

    normalized = "\n\n".join(md_parts).strip()
    if not normalized:
        raise ValidationError("XLSX workbook contains no readable cell values.")
    normalized = _truncate_utf8(normalized, MAX_DOCUMENT_BYTES)

    return ParsedDocumentResult(
        original_format="xlsx",
        storage_format="markdown",
        normalized_text=normalized,
        tables=tuple(extracted_tables),
        metadata={
            "file_format": "xlsx",
            "sheet_count": len(extracted_tables),
            "tables_extracted": len(extracted_tables),
        },
    )


def _decode_pdf_literal(token_bytes: bytes) -> str:
    """Decode PDF parenthesized string literal supporting escapes and UTF-16BE."""
    out = bytearray()
    i = 0
    n = len(token_bytes)
    while i < n:
        ch = token_bytes[i]
        if ch == 92 and i + 1 < n:  # backslash
            nxt = token_bytes[i + 1]
            escape_map = {
                ord("n"): 10,
                ord("r"): 13,
                ord("t"): 9,
                ord("b"): 8,
                ord("f"): 12,
                ord("("): 40,
                ord(")"): 41,
                ord("\\"): 92,
            }
            if nxt in escape_map:
                out.append(escape_map[nxt])
                i += 2
                continue
            if nxt in (10, 13):
                i += 3 if (nxt == 13 and i + 2 < n and token_bytes[i + 2] == 10) else 2
                continue
            if 48 <= nxt <= 55:
                oct_digits = bytes([nxt])
                j = i + 2
                while j < n and len(oct_digits) < 3 and 48 <= token_bytes[j] <= 55:
                    oct_digits += bytes([token_bytes[j]])
                    j += 1
                out.append(int(oct_digits, 8) & 0xFF)
                i = j
                continue
            out.append(nxt)
            i += 2
            continue
        out.append(ch)
        i += 1
    raw = bytes(out)
    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be", errors="ignore")
    return raw.decode("latin-1", errors="ignore")


def _decode_pdf_hex(hex_bytes: bytes) -> str:
    cleaned = re.sub(rb"\s+", b"", hex_bytes)
    if not cleaned:
        return ""
    if len(cleaned) % 2 == 1:
        cleaned += b"0"
    try:
        raw = bytes.fromhex(cleaned.decode("ascii"))
    except ValueError:
        return ""
    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be", errors="ignore")
    # Heuristic: detect UTF-16BE ASCII pairs without BOM
    if len(raw) >= 4 and len(raw) % 2 == 0 and raw[0] == 0 and 32 <= raw[1] <= 126:
        return raw.decode("utf-16-be", errors="ignore")
    return raw.decode("latin-1", errors="ignore")


def _extract_pdf_text_from_stream(stream_bytes: bytes) -> list[str]:
    """Extract readable text lines from PDF BT...ET content stream operators."""
    lines: list[str] = []
    current_parts: list[str] = []

    def _flush() -> None:
        if current_parts:
            joined = "".join(current_parts).strip()
            current_parts.clear()
            if joined:
                lines.append(joined)

    # Iterate BT...ET blocks when present; fall back to full stream if omitted.
    text_data = stream_bytes
    i = 0
    n = len(text_data)
    in_bt = False

    while i < n:
        # Track BT / ET transitions cleanly outside strings
        if not in_bt:
            bt_pos = text_data.find(b"BT", i)
            if bt_pos == -1:
                break
            in_bt = True
            i = bt_pos + 2
            continue

        # Inside BT block: check ET, literal strings (...), hex strings <...>, or line operators
        b_ch = text_data[i]
        if b_ch == 40:  # '(' literal string
            i += 1
            depth = 1
            start = i
            while i < n and depth > 0:
                cur = text_data[i]
                if cur == 92:  # escape
                    i += 2
                    continue
                if cur == 40:
                    depth += 1
                elif cur == 41:
                    depth -= 1
                    if depth == 0:
                        break
                i += 1
            raw_str = text_data[start:i]
            decoded = _decode_pdf_literal(raw_str)
            if decoded:
                current_parts.append(decoded)
            i += 1
            continue

        if b_ch == 60:  # '<' hex string (skip '<<' dict start)
            if i + 1 < n and text_data[i + 1] == 60:
                i += 2
                continue
            end_hex = text_data.find(b">", i + 1)
            if end_hex != -1:
                decoded = _decode_pdf_hex(text_data[i + 1 : end_hex])
                if decoded:
                    current_parts.append(decoded)
                i = end_hex + 1
                continue

        if text_data[i : i + 2] == b"ET" and (i + 2 >= n or text_data[i + 2] in (9, 10, 13, 32)):
            _flush()
            in_bt = False
            i += 2
            continue

        if text_data[i : i + 2] in (b"Td", b"TD", b"T*", b"Tm") and (
            i == 0
            or text_data[i - 1] in (9, 10, 13, 32, 48, 49, 50, 51, 52, 53, 54, 55, 56, 57, 46, 45)
        ):
            # Line advance / new text positioning -> flush current text chunk if line break
            op = text_data[i : i + 2]
            if op == b"T*":
                _flush()
            elif current_parts and not current_parts[-1].endswith(" "):
                current_parts.append(" ")
            i += 2
            continue

        if b_ch in (39, 34):  # '\'' or '"' next-line show operators
            _flush()
        i += 1

    _flush()
    return lines


def _parse_pdf_bytes(raw_bytes: bytes) -> ParsedDocumentResult:
    header_idx = raw_bytes[:1024].find(b"%PDF-")
    if header_idx == -1:
        raise ValidationError("Invalid PDF file: missing %PDF- signature.")
    if b"/Encrypt" in raw_bytes:
        raise ValidationError(
            "Encrypted or password-protected PDFs are not supported for automatic ingestion."
        )

    all_lines: list[str] = []
    stream_count = 0
    total_chars = 0

    for match in _PDF_STREAM_RE.finditer(raw_bytes):
        stream_count += 1
        if stream_count > MAX_PDF_STREAMS or total_chars >= MAX_PDF_TOTAL_TEXT_CHARS:
            break
        dict_bytes = match.group("dict")
        body_bytes = match.group("body")

        stream_text_bytes = body_bytes
        if b"/FlateDecode" in dict_bytes or b"/Fl" in dict_bytes:
            decomp = zlib.decompressobj()
            try:
                out = decomp.decompress(body_bytes, MAX_PDF_STREAM_UNCOMPRESSED_BYTES + 1)
            except zlib.error:
                continue
            if len(out) > MAX_PDF_STREAM_UNCOMPRESSED_BYTES:
                raise ValidationError("PDF stream exceeded safe uncompressed size limit.")
            stream_text_bytes = out

        if b"BT" not in stream_text_bytes:
            continue
        lines = _extract_pdf_text_from_stream(stream_text_bytes)
        for line in lines:
            cleaned = re.sub(r"\s+", " ", line).strip()
            if len(cleaned) >= 2 and any(ch.isalnum() for ch in cleaned):
                all_lines.append(cleaned)
                total_chars += len(cleaned) + 1
                if total_chars >= MAX_PDF_TOTAL_TEXT_CHARS:
                    break

    # Fallback: scan uncompressed raw_bytes for BT...ET blocks directly
    if not all_lines and b"BT" in raw_bytes and b"ET" in raw_bytes:
        for line in _extract_pdf_text_from_stream(raw_bytes[:524_288]):
            cleaned = re.sub(r"\s+", " ", line).strip()
            if len(cleaned) >= 2 and any(ch.isalnum() for ch in cleaned):
                all_lines.append(cleaned)

    normalized = "\n\n".join(all_lines).strip()
    if not normalized:
        raise ValidationError(
            "No extractable text layer found in PDF "
            "(scanned or image-only PDFs require text PDF, DOCX, Markdown, or TXT)."
        )
    normalized = _truncate_utf8(normalized, MAX_DOCUMENT_BYTES)

    return ParsedDocumentResult(
        original_format="pdf",
        storage_format="plain_text",
        normalized_text=normalized,
        metadata={
            "file_format": "pdf",
            "streams_scanned": stream_count,
        },
    )


def _flatten_json_to_markdown(data: Any, *, prefix: str = "") -> tuple[str, list[tuple[str, str]]]:
    """Flatten arbitrary JSON objects/arrays into readable Markdown + key-value pairs."""
    lines: list[str] = []
    kv_pairs: list[tuple[str, str]] = []

    def _walk(node: Any, path: str, depth: int) -> None:
        if depth > 6 or len(lines) > 1000:
            return
        if isinstance(node, Mapping):
            if path and depth <= 3:
                lines.append(f"{'#' * min(depth + 1, 4)} {path}")
            for k, v in node.items():
                key_str = str(k).strip()
                child_path = f"{path}.{key_str}" if path else key_str
                if isinstance(v, (str, int, float, bool)) and v is not None:
                    val_str = str(v).strip()
                    lines.append(f"- **{key_str}**: {val_str}")
                    if key_str and val_str:
                        kv_pairs.append((child_path, val_str))
                elif v is not None:
                    _walk(v, child_path, depth + 1)
        elif isinstance(node, list):
            for idx, item in enumerate(node[:200], start=1):
                _walk(item, f"{path}[{idx}]" if path else f"Item {idx}", depth + 1)
        elif node is not None:
            lines.append(f"- {path}: {node}")

    _walk(data, prefix, 0)
    return "\n".join(lines).strip(), kv_pairs[:300]


def _parse_json_text(raw_text: str) -> ParsedDocumentResult:
    _require_valid_utf8(raw_text, field="content")
    if "\x00" in raw_text:
        raise ValidationError("JSON content cannot contain NUL characters.")

    def _reject_nonfinite(tok: str) -> Any:
        raise ValidationError(f"JSON cannot contain non-finite constant '{tok}'.")

    try:
        parsed = json.loads(raw_text, parse_constant=_reject_nonfinite)
    except (ValueError, RecursionError) as exc:
        raise ValidationError("Malformed or invalid JSON document.") from exc

    if isinstance(parsed, dict) and (
        "entities" in parsed or "relations" in parsed or "facts" in parsed
    ):
        allowed_top = {"entities", "relations", "facts"}
        if set(parsed.keys()).issubset(allowed_top):
            return ParsedDocumentResult(
                original_format="json",
                storage_format="json_bundle",
                normalized_text=raw_text.replace("\r\n", "\n").replace("\r", "\n"),
                metadata={"file_format": "json", "json_kind": "structured_bundle"},
            )

    md_text, kv_pairs = _flatten_json_to_markdown(parsed)
    if not md_text:
        raise ValidationError("JSON document contains no extractable content.")
    return ParsedDocumentResult(
        original_format="json",
        storage_format="markdown",
        normalized_text=md_text,
        key_values=tuple(kv_pairs),
        metadata={"file_format": "json", "json_kind": "policy_or_record_document"},
    )


def _parse_csv_text(raw_text: str) -> ParsedDocumentResult:
    _require_valid_utf8(raw_text, field="content")
    if "\x00" in raw_text:
        raise ValidationError("CSV content cannot contain NUL characters.")
    normalized_raw = raw_text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    reader = csv.reader(io.StringIO(normalized_raw))
    rows = [row for row in reader if any(cell.strip() for cell in row)]
    if len(rows) < 2:
        raise ValidationError("CSV document must include a header row and at least one data row.")

    headers = [h.strip() for h in rows[0]]
    lower_headers = {h.lower() for h in headers if h}
    if {"subject_slug", "relation_slug"}.issubset(lower_headers):
        return ParsedDocumentResult(
            original_format="csv",
            storage_format="csv_triples",
            normalized_text=normalized_raw,
            metadata={"file_format": "csv", "csv_kind": "spo_triples"},
        )

    width = len(headers)
    norm_body: list[tuple[str, ...]] = []
    md_lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(["---"] * width) + " |",
    ]
    for raw_row in rows[1 : MAX_EXCEL_ROWS_PER_SHEET + 1]:
        cells = [
            (raw_row[i].strip() if i < len(raw_row) else "").replace("|", "\\|")
            for i in range(width)
        ]
        norm_body.append(tuple(cells))
        md_lines.append("| " + " | ".join(cells) + " |")

    table = ExtractedTable(name="CSV Table", headers=tuple(headers), rows=tuple(norm_body))
    return ParsedDocumentResult(
        original_format="csv",
        storage_format="markdown",
        normalized_text="\n".join(md_lines),
        tables=(table,),
        metadata={"file_format": "csv", "csv_kind": "tabular_sheet"},
    )


def _extract_markdown_tables(normalized_text: str) -> tuple[ExtractedTable, ...]:
    """Parse standard GitHub-style Markdown tables (``| h1 | h2 |``) safely."""
    lines = normalized_text.splitlines()
    tables: list[ExtractedTable] = []
    idx = 0
    table_seq = 0
    sep_cell_re = re.compile(r"^:?-{1,}:?$")

    def _split_row(raw_line: str) -> list[str]:
        inner = raw_line.strip().strip("|")
        # Split on unescaped pipes only so escaped '\|' cells remain intact.
        cells = re.split(r"(?<!\\)\|", inner)
        return [c.replace("\\|", "|").strip() for c in cells]

    while idx + 1 < len(lines):
        head_line = lines[idx].strip()
        sep_line = lines[idx + 1].strip()
        if "|" in head_line and "|" in sep_line:
            headers = _split_row(head_line)
            sep_cells = _split_row(sep_line)
            if (
                len(headers) >= 2
                and len(sep_cells) >= len(headers)
                and all(
                    sep_cell_re.fullmatch(c.replace(" ", ""))
                    for c in sep_cells[: len(headers)]
                )
            ):
                body_rows: list[tuple[str, ...]] = []
                j = idx + 2
                while j < len(lines) and len(body_rows) < MAX_EXCEL_ROWS_PER_SHEET:
                    row_line = lines[j].strip()
                    if "|" not in row_line or not row_line:
                        break
                    cells = _split_row(row_line)
                    padded = tuple(
                        (cells[k] if k < len(cells) else "") for k in range(len(headers))
                    )
                    if any(padded):
                        body_rows.append(padded)
                    j += 1
                if body_rows:
                    table_seq += 1
                    tables.append(
                        ExtractedTable(
                            name=f"Table {table_seq}",
                            headers=tuple(headers),
                            rows=tuple(body_rows),
                        )
                    )
                idx = j
                continue
        idx += 1
    return tuple(tables)


def parse_uploaded_document(
    *,
    filename: str | None = None,
    declared_format: str | None = None,
    content_text: str | None = None,
    content_base64: str | None = None,
) -> ParsedDocumentResult:
    """Safely decode and normalize any supported upload format for autonomous ingestion."""
    fmt = detect_upload_format(filename=filename, declared_format=declared_format)

    raw_bytes: bytes | None = None
    if content_base64 is not None and content_base64.strip():
        cleaned_b64 = content_base64.strip()
        # Allow data URL prefix removal safely
        if "," in cleaned_b64 and cleaned_b64.lower().startswith("data:"):
            cleaned_b64 = cleaned_b64.split(",", 1)[1]
        try:
            raw_bytes = base64.b64decode(cleaned_b64, validate=True)
        except (ValueError, TypeError) as exc:
            raise ValidationError("Invalid base64 file payload.") from exc
        if not raw_bytes:
            raise ValidationError("Uploaded file payload cannot be empty.")
        if len(raw_bytes) > MAX_RAW_UPLOAD_BYTES:
            raise ValidationError(
                f"Uploaded file exceeds maximum allowed size of {MAX_RAW_UPLOAD_BYTES} bytes."
            )

    if fmt in {"pdf", "docx", "xlsx"}:
        if raw_bytes is None:
            raise ValidationError(f"Binary format '{fmt}' requires base64-encoded file bytes.")
        if fmt == "docx":
            return _parse_docx_bytes(raw_bytes)
        if fmt == "xlsx":
            return _parse_xlsx_bytes(raw_bytes)
        return _parse_pdf_bytes(raw_bytes)

    if content_text is None:
        if raw_bytes is None:
            raise ValidationError("No file content or text payload was provided.")
        try:
            text_payload = raw_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValidationError("Text file must be valid UTF-8.") from exc
    else:
        text_payload = content_text

    _require_valid_utf8(text_payload, field="content")
    if "\x00" in text_payload:
        raise ValidationError("Text content cannot contain NUL characters.")
    if not text_payload.strip():
        raise ValidationError("Document content cannot be blank.")
    if len(text_payload.encode("utf-8")) > MAX_DOCUMENT_BYTES:
        raise ValidationError(
            f"Document text exceeds maximum allowed size of {MAX_DOCUMENT_BYTES} bytes."
        )

    if fmt == "json":
        return _parse_json_text(text_payload)
    if fmt == "csv":
        return _parse_csv_text(text_payload)

    normalized = text_payload.replace("\r\n", "\n").replace("\r", "\n").strip()
    storage: Literal["plain_text", "markdown"] = "markdown" if fmt == "markdown" else "plain_text"
    md_tables = _extract_markdown_tables(normalized)
    return ParsedDocumentResult(
        original_format=fmt,
        storage_format=storage,
        normalized_text=normalized,
        tables=md_tables,
        metadata={"file_format": fmt, "tables_extracted": len(md_tables)},
    )


__all__ = [
    "ExtractedTable",
    "MAX_RAW_UPLOAD_BYTES",
    "ParsedDocumentResult",
    "SUPPORTED_UPLOAD_FORMATS",
    "SupportedUploadFormat",
    "detect_upload_format",
    "parse_uploaded_document",
]
