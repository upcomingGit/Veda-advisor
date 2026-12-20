"""Normalize and reconcile broker activity for the existing US portfolio update."""
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from itertools import groupby
import re

EPOCH = date(1899, 12, 30)
CENT = Decimal("0.01")
HALF_CENT = CENT / 2
QTY_TOLERANCE = Decimal("0.000001")
TYPES = {
    "SPUR": "Buy", "SSAL": "Sell", "CSR": "Deposit", "CSD": "Withdrawal",
    "DIV": "Dividend", "DIVTAX": "Dividend tax", "INT": "Interest", "FEE": "Fee",
    "STOCK_SPLIT": "Stock split",
}
EXPORT_HEADERS = {
    "All Transactions": "Date|Time (in UTC)|Type|Amount|Currency|Account Balance|Comment",
    "Trades": "Date|Time (in UTC)|Name|Ticker|Activity|Order Type|Quantity|Price Per Share|Cash Amount|Commission Charges|Currency",
    "Income": "Date|Time (in UTC)|Activity|Ticker|Gross Cash Amount|Currency",
}
LEDGER_HEADERS = ("Date|UTC time|Account|Type|Ticker|Quantity Δ|Trade price ($)|Net cash amount ($)|"
                  "Commission ($)*|Vested cash Δ ($)|In-transit cash Δ ($)|External flow ($)|"
                  "Reported Vested cash ($)|Transfer ID|Classification|Source|Notes|"
                  "Calculated Vested cash ($)|Cash discrepancy ($)|In-transit balance ($)").split("|")


class LedgerError(ValueError):
    """The transaction evidence does not support a confirmed update."""


def number(value, label="amount"):
    try:
        result = Decimal(str(value).strip().replace(",", ""))
        if result.is_finite() and abs(result) < Decimal("1e30"):
            return result
    except InvalidOperation:
        pass
    raise LedgerError(f"{label}: invalid decimal {value!r}")


def amount(value):
    return number(value) if value not in (None, "") else Decimal(0)


def day(value):
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool) and int(value) == value:
            return (EPOCH + timedelta(days=int(value)) - EPOCH).days
        if isinstance(value, str) and re.fullmatch(r"[0-9]{5}", value.strip()):
            return day(int(value))
        return (date.fromisoformat(str(value).strip()) - EPOCH).days
    except (ValueError, OverflowError) as exc:
        raise LedgerError(f"Invalid statement date {value!r}") from exc


def date_label(value):
    return (EPOCH + timedelta(days=value)).isoformat()


def clock(value):
    if isinstance(value, str) and re.fullmatch(r"0(?:\.[0-9]+)?", value.strip()):
        return clock(float(value))
    if isinstance(value, (int, float)) and 0 <= value < 1:
        return str(timedelta(seconds=round(value * 86400) % 86400)).zfill(8)
    for fmt in ("%H:%M:%S", "%I:%M:%S %p"):
        try:
            return datetime.strptime(str(value).strip(), fmt).strftime("%H:%M:%S")
        except ValueError:
            continue
    raise LedgerError(f"Invalid UTC time {value!r}")


def text(value):
    return "" if value is None else str(value).strip()


def timeline(row):
    return day(row[0]), clock(row[1]) if row[1] not in (None, "") else ""


def identity(row):
    return (*timeline(row), row[2], row[3], row[4] or "", amount(row[5]), amount(row[7]))


def source_id(row):
    source = text(row[15])
    for prefix in ("Vested export ID: ", "Fidelity event ID: "):
        if source.startswith(prefix):
            return row[2], source[len(prefix):]
    if row[2] == "MSFT stock account" and row[3] in ("Sell", "Vesting") and row[13]:
        return row[2], text(row[13])
    return None


def usd(value):
    if text(value).upper() != "USD":
        raise LedgerError(f"Unsupported currency {value!r}")


def read_exports(tabs):
    exports = []
    for title, names in EXPORT_HEADERS.items():
        rows = tabs.get(title, [])
        if not rows:
            raise LedgerError(f"Vested transaction XLSX is missing the {title} worksheet or its headers.")
        headers = {}
        for column, value in rows[0].items():
            label = text(value).casefold()
            if label and label in headers:
                raise LedgerError(f"Vested {title} contains duplicate headers: {value!r}.")
            if label:
                headers[label] = column
        required = names.casefold().split("|")
        if not set(required) <= headers.keys():
            raise LedgerError(f"Vested {title} headers do not match the supported broker export.")
        positions = [headers[label] for label in required]
        if title == "All Transactions":
            positions.append(headers.get("transaction id"))
        exports.append([tuple(row.get(col) for col in positions) for row in rows[1:]
                        if any(text(value) for value in row.values())])
    if not exports[0]:
        raise LedgerError("The Vested XLSX needs All Transactions rows that overlap the verified ledger.")
    return tuple(exports)


@dataclass(frozen=True)
class Statement:
    exports: tuple
    cutoff: int
    fidelity: Decimal
    manual: tuple = ()


def details_index(rows, trade):
    index = defaultdict(list)
    for row in rows:
        usd(row[10 if trade else 5])
        kind = text(row[4 if trade else 2])
        cash = number(row[8 if trade else 4])
        cash = abs(cash) if trade else cash
        index[(day(row[0]), clock(row[1]), kind, cash)].append(row)
    return index


def take_detail(index, key, comment=""):
    matches = index.get(key, [])
    if len({tuple(row) for row in matches}) > 1 and comment:
        named = [row for row in matches if text(row[2]) and comment.startswith(text(row[2]) + " ")]
        if len({tuple(row) for row in named}) == 1:
            return matches.pop(matches.index(named[0]))
    if len({tuple(row) for row in matches}) != 1:
        raise LedgerError(f"Missing or ambiguous broker detail for {date_label(key[0])} {key[1]} {key[2]} USD {key[3]}.")
    return matches.pop()


def vested_activity(raw, trades, income, cutoff):
    trades, income = details_index(trades, True), details_index(income, False)
    activity = []
    for row in raw:
        when, utc, code = day(row[0]), clock(row[1]), text(row[2])
        usd(row[4])
        if when > cutoff:
            raise LedgerError(f"Vested activity {date_label(when)} {utc} is after the confirmed cutoff.")
        kind = TYPES.get(code)
        if kind is None:
            raise LedgerError(f"{date_label(when)} {utc}: unsupported Vested activity {code!r}; explicit mapping required.")
        cash, balance = number(row[3]), number(row[5], "Reported Vested balance")
        if code in ("SPUR", "CSD", "FEE"):
            cash = -abs(cash)
        ticker = quantity = price = fee = None
        classification = "Investment income/cost"
        if kind in ("Buy", "Sell"):
            detail = take_detail(trades, (when, utc, kind, abs(cash)), text(row[6]))
            ticker, quantity = text(detail[3]).upper(), number(detail[6], "Trade quantity")
            quantity = abs(quantity) * (1 if kind == "Buy" else -1)
            price, fee = number(detail[7], "Trade price"), number(detail[9], "Commission")
            if not ticker or not quantity or price <= 0 or fee < 0 or cash == 0 or (cash > 0) != (kind == "Sell"):
                raise LedgerError(f"Invalid trade direction or details at {date_label(when)} {utc}.")
            classification = "Internal trade"
        if kind in ("Dividend", "Dividend tax", "Interest"):
            detail = take_detail(income, (when, utc, "Tax" if kind == "Dividend tax" else kind, cash))
            ticker = text(detail[3]).upper() or None
        if kind in ("Deposit", "Withdrawal", "Stock split"):
            classification = None
        if ((kind in ("Deposit", "Dividend", "Interest") and cash <= 0)
                or (kind in ("Withdrawal", "Dividend tax", "Fee") and cash >= 0)
                or (kind == "Stock split" and cash != 0)):
            raise LedgerError(f"{date_label(when)} {utc}: invalid cash direction for {kind}.")
        source = f"Vested export ID: {text(row[7])}" if text(row[7]) else "Vested transaction export"
        activity.append([when, utc, "Vested", kind, ticker, quantity, price, cash, fee, cash, 0,
                         0, balance, None, classification, source, None])
    if any(trades.values()) or any(income.values()):
        raise LedgerError("Unmatched Trades or Income rows. Use the original Vested transaction XLSX.")
    return activity


MANUAL_RECEIPTS = {
    "BANK DEPOSIT": "Deposit", "BANK WITHDRAWAL": "Withdrawal",
    "MSFT DIVIDEND": "Deposit", "MSFT TRANSFER": "Deposit", "VESTED SPLIT": "Stock split",
    "FIDELITY TRANSFER RECEIPT": "Deposit",
}


FIDELITY_CASH_ACTIONS = {
    "FIDELITY DEPOSIT": ("Deposit", 1, "External contribution", True),
    "FIDELITY WITHDRAWAL": ("Withdrawal", -1, "External withdrawal", True),
    "FIDELITY INTEREST": ("Interest", 1, "Investment income", False),
    "FIDELITY FEE": ("Fee", -1, "Investment cost", False),
    "FIDELITY CASH ADJUSTMENT": ("Cash adjustment", 1, "Previously held cash", False),
    "FIDELITY TRANSFER": ("Transfer", -1, "Internal dividend transfer", False),
}
MSFT_ACTIONS = ("MSFT SALE", "MSFT VESTING")


def manual_activity(rows, cutoff):
    events, instructions = [], {}
    for row in rows:
        when, action, event_id = day(row[0]), text(row[1]).upper(), text(row[5])
        if when > cutoff:
            raise LedgerError(f"Manual activity {date_label(when)} is after the confirmed cutoff.")
        if action in MANUAL_RECEIPTS:
            key = (when, clock(row[2]), MANUAL_RECEIPTS[action])
            if key in instructions:
                raise LedgerError(f"Ambiguous manual classification on {date_label(when)} {key[1]}.")
            instructions[key] = (action, row)
            continue
        if not event_id:
            raise LedgerError(f"{action} requires a stable event ID.")
        value = number(row[4], action)
        if value <= 0:
            raise LedgerError(f"{action} requires a positive USD amount.")
        utc = clock(row[2]) if text(row[2]) else None
        source = f"Fidelity event ID: {event_id}"
        note = text(row[6]) or None
        if action in MSFT_ACTIONS:
            sale = action == "MSFT SALE"
            qty = number(row[3], "MSFT quantity")
            if qty <= 0:
                raise LedgerError(f"{action} requires a positive share count.")
            events.append([when, utc, "MSFT stock account", "Sell" if sale else "Vesting", "MSFT",
                           -qty if sale else qty, value / qty, value if sale else 0, None, 0,
                           value if sale else 0, 0 if sale else value, None, event_id if sale else None,
                           "Internal trade + cash in transit" if sale else "External contribution (vesting)",
                           source, note])
            continue
        if action not in FIDELITY_CASH_ACTIONS:
            raise LedgerError(f"Unsupported manual activity {action!r}.")
        kind, sign, classification, external = FIDELITY_CASH_ACTIONS[action]
        cash = sign * value
        transfer = action == "FIDELITY TRANSFER"
        events.append([when, utc, "Fidelity", kind, None, None, None, cash, None, 0,
                       value if transfer else 0, cash if external else 0, None,
                       event_id if transfer else None, classification, source, note])
    return events, instructions


def classify(row, instruction, outgoing, receipts):
    action, detail = instruction
    row[16] = text(detail[6]) or None
    if action in ("BANK DEPOSIT", "BANK WITHDRAWAL"):
        row[11] = row[7]
        row[14] = "External contribution" if action == "BANK DEPOSIT" else "External withdrawal"
    elif action == "MSFT DIVIDEND":
        row[4], row[14] = "MSFT", "Microsoft dividend income"
    elif action == "VESTED SPLIT":
        row[4], row[5] = text(detail[7]).upper(), number(detail[3], "Split share change")
        if text(detail[7]) == "" or not row[5]:
            raise LedgerError("VESTED SPLIT needs a ticker and a signed share change.")
        row[14] = "Corporate action"
    else:
        link = text(detail[5])
        links = [item.strip() for item in link.split(',')]
        transfers = [outgoing.get(item) for item in links]
        expected_account = "MSFT stock account" if action == "MSFT TRANSFER" else "Fidelity"
        if (not all(links) or len(set(links)) != len(links) or any(
                not transfer or transfer[2] != expected_account or item in receipts
                or timeline(transfer) > timeline(row) for item, transfer in zip(links, transfers))):
            raise LedgerError(f"{action} requires an earlier, unmatched {expected_account} event with ID {link!r}.")
        proceeds = sum((amount(transfer[10]) for transfer in transfers), Decimal(0))
        variance = amount(row[7]) - proceeds
        if abs(variance) > CENT and (not row[16] or not text(detail[4])
                                     or number(detail[4], "Transfer adjustment") != variance):
            raise LedgerError(f"Transfer {link} differs from its outgoing amount by USD {variance:.2f}. "
                              "Supply the documented signed adjustment and its explanation.")
        classification = "Internal transfer" if action == "MSFT TRANSFER" else "Internal dividend transfer receipt"
        row[10], row[13], row[14] = -proceeds, link, classification
        receipts.update(links)


@dataclass
class LedgerPlan:
    cutoff: int
    discovered: int = 0
    skipped: int = 0
    ordered: list = field(default_factory=list)
    issues: list = field(default_factory=list)
    holdings_issues: list = field(default_factory=list)
    cash_issues: list = field(default_factory=list)
    vested: Decimal | None = None
    transit: Decimal | None = None
    fidelity_change: Decimal = Decimal(0)
    fidelity_changed: bool = False

    @property
    def added(self):
        return [row for row, previous_index in self.ordered if previous_index is None]

    @property
    def blocked(self):
        return bool(self.issues or self.holdings_issues or self.cash_issues)


def reconcile(plan, historical, holdings, portfolio_cash, reported_fidelity, baseline):
    vested = transit = fidelity_delta = Decimal(0)
    shares = defaultdict(Decimal)
    balances = {}
    historical_cash = Decimal(0)
    for i, row in enumerate(historical):
        historical_cash += amount(row[9])
        balances[i] = historical_cash
    for row, index in plan.ordered:
        when, utc = timeline(row)
        label = f"{date_label(when)} {utc} {row[2]} {row[3]}".strip()
        vested += amount(row[9])
        transit += amount(row[10])
        if row[2] == "Fidelity":
            fidelity_delta += amount(row[7])
        if row[4]:
            shares[row[4]] += amount(row[5])
            if shares[row[4]] < -QTY_TOLERANCE:
                plan.holdings_issues.append(f"{label}: {row[4]} quantity became {shares[row[4]]}.")
        if transit < -CENT:
            plan.cash_issues.append(f"{label}: cash in transit became USD {transit:.2f}.")
        if row[12] is not None and (index is None or vested != balances[index]):
            discrepancy = amount(row[12]) - vested
            if abs(discrepancy) >= CENT:
                plan.cash_issues.append(f"{label}: Vested running cash USD {vested:.2f}, "
                                        f"broker USD {amount(row[12]):.2f}, difference USD {discrepancy:.2f}.")
        if not row[14] or "unclassified" in row[14].casefold() or row[11] is None:
            plan.issues.append(f"{label}: unresolved classification.")
        if ("internal" in text(row[14]).casefold() or amount(row[10])) and amount(row[11]):
            plan.issues.append(f"{label}: an internal transfer or trade carries external capital.")
    for ticker in sorted(shares.keys() | holdings.keys()):
        if abs(shares[ticker] - holdings.get(ticker, 0)) > QTY_TOLERANCE:
            plan.holdings_issues.append(f"{ticker}: ledger {shares[ticker]}, portfolio {holdings.get(ticker, 0)}.")
    if abs(baseline + fidelity_delta - reported_fidelity) >= HALF_CENT:
        plan.cash_issues.append(f"Fidelity statement USD {reported_fidelity:.6f}, ledger USD "
                                f"{baseline + fidelity_delta:.6f}; supply the underlying cash movements.")
    if abs(vested + reported_fidelity - portfolio_cash) >= CENT:
        plan.cash_issues.append(f"Combined settled cash USD {vested + reported_fidelity:.6f}, portfolio USD "
                                f"{portfolio_cash:.6f}; cash in transit USD {transit:.2f} is tracked separately.")
    plan.vested, plan.transit = vested, transit
    plan.fidelity_change = fidelity_delta
    plan.fidelity_changed = bool(fidelity_delta or any(row[2] == "Fidelity" for row in plan.added))


def chronological(historical, additions):
    entries = [(row, i) for i, row in enumerate(historical)] + additions
    ordered, cash = [], Decimal(0)
    key = lambda entry: timeline(entry[0])
    for _, group in groupby(sorted(entries, key=key), key):
        batch = list(group)
        if len(batch) > 1 and any(index is None for _, index in batch):
            # Resolve equal UTC timestamps from the broker's balance chain. On
            # unchanged history, keep the original relative order.
            while batch:
                choice = next((i for i, (row, _) in enumerate(batch)
                               if row[12] is None or abs(amount(row[12]) - cash - amount(row[9])) < CENT), 0)
                row, index = batch.pop(choice)
                ordered.append((row, index))
                cash += amount(row[9])
        else:
            ordered.extend(batch)
            cash += sum(amount(row[9]) for row, _ in batch)
    return ordered


def plan_update(statement, historical, previous_cutoff, baseline, holdings, portfolio_cash, portfolio_date):
    cutoff = statement.cutoff
    if cutoff < previous_cutoff:
        raise LedgerError(f"Statement cutoff {date_label(cutoff)} predates {date_label(previous_cutoff)}.")
    if cutoff > day(portfolio_date):
        raise LedgerError(f"Portfolio holdings and cash are dated {portfolio_date}; "
                          f"confirm a snapshot covering {date_label(cutoff)}.")
    fidelity = number(statement.fidelity, "Confirmed Fidelity cash")
    if fidelity < 0:
        raise LedgerError("Confirmed Fidelity cash cannot be negative.")
    vested = vested_activity(*statement.exports, cutoff)
    events, instructions = manual_activity(statement.manual, cutoff)
    plan = LedgerPlan(cutoff, len(vested) + len(events))
    outgoing = {}
    for row in [*historical, *events]:
        if row[2] not in ("MSFT stock account", "Fidelity") or amount(row[10]) <= 0 or not row[13]:
            continue
        existing = outgoing.setdefault(row[13], row)
        if existing[2] != row[2]:
            raise LedgerError(f"Outgoing transfer ID {row[13]!r} is shared by two accounts.")
    receipts = {item.strip() for row in historical if row[2] == "Vested" and amount(row[10]) < 0
                for item in text(row[13]).split(',') if item.strip()}
    historical_by_id = {source_id(row): i for i, row in enumerate(historical) if source_id(row)}
    if len(historical_by_id) != sum(bool(source_id(row)) for row in historical):
        raise LedgerError("The ledger has repeated broker or manual event IDs.")
    history_by_key = defaultdict(list)
    for i, row in enumerate(historical):
        history_by_key[identity(row)].append(i)
        if row[2] == "Vested" and row[14] in ("Microsoft dividend income", "Corporate action"):
            unclassified = list(row)
            unclassified[4:6] = [None, None]
            history_by_key[identity(unclassified)].append(i)
    claimed, seen_ids, additions = set(), set(), []
    for row in sorted([*events, *vested], key=timeline):
        event_id = source_id(row)
        if event_id and event_id in seen_ids:
            raise LedgerError(f"Repeated broker or manual event ID {event_id[1]!r}.")
        if event_id:
            seen_ids.add(event_id)
        key = (*timeline(row), row[3])
        instruction = instructions.get(key) if row[2] == "Vested" else None
        if instruction and row[3] == "Stock split":
            classify(row, instruction, outgoing, receipts)
        if event_id in historical_by_id:
            match = historical_by_id[event_id]
            old = historical[match]
            comparable = old.copy()
            if comparable[2] == "Vested" and not row[14] and comparable[14] in (
                    "Microsoft dividend income", "Corporate action"):
                comparable[4:6] = row[4:6]
            if comparable[2] != "Vested":  # Older manual rows can store a derived unit price.
                comparable[6] = row[6]
            if identity(comparable) != identity(row) or any(amount(comparable[i]) != amount(row[i]) for i in (6, 8, 12)):
                raise LedgerError(f"Broker/event ID {event_id[1]!r} conflicts with the existing ledger.")
        else:
            match = next((i for i in history_by_key.get(identity(row), []) if i not in claimed
                          and (not event_id or not source_id(historical[i]))
                          and amount(historical[i][12]) == amount(row[12])
                          and amount(historical[i][6]) == amount(row[6])
                          and amount(historical[i][8]) == amount(row[8])), None)
        if match is not None:
            if match in claimed:
                raise LedgerError("Multiple statement records resolve to one existing ledger row.")
            old = historical[match]
            if row[2] != "Vested" and (amount(old[10]) != amount(row[10]) or amount(old[11]) != amount(row[11])):
                raise LedgerError(f"Manual event {event_id}: cash-in-transit or external flow conflicts with the ledger.")
            if instruction:
                action, detail = instruction
                agrees = {
                    "BANK DEPOSIT": old[11] == old[7], "BANK WITHDRAWAL": old[11] == old[7],
                    "MSFT DIVIDEND": old[14] == "Microsoft dividend income",
                    "MSFT TRANSFER": old[13] == text(detail[5]) and amount(old[10]) < 0 and not amount(old[11]),
                    "FIDELITY TRANSFER RECEIPT": old[13] == text(detail[5])
                    and old[14] == "Internal dividend transfer receipt" and amount(old[10]) < 0 and not amount(old[11]),
                    "VESTED SPLIT": identity(old) == identity(row),
                }
                if not agrees[action]:
                    raise LedgerError(f"Manual classification conflicts with the ledger on {date_label(key[0])} {key[1]}.")
                instructions.pop(key)
            claimed.add(match)
            plan.skipped += 1
            continue
        if instruction:
            if sum(candidate[2] == "Vested" and (*timeline(candidate), candidate[3]) == key
                   for candidate in vested) > 1:
                raise LedgerError(f"Manual classification is ambiguous on {date_label(key[0])} {key[1]}.")
            if row[3] != "Stock split":
                classify(row, instruction, outgoing, receipts)
            instructions.pop(key)
        additions.append((row, None))
    first_export_day = min(day(row[0]) for row in vested)
    recorded = [(i, day(row[0]), row) for i, row in enumerate(historical) if row[2] == "Vested"]
    if recorded and first_export_day > min(when for _, when, _ in recorded):
        if not any(i in claimed and when <= previous_cutoff for i, when, _ in recorded):
            plan.issues.append("Recent Vested export has no matching transaction at or before the prior "
                               f"confirmed cutoff {date_label(previous_cutoff)}. Export a longer date range.")
    missing = Counter(f"{date_label(when)} {row[1]} {row[3]}" for i, when, row in recorded
                      if when >= first_export_day and i not in claimed)
    plan.issues.extend(f"Vested export is missing {count} ledger record(s) in its date range for {key}."
                       for key, count in missing.items())
    plan.issues.extend(f"Manual classification has no matching export row: {date_label(d)} {utc} {kind}."
                       for d, utc, kind in instructions)
    plan.ordered = chronological(historical, additions)
    reconcile(plan, historical, holdings, portfolio_cash, fidelity, baseline)
    latest_activity = max(vested, key=timeline)
    # The ordered running balance identifies the final member of a same-time batch.
    final_time = timeline(latest_activity)
    closing_balances = {row[12] for row in vested if timeline(row) == final_time}
    if not any(abs(plan.vested - balance) < CENT for balance in closing_balances):
        plan.cash_issues.append(f"Vested reconstructed closing cash USD {plan.vested:.2f}, "
                                f"latest broker balance(s) USD {', '.join(str(b) for b in sorted(closing_balances))}.")
    return plan
