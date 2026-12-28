"""One full local run: start a fresh deployment, load, check, search, speed, time to searchable, stop and wipe.

Every step writes its own report into the run folder; summary.json collects the headline numbers.
"""

import json
import subprocess
import time
from pathlib import Path

from . import deploy, engine, fresh, search, speed


def _per_million_chars(data: Path, sizes: dict) -> dict:
    """Index size per million characters of text (every version of every document)."""
    from .oracle import _rows
    chars = sum(len(v["text"]) for d in _rows(data / "tree/documents.jsonl") for v in d["versions"])
    os_ = sizes.get("opensearch", {})
    parts = {"vectors": os_.get("nuxeo_embeddings", {}).get("bytes", 0), "documents": os_.get("nuxeo", {}).get("bytes", 0),
             "mongodb": sizes.get("mongodb", {}).get("storage_bytes", 0)}
    return {"chars": chars, **{k: round(v / max(chars, 1) * 1e6) for k, v in parts.items()}}


def run(data: Path, run_dir: Path, settings: str, user_password: str, port: int = 8090, workers: int = 8,
        speed_seconds: int = 20, keep: bool = False, log=print, body: bool = False) -> dict:
    data, run_dir = Path(data), Path(run_dir)
    if run_dir.exists() and any(run_dir.iterdir()):
        raise RuntimeError(f"{run_dir} is not empty; use a new run folder")
    started = time.monotonic()
    log(f"deploy up ({settings})")
    dep = deploy.up(data, run_dir, settings, port, user_password)
    url = dep["engine_url"]
    try:
        log("load")
        with speed.Sampler() as sampler:
            ld = engine.load(data, run_dir, url, workers, body=body)
        ld["resources"] = sampler.summary()
        (run_dir / "load.json").write_text(json.dumps(ld, indent=2, sort_keys=True) + "\n")
        log("check")
        ck = engine.check(data, run_dir, url, user_password, workers=workers)
        log("search")
        se = search.measure(data, run_dir, url, user_password)
        log("speed")
        sp = speed.measure(data, run_dir, url, user_password, seconds=speed_seconds)
        # Last: its probe and batch documents live in their own folder, but they still add to the index.
        log("fresh")
        fr = fresh.measure(data, run_dir, url, user_password, batch_workers=workers, log=log, body=body)
    except BaseException:
        logs = run_dir / "container-logs"
        logs.mkdir(exist_ok=True)
        for svc in ("openarch", "mongodb", "opensearch"):
            out = subprocess.run(["docker", "logs", "--tail", "2000", f"{deploy.PROJECT}-{svc}-1"],
                                 capture_output=True, text=True)
            (logs / f"{svc}.log").write_text(out.stdout + out.stderr)
        raise
    finally:
        if not keep:
            log("deploy down --wipe")
            deploy.down(run_dir, wipe=True)
    summary = {
        "settings": settings, "text_mode": ld["text_mode"], "corpus": json.loads((data / "manifest.json").read_text())["counts"],
        "start_s": dep["start_s"],
        "load": {k: ld[k] for k in ("timings", "documents_per_s", "new_versions_per_s")},
        "load_resources": ld["resources"],
        "check": {"pairs": ck["pairs"], "mismatches": len(ck["mismatches"]),
                  **{k: ck["vector_index"][k] for k in ("documents_with_extra_vectors",
                                                       "documents_with_missing_vectors")}},
        "search": {p: {"leaks": v["leaks"], "misses": v["misses"], "refused": v["refused"], "private": v["private"],
                       "quality_readers": v["quality_readers"], "latency": v["latency"]}
                   for p, v in se["paths"].items()},
        "auth_overhead": se["auth_overhead"],
        "speed": {path: {lv: {k: v[k] for k in ("per_s", "p50_ms", "p95_ms", "p99_ms", "refused", "client_processes", "resources")}
                         for lv, v in pv["levels"].items()} for path, pv in sp["paths"].items()},
        "index_sizes": sp["index_sizes"],
        "index_bytes_per_million_chars": _per_million_chars(data, sp["index_sizes"]),
        "fresh": {cond: {"delays": v["delays"], **({"background": v["background"]} if "background" in v else {})}
                  for cond, v in fr["conditions"].items()},
        "result": "PASS" if (se["result"] == sp["result"] == fr["result"] == "PASS" and not ck["mismatches"])
                  else "FAIL",
        "total_s": round(time.monotonic() - started, 1),
    }
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
    return summary
