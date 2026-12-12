---
name: handoff-sync
description: >-
  Cross-agent synchronization and handoff workflow for Gemini (Antigravity) and
  OpenAI Codex on the txf-wave-viewer repository. Use whenever asked to sync,
  prepare handoff, switch between Gemini and Codex, or finalize code changes
  across Python and JS engines.
---

# Cross-Agent Handoff & Sync Workflow

Follow this checklist whenever finishing work on `d:/AI/Stock` or handing off between **Gemini (Antigravity)** and **OpenAI Codex**.

## Checklist

1. **Verify Dual-Engine Parity**:
   - Confirm any wave, ATR, ABC/Running Flat, sub-wave, or Step 1-3 changes made in `wave_analyzer.py` are mirrored identically in `static/cloud_engine.js`.
   - If `static/cloud_engine.js` changed, bump the `?v=` cache-buster query string in `static/index.html`.
2. **Verify Local Behavior**:
   - Run a quick Python check importing `app` and `wave_analyzer` to verify no syntax errors and expected `full` / `day` behavior.
   - Check `git status` and ensure no temporary scratch files or secrets are staged.
3. **Update `HANDOFF.md`**:
   - Prepend a concise entry under `## 5. 交接紀錄 Log` noting timestamp, which agent performed the work (`Gemini` or `Codex`), files changed, verified tests, and any open items for the next agent.
   - Update the status table or top metadata if URLs, architecture, or milestones changed.
4. **Rebase & Push to GitHub**:
   - Run `git pull --rebase origin main` first (GitHub Actions scheduled cron commits `static/seed_history.json` to `main`).
   - Commit changes and run `git push origin main` so both the local workspace and GitHub / Codex Cloud / GitHub Pages stay completely synchronized.
