"""Per-format readers. Everything here runs inside worker processes, so it must stay
importable and picklable (plain functions, plain data in and out)."""
from __future__ import annotations

import codecs
import csv
import io
import json
import time
import tomllib
import zipfile
from html.parser import HTMLParser
from pathlib import PurePath
from typing import Callable

import yaml
from defusedxml import ElementTree as SafeET

from .search import Collector


# ---------------------------------------------------------------------------- helpers
def decode(data: bytes) -> str:
    if data.startswith(codecs.BOM_UTF8):
        return data[3:].decode("utf-8", "replace")
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", "replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace")


def looks_binary(data: bytes) -> bool:
    head = data[:8192]
    if head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return False
    return b"\x00" in head


# ---------------------------------------------------------------------------- readers
def read_text(data: bytes, c: Collector) -> None:
    c.scan_text(decode(data))


def read_json(data: bytes, c: Collector) -> None:
    text = decode(data)
    try:
        c.walk(json.loads(text))
        return
    except json.JSONDecodeError:
        pass
    # JSON Lines / NDJSON
    parsed_any = False
    for n, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line:
            continue
        try:
            c.walk(json.loads(line), root=f"line {n}: $")
            parsed_any = True
        except json.JSONDecodeError:
            pass
    if not parsed_any:
        c.scan_text(text)  # malformed JSON: still try key: value lines


def read_yaml(data: bytes, c: Collector) -> None:
    text = decode(data)
    try:
        for i, doc in enumerate(yaml.safe_load_all(text)):
            c.walk(doc, root="$" if i == 0 else f"doc {i + 1}: $")
    except yaml.YAMLError:
        c.scan_text(text)


def read_toml(data: bytes, c: Collector) -> None:
    text = decode(data)
    try:
        c.walk(tomllib.loads(text))
    except tomllib.TOMLDecodeError:
        c.scan_text(text)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _xml_value(el):
    children = list(el)
    text = (el.text or "").strip()
    if not children and not el.attrib:
        return text
    out: dict = {f"@{_local(k)}": v for k, v in el.attrib.items()}
    for ch in children:
        out.setdefault(_local(ch.tag), []).append(_xml_value(ch))
    out = {k: (v[0] if isinstance(v, list) and len(v) == 1 else v) for k, v in out.items()}
    if text:
        out["#text"] = text
    return out


def read_xml(data: bytes, c: Collector) -> None:
    try:
        root = SafeET.fromstring(data)
    except Exception:
        c.scan_text(decode(data))
        return
    stack = [(root, "/" + _local(root.tag))]
    while stack:
        el, path = stack.pop()
        hit = c.match(_local(el.tag))
        if hit:
            c.add(hit, _xml_value(el), path)
        for name, val in el.attrib.items():
            hit = c.match(_local(name))
            if hit:
                c.add(hit, val, f"{path}/@{_local(name)}")
        counts: dict[str, int] = {}
        kids = []
        for ch in el:
            t = _local(ch.tag)
            counts[t] = counts.get(t, 0) + 1
            kids.append((ch, f"{path}/{t}[{counts[t]}]"))
        stack.extend(reversed(kids))


def read_csv(data: bytes, c: Collector, delimiter: str | None = None) -> None:
    text = decode(data)
    if delimiter is None:
        try:
            delimiter = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|").delimiter
        except csv.Error:
            delimiter = ","
    rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    c.scan_table(rows, "")


def read_tsv(data: bytes, c: Collector) -> None:
    read_csv(data, c, delimiter="\t")


def read_xlsx(data: bytes, c: Collector) -> None:
    import openpyxl  # heavy; only import in workers that need it

    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        for ws in wb.worksheets:
            rows = [list(r) for r in ws.iter_rows(values_only=True)]
            c.scan_table(rows, f"sheet {ws.title}, ")
    finally:
        wb.close()


def read_docx(data: bytes, c: Collector) -> None:
    import docx

    d = docx.Document(io.BytesIO(data))
    c.scan_text("\n".join(p.text for p in d.paragraphs), prefix="paragraph ")
    for t_idx, table in enumerate(d.tables, start=1):
        rows = [[cell.text.strip() for cell in row.cells] for row in table.rows]
        c.scan_table(rows, f"table {t_idx}, ")


def read_pdf(data: bytes, c: Collector) -> None:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        reader.decrypt("")  # many PDFs are "encrypted" with an empty user password
    # Fillable form fields are real key/value pairs.
    for name, field in (reader.get_fields() or {}).items():
        hit = c.match(name)
        value = field.get("/V")
        if hit and value not in (None, ""):
            c.add(hit, str(value), f"form field {name}")
    for p_idx, page in enumerate(reader.pages, start=1):
        c.scan_text(page.extract_text() or "", prefix=f"page {p_idx}, ")


class _HTMLText(HTMLParser):
    _BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "dt", "dd", "section"}

    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in self._BLOCK:
            self.parts.append("\n")
        elif tag in ("td", "th"):
            self.parts.append("\t")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1
        elif tag in self._BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def read_html(data: bytes, c: Collector) -> None:
    p = _HTMLText()
    p.feed(decode(data))
    text = "".join(p.parts)
    # "<td>Name</td><td>Alice</td>" becomes "\tName\tAlice": drop the leading tab per line.
    c.scan_text("\n".join(line.strip() for line in text.splitlines()))


READERS: dict[str, Callable[[bytes, Collector], None]] = {
    "json": read_json, "jsonl": read_json, "ndjson": read_json, "geojson": read_json,
    "yaml": read_yaml, "yml": read_yaml,
    "toml": read_toml,
    "xml": read_xml, "svg": read_xml, "plist": read_xml,
    "csv": read_csv, "tsv": read_tsv,
    "xlsx": read_xlsx, "xlsm": read_xlsx,
    "docx": read_docx,
    "pdf": read_pdf,
    "html": read_html, "htm": read_html,
}
# Anything else that decodes as text is scanned for `key: value` lines
# (txt, md, log, ini, cfg, conf, env, properties, py, sql, ...).


def _sniff(data: bytes) -> tuple[str, Callable[[bytes, Collector], None]] | None:
    if data.startswith(b"%PDF"):
        return "pdf", read_pdf
    if data.startswith(b"PK"):
        try:
            names = zipfile.ZipFile(io.BytesIO(data)).namelist()
        except zipfile.BadZipFile:
            return None
        if "word/document.xml" in names:
            return "docx", read_docx
        if "xl/workbook.xml" in names:
            return "xlsx", read_xlsx
        return None
    if looks_binary(data):
        return None
    head = decode(data[:512]).lstrip()
    if head.startswith(("{", "[")):
        return "json", read_json
    if head.startswith("<"):
        return ("html", read_html) if head[:200].lower().find("<html") >= 0 or head.lower().startswith("<!doctype html") else ("xml", read_xml)
    return "text", read_text


def process_file(name: str, data: bytes, keys: list[str], cap: int) -> dict:
    started = time.perf_counter()
    ext = PurePath(name).suffix.lower().lstrip(".")
    c = Collector(keys, cap)
    result = {"file": name, "type": ext or "unknown", "size_bytes": len(data), "matches": c.matches, "error": None}
    try:
        reader = READERS.get(ext)
        if reader is None:
            sniffed = _sniff(data)
            if sniffed is None:
                raise ValueError("unsupported binary file")
            kind, reader = sniffed
            # Keep a real extension like "log" or "ini" for plain text; otherwise report what we detected.
            if not (kind == "text" and ext):
                result["type"] = kind
        reader(data, c)
    except Exception as e:  # one bad file must never fail the whole request
        result["error"] = f"{type(e).__name__}: {e}"
    if c.truncated:
        result["truncated_keys"] = sorted(c.truncated)
    result["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
    return result


def process_batch(batch: list[tuple[int, str, bytes]], keys: list[str], cap: int) -> list[tuple[int, dict]]:
    """Run in a worker process: parse several files per IPC round-trip."""
    return [(idx, process_file(name, data, keys, cap)) for idx, name, data in batch]


def warmup() -> None:
    """Worker initializer: parse one tiny file of every type, so lazy imports and caches
    inside the parsers are loaded before the first real request."""
    from .samples import mixed_files

    for name, data in mixed_files(9):
        process_file(name, data, ["email"], 1)


def wait_all(barrier) -> int:
    """Blocks until every worker holds one of these tasks, so each worker is proven started."""
    import os

    barrier.wait(timeout=300)
    return os.getpid()
