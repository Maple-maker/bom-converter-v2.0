# BOM-to-1750 (Single-file, stable)

This repo intentionally contains ONE python file: `app.py`.
No internal imports = no ImportError/NameError drift.

## Railway deploy
1. Create NEW GitHub repo, upload these files to root.
2. Railway: New Project -> Deploy from GitHub repo.
3. Railway: Settings -> Clear Build Cache -> Redeploy.
4. Open app; confirm version reads: **2025-12-31.single.v1**.
