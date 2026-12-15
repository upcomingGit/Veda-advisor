import csv
import unittest
from collections import defaultdict
from copy import deepcopy
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock
from zipfile import ZipFile

from india_transaction_ledger import (
    BROKER_FLOW,
    DIVIDEND_FLOW,
    INTERNAL,
    LEDGER_HEADERS,
    MF_FLOW,
    TENDER_FLOW,
    Export,
    LedgerError,
    Settlement,
    Statement,
    plan_update,
    read_ledger_csv,
    reconcile_update,
)
from portfolio import Holding, PortfolioInput, add_mutual_funds, parse_kite_payload, read_vested_xlsx


PREVIOUS = date(2026, 12, 11)
TRADE_DAY = date(2026, 12, 14)
CUTOFF = date(2026, 12, 16)
EQUITY = "INE123A01012"
FUND = "INF123A01012"
OTHER = "INE123A01020"
NEW = "INE123A01038"
STREAMS = ("EQ", "MF", "EQX", "funds", "dividends", "actions")


def trade(day, **overrides):
    return dict(symbol="ABC", isin=EQUITY, trade_date=str(day), exchange="NSE", segment="EQ",
                trade_type="buy", quantity="10", price="10.50", trade_id="42", order_id="101",
                order_execution_time=f"{day}T10:00:01") | overrides


def cash(day, description, kind, debit, credit, balance):
    return dict(particulars=description, posting_date=str(day), voucher_type=kind,
                debit=debit, credit=credit, net_balance=balance, cost_center="NSE-EQ")


def dividend(day, **overrides):
    return {"Symbol": "ABC", "Ex-date": str(day), "Qty": 10, "Dividend per share": "1.50",
            "Total dividend": 15} | overrides


def action(day, quantity, note, isin=EQUITY, symbol="ABC"):
    return dict(date=str(day), symbol=symbol, isin=isin, quantity_delta=quantity,
                source_file="Exchange circular and demat statement", note=note)


def legacy_trade():
    return dict.fromkeys(LEDGER_HEADERS, "") | dict(
        date=str(PREVIOUS), execution_time=f"{PREVIOUS}T10:00:01", account="Zerodha", leg="security",
        type="buy", symbol="ABC", isin=EQUITY, quantity_delta="10.0", unit_price="10.50", trade_id="42",
        source_file="Old EQ snapshot.csv", source_row="301", external_flow_inr="0", distribution_gross_inr="0",
        flow_classification=INTERNAL, flow_evidence="not applicable",
    )


def snapshot(holdings, balance, day=CUTOFF):
    return PortfolioInput("IN", tuple(holdings), str(day), "Zerodha + Coin", balance, str(day), "kite.available.live_balance")


def stock(isin, quantity, ticker="NSE:ABC"):
    return Holding(ticker, None, Decimal(quantity), None, isin=isin)


def write_csv(path, rows, headers=None):
    with path.open("w", encoding="utf-8", newline="") as stream:
        out = csv.DictWriter(stream, headers or rows[0].keys())
        out.writeheader()
        out.writerows(rows)
    return path


class IncrementalIndiaLedgerTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.history = [legacy_trade()]

    def csv(self, name, rows, first=PREVIOUS, last=CUTOFF):
        return Export(write_csv(self.root / f"{name}.csv", rows), first, last)

    def statement(self, *, eq=None, settlements=None, cash_classifications=None, isin_overrides=None, **overrides):
        windows = {kind: (Export(None, PREVIOUS, CUTOFF),) for kind in STREAMS}
        windows["EQ"] = eq if eq is not None else (self.csv("EQ", [trade(PREVIOUS)]),)
        windows.update(overrides)
        return Statement(CUTOFF, windows, settlements or {}, cash_classifications or {}, isin_overrides or {})

    def plan(self, statement):
        return plan_update(statement, self.history, PREVIOUS)

    def test_fills_cash_equity_broker_charges_and_idempotence(self):
        rows = [trade(PREVIOUS), trade(TRADE_DAY, isin=""),
                trade(TRADE_DAY, trade_id="43", quantity="5", order_id="102"),
                trade(TRADE_DAY, trade_id="42", exchange="BSE", trade_type="sell", quantity="5")]
        postings = [
            cash(TRADE_DAY, "Funds added using UPI reference 123", "Bank Receipts", 0, 100, 100),
            cash(TRADE_DAY, "Net settlement  for  NSE-Equity", "Book Voucher", 90, 0, 10),
            cash(TRADE_DAY, "DP Charges for Sale of ABC", "Journal Entry", 2, 0, 8),
            cash(TRADE_DAY, "Payout of 3", "Bank Payments", 3, 0, 5),
        ]
        statement = self.statement(eq=(self.csv("Recent EQ", rows), self.csv("Export copy", rows)),
                                   funds=(self.csv("funds", postings),))
        original = deepcopy(self.history)
        plan = self.plan(statement)
        self.assertEqual(plan.issues, ())
        self.assertEqual((plan.discovered, plan.skipped, len(plan.added)), (8, 1, 7))
        self.assertEqual(self.history, original)
        self.assertTrue(all(tuple(row) == LEDGER_HEADERS for row in plan.added))
        securities = [row for row in plan.added if row["leg"] == "security"]
        self.assertCountEqual([row["quantity_delta"] for row in securities], [10, 5, -5])
        self.assertTrue(all(row["isin"] == EQUITY and row["broker_cash_delta"] == "" and
                            row["flow_classification"] == INTERNAL for row in securities))
        postings = [row for row in plan.added if row["leg"] == "cash"]
        self.assertEqual([row["broker_cash_delta"] for row in postings], [100, -90, -2, -3])
        self.assertEqual([row["external_flow_inr"] for row in postings], [100, 0, 0, -3])
        self.assertEqual([row["flow_classification"] for row in postings], [BROKER_FLOW, INTERNAL, INTERNAL, BROKER_FLOW])
        staged = plan_update(statement, self.history + list(plan.added), PREVIOUS)
        confirmed = plan_update(statement, self.history + list(plan.added), CUTOFF)
        for replay in (staged, confirmed):
            self.assertEqual((replay.skipped, replay.added, replay.issues), (8, (), ()))

    def test_funds_dividend_proxies_and_corporate_actions(self):
        mf = [trade(TRADE_DAY, symbol="ABC ARBITRAGE", isin=FUND, segment="MF", quantity="2.5"),
              trade(TRADE_DAY, symbol="ABC ARBITRAGE", isin=FUND, segment="MF",
                    quantity="1.125", trade_id="43", trade_type="sell")]
        tender = trade(TRADE_DAY, exchange="UNKNOWN", trade_type="sell", trade_id="BUYBACK", quantity="5")
        actions = [
            action(TRADE_DAY, 10, "1-for-1 bonus"),
            action(TRADE_DAY, -10, "Split old ISIN"),
            action(TRADE_DAY, 50, "Split new ISIN", OTHER),
            action(CUTOFF, 50, "Demerger entitlement", OTHER, "ABCV"),
        ]
        statement = self.statement(MF=(self.csv("Coin trades", mf),),
                                   EQX=(self.csv("EQX", [tender]),),
                                   dividends=(self.csv("dividends", [dividend(TRADE_DAY)] * 2),
                                              self.csv("dividends copy", [dividend(TRADE_DAY)] * 2)),
                                   actions=(self.csv("actions", actions),))
        plan = self.plan(statement)
        self.assertEqual(plan.issues, ())
        classified = defaultdict(list)
        for row in plan.added:
            classified[row["flow_classification"]].append(row)
        self.assertEqual(len(plan.added), 9)
        self.assertEqual([r["external_flow_inr"] for r in classified[MF_FLOW]],
                         [Decimal("26.25"), Decimal("-11.8125")])
        self.assertTrue(all("MF:" in r["source_file"] for r in classified[MF_FLOW]))
        self.assertEqual(classified[TENDER_FLOW][0]["external_flow_inr"], Decimal("-52.50"))
        self.assertEqual([r["gross_dividend_entitlement"] for r in classified[DIVIDEND_FLOW]], [15, 15])
        self.assertEqual([r["external_flow_inr"] for r in classified[DIVIDEND_FLOW]], [-15, -15])
        self.assertTrue(all("unverified" in r["flow_evidence"]
                            for group in (MF_FLOW, TENDER_FLOW, DIVIDEND_FLOW) for r in classified[group]))
        self.assertCountEqual([r["quantity_delta"] for r in classified[INTERNAL]], [10, -10, 50, 50])
        self.assertTrue(all(r["external_flow_inr"] == 0 for r in classified[INTERNAL]))

    def test_verified_bank_dates_and_broker_income(self):
        mf = trade(TRADE_DAY, symbol="ABC ARBITRAGE MF", isin=FUND, segment="MF")
        tender = trade(TRADE_DAY, exchange="UNKNOWN", trade_type="sell", trade_id="BUYBACK")
        dividend_credit = cash(CUTOFF, "ABC dividend credit", "Book Voucher", 0, 14, 14)
        settlements = {
            ("MF.csv", 2): Settlement("bank", PREVIOUS.replace(day=13), Decimal("104.90"), "Bank debit #21"),
            ("EQX.csv", 2): Settlement("bank", CUTOFF, Decimal(102), "Bank credit #22"),
            ("dividends.csv", 2): Settlement("bank", CUTOFF, Decimal("13.50"), "Bank credit #23"),
            ("dividends.csv", 3): Settlement("broker", CUTOFF, Decimal(14), "Broker credit #24", ("funds.csv", 2)),
        }
        statement = self.statement(MF=(self.csv("MF", [mf]),), EQX=(self.csv("EQX", [tender]),),
                                   dividends=(self.csv("dividends", [dividend(TRADE_DAY),
                                                                    dividend(TRADE_DAY, Symbol="DEF")]),),
                                   funds=(self.csv("funds", [dividend_credit]),), settlements=settlements)
        plan = self.plan(statement)
        self.assertEqual(plan.issues, ())
        self.assertEqual(len(plan.added), 7)
        mf_flow = next(r for r in plan.added if r["flow_classification"] == MF_FLOW)
        self.assertEqual((mf_flow["date"], mf_flow["leg"], mf_flow["broker_cash_delta"], mf_flow["external_flow_inr"]),
                         ("2026-12-13", "cash", 0, Decimal("104.90")))
        tender_flow = next(r for r in plan.added if r["flow_classification"] == TENDER_FLOW)
        self.assertEqual((tender_flow["date"], tender_flow["external_flow_inr"]), (str(CUTOFF), -102))
        self.assertTrue(all(r["date"] == str(TRADE_DAY) and r["external_flow_inr"] == 0
                            for r in plan.added if r["leg"] == "security"))
        bank_div = next(r for r in plan.added if r["flow_classification"] == DIVIDEND_FLOW)
        self.assertEqual((bank_div["date"], bank_div["gross_dividend_entitlement"],
                          bank_div["distribution_gross_inr"], bank_div["external_flow_inr"]),
                         (str(CUTOFF), 15, Decimal("13.50"), Decimal("-13.50")))
        self.assertIn("Bank credit #23", bank_div["flow_evidence"])
        broker_div = next(r for r in plan.added if r["symbol"] == "DEF")
        self.assertEqual((broker_div["flow_classification"], broker_div["external_flow_inr"]), (INTERNAL, 0))
        self.assertEqual(sum(r["broker_cash_delta"] for r in plan.added if r["leg"] == "cash"), 14)
        self.assertEqual(plan_update(statement, self.history + list(plan.added), CUTOFF).added, ())

        no_link = dict(settlements)
        del no_link[("dividends.csv", 3)]
        with self.assertRaisesRegex(LedgerError, "link the funds posting"):
            self.plan(Statement(CUTOFF, statement.exports, no_link))
        wrong_credit = dict(settlements)
        wrong_credit[("dividends.csv", 3)] = Settlement("broker", CUTOFF, Decimal(13), "Wrong credit", ("funds.csv", 2))
        with self.assertRaisesRegex(LedgerError, "disagrees with its funds posting"):
            self.plan(Statement(CUTOFF, statement.exports, wrong_credit))
        deposits = self.csv("funds", [cash(CUTOFF, "Funds added using UPI", "Bank Receipts", 0, 14, 14)])
        with self.assertRaisesRegex(LedgerError, "cannot consume a bank deposit or withdrawal"):
            self.plan(Statement(CUTOFF, statement.exports | {"funds": (deposits,)}, settlements))

    def test_cash_funds_and_corporate_evidence_are_checked(self):
        unexplained = self.csv("unknown", [cash(TRADE_DAY, "Unspecified adjustment", "Book Voucher", 0, 2, 2)])
        with self.assertRaisesRegex(LedgerError, "unexplained funds movement"):
            self.plan(self.statement(funds=(unexplained,)))
        verified = self.plan(self.statement(funds=(unexplained,),
                                            cash_classifications={("unknown.csv", 2): (INTERNAL, "Zerodha ticket")}))
        self.assertEqual(verified.added[0]["flow_evidence"], "Zerodha ticket")
        with self.assertRaisesRegex(LedgerError, "link the funds posting"):
            self.plan(self.statement(funds=(self.csv("tender-cash", [
                cash(TRADE_DAY, "Net settlement for buyback with settlement number: 123",
                     "Book Voucher", 0, 100, 100)]),)))
        with self.assertRaisesRegex(LedgerError, "signed quantity and source evidence"):
            self.plan(self.statement(actions=(self.csv("unsupported-action",
                                                       [action(TRADE_DAY, 1, "")]),)))
        with self.assertRaisesRegex(LedgerError, "missing or ambiguous ISIN"):
            self.plan(self.statement(eq=(self.csv("EQ missing ISIN",
                                                 [trade(PREVIOUS), trade(TRADE_DAY, symbol="NEW", isin="")]),)))

    def test_coverage_requires_no_gaps_complete_overlap_and_balanced_cash(self):
        before_end = self.csv("First EQ", [trade(PREVIOUS)], last=PREVIOUS)
        after_gap = self.csv("Last EQ", [trade(TRADE_DAY)], first=TRADE_DAY)
        with self.assertRaisesRegex(LedgerError, "coverage gap"):
            self.plan(self.statement(eq=(before_end, after_gap)))
        with self.assertRaisesRegex(LedgerError, "coverage ends before"):
            self.plan(self.statement(funds=(Export(None, PREVIOUS, TRADE_DAY),)))
        empty_overlap = self.plan(self.statement(eq=(Export(None, PREVIOUS, CUTOFF),)))
        self.assertTrue(empty_overlap.blocked)
        self.assertIn("missing or changes", empty_overlap.issues[0])
        eq_full = self.csv("EQ full", [trade(PREVIOUS), trade(TRADE_DAY)])
        with self.assertRaisesRegex(LedgerError, "exports disagree"):
            self.plan(self.statement(eq=(eq_full, Export(None, TRADE_DAY, CUTOFF))))
        first_funds = self.csv("First funds", [cash(PREVIOUS, "Funds added using UPI", "Bank Receipts", 0, 2, 2)],
                               last=date(2026, 12, 13))
        last_funds = self.csv("Last funds", [cash(TRADE_DAY, "Funds added using UPI", "Bank Receipts", 0, 2, 5)],
                              first=TRADE_DAY)
        with self.assertRaisesRegex(LedgerError, "cash balance breaks across statement windows"):
            self.plan(self.statement(funds=(first_funds, last_funds)))

    def test_sealed_corrections_and_duplicate_stable_ids_block(self):
        changed = trade(PREVIOUS, price="10.51")
        plan = self.plan(self.statement(eq=(self.csv("Corrected EQ", [changed, trade(TRADE_DAY)]),)))
        self.assertTrue(plan.blocked)
        self.assertEqual(plan.added, ())
        self.assertTrue(any("Late or changed sealed EQ" in issue for issue in plan.issues))
        self.assertEqual(self.history, [legacy_trade()])
        with self.assertRaisesRegex(LedgerError, "duplicate venue/date trade ID"):
            self.plan(self.statement(eq=(self.csv("Repeated trade",
                                                 [trade(PREVIOUS), trade(TRADE_DAY), trade(TRADE_DAY, quantity="5")]),)))
        duplicate = action(TRADE_DAY, 10, "1-for-1 bonus")
        with self.assertRaisesRegex(LedgerError, "duplicate or ambiguous corporate action"):
            self.plan(self.statement(actions=(self.csv("Repeated action", [duplicate, duplicate]),)))
        tender = trade(TRADE_DAY, trade_type="sell")
        with self.assertRaisesRegex(LedgerError, "both EQ and EQX"):
            self.plan(self.statement(eq=(self.csv("EQ tender overlap", [trade(PREVIOUS), tender]),),
                                     EQX=(self.csv("EQX tender overlap", [tender]),)))

    def test_bank_evidence_dated_in_a_sealed_period_is_held_for_review(self):
        purchase = trade(TRADE_DAY, symbol="ABC ARBITRAGE MF", isin=FUND, segment="MF")
        statement = self.statement(MF=(self.csv("MF", [purchase]),), settlements={
            ("MF.csv", 2): Settlement("bank", PREVIOUS, Decimal(105), "Verified bank debit")
        })
        plan = self.plan(statement)
        self.assertEqual(plan.added, ())
        self.assertTrue(any("Late or changed sealed MF" in issue for issue in plan.issues))

    def test_reconcile_kite_t1_and_same_day_fills_with_coin_and_cash(self):
        self.history.append(legacy_trade() | dict(symbol="OLD", isin=OTHER, quantity_delta="4",
                                                  trade_id="44", source_row="302"))
        eq = [
            trade(PREVIOUS), trade(PREVIOUS, symbol="OLD", isin=OTHER, quantity="4", trade_id="44"),
            trade(CUTOFF, trade_id="51", trade_type="sell", quantity="2"),
            trade(CUTOFF, symbol="OLD", isin=OTHER, trade_id="52", trade_type="sell", quantity="4"),
            trade(CUTOFF, symbol="NEW", isin=NEW, trade_id="53", quantity="12"),
            trade(CUTOFF, symbol="NEW", isin=NEW, trade_id="54", trade_type="sell", quantity="2"),
        ]
        coin = [
            trade(TRADE_DAY, symbol="ABC ARBITRAGE FUND", isin=FUND, segment="MF", quantity="2.5", trade_id="61"),
            trade(CUTOFF, symbol="ABC ARBITRAGE FUND", isin=FUND, segment="MF", quantity=".25", trade_id="62",
                  trade_type="sell"),
        ]
        postings = [
            cash(TRADE_DAY, "Funds added using UPI", "Bank Receipts", 0, 1000, 1000),
            cash(CUTOFF, "Net settlement for Equity", "Book Voucher", 110, 0, 890),
            cash(CUTOFF, "DP Charges for Sale of ABC", "Journal Entry", 3, 0, 887),
            cash(CUTOFF, "Payout of 10", "Bank Payments", 10, 0, 877),
            cash(CUTOFF, "ABC dividend credit", "Book Voucher", 0, 14, 891),
        ]
        statement = self.statement(
            eq=(self.csv("EQ", eq),), MF=(self.csv("MF", coin),), funds=(self.csv("funds", postings),),
            actions=(self.csv("actions", [action(TRADE_DAY, 2, "Bonus entitlement")]),),
            dividends=(self.csv("dividends", [dividend(TRADE_DAY), dividend(TRADE_DAY, Symbol="OLD")]),),
            settlements={("dividends.csv", 2): Settlement("broker", CUTOFF, Decimal(14), "ABC credit", ("funds.csv", 6))},
        )
        stamp = f"{CUTOFF}T17:00:00+05:30"
        equity_snapshot = {
            "source": "kite", "as_of": stamp, "count": 1, "holdings": [
                dict(tradingsymbol="ABC", exchange="NSE", product="CNC", quantity=7, t1_quantity=3,
                     used_quantity=2, opening_quantity=12, short_quantity=0, collateral_quantity=0,
                     average_price=10, isin=EQUITY)],
            "trades": [dict(product="CNC", fill_timestamp=r["order_execution_time"], exchange=r["exchange"],
                            tradingsymbol=r["symbol"], trade_id=r["trade_id"], quantity=r["quantity"],
                            transaction_type=r["trade_type"].upper(), average_price=r["price"])
                       for r in eq[2:]],
        }
        funds_snapshot = {"source": "kite", "segment": "equity", "as_of": stamp,
                          "margins": {"available": {"cash": 999, "live_balance": 891}}}
        broker = parse_kite_payload(equity_snapshot, funds=funds_snapshot, cash_field="available.live_balance")
        coin_client = Mock()
        coin_client.mf_holdings.return_value = [
            dict(tradingsymbol=FUND, quantity=2.25, average_price=10.50, fund="ABC ARBITRAGE FUND")]
        broker = add_mutual_funds(broker, coin_client, {}, nav_text=f"123;{FUND};;ABC ARBITRAGE FUND;10.50;01-Jan-2021")
        original = deepcopy(self.history)
        no_isin = reconcile_update(statement, self.history, PREVIOUS, broker)
        self.assertTrue(no_isin.blocked)
        self.assertTrue(no_isin.cash_reconciled)
        self.assertTrue(any("NEW: missing or invalid broker ISIN" in issue for issue in no_isin.holdings_issues))
        result = reconcile_update(statement, self.history, PREVIOUS, broker, equity_isins={"NSE:NEW": NEW})
        self.assertFalse(result.blocked, result)
        self.assertEqual(self.history, original)
        self.assertEqual((result.previous_cutoff, result.cutoff, result.existing_count, result.new_count),
                         (PREVIOUS, CUTOFF, 2, 14))
        self.assertEqual((result.equity, result.mutual_funds), ({EQUITY: 10, NEW: 10}, {FUND: Decimal("2.25")}))
        self.assertEqual((result.ledger_cash, result.broker_cash), (891, 891))
        self.assertEqual((result.contributions, result.withdrawals, result.dividend_distributions),
                         (Decimal("1026.25"), Decimal("12.625"), Decimal(15)))
        replay = reconcile_update(statement, self.history + list(result.added), PREVIOUS, broker,
                                  equity_isins={"NSE:NEW": NEW})
        self.assertFalse(replay.blocked, replay)
        self.assertEqual((replay.new_count, replay.added, replay.contributions), (0, (), result.contributions))

    def test_reconcile_cash_and_holdings_discrepancies_block_additions(self):
        statement = self.statement(
            eq=(self.csv("EQ", [trade(PREVIOUS), trade(TRADE_DAY, isin=OTHER, symbol="OTHER")]),),
            funds=(self.csv("funds", [cash(TRADE_DAY, "Funds added using UPI", "Bank Receipts", 0, 50, 50)]),),
        )
        broker = snapshot((stock(EQUITY, 11), stock(NEW, 5, "NSE:WRONG")), Decimal("50.01"))
        result = reconcile_update(statement, self.history, PREVIOUS, broker)
        self.assertTrue(result.blocked)
        self.assertEqual((result.new_count, result.added), (2, ()))
        self.assertTrue(any("difference" in issue and EQUITY in issue for issue in result.holdings_issues))
        self.assertTrue(any("missing from broker holdings" in issue and OTHER in issue for issue in result.holdings_issues))
        self.assertTrue(any("unexpected broker position" in issue and NEW in issue for issue in result.holdings_issues))
        self.assertIn("INR 50.01", result.cash_issues[0])

    def test_no_activity_and_snapshot_dates(self):
        statement = self.statement()
        broker = snapshot((stock(EQUITY, 10),), Decimal(0))
        result = reconcile_update(statement, self.history, PREVIOUS, broker)
        self.assertFalse(result.blocked)
        self.assertEqual((result.cutoff, result.new_count, result.added), (CUTOFF, 0, ()))
        timed = replace(broker, holdings_as_of="2026-12-15T18:45:00+00:00")
        self.assertFalse(reconcile_update(statement, self.history, PREVIOUS, timed).blocked)
        dated = replace(broker, holdings_as_of=str(TRADE_DAY), cash_as_of="2026-12-17")
        bad_dates = reconcile_update(statement, self.history, PREVIOUS, dated)
        self.assertTrue(bad_dates.blocked)
        self.assertIn("Broker holdings snapshot is dated 2026-12-14", bad_dates.holdings_issues[0])
        self.assertIn("Broker cash snapshot is dated 2026-12-17", bad_dates.cash_issues[0])
        missing = reconcile_update(statement, self.history, PREVIOUS, None)
        self.assertTrue(missing.blocked)
        self.assertIn("complete Zerodha + Coin", missing.issues[0])
        incomplete = reconcile_update(self.statement(MF=(Export(None, PREVIOUS, TRADE_DAY),)),
                                      self.history, PREVIOUS, broker)
        self.assertTrue(incomplete.blocked)
        self.assertIn("statement coverage ends before", incomplete.issues[0])
        omitted = reconcile_update(self.statement(eq=(Export(None, PREVIOUS, CUTOFF),)),
                                   self.history, PREVIOUS, broker)
        self.assertTrue(omitted.blocked)
        self.assertTrue(any("missing or changes a ledger record" in issue for issue in omitted.issues))

    def test_running_cash_and_unresolved_sealed_classification(self):
        start = date(2026, 12, 10)
        cash_row = dict.fromkeys(LEDGER_HEADERS, "") | dict(
            date=str(start), account="Zerodha", leg="cash", type="Book Voucher", broker_cash_delta="100",
            broker_cash_balance="101", external_flow_inr="0", distribution_gross_inr="0",
            flow_classification=INTERNAL, source_file="Old funds.csv", source_row="2")
        statement = self.statement()
        broker = snapshot((stock(EQUITY, 10),), Decimal(100))
        trial = reconcile_update(statement, [cash_row, *self.history], PREVIOUS, broker)
        self.assertTrue(trial.blocked)
        self.assertTrue(trial.holdings_reconciled)
        self.assertIn("ledger running cash INR 100, funds statement INR 101", trial.cash_issues[0])
        bad_cash = cash_row | {"flow_classification": "unclassified"}
        result = reconcile_update(statement, [bad_cash, *self.history], PREVIOUS, broker)
        self.assertTrue(result.blocked)
        self.assertIn("Unsupported flow classification", result.issues[0])

    def test_reconciliation_reorders_only_unsealed_cash_in_statement_order(self):
        statement = self.statement(funds=(self.csv("funds", [
            cash(TRADE_DAY, "Funds added using UPI", "Bank Receipts", 0, 50, 50),
            cash(TRADE_DAY, "Payout of 3", "Bank Payments", 3, 0, 47),
        ]),))
        broker = snapshot((stock(EQUITY, 10),), Decimal(47))
        first = reconcile_update(statement, self.history, PREVIOUS, broker)
        self.assertFalse(first.blocked)
        staged = [*self.history, first.added[-1]]
        result = reconcile_update(statement, staged, PREVIOUS, broker)
        self.assertFalse(result.blocked)
        self.assertEqual((result.new_count, result.contributions, result.withdrawals), (1, 50, 3))
        self.assertEqual(result.added, (first.added[0],))

    def test_reconcile_delayed_tender_and_bank_fund_settlements(self):
        tender = trade(TRADE_DAY, quantity="3", exchange="UNKNOWN", trade_type="sell", trade_id="BUYBACK")
        coin = trade(TRADE_DAY, quantity="2.5", segment="MF", symbol="ABC ARBITRAGE FUND", isin=FUND)
        statement = self.statement(
            EQX=(self.csv("EQX", [tender]),), MF=(self.csv("MF", [coin]),),
            settlements={
                ("EQX.csv", 2): Settlement("bank", CUTOFF, Decimal(30), "Tender bank credit"),
                ("MF.csv", 2): Settlement("bank", CUTOFF, Decimal(26), "Coin bank debit"),
            },
        )
        fund = Holding(f"MF:{FUND}", None, Decimal("2.5"), None, isin=FUND, asset_type="Mutual Fund")
        broker = snapshot((stock(EQUITY, 7), fund), Decimal(0))
        result = reconcile_update(statement, self.history, PREVIOUS, broker)
        self.assertFalse(result.blocked, result)
        self.assertEqual((result.equity, result.mutual_funds), ({EQUITY: 7}, {FUND: Decimal("2.5")}))
        self.assertEqual((result.ledger_cash, result.contributions, result.withdrawals), (0, 26, 30))
        self.assertEqual([(r["date"], r["broker_cash_delta"]) for r in result.added if r["leg"] == "cash"],
                         [(str(CUTOFF), 0), (str(CUTOFF), 0)])


class HistoricalIndiaLedgerTests(unittest.TestCase):
    def test_historical_cutoffs_and_replay_against_prepared_ledger(self):
        downloads = Path.home() / "Downloads"
        archive = downloads / "India_historical_valuation_inputs.zip"
        equity = [p for p in downloads.glob("tradebook-*-EQ*.csv") if "-EQX" not in p.name]
        eqx = list(downloads.glob("tradebook-*-EQX*.csv"))
        dividends = list(downloads.glob("dividends_*.csv"))
        funds = list(downloads.glob("ledger-*.csv"))
        mf = list(downloads.glob("tradebook-*-MF.csv"))
        if not archive.is_file() or tuple(map(len, (equity, eqx, dividends, funds, mf))) != (6, 4, 6, 1, 1):
            self.skipTest("Original Zerodha/Coin downloads and prepared historical valuation ZIP required")
        self.maxDiff = 2500
        with TemporaryDirectory() as directory, ZipFile(archive) as source:
            root = Path(directory)
            prepared = root / "prepared.csv"
            prepared.write_bytes(source.read("India_ledger_valuation_prepared.csv"))
            actions = root / "actions.csv"
            actions.write_bytes(source.read("India_corporate_actions.csv"))
            original = read_ledger_csv(prepared)
            self.assertEqual(len(original), 4093)
            self.assertEqual(tuple(original[0]), LEDGER_HEADERS)
            paths = {"EQ": self.combine(root / "EQ.csv", equity),
                     "EQX": self.combine(root / "EQX.csv", eqx),
                     "dividends": self.combine(root / "dividends.csv", dividends),
                     "MF": mf[0], "funds": funds[0], "actions": actions}
            end = PREVIOUS
            windows = {stream: (Export(path, date(2021, 4, 1), end),) for stream, path in paths.items()}
            for cutoff, expected_added in ((date(2024, 8, 29), 2313), (date(2026, 3, 31), 1265)):
                with self.subTest(cutoff=cutoff):
                    history = [row for row in original if row["date"] <= str(cutoff)]
                    expected = [row for row in original if row["date"] > str(cutoff)]
                    before = deepcopy(history)
                    statement = Statement(end, windows)
                    plan = plan_update(statement, history, cutoff)
                    self.assertEqual(plan.issues, ())
                    self.assertEqual(history, before)
                    self.assertEqual((plan.discovered, plan.skipped, len(plan.added)),
                                     (4093, len(before), len(expected)))
                    self.assertEqual(len(expected), expected_added)
                    self.compare_financial_rows(expected, plan.added)
                    replay = plan_update(statement, history + list(plan.added), end)
                    self.assertEqual((replay.discovered, replay.skipped, replay.added, replay.issues), (4093, 4093, (), ()))
            confirmed = plan_update(Statement(end, windows), original, end)
            self.assertEqual((confirmed.skipped, confirmed.added, confirmed.issues), (4093, (), ()))
            self.check_broker_checkpoints(downloads, root, archive, original, paths)

    def check_broker_checkpoints(self, downloads, root, archive, original, paths):
        from india_historical_valuation import Coverage, quantity_reconciliation, read_inputs

        checkpoints = {}
        for path in sorted(downloads.glob("holdings-*.xlsx")):
            if path.name == "Vested_Holdings.xlsx":
                continue
            tabs = read_vested_xlsx(path)
            if not {"Equity", "Mutual Funds", "Combined"} <= tabs.keys():
                continue
            day = next(date.fromisoformat(value.rsplit(" ", 1)[-1])
                       for row in tabs["Combined"] for value in row.values()
                       if value.startswith("Combined Holdings Statement as on "))
            holdings = []
            for tab in ("Equity", "Mutual Funds"):
                sheet = tabs[tab]
                header_index, fields = next((idx, {v: k for k, v in row.items()}) for idx, row in enumerate(sheet)
                                            if "ISIN" in row.values())
                for row in sheet[header_index + 1:]:
                    isin = row.get(fields["ISIN"], "")
                    if not isin.startswith("IN"):
                        continue
                    quantity = Decimal(row[fields["Quantity Available"]])
                    if tab == "Mutual Funds":
                        holdings.append(Holding(f"MF:{isin}", None, quantity, None, isin=isin, asset_type="Mutual Fund"))
                    else:
                        holdings.append(stock(isin, quantity, f"NSE:{row[fields['Symbol']]}"))
            prior_copy = checkpoints.setdefault(day, tuple(holdings))
            self.assertCountEqual(prior_copy, holdings)

        expected_counts = [14, 18, 24, 34, 28, 13]
        self.assertEqual(len(checkpoints), len(expected_counts), "Six original Zerodha holdings dates required")
        dates = dict(zip(STREAMS, ("trade_date", "trade_date", "trade_date", "posting_date", "Ex-date", "date")))
        broker_cash = {}
        with paths["funds"].open(encoding="utf-8-sig", newline="") as stream:
            cash_rows = [r for r in csv.DictReader(stream) if r["posting_date"]]
        previous = date(2021, 5, 31)
        reconstructed = {}
        for (holdings_day, holdings), count in zip(sorted(checkpoints.items()), expected_counts):
            with self.subTest(holdings_day=holdings_day):
                # The existing historical controls associate the 13 Dec
                # weekend holdings archive with the 11 Dec broker close.
                close = min(holdings_day, PREVIOUS)
                windows = {}
                for kind, path in paths.items():
                    with path.open(encoding="utf-8-sig", newline="") as stream:
                        reader = csv.DictReader(stream)
                        rows = [r for r in reader if r[dates[kind]] and r[dates[kind]] <= str(close)]
                        clipped = write_csv(root / f"checkpoint-{kind}.csv", rows, reader.fieldnames)
                    windows[kind] = (Export(clipped, date(2021, 4, 1), close),)
                last_cash = [r for r in cash_rows if r["posting_date"] <= str(close)][-1]
                broker_cash[close] = Decimal(last_cash["net_balance"])
                observed_cash = Decimal("869773.49") if close == PREVIOUS else broker_cash[close]
                broker = replace(snapshot(holdings, observed_cash, holdings_day), cash_as_of=str(close))
                history = [row for row in original if row["date"] <= str(previous)]
                result = reconcile_update(Statement(close, windows), history, previous, broker)
                self.assertEqual(result.issues, ())
                self.assertTrue(result.cash_reconciled, result.cash_issues)
                self.assertEqual(result.ledger_cash, broker_cash[close])
                actual = result.equity | result.mutual_funds
                self.assertEqual(len(actual), count)
                self.assertEqual(actual, {h.isin: h.quantity for h in holdings})
                if holdings_day == close:
                    self.assertFalse(result.blocked, result)
                    self.assertEqual(result.new_count, sum(str(previous) < r["date"] <= str(close) for r in original))
                else:
                    self.assertTrue(result.blocked)
                    self.assertIn("Broker holdings snapshot is dated 2026-12-13", result.holdings_issues[0])
                    self.assertEqual((len(result.equity), len(result.mutual_funds), result.broker_cash),
                                     (11, 2, Decimal("869773.49")))
                reconstructed[close] = actual
                previous = close
        audit = Coverage()
        report = quantity_reconciliation(read_inputs(archive), reconstructed, audit)
        self.assertEqual(len(report), 6)
        self.assertFalse(audit.blockers)

    @staticmethod
    def combine(target, paths):
        rows = []
        for path in sorted(paths):
            with path.open(encoding="utf-8-sig", newline="") as stream:
                reader = csv.DictReader(stream)
                headers = reader.fieldnames
                rows.extend(reader)
        return write_csv(target, rows, headers)

    def compare_financial_rows(self, expected, actual):
        import_fields = {"source_file", "source_row", "note", "flow_evidence"}
        numeric = ("quantity_delta", "unit_price", "broker_cash_delta", "broker_cash_balance",
                   "gross_dividend_entitlement", "external_flow_inr", "distribution_gross_inr")
        identity = [field for field in LEDGER_HEADERS if field not in import_fields and field not in numeric]
        indexed = defaultdict(list)
        for row in expected:
            indexed[tuple(row[field] for field in identity)].append(row)
        for row in actual:
            key = tuple(row[field] for field in identity)
            options = indexed[key]
            for index, old in enumerate(options):
                if all((row[field] == old[field] == "") or
                       (row[field] != "" and old[field] != "" and
                        abs(Decimal(old[field]) - Decimal(row[field])) <= Decimal("0.000001"))
                       for field in numeric):
                    options.pop(index)
                    break
            else:
                self.fail(f"No validated financial match for {row}")
        self.assertFalse(any(indexed.values()))


if __name__ == "__main__":
    unittest.main()
