# Ration Card Biometric Cross-Check (J&K ePOS)

A small software tool that takes a **list of ration card numbers**, checks each
one on the J&K ePOS portal — <https://epos.jk.gov.in/SRC_Trans_Int.jsp> — and
cross-checks whether the **biometric authentication succeeded** and whether the
**full entitlement was actually lifted** that month.

It is built around exactly what the portal shows for a card (see the example
below): *Member Details*, *Entitlement*, *Authentications* and
*Transaction Details → Avail.Commodity*.

## Your screenshot example

RC `011000250386` (Budgam, Magam B, FPS `100201300032`, PHH, December 2026):

| Check | Portal shows | Result |
|---|---|---|
| Members | 3 (Kulsuma Jan, Raziya Jan, Abdul Waheed Bhat) | ≤ 7 → check 3 columns |
| Entitlement | Atta 0.750 kg · PMF Rice 10.000 kg · FRice 14.250 kg | 3 columns |
| Authentication | Abdul Waheed Bhat, Fusion, Error `100 Success`, 19-12-2026 | ✅ Biometric success |
| Transaction | Bio, Atta 0.75 · PMF Rice 10 · FRice 14.25 | ✅ All fully lifted |

Verdict for this card: **Biometric Success**.

## The checking rule

| Household size | Confirmations to check |
|---|---|
| **7 or more members** (exactly 7 included) | **Atta** and **FRice** (2 confirmations) |
| **Fewer than 7 members** | **Atta**, **PMF Rice** and **FRice** (3 columns) |
| **NPHH/NPH scheme, any member count** | **Atta** and **FRice** (2 columns) |
| **AAY scheme, more than 3 members** | **Atta**, **SAAY Rice** and **FRice** (3 columns) |
| **AAY scheme, 3 or fewer members** | **Atta** and **FRice** (2 columns) |

For every card the software compares the portal's *Entitlement* numbers with
*Avail.Commodity* in *Transaction Details*, commodity by commodity, and
confirms the *Authentications* table shows Error Code `100 / Success`.
This column rule is a **strict gate**:

- **7 or more members (or any-size NPHH) showing exactly those 2 columns (Atta, FRice) → column check OK.**
- **PHH fewer than 7 members missing any of the 3 columns (Atta, PMF Rice, FRice) →
  verdict “Not Done”**, even if biometric succeeded and the columns that *are*
  shown were lifted correctly. AAY cards use Atta + SAAY Rice + FRice when
  they have more than 3 members, and just Atta + FRice when they have 3 or
  fewer members (e.g. a completed 1-member AAY card).
- **An extra column beyond the scheme rule** (e.g. PMF Rice) → shape is not
  OK; a would-be Success is downgraded to “Check Manually” (extra column is
  still cross-checked and noted).

The rule lives in one place —
`expected_commodities()` in `ration_check/logic.py` — if your FPS practice
differs (e.g. exactly 7 members should be treated as the 2-column case),
change it there.

### Verdicts

| Verdict | Meaning |
|---|---|
| ✅ **Biometric Success** | Authentication succeeded **and** every entitled commodity was fully lifted |
| ⚠️ **Partial** | Biometric succeeded, but a commodity is pending/short (summary names it, e.g. “PMF Rice (0/16.5 kg)”) |
| ❌ **Not Done** | Column gate failed: AAY missing its rule columns (Atta+SAAY Rice+FRice if >3 members, Atta+FRice if ≤3), PHH fewer than 7 members without all 3 columns (Atta, PMF Rice, FRice), or 7+ members / any-size NPHH without Atta+FRice — regardless of auth/lifting for present columns. Shown with missing column names |
| ⚠️ **No Transaction** | No authentication/lifting this month — ration not availed yet |
| ❌ **Auth Failed** | Authentication rows exist but none succeeded (error code/desc shown) |
| ❓ **Check Manually** | Ration lifted shown without a success authentication row, a card was skipped, or captcha could not be auto-solved |
| **Not Found** | No record returned for that number — re-check the number, keep the leading zero |

## About the captcha (important, honestly)

`SRC_Trans_Int` asks for a captcha before showing a result. A captcha is
meant to prove a human is typing, so a *random* captcha usually gets rejected
by the portal server. This tool therefore supports three ways, in order of
reliability:

1. **Manual (recommended, always works)** — the portal's captcha image is
   shown to you in the page; you type exactly what you see. The tool then
   fetches a fresh image for the next card. Wrong typing → a fresh image is
   shown automatically, just try again.
2. **Auto text** — submits a fixed text (default `1234`, changeable). Use it
   only if your deployment of the portal accepts it; if every card comes back
   with “Check Manually / captcha not accepted”, switch to Manual.
3. **Auto OCR** — reads the image with Tesseract when installed
   (`sudo apt install tesseract-ocr` on Linux, `brew install tesseract` on
   macOS, [UB-Mannheim build](https://github.com/UB-Mannheim/tesseract/wiki)
   on Windows). OCR can misread; failures fall back to Manual.

## Run it (web UI)

Run this **on your own computer**, on the same internet where
`epos.jk.gov.in` opens in your browser. The numbers are sent only to the NIC
portal, from your machine; nothing is stored anywhere else.

**Windows:** double-click `run.bat` (first run installs packages), then open
<http://localhost:5000>.

**Linux/macOS:**

```bash
./run.sh        # creates .venv, installs requirements, opens on :5000
```

Manual install (any OS, Python 3.10+):

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt     # Windows: .venv\Scripts\pip
.venv/bin/python app.py                       # http://localhost:5000
```

Then:

1. **Whole file (easiest):** click *Upload file* — or drag & drop —
   with your PDF index (e.g. `INDEX YARIGUND.pdf`), `.txt` or `.csv`. The
   software itself extracts only the ration card numbers (for a PDF index it
   also keeps each card's S.No + family-head name for the result file) and
   shows them in the box. You can also paste numbers directly (one per line
   or comma-separated — leading zeros kept). For a first test, a full
   example list is in `sample_data/example_card_list.txt` (with
   `example_card_list.csv`). `sample_data/ration_card_numbers_template.txt`
   intentionally contains no card numbers - copy it as a starting list.
2. Pick a captcha mode and press **Start Cross-Check**:
   - **Auto Text / Auto OCR** — the whole list is checked in the background
     (progress bar + live results; a few hundred cards take minutes). This
     is the mode for whole files.
   - **Manual** — extraction only, then one captcha image per card for you
     to type (use *New image* if unclear, *Skip this RC* to move on). Best
     for small lists.
3. Read the results: verdict badge, biometric detail line, and a table of
   Entitled vs Availed vs Status per commodity. Then download your
   **result file — ⬇ Result CSV or ⬇ Result Excel** — everything in one
   file (RC, file S.No + family head when uploaded from a PDF index, FPS,
   members, auth status, column check, per-commodity kg + status, verdict,
   summary). The **Download by status** buttons fetch filtered CSV lists
   (Done / Pending / Not Done / No Transaction / Check Manually only), and
   the **HTML report** downloads a tidy standalone page grouped by status
   with member details inside each card.
4. Portal not answering? Press **Check NIC site health** for the
   step-by-step diagnosis.

> The month shown is the portal's current month (the portal decides; e.g.
> December 2026 in your screenshot). There is no month picker because the
> `SRC_Trans_Int` form only asks for the RC number + captcha.

## Run it (command line, for big lists)

```bash
python cli.py --rc 011000250386 011000250092
python cli.py --pdf "INDEX YARIGUND.pdf" --mode text --out yarigund_results.xlsx
python cli.py --file sample_data/example_card_list.txt --mode text --out results.csv
python cli.py --file mylist.txt --mode text --captcha-text 1234
```

In `--mode manual` each captcha image is saved as `captcha_<RC>.png` and
opened for you to read and type in the terminal.

## Project structure

```
app.py                  Web UI server (Flask) + CSV export
cli.py                  Command-line version
templates/index.html    Page
static/app.js, style.css
ration_check/
  client.py             Portal session: finds the form, captcha image, submits
  parser.py             Result page -> structured members/entitlement/auth/txn
  logic.py              The scheme/size column rules + verdicts (pure, unit-tested)
  ocr.py                Optional Tesseract captcha reading
  numbers.py            Extract RC numbers from pasted text
  extract.py            Whole-file upload: RC numbers from PDF/TXT/CSV (+names)
tests/                  Parser/logic/client tests with your screenshot fixture
sample_data/            Example ration-number list (replace with your list)
```

Run the tests with: `python -m pytest tests/ -q` (25 tests, no network).

### Extracting ration numbers from a PDF index

```bash
python extract_rc_from_pdf.py "INDEX YARIGUND.pdf"
```

This writes `sample_data/example_card_list.txt` (one RC number per
line — upload this file into the web UI, or use `cli.py --file` on it) and
`sample_data/example_card_list.csv` (S.No, RC number, family head, PDF
page). From `INDEX YARIGUND.pdf` it extracted **237 cards** (S.No 1–238;
S.No 23 is missing in the PDF itself, and page 11 of the PDF is blank).

## Troubleshooting

| Problem | What to do |
|---|---|
| “Could not reach epos.jk.gov.in” / `SSLZeroReturnError … TLS/SSL connection has been closed (EOF)` | The machine running the tool cannot reach the NIC site — its network/firewall drops the connection (this is exactly what happens in the hosted Arena preview; your home/office internet is fine). Live checking must run where the site opens in a browser: run the app on your own PC (clone the repository, then `run.bat` on Windows or `./run.sh` on Linux) and open <http://localhost:5000>. The page banner also tells you automatically whether the machine running the app can reach NIC. If you already run it on your PC and still see EOF errors, try another network or switch off VPN/antivirus HTTPS scanning. |
| Captcha keeps failing | Type the *fresh* image (it changes after every try), watch upper/lower case, or press *New image*. Manual mode is the reliable path. |
| “Not Found” for a known card | Check the number has its leading zero and no extra digit (member IDs are 14 digits; the RC number you type is the 12-digit card number). |
| “No Transaction” | Normal early in the month / before lifting — the card is being shown, biometric just hasn't happened yet for the portal's current month. |
| Confusing errors / “is the site up?” | Press **Check service** — it walks DNS → TCP → HTTPS (bare / trailing-slash / http variants) → form → captcha image with timings and one verdict: `HEALTHY` (ready to check), `PATH_NOT_FOUND` (HTTP 404 on every variant AND the real-browser step failed — send the Copy-report text), `SLOW_OR_UNREACHABLE` (timeouts — NIC busy; retry later or another network), `TLS_BLOCKED` (TCP opens but TLS handshake is cut by a firewall/proxy — hosted previews do this; on a PC try another network, VPN/antivirus HTTPS scanning off), `DNS_FAILED`, `PORTAL_ERROR` (5xx), `DEGRADED` (form found, captcha image failed). *Copy report* gives you the text to send for diagnosis. |
| “Portal returned HTTP 404 for …/SRC_Trans_Int” although it works in your browser | Confirmed on a user PC (Dec 2026): bare URL works in a real browser but all scripted HTTP variants 404 — even with homepage cookies, full Chrome headers and curl-cffi impersonation. NIC distinguishes real browsers beyond transport fingerprinting. Fix: when HTTP 404s, the checker automatically switches to a **real Chromium window** (Playwright) and drives the same form there (homepage visited first for session cookies; browser profile kept in `.browser-profile/` so portal cookies persist between runs, like your own browser) — the browser runs in the background during checks (no window). `./run.sh` installs Chromium on first run (one-time download (a few minutes)). Verify with **🏥 Check NIC Site Health**: the “Real browser (Chromium)” step should be OK and the verdict HEALTHY (via real browser). Env knobs: `EPOS_TRANSPORT=http|browser|auto`, `EPOS_BROWSER_HEADLESS=0/1`. `ConnectTimeout` on your own PC usually just means NIC is slow/busy — retry a few minutes later. |
| Portal layout changed / nothing parsed | The parser matches table headers, so colour/style changes are fine. If NIC renames columns, update the header checks in `ration_check/parser.py`. |
| SSL errors on your machine | The client automatically retries once without certificate verification (some NIC certs fail on user machines). |

## Notes & disclaimer

- Unofficial cross-check helper for FPS/household verification. The data is
  fetched live from `epos.jk.gov.in` (Food, Civil Supplies & Consumer Affairs
  Department, J&K) when you run it.
- Please don't hammer the portal: the tool already pauses briefly between
  cards. For very long lists, run it in batches.
- No database: results live only in the running page/session and in the CSV
  you export.

## Hosting on Render

A ready Render Blueprint is in [`render.yaml`](render.yaml) — see
[DEPLOY_RENDER.md](DEPLOY_RENDER.md) for the step-by-step guide and the
important caveat that live portal checking from a datacenter may be
blocked by NIC (the shop-PC run remains the reliable way to check cards).
For a fully-free always-on VM (Oracle Cloud Always-Free + Docker), see
[HOSTING_FREE.md](HOSTING_FREE.md).
