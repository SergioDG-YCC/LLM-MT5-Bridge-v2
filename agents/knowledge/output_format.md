# Agent Output Format

This document defines the strict JSON output contract for all agents.
It is loaded as RAG knowledge and must be followed in every response.

---

## Rule: always close with the output block

Every response **must** end with a JSON block between `<o>` and `</o>` tags.
The orchestrator parses only the content of the last `<o>` block found in the response.

If the block is missing, malformed, or contains invalid JSON, the orchestrator
defaults to **"wait"** and does not place any order. When in doubt, output "wait".

---

## SMC Desk output format

```
<o>
{
  "decision": "enter|wait|invalidate",
  "direction": "buy|sell|null",
  "entry_zone": {"price_high": 0.0, "price_low": 0.0},
  "sl_price": 0.0,
  "tp_price": 0.0,
  "lot_size": 0.0,
  "confidence": 0.0,
  "reasoning": "one sentence max",
  "thesis_id": "string|null",
  "override_flags": []
}
</o>
```

### SMC field rules

| Field | Type | Constraint |
|---|---|---|
| `decision` | string | Must be exactly `"enter"`, `"wait"`, or `"invalidate"` |
| `direction` | string | `"buy"` or `"sell"` when decision is enter; `"null"` otherwise |
| `entry_zone` | object | Both `price_high` and `price_low` must be non-zero when entering |
| `sl_price` | float | Must be non-zero when decision is enter |
| `tp_price` | float | Must be non-zero when decision is enter |
| `lot_size` | float | Pre-computed by orchestrator; echo the value passed in context, or 0.0 |
| `confidence` | float | 0.0–1.0; values below 0.6 force decision to `"wait"` |
| `reasoning` | string | One sentence maximum; no line breaks |
| `thesis_id` | string\|null | Carry forward from context if continuing a thesis; null for new setups |
| `override_flags` | array | Empty `[]` unless overriding a rule; name the rule being overridden |

---

## Fast Desk output format

```
<o>
{
  "decision": "enter|wait",
  "direction": "buy|sell|null",
  "sl_price": 0.0,
  "tp_price": 0.0,
  "lot_size": 0.0,
  "confidence": 0.0,
  "reasoning": "one sentence max"
}
</o>
```

### Fast Desk field rules

| Field | Type | Constraint |
|---|---|---|
| `decision` | string | Must be exactly `"enter"` or `"wait"` — no invalidate |
| `direction` | string | `"buy"` or `"sell"` when entering; `"null"` when waiting |
| `sl_price` | float | Must be non-zero when entering; derived from last swing, not fixed pips |
| `tp_price` | float | Must be non-zero when entering |
| `lot_size` | float | Echo value from context, or 0.0 |
| `confidence` | float | 0.0–1.0; below 0.6 forces `"wait"` |
| `reasoning` | string | One sentence maximum; total response under 150 words |
