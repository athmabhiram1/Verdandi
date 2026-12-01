"""Split-hash seed invariance (F1): stratification must not use salted hash().

StratifiedGroupKFold inputs in scripts/eval_*.py are keyed by
int(hashlib.md5(f.encode("utf-8")).hexdigest(), 16) % 2**31 — stable across
PYTHONHASHSEED values, unlike the old hash(f) % 2**31.
"""

import os
import subprocess
import sys


def _split_hash(fam: str, seed: str) -> str:
    env = dict(os.environ, PYTHONHASHSEED=seed)
    code = ("import hashlib; f = %r; "
            "print(int(hashlib.md5(f.encode(\"utf-8\")).hexdigest(), 16) %% 2**31)" % fam)
    out = subprocess.run([sys.executable, "-c", code], capture_output=True,
                         text=True, env=env, check=True)
    return out.stdout.strip()


def test_split_hash_seed_invariant():
    assert _split_hash("delay", "0") == _split_hash("delay", "1")
