"""
MT5 connector — single owner of the MetaTrader5 Python API.

Migrated from heuristic-metatrader5-bridge/src/.../infra/mt5/connector.py.
Adapted: stripped internal package imports, inlined symbol normalization map,
added is_connected() property.
"""
from __future__ import annotations

import os
import statistics
import time
from datetime import datetime, timezone
from typing import Any


# ---------------------------------------------------------------------------
# Broker-specific symbol normalization
# Certain symbols have non-standard casing that brokers use (e.g. "UsDollar").
# MT5 API calls must use the broker's exact casing.
# ---------------------------------------------------------------------------
_SYMBOL_CASING_MAP: dict[str, str] = {
    "USDOLLAR": "UsDollar",
}


def normalize_symbol_for_broker(symbol: str) -> str:
    """Return the broker-safe casing for a symbol.

    Most symbols pass through as-is (uppercased). Exceptions like 'UsDollar'
    are looked up in the casing map.
    """
    upper = str(symbol or "").strip().upper()
    return _SYMBOL_CASING_MAP.get(upper, upper)


# ---------------------------------------------------------------------------
# Timeframe map
# ---------------------------------------------------------------------------
TIMEFRAME_MAP: dict[str, str] = {
    "M1": "TIMEFRAME_M1",
    "M5": "TIMEFRAME_M5",
    "M15": "TIMEFRAME_M15",
    "M30": "TIMEFRAME_M30",
    "H1": "TIMEFRAME_H1",
    "H4": "TIMEFRAME_H4",
    "D1": "TIMEFRAME_D1",
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _safe_iso_from_epoch(epoch: int | float | None, offset_seconds: int = 0) -> str:
    try:
        value = int(epoch or 0)
    except (TypeError, ValueError):
        value = 0
    try:
        value += int(offset_seconds or 0)
    except (TypeError, ValueError):
        pass
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(value)) if value > 0 else ""


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class MT5ConnectorError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Connector
# ---------------------------------------------------------------------------

class MT5Connector:
    """Serialized, stateful wrapper around the MetaTrader5 Python API.

    Only one instance should exist per process. All MT5 API calls go through
    this class to ensure serialization (MT5 API is not thread-safe).
    """

    def __init__(
        self,
        *,
        terminal_path: str = "",
        watch_symbols: list[str] | None = None,
        magic_number: int = 20260315,
        account_mode_guard: str | None = None,
        mt5_module: Any | None = None,
    ) -> None:
        self.terminal_path = str(terminal_path or "").strip()
        self.watch_symbols = [str(s).strip() for s in (watch_symbols or []) if str(s).strip()]
        self.magic_number = int(magic_number)
        self.account_mode_guard = str(account_mode_guard or "").strip().lower()
        self.server_time_offset_seconds = 0
        self._mt5: Any | None = mt5_module
        self._connected: bool = False

    # ------------------------------------------------------------------
    # Connection lifecycle
    # ------------------------------------------------------------------

    def connect(self) -> None:
        if self._mt5 is None:
            try:
                import MetaTrader5 as mt5  # type: ignore
            except ImportError as exc:
                raise MT5ConnectorError(
                    "MetaTrader5 package is not installed."
                ) from exc
            self._mt5 = mt5

        mt5 = self._mt5
        ok = mt5.initialize(path=self.terminal_path) if self.terminal_path else mt5.initialize()
        if not ok:
            raise MT5ConnectorError(f"MetaTrader5.initialize() failed: {mt5.last_error()}")

        probe_symbols = self.watch_symbols
        if not probe_symbols:
            account = mt5.account_info()
            symbol_hint = str(getattr(account, "currency", "") or "").strip()
            probe_symbols = [symbol_hint] if symbol_hint else []
        self.server_time_offset_seconds = self._estimate_server_time_offset(probe_symbols)
        self._connected = True

    def shutdown(self) -> None:
        mt5 = self._mt5
        self._connected = False
        if mt5 is None:
            return
        try:
            mt5.shutdown()
        except Exception:
            pass

    @property
    def is_connected(self) -> bool:
        return self._connected and self._mt5 is not None

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _require_mt5(self) -> Any:
        if self._mt5 is None or not self._connected:
            raise MT5ConnectorError("MT5 connector is not connected")
        return self._mt5

    def _tf_const(self, timeframe: str) -> Any:
        mt5 = self._require_mt5()
        tf_name = TIMEFRAME_MAP.get(str(timeframe).upper())
        if not tf_name or not hasattr(mt5, tf_name):
            raise MT5ConnectorError(f"Unsupported timeframe: {timeframe}")
        return getattr(mt5, tf_name)

    def _estimate_server_time_offset(self, symbols: list[str]) -> int:
        mt5 = self._require_mt5()
        now_epoch = int(time.time())
        offsets: list[int] = []
        for symbol in symbols:
            try:
                resolved = self.ensure_symbol(symbol)
            except MT5ConnectorError:
                continue
            tick = mt5.symbol_info_tick(resolved)
            if tick is None:
                continue
            tick_epoch = int(getattr(tick, "time", 0) or 0)
            if tick_epoch <= 0:
                continue
            offsets.append(tick_epoch - now_epoch)
        if not offsets:
            return 0
        return int(round(statistics.median(offsets) / 1800.0) * 1800)

    def _order_type_name(self, order_type: Any) -> str:
        mt5 = self._require_mt5()
        mapping = {
            getattr(mt5, "ORDER_TYPE_BUY", -1): "buy_market",
            getattr(mt5, "ORDER_TYPE_SELL", -1): "sell_market",
            getattr(mt5, "ORDER_TYPE_BUY_LIMIT", -1): "buy_limit",
            getattr(mt5, "ORDER_TYPE_SELL_LIMIT", -1): "sell_limit",
            getattr(mt5, "ORDER_TYPE_BUY_STOP", -1): "buy_stop",
            getattr(mt5, "ORDER_TYPE_SELL_STOP", -1): "sell_stop",
        }
        return mapping.get(order_type, "other")

    def _account_mode_name(self, trade_mode: Any) -> str:
        mt5 = self._require_mt5()
        if trade_mode == getattr(mt5, "ACCOUNT_TRADE_MODE_DEMO", object()):
            return "demo"
        if trade_mode == getattr(mt5, "ACCOUNT_TRADE_MODE_REAL", object()):
            return "real"
        if trade_mode == getattr(mt5, "ACCOUNT_TRADE_MODE_CONTEST", object()):
            return "contest"
        return "unknown"

    def _extract_linked_ids(self, comment: str) -> dict[str, str]:
        text = str(comment or "").strip()
        linked_trader = ""
        linked_execution = ""
        if "ti:" in text:
            linked_trader = text.split("ti:", 1)[1].split("|", 1)[0].strip()[:120]
        if "ex:" in text:
            linked_execution = text.split("ex:", 1)[1].split("|", 1)[0].strip()[:120]
        return {
            "linked_trader_intent_id": linked_trader,
            "linked_execution_id": linked_execution,
        }

    # ------------------------------------------------------------------
    # Symbol resolution (includes broker casing normalization)
    # ------------------------------------------------------------------

    def ensure_symbol(self, symbol: str) -> str:
        """Resolve and select a symbol, applying broker casing normalization.

        The 'UsDollar' casing fix is applied via normalize_symbol_for_broker()
        before any MT5 API call. Falls back to case-insensitive search if the
        broker-normalized name isn't found directly.
        """
        mt5 = self._require_mt5()
        requested = normalize_symbol_for_broker(str(symbol or "").strip())
        if not requested:
            raise MT5ConnectorError("empty symbol")

        info = mt5.symbol_info(requested)
        resolved_symbol = requested
        if info is None:
            candidates = mt5.symbols_get() or ()
            requested_upper = requested.upper()
            for item in candidates:
                candidate_name = str(getattr(item, "name", "") or "").strip()
                if candidate_name and candidate_name.upper() == requested_upper:
                    info = mt5.symbol_info(candidate_name)
                    resolved_symbol = candidate_name
                    break
        if info is None:
            raise MT5ConnectorError(f"symbol_info failed for {requested}: {mt5.last_error()}")
        if not bool(getattr(info, "visible", False)):
            if not mt5.symbol_select(resolved_symbol, True):
                raise MT5ConnectorError(f"symbol_select failed for {resolved_symbol}: {mt5.last_error()}")
        return resolved_symbol

    # ------------------------------------------------------------------
    # Data fetching
    # ------------------------------------------------------------------

    def fetch_snapshot(self, symbol: str, timeframe: str, bars: int = 200) -> dict[str, Any]:
        """Fetch OHLCV bars + current tick for a symbol/timeframe.

        Returns a snapshot dict with keys: symbol, timeframe, bid, ask,
        spread, ohlc (list of {timestamp, open, high, low, close, volume}).
        """
        mt5 = self._require_mt5()
        resolved_symbol = self.ensure_symbol(symbol)
        tf_const = self._tf_const(timeframe)

        tick = mt5.symbol_info_tick(resolved_symbol)
        if tick is None:
            raise MT5ConnectorError(f"symbol_info_tick failed for {resolved_symbol}: {mt5.last_error()}")

        rates = mt5.copy_rates_from_pos(resolved_symbol, tf_const, 0, int(bars))
        if rates is None:
            raise MT5ConnectorError(
                f"copy_rates_from_pos failed for {resolved_symbol}/{timeframe}: {mt5.last_error()}"
            )

        candles: list[dict[str, Any]] = []
        for row in rates:
            bar_epoch = int(row["time"] or 0)
            candles.append({
                "timestamp": _safe_iso_from_epoch(bar_epoch, offset_seconds=-self.server_time_offset_seconds),
                "open": float(row["open"]),
                "high": float(row["high"]),
                "low": float(row["low"]),
                "close": float(row["close"]),
                "volume": float(row["tick_volume"]),
            })

        bid = float(getattr(tick, "bid", 0.0) or 0.0)
        ask = float(getattr(tick, "ask", 0.0) or 0.0)
        spread = round(ask - bid, 10) if bid and ask else 0.0
        tick_epoch = int(getattr(tick, "time", 0) or 0)

        return {
            "symbol": resolved_symbol.upper(),
            "timeframe": str(timeframe).upper(),
            "bid": bid,
            "ask": ask,
            "spread": spread,
            "tick_time": _safe_iso_from_epoch(tick_epoch - self.server_time_offset_seconds),
            "ohlc": candles,
        }

    def fetch_tick(self, symbol: str) -> dict[str, Any]:
        """Fetch the current bid/ask/spread for a symbol."""
        mt5 = self._require_mt5()
        resolved_symbol = self.ensure_symbol(symbol)
        tick = mt5.symbol_info_tick(resolved_symbol)
        if tick is None:
            raise MT5ConnectorError(f"symbol_info_tick failed for {resolved_symbol}: {mt5.last_error()}")

        bid = float(getattr(tick, "bid", 0.0) or 0.0)
        ask = float(getattr(tick, "ask", 0.0) or 0.0)
        tick_epoch = int(getattr(tick, "time", 0) or 0)

        # Derive pip size from symbol digits
        info = mt5.symbol_info(resolved_symbol)
        digits = int(getattr(info, "digits", 5) or 5) if info else 5
        pip_size = 10 ** -(digits - 1) if digits > 1 else 10 ** -digits
        spread_pips = round((ask - bid) / pip_size, 1) if pip_size and bid and ask else 0.0

        return {
            "symbol": resolved_symbol.upper(),
            "bid": bid,
            "ask": ask,
            "spread_pips": spread_pips,
            "time": _safe_iso_from_epoch(tick_epoch - self.server_time_offset_seconds),
        }

    def fetch_account_runtime(self, symbols: list[str] | None = None) -> dict[str, Any]:
        """Fetch account state, open positions, pending orders.

        Returns a dict with keys: account_state, positions, orders, exposure_state.
        """
        mt5 = self._require_mt5()
        account = mt5.account_info()
        if account is None:
            raise MT5ConnectorError(f"account_info failed: {mt5.last_error()}")
        terminal = mt5.terminal_info()

        positions_raw = mt5.positions_get() or ()
        orders_raw = mt5.orders_get() or ()

        buy_position_type = getattr(mt5, "POSITION_TYPE_BUY", 0)

        positions: list[dict[str, Any]] = []
        for item in positions_raw:
            comment = str(getattr(item, "comment", "") or "")
            linked = self._extract_linked_ids(comment)
            side = "buy" if int(getattr(item, "type", 0) or 0) == int(buy_position_type) else "sell"
            positions.append({
                "position_id": int(getattr(item, "ticket", 0) or 0),
                "symbol": str(getattr(item, "symbol", "") or "").upper(),
                "side": side,
                "volume": float(getattr(item, "volume", 0.0) or 0.0),
                "price_open": float(getattr(item, "price_open", 0.0) or 0.0),
                "price_current": float(getattr(item, "price_current", 0.0) or 0.0),
                "stop_loss": float(getattr(item, "sl", 0.0) or 0.0) or None,
                "take_profit": float(getattr(item, "tp", 0.0) or 0.0) or None,
                "profit": float(getattr(item, "profit", 0.0) or 0.0),
                "magic": int(getattr(item, "magic", 0) or 0),
                "comment": comment[:160],
                **linked,
                "opened_at": _safe_iso_from_epoch(getattr(item, "time", 0)),
            })

        orders: list[dict[str, Any]] = []
        for item in orders_raw:
            comment = str(getattr(item, "comment", "") or "")
            linked = self._extract_linked_ids(comment)
            orders.append({
                "order_id": int(getattr(item, "ticket", 0) or 0),
                "symbol": str(getattr(item, "symbol", "") or "").upper(),
                "order_type": self._order_type_name(getattr(item, "type", None)),
                "volume_initial": float(getattr(item, "volume_initial", 0.0) or 0.0),
                "price_open": float(getattr(item, "price_open", 0.0) or 0.0) or None,
                "stop_loss": float(getattr(item, "sl", 0.0) or 0.0) or None,
                "take_profit": float(getattr(item, "tp", 0.0) or 0.0) or None,
                "comment": comment[:160],
                **linked,
            })

        balance = float(getattr(account, "balance", 0.0) or 0.0)
        equity = float(getattr(account, "equity", 0.0) or 0.0)
        total_margin = float(getattr(account, "margin", 0.0) or 0.0)
        drawdown_amount = max(0.0, balance - equity)
        drawdown_percent = round((drawdown_amount / balance) * 100.0, 4) if balance > 0 else 0.0

        gross_exposure = sum(abs(p["volume"]) for p in positions)
        floating_profit = sum(p["profit"] for p in positions)

        account_state = {
            "account_login": int(getattr(account, "login", 0) or 0),
            "broker_server": str(getattr(account, "server", "") or ""),
            "broker_company": str(getattr(terminal, "company", "") or "") if terminal else "",
            "account_mode": self._account_mode_name(getattr(account, "trade_mode", None)),
            "currency": str(getattr(account, "currency", "") or ""),
            "leverage": int(getattr(account, "leverage", 0) or 0),
            "balance": balance,
            "equity": equity,
            "margin": total_margin,
            "free_margin": float(getattr(account, "margin_free", 0.0) or 0.0),
            "margin_level": float(getattr(account, "margin_level", 0.0) or 0.0),
            "drawdown_amount": drawdown_amount,
            "drawdown_percent": drawdown_percent,
            "open_position_count": len(positions),
            "pending_order_count": len(orders),
        }

        exposure_state = {
            "gross_exposure": round(gross_exposure, 8),
            "floating_profit": round(floating_profit, 2),
            "open_position_count": len(positions),
        }

        return {
            "account_state": account_state,
            "positions": positions,
            "orders": orders,
            "exposure_state": exposure_state,
        }

    def broker_identity(self) -> dict[str, Any]:
        mt5 = self._require_mt5()
        account = mt5.account_info()
        terminal = mt5.terminal_info()
        return {
            "broker_server": str(getattr(account, "server", "") or "") if account else "",
            "broker_company": str(getattr(terminal, "company", "") or "") if terminal else "",
            "account_login": int(getattr(account, "login", 0) or 0) if account else 0,
        }

    # ------------------------------------------------------------------
    # Market session
    # ------------------------------------------------------------------

    def _compute_broker_gmt_offset(self, mt5: Any, symbol: str) -> int:
        """Derive broker server UTC offset (seconds) from D1 bar alignment.

        D1 bars open at broker midnight.  Their UTC-epoch open time modulo 86400
        tells us where broker midnight sits relative to UTC midnight:

            offset > 0  (broker ahead of UTC, e.g. UTC+2 → +7200)
            offset < 0  (broker behind UTC, e.g. UTC-5 → -18000)

        Result is rounded to the nearest whole hour to smooth over minor clock
        skew and handle DST correctly (next poll after a DST transition
        re-derives the offset automatically).

        Returns 0 on any failure so the caller can fail-open.
        """
        try:
            tf_d1 = getattr(mt5, "TIMEFRAME_D1", None)
            if tf_d1 is None:
                return 0
            rates = mt5.copy_rates_from_pos(symbol, tf_d1, 0, 5)
            if rates is None or len(rates) == 0:
                return 0
            # Use the most-recent bar (index 0 = current/latest D1 bar)
            ts = int(rates[0]["time"])
            secs_past_utc_midnight = ts % 86400
            if secs_past_utc_midnight <= 43200:
                # Broker midnight is AFTER UTC midnight (broker behind UTC, e.g. UTC-5)
                raw_offset = -secs_past_utc_midnight
            else:
                # Broker midnight is BEFORE UTC midnight (broker ahead of UTC, e.g. UTC+2)
                raw_offset = 86400 - secs_past_utc_midnight
            return int(round(raw_offset / 3600.0) * 3600)
        except Exception:
            return 0

    def fetch_market_session(self, symbol: str) -> dict[str, Any]:
        """Return whether a trade session is currently open for symbol.

        Uses SymbolInfoSessionTrade via the MT5 Python API.  Session times
        reported by MT5 are in broker server time; this method converts all
        output to UTC so callers never need to think about broker timezone.

        Returns
        -------
        dict with keys:
            is_open        bool   — True if within a trade session right now
            broker_tz_offset int  — broker server seconds ahead of UTC
            open_time      str   — UTC ISO-8601 of session start ("" if closed)
            close_time     str   — UTC ISO-8601 of session end  ("" if closed)
        """
        import datetime as _dt

        mt5 = self._require_mt5()
        sym = self.ensure_symbol(symbol)

        # 1. Derive broker UTC offset from D1 bar alignment
        broker_tz_offset = self._compute_broker_gmt_offset(mt5, sym)

        # 2. Current broker local time (as a UTC-equivalent epoch)
        now_utc = int(time.time())
        broker_epoch = now_utc + broker_tz_offset          # epoch adjusted for broker tz
        broker_secs = broker_epoch % 86400                 # seconds since broker midnight today
        broker_midnight_utc = now_utc - broker_secs        # UTC epoch of broker midnight today

        # 3. Day-of-week in MT5 encoding: Sunday=0, Monday=1, …, Saturday=6
        broker_dt = _dt.datetime.utcfromtimestamp(broker_epoch)
        mt5_dow = (broker_dt.weekday() + 1) % 7           # Python Mon=0→MT5 Mon=1, Sun=6→0

        # 4. Scan trade sessions for today (up to 10 per day)
        is_open = False
        session_from_s = 0
        session_to_s = 0

        for si in range(10):
            try:
                info = mt5.symbol_info_session_trade(sym, mt5_dow, si)
            except Exception:
                break
            if info is None:
                break
            # from_ / to_ are datetime objects (1970-01-01 HH:MM:SS) in broker local time
            from_dt = getattr(info, "from_", None)
            to_dt = getattr(info, "to_", None)
            if from_dt is None or to_dt is None:
                break
            f = from_dt.hour * 3600 + from_dt.minute * 60 + from_dt.second
            t = to_dt.hour * 3600 + to_dt.minute * 60 + to_dt.second
            if f == 0 and t == 0:
                break
            if f <= broker_secs < t:
                is_open = True
                session_from_s = f
                session_to_s = t
                break

        # 5. Session bounds → UTC ISO strings
        open_time = _safe_iso_from_epoch(broker_midnight_utc + session_from_s) if is_open else ""
        close_time = _safe_iso_from_epoch(broker_midnight_utc + session_to_s) if is_open else ""

        return {
            "is_open": is_open,
            "broker_tz_offset": broker_tz_offset,
            "open_time": open_time,
            "close_time": close_time,
        }

    # ------------------------------------------------------------------
    # Execution surface — order placement and position management
    # Migrated from heuristic-metatrader5-bridge/infra/mt5/connector.py
    # ------------------------------------------------------------------

    def _resolve_filling_mode(self, symbol: str, entry_type: str) -> int:
        """Return the broker-supported filling mode constant for a symbol."""
        mt5 = self._require_mt5()
        fok = getattr(mt5, "ORDER_FILLING_FOK")
        ioc = getattr(mt5, "ORDER_FILLING_IOC")
        ret = getattr(mt5, "ORDER_FILLING_RETURN")
        if entry_type != "market":
            return ret
        info = mt5.symbol_info(symbol)
        if info is None:
            return fok
        filling = int(getattr(info, "filling_mode", 0) or 0)
        if filling & 1:
            return fok
        if filling & 2:
            return ioc
        return fok

    def _ensure_trading_available(self) -> None:
        """Preflight: verify terminal and account allow trading before any write.

        Raises MT5ConnectorError with actionable text when trading cannot proceed.
        Enforces ACCOUNT_MODE guard (env var): if set to 'demo', blocks execution
        against a real account.
        """
        mt5 = self._require_mt5()
        account = mt5.account_info()
        if account is None:
            raise MT5ConnectorError(
                f"MT5 account/session unavailable — account_info() returned None: {mt5.last_error()}"
            )
        terminal = mt5.terminal_info()
        if terminal is None:
            raise MT5ConnectorError(
                f"MT5 session unavailable — terminal_info() returned None: {mt5.last_error()}"
            )
        if not bool(getattr(terminal, "trade_allowed", False)):
            raise MT5ConnectorError(
                "Terminal trading is disabled — trade_allowed=False. "
                "Enable algo trading in the MT5 terminal."
            )
        account_mode_guard = self.account_mode_guard or os.getenv("ACCOUNT_MODE", "demo").strip().lower()
        if account_mode_guard == "demo":
            actual_mode = self._account_mode_name(getattr(account, "trade_mode", None))
            if actual_mode != "demo":
                raise MT5ConnectorError(
                    f"ACCOUNT_MODE=demo but connected account is '{actual_mode}'. "
                    "Set ACCOUNT_MODE=live only when running a real account."
                )

    def send_execution_instruction(self, instruction: dict[str, Any]) -> dict[str, Any]:
        """Place a market, limit, or stop order via MT5 order_send.

        instruction keys:
            symbol, side ("buy"|"sell"), entry_type ("market"|"limit"|"stop"),
            volume, entry_price (0 = market), stop_loss, take_profit, comment,
            execution_constraints: {max_slippage_points}

        Returns:
            {ok, retcode, comment, order, deal, position, volume, price, request}
        """
        self._ensure_trading_available()
        mt5 = self._require_mt5()

        symbol = str(instruction.get("symbol", "")).upper()
        resolved_symbol = self.ensure_symbol(symbol)
        side = str(instruction.get("side", "")).lower()
        entry_type = str(instruction.get("entry_type", "market")).lower()

        tick = self.fetch_tick(resolved_symbol)
        constraints = instruction.get("execution_constraints") or {}
        deviation = int(constraints.get("max_slippage_points", 20) or 20)

        if side not in {"buy", "sell"} or entry_type not in {"market", "limit", "stop"}:
            raise MT5ConnectorError(f"Unsupported side/entry_type: '{side}'/'{entry_type}'")

        if side == "buy":
            deal_type = getattr(mt5, "ORDER_TYPE_BUY")
            pending_type = getattr(
                mt5, "ORDER_TYPE_BUY_LIMIT" if entry_type == "limit" else "ORDER_TYPE_BUY_STOP"
            )
            market_price = tick["ask"]
        else:
            deal_type = getattr(mt5, "ORDER_TYPE_SELL")
            pending_type = getattr(
                mt5, "ORDER_TYPE_SELL_LIMIT" if entry_type == "limit" else "ORDER_TYPE_SELL_STOP"
            )
            market_price = tick["bid"]

        entry_price = float(instruction.get("entry_price", 0.0) or 0.0)
        price = entry_price if entry_type != "market" and entry_price > 0 else market_price

        request: dict[str, Any] = {
            "action": getattr(mt5, "TRADE_ACTION_DEAL" if entry_type == "market" else "TRADE_ACTION_PENDING"),
            "symbol": resolved_symbol,
            "volume": float(instruction.get("volume", 0.0) or 0.0),
            "type": deal_type if entry_type == "market" else pending_type,
            "price": float(price),
            "deviation": deviation,
            "magic": self.magic_number,
            "comment": str(instruction.get("comment", ""))[:160],
            "type_time": getattr(mt5, "ORDER_TIME_GTC"),
            "type_filling": self._resolve_filling_mode(resolved_symbol, entry_type),
        }
        sl = float(instruction.get("stop_loss", 0.0) or 0.0)
        tp = float(instruction.get("take_profit", 0.0) or 0.0)
        if sl > 0:
            request["sl"] = sl
        if tp > 0:
            request["tp"] = tp

        result = mt5.order_send(request)
        if result is None:
            raise MT5ConnectorError(f"order_send returned None: {mt5.last_error()}")

        retcode = int(getattr(result, "retcode", 0) or 0)
        ok_codes = {
            getattr(mt5, "TRADE_RETCODE_DONE", -1),
            getattr(mt5, "TRADE_RETCODE_PLACED", -2),
            getattr(mt5, "TRADE_RETCODE_DONE_PARTIAL", -3),
        }
        return {
            "ok": retcode in ok_codes,
            "retcode": retcode,
            "comment": str(getattr(result, "comment", "") or ""),
            "order": int(getattr(result, "order", 0) or 0),
            "deal": int(getattr(result, "deal", 0) or 0),
            "position": int(getattr(result, "position", 0) or 0),
            "volume": float(getattr(result, "volume", request["volume"]) or request["volume"]),
            "price": float(getattr(result, "price", request["price"]) or request["price"]),
            "request": request,
        }

    def close_position(
        self,
        symbol: str,
        position_id: int,
        side: str,
        volume: float,
        max_slippage_points: int = 20,
    ) -> dict[str, Any]:
        """Close an open position by sending an opposite-direction market deal.

        Supports full and partial close. Empty comment used intentionally —
        brokers sometimes reject orders with non-empty comments on close.
        """
        self._ensure_trading_available()
        mt5 = self._require_mt5()
        resolved_symbol = self.ensure_symbol(symbol)
        tick = self.fetch_tick(resolved_symbol)
        normalized_side = str(side or "").strip().lower()

        if normalized_side == "buy":
            order_type = getattr(mt5, "ORDER_TYPE_SELL")
            price = tick["bid"]
        elif normalized_side == "sell":
            order_type = getattr(mt5, "ORDER_TYPE_BUY")
            price = tick["ask"]
        else:
            raise MT5ConnectorError(f"Unsupported close_position side: '{side}'")

        request: dict[str, Any] = {
            "action": getattr(mt5, "TRADE_ACTION_DEAL"),
            "symbol": resolved_symbol,
            "position": int(position_id),
            "volume": float(volume),
            "type": order_type,
            "price": float(price),
            "deviation": int(max_slippage_points),
            "magic": self.magic_number,
            "comment": "",
            "type_time": getattr(mt5, "ORDER_TIME_GTC"),
            "type_filling": self._resolve_filling_mode(resolved_symbol, "market"),
        }
        result = mt5.order_send(request)
        if result is None:
            raise MT5ConnectorError(f"order_send CLOSE returned None: {mt5.last_error()}")

        retcode = int(getattr(result, "retcode", 0) or 0)
        ok_codes = {
            getattr(mt5, "TRADE_RETCODE_DONE", -1),
            getattr(mt5, "TRADE_RETCODE_PLACED", -2),
            getattr(mt5, "TRADE_RETCODE_DONE_PARTIAL", -3),
        }
        return {
            "ok": retcode in ok_codes,
            "retcode": retcode,
            "comment": str(getattr(result, "comment", "") or ""),
            "order": int(getattr(result, "order", 0) or 0),
            "deal": int(getattr(result, "deal", 0) or 0),
            "position": int(getattr(result, "position", position_id) or position_id),
            "price": float(getattr(result, "price", request["price"]) or request["price"]),
            "request": request,
        }

    def modify_position_levels(
        self,
        symbol: str,
        position_id: int,
        stop_loss: float | None,
        take_profit: float | None,
    ) -> dict[str, Any]:
        """Modify SL/TP of an open position using TRADE_ACTION_SLTP."""
        self._ensure_trading_available()
        mt5 = self._require_mt5()
        resolved_symbol = self.ensure_symbol(symbol)
        request: dict[str, Any] = {
            "action": getattr(mt5, "TRADE_ACTION_SLTP"),
            "symbol": resolved_symbol.upper(),
            "position": int(position_id),
        }
        if isinstance(stop_loss, (int, float)) and float(stop_loss) > 0:
            request["sl"] = float(stop_loss)
        if isinstance(take_profit, (int, float)) and float(take_profit) > 0:
            request["tp"] = float(take_profit)
        result = mt5.order_send(request)
        if result is None:
            raise MT5ConnectorError(f"order_send SLTP returned None: {mt5.last_error()}")
        retcode = int(getattr(result, "retcode", 0) or 0)
        ok_codes = {
            getattr(mt5, "TRADE_RETCODE_DONE", -1),
            getattr(mt5, "TRADE_RETCODE_PLACED", -2),
            getattr(mt5, "TRADE_RETCODE_DONE_PARTIAL", -3),
        }
        return {
            "ok": retcode in ok_codes,
            "retcode": retcode,
            "comment": str(getattr(result, "comment", "") or ""),
            "order": int(getattr(result, "order", 0) or 0),
            "position": int(getattr(result, "position", position_id) or position_id),
            "request": request,
        }
