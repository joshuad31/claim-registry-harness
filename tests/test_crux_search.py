"""Tests for the depth-first arrangement search in crux and the crash-proof run logger.

The search replaces an exhaustive transversal enumeration (every arrangement built before the first
was returned), which took about 88 seconds on a six-unit theory.  These tests pin the three answers
T2 depends on: an arrangement is found, none exists (a definite FAIL), or the node budget ran out
(UNKNOWN).  The logger test pins that a closed console cannot kill a stage.
"""
from __future__ import annotations

import itertools
import random
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from claimreg.crux import _arrangement  # noqa: E402
from claimreg.runctx import RunContext  # noqa: E402


def theory(units: int, options_per_unit: int, *, violator: str = "", incompat=()) -> tuple[dict, dict]:
    th = {"hypothesis_id": "A1-H1", "constraint_violators": {}, "incompatibilities": list(incompat)}
    if violator:
        th["constraint_violators"] = {violator: ["C1"]}
    opts = {}
    for i in range(units):
        opts[f"U{i}"] = [
            {"option_id": f"O{i}-{j}", "witnesses": [f"w{i}-{j}"], "relation": "EQUIVALENT", "joint": False}
            for j in range(options_per_unit)
        ]
    return th, opts


def exhaustive_arrangement(th: dict, units: list[str], options: dict, incompat: set):
    """Independent small-case oracle: try every option tuple and validate its whole union."""
    pairs = {frozenset(p) for p in th.get("incompatibilities", [])} | set(incompat)
    for selection in itertools.product(*(options[u] for u in units)):
        ws = {w for o in selection for w in o["witnesses"]}
        if any(w in th.get("constraint_violators", {}) for w in ws):
            continue
        if any(len(pair) == 2 and pair <= ws for pair in pairs):
            continue
        return selection, ws
    return None


class ArrangementSearchTests(unittest.TestCase):
    def test_finds_an_arrangement_quickly(self):
        th, opts = theory(6, 12)
        start = time.perf_counter()
        res = _arrangement(th, list(opts), opts, set(), {"max_states": 3000})
        elapsed = time.perf_counter() - start
        self.assertTrue(res["found"])
        self.assertEqual(set(res["example"]), set(opts))
        self.assertLess(elapsed, 1.0, f"search took {elapsed:.3f}s")

    def test_constraint_violator_is_a_definite_no(self):
        th, opts = theory(2, 1, violator="w0-0")
        res = _arrangement(th, list(opts), opts, set(), {"max_states": 3000})
        self.assertFalse(res["found"])
        self.assertFalse(res["bounded"])

    def test_incompatible_pair_is_a_definite_no(self):
        th, opts = theory(2, 1, incompat=[["w0-0", "w1-0"]])
        res = _arrangement(th, list(opts), opts, set(), {"max_states": 3000})
        self.assertFalse(res["found"])
        self.assertFalse(res["bounded"])

    def test_incompatible_pair_inside_joint_option_is_rejected(self):
        for frozen in (False, True):
            with self.subTest(frozen=frozen):
                th, opts = theory(1, 1)
                opts["U0"][0].update(witnesses=["a", "b"], joint=True)
                incompat = set()
                if frozen:
                    th["incompatibilities"] = [["a", "b"]]
                else:
                    incompat = {frozenset(("a", "b"))}
                res = _arrangement(th, list(opts), opts, incompat, {"max_states": 3000})
                self.assertFalse(res["found"])
                self.assertFalse(res["bounded"])

    def test_backtracking_keeps_witness_used_by_an_earlier_option(self):
        th, opts = theory(3, 1)
        th["constraint_violators"] = {"dead": ["C1"]}
        opts["U0"][0]["witnesses"] = ["shared", "a"]
        opts["U1"] = [
            {"option_id": "O1-shared", "witnesses": ["shared", "b"], "joint": True},
            {"option_id": "O1-alone", "witnesses": ["z"], "joint": False},
        ]
        # Keep U1 second in the search order (U0 has one option; U1 and U2 have two).
        opts["U2"] = [
            {"option_id": "O2-q", "witnesses": ["q"], "joint": False},
            {"option_id": "O2-dead", "witnesses": ["dead"], "joint": False},
        ]
        incompat = {frozenset(("b", "q"))}
        res = _arrangement(th, list(opts), opts, incompat, {"max_states": 3000})
        self.assertTrue(res["found"])
        self.assertEqual(res["example"], {"U0": "O0-0", "U1": "O1-alone", "U2": "O2-q"})
        self.assertEqual(res["witnesses"], ["a", "q", "shared", "z"])

    def test_random_small_cases_match_exhaustive_oracle(self):
        rng = random.Random(20261115)
        pool = [f"w{i}" for i in range(5)]
        all_pairs = [frozenset(p) for p in itertools.combinations(pool, 2)]
        for case in range(300):
            units = [f"U{i}" for i in range(rng.randint(1, 4))]
            opts = {}
            for u in units:
                opts[u] = []
                for j in range(rng.randint(0, 3)):
                    ws = rng.sample(pool, rng.randint(0, 3))
                    opts[u].append({"option_id": f"{u}-O{j}", "witnesses": ws, "joint": len(ws) > 1})
            pairs = set(rng.sample(all_pairs, rng.randint(0, 6)))
            frozen = {p for p in pairs if rng.random() < 0.5}
            th = {
                "hypothesis_id": "H",
                "constraint_violators": {w: ["C1"] for w in pool if rng.random() < 0.15},
                "incompatibilities": [sorted(p) for p in frozen],
            }
            incompat = pairs - frozen
            expected = exhaustive_arrangement(th, units, opts, incompat)
            res = _arrangement(th, units, opts, incompat, {"max_states": 10000})
            with self.subTest(case=case, options=opts):
                self.assertEqual(res["found"], expected is not None)
                self.assertFalse(res.get("bounded"))
                if expected is not None:
                    self.assertEqual(set(res["example"]), set(units))
                    selected = []
                    for u in units:
                        selected.append(next(o for o in opts[u] if o["option_id"] == res["example"][u]))
                    self.assertEqual(res["witnesses"], sorted({w for o in selected for w in o["witnesses"]}))
                    self.assertTrue(all(o in opts[u] for u, o in zip(units, selected)))
                    ws = {w for o in selected for w in o["witnesses"]}
                    self.assertFalse(any(w in th["constraint_violators"] for w in ws))
                    self.assertFalse(any(len(p) == 2 and p <= ws for p in pairs))

    def test_node_budget_returns_bounded_not_fail(self):
        th, opts = theory(2, 2)
        res = _arrangement(th, list(opts), opts, set(), {"max_states": 1})
        self.assertFalse(res["found"])
        self.assertTrue(res["bounded"])

    def test_no_units_is_not_an_arrangement(self):
        res = _arrangement({"hypothesis_id": "H"}, [], {}, set(), {"max_states": 3000})
        self.assertFalse(res["found"])
        self.assertFalse(res["bounded"])


class LoggerTests(unittest.TestCase):
    def test_closed_console_does_not_raise_and_the_file_keeps_the_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = object.__new__(RunContext)
            ctx.run_dir = Path(tmp)
            ctx.quiet = False
            (Path(tmp) / "00_RUN-CONTROL").mkdir(parents=True, exist_ok=True)
            with mock.patch("builtins.print", side_effect=OSError("console gone")):
                ctx.log("progress line")          # must not raise
            log = (Path(tmp) / "00_RUN-CONTROL" / "run-log.txt").read_text(encoding="utf-8")
            self.assertIn("progress line", log)


if __name__ == "__main__":
    unittest.main()
