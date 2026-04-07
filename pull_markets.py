#!/usr/bin/env python3
"""
Pull all macro-relevant markets from Polymarket and Kalshi.
Outputs a single CSV: canary-mvp/all_markets.csv
"""
import csv
import json
import re
import time
import httpx

OUTPUT_FILE = "all_markets.csv"


def _detect_polymarket_market_type(sub_markets: list[dict]) -> str:
    """Detect market type from Polymarket sub-markets.

    Returns: 'binary', 'bracket_range', 'bracket_cumulative', 'bracket_point'
    """
    if len(sub_markets) <= 2:
        return "binary"

    # Check if single-number thresholds vs ranges
    single_count = 0
    range_count = 0
    prob_sum = 0.0

    for m in sub_markets:
        title = m.get("groupItemTitle", m.get("question", "")).strip()
        cleaned = (title.replace(",", "").replace("$", "").replace("%", "")
                   .replace("≥", "").replace("≤", "").replace(">", "")
                   .replace("<", "").strip())

        prices = m.get("outcomePrices", "")
        if isinstance(prices, str):
            try:
                prices = json.loads(prices)
            except Exception:
                prices = []
        if prices:
            prob_sum += float(prices[0])

        if re.match(r'^[\d.]+$', cleaned):
            single_count += 1
        elif re.search(r'[\d.]+-[\d.]', title.replace(",", "")):
            range_count += 1

    if range_count >= 2:
        return "bracket_range"

    if single_count >= 3 and single_count >= len(sub_markets) * 0.7:
        # Cumulative if probs sum >> 1, otherwise point estimates
        if prob_sum > 1.5:
            return "bracket_cumulative"
        else:
            return "bracket_point"

    if len(sub_markets) >= 3:
        return "bracket_range"  # default for 3+ outcomes

    return "binary"


def _detect_kalshi_market_type(sub_markets: list[dict]) -> str:
    """Detect market type from Kalshi sub-markets.

    Returns: 'binary', 'bracket_cumulative', 'bracket_point'
    """
    if len(sub_markets) <= 2:
        return "binary"

    above_count = 0
    exact_count = 0
    between_count = 0

    for m in sub_markets:
        sub = m.get("yes_sub_title", "").lower()
        if sub.startswith("above"):
            above_count += 1
        elif sub.startswith("exactly"):
            exact_count += 1
        elif sub.startswith("between"):
            between_count += 1

    if above_count >= 2:
        return "bracket_cumulative"
    if exact_count >= 2 or between_count >= 2:
        return "bracket_point"
    if len(sub_markets) >= 3:
        return "bracket_point"  # default for 3+ outcomes

    return "binary"

# ═══════════════════════════════════════════════════════════════════════════
# POLYMARKET — Gamma API
# ═══════════════════════════════════════════════════════════════════════════

GAMMA_EVENTS_URL = "https://gamma-api.polymarket.com/events"

POLYMARKET_TAGS = [
    "commodities", "forex", "fed-rates", "treasuries",
    "oil", "iran", "china", "trade-war", "inflation",
    "macro-indicators", "gdp", "global-rates", "taxes", "housing",
]


def fetch_polymarket_markets() -> list[dict]:
    """Fetch all active events for each tag from Polymarket Gamma API."""
    all_markets = []
    seen_slugs = set()

    for tag in POLYMARKET_TAGS:
        offset = 0
        limit = 100
        while True:
            try:
                resp = httpx.get(GAMMA_EVENTS_URL, params={
                    "tag_slug": tag,
                    "active": "true",
                    "limit": limit,
                    "offset": offset,
                }, timeout=20)
                resp.raise_for_status()
                events = resp.json()
            except Exception as e:
                print(f"  [polymarket] error on tag={tag} offset={offset}: {e}")
                break

            if not events:
                break

            for event in events:
                slug = event.get("slug", "")
                if slug in seen_slugs:
                    continue
                seen_slugs.add(slug)

                title = event.get("title", "")
                volume = event.get("volume", 0)
                liquidity = event.get("liquidity", 0)
                end_date = event.get("endDate", "")
                tags_list = event.get("tags", [])
                if isinstance(tags_list, list):
                    tags_str = ", ".join(
                        t.get("slug", "") if isinstance(t, dict) else str(t)
                        for t in tags_list
                    )
                else:
                    tags_str = ""

                # Get sub-markets (outcomes)
                sub_markets = event.get("markets", [])
                n_outcomes = len(sub_markets)
                market_type = _detect_polymarket_market_type(sub_markets)

                # Best price from first sub-market
                price = ""
                if sub_markets:
                    m0 = sub_markets[0]
                    price = m0.get("lastTradePrice", m0.get("outcomePrices", ""))

                all_markets.append({
                    "exchange": "polymarket",
                    "title": title,
                    "slug": slug,
                    "tag_source": tag,
                    "all_tags": tags_str,
                    "price": price,
                    "volume": volume,
                    "liquidity": liquidity,
                    "n_outcomes": n_outcomes,
                    "end_date": end_date,
                    "market_type": market_type,
                })

            if len(events) < limit:
                break
            offset += limit
            time.sleep(0.2)

        print(f"  [polymarket] tag={tag}: {len([m for m in all_markets if m['tag_source'] == tag])} new events")

    print(f"  [polymarket] TOTAL: {len(all_markets)} unique events")
    return all_markets


# ═══════════════════════════════════════════════════════════════════════════
# KALSHI — Public API
# ═══════════════════════════════════════════════════════════════════════════

KALSHI_SERIES_URL = "https://api.elections.kalshi.com/trade-api/v2/series"
KALSHI_EVENTS_URL = "https://api.elections.kalshi.com/trade-api/v2/events"

KALSHI_CATEGORY_TAGS = {
    "Economics": [
        "Growth", "Inflation", "Oil and energy", "Jobs & Economy",
        "Fed", "Global Central Banks", "Housing", "GDP",
    ],
    "Financials": [
        "Agriculture", "Metals", "Oil & Gas", "S&P", "Nasdaq",
        "Daily", "Treasuries", "EUR/USD", "USD/JPY",
    ],
}


def fetch_kalshi_markets() -> list[dict]:
    """Fetch Kalshi markets by category + tag via /series, then /events."""
    # Step 1: Get all series tickers matching our category+tag combos
    series_by_tag: dict[str, list[dict]] = {}

    for category, tags in KALSHI_CATEGORY_TAGS.items():
        for tag in tags:
            cursor = None
            tag_series = []
            while True:
                params = {"category": category, "tags": tag, "limit": 200}
                if cursor:
                    params["cursor"] = cursor
                try:
                    resp = httpx.get(KALSHI_SERIES_URL, params=params, timeout=20)
                    resp.raise_for_status()
                    data = resp.json()
                except Exception as e:
                    print(f"  [kalshi] error series category={category} tag={tag}: {e}")
                    break

                batch = data.get("series") or []
                if not batch:
                    break
                tag_series.extend(batch)
                cursor = data.get("cursor")
                if not cursor:
                    break
                time.sleep(0.2)

            series_by_tag[f"{category}/{tag}"] = tag_series
            print(f"  [kalshi] {category}/{tag}: {len(tag_series)} series")

    # Step 2: For each series, fetch its open events
    all_markets = []
    seen_event_tickers = set()

    for tag_key, series_list in series_by_tag.items():
        for series in series_list:
            series_ticker = series.get("ticker", "")
            series_title = series.get("title", "")
            series_tags = series.get("tags", [])
            if isinstance(series_tags, list):
                tags_str = ", ".join(series_tags)
            else:
                tags_str = str(series_tags)

            # Fetch events for this series
            try:
                resp = httpx.get(KALSHI_EVENTS_URL, params={
                    "series_ticker": series_ticker,
                    "status": "open",
                    "limit": 200,
                    "with_nested_markets": "true",
                }, timeout=20)
                resp.raise_for_status()
                data = resp.json()
            except Exception as e:
                continue

            events = data.get("events") or []
            for event in events:
                event_ticker = event.get("event_ticker", "")
                if event_ticker in seen_event_tickers:
                    continue
                seen_event_tickers.add(event_ticker)

                title = event.get("title", "")
                sub_markets = event.get("markets", [])
                market_type = _detect_kalshi_market_type(sub_markets)

                all_markets.append({
                    "exchange": "kalshi",
                    "title": title,
                    "slug": event_ticker,
                    "tag_source": tag_key,
                    "all_tags": tags_str,
                    "price": "",
                    "volume": "",
                    "liquidity": "",
                    "n_outcomes": len(sub_markets),
                    "end_date": "",
                    "market_type": market_type,
                })

            time.sleep(0.15)

    print(f"  [kalshi] TOTAL: {len(all_markets)} unique events across {len(series_by_tag)} tag combos")
    return all_markets


# ═══════════════════════════════════════════════════════════════════════════
# MAIN
# ═══════════════════════════════════════════════════════════════════════════

def main():
    print("Pulling markets from Polymarket...")
    poly = fetch_polymarket_markets()

    print("\nPulling markets from Kalshi...")
    kalshi = fetch_kalshi_markets()

    all_markets = poly + kalshi

    # Write CSV
    fieldnames = [
        "exchange", "title", "slug", "tag_source", "all_tags",
        "price", "volume", "liquidity", "n_outcomes", "end_date",
        "market_type",
    ]
    with open(OUTPUT_FILE, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for m in all_markets:
            writer.writerow(m)

    print(f"\nWrote {len(all_markets)} markets to {OUTPUT_FILE}")
    print(f"  Polymarket: {len(poly)}")
    print(f"  Kalshi: {len(kalshi)}")


if __name__ == "__main__":
    main()
