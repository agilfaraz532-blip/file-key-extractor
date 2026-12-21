"""FastAPI app: upload up to 1000 files + a key, get that key's values from every file."""
from __future__ import annotations

import asyncio
import multiprocessing
import time
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

from . import config
from .extractors import READERS, process_batch, wait_all, warmup

STATIC_DIR = Path(__file__).parent / "static"
BATCH_BYTES = 4 * 1024 * 1024  # keep each IPC payload modest so big files don't stall a batch


def _new_pool() -> ProcessPoolExecutor:
    """Start every worker and warm its parsers before serving, so request #1 is as fast as #100.
    Workers start lazily and slowly on Windows; the barrier makes sure all of them are up."""
    pool = ProcessPoolExecutor(max_workers=config.WORKERS, initializer=warmup)
    with multiprocessing.Manager() as manager:
        barrier = manager.Barrier(config.WORKERS)
        list(pool.map(wait_all, [barrier] * config.WORKERS))
    return pool


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.pool = await asyncio.to_thread(_new_pool)
    yield
    app.state.pool.shutdown(cancel_futures=True)


app = FastAPI(
    title="File Key Extractor",
    description="Upload up to 1000 files of any type plus a key; get that key's values from every file.",
    version="1.0.0",
    lifespan=lifespan,
)


def _parse_keys(raw: str) -> list[str]:
    keys = list(dict.fromkeys(k.strip() for k in raw.split(",") if k.strip()))
    if not keys:
        raise HTTPException(400, "key must not be empty")
    if len(keys) > config.MAX_KEYS:
        raise HTTPException(400, f"at most {config.MAX_KEYS} keys per request")
    return keys


def _make_batches(items: list[tuple[int, str, bytes]]) -> list[list[tuple[int, str, bytes]]]:
    # ~4 batches per worker balances load without paying IPC per file.
    per_batch = max(1, -(-len(items) // (config.WORKERS * 4)))
    batches, cur, cur_bytes = [], [], 0
    for item in items:
        if cur and (len(cur) >= per_batch or cur_bytes + len(item[2]) > BATCH_BYTES):
            batches.append(cur)
            cur, cur_bytes = [], 0
        cur.append(item)
        cur_bytes += len(item[2])
    if cur:
        batches.append(cur)
    return batches


@app.get("/", include_in_schema=False)
async def home():
    """Web page for uploading files and viewing results."""
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/favicon.svg", include_in_schema=False)
@app.get("/favicon.ico", include_in_schema=False)  # browsers ask for this by default
async def favicon():
    return FileResponse(STATIC_DIR / "favicon.svg", media_type="image/svg+xml")


@app.get("/health")
async def health():
    return {"status": "ok", "workers": config.WORKERS, "max_files": config.MAX_FILES}


@app.get("/supported-types")
async def supported_types():
    return {
        "structured": sorted(READERS),
        "plain_text": "any other text file (txt, md, log, ini, cfg, env, properties, ...) is scanned for key: value lines",
        "detected_by_content": "files without a known extension are sniffed (PDF, DOCX, XLSX, JSON, XML, HTML, text)",
    }


@app.post("/extract")
async def extract(
    request: Request,
    files: list[UploadFile] = File(..., description="1 to 1000 files of any type"),
    key: str = Form(..., description="Key to look up. Several keys: comma-separated, e.g. name,email"),
    include_empty: bool = Form(True, description="Include files where nothing matched"),
):
    started = time.perf_counter()
    keys = _parse_keys(key)

    if len(files) > config.MAX_FILES:
        raise HTTPException(413, f"at most {config.MAX_FILES} files per request, got {len(files)}")

    max_file = config.MAX_FILE_SIZE_MB * 1024 * 1024
    max_total = config.MAX_TOTAL_SIZE_MB * 1024 * 1024
    items: list[tuple[int, str, bytes]] = []
    total = 0
    for i, f in enumerate(files):
        data = await f.read()
        if len(data) > max_file:
            raise HTTPException(413, f"{f.filename} is larger than {config.MAX_FILE_SIZE_MB} MB")
        total += len(data)
        if total > max_total:
            raise HTTPException(413, f"total upload is larger than {config.MAX_TOTAL_SIZE_MB} MB")
        items.append((i, f.filename or f"file_{i + 1}", data))
        await f.close()
    read_ms = (time.perf_counter() - started) * 1000

    loop = asyncio.get_running_loop()
    pool: ProcessPoolExecutor = request.app.state.pool
    try:
        done = await asyncio.gather(*(
            loop.run_in_executor(pool, process_batch, b, keys, config.MAX_MATCHES_PER_KEY)
            for b in _make_batches(items)
        ))
    except BrokenProcessPool:
        # A worker died (e.g. out of memory on a pathological file). Replace the pool.
        request.app.state.pool = await asyncio.to_thread(_new_pool)
        raise HTTPException(500, "a parser process crashed; please retry")

    results = [r for _, r in sorted((pair for batch in done for pair in batch), key=lambda p: p[0])]
    matched = [r for r in results if any(r["matches"].values())]
    summary = {
        "keys": keys,
        "total_files": len(results),
        "files_with_matches": len(matched),
        "files_with_errors": sum(1 for r in results if r["error"]),
        "total_matches": {k: sum(len(r["matches"][k]) for r in results) for k in keys},
        "upload_read_ms": round(read_ms, 1),
        "processing_ms": round((time.perf_counter() - started) * 1000 - read_ms, 1),
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
    }
    return {"summary": summary, "results": results if include_empty else matched}
