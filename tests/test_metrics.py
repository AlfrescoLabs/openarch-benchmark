import math

from oabench.metrics import ranking


def test_ranking():
    m = ranking([1, 2, None, 10])
    assert m["searches"] == 4
    assert m["hit@1"] == 0.25 and m["hit@5"] == 0.5 and m["hit@10"] == 0.75
    assert m["mrr"] == round((1 + 0.5 + 0.1) / 4, 4)
    assert m["ndcg"] == round((1 + 1 / math.log2(3) + 1 / math.log2(11)) / 4, 4)
