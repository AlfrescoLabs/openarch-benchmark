"""Search quality metrics for questions with one right document."""

import math


def ranking(ranks: list[int | None], top: int = 10) -> dict:
    """`ranks` holds the 1-based rank of the right document per search, or None when it is not in the top results.
    Returns hit rate at 1, 5 and `top` (recall with one right document), MRR and nDCG."""
    n = len(ranks)
    if not n:
        return {"searches": 0}
    hit = lambda k: round(sum(1 for r in ranks if r is not None and r <= k) / n, 4)
    return {
        "searches": n,
        "hit@1": hit(1), "hit@5": hit(5), f"hit@{top}": hit(top),
        "mrr": round(sum(1 / r for r in ranks if r is not None) / n, 4),
        "ndcg": round(sum(1 / math.log2(r + 1) for r in ranks if r is not None) / n, 4),
    }
