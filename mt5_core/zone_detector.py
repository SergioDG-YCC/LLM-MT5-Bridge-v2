"""
SMC zone detection — evidence-returning functions for MCP tools.

Migrated from heuristic-metatrader5-bridge/src/.../smc_desk/detection/:
  structure.py, order_blocks.py, fair_value_gaps.py, liquidity.py

Adapted:
  - All functions return structured dicts (never booleans).
  - Added freshness (0.0-1.0 recency) and mitigation_pct (0-100) to OB output.
  - Added filled_pct to FVG output.
  - Top-level public API: get_order_blocks(), get_fvg(), get_liquidity_levels().
  - Structure detection included as internal dependency (not exported separately).
"""
from __future__ import annotations

from typing import Any


# ===========================================================================
# STRUCTURE DETECTION (internal — required by detect_order_blocks)
# Migrated from smc_desk/detection/structure.py
# ===========================================================================

def _find_swing_points(candles: list[dict[str, Any]], window: int = 3) -> list[dict[str, Any]]:
    """Return swing highs and lows using a pivot window."""
    n = len(candles)
    swings: list[dict[str, Any]] = []
    for i in range(window, n - window):
        c = candles[i]
        h = float(c.get("high", 0.0) or 0.0)
        lo = float(c.get("low", 0.0) or 0.0)
        ts = str(c.get("timestamp", ""))

        is_sh = all(
            h >= float(candles[j].get("high", 0.0) or 0.0)
            for j in range(i - window, i + window + 1)
            if j != i
        )
        is_sl = all(
            lo <= float(candles[j].get("low", 0.0) or 0.0)
            for j in range(i - window, i + window + 1)
            if j != i
        )
        if is_sh:
            swings.append({"type": "swing_high", "price": h, "index": i, "timestamp": ts})
        if is_sl:
            swings.append({"type": "swing_low", "price": lo, "index": i, "timestamp": ts})

    seen_idx: set[tuple[str, int]] = set()
    deduped: list[dict[str, Any]] = []
    for s in sorted(swings, key=lambda x: x["index"]):
        key = (s["type"], s["index"])
        if key not in seen_idx:
            seen_idx.add(key)
            deduped.append(s)
    return deduped


def _label_swing_sequence(swings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Label each swing as HH/LH (highs) or HL/LL (lows)."""
    labeled: list[dict[str, Any]] = []
    last_high: float | None = None
    last_low: float | None = None
    for s in swings:
        entry = dict(s)
        if s["type"] == "swing_high":
            if last_high is None:
                entry["label"] = "HH"
            elif s["price"] > last_high:
                entry["label"] = "HH"
            else:
                entry["label"] = "LH"
            last_high = s["price"]
        else:
            if last_low is None:
                entry["label"] = "HL"
            elif s["price"] < last_low:
                entry["label"] = "LL"
            else:
                entry["label"] = "HL"
            last_low = s["price"]
        labeled.append(entry)
    return labeled


def _find_bos_choch(
    candles: list[dict[str, Any]],
    labeled: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Detect most recent BOS and CHoCH events."""
    if not labeled or not candles:
        return None, None

    highs = [s for s in labeled if s["type"] == "swing_high"]
    lows = [s for s in labeled if s["type"] == "swing_low"]
    last_bos: dict[str, Any] | None = None
    last_choch: dict[str, Any] | None = None

    if highs:
        last_sh = highs[-1]
        for i in range(last_sh["index"] + 1, len(candles)):
            c = candles[i]
            if float(c.get("close", 0.0) or 0.0) > last_sh["price"]:
                last_bos = {
                    "direction": "bullish",
                    "price": last_sh["price"],
                    "index": i,
                    "timestamp": str(c.get("timestamp", "")),
                    "label": last_sh.get("label", ""),
                }
                break

    if lows:
        last_sl = lows[-1]
        for i in range(last_sl["index"] + 1, len(candles)):
            c = candles[i]
            if float(c.get("close", 0.0) or 0.0) < last_sl["price"]:
                candidate = {
                    "direction": "bearish",
                    "price": last_sl["price"],
                    "index": i,
                    "timestamp": str(c.get("timestamp", "")),
                    "label": last_sl.get("label", ""),
                }
                if last_bos is None or candidate["index"] > last_bos["index"]:
                    last_bos = candidate
                break

    recent = labeled[-20:] if len(labeled) >= 20 else labeled
    recent_highs = [s for s in recent if s["type"] == "swing_high"]
    recent_lows = [s for s in recent if s["type"] == "swing_low"]

    bullish_structure = (
        any(s["label"] == "HH" for s in recent_highs)
        and any(s["label"] == "HL" for s in recent_lows)
    )
    bearish_structure = (
        any(s["label"] == "LH" for s in recent_highs)
        and any(s["label"] == "LL" for s in recent_lows)
    )

    if bullish_structure and lows:
        last_hl = next((s for s in reversed(recent_lows) if s["label"] == "HL"), None)
        if last_hl:
            for i in range(last_hl["index"] + 1, len(candles)):
                c = candles[i]
                if float(c.get("close", 0.0) or 0.0) < last_hl["price"]:
                    last_choch = {
                        "direction": "bearish",
                        "price": last_hl["price"],
                        "index": i,
                        "timestamp": str(c.get("timestamp", "")),
                        "confirmed": False,
                    }
                    break

    if bearish_structure and highs:
        last_lh = next((s for s in reversed(recent_highs) if s["label"] == "LH"), None)
        if last_lh:
            for i in range(last_lh["index"] + 1, len(candles)):
                c = candles[i]
                if float(c.get("close", 0.0) or 0.0) > last_lh["price"]:
                    candidate_choch: dict[str, Any] = {
                        "direction": "bullish",
                        "price": last_lh["price"],
                        "index": i,
                        "timestamp": str(c.get("timestamp", "")),
                        "confirmed": False,
                    }
                    if last_choch is None or candidate_choch["index"] > last_choch["index"]:
                        last_choch = candidate_choch
                    break

    # CHoCH confirmation check
    if last_choch is not None:
        choch_dir = str(last_choch.get("direction", ""))
        choch_idx = int(last_choch.get("index", 0))
        post_choch_swings = [s for s in labeled if s["index"] > choch_idx]
        if choch_dir == "bearish":
            for sw in post_choch_swings:
                if sw["type"] != "swing_low":
                    continue
                for k in range(sw["index"] + 1, len(candles)):
                    if float(candles[k].get("close", 0.0) or 0.0) < sw["price"]:
                        last_choch["confirmed"] = True
                        break
                if last_choch.get("confirmed"):
                    break
        elif choch_dir == "bullish":
            for sw in post_choch_swings:
                if sw["type"] != "swing_high":
                    continue
                for k in range(sw["index"] + 1, len(candles)):
                    if float(candles[k].get("close", 0.0) or 0.0) > sw["price"]:
                        last_choch["confirmed"] = True
                        break
                if last_choch.get("confirmed"):
                    break

    return last_bos, last_choch


def _detect_market_structure(candles: list[dict[str, Any]], window: int = 3) -> dict[str, Any]:
    """Detect market structure: swings, BOS, CHoCH, trend."""
    if len(candles) < window * 2 + 1:
        return {
            "trend": "ranging",
            "swings": [],
            "swing_labels": [],
            "last_bos": None,
            "last_choch": None,
        }
    swings = _find_swing_points(candles, window=window)
    labeled = _label_swing_sequence(swings)
    last_bos, last_choch = _find_bos_choch(candles, labeled)

    recent = labeled[-20:] if len(labeled) >= 20 else labeled
    hh = sum(1 for s in recent if s.get("label") == "HH")
    hl = sum(1 for s in recent if s.get("label") == "HL")
    lh = sum(1 for s in recent if s.get("label") == "LH")
    ll = sum(1 for s in recent if s.get("label") == "LL")
    bull_score = hh + hl
    bear_score = lh + ll
    if bull_score > bear_score + 1:
        trend = "bullish"
    elif bear_score > bull_score + 1:
        trend = "bearish"
    else:
        trend = "ranging"

    return {
        "trend": trend,
        "swings": swings,
        "swing_labels": labeled,
        "last_bos": last_bos,
        "last_choch": last_choch,
    }


# ===========================================================================
# ORDER BLOCK DETECTION
# Migrated from smc_desk/detection/order_blocks.py
# Adapted: added freshness + mitigation_pct fields.
# ===========================================================================

def _candle_direction(c: dict[str, Any]) -> str:
    o = float(c.get("open", 0.0) or 0.0)
    cl = float(c.get("close", 0.0) or 0.0)
    if cl > o:
        return "bullish"
    if cl < o:
        return "bearish"
    return "neutral"


def _is_impulse(candles: list[dict[str, Any]], start: int, direction: str, min_candles: int) -> bool:
    count = 0
    for j in range(start, min(start + min_candles + 2, len(candles))):
        if _candle_direction(candles[j]) == direction:
            count += 1
        else:
            break
    return count >= min_candles


def _check_mitigation_depth(
    candles: list[dict[str, Any]],
    from_index: int,
    zone_high: float,
    zone_low: float,
) -> float:
    """Return mitigation_pct (0-100): how deeply price has penetrated the zone body.

    0  = never touched
    50 = price closed at zone midpoint
    100 = price closed through the entire zone (fully mitigated)
    """
    zone_size = zone_high - zone_low
    if zone_size <= 0:
        return 0.0
    max_penetration = 0.0
    for k in range(from_index, len(candles)):
        c_close = float(candles[k].get("close", 0.0) or 0.0)
        # For bullish zones: penetration is price closing inside from above
        # For either zone type: measure how far close is into the zone from the entry side
        if zone_low <= c_close <= zone_high:
            penetration = (c_close - zone_low) / zone_size * 100
            max_penetration = max(max_penetration, penetration)
        elif c_close < zone_low:
            # Price closed below zone = fully through
            max_penetration = 100.0
            break
    return round(max_penetration, 1)


def _detect_order_blocks(
    candles: list[dict[str, Any]],
    structure: dict[str, Any],
    min_impulse_candles: int = 3,
    max_zones: int = 10,
) -> list[dict[str, Any]]:
    """Detect Order Blocks validated against BOS/CHoCH structure."""
    if len(candles) < min_impulse_candles + 2:
        return []

    total_candles = len(candles)
    zones: list[dict[str, Any]] = []

    choch = structure.get("last_choch")
    choch_idx = int(choch.get("index", -1)) if isinstance(choch, dict) else -1
    choch_dir = str(choch.get("direction", "")) if isinstance(choch, dict) else ""

    # --- Bullish OBs ---
    for i in range(1, len(candles) - min_impulse_candles):
        if _candle_direction(candles[i]) != "bearish":
            continue
        if not _is_impulse(candles, i + 1, "bullish", min_impulse_candles):
            continue
        impulse_start = i + 1
        impulse_high = max(
            float(candles[j].get("high", 0.0) or 0.0)
            for j in range(impulse_start, min(impulse_start + min_impulse_candles + 2, len(candles)))
        )
        earlier_swings = structure.get("swings", [])
        bos_confirmed = any(
            s["type"] == "swing_high" and s["index"] < i and impulse_high > s["price"]
            for s in earlier_swings
        )
        choch_confirmed = (
            choch_dir == "bullish"
            and choch_idx >= impulse_start
            and choch_idx <= impulse_start + min_impulse_candles + 4
        )
        if not (bos_confirmed or choch_confirmed):
            continue

        c = candles[i]
        o = float(c.get("open", 0.0) or 0.0)
        cl = float(c.get("close", 0.0) or 0.0)
        ob_high = max(o, cl)
        ob_low = min(o, cl)
        mitigation_pct = _check_mitigation_depth(
            candles, impulse_start + min_impulse_candles, ob_high, ob_low
        )
        freshness = round(1.0 - (i / total_candles), 3)

        zones.append({
            "zone_type": "ob_bullish",
            "price_high": ob_high,
            "price_low": ob_low,
            "wick_high": float(c.get("high", ob_high) or ob_high),
            "wick_low": float(c.get("low", ob_low) or ob_low),
            "origin_candle_time": str(c.get("timestamp", "")),
            "origin_index": i,
            "freshness": freshness,
            "mitigation_pct": mitigation_pct,
            "mitigated": mitigation_pct >= 50.0,
            "structure_break": "choch" if (choch_confirmed and not bos_confirmed) else "bos",
        })

    # --- Bearish OBs ---
    for i in range(1, len(candles) - min_impulse_candles):
        if _candle_direction(candles[i]) != "bullish":
            continue
        if not _is_impulse(candles, i + 1, "bearish", min_impulse_candles):
            continue
        impulse_start = i + 1
        impulse_low = min(
            float(candles[j].get("low", 0.0) or 0.0)
            for j in range(impulse_start, min(impulse_start + min_impulse_candles + 2, len(candles)))
        )
        earlier_swings = structure.get("swings", [])
        bos_confirmed = any(
            s["type"] == "swing_low" and s["index"] < i and impulse_low < s["price"]
            for s in earlier_swings
        )
        choch_confirmed = (
            choch_dir == "bearish"
            and choch_idx >= impulse_start
            and choch_idx <= impulse_start + min_impulse_candles + 4
        )
        if not (bos_confirmed or choch_confirmed):
            continue

        c = candles[i]
        o = float(c.get("open", 0.0) or 0.0)
        cl = float(c.get("close", 0.0) or 0.0)
        ob_high = max(o, cl)
        ob_low = min(o, cl)
        mitigation_pct = _check_mitigation_depth(
            candles, impulse_start + min_impulse_candles, ob_high, ob_low
        )
        freshness = round(1.0 - (i / total_candles), 3)

        zones.append({
            "zone_type": "ob_bearish",
            "price_high": ob_high,
            "price_low": ob_low,
            "wick_high": float(c.get("high", ob_high) or ob_high),
            "wick_low": float(c.get("low", ob_low) or ob_low),
            "origin_candle_time": str(c.get("timestamp", "")),
            "origin_index": i,
            "freshness": freshness,
            "mitigation_pct": mitigation_pct,
            "mitigated": mitigation_pct >= 50.0,
            "structure_break": "choch" if (choch_confirmed and not bos_confirmed) else "bos",
        })

    zones.sort(key=lambda z: z["origin_index"], reverse=True)
    return zones[:max_zones]


# ===========================================================================
# FAIR VALUE GAP DETECTION
# Migrated from smc_desk/detection/fair_value_gaps.py
# Adapted: added filled_pct field.
# ===========================================================================

def _check_fvg_filled_pct(
    candles: list[dict[str, Any]],
    from_index: int,
    fvg_high: float,
    fvg_low: float,
) -> float:
    """Estimate how much of the FVG has been filled (0-100%)."""
    gap_size = fvg_high - fvg_low
    if gap_size <= 0:
        return 0.0
    max_fill = 0.0
    for k in range(from_index, len(candles)):
        c_close = float(candles[k].get("close", 0.0) or 0.0)
        if fvg_low <= c_close <= fvg_high:
            fill_pct = (c_close - fvg_low) / gap_size * 100
            max_fill = max(max_fill, fill_pct)
        elif c_close < fvg_low:
            # Price closed through the gap entirely
            max_fill = 100.0
            break
    return round(max_fill, 1)


def _detect_fair_value_gaps(
    candles: list[dict[str, Any]],
    min_gap_ratio: float = 0.1,
    max_zones: int = 20,
) -> list[dict[str, Any]]:
    """Detect Fair Value Gaps (3-candle imbalance pattern)."""
    if len(candles) < 3:
        return []

    bodies = [
        abs(float(c.get("close", 0.0) or 0.0) - float(c.get("open", 0.0) or 0.0))
        for c in candles
        if isinstance(c.get("close"), (int, float)) and isinstance(c.get("open"), (int, float))
    ]
    avg_body = sum(bodies) / len(bodies) if bodies else 0.0
    min_gap = avg_body * min_gap_ratio

    zones: list[dict[str, Any]] = []
    for i in range(2, len(candles)):
        c0 = candles[i - 2]
        c1 = candles[i - 1]
        c2 = candles[i]

        h0 = float(c0.get("high", 0.0) or 0.0)
        h2 = float(c2.get("high", 0.0) or 0.0)
        l0 = float(c0.get("low", 0.0) or 0.0)
        l2 = float(c2.get("low", 0.0) or 0.0)

        gap_bullish = l2 - h0
        if gap_bullish > min_gap:
            fvg_high = l2
            fvg_low = h0
            filled_pct = _check_fvg_filled_pct(candles, i + 1, fvg_high, fvg_low)
            zones.append({
                "zone_type": "fvg_bullish",
                "price_high": fvg_high,
                "price_low": fvg_low,
                "origin_candle_time": str(c1.get("timestamp", "")),
                "origin_index": i - 1,
                "gap_size": round(gap_bullish, 8),
                "filled_pct": filled_pct,
                "mitigated": filled_pct >= 50.0,
            })

        gap_bearish = l0 - h2
        if gap_bearish > min_gap:
            fvg_high = l0
            fvg_low = h2
            filled_pct = _check_fvg_filled_pct(candles, i + 1, fvg_high, fvg_low)
            zones.append({
                "zone_type": "fvg_bearish",
                "price_high": fvg_high,
                "price_low": fvg_low,
                "origin_candle_time": str(c1.get("timestamp", "")),
                "origin_index": i - 1,
                "gap_size": round(gap_bearish, 8),
                "filled_pct": filled_pct,
                "mitigated": filled_pct >= 50.0,
            })

    zones.sort(key=lambda z: z["origin_index"], reverse=True)
    return zones[:max_zones]


# ===========================================================================
# LIQUIDITY POOL DETECTION
# Migrated from smc_desk/detection/liquidity.py
# ===========================================================================

def _equal_levels(prices: list[float], tolerance_pct: float = 0.05) -> list[list[float]]:
    """Group prices within tolerance_pct of each other into clusters."""
    if not prices:
        return []
    sorted_prices = sorted(prices)
    clusters: list[list[float]] = []
    current_cluster = [sorted_prices[0]]
    for price in sorted_prices[1:]:
        ref = current_cluster[0]
        if ref > 0 and abs(price - ref) / ref * 100 <= tolerance_pct:
            current_cluster.append(price)
        else:
            clusters.append(current_cluster)
            current_cluster = [price]
    clusters.append(current_cluster)
    return [c for c in clusters if len(c) >= 2]


def _detect_liquidity_pools(
    candles: list[dict[str, Any]],
    structure: dict[str, Any] | None = None,
    tolerance_pct: float = 0.05,
    max_zones: int = 20,
) -> list[dict[str, Any]]:
    """Detect buy-side (BSL) and sell-side (SSL) liquidity pools."""
    zones: list[dict[str, Any]] = []

    highs = [
        (i, float(c.get("high", 0.0) or 0.0), str(c.get("timestamp", "")))
        for i, c in enumerate(candles)
        if isinstance(c.get("high"), (int, float))
    ]
    lows = [
        (i, float(c.get("low", 0.0) or 0.0), str(c.get("timestamp", "")))
        for i, c in enumerate(candles)
        if isinstance(c.get("low"), (int, float))
    ]

    high_prices = [h[1] for h in highs]
    low_prices = [lo[1] for lo in lows]

    for cluster in _equal_levels(high_prices, tolerance_pct):
        level = max(cluster)
        margin = level * tolerance_pct / 100
        matching = [(i, p, ts) for i, p, ts in highs if abs(p - level) <= margin]
        if not matching:
            continue
        first_idx = min(m[0] for m in matching)
        last_ts = max((m[2] for m in matching), default="")
        zones.append({
            "zone_type": "equal_highs",
            "price_high": level + margin,
            "price_low": level - margin,
            "origin_candle_time": last_ts,
            "origin_index": first_idx,
            "cluster_count": len(matching),
        })

    for cluster in _equal_levels(low_prices, tolerance_pct):
        level = min(cluster)
        margin = level * tolerance_pct / 100
        matching = [(i, p, ts) for i, p, ts in lows if abs(p - level) <= margin]
        if not matching:
            continue
        first_idx = min(m[0] for m in matching)
        last_ts = max((m[2] for m in matching), default="")
        zones.append({
            "zone_type": "equal_lows",
            "price_high": level + margin,
            "price_low": level - margin,
            "origin_candle_time": last_ts,
            "origin_index": first_idx,
            "cluster_count": len(matching),
        })

    if isinstance(structure, dict):
        for s in structure.get("swing_labels", []):
            price = float(s.get("price", 0.0) or 0.0)
            if price <= 0:
                continue
            margin = price * tolerance_pct / 100
            if s["type"] == "swing_high":
                zones.append({
                    "zone_type": "liquidity_bsl",
                    "price_high": price + margin,
                    "price_low": price - margin,
                    "origin_candle_time": str(s.get("timestamp", "")),
                    "origin_index": int(s.get("index", 0)),
                    "cluster_count": 1,
                    "swing_label": s.get("label", ""),
                })
            else:
                zones.append({
                    "zone_type": "liquidity_ssl",
                    "price_high": price + margin,
                    "price_low": price - margin,
                    "origin_candle_time": str(s.get("timestamp", "")),
                    "origin_index": int(s.get("index", 0)),
                    "cluster_count": 1,
                    "swing_label": s.get("label", ""),
                })

    zones.sort(key=lambda z: z["origin_index"], reverse=True)
    return zones[:max_zones]


# ===========================================================================
# PUBLIC API — called by MCP tools
# ===========================================================================

def get_order_blocks(candles: list[dict[str, Any]], max_zones: int = 10) -> list[dict[str, Any]]:
    """Return Order Block zones from OHLC candles.

    Runs market structure detection internally to validate OBs against BOS/CHoCH.

    Each zone includes:
        zone_type (ob_bullish|ob_bearish), price_high, price_low, wick_high, wick_low,
        origin_candle_time, freshness (0-1), mitigation_pct (0-100), mitigated, structure_break
    """
    structure = _detect_market_structure(candles)
    return _detect_order_blocks(candles, structure, max_zones=max_zones)


def get_fvg(candles: list[dict[str, Any]], max_zones: int = 20) -> list[dict[str, Any]]:
    """Return Fair Value Gap zones from OHLC candles.

    Each zone includes:
        zone_type (fvg_bullish|fvg_bearish), price_high, price_low,
        origin_candle_time, gap_size, filled_pct (0-100), mitigated
    """
    return _detect_fair_value_gaps(candles, max_zones=max_zones)


def get_liquidity_levels(candles: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Return liquidity levels split into buy-side and sell-side.

    Returns:
        {
            "buy_side":  [...],  # equal_highs + liquidity_bsl zones
            "sell_side": [...],  # equal_lows  + liquidity_ssl zones
        }
    """
    structure = _detect_market_structure(candles)
    zones = _detect_liquidity_pools(candles, structure=structure)

    buy_side = [z for z in zones if z["zone_type"] in ("equal_highs", "liquidity_bsl")]
    sell_side = [z for z in zones if z["zone_type"] in ("equal_lows", "liquidity_ssl")]

    return {"buy_side": buy_side, "sell_side": sell_side}
