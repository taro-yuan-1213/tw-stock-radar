"use strict";
const $ = (s) => document.querySelector(s);
let stocks = [], events = {}, watch = new Set(JSON.parse(localStorage.getItem("watch") || "[]"));

const fmt = (v, d = 2) => v == null ? "—" : Number(v).toLocaleString("zh-TW", {maximumFractionDigits: d, minimumFractionDigits: 0});
const lots = (v) => v == null ? "—" : fmt(Math.round(v / 1000), 0);
const cls = (v) => v == null ? "" : v > 0 ? "up" : v < 0 ? "down" : "";
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));

function saveWatch(){ localStorage.setItem("watch", JSON.stringify([...watch])); }
function toggleWatch(code){
  watch.has(code) ? watch.delete(code) : watch.add(code);
  saveWatch(); renderAll();
}

const COLUMNS = [
  ["", s => `<button class="star ${watch.has(s.code) ? "on" : ""}" data-star="${s.code}" title="自選股">★</button>`],
  ["代號", s => esc(s.code)],
  ["名稱", s => esc(s.name)],
  ["市場", s => s.market === "TWSE" ? "上市" : "上櫃"],
  ["收盤", s => fmt(s.close)],
  ["漲跌%", s => `<span class="${cls(s.changePct)}">${s.changePct == null ? "—" : (s.changePct > 0 ? "+" : "") + fmt(s.changePct)}</span>`],
  ["成交金額(億)", s => fmt((s.value || 0) / 1e8, 1)],
  ["量比", s => fmt(s.volRatio)],
  ["法人買賣超(張)", s => `<span class="${cls(s.total)}">${lots(s.total)}</span>`],
  ["法人連買天", s => s.instiStreak ?? "—"],
  ["本益比", s => fmt(s.pe, 1)],
  ["殖利率%", s => fmt(s.yield)],
  ["營收年增%", s => `<span class="${cls(s.revenueYoY)}">${fmt(s.revenueYoY, 1)}</span>`],
];

function renderTable(el, rows){
  el.innerHTML = "<thead><tr>" + COLUMNS.map(c => `<th>${c[0]}</th>`).join("") + "</tr></thead><tbody>" +
    rows.map(s => `<tr data-code="${s.code}">` + COLUMNS.map(c => `<td>${c[1](s)}</td>`).join("") + "</tr>").join("") +
    "</tbody>";
  el.querySelectorAll("[data-star]").forEach(b => b.addEventListener("click", e => {
    e.stopPropagation(); toggleWatch(b.dataset.star);
  }));
  el.querySelectorAll("tbody tr").forEach(tr => tr.addEventListener("click", () => showDetail(tr.dataset.code)));
}

const CONDITIONS = [
  ["法人連買 ≥ 3 天", s => s.instiStreak >= 3],
  ["法人連賣 ≥ 3 天", s => s.instiStreak <= -3],
  ["量比 ≥ 2", s => s.volRatio >= 2],
  ["站上 MA60", s => s.close != null && s.ma60 != null && s.close > s.ma60],
  ["跌破 MA60", s => s.close != null && s.ma60 != null && s.close < s.ma60],
  ["殖利率 ≥ 5%", s => s.yield >= 5],
  ["本益比 ≤ 15", s => s.pe != null && s.pe > 0 && s.pe <= 15],
  ["營收年增 ≥ 20%", s => s.revenueYoY >= 20],
  ["融資增加", s => s.marginChange > 0],
  ["融資減少", s => s.marginChange < 0],
  ["近 20 日漲幅 ≥ 10%", s => s.ret20 >= 10],
  ["近 20 日跌幅 ≥ 10%", s => s.ret20 <= -10],
];

function renderScreen(){
  const active = [...document.querySelectorAll("#conditions input:checked")].map(i => CONDITIONS[+i.value][1]);
  const rows = stocks.filter(s => active.every(f => f(s))).slice(0, 100);
  $("#screenCount").textContent = active.length
    ? `符合 ${stocks.filter(s => active.every(f => f(s))).length} 檔，顯示成交金額前 ${rows.length} 檔`
    : "勾選條件開始篩選（可組合）。";
  renderTable($("#screenTable"), active.length ? rows : []);
}

function renderRank(){
  const q = $("#search").value.trim();
  const key = $("#rankSort").value;
  let rows = stocks.filter(s => !q || s.code.includes(q) || s.name.includes(q));
  rows = [...rows].sort((a, b) => (b[key] ?? -Infinity) - (a[key] ?? -Infinity)).slice(0, 100);
  renderTable($("#rankTable"), rows);
}

function renderWatch(){
  renderTable($("#watchTable"), stocks.filter(s => watch.has(s.code)));
}

function renderEvents(){
  const group = (title, items, text) => `
    <div class="eventgroup"><h3>${title}（${items.length}）</h3>
    <div class="chips">${items.slice(0, 60).map(e =>
      `<span class="chip" data-code="${esc(e.code)}">${esc(e.code)} ${esc(e.name)} ${esc(text(e))}</span>`).join("")}
    </div></div>`;
  $("#events").innerHTML =
    group("除權息預告", events.exDividend || [], e => e.date) +
    group("注意股", events.attention || [], () => "") +
    group("處置股", events.disposition || [], e => e.period);
  document.querySelectorAll("#events .chip").forEach(c =>
    c.addEventListener("click", () => showDetail(c.dataset.code)));
}

function renderAll(){ renderRank(); renderScreen(); renderWatch(); }

async function showDetail(code){
  const s = stocks.find(x => x.code === code);
  const detail = $("#detail");
  detail.hidden = false;
  $("#detailTitle").textContent = s ? `${s.code} ${s.name}` : code;
  $("#detailStats").innerHTML = s ? [
    ["收盤", fmt(s.close)], ["漲跌%", fmt(s.changePct)], ["MA20", fmt(s.ma20)],
    ["MA60", fmt(s.ma60)], ["250 日高", fmt(s.high250)], ["250 日低", fmt(s.low250)],
    ["法人買賣超(張)", lots(s.total)], ["融資餘額(張)", fmt(s.marginBalance, 0)],
  ].map(([l, v]) => `<div class="card"><div class="label">${l}</div><div class="value">${v}</div></div>`).join("") : "";
  detail.scrollIntoView({behavior: "smooth"});
  try {
    const h = await (await fetch(`data/public/history/${code}.json`)).json();
    drawChart(h);
  } catch { /* history unavailable */ }
}

function drawChart(h){
  const cv = $("#chart"), ctx = cv.getContext("2d");
  const W = cv.width, H = cv.height, pad = 36, volH = 60;
  ctx.clearRect(0, 0, W, H);
  const closes = h.close, vols = h.volume;
  const valid = closes.filter(v => v != null);
  if (!valid.length) return;
  let min = Math.min(...valid), max = Math.max(...valid);
  const span = (max - min) || 1; min -= span * .05; max += span * .05;
  const x = i => pad + i * (W - pad * 2) / (closes.length - 1);
  const y = v => 10 + (max - v) / (max - min) * (H - volH - 30);
  const ma = (days) => closes.map((_, i) => i + 1 >= days
    ? closes.slice(i + 1 - days, i + 1).reduce((a, b) => a + (b || 0), 0) / days : null);
  const line = (series, color, width = 1.6) => {
    ctx.strokeStyle = color; ctx.lineWidth = width; ctx.beginPath();
    let started = false;
    series.forEach((v, i) => {
      if (v == null) return;
      started ? ctx.lineTo(x(i), y(v)) : ctx.moveTo(x(i), y(v));
      started = true;
    });
    ctx.stroke();
  };
  const maxVol = Math.max(...vols.filter(v => v != null), 1);
  ctx.fillStyle = "#3a4a6b";
  vols.forEach((v, i) => {
    if (v == null) return;
    const bh = v / maxVol * volH;
    ctx.fillRect(x(i) - 1, H - 18 - bh, 2, bh);
  });
  line(ma(60), "#7c8db0", 1.2);
  line(ma(20), "#f2b04e", 1.2);
  line(closes, "#e8edf5", 1.8);
  ctx.fillStyle = "#93a1b5"; ctx.font = "12px sans-serif";
  ctx.fillText(fmt(max), 2, 16);
  ctx.fillText(fmt(min), 2, H - volH - 22);
  ctx.fillText(h.dates[0], pad, H - 4);
  const last = h.dates[h.dates.length - 1];
  ctx.fillText(last, W - pad - ctx.measureText(last).width, H - 4);
}

async function init(){
  const [meta, market, stockData, eventData] = await Promise.all([
    fetch("data/public/meta.json").then(r => r.json()),
    fetch("data/public/market.json").then(r => r.json()),
    fetch("data/public/stocks.json").then(r => r.json()),
    fetch("data/public/events.json").then(r => r.json()),
  ]);
  stocks = stockData; events = eventData;
  $("#meta").textContent =
    `資料日期 ${meta.latestDate}｜近 ${meta.tradingDays} 個交易日｜${meta.stockCount} 檔上市櫃股票與 ETF｜來源：TWSE / TPEx 官方盤後報表`;
  const taiex = market.taiex[market.taiex.length - 1] || {};
  const up = stocks.filter(s => s.changePct > 0).length;
  const down = stocks.filter(s => s.changePct < 0).length;
  const totalValue = stocks.reduce((a, s) => a + (s.value || 0), 0) / 1e8;
  const instiTotal = stocks.reduce((a, s) => a + (s.total || 0), 0) / 1000;
  $("#marketCards").innerHTML = [
    ["加權指數", fmt(taiex.close), `<span class="${cls(taiex.changePct)}">${fmt(taiex.changePct)}%</span>`],
    ["上漲 / 下跌家數", `${up} / ${down}`, ""],
    ["上市櫃成交金額", `${fmt(totalValue, 0)} 億`, ""],
    ["三大法人買賣超", `${fmt(Math.round(instiTotal), 0)} 張`, ""],
  ].map(([l, v, sub]) => `<div class="card"><div class="label">${l}</div><div class="value">${v} ${sub}</div></div>`).join("");

  $("#conditions").innerHTML = CONDITIONS.map(([label], i) =>
    `<label><input type="checkbox" value="${i}"> ${label}</label>`).join("");
  document.querySelectorAll("#conditions input").forEach(i => i.addEventListener("change", renderScreen));
  $("#search").addEventListener("input", renderRank);
  $("#rankSort").addEventListener("change", renderRank);
  document.querySelectorAll(".tabs button").forEach(b => b.addEventListener("click", () => {
    document.querySelectorAll(".tabs button").forEach(x => x.classList.toggle("active", x === b));
    document.querySelectorAll(".tab").forEach(t => t.classList.toggle("active", t.id === "tab-" + b.dataset.tab));
  }));
  $("#detailClose").addEventListener("click", () => $("#detail").hidden = true);
  renderAll(); renderEvents();
}
init();
