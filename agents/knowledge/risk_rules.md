# Risk Rules

These rules are enforced by the risk_supervisor. Agents must be aware of them
and must not recommend entries that would violate them — the supervisor will
block execution regardless, so an entry decision that ignores these rules
wastes a tool call cycle.

---

## Account-level limits

### Maximum drawdown — 5%
If `(balance - equity) / balance > 0.05`, both desks are paused.
No new entries are allowed until drawdown recovers below 4.5%.
Existing positions are **not** closed automatically — they are left to run.

### Kill switch — 3 consecutive losses
If either desk records 3 consecutive losing trades (net P&L < 0 at close),
**all trading stops immediately** across both desks.
The kill switch requires a **manual reset** — it does not reset automatically
at the start of a new day. An operator must clear the flag before trading resumes.

---

## Per-desk limits

### Fast Desk
- Maximum **3 trades per day** (resets at 00:00 UTC)
- Maximum **1% of account balance** at risk per trade (determines lot size)
- Check `get_desk_budget("fast")` before entering: if `trades_today >= 3`, output `"wait"`

### SMC Desk
- Maximum **2 trades per day** (resets at 00:00 UTC)
- Maximum **2% of account balance** at risk per trade
- Check `get_desk_budget("smc")` before entering: if `trades_today >= 2`, output `"wait"`

---

## Correlated exposure rule

Fast Desk and SMC Desk **cannot both hold the same symbol in the same direction**
simultaneously.

Before entering, call `get_open_positions()` and check for positions on the same
symbol with the same direction owned by the other desk. If one exists, output `"wait"`.

Taking the **opposite side** on the same symbol is allowed (hedging is valid).

---

## MT5 disconnection

If any MCP tool returns `{"error": "mt5_disconnected"}`:
- **All new entries are blocked** — output `"wait"` immediately
- **Do not attempt to close or modify existing positions** — leave them untouched
- Report the disconnection in the `reasoning` field
