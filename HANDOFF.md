# HANDOFF.md — Gemini ↔ Codex 雙 AI 即時交接狀態本

> **最後更新時間**：2026-12-12 10:39 (UTC+8)  
> **最後經手 Agent**：Gemini (Antigravity)  
> **GitHub 儲存庫**：`https://github.com/shmncg/txf-wave-viewer`（分支：`main`）  
> **線上看盤網址（GitHub Pages）**：
> - 台指近全（含夜盤）：`https://shmncg.github.io/txf-wave-viewer/?mode=full`
> - 台指近（純日盤）：`https://shmncg.github.io/txf-wave-viewer/?mode=day`

---

## 1. 目前完成狀態總覽（接手必讀）

| 階段／功能模組 | 狀態 | 核心檔案 | 備註 |
| :--- | :---: | :--- | :--- |
| **第一階段：極簡即時看盤** | ✅ 完成 | [SPEC.md](./SPEC.md), [EXECUTION.md](./EXECUTION.md), [app.py](./app.py), [static/index.html](./static/index.html) | 紅漲綠跌、5分/60分/日K 切換、`MA5/MA20`、成交量、期交所每秒半即時 WebSocket 推播、支援 `start.bat` 一鍵啟動與 `file://` 直開自動連本機後端。 |
| **第二階段：ATR 波浪＋進場順序** | ✅ 完成 | [STAGE2_SPEC.md](./STAGE2_SPEC.md), [STAGE2_EXECUTION.md](./STAGE2_EXECUTION.md), [wave_analyzer.py](./wave_analyzer.py) | 透過 `/grill-me` 對焦定案：`日K` 不鎖方向、`60分K` 抓三大轉折區（2浪尾/B浪尾/C浪尾）、`5分K` 抓小 1-2-3 突破、`Step 1➔2➔3` 狀態列、僅標 `待突破/觸發` 與 `失效防守` 兩線、`[波浪]` 開關。 |
| **雲端無伺服器看盤網址** | ✅ 完成 | [static/cloud_engine.js](./static/cloud_engine.js), [.github/workflows/pages.yml](./.github/workflows/pages.yml) | 不開電腦也能看盤。每 2.5 秒向鉅亨網 CORS 端點拉取即時分 K 與報價，於瀏覽器執行完整波浪計算。 |
| **四大 ABC ＋ 奔跑型 (Running Flat)** | ✅ 完成 | [wave_analyzer.py](./wave_analyzer.py), [static/cloud_engine.js](./static/cloud_engine.js) | 自動辨識鋸齒型、平台型、擴張型與 **🔥 奔跑型 ABC**（B 過起點、C 不破 A），以亮青色標註 `(B)過高/(C)奔跑`。 |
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
- 若使用者後續想為「`5分K` 精細子浪」或「奔跑型 ABC」加入音效／瀏覽器桌面推播通知（Step 3 觸發時提醒）。
- 若使用者想調整 `標準` / `精細` 的 ATR 倍數靈敏度。
- 若未來有串接券商 API（如永豐 Shioaji）自動下單或歷史回測的需求，可開第三階段規格 `STAGE3_SPEC.md`。

---

## 5. 交接紀錄 Log（最新在最上）

### [2026-12-12 10:39] Gemini (Antigravity) ➔ Codex / Gemini 互通建置
- **完成項目**：建立 [AGENTS.md](./AGENTS.md)、[HANDOFF.md](./HANDOFF.md) 與跨平台技能 [.agents/skills/handoff-sync/SKILL.md](./.agents/skills/handoff-sync/SKILL.md)，讓本機與雲端儲存庫具備完整的雙 AI 接手上下文。
- **前一個程式版本驗證**：`a7b30d5` 已通過本機（`http://127.0.0.1:8000/?mode=day`）與線上（`https://shmncg.github.io/txf-wave-viewer/?mode=day`）實測：`12/11 09:00 ~ 10:35` 在 `精細` 模式下正確展開 `小1 → 小2 → 小3 → 小4 → 小5`，且狀態列正常顯示子浪進度與 `5小波` 警示，Console 零錯誤。
