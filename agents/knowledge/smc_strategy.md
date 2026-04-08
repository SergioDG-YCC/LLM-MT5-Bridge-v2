# STUB — fill with full strategy content before live trading

# SMC Desk Strategy Reference

This document defines the analytical framework used by the SMC desk agent.
The agent calls MCP tools to gather evidence and applies these principles
to decide whether to enter, wait, or invalidate a thesis.

---

## Core approach: pure price action

The SMC desk uses **no conventional indicators** — no EMA, RSI, MACD, Bollinger Bands,
or similar. All decisions are derived from price structure, order flow, and liquidity.

The LLM is the decision-maker. The MCP tools (get_order_blocks, get_fvg,
get_liquidity_levels) provide structured evidence. The agent weighs that
evidence and decides — it does not follow a checklist.

---

## Multi-timeframe framework

Analysis flows top-down:

1. **D1 — Bias**: Is price in a premium or discount zone? What is the dominant trend?
   Use `get_order_blocks(symbol, "D1")` and `get_liquidity_levels(symbol)`.

2. **H4 — Structure**: Where are the key Order Blocks and FVGs?
   Use `get_order_blocks(symbol, "H4")` and `get_fvg(symbol, "H4")`.

3. **H1 — Entry**: Is price returning to a valid H4 OB or FVG for entry?
   Use `get_order_blocks(symbol, "H1")` and `get_fvg(symbol, "H1")`.

Entry is only considered when all three timeframes are aligned.

---

## Zone validity criteria

### Order Blocks
- `mitigation_pct < 30` — zone body is mostly untested
- `freshness` within the last 20 bars (freshness > 0.6 preferred)
- `structure_break` must be `"bos"` or `"choch"` — no unvalidated OBs
- Prefer OBs that have not been mitigated (`mitigated: false`)

### Fair Value Gaps
- `filled_pct < 50` — imbalance is less than half-filled
- Gaps from impulsive moves only (large gap_size relative to timeframe ATR)

### Liquidity sweeps
- A sweep of a BSL/SSL level before a reversal is a high-probability setup
- Use `get_liquidity_levels(symbol)` to identify untapped pools

---

## Entry conditions (summary)

- D1 bias is clear (bullish or bearish — not ranging)
- H4 OB or FVG present and valid (per criteria above)
- H1 price action confirms return to zone (no strong opposing momentum)
- Account drawdown < 5% (`get_account_state` → `drawdown_pct`)
- Desk budget available (`get_desk_budget("smc")` → `trades_today < 2`)
- No correlated Fast desk position (`get_open_positions` check)

If any condition fails, output `"wait"` — not `"invalidate"`.
Invalidate only when the thesis zone is structurally broken.
