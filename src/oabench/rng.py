"""Seeded random streams.

Each part of the generator gets its own stream, derived from the seed and a name. Adding a new part does not
change the output of the others.
"""

import hashlib
import random


def stream(seed: int, *names: object) -> random.Random:
    key = ":".join([str(seed), *(str(n) for n in names)]).encode()
    return random.Random(int.from_bytes(hashlib.sha256(key).digest()[:8], "big"))
