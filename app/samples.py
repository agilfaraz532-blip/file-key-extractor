"""Builders for sample files of each type (used by tests and the benchmark)."""
from __future__ import annotations

import io
import json


def make_pdf(lines: list[str]) -> bytes:
    """Minimal valid one-page PDF with the given text lines."""
    esc = [l.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") for l in lines]
    content = "BT /F1 12 Tf 72 720 Td 14 TL " + " ".join(f"({l}) Tj T*" for l in esc) + " ET"
    objs = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        "/Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(content)} >>\nstream\n{content}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = b"%PDF-1.4\n"
    offsets = []
    for i, o in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


def make_docx(paragraphs: list[str], table: list[list[str]] | None = None) -> bytes:
    import docx

    d = docx.Document()
    for p in paragraphs:
        d.add_paragraph(p)
    if table:
        t = d.add_table(rows=len(table), cols=len(table[0]))
        for r, row in enumerate(table):
            for c, val in enumerate(row):
                t.cell(r, c).text = val
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def make_xlsx(rows: list[list]) -> bytes:
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Data"
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def mixed_files(n: int) -> list[tuple[str, bytes]]:
    """n files cycling through every supported type; each contains `email` once."""
    files = []
    for i in range(n):
        email = f"user{i}@example.com"
        kind = i % 9
        if kind == 0:
            files.append((f"f{i}.json", json.dumps({"user": {"id": i, "email": email}}).encode()))
        elif kind == 1:
            files.append((f"f{i}.txt", f"id: {i}\nemail: {email}\nnote: hello\n".encode()))
        elif kind == 2:
            files.append((f"f{i}.csv", f"id,email\n{i},{email}\n".encode()))
        elif kind == 3:
            files.append((f"f{i}.yaml", f"user:\n  id: {i}\n  email: {email}\n".encode()))
        elif kind == 4:
            files.append((f"f{i}.xml", f"<user><id>{i}</id><email>{email}</email></user>".encode()))
        elif kind == 5:
            files.append((f"f{i}.pdf", make_pdf([f"ID: {i}", f"Email: {email}"])))
        elif kind == 6:
            files.append((f"f{i}.docx", make_docx([f"Email: {email}"])))
        elif kind == 7:
            files.append((f"f{i}.xlsx", make_xlsx([["id", "email"], [i, email]])))
        else:
            files.append((f"f{i}.html", f"<html><body><p>Email: {email}</p></body></html>".encode()))
    return files
