"""Asset configurations: ticker, description, and PM factor mappings."""

ASSETS = {
    "VNQ": {
        "name": "Vanguard Real Estate Index",
        "description": "US REIT ETF — sensitive to mortgage rates, housing demand, and Fed policy",
        "factors": {
            "Housing": {
                "relationship": "direct",
                "explanation": "Rising home values and housing demand drive REIT revenues",
            },
            "Fed Policy": {
                "relationship": "inverse",
                "explanation": "Rate hikes raise borrowing costs, compress REIT valuations and cap rates",
            },
            "Treasuries": {
                "relationship": "inverse",
                "explanation": "Higher Treasury yields make REIT dividend yields less attractive by comparison",
            },
        },
    },
    "HYG": {
        "name": "iShares High Yield Corporate Bond ETF",
        "description": "High yield (junk) bonds — sensitive to credit risk, recession probability, and Fed policy",
        "factors": {
            "Recession": {
                "relationship": "inverse",
                "explanation": "Rising recession probability widens credit spreads, HYG falls",
            },
            "Fed Policy": {
                "relationship": "direct",
                "explanation": "Rate cuts lower borrowing costs, tighten spreads, HYG rises",
            },
            "Financial Stability": {
                "relationship": "inverse",
                "explanation": "Bank failures and systemic risk widen credit spreads",
            },
            "Employment": {
                "relationship": "direct",
                "explanation": "Strong labor market reduces default risk, supports HY credit",
            },
        },
    },
    "CLF": {
        "name": "Cleveland-Cliffs",
        "description": "US steel producer — directly exposed to tariff policy and industrial demand",
        "factors": {
            "Tariff/Trade": {
                "relationship": "complex",
                "explanation": "Steel tariffs protect CLF from imports (positive), but trade war uncertainty hurts demand (negative). Watch tariff rate on specific countries vs broad trade war escalation.",
            },
            "Recession": {
                "relationship": "inverse",
                "explanation": "Recession kills industrial demand for steel — construction, auto, infrastructure all contract",
            },
            "Employment": {
                "relationship": "direct",
                "explanation": "Strong employment signals healthy industrial economy and steel demand",
            },
            "GDP": {
                "relationship": "direct",
                "explanation": "GDP growth drives infrastructure spending and steel consumption",
            },
        },
    },
}
