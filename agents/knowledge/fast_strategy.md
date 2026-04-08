# STUB — fill with full strategy content before live trading

# Fast Desk Strategy Reference

This document defines the analytical framework used by the Fast desk agent.
Speed is the priority: minimal tool calls, concise reasoning, fast decision.

---

## Core approach: M5/H1 intraday scalp

The Fast desk targets short-duration intraday moves using M5 momentum
with H1 structure alignment. It does **not** perform deep SMC analysis —
that is the SMC desk's domain.

Total reasoning must be **under 150 words**. If more analysis is needed,
output `"wait"` rather than over-thinking.

---

## Timeframe usage

- **H1** — structure and bias only: is the current move with or against the H1 trend?
  Use `get_ohlcv(symbol, "H1", bars=20)` to read recent closes.

- **M5** — entry timing: momentum candle, breakout, or pullback to support/resistance.
  Use `get_ohlcv(symbol, "M5", bars=20)` for entry context.

Do **not** call `get_order_blocks`, `get_fvg`, or `get_liquidity_levels`.
Those are SMC desk tools. Calling them wastes tokens and exceeds max_iterations.

---

## Entry conditions (summary)

- H1 trend direction is clear (last 10 closes moving consistently one way)
- M5 shows momentum in the same direction (2–3 same-direction candles)
- Spread is acceptable: `get_tick(symbol)` → `spread_pips < 2.0` for majors
- Desk budget available: `get_desk_budget("fast")` → `trades_today < 3`
- No correlated SMC position: `get_open_positions()` quick check

---

## Stop loss placement

SL is placed **beyond the last swing high or low** visible on M5 — not a fixed
pip value. Read the M5 OHLCV and identify the most recent swing extreme opposite
to the trade direction. Add a small buffer (0.5–1.0 pip) beyond that level.

Fixed-pip SLs are not allowed.

---

## Position management

- **Max hold time: 4 hours.** If the target is not reached in 4 hours,
  the orchestrator loop closes the position. The agent does not need to
  track this — the fast_desk.py loop enforces it.
- No scaling in or out — single entry, single exit.
- TP is set at the next significant H1 swing level or a 1.5R minimum.
