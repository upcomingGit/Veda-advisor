import contextlib
import copy
import csv
import io
import json
import re
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from zipfile import ZipFile

import india_portfolio_update as update
import india_transaction_ledger as ledger
import portfolio as tracker
from test_india_transaction_ledger import (
    CUTOFF, EQUITY, FUND, PREVIOUS, TRADE_DAY, cash, legacy_trade, snapshot, stock, trade, write_csv,
)


BOOK = tracker.US_LEDGER_WORKBOOK
SELECTION = tracker.DEFAULT_SHEETS["IN"]
PORTFOLIO, LEDGER, CONTROL = (SELECTION["title"], update.LEDGER, update.CONTROL)
NUMERIC = {"quantity_delta", "unit_price", "broker_cash_delta", "broker_cash_balance", "gross_dividend_entitlement",
           "source_row", "external_flow_inr", "distribution_gross_inr"}


def serial(day):
    return (day - update.EPOCH).days


def entered(value):
    return tracker.ledger_cell(value)


class MemorySheets:
    """Google grid and batch shapes, with independently injected interruptions."""

    def __init__(self, broker, history, cutoff=PREVIOUS, spare=1):
        self.events = []
        self.combined_reads = 0
        self.on_combined_read = lambda *_: None
        self.on_batch = lambda *_: None
        self.after_batch = lambda *_: None
        self.close = Mock()
        self.properties = {
            title: {"properties": {"title": title, "sheetId": sid,
                                   "gridProperties": {"rowCount": rows, "columnCount": columns}}}
            for title, sid, rows, columns in ((PORTFOLIO, 101, 31, 25), (LEDGER, 102, 5 + len(history) + spare, 20),
                                             (CONTROL, 103, 55, 32))
        }
        headers = [alias[0] for alias in tracker.sheet_headers("IN").values()]
        self.properties[PORTFOLIO]["tables"] = [{
            "name": SELECTION["table_name"], "tableId": "india-table", "range": {
                "sheetId": 101, "startRowIndex": 9, "endRowIndex": max(20, 13 + len(broker.holdings)), "startColumnIndex": 0,
                "endColumnIndex": len(headers),
            },
        }]
        self.properties[PORTFOLIO]["merges"] = [{"startRowIndex": 1, "endRowIndex": 2,
                                                "startColumnIndex": 0, "endColumnIndex": 2}]
        self.cells = {title: {} for title in self.properties}
        self.cells[PORTFOLIO].update({(9, i): entered(h) for i, h in enumerate(headers)})
        self.put(PORTFOLIO, 1, 0, "Holdings & Cash As Of")
        self.put(PORTFOLIO, 1, 2, serial(ledger._snapshot_day(broker.holdings_as_of, "test holdings")))
        self.put(PORTFOLIO, 2, 0, "Last Refreshed")
        meta = {field: getattr(broker, field) for field in ("holdings_as_of", "cash_as_of", "cash_source")}
        meta["isins"] = {h.ticker: h.isin for h in broker.holdings if h.isin}
        self.put(PORTFOLIO, 2, 1, 46370, note=f"[Portfolio sync]\n{json.dumps(meta)}\n[/Portfolio sync]")
        self.put(PORTFOLIO, 3, 3, "Broker Cash (₹)")
        self.put(PORTFOLIO, 4, 3, broker.cash)
        for r, holding in enumerate(broker.holdings, 10):
            self.put(PORTFOLIO, r, headers.index("Exchange:Ticker"), holding.ticker)
            self.put(PORTFOLIO, r, headers.index("Quantity"), holding.quantity)
            self.put(PORTFOLIO, r, headers.index("My Action"), "Hold for review", note="User judgment")
            self.cells[PORTFOLIO][r, headers.index("Current Market Price (₹)")] = {
                "userEnteredValue": {"formulaValue": '=GOOGLEFINANCE("NSE:ABC","price")'},
                "effectiveValue": {"numberValue": 100},
            }
        for c, name in enumerate(ledger.LEDGER_HEADERS):
            self.put(LEDGER, 4, c, name)
        for r, row in enumerate(history, 5):
            for c, name in enumerate(ledger.LEDGER_HEADERS):
                value = row[name]
                if value in ("", None):
                    continue
                if name == "date":
                    value = serial(ledger._day(value))
                elif name in NUMERIC:
                    value = Decimal(str(value))
                self.put(LEDGER, r, c, value)
            self.cells[LEDGER][r, 0]["userEnteredFormat"] = {"numberFormat": {"type": "DATE", "pattern": "dd-mmm-yyyy"}}
        self.put(CONTROL, 0, 0, "INDIA PERFORMANCE — CONSOLIDATED")
        self.put(CONTROL, 0, 3, "INDIA INCREMENTAL CONTROLS")
        self.put(CONTROL, 1, 3, "Confirmed broker cutoff")
        self.put(CONTROL, 1, 1, serial(PREVIOUS))
        self.put(CONTROL, 1, 4, serial(cutoff), userEnteredFormat={"numberFormat": {"type": "DATE"}})
        self.put(CONTROL, 6, 4, serial(PREVIOUS))
        self.put(CONTROL, 7, 4, "archived-ledger-seal")

    def put(self, sheet, r, c, value, **extra):
        self.cells[sheet][r, c] = entered(value) | extra

    @property
    def writes(self):
        return [kind for action, kind in self.events if action == "write"]

    def cutoff(self):
        return tracker._entered(self.cells[CONTROL][1, 4])

    def get(self, spreadsheet_id, *, ranges=None):
        if spreadsheet_id != BOOK:
            raise AssertionError("Unexpected workbook")
        if ranges is None:
            return {"spreadsheetId": BOOK, "sheets": copy.deepcopy(list(self.properties.values()))}
        kind = "combined" if len(ranges) == 3 else "cutoff" if ranges == [f"'{CONTROL}'!E2"] else "holdings"
        self.events.append(("read", kind))
        if kind == "combined":
            self.combined_reads += 1
            self.on_combined_read(self, self.combined_reads)
        sheets = []
        for region in ranges:
            title, first_col, first_row, end_col, end_row = re.fullmatch(
                r"'([^']+)'!([A-Z]+)(\d+)(?::([A-Z]+)(\d+))?", region).groups()
            c0 = self.column(first_col) - 1
            r0 = int(first_row) - 1
            c1 = self.column(end_col or first_col)
            r1 = int(end_row or first_row)
            selected = {(r, c): cell for (r, c), cell in self.cells[title].items() if r0 <= r < r1 and c0 <= c < c1}
            end = max((r + 1 for r, _ in selected), default=r0)
            data = [{"values": [selected.get((r, c), {}) for c in range(c0, c1)]} for r in range(r0, end)]
            sheets.append(copy.deepcopy(self.properties[title]) |
                          {"data": [{"startRow": r0, "startColumn": c0, "rowData": data}]})
        return {"spreadsheetId": BOOK, "sheets": sheets}

    @staticmethod
    def column(letters):
        result = 0
        for letter in letters:
            result = result * 26 + ord(letter) - 64
        return result

    def batch_update(self, spreadsheet_id, requests):
        by_id = {v["properties"]["sheetId"]: k for k, v in self.properties.items()}
        kind = "cutoff" if requests[0].get("updateCells", {}).get("range", {}).get("sheetId") == 103 else "ledger"
        self.events.append(("write", kind))
        self.on_batch(self, kind)
        for request in requests:
            if "appendDimension" in request:
                grow = request["appendDimension"]
                assert grow["dimension"] == "ROWS" and grow["sheetId"] == 102
                self.properties[LEDGER]["properties"]["gridProperties"]["rowCount"] += grow["length"]
                continue
            change = request["updateCells"]
            bounds = change["range"]
            name = by_id[bounds["sheetId"]]
            if name == CONTROL:
                assert (bounds["startRowIndex"], bounds["startColumnIndex"]) == (1, 4)
            else:
                assert name == LEDGER and bounds["startRowIndex"] > 5 and bounds["endColumnIndex"] == 20
            for r, row in enumerate(change["rows"], bounds["startRowIndex"]):
                for c, value in enumerate(row["values"], bounds["startColumnIndex"]):
                    stored = self.cells[name].setdefault((r, c), {})
                    for field in change["fields"].split(","):
                        if field in value:
                            stored[field] = copy.deepcopy(value[field])
                        else:
                            stored.pop(field, None)
        self.after_batch(self, kind)


class IndiaPortfolioIntegrationTests(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        baseline = patch.object(update, "BASELINE_ROWS", 1)
        baseline.start()
        self.addCleanup(baseline.stop)
        self.stock = stock(EQUITY, 12)
        self.fund = tracker.Holding(f"MF:{FUND}", None, Decimal("1.25"), None, isin=FUND, asset_type="Mutual Fund")
        self.broker = snapshot((self.stock, self.fund), Decimal(50))
        self.statement = self.statements()
        self.client = Mock()

    def statements(self, *, no_activity=False, price="10.50"):
        ranges = {key: (ledger.Export(None, PREVIOUS, CUTOFF),) for key in update.EXPORT_LABELS}
        trades = [trade(PREVIOUS, price=price)]
        if not no_activity:
            trades.append(trade(TRADE_DAY, trade_id="99", quantity=2))
            postings = [cash(TRADE_DAY, "Funds added using UPI", "Bank Receipts", 0, 100, 100),
                        cash(TRADE_DAY, "Net settlement for Equity", "Book Voucher", 50, 0, 50)]
            coin = trade(TRADE_DAY, symbol="ABC FUND", isin=FUND, segment="MF", quantity="1.25", trade_id="74")
            ranges["MF"] = (ledger.Export(write_csv(self.root / "MF.csv", [coin]), PREVIOUS, CUTOFF),)
            ranges["funds"] = (ledger.Export(write_csv(self.root / "funds.csv", postings), PREVIOUS, CUTOFF),)
        ranges["EQ"] = (ledger.Export(write_csv(self.root / "EQ.csv", trades), PREVIOUS, CUTOFF),)
        return ledger.Statement(CUTOFF, ranges)

    def sheets(self, broker=None, **kwargs):
        return MemorySheets(broker or self.broker, [legacy_trade()], **kwargs)

    def run_ledger(self, sheets, broker=None, statement=None):
        output = io.StringIO()
        with patch.object(update, "collect_statement", return_value=statement or self.statement), contextlib.redirect_stdout(output):
            ok = update.update_ledger(tracker, sheets, BOOK, SELECTION, broker or self.broker, self.client)
        return ok, output.getvalue()

    def test_append_expands_reads_back_and_only_then_advances_e2(self):
        sheets = self.sheets()
        untouched = copy.deepcopy(sheets.cells[PORTFOLIO])
        sealed = copy.deepcopy({key: value for key, value in sheets.cells[LEDGER].items() if key[0] <= 5})
        old_control = copy.deepcopy(sheets.cells[CONTROL])
        ok, output = self.run_ledger(sheets)
        self.assertTrue(ok, output)
        self.assertEqual(sheets.writes, ["ledger", "cutoff"])
        self.assertEqual(sheets.cutoff(), serial(CUTOFF))
        self.assertEqual(sheets.properties[LEDGER]["properties"]["gridProperties"]["rowCount"], 10)
        ledger_write = sheets.events.index(("write", "ledger"))
        cutoff_write = sheets.events.index(("write", "cutoff"))
        self.assertEqual(sheets.events[ledger_write + 1:cutoff_write], [("read", "combined"), ("read", "combined")])
        self.assertEqual(sheets.events[-1], ("read", "cutoff"))
        self.assertEqual(sheets.cells[PORTFOLIO], untouched)
        self.assertEqual({key: value for key, value in sheets.cells[LEDGER].items() if key[0] <= 5}, sealed)
        self.assertEqual(sheets.cells[LEDGER][9, 0]["userEnteredFormat"], sealed[5, 0]["userEnteredFormat"])
        self.assertEqual({k: v for k, v in sheets.cells[CONTROL].items() if k != (1, 4)},
                         {k: v for k, v in old_control.items() if k != (1, 4)})
        self.assertEqual(sheets.cells[CONTROL][1, 4]["userEnteredFormat"], old_control[1, 4]["userEnteredFormat"])
        self.assertTrue(self.run_ledger(sheets)[0])
        self.assertEqual(sheets.writes, ["ledger", "cutoff"])

    def test_no_activity_advances_only_e2(self):
        broker = snapshot((stock(EQUITY, 10),), Decimal(0))
        sheets = self.sheets(broker)
        before = copy.deepcopy(sheets.cells[LEDGER])
        ok, output = self.run_ledger(sheets, broker, self.statements(no_activity=True))
        self.assertTrue(ok, output)
        self.assertEqual((sheets.writes, sheets.cutoff(), sheets.cells[LEDGER]), (["cutoff"], serial(CUTOFF), before))

    def test_installed_cutoff_formula_uses_calculated_date_and_is_preserved(self):
        book = self.sheets()
        cell = {"userEnteredValue": {"formulaValue": "=MAX(A32:A)"},
                "effectiveValue": {"numberValue": serial(PREVIOUS)}}
        book.cells[CONTROL][1, 1] = copy.deepcopy(cell)
        ok, output = self.run_ledger(book)
        self.assertTrue(ok, output)
        self.assertEqual(book.cells[CONTROL][1, 1], cell)
        self.assertEqual(book.writes, ["ledger", "cutoff"])

    def test_invalid_calculated_cutoff_and_formula_broker_cutoff_block_writes(self):
        for address, cell, expected in (
            ((1, 1), {"userEnteredValue": {"formulaValue": "=MAX(A32:A)"},
                      "effectiveValue": {"errorValue": {"type": "REF"}}}, "B2 calculated cutoff"),
            ((1, 4), {"userEnteredValue": {"formulaValue": "=B2"},
                      "effectiveValue": {"numberValue": serial(PREVIOUS)}}, "E2"),
        ):
            with self.subTest(address=address):
                book = self.sheets()
                book.cells[CONTROL][address] = cell
                ok, output = self.run_ledger(book)
                self.assertFalse(ok)
                self.assertIn(expected, output)
                self.assertEqual(book.writes, [])

    def test_missing_holding_isin_requires_exact_broker_instrument(self):
        broker = replace(self.broker, holdings=(replace(self.stock, isin=None), self.fund))
        sheets = self.sheets(broker)
        self.client.instruments.return_value = [{"tradingsymbol": "ABC", "instrument_type": "EQ", "isin": EQUITY}]
        ok, output = self.run_ledger(sheets, broker)
        self.assertTrue(ok, output)
        self.client.instruments.assert_called_once_with("NSE")
        self.assertEqual(sheets.writes, ["ledger", "cutoff"])

    def test_new_same_day_listing_uses_exact_tradebook_isin_without_master_isin(self):
        new = stock("INE123A01038", 2, "BSE:NEW-SERIES")
        broker = snapshot((stock(EQUITY, 10), replace(new, isin=None)), Decimal(0))
        sheets = self.sheets(broker)
        statement = self.statements(no_activity=True)
        new_trade = trade(CUTOFF, symbol="NEW-SERIES", isin=new.isin, exchange="BSE", trade_id="3100", quantity=2)
        path = write_csv(self.root / "Equity-new.csv", [trade(PREVIOUS), new_trade])
        statement = replace(statement, exports=statement.exports | {"EQ": (ledger.Export(path, PREVIOUS, CUTOFF),)})
        self.client.instruments.return_value = [{"tradingsymbol": "NEW-SERIES", "instrument_type": "EQ",
                                                 "exchange_token": "511234"}]
        ok, output = self.run_ledger(sheets, broker, statement)
        self.assertTrue(ok, output)
        self.client.instruments.assert_not_called()
        self.assertEqual(sheets.writes, ["ledger", "cutoff"])
        saved = sheets.cells[LEDGER]
        self.assertEqual(tracker._entered(saved[6, ledger.LEDGER_HEADERS.index("symbol")]), "NEW-SERIES")
        self.assertEqual(tracker._entered(saved[6, ledger.LEDGER_HEADERS.index("isin")]), new.isin)

    def test_existing_identity_survives_broker_rename_and_new_alias_deduplicates(self):
        canonical = snapshot((stock(EQUITY, 12, "BSE:ABC"),), Decimal(0))
        book = self.sheets(canonical)
        sheet = tracker.capture_google(book, BOOK, {"IN": SELECTION})["sheets"]["IN"]
        self.client.instruments.side_effect = lambda exchange: ([{
            "tradingsymbol": "OTHERNAME", "exchange_token": "544123", "instrument_token": "917",
            "instrument_type": "EQ",
        }] if exchange == "BSE" else [])
        raw = replace(canonical, holdings=(stock(EQUITY, 12, "BSE:OTHERNAME"),))
        evidence = {}
        normalized = tracker.add_google_finance_tickers(
            raw, self.client, evidence, sheet=sheet,
            broker_holdings=[{"exchange": "BSE", "tradingsymbol": "OTHERNAME", "instrument_token": 917}],
        )
        self.assertEqual((normalized.holdings[0].ticker, normalized.holdings[0].google_ticker), ("BSE:ABC", "BOM:544123"))
        self.assertEqual(evidence["BSE:ABC"]["broker_ticker"], "BSE:OTHERNAME")
        statement = self.statements(no_activity=True)
        path = write_csv(self.root / "Equity-renamed.csv", [trade(PREVIOUS), trade(
            TRADE_DAY, symbol="OTHERNAME", exchange="BSE", trade_id="3110", quantity=2)])
        statement = replace(statement, exports=statement.exports | {"EQ": (ledger.Export(path, PREVIOUS, CUTOFF),)})
        original = copy.deepcopy({key: value for key, value in book.cells[LEDGER].items() if key[0] < 6})
        ok, output = self.run_ledger(book, normalized, statement)
        self.assertTrue(ok, output)
        self.assertEqual(book.writes, ["ledger", "cutoff"])
        self.assertEqual({key: value for key, value in book.cells[LEDGER].items() if key[0] < 6}, original)
        self.assertEqual(tracker._entered(book.cells[LEDGER][6, ledger.LEDGER_HEADERS.index("symbol")]), "ABC")
        note = tracker._entered(book.cells[LEDGER][6, ledger.LEDGER_HEADERS.index("note")])
        self.assertEqual(json.loads(note.rsplit(ledger.DELIMITER, 1)[1])["broker_symbol"], "OTHERNAME")
        self.assertTrue(self.run_ledger(book, normalized, statement)[0])
        self.assertEqual(book.writes, ["ledger", "cutoff"])

    def test_unrelated_bse_catalogue_labels_do_not_block_held_listing(self):
        broker = snapshot((stock(EQUITY, 10, "BSE:ABC"),), Decimal(0))
        instruments = [
            {"tradingsymbol": "PILANI INVE", "exchange_token": "539883", "instrument_type": "EQ"},
            {"tradingsymbol": "ABC", "exchange_token": "544123", "instrument_type": "EQ"},
        ]
        self.client.instruments.side_effect = lambda exchange: instruments if exchange == "BSE" else []
        resolved = tracker.add_google_finance_tickers(broker, self.client, {})
        self.assertEqual((resolved.holdings[0].ticker, resolved.holdings[0].google_ticker),
                         ("BSE:ABC", "BOM:544123"))
        held = replace(broker, holdings=(stock(EQUITY, 10, "BSE:ALIAS"),))
        instruments[0]["instrument_token"] = "17"
        with self.assertRaisesRegex(tracker.ValidationError, "selected Kite listing 'BSE:PILANI INVE'"):
            tracker.add_google_finance_tickers(held, self.client, {}, broker_holdings=[
                {"exchange": "BSE", "tradingsymbol": "ALIAS", "instrument_token": 17},
            ])

    def test_same_day_fill_uses_the_matching_exchange_instrument_token(self):
        broker = stock(EQUITY, 10, "BSE:LABEL-SERIES")
        quotes = [{"instrument_token": 123, "opening_quantity": 10, "used_quantity": 0}]
        fills = [{"exchange": "BSE", "instrument_token": 123, "tradingsymbol": "LABEL", "trade_id": "1",
                  "product": "CNC", "fill_timestamp": f"{CUTOFF}T14:00:00", "transaction_type": "BUY",
                  "quantity": 2, "average_price": 100}]
        result = tracker.include_kite_delivery_fills((replace(broker, average_price=Decimal(100)),), quotes, fills,
                                                     f"{CUTOFF}T19:00:00+05:30")
        self.assertEqual([(h.ticker, h.quantity) for h in result], [("BSE:LABEL-SERIES", 12)])

    def test_verified_bse_code_preserves_portfolio_ticker_without_saved_isin(self):
        stored = snapshot((stock(None, 10, "BSE:LEGACY"),), Decimal(0))
        book = self.sheets(stored)
        price_header = next(c for (r, c), cell in book.cells[PORTFOLIO].items()
                            if r == 9 and tracker._entered(cell) == "Current Market Price (₹)")
        book.cells[PORTFOLIO][10, price_header] = {
            "userEnteredValue": {"formulaValue": '=GOOGLEFINANCE("BOM:544123","price")'},
        }
        sheet = tracker.capture_google(book, BOOK, {"IN": SELECTION})["sheets"]["IN"]
        raw = replace(stored, holdings=(stock(EQUITY, 10, "BSE:ALTERNATE"),))
        self.client.instruments.side_effect = lambda exchange: ([{
            "tradingsymbol": "VERIFIED", "instrument_type": "EQ", "exchange_token": "544123", "instrument_token": "7",
        }] if exchange == "BSE" else [])
        holding, = tracker.add_google_finance_tickers(
            raw, self.client, {}, sheet=sheet,
            broker_holdings=[{"exchange": "BSE", "tradingsymbol": "ALTERNATE", "instrument_token": 7}],
        ).holdings
        self.assertEqual((holding.ticker, holding.google_ticker), ("BSE:LEGACY", "BOM:544123"))

    def test_complete_exit_under_new_broker_symbol_closes_the_v8_position(self):
        broker = snapshot((), Decimal(0))
        book = self.sheets(broker)
        statement = self.statements(no_activity=True)
        renamed_sale = trade(TRADE_DAY, symbol="OTHERNAME", trade_type="sell", trade_id="3120")
        path = write_csv(self.root / "Equity-sale.csv", [trade(PREVIOUS), renamed_sale])
        statement = replace(statement, exports=statement.exports | {"EQ": (ledger.Export(path, PREVIOUS, CUTOFF),)})
        ok, output = self.run_ledger(book, broker, statement)
        self.assertTrue(ok, output)
        self.assertEqual(tracker._entered(book.cells[LEDGER][6, ledger.LEDGER_HEADERS.index("symbol")]), "ABC")
        self.assertTrue(self.run_ledger(book, broker, statement)[0])
        self.assertEqual(book.writes, ["ledger", "cutoff"])

    def test_india_exit_cleanup_preserves_judgment_and_manual_formulas(self):
        book = self.sheets()
        sheet = tracker.capture_google(book, BOOK, {"IN": SELECTION})["sheets"]["IN"]
        sheet["headers"].append("Investment Thesis")
        for i, extra in enumerate(({"My Action": "Review before re-entry"},
                                   {"Investment Thesis": '=HYPERLINK("https://example.com","Notes")'},
                                   {}), 14):
            sheet["rows"].append({"row": i, "values": {"Exchange:Ticker": f"NSE:EXIT{i}", "Status": "Exited",
                                                     "Quantity": 0, **extra}})
        requests = tracker.exited_row_deletions(sheet, self.broker)
        self.assertEqual([r["deleteDimension"]["range"]["startIndex"] for r in requests], [15])

    def test_inconsistent_reconciliation_keeps_e2(self):
        short = ledger.Statement(CUTOFF, self.statement.exports | {"dividends": (ledger.Export(None, PREVIOUS, TRADE_DAY),)})
        cases = [
            (replace(self.broker, holdings=(replace(self.stock, quantity=Decimal(11)), self.fund)), self.statement, "ledger quantity"),
            (replace(self.broker, cash=Decimal(51)), self.statement, "closing cash"),
            (self.broker, short, "coverage ends before"),
        ]
        for broker, statement, reason in cases:
            with self.subTest(reason=reason):
                sheets = self.sheets(broker)
                ok, output = self.run_ledger(sheets, broker, statement)
                self.assertFalse(ok)
                self.assertIn(reason, output)
                self.assertEqual((sheets.writes, sheets.cutoff()), ([], serial(PREVIOUS)))
        changed = self.statements(price="10.51")
        self.assertIn("Late or changed sealed", self.run_ledger(self.sheets(), statement=changed)[1])
        mismatch = replace(self.broker, cash_as_of=str(TRADE_DAY))
        sheets = self.sheets(mismatch)
        self.assertIn("need the same date", self.run_ledger(sheets, mismatch)[1])
        self.assertEqual(sheets.writes, [])

    def test_concurrent_relevant_change_blocks_append_or_cutoff(self):
        for read_number in (2, 4):
            with self.subTest(read_number=read_number):
                sheets = self.sheets()

                def change(book, number):
                    if number == read_number:
                        book.put(PORTFOLIO, 4, 3, 49)

                sheets.on_combined_read = change
                self.assertFalse(self.run_ledger(sheets)[0])
                self.assertEqual(sheets.writes, ["ledger"] if read_number == 4 else [])
                self.assertEqual(sheets.cutoff(), serial(PREVIOUS))

    def test_uncertain_ledger_write_is_never_replayed(self):
        for accepted in (False, True):
            with self.subTest(accepted=accepted):
                sheets = self.sheets()

                def fail(_, kind):
                    if kind == "ledger":
                        raise tracker.ValidationError("mock ledger write failed")

                if accepted:
                    sheets.after_batch = fail
                else:
                    sheets.on_batch = fail
                ok, output = self.run_ledger(sheets)
                self.assertFalse(ok)
                self.assertIn("rows may be staged", output)
                self.assertEqual((sheets.writes, sheets.cutoff()), (["ledger"], serial(PREVIOUS)))
                sheets.on_batch = sheets.after_batch = lambda *_: None
                recovered, output = self.run_ledger(sheets)
                self.assertTrue(recovered, output)
                self.assertEqual(sheets.writes, ["ledger", "cutoff"] if accepted else ["ledger", "ledger", "cutoff"])

    def test_readback_failure_and_interruption_leave_previous_cutoff(self):
        sheets = self.sheets()

        def interrupted(_, number):
            if number == 3:
                raise tracker.ValidationError("mock read interruption")

        sheets.on_combined_read = interrupted
        self.assertFalse(self.run_ledger(sheets)[0])
        self.assertEqual((sheets.writes, sheets.cutoff()), (["ledger"], serial(PREVIOUS)))
        sheets.on_combined_read = lambda *_: None
        self.assertTrue(self.run_ledger(sheets)[0])
        self.assertEqual(sheets.writes, ["ledger", "cutoff"])

        sheets = self.sheets()

        def corrupt(book, number):
            if number == 3:
                book.put(LEDGER, 6, ledger.LEDGER_HEADERS.index("note"), "Corrupted readback")

        sheets.on_combined_read = corrupt
        self.assertIn("readback differed", self.run_ledger(sheets)[1])
        self.assertEqual((sheets.writes, sheets.cutoff()), (["ledger"], serial(PREVIOUS)))

    def test_uncertain_e2_write_is_never_replayed(self):
        sheets = self.sheets()

        def timeout_after_commit(_, kind):
            if kind == "cutoff":
                raise tracker.ValidationError("mock response lost after E2 committed")

        sheets.after_batch = timeout_after_commit
        ok, output = self.run_ledger(sheets)
        self.assertFalse(ok)
        self.assertIn("Check its current value", output)
        self.assertEqual(sheets.writes, ["ledger", "cutoff"])
        sheets.after_batch = lambda *_: None
        self.assertTrue(self.run_ledger(sheets)[0])
        self.assertEqual((sheets.writes, sheets.cutoff()), (["ledger", "cutoff"], serial(CUTOFF)))

    def test_terminal_inputs_require_explicit_no_activity_and_cover_dates(self):
        eq = self.statement.exports["EQ"][0].path
        evidence = self.root / "evidence.json"
        evidence.write_text(json.dumps({"isin_overrides": [{"file": eq.name, "row": 3, "isin": EQUITY}]}))
        response = ["", f'"{eq}"', "none", "none", "none", "none", "none", str(evidence)]
        with patch("builtins.input", side_effect=response) as prompts, contextlib.redirect_stdout(io.StringIO()):
            statement = update.collect_statement(tracker, CUTOFF, PREVIOUS, [legacy_trade()])
        self.assertFalse(any("First calendar date" in call.args[0] for call in prompts.call_args_list))
        self.assertEqual(statement.cutoff, CUTOFF)
        self.assertEqual(statement.exports["EQ"][0].first, PREVIOUS)
        self.assertEqual(statement.exports["EQ"][0].path, eq)
        self.assertIsNone(statement.exports["funds"][0].path)
        self.assertEqual(statement.isin_overrides, {(eq.name, 3): EQUITY})
        with patch("builtins.input", return_value=str(TRADE_DAY)):
            with self.assertRaisesRegex(ledger.LedgerError, "must match"):
                update.collect_statement(tracker, CUTOFF, PREVIOUS, [legacy_trade()])

    def test_statement_start_is_inferred_from_wider_export(self):
        earlier = PREVIOUS.replace(day=1)
        path = write_csv(self.root / "Wider-EQ.csv", [trade(earlier), trade(PREVIOUS)])
        response = ["", str(path), "none", "none", "none", "none", "none", ""]
        with patch("builtins.input", side_effect=response), contextlib.redirect_stdout(io.StringIO()):
            statement = update.collect_statement(tracker, CUTOFF, PREVIOUS, [legacy_trade()])
        self.assertEqual(statement.exports["EQ"][0].first, earlier)
        self.assertEqual(statement.exports["funds"][0].first, PREVIOUS)
        self.assertEqual(statement.exports["EQ"][0].last, CUTOFF)

    def test_local_india_lock_rejects_a_second_instance(self):
        with update.update_lock(self.root, tracker.ValidationError):
            with self.assertRaisesRegex(tracker.ValidationError, "Another local India"):
                with update.update_lock(self.root, tracker.ValidationError):
                    self.fail("An overlapping lock was acquired")
        with update.update_lock(self.root, tracker.ValidationError):
            pass

    def test_market_routing_keeps_us_path_and_verifies_holdings_first(self):
        for command, answer, expected in (
            ("update-in", None, ["IN holdings", "India ledger"]),
            ("update-us", None, ["US lock", "US holdings", "US ledger"]),
            ("update", "yes", ["India lock", "US lock", "IN+US holdings", "US ledger", "India ledger"]),
            ("update", "no", ["India lock", "IN holdings", "India ledger"]),
        ):
            if command == "update-in":
                expected = ["India lock", *expected]
            with self.subTest(command=command, answer=answer), contextlib.ExitStack() as stack:
                events = []

                @contextlib.contextmanager
                def lock(market):
                    events.append(market + " lock")
                    yield

                reader = self.sheets()
                settings = {"spreadsheet_id": BOOK, "google_credentials": "key.json", "us_holdings": "sheet"}
                us = tracker.PortfolioInput("US", (), str(PREVIOUS), tracker.US_SHEET_SOURCE, Decimal(0), str(PREVIOUS))
                stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
                prompt = stack.enter_context(patch("builtins.input", return_value=answer))
                stack.enter_context(patch.object(tracker, "GoogleSheets", return_value=reader))
                stack.enter_context(patch.object(tracker, "capture_google",
                                                return_value={"captured_at": str(CUTOFF), "sheets": {"US": {}, "IN": {}}}))
                stack.enter_context(patch.object(tracker, "load_us_sheet", return_value=us))
                stack.enter_context(patch.object(tracker, "enrich_us", return_value=(us, [])))
                kite = stack.enter_context(patch.object(tracker, "kite_client"))
                stack.enter_context(patch.object(tracker, "read_kite", return_value=({}, {})))
                stack.enter_context(patch.object(tracker, "kite_reconciliation", return_value={}))
                stack.enter_context(patch.object(tracker, "parse_kite_payload", return_value=self.broker))
                stack.enter_context(patch.object(tracker, "add_mutual_funds", return_value=self.broker))
                stack.enter_context(patch.object(tracker, "add_market_quotes", return_value=(self.broker, [])))
                stack.enter_context(patch.object(tracker, "add_fundamentals", return_value=(self.broker, [])))
                stack.enter_context(patch.object(tracker, "add_google_finance_tickers", return_value=self.broker))
                stack.enter_context(patch.object(tracker, "build_preview", return_value={"markets": []}))
                stack.enter_context(patch.object(tracker, "format_preview", return_value="Preview"))
                stack.enter_context(patch.object(tracker, "apply_updates", side_effect=lambda a, b, c, sources, e:
                                                events.append("+".join(s.market for s in sources) + " holdings")))
                stack.enter_context(patch.object(update, "update_lock", side_effect=lambda *_: lock("India")))
                stack.enter_context(patch.object(tracker, "us_update_lock", side_effect=lambda: lock("US")))
                stack.enter_context(patch.object(tracker, "update_us_ledger", side_effect=lambda *_: events.append("US ledger") or True))
                stack.enter_context(patch.object(update, "update_ledger", side_effect=lambda *_: events.append("India ledger") or True))
                self.assertEqual(tracker.run_live(settings, command), 0)
                self.assertEqual(events, expected)
                self.assertEqual(prompt.call_count, int(command == "update"))
                self.assertEqual(kite.call_count, int(command != "update-us"))

    def test_archived_baseline_and_v8_symbol_guard(self):
        downloads = Path.home() / "Downloads"
        archive = downloads / "India_historical_valuation_inputs.zip"
        raw_paths = {"EQ": downloads / "tradebook-DH9174-EQ.csv", "funds": downloads / "ledger-DH9174.csv"}
        holdings_path = downloads / "holdings-DH9174.xlsx"
        if not all(path.is_file() for path in (archive, holdings_path, *raw_paths.values())):
            self.skipTest("Original historical India ZIP, holdings and broker CSVs required")
        with ZipFile(archive) as source:
            history = list(csv.DictReader(io.StringIO(source.read("India_ledger_valuation_prepared.csv").decode("utf-8-sig"))))
        self.assertEqual(len(history), 4093)
        windows = {kind: (ledger.Export(None, PREVIOUS, PREVIOUS),) for kind in update.EXPORT_LABELS}
        for kind, path in raw_paths.items():
            field = "trade_date" if kind == "EQ" else "posting_date"
            with path.open(encoding="utf-8-sig", newline="") as stream:
                reader = csv.DictReader(stream)
                rows = [row for row in reader if row[field] == str(PREVIOUS)]
                filename = write_csv(self.root / f"Archive-{kind}.csv", rows, reader.fieldnames)
            windows[kind] = (ledger.Export(filename, PREVIOUS, PREVIOUS),)
        stated = ledger.Statement(PREVIOUS, windows)
        broker_positions = []
        tabs = tracker.read_vested_xlsx(holdings_path)
        for tab in ("Equity", "Mutual Funds"):
            for row in tabs[tab]:
                isin = row.get("C", "")
                if not ledger.ISIN.fullmatch(isin):
                    continue
                if tab == "Equity":
                    exchange = "BSE" if isin == "INE0Q1R01012" else "NSE"
                    broker_positions.append(stock(isin, row["E"], f"{exchange}:{row['B']}"))
                else:
                    broker_positions.append(tracker.Holding(f"MF:{isin}", None, Decimal(row["E"]), None,
                                                           isin=isin, asset_type="Mutual Fund"))
        # Historical controls link these weekend quantities to the prior Friday
        # close. Here only the date on the mock broker envelope is simulated.
        broker = snapshot(broker_positions, Decimal("869773.49"), PREVIOUS)
        with patch.object(update, "BASELINE_ROWS", 4093):
            book = MemorySheets(broker, history)
            ok, output = self.run_ledger(book, broker, stated)
            self.assertFalse(ok)
            self.assertIn("QLL-MT", output)
            self.assertEqual(book.writes, [])
            holdings = tuple(replace(h, ticker="BSE:QLL") if h.ticker.endswith(":QLL-MT") else h
                             for h in broker.holdings)
            canonical = replace(broker, holdings=holdings)
            book = MemorySheets(canonical, history)
            sheet = tracker.capture_google(book, BOOK, {"IN": SELECTION})["sheets"]["IN"]
            self.client.instruments.side_effect = lambda exchange: ([{
                "tradingsymbol": "QLL", "exchange_token": "544091", "instrument_token": "1234",
                "instrument_type": "EQ",
            }] if exchange == "BSE" else [])
            evidence = {}
            normalized = tracker.add_google_finance_tickers(
                broker, self.client, evidence, sheet=sheet,
                broker_holdings=[{"exchange": "BSE", "tradingsymbol": "QLL-MT", "instrument_token": 1234}],
            )
            qll = next(h for h in normalized.holdings if h.isin == "INE0Q1R01012")
            self.assertEqual((qll.ticker, qll.google_ticker), ("BSE:QLL", "BOM:544091"))
            ok, output = self.run_ledger(book, normalized, stated)
            self.assertTrue(ok, output)
            self.assertEqual(book.writes, [])


if __name__ == "__main__":
    unittest.main()
