"""Command line: oabench generate | verify | may-read | embed | load | check | search | speed | fresh | run | deploy | ec2."""

import argparse
import json
import os
import sys
from pathlib import Path

from .generate import generate
from .oracle import Oracle, verify
from .world import PROFILES, SIZES


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="oabench")
    sub = p.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("generate", help="generate a corpus, its permission world, oracle and golden set")
    g.add_argument("--size", choices=sorted(SIZES), default="10k")
    g.add_argument("--seed", type=int, default=42)
    g.add_argument("--profile", choices=sorted(PROFILES), default="engine",
                   help="engine: access lists Hyland OpenArch stores (no Read deny); full: with deny entries")
    g.add_argument("--long", action="store_true", help="add large documents, up to a whole book (see long.py)")
    g.add_argument("--out", type=Path, help="output folder (default data/<profile>-<size>-s<seed>[-long])")
    v = sub.add_parser("verify", help="check checksums and the oracle against the permission rule")
    v.add_argument("data", type=Path)
    m = sub.add_parser("may-read", help="ask the oracle whether a user may read a document")
    m.add_argument("data", type=Path)
    m.add_argument("user")
    m.add_argument("doc")
    e = sub.add_parser("embed", help="compute the embeddings of a corpus once, with a local model")
    e.add_argument("data", type=Path)
    e.add_argument("--model", default="ai/mxbai-embed-large")
    e.add_argument("--url", default="http://localhost:12434/engines/v1", help="OpenAI-compatible model server")
    e.add_argument("--batch", type=int, default=64)
    e.add_argument("--force", action="store_true", help="embed the chunks again (gives new bytes)")
    ec = sub.add_parser("embed-check", help="embed a sample again and compare with the stored vectors")
    ec.add_argument("data", type=Path)
    ec.add_argument("--model", default="ai/mxbai-embed-large")
    ec.add_argument("--url", default="http://localhost:12434/engines/v1")
    for name, text in (("load", "load a corpus with its embeddings into Hyland OpenArch"),
                       ("check", "check a sample of document reads against the oracle"),
                       ("search", "permission correctness, quality and latency of every search path"),
                       ("speed", "search throughput and latency at 1, 8 and 32 concurrent users, and resources"),
                       ("fresh", "time to searchable for new, changed and deleted documents, idle and under load"),
                       ("limits", "engine limits for large documents: full text size, vectors per document, names")):
        c = sub.add_parser(name, help=text)
        c.add_argument("data", type=Path)
        c.add_argument("--run", type=Path, required=True, help="run folder of 'deploy up'")
        c.add_argument("--workers", type=int, default=16, help="parallel requests")
        if name in ("search", "speed", "fresh"):
            c.add_argument("--out", default=f"{name}.json", help="report file name in the run folder")
        if name == "load":
            c.add_argument("--resume", action="store_true", help="continue a stopped load from its journal")
            c.add_argument("--body-text", action="store_true",
                           help="also write the text the App for OpenArch way, so HXQL full-text covers the body")
        if name == "limits":
            c.add_argument("--out", default="limits.json", help="report file name in the run folder")
            c.add_argument("--max-text", type=int, default=32_000_000, help="largest full text to try, characters")
            c.add_argument("--max-vectors", type=int, default=20_000, help="most vectors in one document to try")
        if name == "fresh":
            c.add_argument("--changes", type=int, default=50, help="probe documents per condition")
            c.add_argument("--parallel", type=int, default=4, help="probes at a time")
            c.add_argument("--body-text", action="store_true", help="write probe and batch text the App way")
        if name == "search":
            c.add_argument("--vector-hits", type=int, default=50, help="chunks asked for per vector search")
    b = sub.add_parser("erb", help="fetch the pinned EnterpriseRAG-Bench files and build a corpus with a seeded "
                                     "permission layer")
    b.add_argument("--docs", type=int, help="documents to keep: every gold document plus a seeded sample (default all)")
    b.add_argument("--seed", type=int, default=42)
    b.add_argument("--cache", type=Path, default=Path("data/erb-cache"), help="folder for the downloaded files")
    b.add_argument("--out", type=Path, help="output folder (default data/erb-<size>-s<seed>)")
    r = sub.add_parser("run", help="full local run: deploy, load, check, search, speed, stop and wipe")
    r.add_argument("data", type=Path)
    r.add_argument("--run", type=Path, required=True, help="new, empty run folder")
    r.add_argument("--settings", default="defaults")
    r.add_argument("--port", type=int, default=8090)
    r.add_argument("--workers", type=int, default=16, help="load workers")
    r.add_argument("--speed-seconds", type=int, default=20, help="seconds per path and level")
    r.add_argument("--keep", action="store_true", help="leave the deployment running")
    r.add_argument("--body-text", action="store_true",
                   help="also load the text the App for OpenArch way, so HXQL full-text covers the body")
    d = sub.add_parser("deploy", help="start or stop the reference deployment of Hyland OpenArch")
    dsub = d.add_subparsers(dest="action", required=True)
    du = dsub.add_parser("up", help="write the users file and start the deployment")
    du.add_argument("--data", type=Path, required=True, help="corpus folder (users and groups)")
    du.add_argument("--run", type=Path, required=True, help="run folder")
    du.add_argument("--settings", default="defaults", help="settings file in deploy/settings or deploy/settings/experiments")
    du.add_argument("--port", type=int, default=8090)
    dd = dsub.add_parser("down", help="stop the deployment")
    dd.add_argument("--run", type=Path, required=True)
    dd.add_argument("--wipe", action="store_true", help="also remove the data volumes")
    x = sub.add_parser("ec2", help="EC2 environment: plan, up, run, status, collect, down, leftovers")
    xsub = x.add_subparsers(dest="action", required=True)
    for name, text in (("plan", "machine image and cost estimate for deploy/ec2.env"),
                       ("up", "create the two machines (needs --yes after reading the plan)"),
                       ("run", "copy code and corpus, deploy on the benchmark machine, start the measures"),
                       ("status", "last lines of a run's log"), ("collect", "copy results and logs back"),
                       ("down", "collect with full logs if the machines run, then terminate them and delete what up created"),
                       ("leftovers", "every resource with the oabench tag in the region")):
        c = xsub.add_parser(name, help=text)
        c.add_argument("--dry-run", action="store_true", help="print the AWS commands, change nothing")
        if name not in ("plan", "leftovers"):
            c.add_argument("--env", type=Path, required=True, help="environment folder, for example results/ec2-a")
        if name == "up":
            c.add_argument("--name", required=True, help="tag value and name prefix of the resources")
            c.add_argument("--yes", action="store_true", help="create the machines after printing the plan")
        if name in ("run", "status"):
            c.add_argument("--run-name", required=True, help="run folder name on the machines")
        if name == "collect":
            c.add_argument("--full-logs", action="store_true",
                           help="also copy the full container logs (always done when a step failed)")
        if name == "run":
            c.add_argument("data", type=Path)
            c.add_argument("--settings", default="defaults")
            c.add_argument("--workers", type=int, default=16)
    a = p.parse_args(argv)

    if a.cmd == "embed":
        from . import embed
        meta_path = a.data / "embeddings" / embed.slug(a.model) / "meta.json"
        if meta_path.exists() and not a.force:
            meta = embed.compute_questions(a.data, a.model, a.url)  # chunks are kept: they may be loaded already
        else:
            meta = embed.compute(a.data, a.model, a.url, a.batch)
            meta = embed.compute_questions(a.data, a.model, a.url)
        print(json.dumps({k: meta[k] for k in ("model", "model_digest", "dim", "chunks", "compute_s", "chunks_per_s")},
                         indent=2))
        return 0
    if a.cmd == "embed-check":
        from . import embed
        report = embed.check(a.data, a.model, a.url)
        print(json.dumps(report, indent=2))
        ok = report["min_cosine"] >= 0.9999 and report["model_digest_now"] == report["model_digest_stored"]
        return 0 if ok else 1
    if a.cmd == "run":
        from . import bench
        summary = bench.run(a.data, a.run, a.settings, os.environ.get("OABENCH_USER_PASSWORD", "oabench-user"),
                            a.port, a.workers, a.speed_seconds, a.keep, body=a.body_text,
                            log=lambda m: print(m, file=sys.stderr, flush=True))
        print(json.dumps(summary, indent=2, sort_keys=True))
        return 0 if summary["result"] == "PASS" else 1
    if a.cmd in ("load", "check", "search", "speed", "fresh", "limits"):
        from . import engine
        url = json.loads((a.run / "deployment.json").read_text())["engine_url"]
        if a.cmd == "limits":
            from . import limits
            full = limits.measure(a.data, a.run, url, max_text=a.max_text, max_vectors=a.max_vectors, out=a.out,
                                  log=lambda m: print(m, file=sys.stderr, flush=True))
            print(json.dumps(full, indent=2, sort_keys=True))
            return 0
        if a.cmd == "fresh":
            from . import fresh
            full = fresh.measure(a.data, a.run, url, os.environ.get("OABENCH_USER_PASSWORD", "oabench-user"),
                                 changes=a.changes, parallel=a.parallel, batch_workers=a.workers, out=a.out,
                                 body=a.body_text,
                                 log=lambda m: print(m, file=sys.stderr, flush=True))
            print(json.dumps({k: full[k] for k in ("result", "refused", "timeouts", "conditions")}, indent=2,
                             sort_keys=True))
            return 0 if full["result"] == "PASS" else 1
        if a.cmd == "speed":
            from . import speed
            full = speed.measure(a.data, a.run, url, os.environ.get("OABENCH_USER_PASSWORD", "oabench-user"),
                                 out=a.out)
            print(json.dumps({k: full[k] for k in ("result", "refused", "paths", "index_sizes")}, indent=2, sort_keys=True))
            return 0 if full["result"] == "PASS" else 1
        if a.cmd == "search":
            from . import search
            # Latency here is measured at a fixed, low concurrency; the speed command covers higher ones.
            full = search.measure(a.data, a.run, url, os.environ.get("OABENCH_USER_PASSWORD", "oabench-user"),
                                  vector_hits=a.vector_hits, out=a.out)
            print(json.dumps({k: full[k] for k in ("result", "refused", "calls", "elapsed_s", "auth_overhead", "paths")}, indent=2,
                             sort_keys=True))
            return 0 if full["result"] == "PASS" else 1
        if a.cmd == "load":
            report = engine.load(a.data, a.run, url, a.workers, resume=a.resume, body=a.body_text,
                                 log=lambda m: print(m, file=sys.stderr, flush=True))
        else:
            full = engine.check(a.data, a.run, url, os.environ.get("OABENCH_USER_PASSWORD", "oabench-user"),
                                workers=a.workers)
            vi = full["vector_index"]
            report = {**full, "mismatches": len(full["mismatches"]),
                      "vector_index": {k: vi[k] for k in ("documents_with_extra_vectors",
                                                          "documents_with_missing_vectors")}}
        print(json.dumps(report, indent=2, sort_keys=True))
        if a.cmd == "load":
            return 0
        return 0 if not report["mismatches"] and not any(report["vector_index"].values()) else 1
    if a.cmd == "ec2":
        from . import ec2
        cfg = ec2.config()
        aws = ec2.Aws(cfg["REGION"], dry_run=a.dry_run)
        if a.action == "plan":
            print(json.dumps(ec2.plan(aws, cfg), indent=2, sort_keys=True))
        elif a.action == "up":
            print(json.dumps(ec2.plan(aws, cfg), indent=2, sort_keys=True))
            if not a.yes and not a.dry_run:
                print("Read the plan, then run again with --yes to create the machines.", file=sys.stderr)
                return 1
            state = ec2.up(aws, cfg, a.env, a.name)
            print(json.dumps(state["instances"], indent=2, sort_keys=True))
        elif a.action == "run":
            print(json.dumps(ec2.run(a.env, a.data, a.settings, a.run_name, a.workers), indent=2, sort_keys=True))
        elif a.action == "status":
            print(ec2.status(a.env, a.run_name))
        elif a.action == "collect":
            print(json.dumps(ec2.collect(a.env, aws, full_logs=a.full_logs).get("cost_so_far"), indent=2))
        elif a.action == "down":
            print(json.dumps(ec2.down(aws, a.env)["cost"], indent=2))
        else:
            left = ec2.leftovers(aws)
            print(json.dumps(left, indent=2))
            return 1 if any(left.values()) else 0
        return 0
    if a.cmd == "deploy":
        from . import deploy
        if a.action == "up":
            report = deploy.up(a.data, a.run, a.settings, a.port,
                               os.environ.get("OABENCH_USER_PASSWORD", "oabench-user"))
            print(json.dumps({k: report[k] for k in ("settings", "engine_url", "start_s", "machine")}, indent=2))
        else:
            deploy.down(a.run, a.wipe)
            print("stopped" + (" and wiped" if a.wipe else ""))
        return 0

    if a.cmd == "erb":
        import shutil
        import tempfile
        from . import erb
        tmp = Path(tempfile.mkdtemp(prefix="erb-", dir=a.cache.parent if a.cache.parent.exists() else None))
        manifest = erb.build(a.cache, tmp, a.seed, a.docs, log=lambda m: print(m, file=sys.stderr, flush=True))
        out = a.out or Path("data") / f"erb-{manifest['size']}-s{a.seed}"
        if out.exists():
            shutil.rmtree(tmp)
            print(f"{out} exists; remove it first", file=sys.stderr)
            return 1
        tmp.rename(out)
        print(json.dumps(manifest["counts"], indent=2))
        print(f"written to {out}")
        return 0
    if a.cmd == "generate":
        out = a.out or Path("data") / f"{a.profile}-{a.size}-s{a.seed}{'-long' if a.long else ''}"
        manifest = generate(a.seed, a.size, out, a.profile, long_docs=a.long)
        print(json.dumps({**manifest["counts"], **({"long": manifest["long"]} if "long" in manifest else {})},
                         indent=2))
        print(f"written to {out}")
        return 0
    if a.cmd == "verify":
        problems = verify(a.data)
        for line in problems[:50]:
            print(line)
        print("ok" if not problems else f"{len(problems)} problems")
        return 0 if not problems else 1
    print("yes" if Oracle(a.data).may_read(a.user, a.doc) else "no")
    return 0


if __name__ == "__main__":
    sys.exit(main())
