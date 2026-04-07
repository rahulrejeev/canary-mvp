"""
Parse bracket/range markets and compute implied expected values.

Two formats:
  1. Polymarket: mutually exclusive buckets like "3.00-3.49%", "<3.00%", "7.00%+"
     -> E[X] = sum(prob_i * midpoint_i)

  2. Kalshi: cumulative thresholds like "Above 3.0%", "Above 3.1%"
     -> E[X] = lowest_threshold + sum(prob_i * step_size)
"""
from __future__ import annotations
import re


def _parse_number(s: str) -> float | None:
    """Extract a number from a string like '3.49%', '$3200', '1.8%', '≥3.4%'."""
    s = (s.replace(",", "").replace("$", "").replace("%", "")
         .replace("≥", "").replace("≤", "").replace(">", "").replace("<", "")
         .strip())
    try:
        return float(s)
    except ValueError:
        return None


def _parse_polymarket_bracket(title: str) -> tuple[float | None, float | None]:
    """Parse a Polymarket bracket title into (low, high).

    Examples:
      '<3.00%'        -> (None, 3.00)
      '3.00-3.49%'    -> (3.00, 3.49)
      '7.00%+'        -> (7.00, None)
      '$60-$70'       -> (60, 70)
      '$3200-4000'    -> (3200, 4000)
    """
    title = title.strip()

    # "X-Y" range (with optional $ and %)
    range_match = re.match(
        r'[\$]?([\d,.]+)\s*%?\s*[-–]\s*[\$]?([\d,.]+)\s*%?', title)
    if range_match:
        low = _parse_number(range_match.group(1))
        high = _parse_number(range_match.group(2))
        return low, high

    # "<X" or "Under X"
    lt_match = re.match(r'[<≤]\s*[\$]?([\d,.]+)\s*%?', title)
    if lt_match:
        return None, _parse_number(lt_match.group(1))

    under_match = re.match(r'(?:Under|Below)\s+[\$]?([\d,.]+)\s*%?', title, re.IGNORECASE)
    if under_match:
        return None, _parse_number(under_match.group(1))

    # "X+" or ">X" or "Over X"
    gt_match = re.match(r'[\$]?([\d,.]+)\s*%?\s*\+', title)
    if gt_match:
        return _parse_number(gt_match.group(1)), None

    gt_match2 = re.match(r'[>≥]\s*[\$]?([\d,.]+)\s*%?', title)
    if gt_match2:
        return _parse_number(gt_match2.group(1)), None

    over_match = re.match(r'(?:Over|Above)\s+[\$]?([\d,.]+)\s*%?', title, re.IGNORECASE)
    if over_match:
        return _parse_number(over_match.group(1)), None

    # Bare single number like "3.2%", "$50", "2.9%" — treat as point estimate
    bare = (title.replace(",", "").replace("$", "").replace("%", "")
            .replace("≥", "").replace("≤", "").replace(">", "")
            .replace("<", "").strip())
    if re.match(r'^[\d.]+$', bare):
        val = _parse_number(bare)
        if val is not None:
            # Check for ≥ or ≤ prefix
            if title.strip().startswith("≥") or title.strip().startswith(">"):
                return val, None
            elif title.strip().startswith("≤") or title.strip().startswith("<"):
                return None, val
            else:
                # Point estimate: treat as a tiny range around the value
                return val, val

    return None, None


def _parse_kalshi_threshold(subtitle: str) -> float | None:
    """Parse a Kalshi 'Above X' subtitle into the threshold value.

    Examples:
      'Above 3.0%' -> 3.0
      'Above 1.8%' -> 1.8
      'Above $60'  -> 60
    """
    match = re.match(r'(?:Above|Over|Below|Under)\s+[\$]?([\d,.]+)\s*%?',
                     subtitle, re.IGNORECASE)
    if match:
        return _parse_number(match.group(1))
    return None


def _detect_polymarket_cumulative(sub_markets: list[dict]) -> bool:
    """Check if Polymarket sub-markets are cumulative threshold style.

    Cumulative markets have probabilities that sum to >> 1.0 (each is independent
    yes/no on "above X"). Mutually exclusive markets sum to ~1.0.
    """
    import json as _json

    single_number_count = 0
    prob_sum = 0.0
    for m in sub_markets:
        title = m.get("groupItemTitle", m.get("question", "")).strip()
        cleaned = (title.replace(",", "").replace("$", "").replace("%", "")
                   .replace("≥", "").replace("≤", "").replace(">", "")
                   .replace("<", "").strip())
        if re.match(r'^[\d.]+$', cleaned):
            single_number_count += 1

        prices = m.get("outcomePrices", "")
        if isinstance(prices, str):
            try:
                prices = _json.loads(prices)
            except Exception:
                prices = []
        if prices:
            prob_sum += float(prices[0])

    is_single_numbers = (single_number_count >= 3
                         and single_number_count >= len(sub_markets) * 0.7)
    # Cumulative: probs sum to >> 1 (e.g. 3.0+). Mutually exclusive: ~1.0
    is_cumulative_probs = prob_sum > 1.5

    return is_single_numbers and is_cumulative_probs


def compute_expected_value_polymarket(sub_markets: list[dict]) -> dict | None:
    """Compute expected value from Polymarket brackets.

    Handles two sub-formats:
      1. Mutually-exclusive ranges: "3.00-3.49%", "<3.00%", "7.00%+"
      2. Cumulative thresholds: "$8,000", "$7,000" (each a yes/no)

    Returns: {
        'expected_value': float,
        'unit': str ('$' or '%' or ''),
        'brackets': [(label, probability, midpoint), ...]
    }
    """
    import json

    # Check if this is cumulative-threshold style
    if _detect_polymarket_cumulative(sub_markets):
        return _compute_ev_polymarket_cumulative(sub_markets)

    brackets = []
    unit = ""

    for m in sub_markets:
        title = m.get("groupItemTitle", m.get("question", ""))
        prices = m.get("outcomePrices", "")
        if isinstance(prices, str):
            try:
                prices = json.loads(prices)
            except (json.JSONDecodeError, TypeError):
                prices = []
        prob = float(prices[0]) if prices else 0.0

        low, high = _parse_polymarket_bracket(title)
        if low is None and high is None:
            continue

        # Detect unit
        if "$" in title and not unit:
            unit = "$"
        elif "%" in title and not unit:
            unit = "%"

        # Compute midpoint
        if low is not None and high is not None:
            midpoint = (low + high) / 2
        elif low is not None and high is None:
            # Open-ended top bracket: assume width same as previous bracket
            midpoint = low + 0.25  # default small step
        elif low is None and high is not None:
            # Open-ended bottom bracket
            midpoint = high - 0.25
        else:
            continue

        brackets.append((title, prob, midpoint))

    if not brackets:
        return None

    # Refine open-ended bracket midpoints using actual bracket widths
    if len(brackets) >= 3:
        # Find typical bracket width from middle brackets
        widths = []
        for label, prob, mid in brackets:
            low, high = _parse_polymarket_bracket(label)
            if low is not None and high is not None:
                widths.append(high - low)
        if widths:
            typical_width = sum(widths) / len(widths)
            # Fix first bracket (bottom open)
            first_low, first_high = _parse_polymarket_bracket(brackets[0][0])
            if first_low is None and first_high is not None:
                brackets[0] = (brackets[0][0], brackets[0][1],
                               first_high - typical_width / 2)
            # Fix last bracket (top open)
            last_low, last_high = _parse_polymarket_bracket(brackets[-1][0])
            if last_low is not None and last_high is None:
                brackets[-1] = (brackets[-1][0], brackets[-1][1],
                                last_low + typical_width / 2)

    expected = sum(prob * midpoint for _, prob, midpoint in brackets)

    return {
        "expected_value": round(expected, 4),
        "unit": unit,
        "brackets": brackets,
    }


def _compute_ev_polymarket_cumulative(sub_markets: list[dict]) -> dict | None:
    """Compute EV from Polymarket single-threshold markets (e.g. "$8,000" yes/no).

    These are cumulative: each threshold's "yes" price = P(value >= threshold).
    E[X] = lowest_threshold + sum(prob_i * step_size)
    """
    import json

    thresholds = []
    unit = ""

    for m in sub_markets:
        title = m.get("groupItemTitle", m.get("question", "")).strip()
        prices = m.get("outcomePrices", "")
        if isinstance(prices, str):
            try:
                prices = json.loads(prices)
            except (json.JSONDecodeError, TypeError):
                prices = []
        prob = float(prices[0]) if prices else 0.0

        if "$" in title and not unit:
            unit = "$"
        elif "%" in title and not unit:
            unit = "%"

        val = _parse_number(title)
        if val is not None:
            thresholds.append((val, prob))

    if len(thresholds) < 2:
        return None

    thresholds.sort(key=lambda x: x[0])

    steps = [thresholds[i + 1][0] - thresholds[i][0]
             for i in range(len(thresholds) - 1)]
    step_size = sum(steps) / len(steps) if steps else 1.0

    lowest = thresholds[0][0]
    expected = lowest + sum(prob * step_size for _, prob in thresholds)

    return {
        "expected_value": round(expected, 4),
        "unit": unit,
        "brackets": [(f"{unit}{t}", p, t) for t, p in thresholds],
    }


def compute_expected_value_kalshi(sub_markets: list[dict]) -> dict | None:
    """Compute expected value from Kalshi cumulative 'Above X' thresholds.

    E[X] = lowest_threshold + sum(prob_i * step_size)

    Each sub_market has: yes_sub_title ('Above 3.0%'), last_price_dollars (probability).
    """
    thresholds = []
    unit = ""

    for m in sub_markets:
        subtitle = m.get("yes_sub_title", m.get("title", ""))
        price = float(m.get("last_price_dollars", 0) or 0)

        threshold = _parse_kalshi_threshold(subtitle)
        if threshold is None:
            continue

        if "%" in subtitle and not unit:
            unit = "%"
        elif "$" in subtitle and not unit:
            unit = "$"

        thresholds.append((threshold, price))

    if len(thresholds) < 2:
        return None

    # Sort by threshold ascending
    thresholds.sort(key=lambda x: x[0])

    # Compute step size (assume uniform spacing)
    steps = [thresholds[i + 1][0] - thresholds[i][0]
             for i in range(len(thresholds) - 1)]
    step_size = sum(steps) / len(steps) if steps else 0.1

    # E[X] = lowest_threshold + sum(prob * step_size)
    lowest = thresholds[0][0]
    expected = lowest + sum(prob * step_size for _, prob in thresholds)

    return {
        "expected_value": round(expected, 4),
        "unit": unit,
        "brackets": [(f"Above {t}", p, t) for t, p in thresholds],
    }


def is_bracket_market(n_outcomes: int) -> bool:
    """Heuristic: markets with 3+ outcomes are likely bracket markets."""
    return n_outcomes >= 3


def detect_kalshi_cumulative(sub_markets: list[dict]) -> bool:
    """Check if Kalshi sub-markets are cumulative 'Above X' style."""
    above_count = 0
    for m in sub_markets:
        subtitle = m.get("yes_sub_title", "")
        if subtitle.lower().startswith("above"):
            above_count += 1
    return above_count >= 2


def detect_kalshi_point_estimate(sub_markets: list[dict]) -> bool:
    """Check if Kalshi sub-markets are mutually exclusive 'Exactly X' style."""
    exact_count = 0
    for m in sub_markets:
        subtitle = m.get("yes_sub_title", "")
        if subtitle.lower().startswith("exactly") or subtitle.lower().startswith("between"):
            exact_count += 1
    return exact_count >= 2


def compute_expected_value_kalshi_point(sub_markets: list[dict]) -> dict | None:
    """Compute EV from Kalshi 'Exactly X' mutually exclusive brackets.

    E[X] = sum(prob_i * value_i)
    """
    points = []
    unit = ""

    for m in sub_markets:
        subtitle = m.get("yes_sub_title", m.get("title", ""))
        price = float(m.get("last_price_dollars", 0) or 0)

        # Parse "Exactly 0.1%", "Exactly -0.2%", "Between 0.2% and 0.3%"
        val = None
        if subtitle.lower().startswith("exactly"):
            after = subtitle.lower().split("exactly", 1)[1].strip()
            val = _parse_number(after)
        elif subtitle.lower().startswith("between"):
            # "Between 0.2% and 0.3%" -> midpoint
            match = re.search(r'([\d.]+).*?and.*?([\d.]+)', subtitle)
            if match:
                low = _parse_number(match.group(1))
                high = _parse_number(match.group(2))
                if low is not None and high is not None:
                    val = (low + high) / 2

        if val is None:
            # Try parsing any number from the subtitle
            val = _parse_number(subtitle)

        if val is not None:
            if "%" in subtitle and not unit:
                unit = "%"
            elif "$" in subtitle and not unit:
                unit = "$"
            points.append((subtitle, price, val))

    if not points:
        return None

    expected = sum(prob * val for _, prob, val in points)

    return {
        "expected_value": round(expected, 4),
        "unit": unit,
        "brackets": points,
    }
