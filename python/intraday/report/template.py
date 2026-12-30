"""The report page: one self-contained HTML file (the chart library loads from a CDN)."""
from __future__ import annotations

import html
import json

LIBRARY = "https://cdn.jsdelivr.net/npm/lightweight-charts@4.2.0/dist/lightweight-charts.standalone.production.js"

PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<script src="__LIBRARY__"></script>
<style>
  :root { --bg:#ffffff; --panel:#f6f7f9; --text:#1d2330; --muted:#5d6675; --line:#dde1e7; --accent:#2f5fa7;
          --up:#2b7a5f; --down:#b8483d; --stop:#c27a1a; --vwap:#7a4fb0; }
  @media (prefers-color-scheme: dark) {
    :root { --bg:#14171c; --panel:#1c2027; --text:#e6e9ee; --muted:#9aa3b1; --line:#2c323c; --accent:#7ea6e6;
            --up:#55b38f; --down:#e07166; --stop:#e0a04a; --vwap:#b08be0; }
  }
  * { box-sizing:border-box; }
  body { margin:0; font:14px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif; background:var(--bg); color:var(--text); }
  header { padding:18px 22px 6px; }
  h1 { font-size:19px; margin:0 0 2px; font-weight:600; }
  .sub { color:var(--muted); font-size:13px; }
  .cards { display:flex; flex-wrap:wrap; gap:10px; padding:10px 22px; }
  .card { background:var(--panel); border-radius:8px; padding:8px 12px; min-width:110px; }
  .card .k { color:var(--muted); font-size:12px; }
  .card .v { font-size:17px; font-weight:600; font-variant-numeric:tabular-nums; }
  section { padding:6px 22px 14px; }
  h2 { font-size:14px; font-weight:600; margin:8px 0; color:var(--muted); text-transform:uppercase; letter-spacing:.04em; }
  #equity { height:200px; }
  .grid { display:grid; grid-template-columns:minmax(360px, 44%) 1fr; gap:16px; }
  @media (max-width: 900px) { .grid { grid-template-columns:1fr; } }
  .tablewrap { max-height:520px; overflow:auto; border:1px solid var(--line); border-radius:8px; }
  table { border-collapse:collapse; width:100%; font-size:12.5px; font-variant-numeric:tabular-nums; }
  th, td { padding:4px 6px; text-align:right; border-bottom:1px solid var(--line); white-space:nowrap; }
  th { position:sticky; top:0; background:var(--panel); color:var(--muted); font-weight:500; }
  td.l, th.l { text-align:left; }
  tr.row { cursor:pointer; }
  tr.row:hover { background:var(--panel); }
  tr.sel { background:color-mix(in srgb, var(--accent) 16%, transparent); }
  .pos { color:var(--up); } .neg { color:var(--down); }
  #chart { height:520px; border:1px solid var(--line); border-radius:8px; }
  #charttitle { margin:0 0 6px; font-weight:600; }
  .legend { display:flex; flex-wrap:wrap; gap:14px; color:var(--muted); font-size:12px; margin:6px 0 0; }
  .sw { display:inline-block; width:18px; height:0; border-top:2px solid; vertical-align:middle; margin-right:5px; }
  input { font:inherit; padding:5px 8px; border:1px solid var(--line); border-radius:6px; background:var(--bg); color:var(--text); width:100%; margin-bottom:8px; }
  .empty { color:var(--muted); padding:40px; text-align:center; }
</style>
</head>
<body>
<header>
  <h1 id="title"></h1>
  <div class="sub" id="subtitle"></div>
</header>
<div class="cards" id="cards"></div>
<section>
  <h2>Equity</h2>
  <div id="equity"></div>
</section>
<section class="grid">
  <div>
    <h2>Trades</h2>
    <input id="filter" placeholder="Filter: symbol, date or exit reason">
    <div class="tablewrap"><table id="trades"></table></div>
  </div>
  <div>
    <h2>Chart</h2>
    <div id="charttitle">Click a trade</div>
    <div id="chart"></div>
    <div class="legend">
      <span><span class="sw" style="border-color:var(--vwap)"></span>VWAP</span>
      <span><span class="sw" style="border-color:var(--muted); border-top-style:dotted"></span>Opening range (15 min)</span>
      <span><span class="sw" style="border-color:var(--muted); border-top-style:dashed"></span>Previous close</span>
      <span><span class="sw" style="border-color:var(--stop); border-top-style:dashed"></span>Stop while in the trade</span>
      <span>▲ buy &nbsp; ▼ sell (label: why) &nbsp; hollow candle = up minute, filled = down</span>
    </div>
  </div>
</section>
<script id="data" type="application/json">__DATA__</script>
<script>
const D = JSON.parse(document.getElementById("data").textContent);
const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
const fmt = (x, d=2) => x === null || x === undefined ? "–" : Number(x).toLocaleString(undefined, {minimumFractionDigits:d, maximumFractionDigits:d});
const pct = x => x === null || x === undefined ? "–" : (x*100).toFixed(2) + "%";
const hhmm = s => new Date(s*1000).toISOString().slice(11,16);

document.getElementById("title").textContent = D.title;
document.getElementById("subtitle").textContent =
  (D.kind === "backtest" ? "Backtest" : "Live journal") + (D.first ? `, ${D.first} to ${D.last}` : "") +
  (D.capital ? `, capital ${fmt(D.capital, 0)} USD` : "") + ". Times are New York.";

const S = D.summary || {};
const cards = [["Sessions", S.sessions], ["Round trips", S.round_trips], ["Return after costs", pct(S.total_return)],
  ["Win rate", S.win_rate == null ? "–" : (S.win_rate*100).toFixed(0)+"%"], ["Profit factor", S.profit_factor == null ? "–" : fmt(S.profit_factor)],
  ["Max drawdown", pct(S.max_drawdown)], ["Commission", S.commission == null ? "–" : fmt(S.commission)+" $"]];
document.getElementById("cards").innerHTML = cards.filter(c => c[1] !== undefined)
  .map(([k, v]) => `<div class="card"><div class="k">${k}</div><div class="v">${v ?? "–"}</div></div>`).join("");

function baseOptions(el) {
  return { width: el.clientWidth, height: el.clientHeight,
    layout: { background: { color: "transparent" }, textColor: css("--muted"), fontSize: 11 },
    grid: { vertLines: { color: css("--line") }, horzLines: { color: css("--line") } },
    rightPriceScale: { borderColor: css("--line") },
    timeScale: { borderColor: css("--line"), timeVisible: true, secondsVisible: false },
    crosshair: { mode: 0 } };
}

const eqEl = document.getElementById("equity");
if (D.equity.length) {
  const opts = baseOptions(eqEl);
  opts.timeScale.minBarSpacing = 0.05;                  // let fitContent show every session
  const eq = LightweightCharts.createChart(eqEl, opts);
  const s = eq.addLineSeries({ color: css("--accent"), lineWidth: 2, priceLineVisible: false });
  s.setData(D.equity.map(([t, v]) => ({ time: t, value: v })));
  if (D.capital) s.createPriceLine({ price: D.capital, color: css("--muted"), lineStyle: 2, lineWidth: 1, title: "start" });
  eq.timeScale().fitContent();
  new ResizeObserver(() => eq.applyOptions({ width: eqEl.clientWidth })).observe(eqEl);
} else { eqEl.innerHTML = '<div class="empty">No equity data</div>'; }

const tbl = document.getElementById("trades");
function renderTable(filter) {
  const f = (filter || "").toLowerCase();
  const rows = D.trades.filter(t => !f || `${t.symbol} ${t.day} ${t.reason}`.toLowerCase().includes(f));
  tbl.innerHTML = `<tr><th class="l">Day</th><th class="l">Symbol</th><th>In</th><th>Out</th><th>Entry</th><th>Exit</th><th>P&L $</th><th>%</th><th class="l">Exit</th></tr>` +
    rows.map(t => `<tr class="row" data-id="${t.id}"><td class="l">${t.day}</td><td class="l">${t.symbol}</td><td>${hhmm(t.entry)}</td><td>${hhmm(t.exit)}</td>` +
      `<td>${fmt(t.entry_price)}</td><td>${fmt(t.exit_price)}</td><td class="${t.pnl >= 0 ? "pos" : "neg"}">${fmt(t.pnl)}</td>` +
      `<td class="${t.pnl >= 0 ? "pos" : "neg"}">${fmt(t.ret)}</td><td class="l">${t.reason}</td></tr>`).join("");
  tbl.querySelectorAll("tr.row").forEach(r => r.onclick = () => show(+r.dataset.id));
}
document.getElementById("filter").oninput = e => renderTable(e.target.value);
renderTable("");

const chEl = document.getElementById("chart");
let chart = null;
function show(id) {
  const t = D.trades.find(x => x.id === id);
  tbl.querySelectorAll("tr.row").forEach(r => r.classList.toggle("sel", +r.dataset.id === id));
  const c = D.charts[t.key];
  document.getElementById("charttitle").textContent =
    `${t.symbol}, ${t.day}: ${t.direction > 0 ? "long" : "short"} ${t.qty} shares, ${fmt(t.entry_price)} → ${fmt(t.exit_price)} (${t.reason}), ${t.pnl >= 0 ? "+" : ""}${fmt(t.pnl)} $`;
  if (chart) { chart.remove(); chart = null; }
  if (!c) { chEl.innerHTML = '<div class="empty">No bars stored for this session</div>'; return; }
  chEl.innerHTML = "";
  chart = LightweightCharts.createChart(chEl, baseOptions(chEl));
  const candles = chart.addCandlestickSeries({ upColor: "rgba(0,0,0,0)", downColor: css("--down"),
    borderUpColor: css("--up"), borderDownColor: css("--down"), wickUpColor: css("--up"), wickDownColor: css("--down"),
    priceLineVisible: false });
  candles.setData(c.candles.map(([time, open, high, low, close]) => ({ time, open, high, low, close })));
  const vw = chart.addLineSeries({ color: css("--vwap"), lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
  vw.setData(c.vwap.map(([time, value]) => ({ time, value })));
  const level = (price, color, style, title) => price === null ? null : candles.createPriceLine({ price, color, lineStyle: style, lineWidth: 1, axisLabelVisible: true, title });
  level(c.or_high, css("--muted"), 1, "range high"); level(c.or_low, css("--muted"), 1, "range low");
  level(c.prev_close, css("--muted"), 2, "prev close");
  if (t.stop !== null) {
    const st = chart.addLineSeries({ color: css("--stop"), lineWidth: 1, lineStyle: 2, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
    st.setData(c.candles.filter(b => b[0] >= t.entry && b[0] <= t.exit).map(b => ({ time: b[0], value: t.stop })));
  }
  const markers = c.fills.map(f => ({ time: f.time, position: f.side > 0 ? "belowBar" : "aboveBar",
    color: f.reason === "entry" ? css("--accent") : (f.reason === "stop" ? css("--stop") : css("--muted")),
    shape: f.side > 0 ? "arrowUp" : "arrowDown",
    text: `${f.side > 0 ? "buy" : "sell"} ${f.qty} @ ${fmt(f.price)}${f.reason === "entry" ? "" : " (" + f.reason + ")"}` }))
    .sort((a, b) => a.time - b.time);
  candles.setMarkers(markers);
  chart.timeScale().fitContent();
  new ResizeObserver(() => chart && chart.applyOptions({ width: chEl.clientWidth })).observe(chEl);
}
if (D.trades.length) show(D.trades[0].id); else chEl.innerHTML = '<div class="empty">No trades</div>';
</script>
</body>
</html>
"""


def render(data: dict) -> str:
    """The full page for one report's data (see report.build)."""
    payload = json.dumps(data, separators=(",", ":"), allow_nan=False).replace("</", "<\\/")
    return (PAGE.replace("__TITLE__", html.escape(data.get("title", "Report")))
                .replace("__LIBRARY__", LIBRARY).replace("__DATA__", payload))
