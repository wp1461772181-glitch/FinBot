"""Reported figures come from the filing's own XBRL, never from prose."""

import unittest
from datetime import date

from app.xbrl_financials import as_payload, block_from_stored, collect, describe, reported_figures


def _payload(*entries, unit: str = "USD") -> dict:
    return {"cik": 320193, "taxonomy": "us-gaap", "tag": "Revenues", "units": {unit: list(entries)}}


def _entry(value: int, end: str, *, form: str = "10-K", filed: str = "2025-11-01", start: str | None = "2024-09-29") -> dict:
    return {"start": start, "end": end, "val": value, "accn": "0000320193-25-000001", "fy": 2025, "fp": "FY",
            "form": form, "filed": filed}


def _absent() -> Exception:
    """What the provider raises for a tag the company does not use: its error, caused by SEC's 404."""
    from urllib.error import HTTPError
    error = ValueError("SEC request failed")
    error.__cause__ = HTTPError("u", 404, "Not Found", None, None)
    return error


class ReportedFigureTests(unittest.TestCase):
    def test_only_the_figures_this_filing_reported_are_kept(self):
        payload = _payload(
            _entry(391_035_000_000, "2025-09-27"),
            _entry(383_285_000_000, "2024-09-28"),
            # Same fiscal year, but reported by a different filing.
            _entry(1, "2025-09-27", filed="2026-02-01"),
            _entry(2, "2025-09-27", form="10-Q"),
        )
        figures = reported_figures(payload, form="10-K", filed_at=date(2025, 11, 1))
        self.assertEqual([figure["value"] for figure in figures], [391_035_000_000, 383_285_000_000])

    def test_periods_are_newest_first_and_deduplicated(self):
        duplicate = _entry(10, "2024-09-28")
        payload = _payload(_entry(20, "2025-09-27"), duplicate, dict(duplicate))
        figures = reported_figures(payload, form="10-K", filed_at=date(2025, 11, 1), limit=5)
        self.assertEqual([figure["value"] for figure in figures], [20, 10])

    def test_non_money_units_never_become_money_figures(self):
        payload = {"units": {"USD": [_entry(5, "2025-09-27")],
                             "USD/shares": [_entry(7, "2025-09-27")],
                             "shares": [_entry(9, "2025-09-27")]}}
        figures = reported_figures(payload, form="10-K", filed_at=date(2025, 11, 1))
        self.assertEqual([figure["value"] for figure in figures], [5])


class CollectTests(unittest.TestCase):
    class _Provider:
        def __init__(self, answers: dict):
            self.answers = answers; self.asked: list[str] = []

        def company_concept(self, cik: str, concept: str) -> dict:
            self.asked.append(concept)
            if concept not in self.answers: raise _absent()
            return self.answers[concept]

    def test_the_first_revenue_tag_that_answers_wins_and_the_later_fallbacks_are_not_asked(self):
        provider = self._Provider({"Revenues": _payload(_entry(391_035_000_000, "2025-09-27"))})
        figures = collect(provider, "0000320193", form="10-K", filed_at=date(2025, 11, 1), concepts=("revenue",))
        self.assertEqual(provider.asked, ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues"])
        self.assertEqual(figures[0]["metric"], "revenue")
        self.assertEqual(figures[0]["label"], "Revenue")
        self.assertEqual(figures[0]["concept"], "Revenues")

    def test_when_two_revenue_tags_state_the_same_period_the_total_is_taken(self):
        """GPRE, 10-Q filed 2026-11-06: the contract tag holds the ASC 606 part (50.4 M, 138.9 M year to date), ``Revenues`` the income
        statement's total (496.0 M, 1,388.0 M).  The first tag that answered used to win: revenue was stored ten times too small."""
        q, filed = dict(form="10-Q", filed="2026-11-06"), date(2026, 11, 6)
        provider = self._Provider({
            "RevenueFromContractWithCustomerExcludingAssessedTax": _payload(_entry(50_373_000, "2026-09-30", start="2026-07-01", **q),
                                                                            _entry(138_941_000, "2026-09-30", start="2026-01-01", **q)),
            "Revenues": _payload(_entry(495_990_000, "2026-09-30", start="2026-07-01", **q), _entry(1_388_018_000, "2026-09-30", start="2026-01-01", **q))})
        figures = collect(provider, "1309402", form="10-Q", filed_at=filed, concepts=("revenue",))
        self.assertEqual(figures[0]["concept"], "Revenues")
        self.assertEqual(sorted(p["value"] for p in figures[0]["periods"]), [495_990_000, 1_388_018_000])

    def test_two_revenue_tags_that_agree_keep_the_first(self):
        same = _entry(28_046_000_000, "2026-09-30", start="2026-07-01", form="10-Q", filed="2026-10-23")
        provider = self._Provider({"RevenueFromContractWithCustomerExcludingAssessedTax": _payload(same), "Revenues": _payload(dict(same))})
        figures = collect(provider, "1318605", form="10-Q", filed_at=date(2026, 10, 23), concepts=("revenue",))
        self.assertEqual(figures[0]["concept"], "RevenueFromContractWithCustomerExcludingAssessedTax")

    def test_a_later_tag_that_is_smaller_or_shares_no_period_never_replaces_the_first(self):
        first = _payload(_entry(900, "2026-09-30", start="2026-07-01", form="10-Q", filed="2026-11-01"))
        smaller = _payload(_entry(100, "2026-09-30", start="2026-07-01", form="10-Q", filed="2026-11-01"))
        elsewhere = _payload(_entry(5_000, "2026-09-30", start="2026-01-01", form="10-Q", filed="2026-11-01"))
        mixed = _payload(_entry(950, "2026-09-30", start="2026-07-01", form="10-Q", filed="2026-11-01"),
                         _entry(10, "2026-06-30", start="2026-04-01", form="10-Q", filed="2026-11-01"))
        both = _payload(_entry(900, "2026-09-30", start="2026-07-01", form="10-Q", filed="2026-11-01"),
                        _entry(800, "2026-06-30", start="2026-04-01", form="10-Q", filed="2026-11-01"))
        for later, base in ((smaller, first), (elsewhere, first), (mixed, both)):     # mixed: larger for one period, smaller for another
            provider = self._Provider({"RevenueFromContractWithCustomerExcludingAssessedTax": base, "Revenues": later})
            figures = collect(provider, "1", form="10-Q", filed_at=date(2026, 11, 1), concepts=("revenue",))
            self.assertEqual(figures[0]["concept"], "RevenueFromContractWithCustomerExcludingAssessedTax")

    def test_the_total_tag_is_asked_even_when_the_first_answered_and_no_other_fallback_is(self):
        same = _entry(10, "2025-09-27")
        provider = self._Provider({"RevenueFromContractWithCustomerExcludingAssessedTax": _payload(same),
                                   "RevenueFromContractWithCustomerIncludingAssessedTax": _payload(_entry(99, "2025-09-27"))})
        figures = collect(provider, "1", form="10-K", filed_at=date(2025, 11, 1), concepts=("revenue",))
        self.assertEqual(provider.asked, ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues"])
        self.assertEqual(figures[0]["periods"][0]["value"], 10)          # a tag gross of assessed tax never replaces the first

    def test_a_revenue_tag_that_could_not_be_asked_leaves_the_filing_without_figures(self):
        """A rate limit on ``Revenues`` must not leave the part stored as the total: nothing is kept, the filing is asked again later."""
        from urllib.error import HTTPError
        from app.xbrl_financials import could_not_ask

        class Limited(self._Provider):
            def company_concept(inner, cik, concept):
                if concept == "Revenues":
                    try:
                        raise HTTPError("u", 429, "Too Many Requests", None, None)
                    except HTTPError as exc:
                        raise ValueError("SEC request failed") from exc
                return super().company_concept(cik, concept)
        entry = _entry(50_373_000, "2026-09-30", start="2026-07-01", form="10-Q", filed="2026-11-06")
        provider = Limited({"RevenueFromContractWithCustomerExcludingAssessedTax": _payload(entry), "NetIncomeLoss": _payload(dict(entry, val=1))})
        errors: list = []
        self.assertEqual(collect(provider, "1", form="10-Q", filed_at=date(2026, 11, 6), errors=errors), [])
        self.assertTrue(any(could_not_ask(exc) for exc in errors))
        missing = ValueError("SEC request failed")
        missing.__cause__ = HTTPError("u", 404, "Not Found", None, None)
        self.assertFalse(could_not_ask(missing))
        self.assertTrue(could_not_ask(TimeoutError()))
        self.assertTrue(could_not_ask(ValueError("SEC response is not valid JSON")))      # an answer that cannot be read is not "no such tag"

    def test_every_other_metric_still_stops_at_the_first_tag_that_answers(self):
        cash = {"start": None, "end": "2025-09-27", "val": 5, "fy": 2025, "fp": "FY", "form": "10-K", "filed": "2025-11-01"}
        provider = self._Provider({"CashAndCashEquivalentsAtCarryingValue": {"units": {"USD": [cash]}},
                                   "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents": {"units": {"USD": [dict(cash, val=9)]}}})
        figures = collect(provider, "1", form="10-K", filed_at=date(2025, 11, 1), concepts=("cash_and_equivalents",))
        self.assertEqual(provider.asked, ["CashAndCashEquivalentsAtCarryingValue"])
        self.assertEqual(figures[0]["periods"][0]["value"], 5)

    def test_a_registrant_without_xbrl_yields_nothing_rather_than_raising(self):
        provider = self._Provider({})
        self.assertEqual(collect(provider, "0000320193", form="10-K", filed_at=date(2025, 11, 1)), [])


class DescribeTests(unittest.TestCase):
    def test_every_rendered_line_is_exact_text_an_analysis_can_quote(self):
        figures = [{"metric": "revenue", "label": "Revenue", "concept": "Revenues", "unit": "USD",
                    "periods": [{"value": 391_035_000_000, "start": "2024-09-29", "end": "2025-09-27"}]}]
        block = describe(figures)
        line = "Revenue — 2024-09-29 to 2025-09-27: USD 391,035,000,000 (391,035.0 million)"
        self.assertIn(line, block)
        self.assertIn("REPORTED FIGURES", block.splitlines()[0])
        self.assertTrue(block.rstrip().endswith("[END REPORTED FIGURES]"))

    def test_balance_sheet_values_are_dated_by_their_own_period(self):
        figures = [{"label": "Total assets", "unit": "USD",
                    "periods": [{"value": 359_241_000_000, "start": None, "end": "2025-09-27"}]}]
        self.assertIn("Total assets — 2025-09-27: USD 359,241,000,000", describe(figures))

    def test_nothing_stored_means_no_block(self):
        self.assertEqual(describe([]), "")
        self.assertEqual(block_from_stored(None), "")
        self.assertEqual(block_from_stored([]), "")

    def test_a_stored_payload_round_trips(self):
        figures = [{"metric": "net_income", "label": "Net income", "concept": "NetIncomeLoss", "unit": "USD",
                    "periods": [{"value": 112_010_000_000, "start": "2024-09-29", "end": "2025-09-27"}]}]
        stored = as_payload(figures)
        self.assertIn("USD 112,010,000,000", block_from_stored(stored))
        self.assertEqual(stored[0]["metric"], "net_income")


if __name__ == "__main__":
    unittest.main()
