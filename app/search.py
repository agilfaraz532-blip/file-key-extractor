"""Key matching: structured search over parsed data, and pattern search over plain text."""
from __future__ import annotations

import bisect
import json
import re
from functools import lru_cache
from typing import Any

_SEP = re.compile(r"[\s_\-.]+")


def norm_key(key: Any) -> str:
    """'First Name', 'first_name', 'first-name' and 'FirstName' all normalise to 'firstname'."""
    return _SEP.sub("", str(key)).casefold()


@lru_cache(maxsize=256)
def text_pattern(key: str) -> re.Pattern[str]:
    """Regex for `key: value` style lines in free text.

    Separators accepted: ':', '=', '=>', '->', '|', tab.
    The key must start a line (after optional bullets/quotes) or follow 2+ spaces / a tab,
    so `name` does not match inside `username: x`.
    """
    parts = [re.escape(p) for p in _SEP.split(key.strip()) if p]
    k = r"[\s_\-.]*".join(parts)
    return re.compile(
        r"(?:^[ \t>*•|\-]*|(?<=  )|(?<=\t))"
        r"[\"']?(?:" + k + r")[\"']?"
        r"[ \t]*(?:=>|->|:|=|\||\t)[ \t]*"
        r"(?P<v>[^\n]*?)"
        # Stop before another inline "key:" two+ spaces away, else at end of line.
        r"(?=[ \t]{2,}[^\s:=][^:=\n]{0,40}[:=]|[ \t|,;]*$)",
        re.IGNORECASE | re.MULTILINE,
    )


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return json.loads(json.dumps(value, default=str))


class Collector:
    """Collects matches for several keys from one file."""

    def __init__(self, keys: list[str], cap: int):
        self.keys = keys
        self.cap = cap
        self._by_norm = {norm_key(k): k for k in keys}
        self.matches: dict[str, list[dict]] = {k: [] for k in keys}
        self.truncated: set[str] = set()

    def match(self, candidate: Any) -> str | None:
        """Return which requested key `candidate` is, or None."""
        if candidate is None:
            return None
        return self._by_norm.get(norm_key(candidate))

    def add(self, key: str, value: Any, location: str) -> None:
        bucket = self.matches[key]
        if len(bucket) >= self.cap:
            self.truncated.add(key)
            return
        bucket.append({"value": _jsonable(value), "location": location})

    @property
    def found(self) -> bool:
        return any(self.matches.values())

    # ---- structured data (dict / list trees) -------------------------------------------
    def walk(self, obj: Any, root: str = "$") -> None:
        """Depth-first, document-ordered, iterative (no recursion limit on deep JSON)."""
        stack: list[tuple[str, Any]] = [(root, obj)]
        while stack:
            path, node = stack.pop()
            children: list[tuple[str, Any]] = []
            if isinstance(node, dict):
                for k, v in node.items():
                    p = f"{path}.{k}"
                    hit = self.match(k)
                    if hit:
                        self.add(hit, v, p)
                    children.append((p, v))
            elif isinstance(node, (list, tuple)):
                children = [(f"{path}[{i}]", v) for i, v in enumerate(node)]
            stack.extend(reversed(children))

    # ---- free text --------------------------------------------------------------------
    def scan_text(self, text: str, prefix: str = "") -> None:
        if not text:
            return
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        newlines: list[int] | None = None
        for key in self.keys:
            for m in text_pattern(key).finditer(text):
                value = m.group("v").strip().strip("\"'").strip()
                if not value:
                    continue
                if newlines is None:
                    newlines = [i for i, c in enumerate(text) if c == "\n"]
                line = bisect.bisect_right(newlines, m.start()) + 1
                self.add(key, value, f"{prefix}line {line}")

    # ---- tables (csv / xlsx / docx tables) ---------------------------------------------
    def scan_table(self, rows: list[list[Any]], label: str) -> None:
        """Header cell matches -> whole column. Key cell in a body row -> the cell to its right."""
        rows = [r for r in rows if any(c not in (None, "") for c in r)]
        if not rows:
            return
        header = rows[0]
        cols = [(i, self.match(h)) for i, h in enumerate(header)]
        cols = [(i, k) for i, k in cols if k]
        for r_idx, row in enumerate(rows[1:], start=2):
            for i, key in cols:
                if i < len(row) and row[i] not in (None, ""):
                    self.add(key, row[i], f"{label}row {r_idx}, column {header[i]}")
        # key/value layout: | Name | Alice |
        for r_idx, row in enumerate(rows, start=1):
            if r_idx == 1 and cols and len(rows) > 1:
                continue  # genuine header row; its columns were handled above
            for i, cell in enumerate(row[:-1]):
                key = self.match(cell) if isinstance(cell, str) else None
                if key:
                    value = next((c for c in row[i + 1:] if c not in (None, "")), None)
                    if value is not None:
                        self.add(key, value, f"{label}row {r_idx}")
                    break
