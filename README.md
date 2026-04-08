# LLM-MT5 Bridge v2

LocalAI agent architecture for MT5 trading. The LLM is the decision-making core; SMC heuristics are MCP tools the agent calls on-demand.

Two desks run concurrently:
- **Fast desk** — Gemma 3 4B, M5/H1 scalp, 30-second poll
- **SMC desk** — Gemma 3 12B, D1/H4/H1 structure, 5-minute poll

---

## Prerequisites

| Requirement | Notes |
|---|---|
| MT5 terminal | Running on Windows, account logged in, algo trading enabled |
| LocalAI ≥ v4 | Docker Desktop with CUDA backend (RTX 3050 8GB or better) |
| Python 3.13 | Windows — MetaTrader5 package requires Windows |
| Node.js ≥ 20 | For the Solid.js UI |

---

## Setup

### 1. Clone and create venv

```bash
git clone https://github.com/youruser/LLM-MT5-Bridge-v2
cd LLM-MT5-Bridge-v2
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
pip install python-dotenv   # optional — enables .env loading
```

### 2. Configure environment

```bash
cp .env.example .env
```

Edit `.env`:
- Set `ACCOUNT_MODE=dry_run` (keep this until everything is verified)
- Set `MT5_TERMINAL_PATH` if MT5 is not on the default path
- Set `LOCALAI_BASE_URL` to match your LocalAI Docker port (default: `http://localhost:8080`)
- Leave `DB_PATH` and `RISK_LOG_PATH` empty to use repo-root defaults

### 3. Load LocalAI model configs

Copy both YAML files into your LocalAI `models/` volume (the directory mounted into the Docker container):

```bash
copy configs\localai_model_fast.yaml  <localai-models-dir>\
copy configs\localai_model_smc.yaml   <localai-models-dir>\
```

Restart the LocalAI container to pick up the new configs.

### 4. Download model weights

Download the GGUF files into the same `models/` directory:
- `gemma-3-4b-it-qat.gguf` — Fast desk
- `gemma-3-12b-it-qat.gguf` — SMC desk

### 5. Create LocalAI agents

After LocalAI starts with the model YAML files loaded, create the two agents via the LocalAI UI or API. The agent names must match the YAML `name:` fields:
- `fast-desk-gemma`
- `smc-desk-gemma`

The YAML files configure MCP stdio transport automatically — LocalAI will launch `mcp_server.server` as a subprocess when an agent call arrives.

### 6. UI setup (optional)

```bash
cd apps\ui
npm install
npm run dev   # serves on http://localhost:5173
```

---

## Running

```bash
# From repo root, with venv active
python main.py
```

The process starts in `dry_run` mode by default — agents run and make decisions, but no orders are placed. Check the log output and UI to verify agents are connecting and responding before enabling live trading.

To enable live order placement, set `ACCOUNT_MODE=live` in `.env` and ensure a real MT5 account is connected.

---

## Resetting the kill switch

The kill switch latches after 3 consecutive losing trades and requires manual acknowledgment.

**Via UI:** The red banner at the top of every page has a "Reset" button.

**Via HTTP:**
```bash
curl -X POST http://localhost:8001/kill-switch/reset \
     -H "Content-Type: application/json" \
     -d '{"confirm": true}'
```

The kill switch does **not** auto-reset at the start of a new day. Operator review is required.

---

## API endpoints

The REST API runs on port 8001 (configurable via `API_PORT`).

| Method | Path | Description |
|---|---|---|
| `GET` | `/status` | Desk state, risk metrics, MT5 connectivity |
| `GET` | `/positions` | Open positions with desk_owner |
| `POST` | `/kill-switch/reset` | Reset kill switch (`{"confirm": true}`) |
| `GET` | `/outcome-log` | Last 20 trade outcomes |

---

## Known stubs — complete before live trading

The following items are functional skeletons that need content before the system trades with any edge:

### 1. Strategy knowledge files (critical)

`agents/knowledge/fast_strategy.md` and `agents/knowledge/smc_strategy.md` are marked `# STUB`. They contain the structural framework but not actual trading rules. The agents read these as RAG knowledge — without real content, decisions will be low quality.

Fill in:
- Exact entry criteria with numeric thresholds
- Stop loss placement rules with specific examples
- Trade management rules (partial exits, trailing stops if applicable)
- Edge cases and invalidation criteria

### 2. Per-desk risk budget config panel

`db_manager.py` seeds defaults at startup (`fast: 1% risk, 3 trades/day`; `smc: 2% risk, 2 trades/day`). There is no UI panel to change these yet. To adjust limits, update `_DEFAULT_BUDGETS` in `db/db_manager.py` or write directly to the `risk_budget_state` table.

### 3. Lot size calculation in agents

The Fast and SMC agents are expected to compute `lot_size` by calling `get_account_state()` and `get_desk_budget()` via MCP tools, then calculating risk-based sizing. The `output_format.md` knowledge file documents this contract. Verify the agents are computing sensible lot sizes during dry-run before enabling live mode.

### 4. LocalAI agent creation

Agents must be created manually in LocalAI after the YAML model configs are loaded. The YAML configures the model and MCP tools, but the agent entity itself (linking model to knowledge base and tool access) must be created via the LocalAI UI or `POST /v1/agents`.