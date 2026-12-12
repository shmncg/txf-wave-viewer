# AGENTS.md — Cross-Agent Project Guide (Gemini Antigravity & OpenAI Codex)

本檔案為 **Gemini（Antigravity）** 與 **OpenAI Codex（CLI / App / Cloud）** 共用的專案開發憲法與交接規範。無論由哪一個 AI 接手工作，請務必遵守以下規則。

---

## 1. 開始作業前（Session Start Protocol）
1. **先讀交接狀態**：開始任何修改前，請先閱讀根目錄的 `HANDOFF.md`，掌握目前最新進度、架構決策、已知注意事項與待辦事項。
2. **同步遠端資料排程**：本專案的 `.github/workflows/pages.yml` 會於交易日定時自動更新 `static/seed_history.json` 並推送到 `main`。推送任何本地修改前，請先執行 `git pull --rebase origin main`。

---

## 2. 專案核心架構與雙引擎同步鐵律
本專案為免券商 API 金鑰的「**台指近全（日＋夜全盤）＋ 台指近（純日盤）**」極簡即時 K 線與波浪定位系統，同時運行於兩種環境：
- **本機完整版**：`app.py` (FastAPI + WebSocket + 期交所即時輪詢) + `wave_analyzer.py` (Python 波浪引擎) + `static/index.html`
- **雲端靜態版 (GitHub Pages)**：`static/index.html` + `static/cloud_engine.js` (瀏覽器端直接拉取 `seed_history.json` 並即時輪詢 CORS 端點)

### ⚠️ 修改程式碼時必須嚴格遵守的 4 條鐵律
1. **Python 與 JS 雙引擎等價同步**：
   - `wave_analyzer.py` 與 `static/cloud_engine.js` 實作了**完全對稱的 ATR、ZigZag 轉折、1-5 推動浪、四大 ABC（含奔跑型）、雙粒度（標準/精細）、5 小波竭盡偵測與 Step 1→2→3 進場狀態機**。
   - **只要修改任一邊的波浪或進場邏輯，必須同步更新另一邊**，不可讓本機版與線上 GitHub Pages 版算出的波浪不一致。
2. **破除瀏覽器快取**：
   - 每次修改 `static/cloud_engine.js`，必須同步遞增 `static/index.html` 中 `<script src="./cloud_engine.js?v=...">` 的版號參數。
3. **保留雙市場模式 (`full` / `day`)**：
   - `full`（台指近全）：涵蓋日盤＋夜盤全時段。
   - `day`（台指近）：嚴格過濾純日盤 `08:45~13:45`（`is_day_session_bar` / `isDaySessionBar`），且保留 `compute_atr_series` 的「跨盤跳空缺口剔除」邏輯，不可讓隔夜大跳空膨脹早盤分 K 的 ATR。
4. **保留使用者已定案的極簡與交易規則（不可擅自改壞）**：
   - **免金鑰**：不可引入需使用者註冊付費或券商私密金鑰才能啟動的強制依賴。
   - **台股視覺習慣**：紅漲（`#ff3b30`）綠跌（`#00c853`）；查價列與波浪狀態列置於圖表上方獨立橫條（`.subbar`），**不可浮動遮擋 K 棒**。
   - **多空與週期規則**：`日K` 僅作背景參考（不限制 `60分K` 多空方向）；`Step 1→2→3` 進場順序固定鎖定 `標準` 粒度（只看 `2浪尾 / B浪尾 / C浪尾・奔跑型`）；圖上只畫 `待突破/觸發` 與 `失效防守` **2 條水平線**（不畫目標滿足價）。

---

## 3. 常用指令與驗證方式
- **啟動本機伺服器**：`python -m uvicorn app:app --host 127.0.0.1 --port 8000`
- **驗證波浪引擎（無須啟動瀏覽器）**：
  - 檢查 Python 模組可正常計算 `full` / `day` 三週期及 `standard` / `fine` 雙粒度。
- **增量累加歷史基底**：`python scripts/build_seed.py`（會保留 `static/seed_history.json` 中既有之期交所 30 日分 K 並累加最新資料）。
- **回補近 30 日期交所官方逐筆分 K**：`python scripts/backfill_taifex_30d.py`。

---

## 4. 結束作業與交接規範（Handoff Protocol）
每次完成功能開發、錯誤修復或架構調整後，請依序完成：
1. 驗證修改後的程式在本機與資料測試皆可正常執行。
2. 更新 `HANDOFF.md` 頂部的「交接摘要與最新紀錄」（註記時間、執行 Agent 為 Gemini 或 Codex、改動檔案、驗證結果與建議後續）。
3. 執行 `git pull --rebase origin main` 後提交並推送到 `origin/main`（推送後 `.github/workflows/pages.yml` 會自動更新線上看盤網址），確保下一個 AI 工具（無論本機或雲端）能無縫接手。
