# 台股盤後雷達

公開分享的台股盤後資料整理與篩選工具：市場總覽、成交排行、條件篩選、自選股（瀏覽器本機儲存）、個股 K 線與事件雷達。

網站：https://taro-yuan-1213.github.io/tw-stock-radar/

## 資料

- 來源：臺灣證券交易所（TWSE）與證券櫃檯買賣中心（TPEx）官方盤後報表。
- 範圍：上市與上櫃普通股、ETF，近 250 個交易日行情、三大法人、融資融券與估值。
- 價格為原始價格，未還原權息；除權息日可能出現跳空。
- 本站不提供即時報價、買賣建議、目標價或個人化投資建議。

## 架構

- `index.html`、`assets/`：靜態前端（GitHub Pages）。
- `data/public/`：正規化後的公開 JSON（市場、個股快照、個股歷史、事件）。
- `scripts/backfill_history.py`：逐交易日抓取官方全市場報表（原始資料不進版控）。
- `scripts/normalize.py`：把原始快照正規化為 `data/public/`。
- `docs/`：資料來源驗證與歷史資料評估報告。

## 開發

```bash
python3 scripts/backfill_history.py   # 補齊歷史原始資料（本機私有）
python3 scripts/normalize.py          # 產生 data/public/
python3 -m http.server 8765           # 本機預覽
```
