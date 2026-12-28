"""Large documents: a seeded set of documents grows to fixed size tiers, with their facts at known depths.

Content management systems hold contracts, manuals, reports and books, not only short notes. With `generate --long`,
a seeded set of documents that hold a fact and have one version becomes long:

- 10p: about 10 pages (25 thousand characters), 1% of the documents, at least 10.
- 100p: about 100 pages (250 thousand characters), 0.1%, at least 3.
- book: 1 to 2 million characters, 0.03%, at least 3.

A long document keeps its header and its first paragraphs, then goes on in chapters of plain filler sentences that
state no fact. Its facts move to a known depth: start (5% of the text), middle (50%) or end (95%), in turn. Every fact
of a long document gets a golden question with its tier and depth, so search quality can be reported by both. The
other documents, the folders and the access lists do not change.
"""

from . import words
from .rng import stream

TIERS = {  # name -> (shortest, longest characters, share of documents, at least)
    "10p": (25_000, 25_000, 0.01, 10),
    "100p": (250_000, 250_000, 0.001, 3),
    "book": (1_000_000, 2_000_000, 0.0003, 3),
}
DEPTHS = {"start": 0.05, "middle": 0.5, "end": 0.95}
CHAPTER_PARAGRAPHS = 20

VERBS = ["checked", "updated", "discussed", "reviewed", "summarised", "closed", "reopened", "linked", "shared",
         "signed off"]
CLAUSES = ["no change was needed", "two comments are still open", "the owner will follow up",
           "the result is in the appendix", "the next check is in two weeks", "the scope stays the same",
           "a short note was added to the log", "the team agreed to keep the current wording",
           "the reference list was brought up to date", "one question went back to the author"]
STATES = ["is complete", "needs one more pass", "waits for input", "was moved to the next cycle",
          "is ready for review", "has a new owner", "is on hold for now"]
ADJECTIVES = ["first", "second", "main", "final", "open", "shared", "internal", "earlier", "later"]
SENTENCES = [
    "{person} {verb} the {topic} for {about} on {weekday}, and {clause}.",
    "In {month}, {team} {verb} {count} items of the {topic} and {clause}.",
    "Item {ref} of the {topic} {state}; {person} {verb} it with {other}.",
    "{team} {verb} the notes from session {ref}, and {clause}.",
    "The {adj} part of the {topic} {state}, and {person} {verb} the next draft.",
    "Section {ref} describes how the {topic} is kept, and {clause}.",
    "{person} and {other} {verb} the {adj} list for {about} in {month}.",
]


def _sentence(rng, doc, displays: list[str], about: str) -> str:
    s = rng.choice(SENTENCES).format(
        person=rng.choice(displays), other=rng.choice(displays), verb=rng.choice(VERBS), topic=doc.topic,
        about=about, weekday=rng.choice(words.WEEKDAYS), clause=rng.choice(CLAUSES), month=rng.choice(words.MONTHS),
        team=f"the {doc.department} team", count=rng.randint(2, 40), ref=rng.randint(100, 9999),
        state=rng.choice(STATES), adj=rng.choice(ADJECTIVES))
    return s[0].upper() + s[1:]


def _body(rng, doc, displays: list[str], about: str, chars: int) -> list[str]:
    """Paragraphs of 3 to 8 sentences, with a chapter heading every CHAPTER_PARAGRAPHS paragraphs."""
    out, size = [], 0
    while size < chars:
        if len(out) % (CHAPTER_PARAGRAPHS + 1) == 0:
            para = f"Chapter {len(out) // (CHAPTER_PARAGRAPHS + 1) + 1}"
        else:
            para = " ".join(_sentence(rng, doc, displays, about) for _ in range(rng.randint(3, 8)))
        out.append(para)
        size += len(para) + 2
    return out


def counts(documents: int) -> dict[str, int]:
    return {t: max(least, round(documents * share)) for t, (_, _, share, least) in TIERS.items()}


def grow(world, texts: dict[str, list[str]], facts: list[dict]) -> dict[str, dict]:
    """Makes the chosen documents long, in place in `texts`. Returns doc id -> {tier, chars, depths} where depths
    maps the index of each fact record in `facts` to its depth name."""
    rng = stream(world.seed, "long")
    by_doc: dict[str, list[int]] = {}
    for i, f in enumerate(facts):
        by_doc.setdefault(f["document"], []).append(i)
    candidates = sorted(d for d in by_doc if len(texts[d]) == 1)
    rng.shuffle(candidates)
    docs = {d.node.id: d for d in world.documents}
    displays = [u.display for u in world.users]
    out: dict[str, dict] = {}
    depth_names = list(DEPTHS)
    turn = 0
    for tier in ("book", "100p", "10p"):
        low, high, _, _ = TIERS[tier]
        for _ in range(counts(len(world.documents))[tier]):
            if not candidates:
                return out
            doc_id = candidates.pop()
            doc = docs[doc_id]
            about = doc.project or doc.department
            text = texts[doc_id][0]
            sentences = [facts[i]["sentence"] for i in by_doc[doc_id]]
            for s in sentences:
                text = text.replace(" " + s, "").replace(s + " ", "").replace(s, "")
            head = [p for p in text.rstrip("\n").split("\n\n") if p]
            body = _body(rng, doc, displays, about, rng.randint(low, high) - len(text))
            depths = {}
            paras = head + body
            ends, pos = [], 0
            for p in paras:
                pos += len(p) + 2
                ends.append(pos)
            for i, s in zip(by_doc[doc_id], sentences):
                depth = depth_names[turn % len(depth_names)]
                turn += 1
                depths[i] = depth
                # The first body paragraph that reaches the depth, as a share of all characters.
                target = DEPTHS[depth] * pos
                k = next((j for j in range(len(head), len(paras)) if ends[j] >= target), len(paras) - 1)
                if paras[k].startswith("Chapter "):
                    k = min(len(paras) - 1, k + 1)
                paras[k] = paras[k] + " " + s
            texts[doc_id] = ["\n\n".join(paras) + "\n"]
            out[doc_id] = {"tier": tier, "chars": len(texts[doc_id][0]), "depths": depths}
    return out


def tag_questions(world, questions: list[dict], facts: list[dict], long_docs: dict[str, dict],
                  users_per_question: int) -> list[dict]:
    """Adds tier and depth to the golden questions about long documents, and a question for every fact of a long
    document that the sample left out."""
    rng = stream(world.seed, "long-golden")
    users = world.directory.users
    docs = {d.node.id: d for d in world.documents}
    asked = {(q["expected_doc_ids"][0], q["question"]): q for q in questions}
    out = list(questions)
    for doc_id in sorted(long_docs):
        info = long_docs[doc_id]
        for i, depth in sorted(info["depths"].items()):
            f = facts[i]
            q = asked.get((doc_id, f["question"]))
            if q is None:
                readers = sorted(docs[doc_id].node.readers)
                others = sorted(set(range(len(users))) - set(readers))
                q = {"id": f"q{len(out) + 1:05d}", "question": f["question"], "answer": f["answer"],
                     "stale_answers": [], "expected_doc_ids": [doc_id], "reader_count": len(readers),
                     "users_with_access": [users[j] for j in rng.sample(readers, min(users_per_question, len(readers)))],
                     "users_without_access": [users[j] for j in rng.sample(others, min(users_per_question, len(others)))]}
                out.append(q)
            q["size_tier"], q["depth"] = info["tier"], depth
    return out
