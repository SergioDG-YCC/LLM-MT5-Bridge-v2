# BUILD PROMPT — LLM-MT5 Bridge v2 (LocalAI Agent Architecture)
> Prompt for GitHub Copilot (Sonnet). Read this entire document before writing any code.
> The goal is a NEW repository built from scratch, selectively migrating components from
> https://github.com/SergioDG-YCC/heuristic-metatrader5-bridge

---

## CONTEXT & RATIONALE

The previous system (`heuristic-metatrader5-bridge`) used pure heuristic pipelines for trade
decisions, with LLM validation only at the final stage of the SMC desk. This caused two critical
failures:

1. **Fast Desk interference**: Fast desk opened positions whose open P&L/exposure corrupted the
   SMC desk's risk calculation, causing SMC to operate against its own thesis.
2. **Heuristic rigidity**: Boolean gate cascades (choch_aligned AND zone_valid AND volatility_ok…)
   produced near-zero pass rates under real market conditions. The system almost never traded,
   and when it did, the heuristics had already discarded the best setups.

**New architecture**: The LLM is the decision-making core. Heuristics are demoted to
**MCP tools** — functions the LLM calls on-demand to gather structured evidence. The LLM
reasons with that evidence and decides. This eliminates prompt size explosion (the LLM only
fetches what it needs, per query) and allows nuanced decisions ("yes, but extend SL to cover
the OB wick").

The infrastructure uses **LocalAI v4 Agents** running locally on Windows 11 with Docker Desktop.
Models: Gemma 3 4B QAT (fast decisions) and 12B QAT (SMC analysis). Both are served via
llama-cpp/CUDA backend.

---

## REPOSITORY STRUCTURE TO CREATE

```
llm-mt5-bridge/
├── README.md
├── .env.example
├── requirements.txt
│
├── mt5_core/                    # MIGRATED from old repo — MT5 connector layer
│   ├── __init__.py
│   ├── connector.py             # MT5 Python API wrapper, connection management
│   ├── data_cache.py            # In-RAM OHLCV + tick cache (the asset, keep it)
│   ├── zone_detector.py         # MIGRATED: smc_zone_detection logic (OB, FVG, sweeps)
│   └── account_state.py         # build_live_state() — account + open positions snapshot
│
├── mcp_server/                  # NEW — MCP server exposing mt5_core as tools
│   ├── __init__.py
│   ├── server.py                # Main MCP server entry point (stdio transport)
│   ├── tools_market.py          # get_ohlcv, get_tick, get_spread
│   ├── tools_smc.py             # get_zones, get_fvg, get_liquidity_levels
│   ├── tools_account.py         # get_account_state, get_open_positions, get_desk_budget
│   └── tools_thesis.py          # get_active_thesis, save_thesis_outcome
│
├── agents/                      # NEW — LocalAI agent configurations
│   ├── fast_desk_agent.json     # Agent export for LocalAI Fast desk
│   ├── smc_desk_agent.json      # Agent export for LocalAI SMC desk
│   ├── risk_agent.json          # Agent export for centralized risk supervisor
│   └── knowledge/               # Markdown docs loaded as RAG knowledge base
│       ├── smc_strategy.md      # MIGRATED: SMC strategy reference
│       ├── fast_strategy.md     # MIGRATED: intraday scalp rules
│       ├── risk_rules.md        # Account pressure, desk budget, kill switch rules
│       └── output_format.md     # Strict JSON output spec for each agent
│
├── orchestrator/                # NEW — Python runtime that manages agent interactions
│   ├── __init__.py
│   ├── fast_desk.py             # Fast desk loop: polls market → calls agent → executes
│   ├── smc_desk.py              # SMC desk loop: thesis builder + execution
│   ├── risk_supervisor.py       # Centralized risk: reads all open positions, enforces limits
│   ├── desk_isolator.py         # NEW — prevents Fast/SMC position interference
│   └── execution_engine.py      # MIGRATED: order placement, SL/TP management via MT5
│
├── db/                          # MIGRATED schemas, adapted
│   ├── schema.sql               # Zones cache, thesis cache, outcome log
│   └── db_manager.py
│
├── apps/
│   └── ui/                      # MIGRATED: Solid.js UI (adapt endpoints, keep visual spec)
│
├── configs/
│   ├── localai_model_fast.yaml  # LocalAI model YAML for Gemma 4B with MCP config
│   ├── localai_model_smc.yaml   # LocalAI model YAML for Gemma 12B with MCP config
│   └── settings.py              # Central config: symbols, timeframes, risk params
│
└── docs/
    ├── architecture.md
    └── setup.md
```

---

## COMPONENT MIGRATION INSTRUCTIONS

### FROM old repo — COPY AND ADAPT (do not rewrite from scratch):

**`mt5_core/connector.py`**
- Source: `apps/` or root Python files in old repo that call `import MetaTrader5 as mt5`
- Keep: `initialize()`, `shutdown()`, `copy_rates_from_pos()`, `copy_ticks_from()`, symbol
  normalization (the `UsDollar` casing fix must be preserved — symbol names must go through
  a broker-specific normalization map before any MT5 call)
- Adapt: wrap in a class `MT5Connector` with connection state management

**`mt5_core/data_cache.py`**
- Source: wherever OHLCV data is held in RAM in the old repo
- Keep: the in-memory cache structure, the refresh loop
- Adapt: expose a clean `get_ohlcv(symbol, timeframe, n_bars) -> pd.DataFrame` interface
  that the MCP tools will call

**`mt5_core/zone_detector.py`**
- Source: `smc_zone_detection` module or equivalent in old repo
- Keep: Order Block detection, Fair Value Gap detection, liquidity sweep detection
- Adapt: All detector functions must return **structured dicts**, not booleans. Example:
  ```python
  # OLD (heuristic gate):
  def is_valid_ob(candles) -> bool: ...
  
  # NEW (evidence provider):
  def get_order_blocks(symbol, tf) -> list[dict]:
      # returns: [{price_high, price_low, formed_at, type, mitigation_pct, freshness}, ...]
  ```
  The LLM will judge validity — the detector only measures and reports.

**`orchestrator/execution_engine.py`**
- Source: order placement logic in old repo
- Keep: MT5 order send, SL/TP calculation, position tracking
- Adapt: must accept a structured `ExecutionOrder` dataclass from the agent response parser,
  not derive parameters from heuristic state

**`db/schema.sql`**
- Source: existing SQLite schema from old repo
- Add: `outcome_log` table with columns `(thesis_id, desk, entry_price, exit_price,
  pnl_pct, was_ai_override, exit_reason, timestamp)` — needed for memory curator

---

## NEW COMPONENTS TO BUILD

### `mcp_server/server.py`

Use the `mcp` Python library (`pip install mcp`). Transport: **stdio** (LocalAI will launch
this as a subprocess). The server must start cleanly within 2 seconds.

```python
# Pattern to follow:
from mcp.server import Server
from mcp.server.stdio import stdio_server
import mcp.types as types

server = Server("mt5-bridge")

@server.list_tools()
async def list_tools() -> list[types.Tool]: ...

@server.call_tool()
async def call_tool(name: str, arguments: dict) -> list[types.TextContent]: ...
```

All tools must return **JSON strings** (serialized dicts/lists). Never return raw dataframes.
All tools must handle MT5 disconnection gracefully — return `{"error": "mt5_disconnected"}`.

**Tools to implement** (exact names — LocalAI agent configs reference these):

| Tool name | Arguments | Returns |
|---|---|---|
| `get_ohlcv` | symbol, timeframe, bars=50 | `[{t,o,h,l,c,v}, ...]` |
| `get_tick` | symbol | `{bid, ask, spread_pips, time}` |
| `get_order_blocks` | symbol, timeframe | `[{high,low,type,freshness,mitigation_pct}, ...]` |
| `get_fvg` | symbol, timeframe | `[{high,low,direction,filled_pct}, ...]` |
| `get_liquidity_levels` | symbol | `{buy_side: [...], sell_side: [...]}` |
| `get_account_state` | — | `{balance, equity, margin_pct, drawdown_pct, open_trades_n}` |
| `get_open_positions` | — | `[{symbol, direction, sl, tp, pnl_pct, desk_owner}, ...]` |
| `get_desk_budget` | desk | `{max_risk_pct, current_exposure_pct, trades_today}` |
| `save_thesis_outcome` | thesis_id, result_json | `{saved: true}` |

### `agents/knowledge/output_format.md`

This file is loaded as RAG knowledge by all agents. It must specify the exact JSON output
format the orchestrator expects. The LLM must end every response with a valid JSON block.
Example for SMC desk:

```markdown
# Required output format

Every response must end with a JSON block between <OUTPUT> tags:

<OUTPUT>
{
  "decision": "enter|wait|invalidate",
  "direction": "buy|sell|null",
  "entry_zone": {"price_high": 0.0, "price_low": 0.0},
  "sl_price": 0.0,
  "tp_price": 0.0,
  "confidence": 0.0-1.0,
  "reasoning": "one sentence max",
  "override_flags": []
}
</OUTPUT>
```

### `orchestrator/desk_isolator.py`

**This is the fix for the Fast→SMC interference bug.**

```python
class DeskIsolator:
    """
    Tracks which positions belong to which desk.
    Prevents a Fast desk position from contaminating SMC desk's
    risk/exposure calculations.
    """
    def get_smc_exposure(self) -> float:
        """Returns exposure only from SMC-owned positions."""
        
    def get_fast_exposure(self) -> float:
        """Returns exposure only from Fast-owned positions."""
        
    def can_smc_enter(self, proposed_direction: str) -> bool:
        """
        Returns False if Fast desk has an open position in the SAME
        direction on the same symbol — prevents correlated over-exposure.
        Does NOT block SMC from taking the opposite side (hedging is valid).
        """
```

Position ownership is stored in the `db` — when the execution engine places an order,
it tags the position with `desk_owner` (either "fast" or "smc") by writing the MT5 ticket
to a `position_ownership` table.

### `configs/localai_model_smc.yaml`

LocalAI model YAML that registers the SMC desk model with MCP:

```yaml
name: smc-desk-gemma
backend: llama-cpp
parameters:
  model: gemma-3-12b-qat.gguf
  temperature: 0.3
  top_p: 0.9
  max_tokens: 800
  context_size: 4096
  gpu_layers: 40
  f16: true
mcp:
  stdio: |
    {
      "mcpServers": {
        "mt5-bridge": {
          "command": "python",
          "args": ["-m", "mcp_server.server"],
          "cwd": "D:/llm-mt5-bridge"
        }
      }
    }
agent:
  max_attempts: 3
  max_iterations: 4
  enable_reasoning: true
  enable_planning: false
  enable_mcp_prompts: true
```

---

## AGENT PROMPT STRATEGY (compact system prompts)

Each agent's system prompt must be **under 350 tokens**. Strategy docs go in RAG, not the prompt.

**SMC desk agent system prompt:**
```
You are the SMC desk analyst for a forex trading lab.
Your job: analyze a proposed trade setup using available MCP tools, then decide.

Rules:
- Always call get_order_blocks and get_account_state before deciding.
- Only decide "enter" if OB is fresh (mitigation_pct < 30) AND account drawdown < 5%.
- If Fast desk has a correlated open position, call get_open_positions and factor it.
- Confidence below 0.6 → decision must be "wait".
- Output format is defined in your knowledge base (output_format.md).

You reason step by step, then output the JSON block.
```

**Fast desk agent system prompt:**
```
You are the Fast desk scalp analyst.
Your job: fast M5/H1 entry decisions. Speed over depth.

Rules:
- Call get_tick and get_ohlcv(bars=20) only. Do not call SMC tools.
- Check get_desk_budget("fast") — do not enter if trades_today >= 3.
- SL must be based on the last swing, not a fixed pip value.
- Output format is in your knowledge base.

Be concise. Total reasoning under 150 words.
```

---

## ORCHESTRATOR LOOP (pseudocode spec)

```python
# fast_desk.py — simplified loop
async def fast_desk_loop():
    while True:
        state = mt5_core.get_account_state()
        if not risk_supervisor.trade_allowed(state):
            await sleep(FAST_POLL_INTERVAL)
            continue
        
        # Call LocalAI agent via HTTP (not direct LLM — use the agent endpoint)
        response = await localai_agent_chat(
            agent="fast-desk",
            message=f"Current time: {now()}. Analyze EURUSD M5 for scalp entry."
            # No chart data in the message — agent will call MCP tools
        )
        
        decision = parse_output_json(response)
        
        if decision["decision"] == "enter":
            desk_isolator.register_position(ticket, desk="fast")
            execution_engine.place_order(decision)
        
        await sleep(FAST_POLL_INTERVAL)
```

Key principle: **the message to the agent is minimal** — just the symbol and a timestamp.
The agent fetches everything it needs via MCP tools. Never pre-load chart data into the message.

---

## WHAT NOT TO BUILD

- No boolean heuristic gate pipeline (no `if choch_aligned and fvg_valid and ...`)
- No "pre-filter" that kills candidates before the LLM sees them
- No shared risk state between desks (use DeskIsolator)
- No context window pre-loading of full OHLCV history
- No OpenWebUI layer — LocalAI agents handle everything natively

---

## SETUP NOTES FOR WINDOWS 11 / DOCKER

- Python 3.13, venv on `D:/llm-mt5-bridge/`
- LocalAI runs in Docker Desktop with CUDA backend (RTX 3050 8GB)
- MCP server runs as a Windows process (not inside Docker) so it can access MT5 terminal
  via the `MetaTrader5` Python package (which requires Windows)
- LocalAI model YAML `cwd` must be the absolute Windows path to the project root
- The MCP stdio command must use the venv Python:
  `"command": "D:/llm-mt5-bridge/.venv/Scripts/python.exe"`

---

## FIRST FILES TO CREATE (in order)

1. `requirements.txt` — mcp, MetaTrader5, pandas, numpy, aiohttp, sqlite3 (stdlib), fastapi (optional for UI bridge)
2. `mt5_core/connector.py` — migrate from old repo, wrap in class
3. `mt5_core/data_cache.py` — migrate in-RAM cache
4. `mt5_core/zone_detector.py` — migrate smc_zone_detection, convert to evidence-returning functions
5. `mcp_server/server.py` + `tools_*.py` — wire zone_detector and data_cache as MCP tools
6. `db/schema.sql` — migrate + add outcome_log and position_ownership tables
7. `orchestrator/desk_isolator.py` — the interference fix
8. `orchestrator/execution_engine.py` — migrate order placement
9. `configs/localai_model_fast.yaml` + `localai_model_smc.yaml`
10. `agents/knowledge/*.md` — migrate strategy docs, write output_format.md
11. `orchestrator/fast_desk.py` + `smc_desk.py` + `risk_supervisor.py`
12. `apps/ui/` — adapt Solid.js UI to new API endpoints

---

*End of build prompt.*
