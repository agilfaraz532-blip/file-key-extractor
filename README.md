# File Key Extractor

A Python backend (FastAPI) that accepts **up to 1000 files of any type at once** plus a **key**, and returns that key's value(s) from every file, fast.

```
POST /extract   files=@a.json files=@b.pdf files=@c.txt ...   key=email
→ every value of "email" in every file, with where it was found
```

## Quick start

```bash
python -m venv .venv
.venv\Scripts\activate            # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --port 8000
```

Open **http://127.0.0.1:8000/** for the web page: drag in files or a whole folder, type a key, click **Extract values**, and see every value with where it was found. You can filter the results and download them as CSV or JSON.

API docs (Swagger UI) are at **http://127.0.0.1:8000/docs**.

```bash
curl -F "files=@data.json" -F "files=@invoice.pdf" -F "files=@notes.txt" -F "key=email" \
     http://127.0.0.1:8000/extract
```

## API

### `POST /extract` (multipart/form-data)

| Field | Required | Description |
|---|---|---|
| `files` | yes | 1–1000 files, any type. Repeat the field for each file. |
| `key` | yes | Key to look up. Several keys at once: comma-separated (`name,email`). |
| `include_empty` | no (default `true`) | `false` returns only the files that had a match. |

Example response:

```json
{
  "summary": {
    "keys": ["email"],
    "total_files": 3,
    "files_with_matches": 3,
    "files_with_errors": 0,
    "total_matches": {"email": 3},
    "upload_read_ms": 0.4,
    "processing_ms": 21.7,
    "elapsed_ms": 22.1
  },
  "results": [
    {"file": "data.json", "type": "json", "size_bytes": 52, "error": null, "elapsed_ms": 0.1,
     "matches": {"email": [{"value": "a@x.com", "location": "$.user.email"}]}},
    {"file": "invoice.pdf", "type": "pdf", "size_bytes": 612, "error": null, "elapsed_ms": 3.2,
     "matches": {"email": [{"value": "b@x.com", "location": "page 1, line 2"}]}},
    {"file": "notes.txt", "type": "txt", "size_bytes": 40, "error": null, "elapsed_ms": 0.1,
     "matches": {"email": [{"value": "c@x.com", "location": "line 2"}]}}
  ]
}
```

Results come back **in the same order the files were sent**. A file that can't be parsed gets an `error` message, and the rest of the request still succeeds.

### Other endpoints
- `GET /health` reports status, worker count and the file limit.
- `GET /supported-types` lists which formats are parsed structurally.

## How a key is matched

Key matching ignores case, spaces, `_`, `-` and `.`, so `first name` matches `First_Name`, `first-name` and `firstName`.

| File type | How the value is found | `location` looks like |
|---|---|---|
| JSON, JSON Lines, YAML, TOML | Every occurrence of the key at **any depth**. The value can be a string, number, list or object. | `$.users[2].email` |
| XML | Matching element tags (text, or a dict if it has children) and attributes | `/root/user[1]/email` |
| CSV, TSV, XLSX | A matching **column header** returns that column's values. A row like `email, a@x.com` (key/value layout) returns the cell beside the key. | `sheet Data, row 3, column email` |
| PDF | Form fields, plus `key: value` lines in each page's text | `page 2, line 7` |
| DOCX | `key: value` paragraphs, plus tables (as for CSV) | `paragraph line 4` / `table 1, row 2` |
| HTML | Visible text (scripts and styles skipped), table cells included | `line 12` |
| TXT, MD, LOG, INI, ENV, CFG, any other text | Lines like `key: value`, `key = value`, `key => value`, `key -> value`, `key \| value`, `key<TAB>value`, `- key: value` | `line 3` |
| No or unknown extension | Detected from content (PDF, DOCX, XLSX, JSON, XML, HTML, text) | |

Free-text rules:
- `name` does **not** match `username: x`. The key has to start the line, or follow 2+ spaces or a tab.
- Inline pairs split correctly: `Age: 30    City: Delhi` gives `age = 30` and `city = Delhi`.
- Malformed JSON, YAML, TOML or XML falls back to free-text scanning instead of failing.

## Performance design

The challenge asks for up to **1000 files per request with low latency**. The design for that:

1. **Parallel parsing across CPU cores.** Parsing (PDF, DOCX, XLSX) is CPU-bound, so it runs in a `ProcessPoolExecutor`, one process per core. Threads wouldn't help here because of Python's GIL.
2. **Batching.** Files are grouped into about 4 batches per worker (each capped at 4 MB). That spreads the load evenly without paying the inter-process cost per file.
3. **Warm workers at startup.** Each worker parses one tiny file of every type when it starts (`initializer`), and startup waits on a barrier until every worker is ready. Without this, the first request after a restart was **3–4× slower**: Windows starts worker processes lazily and slowly, and the parsing libraries load code on first use.
4. **Event loop stays free.** The async endpoint only reads uploads and waits on the pool, so `/health` and other requests stay responsive during a big job.
5. **Safe limits.** At most 1000 files, 50 MB per file, 1 GB per request, 20 keys, and 500 matches per key per file (the response marks `truncated_keys` when the cap is hit). XML is parsed with `defusedxml`, which blocks entity-expansion attacks.

Measured with `python -m scripts.benchmark` (1000 mixed files: JSON, TXT, CSV, YAML, XML, PDF, DOCX, XLSX, HTML; 4.4 MB total; 8-core Windows laptop):

| | Round trip (upload + parse + response) | Server processing |
|---|---|---|
| First request after startup | ~1.1 s | ~0.74 s |
| Following requests | ~0.9–1.0 s | ~0.65–0.74 s |

All 1000 files matched, 0 errors.

## Configuration (environment variables)

| Variable | Default |
|---|---|
| `MAX_FILES` | 1000 (cannot be raised above 1000) |
| `MAX_FILE_SIZE_MB` | 50 |
| `MAX_TOTAL_SIZE_MB` | 1024 |
| `MAX_KEYS` | 20 |
| `MAX_MATCHES_PER_KEY` | 500 |
| `WORKERS` | number of CPU cores (max 61 on Windows) |

## Troubleshooting: slow uploads on port 8000

Some antivirus suites (Kaspersky Web Anti-Virus, for example) scan HTTP traffic on common ports such as 8000 and 8080. On such a machine, an upload of 1000 small files to port 8000 took about 36 s, against 0.6 s on port 8001 with the identical server. If uploads are slow but `/health` is instant, run on another port:

```bash
uvicorn app.main:app --port 8001
python -m scripts.benchmark --url http://127.0.0.1:8001
```

## Tests

```bash
pytest
```

19 tests cover every format, key normalisation, nested JSON, inline text pairs, broken and binary files, content sniffing, `include_empty`, and the limit (1000 files accepted with order kept, 1001 rejected).

## Project layout

```
app/
  main.py         FastAPI app, upload limits, batching, worker pool
  extractors.py   one reader per file format + content sniffing (runs in workers)
  search.py       key normalisation, tree / text / table matching
  config.py       env-var settings
  samples.py      builders for sample files (tests, benchmark, worker warm-up)
tests/test_api.py
scripts/benchmark.py
```
