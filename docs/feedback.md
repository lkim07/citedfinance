# User Feedback

Feedback from real users of the closed beta, newest round first. Each item: what the user reported,
the cause we found (with evidence), what we did, and its status. Design choices link to docs/decisions.md.


---

## Round 4 (2026-12-27)

### 4.1 "Uploading many filings is convenient" (positive)
- Broadcom 10-Ks FY2020-FY2025 uploaded for multi-year analysis; Alphabet, Amazon partly; next MSFT, Mastercard, Visa.

### 4.2 "PDF only is enough" (positive)
- Agrees with withdrawing web-page uploads (decision 064): focus on the core workload.

### 4.3 Amazon 2024 Annual Report PDF and the SEC 2024 10-K fail to upload
- **Cause (to confirm).** The annual report starts with the shareholder letter, so the 10-K cover is not on
  the first pages that cover detection reads. The SEC 10-K needs its error message.
- **Status.** Planned after 11-5.

### 4.4 Broadcom CAGR FY2020-FY2025: "FY2020 net income is not in the data"
- FY2020 10-K p58 shows net income $2,960 million. The answer computed 2023-2025 only (28.5%).
- **Cause (to confirm).** FY2020 facts missing or not chosen (Broadcom had preferred stock in FY2020: net
  income vs net income attributable to common stock), and CAGR is left to the LLM instead of code.
- **Status.** Planned after 11-5.

### 4.5 More sample questions
- e.g. compare two CEOs' annual compensation; why net income growth and EPS growth differ in 2025.

### 4.6 Who needs this
- Investment staff at banks, insurers, endowments, corporates; Wall Street analysts; Korean securities firms,
  asset managers, hedge funds. Comparing detailed multi-year numbers exactly is important but effortful,
  so people fall back on notes or numbers quoted in the press. Many are far from tech.

---

## Round 3 (2026-12-23)

### 3.1 "Let me upload .mht files: Amazon's IR site gives filings in this format"
- **Cause.** Uploads accepted PDF only. An .mht (MHTML) file is a saved web page: HTML plus images packed
  into one file, in the same MIME format as email.
- **Tried.** Converting .mht/.htm to PDF at upload worked for the real SEC filing (16 s, 517 MB) but
  needed 1.2 GB for an IR-site HTML report, on a 2 GB server behind a 100 s request limit.
- **Decision.** Withdrawn: a web page is not better than the PDF here (original pages, no conversion),
  and the Amazon filing is available as a PDF on the same IR page. Uploads stay PDF only (decision 064).
- **Status.** Closed: upload the PDF version.

### 3.2 "I can't tell which files are uploaded: the file list doesn't stand out"
- **Cause.** Documents were small text rows under the folder; nothing invited a click.
- **Fix.** Step 1: a document's name is a link that opens its PDF in the viewer; picking a citation or a
  chart bar afterwards shows that source again. Step 2 (later): redesign the list so documents are easier
  to scan, with the frontend redesign in docs/backlog.md.
- **Status.** Step 1 done; step 2 planned.

## Round 2 (2026-12-21)

**Source.** Same user, after a week of use.

### 2.1 What works
- Asked why operating income and net income grew at different rates; the answer found the tax
  explanation in the filing. "Showing official SEC filings as evidence is far more trustworthy than a
  general AI answer when investing money."

### 2.2 Alphabet 10-Q: "numbers need review: 3 checks failed"
<!-- - **Cause (reproduced with the statement table).** New wording: "Revenues" and "Cost of revenues"
  (plural), "Sales and marketing", "General and administrative", EPS rows ending in "(Note 12)".
  Share counts are not on Alphabet's income statement at all (only in Note 12).
- **Plan.** Add the labels; decide how to treat share counts that live only in a note.
- **Status.** Planned. -->
- **Cause (reproduced with the statement table).** New wording: "Revenues" and "Cost of revenues"
  (plural), "Sales and marketing", "General and administrative", EPS rows ending in "(Note 12)".
  Share counts are only in Note 12. A hidden bug as well: the period header "Three Months Ended March 31,"
  sits in the first column only (a merged cell in the PDF), so the 2026 column was read as 12 months.
- **Fix.** Labels added; "(Note N)" stripped from labels; merged header cells filled to the right;
  share counts are not required when the statement has no share rows at all. Regression tests.
- **Status.** Fixed; reprocess on the server to confirm.

### 2.3 Could not add an LRCX proxy statement
- **Cause (likely).** LRCX is a shared sample folder, which only the admin can change (same root cause
  as 1.1). DEF 14A uploads are supported. Waiting for the exact message.
- **Plan.** Give every user their own copy of the samples at sign-up (extends decision 060).
- **Status.** Done: every user gets private copies of the samples at sign-up and at server start;
  "Restore samples" brings back deleted ones (decision 060, rewritten).

### 2.4 Amazon upload takes long
- **Cause.** Embedding on the server CPU, measured at ~99% of processing time (1.3).
- **Plan.** ONNX int8 embeddings (checked with the retrieval eval) and a progress count.

### 2.5 Requests
- Tell users they can upload their own filings (home page with product intro and how-to).
- Contact page with a company email address.

### 2.6 "company mismatch: cover page says 'Alphabet Inc.', but this folder is 'Google'"
- **Cause.** The folder name is compared with the legal name on the cover, so a brand name
  ("Google") never matched. The warning was written once at upload and never re-evaluated, so renaming
  the folder to "Alphabet" did not clear it. (It never blocked the upload; it only looked like an error.)
- **Fix.** A small alias table (google → alphabet, facebook → meta platforms) before comparing; renaming
  a folder re-checks the mismatch warning of its documents, dropping it when the names now match.
- **Status.** Fixed. A 'Rename folder to …' button fixes a wrong warning in one click (decision 061).

### 2.7 Google folder with only a 10-Q: no dashboard, Ask 500, compare said "no numbers"
- **Cause.** The dashboard, the net-income bridge and the comparison basis all assumed a 10-K. The bridge
  took max() of an empty list of 10-Ks (500). A 10-Q has the same year twice (3 and 9 months), which code
  keyed by (item, year) silently overwrote.
- **Fix.** The dashboard stays 10-K only; a 10-Q-only folder says why and points to Ask, and the
  dashboard appears by itself when a 10-K is added. Compare basis is TTM > fiscal year > latest quarter,
  never mixing period lengths. The bridge skips folders with no 10-K (decision 062).
- **Status.** Fixed.

---

## Round 1 (2026-12-20)

**Source.** First outside user of citedfinance.com, after the AWS launch (Phase 11-4).

### 1.1 "Let me add and remove PDFs in the sample folders"
- **Cause.** Sample folders are shared by every user, so only the admin can change them (decision 053);
  a change there would affect everyone.
- **Options.** (A) "Copy to my folders": a private copy of the sample company the user can change freely.
  (B) Private documents inside the shared folder: every search, the comparison agent and the dashboard
  would have to filter documents by owner, a wide change to access control.
- **Decision.** A (decision 060). The copy reuses the parsed chunks and vectors, so it takes seconds,
  costs no LlamaParse credits and no upload quota.
<!-- - **Status.** Planned. -->
- **Status.** Done: every user gets private copies of the samples at sign-up and at server start;
  "Restore samples" brings back deleted ones (decision 060, rewritten).

### 1.2 "The Ask tab has no question box" (Compare works)
- **Cause.** The Ask form put the folder hint, the text box and the button in one flex row; the text box
  (`flex: 1`) got only the space left over. Measured in Chrome: at a 450 px left panel, close to the laptop
  default, the box was 56 px wide; at 380 px, 18 px. Compare has no hint, so it was fine.
- **Fix.** The hint takes its own line (`flex-wrap`, `flex-basis: 100%`), and the box can shrink without
  disappearing (`min-width: 0`). After the fix: 344 px at 450 px, 274 px at 380 px.
- **Lesson.** The hint was added in 11-3 and checked only on a wide screen.
- **Status.** Fixed.

### 1.3 "Can uploads be faster?"
- **Cause.** Not measured yet: the pipeline did not log step times. Known so far: on the t4g.small server,
  embedding alone took 70-160 s per filing during the restore drill (2 vCPUs, 237-505 chunks).
- **Action.** Log the duration of each step (parsing, chunking, indexing, extracting), time one upload on
  the server, then fix the slowest step.
- **Measured (Apple 10-K, 123 pages, parse served from cache).** parsing 0.5 s, chunking 1.1 s,
  indexing (CPU embedding) 148 s, extracting 0.0 s: embedding is about 99% of the time we control.
  LlamaParse time for a new file is still to be measured.
- **Next.** ONNX Runtime with an int8 ARM model for bge-small, accepted only if the retrieval eval
  (quote recall 0.90, page recall 0.94) does not drop; then a progress count while indexing.
- **Status.** Measured; fix in progress.

### 1.4 Found while testing: Apple 10-K "numbers need review" (13 checks failed)
- **Cause.** Apple splits revenue and cost into Products and Services and labels the totals
  "Total net sales" and "Total cost of sales"; pretax income is "Income before provision for income
  taxes". None were known labels, so revenue and cost were missing and every check that uses them failed.
  The LLM fallback (decision 043) was also blocked: the keyword guard for pretax income required
  "before income tax", which this wording does not contain.
- **Fix.** Added Apple's income statement and cash flow labels; widened the pretax guard to
  "before (provision for )?income tax"; added content signals for "acquisition of property" and
  "ending balance". Regression test with Apple's statement table.
- **Lesson.** A guard that is too narrow fails silently: the right mapping was proposed and rejected.
  Fourth company, fourth set of new labels.
- **Status.** Fixed; reprocess on the server to confirm.

