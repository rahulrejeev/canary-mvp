#!/usr/bin/env python3
"""
Classify markets from all_markets.csv into macro factor buckets using GPT-4o-mini.
Adds a 'bucket' column and writes to all_markets_classified.csv.
"""
import csv
import json
import os
import time
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI

# Load API key
for p in [Path(".env"), Path("../canary-thesis-tests/pm-vol-indices/.env"),
          Path("../canary/.env")]:
    if p.exists():
        load_dotenv(p)

client = OpenAI(api_key=os.environ.get("OPENAI_API_KEY", ""))

INPUT_FILE = "all_markets.csv"
OUTPUT_FILE = "all_markets_classified.csv"

BUCKETS = [
    "Employment",
    "Recession",
    "Inflation",
    "Oil",
    "Financial Stability",
    "GDP",
    "Housing",
    "Commodities",
    "Fed Policy",
    "Tariff/Trade",
    "Geopolitical",
    "Forex",
    "Treasuries",
    "Equity Indices",
    "skip",
]

SYSTEM_PROMPT = f"""\
You are classifying prediction market contracts into macro factor buckets for a
macro trading dashboard. The key question for each market is: "Would a macro
trader care about this contract's price movement as a signal?"

Given a market title, exchange, and tags, assign it to exactly ONE bucket from this list:
{json.dumps(BUCKETS)}

Bucket definitions:
- "Employment" = jobs reports, unemployment rate, payrolls, ADP employment, jobless claims, labor market data (any country)
- "Recession" = recession probability/timing, economic state, stagflation, sovereign debt defaults, national debt levels, government debt, corporate bankruptcy waves, IMF recession declarations, economic downturn indicators
- "Inflation" = CPI (headline, core, MoM, YoY), PPI, PCE, consumer prices, egg prices, grocery/food prices, cost of living (any country)
- "Oil" = crude oil prices (WTI, Brent), oil production/exports, OPEC, consumer gas/gasoline prices, natural gas prices, LNG, energy commodities, oil reserves, oil rigs, oil tanker seizures (when about oil supply)
- "Financial Stability" = bank failures, bank bailouts, credit rating downgrades, debt defaults (sovereign), NYSE circuit breakers, systemic financial risk, debt ceiling, national debt milestones
- "GDP" = GDP growth rates, GDP forecasts, nominal GDP, economic growth (any country), deficit-to-GDP ratios
- "Housing" = home values/prices, home sales (new/existing), housing starts, building permits, mortgage rates, rent control/prices
- "Commodities" = gold, silver, copper, wheat, corn, coffee, cocoa, soybeans, agriculture, metals, fertilizer, lumber, cattle, sugar, nickel, lithium (NOT oil/gas/energy — those go in Oil)
- "Fed Policy" = Fed rate decisions, FOMC meetings, Fed funds rate, rate cuts/hikes, Fed chair appointments/removals, Fed balance sheet, dot plot, dissent votes, Fed emergency meetings. Also ALL global central bank decisions: ECB, BOJ, BOE, BOC, RBA, PBOC, Bank of Russia, Bank of Korea, Bank of Mexico, Bank of Israel, etc.
- "Tariff/Trade" = tariff rates, tariff announcements, blanket tariffs, trade wars, trade deals/agreements, trade deficit, import/export restrictions, trade sanctions, embargoes, tariff revenue, tariff refunds, tariff court cases, rare earth export bans
- "Geopolitical" = military action, war declarations, regime change, coups, armed conflicts, strikes on countries, ceasefire negotiations, martial law, territorial disputes (Greenland, Canada), defense funding, nuclear facilities attacks, internet blackouts in conflict zones, war powers resolutions, diplomatic visits in conflict context, military deployments
- "Forex" = currency exchange rates (USD/JPY, EUR/USD, USD/CAD, GBP/USD, USD/KRW, USD/BRL, USD/IRR), DXY dollar index, currency pair predictions
- "Treasuries" = Treasury yields (2Y, 5Y, 10Y, 30Y), yield curve spreads (10Y-2Y, 10Y-3M), SOFR rate, bond yield predictions
- "Equity Indices" = S&P 500 price/level, Nasdaq-100 price/level, index performance predictions, market-wide circuit breakers
- "skip" = not useful as a macro signal. Includes: individual company IPOs, celebrity/billionaire net worth, individual company acquisitions/mergers, crypto, watch price indices, TSA checkpoint data, app store removals, individual company layoffs, social media bans, election-specific political events with no market impact, entertainment, sports betting proxies (soccer matches etc)

DISAMBIGUATION RULES (use these to resolve ambiguity):
1. Military action involving OIL INFRASTRUCTURE (oil terminals, tankers, pipelines) = "Oil" if the market is about supply impact, "Geopolitical" if about the military action itself
2. Strait of Hormuz SHIPPING VOLUME or TRAFFIC = "Oil" (supply chain). Strait of Hormuz WARSHIPS or MILITARY = "Geopolitical"
3. SOFR = "Treasuries" (it's a rate benchmark), NOT Fed Policy
4. Fed Chair APPOINTMENT or REMOVAL = "Fed Policy". Fed Chair CRIMINAL CHARGES = "skip"
5. SANCTIONS on a country = "Tariff/Trade" (economic tool). MILITARY ACTION on a country = "Geopolitical"
6. Company-specific DEFAULTS (Vanke, individual firms) = "skip". SOVEREIGN defaults or WAVE of bankruptcies = "Recession"
7. Government DEBT LEVELS or NATIONAL DEBT = "Financial Stability" (systemic risk indicator)
8. Government SPENDING or EMPLOYEE CUTS = "Recession" (fiscal policy affecting economy)
9. Tax policy changes (capital gains, corporate tax) = "skip" (too policy-specific, not tradeable macro signal)
10. Population changes, app bans, social media = "skip"
11. "State of the economy" or broad economic sentiment = "Recession"
12. Next Fed Chair NOMINATION/CONFIRMATION = "Fed Policy". Fed Chair CRIMINAL charges = "skip"
13. Country-specific UNEMPLOYMENT = "Employment" (any country, not just US)
14. Iran-related markets: if about MILITARY strikes/operations → "Geopolitical". If about OIL supply/tankers/terminals → "Oil". If about NUCLEAR deal/diplomacy → "Geopolitical". If about CURRENCY (USD/IRR) → "Forex"
15. "Will Trump visit China" = "Geopolitical" (diplomatic). "US-China trade deal" = "Tariff/Trade"
16. Egg/food/beef prices = "Inflation" (consumer prices)
17. "How many companies will go bankrupt" = "Recession" (wave indicator)
18. ISM/PMI manufacturing data = "GDP" (leading economic indicator)

Be aggressive about classifying into macro buckets. Only use "skip" for things that are
genuinely not useful as macro trading signals. When in doubt between skip and a bucket,
choose the bucket — a macro trader would rather see a borderline signal than miss one.

Respond with ONLY the bucket name, nothing else."""

BATCH_SIZE = 40  # markets per API call


def classify_batch(markets: list[dict]) -> list[str]:
    """Classify a batch of markets in one API call."""
    lines = []
    for i, m in enumerate(markets):
        lines.append(f"{i+1}. [{m['exchange']}] {m['title']} (tags: {m.get('tag_source', '')})")

    user_msg = "Classify each market into exactly one bucket. " \
               "Respond with one bucket name per line, numbered to match.\n\n" + "\n".join(lines)

    try:
        resp = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_msg},
            ],
            temperature=0.0,
            max_tokens=2000,
        )
        raw = resp.choices[0].message.content.strip()

        # Parse numbered responses
        results = []
        for line in raw.split("\n"):
            line = line.strip()
            if not line:
                continue
            # Remove number prefix like "1. " or "1: "
            for sep in [". ", ": ", ") "]:
                if sep in line:
                    line = line.split(sep, 1)[1].strip()
                    break

            # Match to valid bucket
            matched = None
            for b in BUCKETS:
                if b.lower() == line.lower():
                    matched = b
                    break
            if not matched:
                # Fuzzy: check if bucket name is contained
                for b in BUCKETS:
                    if b.lower() in line.lower():
                        matched = b
                        break
            results.append(matched or "skip")

        # Pad if LLM returned fewer lines
        while len(results) < len(markets):
            results.append("skip")

        return results[:len(markets)]

    except Exception as e:
        print(f"  API error: {e}")
        return ["skip"] * len(markets)


def main():
    # Read input
    with open(INPUT_FILE, newline="") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames
        markets = list(reader)

    print(f"Loaded {len(markets)} markets from {INPUT_FILE}")

    # Classify in batches
    all_buckets = []
    total = len(markets)

    for i in range(0, total, BATCH_SIZE):
        batch = markets[i:i + BATCH_SIZE]
        batch_num = i // BATCH_SIZE + 1
        total_batches = (total + BATCH_SIZE - 1) // BATCH_SIZE
        print(f"  Classifying batch {batch_num}/{total_batches} "
              f"({i+1}-{min(i+BATCH_SIZE, total)})...")

        buckets = classify_batch(batch)
        all_buckets.extend(buckets)
        time.sleep(0.3)

    # Write output
    out_fieldnames = fieldnames + ["bucket"]
    with open(OUTPUT_FILE, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=out_fieldnames)
        writer.writeheader()
        for market, bucket in zip(markets, all_buckets):
            market["bucket"] = bucket
            writer.writerow(market)

    # Summary
    from collections import Counter
    counts = Counter(all_buckets)
    print(f"\nWrote {len(markets)} markets to {OUTPUT_FILE}")
    print(f"\nBucket distribution:")
    for bucket, count in sorted(counts.items(), key=lambda x: -x[1]):
        print(f"  {bucket:<20} {count:>5}")


if __name__ == "__main__":
    main()
