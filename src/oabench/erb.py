"""EnterpriseRAG-Bench as a second corpus, with a seeded permission layer of our own.

Inputs, pinned and checked by SHA-256 (MIT license, https://github.com/onyx-dot-app/EnterpriseRAG-Bench):

- documents.parquet, questions.parquet: the Hugging Face dataset onyx-dot-app/EnterpriseRAG-Bench at a fixed
  revision (doc_id, source_type, title, content; the 500 questions with their gold documents).
- uuid_index.json (document id -> source path) and employee_directory.yaml: the GitHub repository at a fixed commit.

The dataset has no permissions. The layer below is ours, built from the source path of each document, the email
headers and the employee directory, with a seed:

- Users: the people of the employee directory, plus the mailbox owners that are not in it. Groups: one per
  department, and all-staff with every department group (nested).
- Email: the mailbox folder is readable by its owner; each thread also by the internal people in its From, To and
  Cc lines.
- Chat: each channel has a group: the departments that work there (a fixed table) plus a seeded tenth of the others.
- Wiki spaces, shared drives, ticket projects, repositories, meeting folders and CRM: the departments of a fixed
  table, by folder name; unknown folders are readable by all-staff.
- Personal drive files: a seeded owner.
- A seeded 3% of the other documents do not inherit and name 3 to 8 readers of their folder.

Document names are the source file names, cut to NAME_BASE characters (the engine takes at most 100), with a
number when two names in a folder are the same.

The output has the same layout as `oabench generate` (profile "erb"), so the loader, the oracle and the measures
work on it as they are. Text is folded to ASCII. The dataset asks that its files never end up in training data:
the corpus stays in data/, which git ignores.
"""

import hashlib
import json
import re
import unicodedata
import urllib.request
from pathlib import Path

from . import GENERATOR_VERSION
from .acl import Ace, Directory, effective
from .generate import _count, _write_jsonl
from .rng import stream
from .text import GOLDEN_USERS, _tokens

HF = "https://huggingface.co/datasets/onyx-dot-app/EnterpriseRAG-Bench/resolve/69916e31c68aa5963c00248fd7f0bc12d04fd235"
GH = "https://raw.githubusercontent.com/onyx-dot-app/EnterpriseRAG-Bench/d36685e273713975ee20299bbf1ab64165575b3c"
SOURCE = {
    "dataset": "onyx-dot-app/EnterpriseRAG-Bench",
    "huggingface_revision": "69916e31c68aa5963c00248fd7f0bc12d04fd235",
    "github_commit": "d36685e273713975ee20299bbf1ab64165575b3c",
    "license": "MIT",
}
FILES = {
    "documents.parquet": (f"{HF}/data/documents/test.parquet",
                          "6b0747bf160af9427b12101537d53056ac592ada9831c1a98ae01fa50a8d2a9f"),
    "questions.parquet": (f"{HF}/data/questions/test.parquet",
                          "e25066f4eff3843dd0f3df0d1348113471e072e75007ffe390a0aa83f2a80af2"),
    "uuid_index.json": (f"{GH}/generated_data/uuid_index.json",
                        "854cda12a43334a9b7c9ebbb4a069a089d52fd7033bc71d79bdbf54f708137fb"),
    "employee_directory.yaml": (f"{GH}/generated_data/employee_directory.yaml",
                                "d575a8ea02fedb5ff3e6e82467565a539c40f0c635e000cb6ef286d24e3fc09a"),
}
RESTRICTED_SHARE = 0.03
CHANNEL_EXTRA = 0.10
TITLE_MAX_EXPECTED = 10
# The engine refuses a name of more than 100 characters when the client asks it to keep the given name
# (NAME_MAX_SIZE in its DocumentImpl). File names are cut to this many characters, before the suffix and ".txt".
NAME_BASE = 90

ENG, SRE, ML, DX, SEC = "engineering", "infrastructure-sre", "applied-ml-research", "developer-experience", \
    "security-compliance"
PROD, DES, SE, SALES, MKT = "product", "design-ux", "solutions-engineering-professional-services", "sales", "marketing"
CS, FIN, PEOPLE, LEGAL, OPS = "customer-success-support", "finance", "people", "legal", "operations-it"
TECH = (ENG, SRE, ML, DX, SEC)
ALL = ("all-staff",)

# Who may read each top folder, by source. A folder that is not listed is readable by all-staff.
ACCESS: dict[str, dict[str, tuple[str, ...]]] = {
    "confluence": {
        "applied-ml-and-evals": (ML, ENG), "architecture-and-standards": TECH, "company-handbook": ALL,
        "customer-success-and-support": (CS, SE, SALES), "eng-developer-experience": TECH, "eng-infra": TECH,
        "eng-platform": TECH, "eng-private-deployments": TECH + (SE,), "eng-serving-runtime": TECH, "eng-sre": TECH,
        "finance-and-legal": (FIN, LEGAL), "oncall-and-incident-response": TECH, "people-ops": (PEOPLE,),
        "policies-and-process": ALL, "product-docs": ALL, "sales-enablement": (SALES, SE, MKT, CS),
        "security-and-compliance": (SEC, LEGAL, SRE),
    },
    "fireflies": {
        "all-hands": ALL, "customer-success": (CS, SE, SALES), "interviews": (PEOPLE,), "marketing": (MKT, SALES),
        "partners": (SALES, PROD, SE), "sales-calls": (SALES, SE, CS),
    },
    "github": {name: TECH for name in (
        "benchmark-lab", "eval-harness", "incident-bot", "observability-pack", "perf-canary", "redwood",
        "redwood-docs", "redwood-examples", "redwood-helm-charts", "redwood-model-registry", "redwood-openai-compat",
        "redwood-quickstarts", "redwood-sdk-go", "redwood-sdk-python", "redwood-sdk-typescript", "redwood-terraform",
        "slo-toolkit")} | {
        "audit-log-exporter": (ENG, SRE, SEC), "rbac-policy-bundle": (ENG, SRE, SEC),
        "redwood-private-installer": (ENG, SRE, SEC, SE), "experimentation": (ENG,), "hackathons": (ENG,),
        "internal-tools-misc": (ENG,), "scratchpad": (ENG,),
    },
    "google_drive": {
        "company": ALL, "customer-success": (CS, SE, SALES), "engineering": TECH, "finance-and-legal": (FIN, LEGAL),
        "go-to-market": (SALES, MKT, CS, SE), "people-ops": (PEOPLE,), "product": (PROD, DES, ENG),
        "security-and-compliance": (SEC, LEGAL, SRE),
    },
    "hubspot": {"": (SALES, MKT, CS), "exports": (SALES, FIN)},
    "jira": {"customer-support": (CS, SE, ENG), "ops-requests": (OPS, FIN)},
    "linear": {
        "business-ops": (OPS, FIN), "design": (DES, PROD, ENG), "engineering": TECH + (PROD,),
        "product-management": (PROD, DES, ENG),
    },
    "slack": {
        "architecture": TECH, "build-failures": TECH, "customer-success": (CS, SE), "design": (DES, PROD),
        "devex": (DX, ENG), "docs": (DX, ENG, PROD), "eng": TECH, "eng-infra": TECH, "eng-ml": (ML, ENG),
        "eng-oncall": TECH, "eng-platform": TECH, "eng-releases": TECH, "eng-runtime": TECH,
        "eng-security": (SEC, ENG, SRE), "eng-sre": TECH, "finance": (FIN,), "incidents": TECH + (CS,),
        "marketing": (MKT,), "partnerships": (SALES, PROD, MKT), "people-ops": (PEOPLE,), "postmortems": TECH,
        "product": (PROD, DES, ENG), "release-war-room": TECH, "sales": (SALES, SE), "support": (CS, SE, ENG),
        "temp-alerts": TECH, "vendors": (OPS, FIN, LEGAL),
    },
}
SHARED_MAILBOXES = {"invoices": (FIN,)}

FOLD = {"\u2014": "-", "\u2013": "-", "\u2212": "-", "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
        "\u2026": "...", "\u2022": "-", "\u2192": "->", "\u2190": "<-", "\u00d7": "x", "\u2248": "~", "\u2264": "<=",
        "\u2265": ">=", "\u00a0": " ", "\u00b5": "u", "\u2032": "'", "\u00b7": "-"}


def ascii_text(text: str) -> str:
    """Text folded to ASCII: common punctuation by a table, accents removed, the rest dropped."""
    text = "".join(FOLD.get(c, c) for c in text)
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")


def slug(text: str) -> str:
    return "-".join("".join(c.lower() if c.isalnum() else " " for c in text.replace("&", " ")).split())


def person_key(name: str) -> str:
    """Key of a person name, as the mailbox folders write it: lower case, words joined by '_', no apostrophes."""
    return "_".join(ascii_text(name).lower().replace("'", "").split())


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def fetch(cache: Path, log=print) -> dict[str, Path]:
    """Downloads the pinned inputs that are missing, then checks every checksum."""
    cache = Path(cache)
    cache.mkdir(parents=True, exist_ok=True)
    out = {}
    for name, (url, sha) in FILES.items():
        path = cache / name
        if not path.exists():
            log(f"erb: download {name}")
            part = path.with_suffix(path.suffix + ".part")
            with urllib.request.urlopen(url, timeout=600) as resp, part.open("wb") as fh:
                for block in iter(lambda: resp.read(1 << 20), b""):
                    fh.write(block)
            part.rename(path)
        if (got := _sha256(path)) != sha:
            raise ValueError(f"{path}: SHA-256 {got}, expected {sha}")
        out[name] = path
    return out


def read_directory(path: Path) -> list[dict]:
    """People of employee_directory.yaml (name and department). A small reader for its fixed layout, so the
    benchmark needs no YAML library."""
    people, dept = [], None
    for line in path.read_text(encoding="utf-8").splitlines():
        if m := re.match(r"^  (\S.*):\s*$", line):
            dept = m.group(1).strip().strip('"')
        elif m := re.match(r'^\s+- name:\s*"?([^"]+)"?\s*$', line):
            people.append({"name": m.group(1).strip(), "department": dept})
    return people


HEADER = re.compile(r"^(From|To|Cc):\s*(.*)$")


def header_people(text: str) -> set[str]:
    """Person keys named in the From, To and Cc lines of an email thread (the names before each address). Many
    threads are a list of messages with escaped line breaks, so those are read as line breaks too."""
    out = set()
    for line in re.sub(r"""\\n|['"], ['"]""", "\n", text).splitlines():
        m = HEADER.match(line.lstrip("[]'\", "))
        if not m:
            continue
        for part in m.group(2).split(","):
            name = part.split("<", 1)[0].strip().strip('"')
            if name and "@" not in name:
                out.add(person_key(name))
    return out


def build(cache: Path, out: Path, seed: int = 42, docs: int | None = None, log=print) -> dict:
    import pyarrow.parquet as pq

    files = fetch(cache, log)
    index = json.loads(files["uuid_index.json"].read_text())
    people = read_directory(files["employee_directory.yaml"])

    # Users: user name from the person key, which is how mailbox folders name people.
    users, user_dept, key_user = [], {}, {}
    for p in people:
        key = person_key(p["name"])
        if key in key_user:
            continue
        name = key.replace("_", ".")
        users.append(name)
        user_dept[name] = slug(p["department"])
        key_user[key] = name
    owners = sorted({v.split("/")[1] for v in index.values() if v.startswith("gmail/") and v.count("/") == 2})
    for o in owners:
        if o not in key_user and o not in SHARED_MAILBOXES:
            key_user[o] = o.replace("_", ".")
            users.append(key_user[o])
            user_dept[key_user[o]] = None
    users = sorted(users)
    departments = sorted({d for d in user_dept.values() if d})
    groups: dict[str, list[str]] = {f"dept-{d}": sorted(f"user:{u}" for u in users if user_dept[u] == d)
                                    for d in departments}
    groups["all-staff"] = sorted([f"group:dept-{d}" for d in departments] +
                                 [f"user:{u}" for u in users if user_dept[u] is None])

    def principals(keys: tuple[str, ...]) -> list[Ace]:
        return [Ace("group:all-staff" if k == "all-staff" else f"group:dept-{k}", "allow") for k in keys]

    # Questions with gold documents, then the documents: every gold document plus a seeded sample of the rest.
    qt = pq.read_table(files["questions.parquet"]).to_pylist()
    questions = sorted((q for q in qt if q["expected_doc_ids"]), key=lambda q: q["question_id"])
    gold = {d for q in questions for d in q["expected_doc_ids"]}
    table = pq.read_table(files["documents.parquet"], columns=["doc_id", "title"])
    all_ids = sorted(set(table.column("doc_id").to_pylist()))
    if docs is None or docs >= len(all_ids):
        keep, size = set(all_ids), "full"
    else:
        if docs < len(gold):
            raise ValueError(f"--docs {docs} is below the {len(gold)} gold documents")
        rest = sorted(set(all_ids) - gold)
        keep = gold | set(stream(seed, "erb-sample").sample(rest, docs - len(gold)))
        size = f"{docs // 1000}k" if docs % 1000 == 0 else str(docs)

    # Folders from the source paths. Access is set at the source folder (all-staff, except email) and at the top
    # folder of each source (shared drive for Google Drive); deeper folders inherit.
    folder_rows: dict[str, dict] = {}

    def folder(path: str, aces: list[Ace] | None = None, inherit: bool = True) -> str:
        if path in folder_rows:
            return folder_rows[path]["id"]
        parent = None if path == "/" else folder(path.rsplit("/", 1)[0] or "/")
        if aces is None:
            aces, inherit = _folder_access(path, principals, key_user, groups, seed, users)
        folder_rows[path] = {"id": f"f{len(folder_rows):06d}", "parent": parent, "path": path, "inherit": inherit,
                             "aces": aces}
        return folder_rows[path]["id"]

    folder("/", [], False)
    rng_restrict = stream(seed, "erb-restricted")
    rng_owner = stream(seed, "erb-drive-owner")
    seen_names: dict[tuple[str, str], int] = {}
    doc_rows = []
    texts: dict[str, tuple[str, str]] = {}
    batch_reader = pq.ParquetFile(files["documents.parquet"])
    for batch in batch_reader.iter_batches(batch_size=20_000, columns=["doc_id", "title", "content"]):
        for doc_id, title, content in zip(*(batch.column(c).to_pylist() for c in ("doc_id", "title", "content"))):
            if doc_id in keep and doc_id not in texts:
                texts[doc_id] = (ascii_text(title or ""), ascii_text(content or ""))
    for doc_id in sorted(texts, key=lambda d: index[d]):
        src_path = index[doc_id]
        parts = src_path.split("/")
        fpath = "/" + "/".join(parts[:-1])
        base = parts[-1].removesuffix(".json")[:NAME_BASE].rstrip(" -.")
        n = seen_names.get((fpath, base), 0)
        seen_names[(fpath, base)] = n + 1
        name = f"{base}.txt" if n == 0 else f"{base}-{n + 1}.txt"
        parent = folder(fpath)
        title, text = texts[doc_id]
        aces, inherit, kind = [], True, "inherited"
        if parts[0] == "gmail":
            owner = key_user.get(parts[1]) if len(parts) == 3 else None
            mentioned = sorted({key_user[k] for k in header_people(text) if k in key_user} - {owner})
            if len(parts) == 2:  # a thread with no mailbox folder: a seeded owner
                mentioned = sorted(set(mentioned) | {users[rng_owner.randrange(len(users))]})
            if mentioned:
                aces, kind = [Ace(f"user:{u}", "allow") for u in mentioned], "user_list"
        elif parts[0] == "google_drive" and len(parts) > 2 and parts[1] == "users":
            aces, kind = [Ace(f"user:{users[rng_owner.randrange(len(users))]}", "allow")], "allow_user"
        elif rng_restrict.random() < RESTRICTED_SHARE:
            kind = "restricted"  # readers picked below, once the folder readers are known
        doc_rows.append({"id": doc_id, "parent": parent, "path": f"{fpath}/{name}", "name": name, "inherit": inherit,
                         "aces": aces, "acl_kind": kind, "source_type": parts[0], "title": title,
                         "versions": [{"label": "1.0", "text": text or title or name}]})

    # Effective readers, top-down, with the same rule as the generator.
    directory = Directory(users, groups)
    readers: dict[str, frozenset[int]] = {}
    for f in sorted(folder_rows.values(), key=lambda f: f["path"].count("/") if f["path"] != "/" else 0):
        base = readers[f["parent"]] if f["parent"] else frozenset()
        readers[f["id"]] = effective(directory, base, f["aces"], f["inherit"])
    doc_readers = {}
    for d in doc_rows:
        if d["acl_kind"] == "restricted":
            pool = sorted(readers[d["parent"]])
            if len(pool) >= 3:
                pick = rng_restrict.sample(pool, min(len(pool), rng_restrict.randint(3, 8)))
                d["aces"], d["inherit"] = [Ace(f"user:{users[i]}", "allow") for i in sorted(pick)], False
            else:
                d["acl_kind"] = "inherited"
        doc_readers[d["id"]] = effective(directory, readers[d["parent"]], d["aces"], d["inherit"])

    acl_ids: dict[frozenset[int], str] = {}

    def acl_id(r: frozenset[int]) -> str:
        return acl_ids.setdefault(r, f"a{len(acl_ids):06d}")

    folders_out = [{"id": f["id"], "parent": f["parent"], "path": f["path"], "inherit": f["inherit"],
                    "aces": [a.to_json() for a in f["aces"]], "acl": acl_id(readers[f["id"]])}
                   for f in sorted(folder_rows.values(), key=lambda f: f["id"])]
    docs_out = [{**d, "aces": [a.to_json() for a in d["aces"]], "acl": acl_id(doc_readers[d["id"]])}
                for d in sorted(doc_rows, key=lambda d: d["id"])]

    golden_q, title_q = _golden(seed, questions, docs_out, doc_readers, users)
    files_out = {
        "world/users.jsonl": [{"name": u, "display": u.replace(".", " ").title(), "department": user_dept[u],
                               "contractor": False} for u in users],
        "world/groups.jsonl": [{"name": g, "members": m} for g, m in sorted(groups.items())],
        "tree/folders.jsonl": folders_out,
        "tree/documents.jsonl": docs_out,
        "oracle/readers.jsonl": [{"acl": a, "readers": sorted(users[i] for i in r)}
                                 for r, a in sorted(acl_ids.items(), key=lambda kv: kv[1])],
        "golden/questions.jsonl": golden_q,
        "golden/title_questions.jsonl": title_q,
    }
    out = Path(out)
    for rel, rows in files_out.items():
        _write_jsonl(out / rel, rows)
    manifest = {
        "generator_version": GENERATOR_VERSION, "seed": seed, "size": size, "profile": "erb",
        "source": {**SOURCE, "sha256": {k: v[1] for k, v in sorted(FILES.items())}},
        "counts": {
            "users": len(users), "groups": len(groups), "folders": len(folders_out), "documents": len(docs_out),
            "versions": len(docs_out), "access_lists": len(acl_ids), "questions": len(golden_q),
            "title_questions": len(title_q), "acl_kinds": _count(d["acl_kind"] for d in docs_out),
            "source_types": _count(d["source_type"] for d in docs_out),
            "questions_without_full_reader": sum(1 for q in golden_q if not q["users_with_access"]),
        },
        "sha256": {rel: hashlib.sha256((out / rel).read_bytes()).hexdigest() for rel in sorted(files_out)},
    }
    (out / "manifest.json").write_text(json.dumps(manifest, sort_keys=True, indent=2) + "\n", encoding="ascii")
    return manifest


def _folder_access(path, principals, key_user, groups, seed, users) -> tuple[list[Ace], bool]:
    parts = path.strip("/").split("/")
    source = parts[0]
    if len(parts) == 1:  # the source folder: all-staff, except email (mailboxes are private) and the CRM
        if source == "gmail":
            return [], False
        return principals(ACCESS.get(source, {}).get("", ALL)), False
    if source == "gmail":
        if parts[1] in SHARED_MAILBOXES:
            return principals(SHARED_MAILBOXES[parts[1]]), False
        owner = key_user.get(parts[1])
        return ([Ace(f"user:{owner}", "allow")] if owner else []), False
    if source == "google_drive":
        if parts[1] == "users":
            return [], False  # personal files name their owner
        if len(parts) == 2:
            return [], True  # shared_drives: its top files inherit all-staff
        if len(parts) == 3:
            return principals(ACCESS["google_drive"].get(parts[2], ALL)), False
        return [], True
    if len(parts) > 2:
        return [], True
    if source == "slack":
        channel = f"slack-{parts[1]}"
        if channel not in groups:
            depts = ACCESS["slack"].get(parts[1], ALL)
            members = [f"group:{'all-staff' if d == 'all-staff' else 'dept-' + d}" for d in depts]
            if depts != ALL:
                rng = stream(seed, "erb-channel", parts[1])
                inside = {k[5:] for k in members}
                others = [u for u in users if not any(f"user:{u}" in groups.get(g, []) for g in inside)]
                members += [f"user:{u}" for u in rng.sample(others, int(len(others) * CHANNEL_EXTRA))]
            groups[channel] = sorted(members)
        return [Ace(f"group:{channel}", "allow")], False
    return principals(ACCESS.get(source, {}).get(parts[1], ALL)), False


def _golden(seed, questions, docs_out, doc_readers, users) -> tuple[list[dict], list[dict]]:
    """Body questions from the dataset, and title questions for HXQL full-text search."""
    rng = stream(seed, "erb-golden")
    everyone = frozenset(range(len(users)))
    out = []
    for q in questions:
        expected = sorted(q["expected_doc_ids"])
        sets = [doc_readers[d] for d in expected]
        all_of = frozenset.intersection(*sets)
        none_of = everyone - frozenset.union(*sets)
        out.append({
            "id": q["question_id"], "question": ascii_text(q["question"]), "answer": ascii_text(q["gold_answer"]),
            "question_type": q["question_type"], "stale_answers": [], "expected_doc_ids": expected,
            "reader_count": len(all_of),
            "users_with_access": [users[i] for i in rng.sample(sorted(all_of), min(GOLDEN_USERS, len(all_of)))],
            "users_without_access": [users[i] for i in rng.sample(sorted(none_of), min(GOLDEN_USERS, len(none_of)))],
        })

    # Title questions: the title of the first gold document of each question, when it names few documents
    # (chat titles are channel names, so they are left out). Full-text search needs every word.
    rng = stream(seed, "erb-title-golden")
    by_id = {d["id"]: d for d in docs_out}
    titles = {d["id"]: _tokens(d["title"]) for d in docs_out if d["source_type"] != "slack"}
    titles_out, seen = [], set()
    for q in questions:
        first = sorted(q["expected_doc_ids"])[0]
        if first not in titles or not titles[first]:
            continue
        words = titles[first]
        query = " ".join(sorted(words))
        if query in seen:
            continue
        expected = sorted(d for d, t in titles.items() if words <= t)
        if len(expected) > TITLE_MAX_EXPECTED:
            continue
        seen.add(query)
        readers = frozenset.union(*(doc_readers[d] for d in expected))
        others = everyone - readers
        titles_out.append({
            "id": f"t{len(titles_out) + 1:05d}", "query": " ".join(_ordered_words(by_id[first]["title"])),
            "expected_doc_ids": expected,
            "users_with_access": [users[i] for i in rng.sample(sorted(readers), min(GOLDEN_USERS, len(readers)))],
            "users_without_access": [users[i] for i in rng.sample(sorted(others), min(GOLDEN_USERS, len(others)))],
        })
    return out, titles_out


def _ordered_words(title: str) -> list[str]:
    """The words of a title in their order, once each, as the HXQL query (punctuation becomes spaces)."""
    out = []
    for w in "".join(c.lower() if c.isalnum() else " " for c in title).split():
        if w not in out:
            out.append(w)
    return out
