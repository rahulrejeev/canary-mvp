#!/usr/bin/env python3
"""
MVP Dashboard Server.

Endpoints:
  GET /                    — Dashboard HTML page
  GET /api/factors         — All factor signals + constituent markets
  GET /api/factors/{name}  — Single factor detail
  POST /api/refresh        — Re-fetch live prices and recompute signals
"""
from __future__ import annotations
import json
import threading
import time
from datetime import datetime
from pathlib import Path

from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse

from factor_engine import build_dashboard_data
from asset_config import ASSETS

# Global cache
_cache: dict = {}
_cache_lock = threading.Lock()


def refresh_cache(max_per_bucket: int = 30):
    global _cache
    data = build_dashboard_data(max_per_bucket=max_per_bucket)
    with _cache_lock:
        _cache = data
    # Also persist to disk
    with open(Path(__file__).parent / "dashboard_data.json", "w") as f:
        json.dump(data, f, indent=2, default=str)
    return data


def get_cache() -> dict:
    with _cache_lock:
        return _cache.copy()


DASHBOARD_HTML = """\
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Canary — Macro Factor Dashboard</title>
  <style>
    * { margin: 0; padding: 0; box-sizing: border-box; }
    body {
      font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', system-ui, sans-serif;
      background: #0a0a0a; color: #e0e0e0; padding: 24px;
    }
    h1 { font-size: 24px; font-weight: 600; margin-bottom: 4px; color: #fff; }
    .subtitle { color: #888; font-size: 13px; margin-bottom: 24px; }
    .refresh-btn {
      background: #1a1a1a; border: 1px solid #333; color: #aaa;
      padding: 6px 14px; border-radius: 6px; cursor: pointer; font-size: 12px;
      float: right; margin-top: -36px;
    }
    .refresh-btn:hover { background: #222; color: #fff; }
    .grid {
      display: grid; grid-template-columns: repeat(auto-fill, minmax(340px, 1fr));
      gap: 16px; margin-bottom: 32px;
    }
    .factor-card {
      background: #111; border: 1px solid #222; border-radius: 10px;
      padding: 18px; cursor: pointer; transition: border-color 0.2s;
    }
    .factor-card:hover { border-color: #444; }
    .factor-header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; }
    .factor-name { font-size: 16px; font-weight: 600; color: #fff; }
    .factor-direction {
      font-size: 12px; font-weight: 600; padding: 3px 10px;
      border-radius: 12px; text-transform: uppercase;
    }
    .dir-up { background: #0a2e1a; color: #4caf50; }
    .dir-down { background: #2e0a0a; color: #f44336; }
    .dir-flat { background: #1a1a1a; color: #888; }
    .factor-stats { display: flex; gap: 16px; font-size: 12px; color: #888; margin-bottom: 10px; }
    .factor-change { font-size: 22px; font-weight: 700; }
    .change-up { color: #4caf50; }
    .change-down { color: #f44336; }
    .change-flat { color: #888; }
    .factor-bar { display: flex; height: 4px; border-radius: 2px; overflow: hidden; margin-top: 10px; }
    .bar-up { background: #4caf50; }
    .bar-down { background: #f44336; }
    .bar-flat { background: #333; }

    /* Detail panel */
    .detail-overlay {
      display: none; position: fixed; top: 0; left: 0; right: 0; bottom: 0;
      background: rgba(0,0,0,0.7); z-index: 100;
    }
    .detail-panel {
      position: fixed; top: 0; right: 0; width: 520px; height: 100vh;
      background: #0f0f0f; border-left: 1px solid #222; z-index: 101;
      overflow-y: auto; padding: 24px; display: none;
    }
    .detail-panel.open, .detail-overlay.open { display: block; }
    .detail-close {
      float: right; background: none; border: none; color: #888;
      font-size: 20px; cursor: pointer;
    }
    .detail-close:hover { color: #fff; }
    .detail-title { font-size: 20px; font-weight: 600; color: #fff; margin-bottom: 16px; }
    .market-row {
      display: flex; justify-content: space-between; align-items: center;
      padding: 10px 0; border-bottom: 1px solid #1a1a1a;
    }
    .market-title { font-size: 13px; color: #ccc; flex: 1; margin-right: 12px; }
    .market-price { font-size: 13px; color: #888; width: 55px; text-align: right; }
    .market-change { font-size: 13px; font-weight: 600; width: 65px; text-align: right; }
    .market-exchange { font-size: 10px; color: #555; width: 75px; text-align: right; }
    .timestamp { color: #555; font-size: 11px; margin-top: 24px; }
  </style>
</head>
<body>
  <div class="nav" style="display:flex;align-items:center;gap:24px;margin-bottom:20px;">
    <span style="font-size:20px;font-weight:700;color:#fff;">Canary</span>
    <a href="/" style="color:#fff;text-decoration:none;font-size:14px;padding:6px 12px;border-radius:6px;background:#222;">Factors</a>
    <a href="/assets" style="color:#888;text-decoration:none;font-size:14px;padding:6px 12px;border-radius:6px;">Assets</a>
  </div>
  <button class="refresh-btn" onclick="refresh()">Refresh Prices</button>

  <div class="grid" id="factorGrid"></div>

  <div class="detail-overlay" id="overlay" onclick="closeDetail()"></div>
  <div class="detail-panel" id="detailPanel">
    <button class="detail-close" onclick="closeDetail()">&times;</button>
    <div class="detail-title" id="detailTitle"></div>
    <div id="detailMarkets"></div>
  </div>

  <div class="timestamp" id="timestamp"></div>

  <script>
    let dashboardData = null;

    async function loadData() {
      const resp = await fetch('/api/factors');
      dashboardData = await resp.json();
      render();
    }

    function render() {
      if (!dashboardData || !dashboardData.factors) return;
      const grid = document.getElementById('factorGrid');
      grid.innerHTML = '';

      // Sort factors: biggest absolute change first
      const entries = Object.entries(dashboardData.factors).sort((a, b) =>
        Math.abs(b[1].signal.avg_change_pct) - Math.abs(a[1].signal.avg_change_pct)
      );

      for (const [name, data] of entries) {
        const s = data.signal;
        const dirClass = s.direction === 'up' ? 'dir-up' : s.direction === 'down' ? 'dir-down' : 'dir-flat';
        const changeClass = s.avg_change_pct > 0 ? 'change-up' : s.avg_change_pct < 0 ? 'change-down' : 'change-flat';
        const sign = s.avg_change_pct > 0 ? '+' : '';
        const total = s.n_up + s.n_down + s.n_flat || 1;

        const card = document.createElement('div');
        card.className = 'factor-card';
        card.onclick = () => openDetail(name);
        card.innerHTML = `
          <div class="factor-header">
            <span class="factor-name">${name}</span>
            <span class="factor-direction ${dirClass}">${s.direction}</span>
          </div>
          <div class="factor-change ${changeClass}">${sign}${s.avg_change_pct.toFixed(2)}%</div>
          <div class="factor-stats">
            <span>${s.n_markets} markets</span>
            <span>${s.n_up} up</span>
            <span>${s.n_down} down</span>
            <span>${s.n_flat} flat</span>
          </div>
          <div class="factor-bar">
            <div class="bar-up" style="width:${(s.n_up/total*100).toFixed(0)}%"></div>
            <div class="bar-down" style="width:${(s.n_down/total*100).toFixed(0)}%"></div>
            <div class="bar-flat" style="width:${(s.n_flat/total*100).toFixed(0)}%"></div>
          </div>
        `;
        grid.appendChild(card);
      }

      document.getElementById('timestamp').textContent =
        'Last updated: ' + new Date(dashboardData.timestamp).toLocaleString();
    }

    function openDetail(factorName) {
      const data = dashboardData.factors[factorName];
      if (!data) return;

      document.getElementById('detailTitle').textContent = factorName;
      const container = document.getElementById('detailMarkets');
      container.innerHTML = '';

      for (const m of data.markets) {
        const changeClass = m.daily_change > 0 ? 'change-up' : m.daily_change < 0 ? 'change-down' : 'change-flat';
        const sign = m.daily_change_pct > 0 ? '+' : '';
        const row = document.createElement('div');
        row.className = 'market-row';

        let priceDisplay;
        if (m.is_bracket && m.expected_value !== undefined) {
          const unit = m.ev_unit || '';
          let val;
          if (unit === '$') {
            // Show decimals for small values (<100), whole numbers for large
            const decimals = m.expected_value < 100 ? 2 : 0;
            val = unit + m.expected_value.toLocaleString(undefined, {
              minimumFractionDigits: decimals, maximumFractionDigits: decimals
            });
          } else {
            val = m.expected_value.toFixed(2) + unit;
          }
          priceDisplay = `<span class="market-price" style="color:#7eb8da">${val}</span>`;
        } else {
          priceDisplay = `<span class="market-price">${(m.price * 100).toFixed(0)}&#162;</span>`;
        }

        row.innerHTML = `
          <span class="market-title">${m.title}</span>
          ${priceDisplay}
          <span class="market-change ${changeClass}">${sign}${m.daily_change_pct.toFixed(1)}%</span>
          <span class="market-exchange">${m.exchange}</span>
        `;
        container.appendChild(row);
      }

      document.getElementById('detailPanel').classList.add('open');
      document.getElementById('overlay').classList.add('open');
    }

    function closeDetail() {
      document.getElementById('detailPanel').classList.remove('open');
      document.getElementById('overlay').classList.remove('open');
    }

    async function refresh() {
      document.querySelector('.refresh-btn').textContent = 'Refreshing...';
      await fetch('/api/refresh', { method: 'POST' });
      await loadData();
      document.querySelector('.refresh-btn').textContent = 'Refresh Prices';
    }

    loadData();
  </script>
</body>
</html>
"""


ASSET_HTML = """\
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Canary — Asset Analysis</title>
  <style>
    * { margin: 0; padding: 0; box-sizing: border-box; }
    body {
      font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', system-ui, sans-serif;
      background: #0a0a0a; color: #e0e0e0;
    }

    /* Nav */
    .nav {
      display: flex; align-items: center; gap: 24px;
      padding: 16px 24px; border-bottom: 1px solid #1a1a1a;
    }
    .nav-brand { font-size: 20px; font-weight: 700; color: #fff; }
    .nav-link {
      color: #888; text-decoration: none; font-size: 14px;
      padding: 6px 12px; border-radius: 6px;
    }
    .nav-link:hover { color: #fff; background: #1a1a1a; }
    .nav-link.active { color: #fff; background: #222; }

    .page { padding: 24px; max-width: 1200px; margin: 0 auto; }

    /* Asset selector */
    .asset-tabs {
      display: flex; gap: 12px; margin-bottom: 24px;
    }
    .asset-tab {
      background: #111; border: 1px solid #222; border-radius: 8px;
      padding: 12px 20px; cursor: pointer; transition: all 0.2s;
    }
    .asset-tab:hover { border-color: #444; }
    .asset-tab.active { border-color: #4caf50; background: #0a2e1a; }
    .asset-ticker { font-size: 18px; font-weight: 700; color: #fff; }
    .asset-name { font-size: 12px; color: #888; margin-top: 2px; }

    /* Asset header */
    .asset-header {
      margin-bottom: 24px;
    }
    .asset-header h2 { font-size: 28px; color: #fff; margin-bottom: 4px; }
    .asset-header .desc { color: #888; font-size: 13px; }

    /* Factor exposure cards */
    .section-title {
      font-size: 14px; font-weight: 600; color: #888;
      text-transform: uppercase; letter-spacing: 1px;
      margin-bottom: 12px; margin-top: 32px;
    }
    .exposure-grid {
      display: grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
      gap: 12px;
    }
    .exposure-card {
      background: #111; border: 1px solid #222; border-radius: 10px;
      padding: 16px; cursor: pointer; transition: border-color 0.2s;
    }
    .exposure-card:hover { border-color: #444; }
    .exposure-top {
      display: flex; justify-content: space-between; align-items: center;
      margin-bottom: 8px;
    }
    .exposure-factor { font-size: 15px; font-weight: 600; color: #fff; }
    .exposure-rel {
      font-size: 11px; font-weight: 600; padding: 2px 8px;
      border-radius: 10px; text-transform: uppercase;
    }
    .rel-direct { background: #0a2e1a; color: #4caf50; }
    .rel-inverse { background: #2e0a0a; color: #f44336; }
    .rel-complex { background: #2e2a0a; color: #ffc107; }
    .exposure-signal {
      font-size: 20px; font-weight: 700; margin-bottom: 6px;
    }
    .exposure-explain {
      font-size: 12px; color: #777; line-height: 1.5;
    }
    .exposure-meta {
      font-size: 11px; color: #555; margin-top: 8px;
      display: flex; gap: 12px;
    }

    /* Impact summary */
    .impact-box {
      background: #111; border: 1px solid #222; border-radius: 10px;
      padding: 20px; margin-top: 24px;
    }
    .impact-title { font-size: 16px; font-weight: 600; color: #fff; margin-bottom: 12px; }
    .impact-row {
      display: flex; align-items: center; gap: 12px;
      padding: 8px 0; border-bottom: 1px solid #1a1a1a;
    }
    .impact-row:last-child { border-bottom: none; }
    .impact-factor { font-size: 13px; color: #ccc; width: 140px; }
    .impact-arrow { font-size: 16px; width: 30px; text-align: center; }
    .impact-signal { font-size: 13px; font-weight: 600; width: 80px; }
    .impact-impl { font-size: 12px; color: #888; flex: 1; }

    /* Markets panel */
    .markets-panel {
      background: #111; border: 1px solid #222; border-radius: 10px;
      padding: 20px; margin-top: 16px; display: none;
    }
    .markets-panel.open { display: block; }
    .markets-panel-title { font-size: 14px; font-weight: 600; color: #fff; margin-bottom: 12px; }
    .market-row {
      display: flex; justify-content: space-between; align-items: center;
      padding: 8px 0; border-bottom: 1px solid #1a1a1a;
    }
    .market-title { font-size: 12px; color: #ccc; flex: 1; margin-right: 12px; }
    .market-price { font-size: 12px; color: #888; width: 60px; text-align: right; }
    .market-change { font-size: 12px; font-weight: 600; width: 60px; text-align: right; }
  </style>
</head>
<body>
  <div class="nav">
    <span class="nav-brand">Canary</span>
    <a href="/" class="nav-link">Factors</a>
    <a href="/assets" class="nav-link active">Assets</a>
  </div>

  <div class="page">
    <div class="asset-tabs" id="assetTabs"></div>
    <div class="asset-header" id="assetHeader"></div>

    <div class="section-title">Factor Exposure</div>
    <div class="exposure-grid" id="exposureGrid"></div>

    <div class="impact-box" id="impactBox">
      <div class="impact-title">What PM signals mean for this asset today</div>
      <div id="impactRows"></div>
    </div>

    <div class="markets-panel" id="marketsPanel">
      <div class="markets-panel-title" id="marketsPanelTitle"></div>
      <div id="marketsList"></div>
    </div>
  </div>

  <script>
    const ASSETS = ASSET_CONFIG_PLACEHOLDER;
    let factorData = null;
    let currentAsset = null;

    async function init() {
      const resp = await fetch('/api/factors');
      factorData = await resp.json();

      // Render asset tabs
      const tabs = document.getElementById('assetTabs');
      for (const [ticker, config] of Object.entries(ASSETS)) {
        const tab = document.createElement('div');
        tab.className = 'asset-tab';
        tab.id = 'tab-' + ticker;
        tab.onclick = () => selectAsset(ticker);
        tab.innerHTML = `
          <div class="asset-ticker">${ticker}</div>
          <div class="asset-name">${config.name}</div>
        `;
        tabs.appendChild(tab);
      }

      // Select first asset
      selectAsset(Object.keys(ASSETS)[0]);
    }

    function selectAsset(ticker) {
      currentAsset = ticker;
      const config = ASSETS[ticker];

      // Update tab styles
      document.querySelectorAll('.asset-tab').forEach(t => t.classList.remove('active'));
      document.getElementById('tab-' + ticker).classList.add('active');

      // Header
      document.getElementById('assetHeader').innerHTML = `
        <h2>${ticker} <span style="color:#888;font-size:16px;font-weight:400">${config.name}</span></h2>
        <p class="desc">${config.description}</p>
      `;

      // Exposure cards
      const grid = document.getElementById('exposureGrid');
      grid.innerHTML = '';

      for (const [factorName, exposure] of Object.entries(config.factors)) {
        const fdata = factorData?.factors?.[factorName];
        const signal = fdata?.signal || {};
        const changeClass = signal.avg_change_pct > 0 ? 'change-up'
          : signal.avg_change_pct < 0 ? 'change-down' : 'change-flat';
        const sign = (signal.avg_change_pct || 0) > 0 ? '+' : '';
        const relClass = exposure.relationship === 'direct' ? 'rel-direct'
          : exposure.relationship === 'inverse' ? 'rel-inverse' : 'rel-complex';

        const card = document.createElement('div');
        card.className = 'exposure-card';
        card.onclick = () => showMarkets(factorName);
        card.innerHTML = `
          <div class="exposure-top">
            <span class="exposure-factor">${factorName}</span>
            <span class="exposure-rel ${relClass}">${exposure.relationship}</span>
          </div>
          <div class="exposure-signal ${changeClass}">
            ${sign}${(signal.avg_change_pct || 0).toFixed(2)}%
          </div>
          <div class="exposure-explain">${exposure.explanation}</div>
          <div class="exposure-meta">
            <span>${signal.n_markets || 0} markets</span>
            <span>${signal.n_up || 0}↑ ${signal.n_down || 0}↓</span>
          </div>
        `;
        grid.appendChild(card);
      }

      // Impact summary
      const rows = document.getElementById('impactRows');
      rows.innerHTML = '';
      for (const [factorName, exposure] of Object.entries(config.factors)) {
        const fdata = factorData?.factors?.[factorName];
        const signal = fdata?.signal || {};
        const change = signal.avg_change_pct || 0;

        let implication = '';
        let arrow = '';
        let arrowColor = '#888';

        if (Math.abs(change) < 0.5) {
          arrow = '—';
          implication = 'No significant signal';
        } else if (exposure.relationship === 'direct') {
          arrow = change > 0 ? '↑' : '↓';
          arrowColor = change > 0 ? '#4caf50' : '#f44336';
          implication = change > 0
            ? `${factorName} moving up → bullish for ${ticker}`
            : `${factorName} moving down → bearish for ${ticker}`;
        } else if (exposure.relationship === 'inverse') {
          arrow = change > 0 ? '↓' : '↑';
          arrowColor = change > 0 ? '#f44336' : '#4caf50';
          implication = change > 0
            ? `${factorName} moving up → bearish for ${ticker}`
            : `${factorName} moving down → bullish for ${ticker}`;
        } else {
          arrow = '⚡';
          arrowColor = '#ffc107';
          implication = `${factorName} moving — complex relationship, needs interpretation`;
        }

        const signalClass = change > 0 ? 'change-up' : change < 0 ? 'change-down' : 'change-flat';
        const signStr = change > 0 ? '+' : '';

        const row = document.createElement('div');
        row.className = 'impact-row';
        row.innerHTML = `
          <span class="impact-factor">${factorName}</span>
          <span class="impact-signal ${signalClass}">${signStr}${change.toFixed(2)}%</span>
          <span class="impact-arrow" style="color:${arrowColor}">${arrow}</span>
          <span class="impact-impl">${implication}</span>
        `;
        rows.appendChild(row);
      }

      // Close markets panel
      document.getElementById('marketsPanel').classList.remove('open');
    }

    function showMarkets(factorName) {
      const panel = document.getElementById('marketsPanel');
      const fdata = factorData?.factors?.[factorName];
      if (!fdata) return;

      document.getElementById('marketsPanelTitle').textContent =
        factorName + ' — Constituent Markets';

      const list = document.getElementById('marketsList');
      list.innerHTML = '';

      for (const m of fdata.markets) {
        const changeClass = m.daily_change > 0 ? 'change-up'
          : m.daily_change < 0 ? 'change-down' : 'change-flat';
        const sign = m.daily_change_pct > 0 ? '+' : '';

        let priceDisplay;
        if (m.is_bracket && m.expected_value !== undefined) {
          const unit = m.ev_unit || '';
          if (unit === '$') {
            const dec = m.expected_value < 100 ? 2 : 0;
            priceDisplay = unit + m.expected_value.toLocaleString(undefined, {
              minimumFractionDigits: dec, maximumFractionDigits: dec
            });
          } else {
            priceDisplay = m.expected_value.toFixed(2) + unit;
          }
        } else {
          priceDisplay = (m.price * 100).toFixed(0) + '¢';
        }

        const row = document.createElement('div');
        row.className = 'market-row';
        row.innerHTML = `
          <span class="market-title">${m.title}</span>
          <span class="market-price">${priceDisplay}</span>
          <span class="market-change ${changeClass}">${sign}${m.daily_change_pct.toFixed(1)}%</span>
        `;
        list.appendChild(row);
      }

      panel.classList.add('open');
    }

    init();
  </script>
</body>
</html>
"""


class DashboardHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/")

        if path == "" or path == "/":
            self._respond(200, "text/html", DASHBOARD_HTML)

        elif path == "/assets":
            # Inject asset config into the HTML
            asset_json = json.dumps(ASSETS, default=str)
            html = ASSET_HTML.replace("ASSET_CONFIG_PLACEHOLDER", asset_json)
            self._respond(200, "text/html", html)

        elif path == "/api/factors":
            data = get_cache()
            if not data:
                # First load — try reading from disk
                disk_path = Path(__file__).parent / "dashboard_data.json"
                if disk_path.exists():
                    with open(disk_path) as f:
                        data = json.load(f)
                    with _cache_lock:
                        global _cache
                        _cache = data
            self._respond(200, "application/json", json.dumps(data, default=str))

        elif path.startswith("/api/factors/"):
            factor_name = path.split("/api/factors/", 1)[1]
            data = get_cache()
            factor = data.get("factors", {}).get(factor_name)
            if factor:
                self._respond(200, "application/json", json.dumps(factor, default=str))
            else:
                self._respond(404, "application/json",
                              json.dumps({"error": f"Factor '{factor_name}' not found"}))
        else:
            self._respond(404, "text/plain", "Not found")

    def do_POST(self):
        if self.path.rstrip("/") == "/api/refresh":
            # Run refresh in background
            threading.Thread(target=refresh_cache, daemon=True).start()
            self._respond(200, "application/json",
                          json.dumps({"status": "refreshing"}))
        else:
            self._respond(404, "text/plain", "Not found")

    def _respond(self, code: int, content_type: str, body: str):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, format, *args):
        # Suppress default logging noise
        pass


def main():
    port = 8420

    # Initial data load
    print("Loading initial dashboard data...")
    disk_path = Path(__file__).parent / "dashboard_data.json"
    if disk_path.exists():
        with open(disk_path) as f:
            global _cache
            _cache = json.load(f)
        print(f"  Loaded cached data from {disk_path}")
    else:
        print("  No cached data found. Fetching live prices...")
        refresh_cache()

    server = HTTPServer(("", port), DashboardHandler)
    print(f"\n  Dashboard running at http://localhost:{port}")
    print(f"  API at http://localhost:{port}/api/factors")
    print(f"  Press Ctrl+C to stop.\n")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
        server.server_close()


if __name__ == "__main__":
    main()
