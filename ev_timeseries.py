"""
Compute daily expected value time series for bracket markets.

For each bracket market:
  1. Fetch daily price history for every sub-market (bracket)
  2. At each day, compute E[value] = sum(prob_i * midpoint_i)
  3. Return a time series of implied expected values
"""
from __future__ import annotations
import json
import re
import time
from datetime import datetime, timedelta

import httpx
import pandas as pd

from bracket_parser import (
    _parse_polymarket_bracket, _parse_number,
)

GAMMA_EVENTS_URL = "https://gamma-api.polymarket.com/events"
POLYMARKET_HISTORY_URL = "https://clob.polymarket.com/prices-history"
KALSHI_EVENTS_URL = "https://api.elections.kalshi.com/trade-api/v2/events"
KALSHI_MARKETS_URL = "https://api.elections.kalshi.com/trade-api/v2/markets"


# ═══════════════════════════════════════════════════════════════════════════
# POLYMARKET
# ═══════════════════════════════════════════════════════════════════════════

def _fetch_polymarket_sub_histories(
    slug: str, days: int = 90,
) -> list[dict] | None:
    """Fetch event metadata + daily price history for each sub-market.

    Returns list of:
      {"label": "3.00-3.49%", "low": 3.0, "high": 3.49, "midpoint": 3.25,
       "history": pd.Series (daily probs)}
    """
    # Get event metadata with sub-market details
    try:
        resp = httpx.get(GAMMA_EVENTS_URL, params={
            "slug": slug, "limit": 1,
        }, timeout=15)
        resp.raise_for_status()
        events = resp.json()
    except Exception:
        return None

    if not events:
        return None

    event = events[0] if isinstance(events, list) else events
    sub_markets = event.get("markets", [])
    if len(sub_markets) < 3:
        return None

    # Parse bracket structure and detect type
    # Check if cumulative (probs sum >> 1)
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

    brackets = []
    for m in sub_markets:
        label = m.get("groupItemTitle", m.get("question", ""))
        clob_tokens = m.get("clobTokenIds", "")
        if isinstance(clob_tokens, str):
            try:
                clob_tokens = json.loads(clob_tokens)
            except Exception:
                clob_tokens = []

        if not clob_tokens:
            continue

        token_id = clob_tokens[0]

        if is_cumulative:
            # Single threshold: parse value from label
            val = _parse_number(label)
            if val is None:
                continue
            brackets.append({
                "label": label, "token_id": token_id,
                "value": val, "type": "cumulative",
            })
        else:
            # Range bracket: parse low/high
            low, high = _parse_polymarket_bracket(label)
            if low is None and high is None:
                continue
            if low is not None and high is not None:
                midpoint = (low + high) / 2
            elif low is not None:
                midpoint = low + 0.25
            else:
                midpoint = high - 0.25
            brackets.append({
                "label": label, "token_id": token_id,
                "low": low, "high": high, "midpoint": midpoint,
                "type": "range",
            })

    if not brackets:
        return None

    # Refine open-ended bracket midpoints for range type
    if brackets[0]["type"] == "range":
        widths = [b["high"] - b["low"] for b in brackets
                  if b.get("low") is not None and b.get("high") is not None]
        if widths:
            typical = sum(widths) / len(widths)
            for b in brackets:
                if b.get("low") is None and b.get("high") is not None:
                    b["midpoint"] = b["high"] - typical / 2
                elif b.get("low") is not None and b.get("high") is None:
                    b["midpoint"] = b["low"] + typical / 2

    # Detect unit
    unit = ""
    sample_label = brackets[0]["label"]
    if "$" in sample_label:
        unit = "$"
    elif "%" in sample_label:
        unit = "%"

    # Fetch price history for each sub-market
    end_ts = int(time.time())
    start_ts = end_ts - (days * 86400)

    for b in brackets:
        try:
            resp = httpx.get(POLYMARKET_HISTORY_URL, params={
                "market": b["token_id"],
                "startTs": start_ts,
                "endTs": end_ts,
                "fidelity": 86400,
            }, timeout=15)
            resp.raise_for_status()
            data = resp.json()
            history = data if isinstance(data, list) else data.get("history", [])

            dates = [datetime.utcfromtimestamp(int(pt["t"])) for pt in history]
            prices = [float(pt["p"]) for pt in history]
            b["history"] = pd.Series(prices, index=pd.DatetimeIndex(dates))
        except Exception:
            b["history"] = pd.Series(dtype=float)

        time.sleep(0.15)

    return brackets, unit


def compute_ev_timeseries_polymarket(
    slug: str, days: int = 90,
) -> dict | None:
    """Compute daily expected value time series for a Polymarket bracket market.

    Returns: {
        "title": str,
        "unit": str,
        "ev_series": pd.Series (daily expected values),
        "current_ev": float,
        "prev_ev": float,
        "ev_change": float,
        "ev_change_pct": float,
    }
    """
    result = _fetch_polymarket_sub_histories(slug, days)
    if result is None:
        return None

    brackets, unit = result

    # Build aligned DataFrame of all bracket histories
    hist_dict = {}
    for i, b in enumerate(brackets):
        if len(b["history"]) > 0:
            hist_dict[i] = b["history"]

    if not hist_dict:
        return None

    df = pd.DataFrame(hist_dict).sort_index()
    df = df.resample("D").last().ffill(limit=3)

    # Compute EV at each day
    if brackets[0]["type"] == "cumulative":
        # Sort by value
        sorted_indices = sorted(hist_dict.keys(),
                                key=lambda i: brackets[i]["value"])
        values = [brackets[i]["value"] for i in sorted_indices]
        cols = [i for i in sorted_indices]

        if len(values) < 2:
            return None

        steps = [values[i+1] - values[i] for i in range(len(values)-1)]
        step_size = sum(steps) / len(steps)
        lowest = values[0]

        ev_values = []
        for _, row in df.iterrows():
            probs = [row.get(c, 0) or 0 for c in cols]
            ev = lowest + sum(p * step_size for p in probs)
            ev_values.append(ev)
    else:
        # Range brackets: E[X] = sum(prob * midpoint)
        ev_values = []
        for _, row in df.iterrows():
            ev = 0.0
            for i, b in enumerate(brackets):
                prob = row.get(i, 0) or 0
                ev += prob * b["midpoint"]
            ev_values.append(ev)

    ev_series = pd.Series(ev_values, index=df.index, name="expected_value")
    ev_series = ev_series.dropna()

    if len(ev_series) < 2:
        return None

    current = ev_series.iloc[-1]
    prev = ev_series.iloc[-2]
    change = current - prev
    change_pct = (change / prev * 100) if abs(prev) > 0.001 else 0.0

    # Get title
    try:
        resp = httpx.get(GAMMA_EVENTS_URL, params={"slug": slug, "limit": 1}, timeout=10)
        title = resp.json()[0].get("title", slug)
    except Exception:
        title = slug

    return {
        "title": title,
        "unit": unit,
        "ev_series": ev_series,
        "current_ev": round(current, 4),
        "prev_ev": round(prev, 4),
        "ev_change": round(change, 4),
        "ev_change_pct": round(change_pct, 2),
    }


# ═══════════════════════════════════════════════════════════════════════════
# KALSHI
# ═══════════════════════════════════════════════════════════════════════════

def compute_ev_timeseries_kalshi(
    event_ticker: str, market_type: str = "bracket_point", days: int = 90,
) -> dict | None:
    """Compute daily expected value time series for a Kalshi bracket market."""
    # Get event with sub-markets
    try:
        resp = httpx.get(f"{KALSHI_EVENTS_URL}/{event_ticker}", params={
            "with_nested_markets": "true",
        }, timeout=15)
        resp.raise_for_status()
        event = resp.json().get("event", {})
    except Exception:
        return None

    sub_markets = event.get("markets", [])
    if len(sub_markets) < 3:
        return None

    title = event.get("title", event_ticker)

    # Parse bracket structure
    is_cumulative = market_type == "bracket_cumulative"
    brackets = []
    unit = ""

    for m in sub_markets:
        ticker = m.get("ticker", "")
        subtitle = m.get("yes_sub_title", "")

        if not subtitle:
            continue

        if "%" in subtitle and not unit:
            unit = "%"
        elif "$" in subtitle and not unit:
            unit = "$"

        if is_cumulative:
            # "Above 3.0%"
            match = re.search(r'[\d.]+', subtitle)
            if match:
                val = float(match.group())
                brackets.append({"ticker": ticker, "value": val, "subtitle": subtitle})
        else:
            # "Exactly 0.1%", "Between 0.2% and 0.3%"
            if subtitle.lower().startswith("exactly"):
                after = subtitle.lower().split("exactly", 1)[1].strip()
                val = _parse_number(after)
                if val is not None:
                    brackets.append({"ticker": ticker, "value": val, "subtitle": subtitle})
            elif subtitle.lower().startswith("between"):
                match = re.search(r'([\d.]+).*?and.*?([\d.]+)', subtitle)
                if match:
                    low = float(match.group(1))
                    high = float(match.group(2))
                    brackets.append({
                        "ticker": ticker, "value": (low + high) / 2,
                        "subtitle": subtitle,
                    })

    if len(brackets) < 2:
        return None

    # Fetch candlestick history for each sub-market
    end_ts = int(time.time())
    start_ts = end_ts - (days * 86400)

    for b in brackets:
        try:
            resp = httpx.get(f"{KALSHI_MARKETS_URL}/{b['ticker']}/candlesticks", params={
                "start_ts": start_ts, "end_ts": end_ts,
                "period_interval": "1440",
            }, timeout=15)
            resp.raise_for_status()
            candles = resp.json().get("candlesticks", [])

            dates = []
            prices = []
            for c in candles:
                ts = c.get("end_period_ts") or c.get("t")
                if ts is None:
                    continue
                yes_price = c.get("yes_ask", {}).get("close_dollars")
                if yes_price is None:
                    yes_price = c.get("price", {}).get("close_dollars", 0)
                dates.append(datetime.utcfromtimestamp(int(ts)))
                prices.append(float(yes_price or 0))

            b["history"] = pd.Series(prices, index=pd.DatetimeIndex(dates))
        except Exception:
            b["history"] = pd.Series(dtype=float)

        time.sleep(0.2)

    # Build aligned DataFrame
    hist_dict = {i: b["history"] for i, b in enumerate(brackets) if len(b["history"]) > 0}
    if not hist_dict:
        return None

    df = pd.DataFrame(hist_dict).sort_index()
    df = df.resample("D").last().ffill(limit=3)

    # Compute EV at each day
    if is_cumulative:
        brackets_sorted = sorted(range(len(brackets)), key=lambda i: brackets[i]["value"])
        values = [brackets[i]["value"] for i in brackets_sorted]
        cols = brackets_sorted

        steps = [values[i+1] - values[i] for i in range(len(values)-1)]
        step_size = sum(steps) / len(steps) if steps else 0.1
        lowest = values[0]

        ev_values = []
        for _, row in df.iterrows():
            probs = [row.get(c, 0) or 0 for c in cols]
            ev = lowest + sum(p * step_size for p in probs)
            ev_values.append(ev)
    else:
        # Point estimates: E[X] = sum(prob * value)
        ev_values = []
        for _, row in df.iterrows():
            ev = sum((row.get(i, 0) or 0) * brackets[i]["value"]
                     for i in range(len(brackets)))
            ev_values.append(ev)

    ev_series = pd.Series(ev_values, index=df.index, name="expected_value")
    ev_series = ev_series.dropna()

    if len(ev_series) < 2:
        return None

    current = ev_series.iloc[-1]
    prev = ev_series.iloc[-2]
    change = current - prev
    change_pct = (change / prev * 100) if abs(prev) > 0.001 else 0.0

    return {
        "title": title,
        "unit": unit,
        "ev_series": ev_series,
        "current_ev": round(current, 4),
        "prev_ev": round(prev, 4),
        "ev_change": round(change, 4),
        "ev_change_pct": round(change_pct, 2),
    }


# ═══════════════════════════════════════════════════════════════════════════
# UNIFIED
# ═══════════════════════════════════════════════════════════════════════════

def compute_ev_timeseries(
    slug: str, exchange: str, market_type: str, days: int = 90,
) -> dict | None:
    """Compute EV time series for any bracket market."""
    if market_type == "binary":
        return None

    if exchange == "polymarket":
        return compute_ev_timeseries_polymarket(slug, days)
    elif exchange == "kalshi":
        return compute_ev_timeseries_kalshi(slug, market_type, days)

    return None
