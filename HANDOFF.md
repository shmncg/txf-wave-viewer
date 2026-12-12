# HANDOFF.md — Gemini ↔ Codex 雙 AI 即時交接狀態本

> **最後更新時間**：2026-12-12 12:33 (UTC+8)
>
> **最後經手 Agent**：Codex
>
> **GitHub 儲存庫**：`https://github.com/shmncg/txf-wave-viewer`（分支：`main`）  
> **線上看盤網址（GitHub Pages）**：
> - 台指近全（含夜盤）：`https://shmncg.github.io/txf-wave-viewer/?mode=full`
> - 台指近（純日盤）：`https://shmncg.github.io/txf-wave-viewer/?mode=day`

---

## 1. 目前完成狀態總覽（接手必讀）

| 階段／功能模組 | 狀態 | 核心檔案 | 備註 |
| :--- | :---: | :--- | :--- |
| **第三階段：歷史回放與波浪判斷驗證** | ✅ 第一版 | [STAGE3_SPEC.md](./STAGE3_SPEC.md)、[操作說明](./README.md#歷史回放與比較) | 兩市場共用固定 5 分 K 步進，按比較才揭露後續浪位與訊號。 |
| **第一階段：極簡即時看盤** | ✅ 完成 | [SPEC.md](./SPEC.md), [EXECUTION.md](./EXECUTION.md), [app.py](./app.py), [static/index.html](./static/index.html) | 紅漲綠跌、5分/60分/日K 切換、`MA5/MA20`、成交量、期交所每秒半即時 WebSocket 推播、支援 `start.bat` 一鍵啟動與 `file://` 直開自動連本機後端。 |
| **第二階段：ATR 波浪＋進場順序** | ✅ 完成 | [STAGE2_SPEC.md](./STAGE2_SPEC.md), [STAGE2_EXECUTION.md](./STAGE2_EXECUTION.md), [wave_analyzer.py](./wave_analyzer.py) | 透過 `/grill-me` 對焦定案：`日K` 不鎖方向、`60分K` 抓三大轉折區（2浪尾/B浪尾/C浪尾）、`5分K` 抓小 1-2-3 突破、`Step 1➔2➔3` 狀態列、僅標 `待突破/觸發` 與 `失效防守` 兩線、`[波浪]` 開關。 |
| **雲端無伺服器看盤網址** | ✅ 完成 | [static/cloud_engine.js](./static/cloud_engine.js), [.github/workflows/pages.yml](./.github/workflows/pages.yml) | 不開電腦也能看盤。每 2.5 秒向鉅亨網 CORS 端點拉取即時分 K 與報價，於瀏覽器執行完整波浪計算。 |
| **日 K 趨勢與 ABC 候選** | ✅ 完成 | [wave_analyzer.py](./wave_analyzer.py)、[static/cloud_engine.js](./static/cloud_engine.js)、[static/index.html](./static/index.html) | 日 K 均線趨勢與波浪分開顯示，列出 C 點確認狀態、奔跑型失效價及 60 分 K 細分。 |
| **雙市場切換 (`台指近全` / `台指近`)** | ✅ 完成 | [app.py](./app.py), [static/cloud_engine.js](./static/cloud_engine.js), [static/index.html](./static/index.html) | 左上角一鍵切換並同步 URL `?mode=full` / `?mode=day`。`台指近` 嚴格過濾純日盤 `08:45~13:45`、日 K 接 FinMind 官方純日盤、夜盤時段鎖定日盤收盤不跳動。 |
| **30 日期交所分 K 回補＋每日自動累加** | ✅ 完成 | [scripts/backfill_taifex_30d.py](./scripts/backfill_taifex_30d.py), [scripts/build_seed.py](./scripts/build_seed.py), [static/seed_history.json](./static/seed_history.json) | 已將 `5分K` 擴充至 ~7,000 根（全盤）／1,794 根（純日盤），Actions 每日排程自動累積寫回。 |
| **跨盤跳空 ATR 修正＋`[標準\|精細]`＋5小波偵測** | ✅ 完成 | [wave_analyzer.py](./wave_analyzer.py), [static/cloud_engine.js](./static/cloud_engine.js), [static/index.html](./static/index.html) | 修掉隔夜大跳空導致早盤波段被吞噬的問題；新增 `[標準\|精細]` 切換（`精細` 可展開 `小1~小5`）；狀態列新增 `⚠ 內含5小波(5-5末・防反轉)` 警示。 |
| **Gemini ↔ Codex 雙 AI 互通機制** | ✅ 完成 | [AGENTS.md](./AGENTS.md), [HANDOFF.md](./HANDOFF.md), [.agents/skills/handoff-sync/SKILL.md](./.agents/skills/handoff-sync/SKILL.md) | 兩邊原生共用規則、狀態與技能流程。 |

---

## 2. 使用者已拍板的關鍵設計偏好（請勿任意推翻）
- **極簡優先**：畫面上只保留核心控制按鈕，不加複雜指標選單或大量參數面板。
- **不遮擋 K 線**：查價列與波浪狀態列已移至圖表上方獨立橫條 `.subbar`，絕不重疊覆蓋在圖表內。
- **多空雙向**：不做「日 K 多就禁止 60 分 K 空」的限制。
- **出場自行判斷**：圖表只標「突破觸發價」與「失效防守價」，**不畫目標滿足價**。
- **無須申請金鑰**：所有功能必須在免開戶、免填 API Key 的公開端點下正常運作。

---

## 3. 目前已知需要注意的細節
1. **雙端同步**：若修改 `wave_analyzer.py`，務必同步將等價邏輯更新到 `static/cloud_engine.js`，並更新 `static/index.html` 的 `cloud_engine.js?v=...` 版本號。
2. **遠端自動 Commit**：GitHub Actions 排程 (`pages.yml`) 會在平日 UTC `06:05` 與 `22:05` 自動提交 `static/seed_history.json` 到 `main`，推送前請先 `git pull --rebase origin main`。
3. **本機背景伺服器**：開發測試時若本機 `127.0.0.1:8000` 有開啟舊的 uvicorn 行程，改完 `app.py` / `wave_analyzer.py` 記得重啟才會生效。

---

## 4. 可延伸的下一步方向（待使用者決定）
- **後續方向**：依 [第三階段第 5 節](./STAGE3_SPEC.md) 考慮固定觀察窗的重繪率與進場成效統計。需要查證舊版實際畫面時另存即時快照，走勢推演仍是選配。
- 若使用者後續想為「`5分K` 精細子浪」或「奔跑型 ABC」加入音效／瀏覽器桌面推播通知（Step 3 觸發時提醒）。
- 若使用者想調整 `標準` / `精細` 的 ATR 倍數靈敏度。

---

## 5. 交接紀錄 Log（最新在最上）

### [2026-12-12 12:33] Codex ➔ Gemini / Codex 日 K 趨勢與 C 浪候選
- **變更**　`wave_analyzer.py`、`static/cloud_engine.js`、`static/index.html`（20261212c）將日 K 偏多空改依價格、MA5、MA20 排列，新增 `entry_plan.day_c` 與 60 分 K 標準轉折分段初篩。標準及精細日 K 不再將發展中 C 點寫成浪尾。進場邏輯、兩條水平線與資料源維持原設定。更新 README、STAGE2_SPEC、tests/replay.test.js 及本交接檔。
- **驗證**　Node 10 項通過，涵蓋多空鏡像、等價失效、確認棒、3-3-5 初篩、兩市場三週期雙粒度 Python / JS 比對。FastAPI TestClient 六個組合成功，Chromium 離線測試本機與模擬雲端報價、回放、360／390／1280 px 排版通過。兩市場 seed 的進場欄位與前版一致。
- **案例及限制**　全盤 12/11 13:45 回放由 5 分 K 重建，B 42,587、暫定 C 36,480，A/B/C 各 5/11/15 段，日 K 偏空，反轉未確認，奔跑型失效價 35,933。原始日 K 的 B 42,541 與分 K 不一致，36,180 所在分 K 時戳又晚於 seed 產生時間。未改動原始資料。建議後續查核資料源跨週期合併與夜盤時戳。

### [2026-12-12 11:36] Codex ➔ Gemini / Codex 第三階段第一版
- **變更**：`static/index.html`、`static/replay.js`、`static/replay_ui.js`、`static/replay.css` 加入時點回放、逐根比較及 JSON 匯出。`wave_analyzer.py` 與 `static/cloud_engine.js` 同步增加轉折狀態及確認棒，保留原有數浪和 Step 門檻。網頁引擎版號 `20261212b`。同步 README、STAGE3_SPEC、HANDOFF。
- **使用者選擇**：每次固定走一根 5 分 K。預設只看回放當時資訊，按比較才顯示後續變動，並列浪位和進場訊號。支援點圖及輸入時間。
- **驗證**：`node --test tests/replay.test.js` 7 項通過。固定案例 `tests/day-20261210-11.json` 取自資料版本 d045d4e。另比對 12/11 日盤 60 個時點，兩市場三週期雙粒度的轉折、標記、浪名及進場方案皆一致。無頭 Chromium 通過本機 FastAPI 與靜態版（模擬報價）測試，涵蓋點圖、播放、倒退、跨盤、比較、匯出、回即時及手機排版檢查。
- **限制**：回放只讀固定歷史檔，建構當下未收大週期棒，時間以台北為準。未記錄逐筆訊號或舊版本畫面。後續可補特殊休市日曆及區間統計。

### [2026-12-12 11:13] Codex ➔ Gemini / Codex 第三階段需求紀錄
- **文件**：新增 [STAGE3_SPEC.md](./STAGE3_SPEC.md)，更新本交接檔。只記錄需求及驗證基準，未修改網站或波浪引擎。
- **案例**：12/11 純日盤標準 5 分 K 在 10:00 顯示 09:55 第 5 浪及 10:00 A 浪。至 10:15 原 A 浪撤銷，收盤回看第 5 浪移至 10:35。此為歷史重算，未保存當時即時畫面。
- **驗證**：兩套引擎在當日 60 個收棒時點的雙粒度 5 分 K 標記及最近三個轉折一致。Python 載入本機資料及全盤、日盤三週期運算正常。
- **後續**：優先驗證修改未來資料不影響回放時點輸出，並區分暫時與正式確認。跨週期回放及訊號成效尚待實作與驗證。

### [2026-12-12 10:39] Gemini (Antigravity) ➔ Codex / Gemini 互通建置
- **完成項目**：建立 [AGENTS.md](./AGENTS.md)、[HANDOFF.md](./HANDOFF.md) 與跨平台技能 [.agents/skills/handoff-sync/SKILL.md](./.agents/skills/handoff-sync/SKILL.md)，讓本機與雲端儲存庫具備完整的雙 AI 接手上下文。
- **前一個程式版本驗證**：`a7b30d5` 已通過本機（`http://127.0.0.1:8000/?mode=day`）與線上（`https://shmncg.github.io/txf-wave-viewer/?mode=day`）實測：`12/11 09:00 ~ 10:35` 在 `精細` 模式下正確展開 `小1 → 小2 → 小3 → 小4 → 小5`，且狀態列正常顯示子浪進度與 `5小波` 警示，Console 零錯誤。
