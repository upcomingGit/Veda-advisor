"""Regression tests for India entitlement valuation and external-flow timing."""

import unittest
from collections import defaultdict
from datetime import date
from decimal import Decimal
from unittest.mock import patch

import india_historical_valuation as valuation


class HistoricalValuationTests(unittest.TestCase):
    def test_dividend_already_in_external_flow_is_counted_once(self):
        day = date(2026, 1, 2)
        events = {day: [dict(leg="dividend", external_flow_inr="-100", distribution_gross_inr="100", broker_cash_delta="",
                             gross_dividend_entitlement="100", flow_classification=valuation.DIVIDEND_FLOW)]}
        inputs = {"corporate_actions": [], "daily_cashflow_inputs": [
            dict(date=str(day), broker_cash_inr="0", net_external_flow_inr="-100",
                 gross_dividend_inr="100", nonzero_positions="0"),
        ]}
        audit = valuation.Coverage()
        with patch.multiple(valuation, START=day, END=day, CONFIRMED_CASH=Decimal(0)):
            rows, _, estimates = valuation.reconstruct(events, inputs, {}, {}, {day}, audit)
        self.assertFalse(audit.blockers)
        self.assertFalse(estimates)
        self.assertEqual(rows[0]["net_external_flow_inr"], Decimal(-100))
        self.assertEqual(rows[0]["capital_withdrawals_inr"], Decimal(0))
        self.assertEqual(rows[0]["dividend_distributions_gross_inr"], Decimal(100))
        self.assertEqual(rows[0]["external_distributions_inr"], Decimal(100))

    def test_tmcv_entitlement_is_separate_from_observed_closes(self):
        first, last = valuation.UNLISTED_FROM, valuation.TMCV_LISTING
        isin = valuation.TMCV_ISIN
        requirement = valuation.Requirement(isin, ("TMCV",), ("NSE",), first, last, False)
        close = valuation.Quote(last, isin, "TMCV", "NSE", "BE", Decimal("329.45"), Decimal(20),
                                Decimal("260.75"), "nse", "ISIN", "listing")
        events = defaultdict(list, {first: [dict(leg="security", isin=isin, quantity_delta="659",
                                                  external_flow_inr="0", distribution_gross_inr="0",
                                                  flow_classification="internal")]})
        inputs = {"corporate_actions": [], "daily_cashflow_inputs": [
            dict(date=str(day), broker_cash_inr="0", net_external_flow_inr="0", gross_dividend_inr="0",
                 nonzero_positions="1") for day in valuation.days(first, last)
        ]}
        audit = valuation.Coverage()
        prices, marks = valuation.asset_marks([requirement], {(last, isin, "NSE"): close},
                                             {"NSE": {last}}, {}, {last}, set(), set(), audit)
        with patch.multiple(valuation, START=first, END=last, CONFIRMED_CASH=Decimal(0)):
            rows, _, estimates = valuation.reconstruct(events, inputs, marks, {}, {last}, audit)
        self.assertFalse(audit.blockers)
        self.assertEqual(prices, {(last, isin): close})
        self.assertEqual(len(estimates), 29)
        self.assertTrue(all(row["portfolio_nav_inr"] == Decimal("171834.25") for row in rows[:-1]))
        self.assertTrue(all(row["net_external_flow_inr"] == 0 for row in rows))
        self.assertEqual(rows[-1]["portfolio_nav_inr"], close.value * valuation.TMCV_SHARES)
        self.assertEqual(rows[-1]["estimated_entitlement_value_inr"], Decimal(0))

    def test_closed_market_cash_flow_uses_prior_tri_without_daily_return(self):
        first, closed, last = date(2025, 1, 3), date(2025, 1, 4), date(2025, 1, 6)
        rows = [
            dict(date=first, portfolio_nav_inr=Decimal(100), net_external_flow_inr=Decimal(100)),
            dict(date=closed, portfolio_nav_inr=Decimal(110), net_external_flow_inr=Decimal(10)),
            dict(date=last, portfolio_nav_inr=Decimal("110.11"), net_external_flow_inr=Decimal(0)),
        ]
        series = {"nifty50": {first: Decimal(100), last: Decimal("100.10")},
                  "smallcap250": {first: Decimal(200), last: Decimal("200.20")}}
        result = valuation.performance(rows, series)
        self.assertIsNone(rows[1]["nifty50_daily_return"])
        self.assertEqual(rows[1]["benchmark_flow_tri_date"], first)
        self.assertEqual(rows[1]["nifty50_cumulative_return"], Decimal(0))
        self.assertEqual(rows[2]["nifty50_daily_return"], Decimal(".001"))
        self.assertEqual(result["portfolio_twrr"], Decimal(".001"))
        self.assertEqual(result["portfolio_annualised_xirr"], result["benchmarks"]["nifty50"]["annualised_xirr"])


if __name__ == "__main__":
    unittest.main()
