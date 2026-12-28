# ePOS Cross-Check — Features & Shop-Owner Sales Plan

Product in one line: **Month-end biometric lifting register for Fair Price
Shops — upload the card list, get Done / Pending / Not Done / No Transaction
card-wise proof in minutes, ready to print and keep for inspection.**

Data is checked live from the J&K ePOS portal (`epos.jk.gov.in`). This is a
local helper tool, not a department software.

---

## 1. Features already built (sell these today)

| Area | Feature | Shop-owner benefit |
|---|---|---|
| Input | Paste numbers, or upload whole PDF/TXT/CSV (drag & drop) | No typing 237 cards by hand |
| Input | Auto-extracts RC numbers + family head + S.No from PDF index | List is ready in seconds |
| Checking | **Auto whole-file mode** against live portal (background browser, ~2 sec/card) | Full month list finished in minutes |
| Checking | Manual captcha mode for 1–2 cards | Works even when auto fails |
| Checking | Batch never stops — failed card becomes "Check Manually", rest continue | No restart, no tension |
| Rules | AAY (>3 / ≤3), PHH (<7 / ≥7), NPHH/NPH (any size) column rules | Correct Done / Not Done for every scheme |
| Rules | No-Transaction cards shown correctly (not Not Done) | Pending list is trustworthy |
| Results | Dashboard with filter tiles (Done, Pending, Not Done, No Transaction…) | See month position at a glance |
| Results | Search by RC number or member name | Find any beneficiary instantly |
| Results | Per-card commodity table: Entitled vs Availed kg + status, progress bars | Proof for any dispute |
| Results | Member details (name, ID, Aadhaar masked) inside each card | Verify the actual person |
| Downloads | Full CSV + Excel export | Register file for records |
| Downloads | **Filtered lists by status** (Done / Pending / Not Done / No Transaction / Check Manually CSV) | Issue pending cards separately |
| Downloads | **HTML report** grouped by status, print-ready | Open on phone/PC, print for file |
| Downloads | Print report from browser | Paper copy for inspection |
| Support | NIC site-health check (DNS → connection → portal → form) | Know *why* portal is not opening |
| Use | Full-screen mobile-first design | Works on the shop phone |

## 2. Features to add (roadmap — in sell order)

Priority: **P0** = add before charging confidently · **P1** = next paid value ·
**P2** = later / premium. Effort: S ≈ days, M ≈ 1–2 weeks, L ≈ month+.

| # | Feature | Pri | Effort | Why it sells |
|---|---|---|---|---|
| 1 | **Monthly history saved on PC** (SQLite): every run stored month-wise | P0 | M | "Your register of all months in one place" — the core paid value |
| 2 | **Month-to-month compare + pending carry-forward**: "was Pending last month, Done now" | P0 | M | Shows real recovery of pending cards |
| 3 | **Retry-failed-only button** after a run | P0 | S | Finish the last 10 cards without re-running 237 |
| 4 | **Shop profile on reports**: FPS name/code, dealer name, month, generated time printed on Excel/HTML/PDF | P0 | S | Looks official; ready for Supply Dept inspection file |
| 5 | **Pending-cards WhatsApp/print slip**: one tap makes a clean "Not availed yet" list with names for informing households | P0 | S | Directly saves month-end ration loss |
| 6 | **Inspection pack (PDF, one click)**: month summary + Done list + exceptions (Not Done, Auth Failed) | P1 | M | Dealer keeps one file for FSO/TPO visits |
| 7 | **Days-left tracker**: "Today is 24 Dec — 41 cards still No Transaction" banner | P1 | S | Creates urgency to buy/run before month close |
| 8 | **Backup / restore** of the local database (one zip) | P1 | S | "Your data is safe even if PC changes" |
| 9 | **Multi-shop mode**: separate register per FPS code for dealers with 2–3 shops | P1 | M | Charge per shop; dealers expand easily |
| 10 | **Stock cross-check**: total entitled vs lifted per commodity vs shop allocation | P1 | M | Helps match ePOS stock with distribution |
| 11 | **Member alerts**: inactive/dead/duplicate-looking members flagged from portal data | P2 | M | Premium "clean your list" feature |
| 12 | **Installable mobile app feel (PWA) + offline queue** of numbers when net is poor | P2 | M | Phone-first shops; works with weak network |
| 13 | **Simple-language toggle** (English ↔ Roman Urdu labels) for staff | P2 | M | Staff comfort; fewer training questions |
| 14 | **Cloud backup (optional paid)**: encrypted monthly backup copy | P2 | L | Recurring revenue; dealer peace of mind |

Suggested build order: **#3 + #4 + #5 first (quick wins), then #1 + #2 (the paid core).**

## 3. The sales pitch for a shop owner

### Pain he already feels
- Month-end paper checking of 200+ cards, page by page on the portal.
- "Ration nahi mila" disputes — no card-wise proof in hand.
- Last-day rush: pending cards discovered after the month closes = lost lifting.
- Inspection fear: register not ready when the inspector visits.
- Portal captcha/slow speed makes daily checking painful.

### One-line pitch
> "Upload your card list — in minutes you get a clean register: who has
> lifted, who is pending, who has not come yet. Ready to print for inspection."

### 5-minute demo script
1. Take *his* PDF list (INDEX…) — upload it in front of him. Numbers extract automatically.
2. Run 5–6 cards in Auto. Show live results appearing card by card.
3. Open a Done card: biometric success + kg lifted for Atta/Rice.
4. Open a No-Transaction card: "this household has not come yet."
5. Click **No Transaction list** download + **HTML report** print view.
6. Close with: "Full month list (237 cards) finishes while you work at the shop."

### Pricing to test (local market starting points)
- **Free trial:** one full month / one list free — proof by result.
- **One-time:** ₹4,999–₹9,999 per shop (PC install + training included).
- **Or subscription:** ₹499/month per shop including updates + phone support.
- **Paid add-ons:** home/shop visit setup & training ₹1,000; multi-shop ₹300/shop/month extra.
- Charge for *support and updates* (portal changes often) — that is the recurring value.

### Objections & replies
| He says | You say |
|---|---|
| "Portal already shows everything" | "Yes — but not as a month register. This makes your Done/Pending lists, prints for inspection, and tracks pending before month-end." |
| "No internet / portal slow" | "It runs on your PC's browser and has a built-in site-health check that shows exactly where the problem is." |
| "My computer is old" | "The app is light; it only needs the browser. Phone also works for viewing results and reports." |
| "Is my data safe?" | "Everything stays on your own PC. Nothing is uploaded anywhere. Backup is one file you control." |
| "Staff will not learn it" | "Upload list → press Start → download list. Three steps. I will train one staff member free with setup." |

### Go-to-market (practical first steps)
1. **Demo at 2–3 nearby FPS shops** in the last week of the month (peak pain).
2. **WhatsApp 60-second demo video** to dealer groups: upload → run → pending list.
3. **FPS/dealer association visit**: offer free trial month to 5 shops; collect testimonials.
4. **Referral:** "free month extension if another shop owner joins from your reference."
5. Keep one printed HTML report sample in hand during visits — paper sells here.

## 4. Honest selling points (keep trust)
- Unofficial local helper; the portal remains the final record.
- Works on the shop's own PC/phone; no data leaves the shop.
- Portal changes happen — updates/support are part of the paid plan.

## 5. Date changes & next month — what works, what won't

Audited in code: there is **no hardcoded date/month anywhere in the live
checking path**. The only calendar use is `_page_month_year()` in
`browser_client.py`, which sends today's month/year to the portal — exactly
like the portal's own page. Verdict logic never compares dates.

| Situation | What happens | What you do |
|---|---|---|
| Date changes 26 → 27 (same month) | **Nothing changes in the app.** No day-based logic exists. Portal-side only: if NIC closes the month's lifting near month-end (~25–27th in some months), new lifting/authentications may stop, but already-lifted cards still show Done. | Finish the main run and download reports by about the 26th–27th. After that, treat the pending list as final for the month. |
| Month changes (1 Jan 2027) | Portal shows the **new month only**. December Done cards re-checked in January show **No Transaction** (January not lifted yet) — correct for January, but December proof is gone unless saved. Entitled/Availed reset cleanly (new allocation, full balance). | **Before month-end:** download + print December CSV/Excel/HTML report. Save in a `2026-12` folder. |
| PC date/time wrong | Directpost sends the PC's month/year. Wrong month → portal returns "No data found" → cards wrongly show Not Found / No Transaction. | Keep Windows date/time correct (auto time ON), especially on the 1st of a month. |
| 1st-of-month morning | Portal allocation update can lag a few hours; early results may look empty/old. | If 1st-morning results look wrong, wait and re-run later/next day. Check terminal log shows `outcome=ok`. |
| Months 1–9 (Jan–Sep) | Code sends month unpadded (`1`…`9`) like the portal's own JS. Expected fine. | On first January run, confirm the first card in terminal log: `outcome=ok found=True`. If every card says no-data, tell me — one-line fix in `_page_month_year()`. |
| App restart / browser profile ageing | Results/jobs live in memory only — restarting loses the current run's export (any date). Persistent browser-profile cookies can expire after weeks; directpost clears cookies each try and the homepage step refreshes the session. | Export before closing the app. If the browser step fails after weeks: close app → delete `.browser-profile` folder → restart. |
| Same download filenames every month | `ration_crosscheck.csv` etc. overwrite last month's file if saved in the same folder. | Keep monthly folders (`2026-12/`, `2027-01/`…). (Parked history feature #1/#2 would fix this inside the app.) |
| Demo/test fixture dates (Dec 2026) | Static strings in offline tests/demo data only. | No action. Live outputs unaffected. |

**Works next month with zero changes:** all checking and rules
(AAY/PHH/NPH), filters/search, filtered downloads, HTML report
(its generated date-time updates automatically), site-health check.
There is no licence expiry and no hardcoded year in the app.
