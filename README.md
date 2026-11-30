# LegalDoc Analyzer - Mini Project Prototype

Rule-based academic prototype (FastAPI + vanilla JS). No API key or internet needed after install.

## Run on Windows
1. Install Python 3.10+ from python.org (tick "Add Python to PATH").
2. Double-click `run.bat`  (or in Command Prompt:
   `python -m venv venv`, `venv\Scripts\activate`, `pip install -r requirements.txt`, `uvicorn main:app --port 8000`)
3. Open http://127.0.0.1:8000
4. Login: `reviewer` / `review123` (role Reviewer) or `admin` / `admin123` (role Administrator)

## Demo flow (matches report Figures 4.7 - 4.14)
1. Login screen -> Fig 4.7
2. Upload: `samples/Vendor_Agreement_v1.txt`, then `v2.txt` (PDF/DOCX also work) -> Fig 4.8
3. Summary -> 4.9, Clauses -> 4.10 (click Confirm/Reject), Compare (old=v1, new=v2) -> 4.11
4. Case Search: try "breach notification period" and then an unrelated query to see abstention -> 4.12
5. Compliance (rule pack in `data/rule_pack.json`) -> 4.13
6. Reports -> Print / Save as PDF -> 4.14

## Notes
- Data is held in memory; restart clears it. Scanned PDF pages are flagged "OCR needed" (Tesseract can be added later).
- Summaries/flags/compliance use regex rules; search uses BM25. This matches the report only in structure, so update the report text (tech stack, accuracy claims) to describe what you actually run.
