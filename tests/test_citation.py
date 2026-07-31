"""Tests for shared/citation.py -- the citation-coverage validator that
gates pipeline/stages/load.py. See that module's docstring for the
OCR-confusion context these tests are built around.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from shared.citation import amount_needed_normalization, amount_in_snippet, check_coverage


class TestPassingCase:
    def test_plain_comma_formatted_amount(self):
        snippet = (
            "The statement of assets and liabilities reflects cash and cash "
            "equivalents balance of Kshs.186,627 as disclosed in Note 10."
        )
        covered, missing = check_coverage(["186627"], snippet)
        assert covered
        assert missing == []

    def test_multiple_amounts_all_present(self):
        snippet = (
            "The Ministry of Education records indicate that a total of "
            "Kshs.3,320,777 was disbursed, against Kshs.2,695,927 recorded "
            "by the school, resulting in a variance of Kshs.624,850."
        )
        covered, missing = check_coverage(["2695927", "3320777", "624850"], snippet)
        assert covered
        assert missing == []

    def test_empty_amounts_is_vacuously_covered(self):
        # Non-monetary findings (e.g. "no textbook inventory register")
        # carry no amounts at all -- nothing to check, should pass.
        covered, missing = check_coverage([], "The school did not have a risk management policy.")
        assert covered
        assert missing == []


class TestMidParagraphGap:
    """The real bug this validator exists to catch: a quote that starts
    mid-paragraph and skips the sentence stating one of its own amounts."""

    def test_amount_missing_from_snippet_entirely(self):
        # Real case from the corpus (Aremiet Mixed 2023, pre-fix): the
        # finding's amounts_kes correctly includes 414800, but the stored
        # quote only captured the second sentence.
        snippet = (
            "Review of the school fund bank account revealed that only "
            "Kshs.141,500 was banked during the year under audit resulting "
            "in an unexplained shortfall of Kshs.273,300"
        )
        covered, missing = check_coverage(["414800", "141500", "273300"], snippet)
        assert not covered
        assert missing == ["414800"]

    def test_all_amounts_missing(self):
        snippet = "Management did not provide revenue ledger and related schedules to support the balance."
        covered, missing = check_coverage(["1294000"], snippet)
        assert not covered
        assert missing == ["1294000"]


class TestOcrNormalizationOnly:
    """Cases that only pass because of OCR-confusion normalization -- proves
    the validator tolerates real noise instead of just being stricter."""

    def test_period_used_as_thousands_separator(self):
        # Real case (Isiolo Barracks 2023 table): "1,482.827" instead of
        # "1,482,827" -- a period standing in for a comma.
        snippet = "Variance (Kshs) 1,482.827"
        assert amount_in_snippet("1482827", snippet)

    def test_g_misread_as_8(self):
        # Real case (Merti Secondary 2021): "013200970g" for "0132009708".
        snippet = "3 Name of Bank: ABSA Account Nurnber: 013200970g"
        assert amount_in_snippet("0132009708", snippet)

    def test_capital_s_misread_as_5(self):
        # Real case (Isiolo Boys 2021): "Kshs.S,144,724" for 5,144,724.
        snippet = "reflects school fund Income-other receipts of Kshs.S,144,724 as disclosed"
        assert amount_in_snippet("5144724", snippet)

    def test_l_and_capital_i_misread_as_1(self):
        # Real case (Dadachabasa 2025): "l0l I 1203000206" for a bank
        # account number -- same digit-confusion family as amounts.
        snippet = "AccountNo: l0l I 1203000206"
        assert amount_in_snippet("10111203000206", snippet)

    def test_apostrophe_noise_mid_number(self):
        # Real case (Waso 2021): "Kshs.'l ,909,750" for 1,909,750.
        snippet = "Included in the amount is Kshs.'l ,909,750 in respect of infrastructure grant"
        assert amount_in_snippet("1909750", snippet)

    def test_negative_variance_amount(self):
        snippet = "resulting in an over-utilization of Kshs.239,600 against budget"
        assert amount_in_snippet("-239600", snippet)

    def test_short_amount_requires_exact_token_not_substring(self):
        # A short amount ("0") must not match just because it's a substring
        # of an unrelated larger number nearby.
        snippet = "The statement reflects a balance of Kshs.10,500 for the period."
        assert not amount_in_snippet("0", snippet)
        assert amount_in_snippet("10500", snippet)


class TestNeedsNormalizationFlag:
    def test_clean_match_does_not_need_normalization(self):
        snippet = "reflects cash and cash equivalents balance of Kshs.186,627"
        assert amount_needed_normalization(["186627"], snippet) is False

    def test_ocr_noisy_match_needed_normalization(self):
        snippet = "Account Nurnber: 013200970g"
        assert amount_needed_normalization(["0132009708"], snippet) is True

    def test_uncovered_amount_is_not_flagged_as_needing_normalization(self):
        # amount_needed_normalization is only meaningful once coverage
        # actually passes; an uncovered amount should report False, not
        # raise or claim "needed normalization" for something that's still
        # missing.
        snippet = "no relevant figures here"
        assert amount_needed_normalization(["999999"], snippet) is False


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
