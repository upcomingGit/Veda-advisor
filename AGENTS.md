# Portfolio updates from VS Code Chat

- Run the canonical workflow in `scripts/portfolio.py` for portfolio updates. Use `update-us` for the US, `update-in` for India, and `update` for both, answering yes to include the US. US-only updates do not use Kite authentication.
- Use the original Vested XLSX attached or referenced in chat as the transaction input. For a recent export, verify overlap with the existing ledger at or before the prior cutoff and reconcile all activity within the export window. Request a wider export if overlap cannot be established. Use the holdings export to confirm the quantities, costs, and snapshot date.
- Run transaction parsing, deduplication, holdings and cash reconciliation, and cutoff verification through the canonical workflow. A direct holdings edit or timestamp change cannot complete a US update. Only the validated workflow may advance the performance cutoff.
- Use the confirmed statement coverage date and confirmed Fidelity cash and activity, including when balances are unchanged. Advance the cutoff after successful reconciliation even when the ledger has no new transactions.
- Report transactions parsed, already recorded, and newly posted, holdings and cash reconciliation, any cash discrepancy, and the previous and verified cutoff. If reconciliation fails, report what blocked the update.
