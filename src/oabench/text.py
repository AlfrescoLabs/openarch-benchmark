"""Document text with known facts, and the golden set built from those facts.

Each project has a fixed list of facts (budget per quarter, supplier, go-live date, ...). Each fact is written in
exactly one document of the project, so a question about it has exactly one right document. Other documents of the
project mention the project but not the fact, so they are realistic distractors. Some documents have an older
version with a different value: the right answer is the value of the latest version.
"""

from dataclasses import dataclass

from . import words
from .rng import stream
from .world import World

VERSIONED_FACT_SHARE = 0.25
VERSIONED_PLAIN_SHARE = 0.15
GOLDEN_MAX = 2_000
GOLDEN_USERS = 3


@dataclass(slots=True)
class Fact:
    attribute: str
    scope: str  # quarter, or "" when the attribute has no scope
    sentence: str
    question: str


FACT_TEMPLATES = {
    "budget": ("The approved budget for {p} in {s} is {v}.", "What is the approved budget for {p} in {s}?"),
    "headcount": ("{p} needs {v} people in {s}.", "How many people does {p} need in {s}?"),
    "go_live": ("{p} is planned to go live on {v}.", "When is {p} planned to go live?"),
    "supplier": ("The main supplier for {p} is {v}.", "Who is the main supplier for {p}?"),
    "contract": ("The framework contract for {p} has the number {v}.", "What is the framework contract number for {p}?"),
    "site": ("The pilot for {p} runs at the {v} site.", "At which site does the pilot for {p} run?"),
    "risk": ("The current risk level of {p} is {v}.", "What is the current risk level of {p}?"),
    "reviewer": ("{v} owns the review of {p}.", "Who owns the review of {p}?"),
}

FACT_KEYS = (
    [("budget", q) for q in words.QUARTERS]
    + [("headcount", q) for q in words.QUARTERS[:2]]
    + [(a, "") for a in ("go_live", "supplier", "contract", "site", "risk", "reviewer")]
)


def _value(rng, attribute: str, world: World) -> str:
    match attribute:
        case "budget":
            return f"{rng.randint(10, 900) * 1000:,} EUR"
        case "headcount":
            return str(rng.randint(2, 40))
        case "go_live":
            return f"{rng.randint(1, 28)} {rng.choice(words.MONTHS)} 2027"
        case "supplier":
            return rng.choice(words.SUPPLIERS)
        case "contract":
            return f"CN-{rng.randint(10000, 99999)}"
        case "site":
            return rng.choice(words.SITES)
        case "risk":
            return rng.choice(words.RISK_LEVELS)
        case "reviewer":
            return rng.choice(world.users).display
    raise ValueError(attribute)


def _filler(rng, template: str, doc, displays: list[str], about: str) -> str:
    team = f"the {doc.department} team" if rng.random() < 0.5 else f"the {about} team"
    sentence = template.format(
        team=team, topic=doc.topic, person=rng.choice(displays), weekday=rng.choice(words.WEEKDAYS), project=about)
    return sentence[0].upper() + sentence[1:]


def _render(rng, doc, people: dict[str, str], version: int, fact_sentences: list[str]) -> str:
    about = doc.project or doc.department
    displays = list(people.values())
    title = doc.name.removesuffix(".txt")
    header = (f"{title}\n\n{doc.doc_type} for {about} ({doc.department}). Author: {people[doc.author]}. "
              f"Version {version}.0.")
    # Each template at most once per document, so the text does not repeat itself.
    templates = rng.sample(words.FILLER, len(words.FILLER))
    sizes = [rng.randint(2, 4) for _ in range(rng.randint(2, 4))]
    paragraphs, k = [], 0
    for n in sizes:
        paragraphs.append([_filler(rng, t, doc, displays, about) for t in templates[k:k + n]])
        k += n
    paragraphs = [p for p in paragraphs if p]  # more sentences asked for than templates exist
    for s in fact_sentences:
        para = rng.choice(paragraphs)
        para.insert(rng.randint(0, len(para)), s)
    return header + "\n\n" + "\n\n".join(" ".join(p) for p in paragraphs) + "\n"


def write_texts(world: World):
    """Returns (texts, facts): texts maps document id -> list of version texts (oldest first); facts is a list of
    golden fact records."""
    rng = stream(world.seed, "facts")
    docs = {d.node.id: d for d in world.documents}
    placed: dict[str, list[dict]] = {}
    facts: list[dict] = []
    for project in world.projects:
        if not project.documents:
            continue
        targets = rng.sample(project.documents, min(len(FACT_KEYS), len(project.documents)))
        for (attribute, scope), doc_id in zip(FACT_KEYS, targets):
            value = _value(rng, attribute, world)
            stale = None
            if rng.random() < VERSIONED_FACT_SHARE:
                stale = value
                while stale == value:
                    stale = _value(rng, attribute, world)
            sentence, question = FACT_TEMPLATES[attribute]
            fmt = {"p": project.codename, "s": scope}
            record = {
                "project": project.codename, "attribute": attribute, "scope": scope, "document": doc_id,
                "question": question.format(**fmt), "answer": value, "stale_answer": stale,
                "sentence": sentence.format(v=value, **fmt),
                "stale_sentence": sentence.format(v=stale, **fmt) if stale else None,
            }
            placed.setdefault(doc_id, []).append(record)
            facts.append(record)

    people = {u.name: u.display for u in world.users}
    texts: dict[str, list[str]] = {}
    for doc_id, doc in docs.items():
        trng = stream(world.seed, "text", doc_id)
        mine = placed.get(doc_id, [])
        if any(f["stale_answer"] for f in mine):
            old = [f["stale_sentence"] or f["sentence"] for f in mine]
            versions = [_render(trng, doc, people, 1, old), _render(trng, doc, people, 2, [f["sentence"] for f in mine])]
        elif not mine and trng.random() < VERSIONED_PLAIN_SHARE:
            versions = [_render(trng, doc, people, 1, []), _render(trng, doc, people, 2, [])]
        else:
            versions = [_render(trng, doc, people, 1, [f["sentence"] for f in mine])]
        texts[doc_id] = versions
    return texts, facts


def golden(world: World, facts: list[dict]) -> list[dict]:
    """Questions with one right document, and per question a sample of users who may read it and who may not."""
    rng = stream(world.seed, "golden")
    docs = {d.node.id: d for d in world.documents}
    n = min(len(facts), max(50, len(world.documents) // 20), GOLDEN_MAX)
    users = world.directory.users
    out = []
    for i, f in enumerate(sorted(rng.sample(facts, n), key=lambda f: f["document"] + f["attribute"] + f["scope"])):
        readers = sorted(docs[f["document"]].node.readers)
        others = sorted(set(range(len(users))) - set(readers))
        out.append({
            "id": f"q{i + 1:05d}",
            "question": f["question"],
            "answer": f["answer"],
            "stale_answers": [f["stale_answer"]] if f["stale_answer"] else [],
            "expected_doc_ids": [f["document"]],
            "reader_count": len(readers),
            "users_with_access": [users[j] for j in rng.sample(readers, min(GOLDEN_USERS, len(readers)))],
            "users_without_access": [users[j] for j in rng.sample(others, min(GOLDEN_USERS, len(others)))],
        })
    return out


def _tokens(text: str) -> frozenset[str]:
    return frozenset("".join(c.lower() if c.isalnum() else " " for c in text).split())


def title_golden(world: World) -> list[dict]:
    """Title questions for HXQL full-text search, which covers names, titles and descriptions. Each query is the words
    of one title without its number (document type, project or department, topic). The right documents are every
    document whose title holds all those words, because full-text search needs every word."""
    rng = stream(world.seed, "title-golden")
    titles = {d.node.id: _tokens(d.name.removesuffix(".txt")) for d in world.documents}
    groups: dict[str, list[str]] = {}
    for d in world.documents:
        groups.setdefault(f"{d.doc_type} {d.project or d.department} {d.topic}", []).append(d.node.id)
    keys = sorted(groups)
    n = min(len(keys), max(50, len(world.documents) // 20), GOLDEN_MAX)
    users = world.directory.users
    docs = {d.node.id: d for d in world.documents}
    out = []
    for i, query in enumerate(sorted(rng.sample(keys, n))):
        words = _tokens(query)
        expected = sorted(doc for doc, t in titles.items() if words <= t)
        readers = sorted(set().union(*(docs[d].node.readers for d in expected)))
        others = sorted(set(range(len(users))) - set(readers))
        out.append({
            "id": f"t{i + 1:05d}",
            "query": query,
            "expected_doc_ids": expected,
            "users_with_access": [users[j] for j in rng.sample(readers, min(GOLDEN_USERS, len(readers)))],
            "users_without_access": [users[j] for j in rng.sample(others, min(GOLDEN_USERS, len(others)))],
        })
    return out
