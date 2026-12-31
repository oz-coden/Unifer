"""Differential checks for persistent order, collision and equivalence semantics."""
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
import random
import sys
from types import MappingProxyType
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "extension/runtime" if (ROOT / "extension").exists() else ROOT
sys.path.insert(0, str(RUNTIME))
from unifer import Case, Collection, Distinct, Instance, TupleValue, equal
from numeric import Float32


def build(kind, keys):
    result = Collection(kind)
    for key in keys:
        result = result.put(key, key if kind == "Map" else None, equal)
    return result


class PersistentCollections(unittest.TestCase):
    def test_collisions_and_strict_keys(self):
        p = sys.hash_info.modulus
        keys = [0, p, 2*p, False, 1, True, -1, -2, -p]
        original = build("Map", keys)
        self.assertEqual(len(original), len(keys))
        other = original.remove(p, equal).put(0, "zero", equal).put(p, "p", equal)
        self.assertTrue(equal(tuple(original), tuple(keys), True))
        self.assertTrue(equal(tuple(other), tuple(keys[:1] + keys[2:] + [p]), True))
        for k, v in other.pairs:
            self.assertTrue(equal(v, "zero" if equal(k, 0) else "p" if equal(k, p) else k, True))
        self.assertIs(original.remove(42, equal), original)

    def test_cross_type_equality(self):
        values = [1, Fraction(1), Decimal(1), 1.0, Float32(1), Distinct("A", 1)]
        for a in values:
            for b in values:
                m = build("Map", [a]).put(b, "updated", equal)
                self.assertEqual(len(m), 1)
                self.assertTrue(equal(next(iter(m)), a, True))
                self.assertTrue(equal(m, build("Map", [b]).put(a, "updated", equal)))
                self.assertEqual(equal(build("Set", [a]), build("Set", [b]), True),
                                 equal(a, b, True))

    def test_structural_keys(self):
        def nested(x, order):
            fields = MappingProxyType({"id": [x], "colors": build("Set", order)})
            return TupleValue((Instance("Box", fields), Case("Option", "Some", (x,)),
                               build("Map", order)), ("a", "b", "c"))
        k = nested(1, [1, 2])
        same = nested(Fraction(1), [2, 1])
        different = nested(True, [2, 1])
        m = build("Set", [k, same, different])
        self.assertEqual(len(m), 2)
        self.assertTrue(m.contains(same, equal))
        self.assertFalse(m.remove(same, equal).contains(k, equal))
        self.assertTrue(m.contains(k, equal))

    def test_history_and_branching(self):
        rng = random.Random(91)
        for kind in ("Map", "Set"):
            state = Collection(kind)
            reference = {}
            history = []
            for i in range(3000):
                k = rng.randrange(-400, 400)
                if rng.randrange(3):
                    v = i if kind == "Map" else None
                    state = state.put(k, v, equal)
                    reference[k] = v
                else:
                    state = state.remove(k, equal)
                    reference.pop(k, None)
                if i % 131 == 0:
                    history.append((state, tuple(reference.items())))
                self.assertEqual(len(state), len(reference))
                self.assertEqual(state.contains(k, equal), k in reference)
            self.assertEqual(list(state.pairs), list(reference.items()))
            for old, expected in history:
                fork = old.put(500, None, equal)
                self.assertEqual(tuple(old.pairs), expected)
                self.assertEqual(tuple(fork.pairs), expected + ((500, None),))
            for key in state:
                state = state.remove(key, equal)
            self.assertEqual(len(state), 0)
            self.assertEqual(list(state.put(1, None, equal)), [1])

    def test_unique_keys_do_not_scan(self):
        comparisons = 0
        def compare(left, right):
            nonlocal comparisons
            comparisons += 1
            return equal(left, right)
        for kind in ("Map", "Set"):
            state = Collection(kind)
            for i in range(2000):
                state = state.put(i, None, compare)
            for i in range(2000):
                self.assertTrue(state.contains(i, compare))
        self.assertLessEqual(comparisons, 8000)
