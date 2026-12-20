"""US statement reconciliation and portfolio-command write boundaries."""
from contextlib import redirect_stdout
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
from io import StringIO
import unittest
from unittest.mock import Mock, patch

import portfolio as tracker
import us_transaction_ledger as ledger

D = Decimal
DAY = ledger.day("2026-11-24")
BASE = D("87.584104")
SEED = [DAY, "10:00:00", "Vested", "Deposit", None, None, None, 1000, None,
        1000, 0, 1000, 1000, None, "External contribution", "Historical export", None]
RAW_SEED = [DAY, "10:00:00", "CSR", 1000, "USD", 1000, "Deposit"]


def purchase(day, time, balance, event_id=None):
    raw = [day, time, "SPUR", 50, "USD", balance, "Example Corp Market Buy", event_id]
    detail = [day, time, "Example Corp", "DEMO", "Buy", "Market", 1, 49, 50, 1, "USD"]
    return raw, detail


def statement(cutoff=DAY + 1, raw=(), trades=(), income=(), manual=(), fidelity=BASE):
    return ledger.Statement((tuple(tuple(row) + (None,) * (8 - len(row)) for row in (RAW_SEED, *raw)), trades, income),
                            cutoff, fidelity, tuple(manual))


def plan(data, shares=None, cash=1000, history=None):
    return ledger.plan_update(data, [SEED] if history is None else history, DAY, BASE,
                              shares or {}, D(cash) + BASE, "2026-11-26")


def grid(rows, offset=0):
    return {(r, col): tracker.ledger_cell(cell) for r, row in enumerate(rows, offset)
            for col, cell in enumerate(row) if cell is not None}


class ReconciliationTests(unittest.TestCase):
    def test_purchase_uses_net_cash_and_survives_replay(self):
        raw, trade = purchase(DAY + 1, "10:35:10", 950, "trade-1")
        data = statement(raw=[raw], trades=[trade])
        result = plan(data, {"DEMO": D(1)}, 950)
        self.assertFalse(result.blocked)
        self.assertEqual((result.discovered, result.skipped, len(result.added)), (2, 1, 1))
        self.assertEqual(result.added[0][5:12], [1, 49, -50, 1, -50, 0, 0])
        replay = plan(data, {"DEMO": D(1)}, 950, [row for row, _ in result.ordered])
        self.assertFalse(replay.blocked)
        self.assertEqual((replay.skipped, replay.added), (2, []))

    def test_recent_export_reuses_verified_history_and_survives_replay(self):
        anchor, anchor_trade = purchase(DAY, "12:00:00", 950)
        seed = [DAY - 1, *SEED[1:]]
        full = ledger.Statement(([[DAY - 1, *RAW_SEED[1:], None], anchor], [anchor_trade], []), DAY, BASE)
        initial = plan(full, {"DEMO": D(1)}, 950, [seed])
        history = [row for row, _ in initial.ordered]
        new, new_trade = purchase(DAY + 1, "10:35:10", 900, "trade-1")
        recent = ledger.Statement(([anchor, new], [anchor_trade, new_trade], []), DAY + 1, BASE)
        result = plan(recent, {"DEMO": D(2)}, 900, history)
        self.assertFalse(result.blocked, (result.issues, result.cash_issues))
        self.assertEqual((result.discovered, result.skipped, len(result.added)), (2, 1, 1))
        self.assertEqual(result.ordered[:2], list(zip(history, range(2))))
        replay = plan(recent, {"DEMO": D(2)}, 900, [row for row, _ in result.ordered])
        self.assertFalse(replay.blocked)
        self.assertEqual((replay.skipped, replay.added), (2, []))

    def test_recent_export_without_overlap_blocks_even_when_cash_balances(self):
        new, trade = purchase(DAY + 1, "10:35:10", 950)
        recent = ledger.Statement(([new], [trade], []), DAY + 1, BASE)
        first = plan(recent, {"DEMO": D(1)}, 950)
        self.assertEqual(first.cash_issues, [])
        self.assertIn("no matching transaction", first.issues[0])
        replay = plan(recent, {"DEMO": D(1)}, 950, [row for row, _ in first.ordered])
        self.assertEqual(replay.skipped, 1)
        self.assertIn("no matching transaction", replay.issues[0])

    def test_recent_export_blocks_missing_rows_on_first_day(self):
        first, first_trade = purchase(DAY, "12:00:00", 950)
        second, second_trade = purchase(DAY, "12:05:00", 900)
        old_seed = [DAY - 1, *SEED[1:]]
        raw_seed = [DAY - 1, *RAW_SEED[1:], None]
        full = ledger.Statement(([raw_seed, first, second], [first_trade, second_trade], []), DAY, BASE)
        initial = plan(full, {"DEMO": D(2)}, 900, [old_seed])
        self.assertFalse(initial.blocked)
        recent = ledger.Statement(([second], [second_trade], []), DAY + 1, BASE)
        result = plan(recent, {"DEMO": D(2)}, 900, [row for row, _ in initial.ordered])
        self.assertEqual(result.cash_issues, [])
        self.assertIn("missing 1 ledger record", result.issues[0])

    def test_distinct_identical_trades_follow_balance_chain(self):
        old, trade = purchase(DAY + 1, "10:35:10", 950)
        new, _ = purchase(DAY + 1, "10:35:10", 900)
        data = statement(raw=[new, old], trades=[trade, trade])
        result = plan(data, {"DEMO": D(2)}, 900)
        self.assertFalse(result.blocked)
        self.assertEqual([row[12] for row in result.added], [950, 900])
        replay = plan(data, {"DEMO": D(2)}, 900, [row for row, _ in result.ordered])
        self.assertEqual((replay.skipped, replay.added), (3, []))
        self.assertFalse(replay.blocked)

    def test_deposit_requires_evidence_and_is_external(self):
        raw = [DAY + 1, "11:00:00", "CSR", 250, "USD", 1250, "Deposit"]
        unresolved = plan(statement(raw=[raw]), cash=1250)
        self.assertTrue(unresolved.blocked)
        self.assertIn("unresolved classification", unresolved.issues[0])
        manual = [DAY + 1, "BANK DEPOSIT", "11:00:00", None, None, None, "Confirmed Indian bank"]
        result = plan(statement(raw=[raw], manual=[manual]), cash=1250)
        self.assertFalse(result.blocked)
        self.assertEqual(result.added[0][11], 250)

    def test_msft_sale_and_receipt_have_no_external_flow(self):
        open_shares = [DAY, None, "MSFT stock account", "Opening shares", "MSFT", 3, None, None,
                       None, 0, 0, 0, None, None, "Opening balance", "Seed", None]
        sale = [DAY + 1, "MSFT SALE", "10:00:00", 1, 200, "MSFT-A", "Fidelity sale"]
        receipt = [DAY + 1, "MSFT TRANSFER", "11:00:00", None, None, "MSFT-A", "Matched receipt"]
        raw = [DAY + 1, "11:00:00", "CSR", 200, "USD", 1200, "Deposit"]
        sale_only = plan(statement(manual=[sale]), {"MSFT": D(2)}, history=[open_shares, SEED])
        self.assertFalse(sale_only.blocked)
        self.assertEqual(sale_only.transit, 200)
        result = plan(statement(raw=[raw], manual=[sale, receipt]), {"MSFT": D(2)}, 1200,
                      [row for row, _ in sale_only.ordered])
        self.assertFalse(result.blocked)
        self.assertEqual((result.transit, result.added[0][10:12]), (0, [-200, 0]))
        self.assertEqual(result.added[0][13:15], ["MSFT-A", "Internal transfer"])

    def test_combined_msft_receipt_and_duplicate_link(self):
        first = [DAY + 1, None, 'MSFT stock account', 'Sell', 'MSFT', -1, None, 200, None, 0, 200, 0, None, 'A', None, None, None]
        second = [DAY + 1, None, 'MSFT stock account', 'Sell', 'MSFT', -1, None, 100, None, 0, 100, 0, None, 'B', None, None, None]
        row = [DAY + 2, '11:00:00', 'Vested', 'Deposit', None, None, None, 299.6, None, 299.6, 0, 0, None, None, None, None, None]
        instruction = ('MSFT TRANSFER', [DAY + 2, 'MSFT TRANSFER', '11:00:00', None, '-0.40', 'A,B', 'Settlement fee'])
        used = set()
        ledger.classify(row, instruction, {'A': first, 'B': second}, used)
        self.assertEqual((row[10], row[13], used), (-300, 'A,B', {'A', 'B'}))
        with self.assertRaises(ledger.LedgerError):
            ledger.classify(row, instruction, {'A': first, 'B': second}, used)

    def test_fidelity_cash_movement_updates_running_cash_without_rewriting_baseline(self):
        raw = statement(fidelity=BASE + 3)
        missing = ledger.plan_update(raw, [SEED], DAY, BASE, {}, D(1003) + BASE, "2026-11-26")
        self.assertIn("supply the underlying cash movements", missing.cash_issues[0])
        manual = [DAY + 1, "FIDELITY INTEREST", None, None, 3, "interest-1", "Statement"]
        raw = statement(manual=[manual], fidelity=BASE + 3)
        result = ledger.plan_update(raw, [SEED], DAY, BASE, {}, D(1003) + BASE, "2026-11-26")
        self.assertFalse(result.blocked)
        self.assertTrue(result.fidelity_changed)
        self.assertEqual((result.fidelity_change, result.added[0][11]), (3, 0))

    def test_fidelity_dividend_transfer_counts_once_before_and_after_receipt(self):
        transfer = [DAY + 1, "FIDELITY TRANSFER", "10:00:00", None, BASE + 5, "FID-1", "Dividend transfer"]
        adjustment = [DAY + 1, "FIDELITY CASH ADJUSTMENT", "09:00:00", None, 5, "FID-adj", "Previously held cash"]
        pending = ledger.plan_update(statement(manual=[adjustment, transfer], fidelity=0), [SEED], DAY,
                                     BASE, {}, D(1000), "2026-11-26")
        self.assertFalse(pending.blocked, (pending.issues, pending.cash_issues))
        self.assertEqual((pending.transit, pending.fidelity_change), (BASE + 5, -BASE))
        self.assertEqual([row[11] for row in pending.added], [0, 0])
        history = [row for row, _ in pending.ordered]
        receipt = [DAY + 2, "11:00:00", "CSR", BASE + 5, "USD", D(1000) + BASE + 5, "Deposit"]
        match = [DAY + 2, "FIDELITY TRANSFER RECEIPT", "11:00:00", None, None, "FID-1", "Credit confirmed"]
        data = statement(cutoff=DAY + 2, raw=[receipt], manual=[match], fidelity=0)
        settled = ledger.plan_update(data, history, DAY + 1, BASE, {}, D(1000) + BASE + 5, "2026-11-26")
        self.assertFalse(settled.blocked, (settled.issues, settled.cash_issues))
        self.assertEqual((settled.transit, settled.added[0][11]), (0, 0))
        self.assertEqual(settled.vested, pending.vested + pending.transit)

    def test_fidelity_proxy_allows_cent_rounded_statement(self):
        result = plan(statement(fidelity=D("87.58")))
        self.assertFalse(result.blocked)
        self.assertFalse(result.fidelity_changed)

    def test_late_split_preserves_existing_transactions(self):
        buy, detail = purchase(DAY, "12:00:00", 950)
        initial = plan(statement(cutoff=DAY, raw=[buy], trades=[detail]), {"DEMO": D(1)}, 950)
        existing = [row for row, _ in initial.ordered]
        split = [DAY, "12:30:00", "STOCK_SPLIT", 0, "USD", 950, "Split"]
        interest = [DAY + 1, "09:00:00", "INT", 1, "USD", 951, "Interest"]
        income = [DAY + 1, "09:00:00", "Interest", None, 1, "USD"]
        other = plan(statement(raw=[buy, interest], trades=[detail], income=[income]), {"DEMO": D(1)}, 951, existing)
        history = [row for row, _ in other.ordered]
        manual = [DAY, "VESTED SPLIT", "12:30:00", 2, None, None, "Broker split", "DEMO"]
        updated = plan(statement(raw=[buy, split, interest], trades=[detail], income=[income], manual=[manual]),
                       {"DEMO": D(3)}, 951, history)
        self.assertFalse(updated.blocked)
        self.assertEqual([index for _, index in updated.ordered], [0, 1, None, 2])
        self.assertEqual([row for row, index in updated.ordered if index is not None], history)

    def test_corporate_action_needs_explicit_signed_share_change(self):
        buy, detail = purchase(DAY + 1, "10:00:00", 950)
        split = [DAY + 1, "13:00:00", "STOCK_SPLIT", 0, "USD", 950, "Split"]
        instruction = [DAY + 1, "VESTED SPLIT", "13:00:00", 2, None, None, "Broker split", "DEMO"]
        result = plan(statement(raw=[buy, split], trades=[detail], manual=[instruction]), {"DEMO": D(3)}, 950)
        self.assertFalse(result.blocked)
        self.assertEqual(result.added[-1][3:6], ["Stock split", "DEMO", 2])
        self.assertEqual(result.added[-1][11], 0)


class LedgerWriteTests(unittest.TestCase):
    def setUp(self):
        cells = grid([ledger.LEDGER_HEADERS, [*SEED, *tracker.ledger_formula(6)]], 4)
        for c, value in enumerate(tracker.ledger_formula(6), 17):
            cells[(5, c)] = {"userEnteredValue": {"formulaValue": value}}
        cells[(5, 17)]["effectiveValue"] = {"numberValue": 1000}
        cells[(5, 19)]["effectiveValue"] = {"numberValue": 0}
        cells[(16, 21)] = tracker.ledger_cell(1000)
        cells[(67, 21)] = tracker.ledger_cell(BASE)
        self.grids = {"US Transaction Ledger": cells,
                      "US Performance Control": {(1, 1): tracker.ledger_cell(DAY)}}
        self.statement = statement()
        self.props = {"US Transaction Ledger": {"gridProperties": {"rowCount": 1000}}}
        self.source = tracker.PortfolioInput("US", (), "2026-11-25", tracker.US_SHEET_SOURCE, D(1000) + BASE)
        self.reader = Mock()
        self.reader.get.return_value = {"sheets": [{"data": [{"startRow": 1, "startColumn": 1,
            "rowData": [{"values": [tracker.ledger_cell(DAY + 1)]}]}]}]}

    def update(self):
        with (patch.object(tracker, "ledger_snapshot", side_effect=lambda *_: (deepcopy(self.grids), self.props)),
              patch.object(tracker, "capture_google"), patch.object(tracker, "load_us_sheet", return_value=self.source),
              patch.object(tracker, "collect_us_statement", return_value=self.statement),
              redirect_stdout(StringIO()) as output):
            success = tracker.update_us_ledger(self.reader, tracker.US_LEDGER_WORKBOOK, {"US": {}}, {})
        return success, output.getvalue()

    def test_snapshot_reads_only_ledger_and_cutoff_ranges(self):
        sheets = [{"properties": {"title": title, "sheetId": sheet_id,
                   "gridProperties": {"rowCount": 1000}}}
                  for title, sheet_id in tracker.US_LEDGER_SHEETS.items()]
        self.reader.get.side_effect = [{"sheets": sheets}, {"sheets": sheets}]
        snapshot, _ = tracker.ledger_snapshot(self.reader, tracker.US_LEDGER_WORKBOOK)
        self.assertEqual(set(snapshot), {"US Transaction Ledger", "US Performance Control"})
        self.assertEqual(self.reader.get.call_args.kwargs["ranges"],
                         ["'US Transaction Ledger'!A5:Y1000", "'US Performance Control'!B2"])

    def test_no_activity_advances_cutoff_only(self):
        ok, message = self.update()
        self.assertTrue(ok, message)
        self.reader.batch_update.assert_called_once_with(tracker.US_LEDGER_WORKBOOK, [
            tracker.cell_request(1855064932, 1, 1, {"numberValue": DAY + 1})])
        self.assertIn("0 new added", message)

    def test_failed_reconciliation_prevents_writes_and_cutoff(self):
        self.source = tracker.PortfolioInput("US", (), "2026-11-25", tracker.US_SHEET_SOURCE, D(999) + BASE)
        ok, output = self.update()
        self.assertFalse(ok)
        self.reader.batch_update.assert_not_called()
        self.assertIn("cash reconciliation: FAIL", output)
        self.assertIn("Prior confirmed cutoff: 2026-11-24", output)

    def test_purchase_appends_a_to_t_and_verifies_before_cutoff(self):
        raw, trade = purchase(DAY + 1, "10:30:00", 950, "trade-1")
        self.statement = statement(raw=[raw], trades=[trade])
        self.source = tracker.PortfolioInput("US", (tracker.Holding("NASDAQ:DEMO", "Example", D(1), D(49)),),
                                            "2026-11-25", tracker.US_SHEET_SOURCE, D(950) + BASE)
        before = deepcopy(self.grids)
        writes = []

        def apply(_, requests):
            for request in requests:
                change = request["updateCells"]
                bounds = change["range"]
                writes.append(bounds)
                tab = next(title for title, sid in tracker.US_LEDGER_SHEETS.items() if sid == bounds["sheetId"])
                for r, row in enumerate(change["rows"], bounds["startRowIndex"]):
                    for c, cell in enumerate(row["values"], bounds["startColumnIndex"]):
                        self.grids[tab][(r, c)] = cell
                if bounds["endColumnIndex"] == 20:
                    self.grids[tab][(6, 17)]["effectiveValue"] = {"numberValue": 950}
                    self.grids[tab][(6, 19)]["effectiveValue"] = {"numberValue": 0}

        self.reader.batch_update.side_effect = apply
        ok, output = self.update()
        self.assertTrue(ok, output)
        self.assertIn("1 new added", output)
        self.assertEqual(writes[0], {"sheetId": 1840261205, "startRowIndex": 6, "endRowIndex": 7,
                                     "startColumnIndex": 0, "endColumnIndex": 20})
        self.assertEqual(writes[-1]["sheetId"], 1855064932)
        self.assertEqual(before["US Transaction Ledger"][(5, 0)], self.grids["US Transaction Ledger"][(5, 0)])
        self.assertEqual(before["US Transaction Ledger"][(67, 21)], self.grids["US Transaction Ledger"][(67, 21)])
        self.assertEqual(set(self.grids), {"US Transaction Ledger", "US Performance Control"})


class LocalStatementTests(unittest.TestCase):
    def test_local_worksheet_headers_map_by_name_and_keep_broker_ids(self):
        tabs = {}
        for title, headers in ledger.EXPORT_HEADERS.items():
            columns = list(reversed(headers.split("|")))
            if title == "All Transactions":
                columns.append("Transaction ID")
            tabs[title] = [dict(zip("ABCDEFGHIJK", columns))]
        tabs["All Transactions"].append({"A": "Deposit", "B": "1000", "C": "USD",
            "D": "1000", "E": "CSR", "F": "10:00:00", "G": "2026-11-24", "H": "broker-42"})
        exports = ledger.read_exports(tabs)
        self.assertEqual(exports[0][0], ("2026-11-24", "10:00:00", "CSR", "1000",
                                          "USD", "1000", "Deposit", "broker-42"))
        self.assertEqual(exports[1:], ([], []))

    def test_collects_missing_fidelity_activity_and_coverage_from_cli(self):
        exports = statement().exports
        answers = ["2026-11-25", "90.584104", "FIDELITY INTEREST", "2026-11-25",
                   "", "3", "interest-1", "Closing statement", ""]
        with (patch("builtins.input", side_effect=answers), redirect_stdout(StringIO()),
              patch.object(tracker, "read_vested_xlsx") as read,
              patch.object(ledger, "read_exports", return_value=exports)):
            result = tracker.collect_us_statement({"us_transactions": "export.xlsx"}, DAY, "2026-11-25", ledger)
        read.assert_called_once_with(tracker.ROOT / "export.xlsx")
        self.assertEqual(result.cutoff, DAY + 1)
        self.assertEqual(result.fidelity, BASE + 3)
        actions, _ = ledger.manual_activity(result.manual, result.cutoff)
        self.assertEqual((actions[0][2], actions[0][3], actions[0][7]), ("Fidelity", "Interest", 3))

    def test_blank_coverage_blocks_statement(self):
        with (patch("builtins.input", return_value=""), redirect_stdout(StringIO()),
              patch.object(tracker, "read_vested_xlsx"),
              patch.object(ledger, "read_exports", return_value=statement().exports)):
            with self.assertRaisesRegex(tracker.ValidationError, "Required US statement"):
                tracker.collect_us_statement({"us_transactions": "export.xlsx"}, DAY, "2026-11-25", ledger)

    def test_unposted_deposit_requests_classification(self):
        raw = [DAY + 1, "11:00:00", "CSR", 250, "USD", 1250, "Deposit", None]
        data = statement(raw=[raw])
        initial = plan(data, cash=1250)
        with patch("builtins.input", side_effect=["BANK DEPOSIT", "Indian bank"]), redirect_stdout(StringIO()):
            classified = tracker.collect_vested_classifications(initial, ledger)
        checked = plan(replace(data, manual=tuple(classified)), cash=1250)
        self.assertFalse(checked.blocked)
        self.assertEqual(checked.added[0][11], 250)
