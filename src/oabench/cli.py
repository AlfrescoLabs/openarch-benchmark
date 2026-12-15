"""Command line: oabench generate | verify | may-read."""

import argparse
import json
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
    g.add_argument("--out", type=Path, help="output folder (default data/<profile>-<size>-s<seed>)")
    v = sub.add_parser("verify", help="check checksums and the oracle against the permission rule")
    v.add_argument("data", type=Path)
    m = sub.add_parser("may-read", help="ask the oracle whether a user may read a document")
    m.add_argument("data", type=Path)
    m.add_argument("user")
    m.add_argument("doc")
    a = p.parse_args(argv)

    if a.cmd == "generate":
        out = a.out or Path("data") / f"{a.profile}-{a.size}-s{a.seed}"
        manifest = generate(a.seed, a.size, out, a.profile)
        print(json.dumps(manifest["counts"], indent=2))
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
