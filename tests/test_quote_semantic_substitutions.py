"""Adversarial quotation checks: high character similarity is not verbatim support.

Run with ``python -m unittest tests.test_quote_semantic_substitutions``.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from claimreg.corpus import find_quote  # noqa: E402


class SemanticSubstitutionTest(unittest.TestCase):
    SRC = ("The treatment increased serum concentrations in all enrolled patients during the "
           "twelve week study period.")

    def assert_rejected(self, quote, src=None):
        result = find_quote(src or self.SRC, quote, min_ratio=0.96)
        self.assertFalse(result["found"], result)
        return result

    def test_direction_substitution_is_rejected_at_high_similarity(self):
        # The old character-difference allowance accepted this at ratio .981.
        result = self.assert_rejected(self.SRC.replace("increased", "decreased"))
        self.assertTrue(result["located"], result)
        self.assertGreaterEqual(result["best_ratio"], 0.96)

    def test_negation_and_modality_substitutions_are_rejected(self):
        cases = [
            ("The treatment did not increase serum concentrations in all enrolled patients during the twelve week study period.",
             "The treatment did increase serum concentrations in all enrolled patients during the twelve week study period."),
            ("The treatment may increase serum concentrations in all enrolled patients during the twelve week study period.",
             "The treatment might increase serum concentrations in all enrolled patients during the twelve week study period."),
        ]
        for src, quote in cases:
            with self.subTest(quote=quote):
                self.assert_rejected(quote, src)

    def test_comparator_substitutions_are_rejected(self):
        src = "The mean value was greater than 5.4 units in all enrolled patients during the twelve week study period."
        for comparator in ("less than", "lower than", "at most"):
            with self.subTest(comparator=comparator):
                self.assert_rejected(src.replace("greater than", comparator), src)
        # Symbolic comparators must not disappear when punctuation is ignored.
        self.assert_rejected("The mean value was < 5.4 units in all enrolled patients during the twelve week study period.",
                             src.replace("greater than", ">"))

    def test_scope_substitution_is_rejected(self):
        src = "The treatment increased serum concentrations in selected patients during the twelve week study period."
        self.assert_rejected(src.replace("selected patients", "all patients"), src)
        self.assert_rejected(src.replace("selected patients", "some patients"), src)

    def test_word_suffix_and_digit_suffix_traps_are_rejected(self):
        self.assert_rejected(self.SRC.replace("increased", "increases"))
        self.assert_rejected(self.SRC.replace("twelve", "twelfth"))
        self.assert_rejected("Serum T4 concentrations increased substantially in all enrolled patients during the study period.",
                             "Serum T concentrations increased substantially in all enrolled patients during the study period.")
        # A numeric range attached to a unit is data, not a citation marker.
        self.assert_rejected("The observed AUC - 48h fell in all enrolled patients during the twelve week study period.",
                             "The observed AUC0-48h fell in all enrolled patients during the twelve week study period.")

    def test_digit_added_to_a_content_word_is_not_a_citation(self):
        src = "Compound Z2 increased serum concentrations in all enrolled patients during the twelve week study period."
        self.assert_rejected(src.replace("Z2", "Z"), src)

    def test_non_latin_symbols_cannot_be_substituted(self):
        self.assert_rejected("Alpha expression increased serum concentrations in all enrolled patients during the twelve week study period.",
                             "Beta expression increased serum concentrations in all enrolled patients during the twelve week study period.")
        self.assert_rejected("α expression increased serum concentrations in all enrolled patients during the twelve week study period.",
                             "β expression increased serum concentrations in all enrolled patients during the twelve week study period.")

    def test_digits_cannot_be_swapped_between_positions(self):
        src = "Mean residual volume rose from 1.6 to 5.4 units in all enrolled patients during the twelve week study period."
        self.assert_rejected(src.replace("1.6 to 5.4", "5.4 to 1.6"), src)


class NormalisationPreservedTest(unittest.TestCase):
    def assert_found(self, src, quote, method=None):
        result = find_quote(src, quote, min_ratio=0.96)
        self.assertTrue(result["found"], result)
        if method:
            self.assertEqual(result["method"], method, result)

    def test_citation_markers_and_unit_spacing_remain_harmless(self):
        src = ("Calcium carbonate reduced absorption in three crossover studies17,25 and one cohort study3 of "
               "adults, and the AUC0-48h fell by a fifth in the larger of the two groups that were studied.")
        quote = ("Calcium carbonate reduced absorption in three crossover studies and one cohort study of adults, "
                 "and the AUC 0-48h fell by a fifth in the larger of the two groups that were studied.")
        self.assert_found(src, quote, "fuzzy")

    def test_author_citation_marker_remains_harmless(self):
        src = ("The finding agreed with the earlier cohort study and was replicated by Smith et al.32 "
               "in all enrolled patients during the twelve week study period.")
        quote = src.replace("al.32", "al.")
        self.assert_found(src, quote, "fuzzy")

    def test_markup_and_escaped_superscript_remain_harmless(self):
        src = "Take it after drugs that interfere with absorption.<sup>23</sup> Then wait for the next dose."
        quote = "Take it after drugs that interfere with absorption.\\u00b2\\u00b3 Then wait for the next dose."
        self.assert_found(src, quote)


class EllipsisSegmentTest(unittest.TestCase):
    SRC = ("The treatment increased serum concentrations in all enrolled patients during the twelve week study period. "
           "The primary endpoint was measured at week twelve. "
           "Adverse events were similar between the treatment arms. "
           "No patient withdrew because of harm during the study.")

    def quote(self):
        final = self.SRC.split(". ")[-1]
        return ("The treatment increased serum concentrations in all enrolled patients ... "
                "The primary endpoint was measured at week twelve ... "
                "Adverse events were similar between the treatment arms ... " + final)

    def test_exact_ellipsis_segments_still_pass(self):
        result = find_quote(self.SRC, self.quote(), min_ratio=0.96)
        self.assertEqual((result["found"], result["method"]), (True, "segments"), result)

    def test_ellipsis_segments_must_remain_in_source_order(self):
        parts = self.quote().split(" ... ")
        reversed_quote = " ... ".join(reversed(parts))
        self.assertFalse(find_quote(self.SRC, reversed_quote, min_ratio=0.96)["found"])

    def test_ellipsis_fallback_preserves_comparison_symbols(self):
        src = ("Value A was < 10 units in every comparison group. "
               "The second measurement remained stable throughout the observation period. "
               "The third measurement was recorded after the intervention ended. "
               "The fourth measurement confirmed the overall pattern in all participants.")
        quote = src.replace("< 10", "> 10").replace(". ", " ... ")
        self.assertFalse(find_quote(src, quote, min_ratio=0.96)["found"])

    def test_layout_span_cannot_hide_long_substantive_gap(self):
        src = "Alpha beta gamma delta " + ("omitted substantive prose " * 12) + "omega sigma tau omega."
        self.assertFalse(find_quote(src, "Alpha beta gamma delta omega sigma tau omega", min_ratio=0.96)["found"])

    def test_content_substitution_in_an_ellipsis_segment_is_rejected(self):
        # Four segments allow one short, fuzzy-looking segment through the old
        # segments_partial path even though its predicate changes direction.
        cases = [
            ("increased", "decreased"),
            ("all enrolled patients", "some enrolled patients"),
            ("measured at week twelve", "measured after week twelve"),
            ("No patient withdrew", "No 2 patients withdrew"),
        ]
        for old, new in cases:
            with self.subTest(old=old, new=new):
                result = find_quote(self.SRC, self.quote().replace(old, new), min_ratio=0.96)
                self.assertFalse(result["found"], result)


if __name__ == "__main__":
    unittest.main()
