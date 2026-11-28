# Portfolio tracker

For everyday use, see [Your portfolio: quick guide](portfolio-usage.md).

Run `scripts/portfolio.py`. It reuses the existing Kite login and US quote
helpers and loads `scripts/us_transaction_ledger.py` for US reconciliation. Dependencies are in the repo's existing `requirements.txt`.
There are no launchers, demos, example files or generated snapshots.

## Update from VS Code Chat

Attach or reference the original Vested transaction XLSX and, when refreshing
holdings inputs, the Vested holdings export. Provide the confirmed statement
coverage date and Fidelity cash and activity, or confirm that Fidelity is
unchanged. The assistant runs the canonical command and enters the attached
file path at the transaction prompt. A recent-activity export can be checked
against the ledger, but the reconciliation requires a full export covering
that activity.

| Scope | Canonical command |
| --- | --- |
| US only | `python scripts/portfolio.py update-us` |
| India only | `python scripts/portfolio.py update-in` |
| Both | `python scripts/portfolio.py update`, then answer yes to include the US |

US-only refresh uses the portfolio sheet inputs and Google authorization
without Kite. Both US paths parse the transaction workbook and run the same
ledger deduplication, holdings and cash reconciliation, and cutoff verification.
The workflow advances the cutoff to the confirmed coverage date after successful
reconciliation even when it adds zero transactions. A holdings refresh alone
does not complete a US update. Report parsed, duplicate and new transaction
counts, reconciliation results, cash discrepancy, and previous and verified
cutoffs.

## Use it

From `C:\Users\ankur\Downloads\Veda-advisor`, activate the environment
already installed:

```powershell
.venv\Scripts\Activate.ps1
python scripts/portfolio.py login
python scripts/portfolio.py update
```

`login` is needed when the Kite session expires; complete its browser step.
`update` refreshes source cells and broker cash, extends the native table into blank rows when needed, and verifies calculations before advancing Last Refreshed. Running without a command previews only. Settings are read automatically.
If activation is unavailable, use `.venv\Scripts\python.exe` instead of `python`.

Two setup checks are available when needed:

```powershell
python scripts/portfolio.py check
python scripts/portfolio.py review
```

`check` verifies Google access without contacting Kite. `review` shows broker
quantity/cash components to compare with Zerodha before selecting the cash field.
The existing developer app redirect must be
`http://127.0.0.1:5000/kite/callback` for login.

Only the update commands write portfolio cells. Login updates the local session. No command places orders. The Google service account must have Editor access to the spreadsheet.

## Settings and inputs

`private/portfolio-sync/settings.json` contains the workbook ID and path to the
existing Google key. Kite credentials stay in `secrets/kite.yaml`. No credential
files are duplicated. Paths may be absolute or relative to the repository root.

After broker reconciliation, add `india_cash_field` with the confirmed value
`available.cash` or `available.live_balance`. Until then it remains unselected;
weights are unavailable. Unsupported pending/sold/pledged/MTF quantities stop for
review. CNC alone does not prove a holding is a stock rather than an ETF.

US daily updates use the existing US Portfolio tab as the source of truth. Settings contain `us_holdings: "sheet"`; no retained CSV/XLSX or duplicate per-broker inputs are required. Uploaded broker exports are one-time import sources and can be removed after import.

Each `update` asks whether to refresh US market values. Only `y` or `yes`
includes US; any other answer, Enter or unavailable stdin skips US entirely
and updates India only. Approval is requested on every run and is not saved.
US refreshes preserve sheet holdings, purchase costs, cash and personal inputs.
The read-only `preview` command continues to show both configured markets.

Maintain US quantities and USD average purchase prices in the table, combined broker cash in D5, and the confirmed Holdings & Cash As Of date in P8. Daily updates preserve those inputs and manual decisions, while refreshing prices, company market cap, trailing P/E and available StockClarity data. The input date does not advance merely because quotes refresh. If quantities, cost or cash change while the script is fetching, it stops rather than overwriting them.

The Fidelity screenshot supplied 109.0087 owned MSFT shares and $85.98 FYIXX cash; FYIXX is counted once as broker cash, not also an investment row. Combined Vested + Fidelity cash was confirmed at $8,675.98 on 26 October 2026. Microsoft is owned stock, not an unexercised-option position. Its USD cost basis was not provided, so average cost and unrealised return remain blank. Its market value and portfolio weight still calculate. Once the USD total cost is provided, divide it by the held quantity to enter the per-share average in the sheet. No INR-to-USD conversion or exercise price is inferred.

The existing standard CSV and Vested XLSX readers remain available for explicit file imports. They are not needed for daily refreshes. File-import mode validates an exact exchange-qualified listing, fractional quantities, dated inputs and export totals; Vested average cost uses total invested divided by units rather than the broker's rounded display average.

## US transaction reconciliation

Run `python scripts/portfolio.py update-us`, or run `update` and answer `y` to refresh both markets. When prompted, enter the path to the full original Vested
transaction XLSX. The tracker reads **All Transactions**, **Trades** and
**Income** from that file as exported, including broker IDs when provided.
To reuse a fixed path, set `us_transactions` in the existing private settings
file. Use a new full export for each reporting period and check that it covers
the date you confirm.

The command asks for the coverage date shared by Vested and Fidelity/MSFT, and
the Fidelity cash balance at that cutoff. Use the earlier date if broker
statements cover different periods. A week with no activity still requires
confirmed statement coverage. Reconcile **US Portfolio** holdings and settled
cash to the same cutoff. The tracker reports cash in transit separately from
**US Portfolio!D5**.

Enter any Fidelity or Microsoft activity missing from the ledger using the
terminal prompts. Use statement dates, a stable broker ID or statement
reference, and the documented quantities and USD amounts. Microsoft vesting
uses the market value of net shares received. Enter new Fidelity cash deposits
or withdrawals as external capital only when the money enters or leaves the
overall portfolio.

The tracker asks for a classification when a new Vested deposit, withdrawal or
split appears. For a Microsoft sale receipt, give the matching sale ID and
document any difference between sale proceeds and the amount received. For a
split, enter the ticker and signed share change. Unresolved items and other
unsupported corporate actions block ledger reconciliation.

The portfolio refresh runs first. The command reports imported transactions,
external flows, unresolved activity and reconciliation results. It reads back
the ledger before advancing **US Performance Control!B2**. A reconciliation
failure returns an error and leaves the prior cutoff in place. If a ledger write
succeeds and verification is interrupted, rerun with the same evidence. Confirmed
Fidelity cash changes are recorded separately from the historical proxy.

The Python command and the consolidated performance script can operate without
the old **US Transaction Import** tab. Retire any use of the legacy Apps Script
import preview, commit and setup functions before removing that tab.

## Behaviour

Columns are located by header. Manual decisions, personal notes, additional
columns and existing formulas are protected. Zerodha/Coin is authoritative for
India quantities and Status: held positions become Invested; zero or absent
positions become Exited with zero quantity. Historical rows and notes remain.
This applies only after both broker stocks and Coin have been read and validated.
US Status remains manual; missing file-import positions require reconciliation.

India and US use separate currencies. India weights include stocks + Coin mutual funds + broker cash. US weights use US stocks + ETFs + US broker cash. US quantities, average costs, combined broker cash and the confirmed holdings/cash date are maintained in the US sheet. Daily quote refreshes do not re-import or re-date those inputs. Missing cash or any held position's dated price blocks complete
weights. Quotes retain source dates; fetch time does not imply price freshness.
Older dates remain visible because a maximum-age policy has not been agreed.
Prices now use the existing free Yahoo batch fetcher for both markets. Indian
tickers map to their exact exchange suffix (.NS for NSE, .BO for BSE); unsupported
symbols remain gaps rather than being guessed. Provider currency and timestamps
are checked. Requests are split into at most 20 symbols. Kite supplies stocks, Coin units, average costs, cash and login. Live testing returned dated INR quotes for all 21
current Indian holdings; no Screener fallback is needed for that coverage.
If the table lacks space, preview still values every holding and reports the
additional rows needed; it proposes no cells beyond the existing table.

The user confirmed the live cash balance; settings now select
`available.live_balance`. Executed sales retain Kite's already-reduced quantity
when opening quantity equals remaining plus sold quantity; they are not subtracted
again. T1 shares are included alongside settled shares: imported quantity is
`quantity + t1_quantity`. When T1 or sold shares are present, `opening_quantity`
must equal `quantity + t1_quantity + used_quantity`. Missing, negative or fractional
T1 quantities and unreconciled totals stop the import. Broker average purchase
price is retained; realised quantity is not added again. Other quantity
discrepancies still stop for reconciliation.

StockClarity's 11 monitored securities are research coverage, not a confirmed
holding count. Daily thesis status and signals are matched to portfolio identifiers. Personal sell/review conditions are recorded in the sheet; the chat review applies them without changing My Action. Missing research never implies Hold.

## Test and remaining work

```powershell
python -B -m unittest discover -s scripts -p test_portfolio.py -q
```

The one self-contained test file covers 120 checks with mocked network/broker
responses. It creates and cleans its own temporary inputs. Normal runs save no
temporary output and generate no helper bytecode caches.

Google and Kite holdings/funds access have been verified. Actual Indian holdings
and the live cash field have been reconciled, including an executed partial sale.
The combined India table has been updated and verified with 21 stocks and one Coin mutual fund. Market cap and P/E were populated for all 21 stocks. The US table has nine positions (eight stocks and a gold ETF), including Fidelity MSFT, and confirmed combined broker cash of $8,675.98 dated 26 October 2026. Daily US refreshes read the sheet itself; the original export is no longer required. StockClarity research is connected as described below.

## Automatic fundamentals and Coin

The same `update` command refreshes Indian stock market cap (INR crore) and P/E from Screener.in. Consolidated figures are preferred, with standalone used when consolidated data is absent. P/E is the provider's displayed Stock P/E. These are company figures as fetched, not recalculated from the Yahoo price. BSE codes are resolved from Kite's official instrument master when a symbol route is unavailable. Missing or non-applicable figures preserve previous cells and produce a visible console gap; source URLs, fetch times and missing fields are saved in the Last Refreshed note. US company market cap (USD million) and positive trailing P/E use Yahoo's public quote endpoint with an in-memory public cookie/crumb session, using the existing requests dependency. Only public ticker symbols are sent; holdings, costs, cash and broker credentials are not. Company P/E and company market cap are not inferred for ETFs. Negative or missing P/E is a gap; the initial OKLO P/E is blank because trailing earnings are negative. Source URLs, fetch times and missing fields are retained in the Last Refreshed note. No files, CLI options or extra runtime dependencies were added.

Sector is always manual and never overwritten. Conviction, sell condition, action and personal notes are also preserved. India Status follows authoritative Zerodha/Coin holdings; US Status remains manual. Stock names fill only blank cells; quantities, average costs, prices, cash, market cap and P/E are refreshed automatically when supplied.

Coin holdings join the existing India table as `MF:<ISIN>`; no extra tab or runtime file is needed. Quantity means units and Current Market Price means NAV for these rows. Fractional units are retained. AMFI's public NAV file is matched by exact ISIN and supplies both NAV and its actual date. Coin can return an undated NAV, so it is not treated as fresh. If Coin or a matching dated AMFI NAV is unavailable, the combined refresh stops before writing. Pledged/discrepant fund holdings require reconciliation. Market cap and P/E remain blank for new fund rows; no fund-level P/E is inferred.

The Investments Value summary includes stocks and funds. Weights use their combined market value plus the single broker cash balance; cash is counted once. NAV dates can precede stock quote dates and are retained separately in the Last Refreshed cell note. Last Refreshed records successful sync time, not a common valuation date.

## StockClarity daily research

Run StockClarity first, then the same `python scripts/portfolio.py update` command. The tracker reads the latest saved `thesis_snapshots` record per company, copying its thesis status and Buy/Hold/Sell decision. It neither starts analysis nor recalculates recommendations from thesis status, P/E or price.

The existing sibling `StockClarity/.env` supplies the database connection; credentials are not copied into tracker settings or printed. PostgreSQL access uses a read-only transaction with connection/query timeouts. The tracker environment needs the `psycopg2-binary` and `python-dotenv` dependencies listed in the existing requirements file. If the repo moves, `stockclarity_repo` can point to its new location in the existing private settings file.

Matching uses Indian company symbols across NSE/BSE, the official Kite BSE code mapping for numeric BSE identifiers, and the NSE SME segment suffix. US tickers are matched only to US company identifiers when US import is enabled. Company names and sectors are not used to guess identity; ambiguous matches are flagged.

The two automatic columns contain `StockClarity Thesis Status` and `StockClarity Signal`. Stocks outside coverage show `Not covered`; mutual funds and ETFs show `Not applicable`. Existing company records without daily results show `No snapshot`. An unavailable database, invalid result or missing signal shows `Unavailable` rather than carrying an old Buy/Hold/Sell forward as current. Snapshots dated before today include their source date in the visible status/signal. The actual research date, company ID and source explanation are retained in the Last Refreshed cell note alongside the separate price/NAV dates.

Sector, My Thesis Conviction, My Sell Condition, My Action, notes and existing formulas remain protected. India Status follows Zerodha/Coin; US Status remains manual. The two StockClarity columns are source-managed and will be overwritten on refresh. Research is attached to imported portfolio positions; this does not automatically add StockClarity's other monitored companies to your holdings.

## India completion review

The agreed India workflow is implemented in `scripts/portfolio.py`: stocks and Coin funds in one table, cash-inclusive weights, dated Yahoo/AMFI prices, Screener company fundamentals and saved StockClarity research. All automatic columns are resolved by header. No separate launcher, export or dashboard is needed.

Review Reason is deliberately left blank and is not a calculated field. Its legacy India template formulas were removed; future row expansion copies only the three financial calculation formulas. Any later manual content in Review Reason is preserved.

India Status and quantities reconcile automatically to validated Zerodha/Coin holdings, including exits and new holdings. The US workflow still stops for a zero-quantity position manually marked Invested or unresolved missing holdings. Login is still required when the Kite session expires. T1 shares are included after opening/settled/T1/sold quantities reconcile; pledged or discrepant quantities still stop for review. Fundamentals gaps preserve existing cells and are reported in the console and source notes. Source fetch time is never substituted for the underlying quote/NAV/research date; no maximum quote-age policy is configured. Run StockClarity before updating the portfolio to consume its latest completed snapshot.

## India layout and original thesis notes

The India table ends with My Thesis Conviction, My Sell Condition and My Action. Review Reason is hidden immediately before those three fields. The tracker identifies every field by header, including after column moves. Native dropdowns and the financial formulas remain intact.

Seven conviction cells have one-time baseline notes from the stored StockClarity owner theses: Aartech, Astra Microwave, HBL Engineering, MapmyIndia, Qualitek Labs, Sacheerome and Zen Technologies. Hover a populated conviction cell to read the original investment thesis, four assumptions, their horizons/definitions, relevant recorded checkpoints and the baseline source date. The dropdown is your current conviction. Daily refreshes preserve these notes; they do not rewrite the original investment case. Other stocks remain without baseline notes until their original rationale is captured.

## Current conviction and chat review

Edit current personal conviction in India Portfolio's My Thesis Conviction dropdown. The six matching Indian rows in Ideas Invested In use direct cell links, such as `='India Portfolio'!P14` for Astra; their earlier explanations are preserved as cell notes. If you sort the source portfolio rows, recheck these six links because they follow cell addresses. The US table now has the same final three columns and hidden Review Reason. Alibaba, Qualys, Frequency Electronics and M-tron carry High conviction, explicitly approved as the equivalent of their existing Strong entries. US ideas rows 23-26 use direct links to the corresponding portfolio conviction cells; earlier explanations are preserved as notes. The four portfolio conviction notes retain those explanations and existing monitoring checkpoints, without inventing additional original thesis text. Other convictions, sectors and all My Action values remain manual. The agreed company sell/review rules are populated for the seven stocks. AAAU is a physical gold ETF: company P/E and the single-stock limit are not applied, and no gold-specific allocation/exit rule has been supplied.

The single-file Codex skill lives in this repository at [.agents/skills/portfolio-review/SKILL.md](../.agents/skills/portfolio-review/SKILL.md), so it can be committed with the tracker. Open Veda-advisor in Codex and, after the normal daily update, ask: `Use $portfolio-review to review my portfolio. Give a Buy, Hold or Sell value for every stock, with evidence.`

An unqualified portfolio review starts at Portfolio Summary, assesses the combined value, India/US split, asset/cash mix and shared concentrations, then drills into India Portfolio and US Portfolio. It reconciles the summary to the source tabs, uses one FX rate for overall stock/sector weights, and returns to the overall impact of proposed actions. The skill's workbook link opens the summary tab directly. Missing FX or incomplete totals qualify the overall assessment without preventing supported market-level reviews.

The output begins with the holistic assessment and then provides separate stock-action tables, exit checks, concentration assessments and cash-only purchase budgets for India and US. An explicit India-only or US-only request narrows the scope. US research uses SEC and issuer filings as applicable, including foreign issuers listed in the US. Each market retains its own investments-plus-cash denominator and currency; the summary's INR/USD display setting does not pool broker cash or change the approved market concentration limits. Overall concentrations are reported without inventing additional limits or target country allocations. Funds and ETFs remain in their market's denominator without inheriting company P/E or single-stock exit rules.

The review evaluates buying opportunities, exit-rule breaches and portfolio balance. High and Medium personal conviction are eligible for Buy, with High preferred and stronger supporting evidence required for Medium. Valuation, business evidence and portfolio fit must support adding; P/E below 100 alone is not a Buy signal. Proposed purchases use current broker cash only, shared across all candidates; sales or mutual-fund redemptions must not be proposed to finance purchases, and proposed sale proceeds are excluded from the purchase budget. Independent exit-rule sells and concentration trims still apply. Trade proposals show amounts, funding and resulting weights. An unresolved material fact qualifies a Hold as provisional instead of claiming that the investment case passed.

Each review independently researches every company, including Low-conviction holdings, before recommending an action. It checks the latest released results and relevant annual-report/audit evidence, subsequent filings, material news and credible outside analysis, including contrary views. Cash conversion, debt, earnings quality, valuation and corporate actions are checked where relevant. Recommendations cite dated evidence and disclose material research gaps; an inaccessible filing or incomplete search is not treated as a passed exit check.

StockClarity thesis status, signals and grading are excluded; the automatic sheet columns remain informational. Your own thesis notes, conviction, conditions and stated judgements provide the personal context for the independent assessment. My Action stays manual and suggestions stay in chat. This adds no Python command or StockClarity integration. The skill requires access to the sheet and web research tools; it does not grant ordinary ChatGPT access to local files.

The portfolio-review skill can also consult the sibling `veda-new-research` checkout, or an explicitly supplied research-root path, for detailed company KBs, Audits and Source Inventories. It matches verified issuer identity, exchange/ticker and market, reads the files in place as dated evidence, and continues independent research when a KB is absent, inaccessible or ambiguously matched. Every review still verifies current prices, valuation and material developments; dated company BUY/HOLD/SELL conclusions remain separate from portfolio Buy/Hold/Sell suggestions under the existing personal rules. This requires read access to the research checkout and introduces no refresh-script or StockClarity changes, copied KBs, database or automatic writes to company research or portfolio/manual inputs.

## Shared portfolio layout

Both tabs use the same 18-column order, common summary cards (Investments Value, Broker Cash, Total Value, Cash Weight, Sync Status, Holdings), column widths, readable headers and compact 32-pixel rows. Review Reason stays hidden before the final three manual decision columns. Full sell conditions remain unchanged in the cells and are also available in their hover notes.

Holdings & Cash As Of is at P8 in both tabs. India refreshes it from the older broker holdings/cash date after a verified update. US users maintain it manually; daily US price refreshes do not advance it. Currency/cap units, integer Indian stock quantities, four-decimal fund units/NAVs and fractional US quantities keep their respective meanings. Yellow cells identify manual inputs; India holdings/cost/cash remain automatic, while US quantities/cost/cash/date remain manual.

## Consolidated summary

Portfolio Summary is a three-column formula view of the India and US tabs. B2 selects INR or USD; all amounts and currency labels follow the selection, while allocation percentages stay the same. No amounts or formulas need to be maintained in this tab. Existing source-tab inputs and the daily `update` command remain unchanged.

B15 uses `GOOGLEFINANCE("CURRENCY:USDINR")` for automatic conversion. The workbook recalculates on changes and hourly. Google controls the external quote's availability and timing; B16 is the calculation date, not a guaranteed quote timestamp. Missing rates or incomplete source totals display Unavailable instead of a partial portfolio total. Source refresh dates remain visible separately.

Mutual funds are identified by MF: tickers. The current gold allocation covers BATS:AAAU. If another ETF or a new asset class is introduced, its classification must be added; the current residual stocks calculation does not distinguish other ETF types.

AMFI NAV validation is scoped to exact ISINs held in Coin. Unrelated future-dated feed records do not block refresh; future-dated NAVs for held funds still stop the update with the affected ISIN and date.

Post-write calculation mismatches report the tab, cell, ticker, field and actual/expected values. Such failures can occur after source cells have been written; Last Refreshed advances only after the calculations verify.

Confirmed zero-quantity Exited rows are removed from the India holdings list after authoritative Zerodha/Coin source writes and calculations verify. Rows are deleted bottom-up, then the remaining holdings, formulas and table are re-read and verified before Last Refreshed advances. US rows and watchlist rows are not removed by this cleanup.

US current market prices are managed GOOGLEFINANCE formulas referencing each row ticker. Updates install missing formulas and preserve existing managed formulas; other price formulas stop for review. Post-write values, weights and returns are verified against effective prices from the same Sheets readback, so live price movements do not cause false mismatches against the Yahoo preview. Price metadata identifies GOOGLEFINANCE and does not claim the preview quote timestamp is the live formula timestamp. User-confirmed combined US cash is $4,977.98 (Vested $4,892.00 plus Fidelity $85.98), confirmed 31 October 2026.

India stock prices also use managed GOOGLEFINANCE formulas. NSE SME segment suffixes are removed for Google lookup; BSE holdings are canonicalized to their NSE ticker when the exact ISIN is listed on NSE, and BSE-only listings use exact numeric BOM codes from Kite's instrument master. Coin mutual funds continue to use exact-ISIN dated AMFI NAVs. Verification uses live stock prices plus fund NAVs from one grid readback, including their shared cash-inclusive denominator.

Sacheerome (NSE:SACHEEROME-SM) is an explicit Google coverage exception: both its NSE symbol forms returned no data during verification on 31 October 2026. Its price remains a dated Yahoo snapshot updated by the script, with this exception documented in the cell note and price evidence. The other 18 currently held India stocks returned valid GOOGLEFINANCE quotes.
