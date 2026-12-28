from oabench import long
from oabench.generate import generate
from oabench.text import write_texts
from oabench.world import build


def test_counts():
    assert long.counts(1_000) == {"10p": 10, "100p": 3, "book": 3}
    assert long.counts(1_000_000) == {"10p": 10_000, "100p": 1_000, "book": 300}


def test_grow_places_each_fact_once_at_its_depth():
    w = build(42, "1k")
    texts, facts = write_texts(w)
    grown = long.grow(w, texts, facts)
    assert {g["tier"] for g in grown.values()} == set(long.TIERS)
    for doc_id, info in grown.items():
        text = texts[doc_id][0]
        lo, hi, _, _ = long.TIERS[info["tier"]]
        assert lo * 0.95 <= len(text) <= hi * 1.05
        assert text.isascii()
        for i, depth in info["depths"].items():
            s = facts[i]["sentence"]
            assert text.count(s) == 1
            assert abs(text.find(s) / len(text) - long.DEPTHS[depth]) < 0.03


def test_generate_long_keeps_the_rest(tmp_path):
    plain = generate(42, "1k", tmp_path / "plain")
    grown = generate(42, "1k", tmp_path / "long", long_docs=True)
    for rel in ("world/users.jsonl", "world/groups.jsonl", "tree/folders.jsonl", "oracle/readers.jsonl",
                "golden/title_questions.jsonl"):
        assert plain["sha256"][rel] == grown["sha256"][rel], rel
    assert "long" not in plain and grown["long"]["documents"] == {"100p": 3, "10p": 10, "book": 3}
    import json
    qs = [json.loads(l) for l in (tmp_path / "long/golden/questions.jsonl").open()]
    tagged = [q for q in qs if "size_tier" in q]
    w = build(42, "1k")
    texts, facts = write_texts(w)
    expected = sum(len(g["depths"]) for g in long.grow(w, texts, facts).values())
    assert len(tagged) == expected
    assert len({(q["expected_doc_ids"][0], q["question"]) for q in tagged}) == expected
    assert {q["depth"] for q in tagged} == set(long.DEPTHS)
    again = generate(42, "1k", tmp_path / "again", long_docs=True)
    assert again["sha256"] == grown["sha256"]
