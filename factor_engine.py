"""
Factor Engine: load bucketed markets, fetch live prices, compute factor signals.

Each bucket becomes a "macro factor" with:
  - A composite signal (average daily change across constituent markets)
  - Individual market prices and changes
  - Directional summary (up/down/flat)
"""
from __future__ import annotations
import csv
import json
import time
from datetime import datetime, timedelta
from pathlib import Path

import httpx

from bracket_parser import (
    compute_expected_value_polymarket, compute_expected_value_kalshi,
    compute_expected_value_kalshi_point,
    is_bracket_market, detect_kalshi_cumulative, detect_kalshi_point_estimate,
)
from ev_timeseries import compute_ev_timeseries

CLASSIFIED_CSV = Path(__file__).parent / "all_markets_classified.csv"

GAMMA_EVENTS_URL = "https://gamma-api.polymarket.com/events"
KALSHI_EVENTS_URL = "https://api.elections.kalshi.com/trade-api/v2/events"


# ═══════════════════════════════════════════════════════════════════════════
# LOAD & FILTER MARKETS
# ═══════════════════════════════════════════════════════════════════════════

def load_bucketed_markets() -> dict[str, list[dict]]:
    """Load classified CSV and group active, non-skip markets by bucket.

    Returns: {bucket_name: [market_dicts]}
    """
    now = datetime.now()
    buckets: dict[str, list[dict]] = {}

    with open(CLASSIFIED_CSV, newline="") as f:
        for row in csv.DictReader(f):
            bucket = row.get("bucket", "skip")
            if bucket == "skip":
                continue

            # Filter expired markets
            end_date = row.get("end_date", "")
            if end_date:
                try:
                    dt = datetime.fromisoformat(
                        end_date.replace("Z", "+00:00")).replace(tzinfo=None)
                    if dt < now:
                        continue
                except (ValueError, TypeError):
                    pass

            if bucket not in buckets:
                buckets[bucket] = []
            buckets[bucket].append(row)

    return buckets


# ═══════════════════════════════════════════════════════════════════════════
# FETCH LIVE PRICES
# ═══════════════════════════════════════════════════════════════════════════

def _fetch_polymarket_event(slug: str) -> dict | None:
    """Fetch a single Polymarket event by slug, return price info."""
    try:
        resp = httpx.get(GAMMA_EVENTS_URL, params={
            "slug": slug, "limit": 1,
        }, timeout=15)
        resp.raise_for_status()
        events = resp.json()
        if not events:
            return None
        event = events[0] if isinstance(events, list) else events

        sub_markets = event.get("markets", [])
        if not sub_markets:
            return None

        # Use first sub-market's price
        m0 = sub_markets[0]
        outcome_prices = m0.get("outcomePrices", "")
        if isinstance(outcome_prices, str) and outcome_prices:
            try:
                prices = json.loads(outcome_prices)
                price = float(prices[0]) if prices else 0.0
            except (json.JSONDecodeError, IndexError):
                price = 0.0
        else:
            price = float(m0.get("lastTradePrice", 0) or 0)

        # Daily change — Polymarket provides this directly
        one_day_change = float(m0.get("oneDayPriceChange", 0) or 0)
        prev_price = price - one_day_change if one_day_change else 0.0

        result = {
            "price": price,
            "prev_price": prev_price,
            "one_day_change": one_day_change,
            "volume": float(event.get("volume", 0) or 0),
            "liquidity": float(event.get("liquidity", 0) or 0),
            "title": event.get("title", ""),
            "n_outcomes": len(sub_markets),
            "sub_markets": sub_markets,
        }

        # Compute expected value for bracket markets
        if len(sub_markets) >= 3:
            ev = compute_expected_value_polymarket(sub_markets)
            if ev:
                result["expected_value"] = ev["expected_value"]
                result["ev_unit"] = ev["unit"]
                result["is_bracket"] = True

        return result
    except Exception:
        return None


def _fetch_kalshi_event(event_ticker: str) -> dict | None:
    """Fetch a Kalshi event by direct endpoint /events/{ticker}."""
    try:
        url = f"{KALSHI_EVENTS_URL}/{event_ticker}"
        resp = httpx.get(url, params={
            "with_nested_markets": "true",
        }, timeout=15)
        resp.raise_for_status()
        data = resp.json()
        event = data.get("event", {})
        if not event:
            return None

        sub_markets = event.get("markets", [])
        if not sub_markets:
            return None

        # Aggregate across sub-markets: volume-weighted average price
        total_volume = 0
        weighted_price = 0
        weighted_prev = 0
        for m in sub_markets:
            vol = float(m.get("volume_fp", 0) or m.get("volume", 0) or 0)
            price = float(m.get("last_price_dollars", 0) or 0)
            prev = float(m.get("previous_price_dollars", 0) or 0)
            if price > 0 and vol > 0:
                weighted_price += price * vol
                weighted_prev += prev * vol
                total_volume += vol

        if total_volume == 0:
            # Fallback: just use first market
            m0 = sub_markets[0]
            price = float(m0.get("last_price_dollars", 0) or 0)
            prev_price = float(m0.get("previous_price_dollars", 0) or 0)
        else:
            price = weighted_price / total_volume
            prev_price = weighted_prev / total_volume

        result = {
            "price": price,
            "prev_price": prev_price,
            "one_day_change": price - prev_price if prev_price > 0 else None,
            "volume": total_volume,
            "liquidity": 0,
            "title": event.get("title", ""),
            "n_outcomes": len(sub_markets),
            "sub_markets": sub_markets,
        }

        # Compute expected value for bracket markets
        if len(sub_markets) >= 3:
            ev = None
            if detect_kalshi_cumulative(sub_markets):
                ev = compute_expected_value_kalshi(sub_markets)
            elif detect_kalshi_point_estimate(sub_markets):
                ev = compute_expected_value_kalshi_point(sub_markets)
            if ev:
                result["expected_value"] = ev["expected_value"]
                result["ev_unit"] = ev.get("unit", "")
                result["is_bracket"] = True

        return result
    except Exception:
        return None


def _compute_ev_with_daily_change(
    sub_markets: list[dict], exchange: str, market_type: str,
) -> dict | None:
    """Compute current and previous-day EV from sub-market oneDayPriceChange.

    For Polymarket: each sub-market has outcomePrices (current) and oneDayPriceChange.
      prev_price = current_price - oneDayPriceChange
    For Kalshi: each sub-market has last_price_dollars and previous_price_dollars.

    Computes EV at both points, returns change in EV.
    """
    from bracket_parser import _parse_polymarket_bracket, _parse_number

    current_brackets = []
    prev_brackets = []
    unit = ""

    if exchange == "polymarket":
        # Detect cumulative vs range
        prob_sum = 0.0
        for m in sub_markets:
            prices = m.get("outcomePrices", "")
            if isinstance(prices, str):
                try:
                    prices = json.loads(prices)
                except Exception:
                    prices = []
            if prices:
                prob_sum += float(prices[0])

        is_cumulative = prob_sum > 1.5

        for m in sub_markets:
            label = m.get("groupItemTitle", m.get("question", ""))
            prices = m.get("outcomePrices", "")
            if isinstance(prices, str):
                try:
                    prices = json.loads(prices)
                except Exception:
                    prices = []
            current_prob = float(prices[0]) if prices else 0.0
            day_change = float(m.get("oneDayPriceChange", 0) or 0)
            prev_prob = current_prob - day_change

            if "$" in label and not unit:
                unit = "$"
            elif "%" in label and not unit:
                unit = "%"

            if is_cumulative:
                val = _parse_number(label)
                if val is not None:
                    current_brackets.append((val, current_prob))
                    prev_brackets.append((val, prev_prob))
            else:
                low, high = _parse_polymarket_bracket(label)
                if low is None and high is None:
                    continue
                if low is not None and high is not None:
                    mid = (low + high) / 2
                elif low is not None:
                    mid = low + 0.25
                else:
                    mid = high - 0.25
                current_brackets.append((mid, current_prob))
                prev_brackets.append((mid, prev_prob))

        # Refine open-ended midpoints
        if not is_cumulative and len(current_brackets) >= 3:
            all_mids = [m for m, _ in current_brackets]
            if len(all_mids) >= 3:
                diffs = [all_mids[i+1] - all_mids[i]
                         for i in range(1, len(all_mids)-1)]
                if diffs:
                    typical = sum(diffs) / len(diffs)
                    # Fix endpoints if they look like defaults
                    low0, high0 = _parse_polymarket_bracket(
                        sub_markets[0].get("groupItemTitle", ""))
                    if low0 is None and high0 is not None:
                        current_brackets[0] = (high0 - typical/2, current_brackets[0][1])
                        prev_brackets[0] = (high0 - typical/2, prev_brackets[0][1])

    elif exchange == "kalshi":
        import re
        for m in sub_markets:
            subtitle = m.get("yes_sub_title", "")
            curr = float(m.get("last_price_dollars", 0) or 0)
            prev = float(m.get("previous_price_dollars", 0) or 0)

            if "%" in subtitle and not unit:
                unit = "%"
            elif "$" in subtitle and not unit:
                unit = "$"

            val = None
            if subtitle.lower().startswith("above"):
                match = re.search(r'[\d.]+', subtitle)
                if match:
                    val = float(match.group())
            elif subtitle.lower().startswith("exactly"):
                after = subtitle.lower().split("exactly", 1)[1].strip()
                val = _parse_number(after)

            if val is not None:
                current_brackets.append((val, curr))
                prev_brackets.append((val, prev))

    if len(current_brackets) < 2:
        return None

    # Compute EVs
    if market_type == "bracket_cumulative":
        sorted_curr = sorted(current_brackets, key=lambda x: x[0])
        sorted_prev = sorted(prev_brackets, key=lambda x: x[0])
        values = [v for v, _ in sorted_curr]
        steps = [values[i+1] - values[i] for i in range(len(values)-1)]
        step = sum(steps) / len(steps) if steps else 0.1
        lowest = values[0]

        curr_ev = lowest + sum(p * step for _, p in sorted_curr)
        prev_ev = lowest + sum(p * step for _, p in sorted_prev)
    else:
        # Range or point: E[X] = sum(prob * midpoint)
        curr_ev = sum(p * mid for mid, p in current_brackets)
        prev_ev = sum(p * mid for mid, p in prev_brackets)

    if abs(curr_ev) < 0.0001:
        return None

    change = curr_ev - prev_ev
    change_pct = (change / prev_ev * 100) if abs(prev_ev) > 0.001 else 0.0

    return {
        "current_ev": round(curr_ev, 4),
        "prev_ev": round(prev_ev, 4),
        "ev_change": round(change, 4),
        "ev_change_pct": round(change_pct, 2),
        "unit": unit,
    }


def fetch_prices_for_bucket(markets: list[dict]) -> list[dict]:
    """Fetch live prices for a list of markets. Returns enriched market dicts."""
    results = []
    for m in markets:
        exchange = m.get("exchange", "")
        slug = m.get("slug", "")
        title = m.get("title", "")
        market_type = m.get("market_type", "binary")

        if exchange == "polymarket":
            live = _fetch_polymarket_event(slug)
        elif exchange == "kalshi":
            live = _fetch_kalshi_event(slug)
        else:
            live = None

        if not live or live["price"] <= 0:
            time.sleep(0.1)
            continue

        # For bracket markets: compute current and previous EV from sub-market data
        if market_type != "binary" and live.get("is_bracket") and live.get("sub_markets"):
            ev_result = _compute_ev_with_daily_change(
                live["sub_markets"], exchange, market_type)
            if ev_result:
                results.append({
                    "title": title,
                    "exchange": exchange,
                    "slug": slug,
                    "price": ev_result["current_ev"],
                    "prev_price": ev_result["prev_ev"],
                    "daily_change": ev_result["ev_change"],
                    "daily_change_pct": ev_result["ev_change_pct"],
                    "volume": live["volume"],
                    "is_bracket": True,
                    "expected_value": ev_result["current_ev"],
                    "ev_unit": ev_result["unit"],
                })
                time.sleep(0.1)
                continue

        # Binary or bracket fallback: use raw price change
        if live.get("one_day_change") is not None and live["one_day_change"] != 0:
            daily_change = live["one_day_change"]
        elif live["prev_price"] > 0:
            daily_change = live["price"] - live["prev_price"]
        else:
            daily_change = 0.0

        daily_change_pct = (
            daily_change / (live["price"] - daily_change) * 100
            if abs(live["price"] - daily_change) > 0.001 else 0.0
        )

        entry = {
            "title": title,
            "exchange": exchange,
            "slug": slug,
            "price": round(live["price"], 4),
            "prev_price": round(live["prev_price"], 4),
            "daily_change": round(daily_change, 4),
            "daily_change_pct": round(daily_change_pct, 2),
            "volume": live["volume"],
            "is_bracket": live.get("is_bracket", False),
        }
        if live.get("is_bracket"):
            entry["expected_value"] = live["expected_value"]
            entry["ev_unit"] = live.get("ev_unit", "")

        results.append(entry)
        time.sleep(0.1)

    return results


# ═══════════════════════════════════════════════════════════════════════════
# COMPUTE FACTOR SIGNALS
# ═══════════════════════════════════════════════════════════════════════════

MAX_CHANGE_PCT = 100.0  # cap individual market % change to prevent outlier domination


def compute_factor_signal(priced_markets: list[dict]) -> dict:
    """Compute a composite factor signal from priced markets.

    Uses volume-weighted average of daily changes.
    Caps individual market % changes at +-100% to prevent penny-contract outliers.
    """
    if not priced_markets:
        return {
            "signal": 0.0,
            "direction": "flat",
            "n_up": 0,
            "n_down": 0,
            "n_flat": 0,
            "n_markets": 0,
            "avg_change_pct": 0.0,
            "total_volume": 0.0,
        }

    changes = [m["daily_change"] for m in priced_markets]

    n_up = sum(1 for c in changes if c > 0.001)
    n_down = sum(1 for c in changes if c < -0.001)
    n_flat = len(changes) - n_up - n_down

    total_volume = sum(m.get("volume", 0) for m in priced_markets)

    # Volume-weighted average of capped % changes
    weighted_sum = 0.0
    weight_total = 0.0
    for m in priced_markets:
        vol = max(m.get("volume", 0), 1)  # min weight of 1 so zero-vol markets still count
        pct = max(-MAX_CHANGE_PCT, min(MAX_CHANGE_PCT, m["daily_change_pct"]))
        weighted_sum += pct * vol
        weight_total += vol

    avg_change_pct = weighted_sum / weight_total if weight_total > 0 else 0.0
    avg_change = sum(changes) / len(changes)

    if n_up > n_down and avg_change_pct > 0:
        direction = "up"
    elif n_down > n_up and avg_change_pct < 0:
        direction = "down"
    else:
        direction = "flat"

    return {
        "signal": round(avg_change, 6),
        "direction": direction,
        "n_up": n_up,
        "n_down": n_down,
        "n_flat": n_flat,
        "n_markets": len(priced_markets),
        "avg_change_pct": round(avg_change_pct, 2),
        "total_volume": round(total_volume, 2),
    }


# ═══════════════════════════════════════════════════════════════════════════
# MAIN: FULL PIPELINE
# ═══════════════════════════════════════════════════════════════════════════

def build_dashboard_data(max_per_bucket: int = 30) -> dict:
    """Run the full pipeline: load -> fetch prices -> compute signals.

    Args:
        max_per_bucket: cap markets fetched per bucket (for speed).

    Returns: {
        "timestamp": ...,
        "factors": {
            "Fed Policy": {
                "signal": {...},
                "markets": [...]
            },
            ...
        }
    }
    """
    print("Loading bucketed markets...")
    buckets = load_bucketed_markets()
    print(f"  {len(buckets)} buckets, "
          f"{sum(len(v) for v in buckets.values())} total active markets")

    factors = {}
    for bucket_name, markets in sorted(buckets.items()):
        print(f"\n  [{bucket_name}] Fetching prices for "
              f"{min(len(markets), max_per_bucket)}/{len(markets)} markets...")

        # Sort by volume (descending) and take top N
        markets_sorted = sorted(
            markets,
            key=lambda m: float(m.get("volume", 0) or 0),
            reverse=True,
        )[:max_per_bucket]

        priced = fetch_prices_for_bucket(markets_sorted)
        signal = compute_factor_signal(priced)

        # Sort priced markets by absolute daily change for display
        priced.sort(key=lambda m: abs(m["daily_change"]), reverse=True)

        factors[bucket_name] = {
            "signal": signal,
            "markets": priced,
        }

        print(f"    -> {signal['direction'].upper()} | "
              f"{signal['n_up']}↑ {signal['n_down']}↓ {signal['n_flat']}— | "
              f"avg change: {signal['avg_change_pct']:+.2f}%")

    return {
        "timestamp": datetime.now().isoformat(),
        "factors": factors,
    }


if __name__ == "__main__":
    data = build_dashboard_data()

    out_path = Path(__file__).parent / "dashboard_data.json"
    with open(out_path, "w") as f:
        json.dump(data, f, indent=2, default=str)

    print(f"\nSaved to {out_path}")
