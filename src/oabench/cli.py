"""Command line: oabench generate | verify | may-read | load-alfresco | check-alfresco."""

import argparse
import json
import os
import sys
from pathlib import Path

from .generate import generate
from .oracle import Oracle, verify
from .world import SIZES


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="oabench")
    sub = p.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("generate", help="generate a corpus, its permission world, oracle and golden set")
    g.add_argument("--size", choices=sorted(SIZES), default="10k")
    g.add_argument("--seed", type=int, default=42)
    g.add_argument("--out", type=Path, help="output folder (default data/<size>-s<seed>)")
    v = sub.add_parser("verify", help="check checksums and the oracle against the permission rule")
    v.add_argument("data", type=Path)
    m = sub.add_parser("may-read", help="ask the oracle whether a user may read a document")
    m.add_argument("data", type=Path)
    m.add_argument("user")
    m.add_argument("doc")
    for name, text in (("load-alfresco", "load a corpus into Alfresco"),
                       ("check-alfresco", "check a sample of Alfresco permissions against the oracle"),
                       ("measure-permissions", "search as each test user and compare the results with the oracle")):
        c = sub.add_parser(name, help=text)
        c.add_argument("data", type=Path)
        c.add_argument("--setup", type=Path, required=True, help="openarch-app setup folder (admin login)")
        c.add_argument("--url", default="http://127.0.0.1", help="base URL of the proxy in front of Alfresco")
        c.add_argument("--state", type=Path, help="folder for node ids and reports (default results/alfresco-<data>)")
        c.add_argument("--workers", type=int, default=8)
    a = p.parse_args(argv)

    if a.cmd == "generate":
        out = a.out or Path("data") / f"{a.size}-s{a.seed}"
        manifest = generate(a.seed, a.size, out)
        print(json.dumps(manifest["counts"], indent=2))
        print(f"written to {out}")
        return 0
    if a.cmd == "verify":
        problems = verify(a.data)
        for line in problems[:50]:
            print(line)
        print("ok" if not problems else f"{len(problems)} problems")
        return 0 if not problems else 1
    if a.cmd == "measure-permissions":
        from . import alfresco, permissions
        state = a.state or Path("results") / f"alfresco-{a.data.name}"
        password = os.environ.get("OABENCH_USER_PASSWORD", "oabench-user")
        report = permissions.measure(a.data, state, a.url, alfresco.admin_from_setup(a.setup), password,
                                     workers=a.workers)
        summary = {k: report[k] for k in ("result", "questions", "calls", "elapsed_s", "per_path",
                                          "results_outside_corpus")}
        print(json.dumps(summary, indent=2, sort_keys=True))
        return 0 if report["result"] == "PASS" else 1
    if a.cmd in ("load-alfresco", "check-alfresco"):
        from . import alfresco
        state = a.state or Path("results") / f"alfresco-{a.data.name}"
        password = os.environ.get("OABENCH_USER_PASSWORD", "oabench-user")
        if a.cmd == "load-alfresco":
            user, admin_password = alfresco.admin_from_setup(a.setup)
            report = alfresco.load(a.data, state, alfresco.Client(a.url, user, admin_password), password, a.workers)
        else:
            report = alfresco.check(a.data, state, a.url, password, workers=a.workers)
            report = {"pairs": report["pairs"], "mismatches": len(report["mismatches"]),
                      "per_kind": report["per_kind"]}
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0
    print("yes" if Oracle(a.data).may_read(a.user, a.doc) else "no")
    return 0


if __name__ == "__main__":
    sys.exit(main())
