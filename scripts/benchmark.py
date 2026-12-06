"""Send N mixed-type files (json, txt, csv, yaml, xml, pdf, docx, xlsx, html) to a running server.

Usage:  python -m scripts.benchmark [--url http://127.0.0.1:8000] [--files 1000] [--runs 3]
"""
import argparse
import statistics
import time

import httpx

from app.samples import mixed_files


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--files", type=int, default=1000)
    ap.add_argument("--runs", type=int, default=3)
    args = ap.parse_args()

    files = mixed_files(args.files)
    size_kb = sum(len(d) for _, d in files) / 1024
    print(f"{len(files)} files, {size_kb:,.0f} KB total")

    totals = []
    with httpx.Client(timeout=120) as client:
        for run in range(1, args.runs + 1):
            t = time.perf_counter()
            r = client.post(
                f"{args.url}/extract",
                files=[("files", (n, d)) for n, d in files],
                data={"key": "email", "include_empty": "false"},
            )
            wall = (time.perf_counter() - t) * 1000
            r.raise_for_status()
            s = r.json()["summary"]
            totals.append(wall)
            print(
                f"run {run}: round-trip {wall:,.0f} ms | server processing {s['processing_ms']:,.0f} ms"
                f" | matched {s['files_with_matches']}/{s['total_files']} | errors {s['files_with_errors']}"
            )
    print(f"median round-trip: {statistics.median(totals):,.0f} ms")


if __name__ == "__main__":
    main()
