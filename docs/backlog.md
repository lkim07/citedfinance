# Backlog

Known gaps and deferred work, with the phase that should handle each. Move an item to
docs/decisions.md when it is decided, and delete it here when it is done.

## Before the first public deployment (Phase 11)

- **Backups on the server (11-4).** `backend/scripts/backup.py` and `restore.py` exist and are tested
  (decision 056). Still to do on AWS: run the backup nightly (systemd timer or cron), copy archives to S3
  with 30-day retention, and daily EBS snapshots (Data Lifecycle Manager). Do one real restore drill.
<!-- - **Separate API keys per environment.** Local and server keys, so one can be rotated or revoked
  alone. -->
- **Prompt injection in uploaded PDFs.** A user's PDF can contain text that tries to steer the LLM.
  Today the impact stays within that user's own answers (private folders, read-only tools). Record
  this in docs/design/auth.md and re-check it before any sharing between users.
- **CI smoke test on an empty data volume (11-5).** Done (11-5a): CI runs the built image with an empty
  data volume and requires `GET /health` = 200 before pushing. The first deploy crashed on an empty `data/` (no Milvus
  collection, no `sources.json`) and no unit test caught it, because conftest copies `sources.json`
  into the test data folder. Fixed in code; this keeps it fixed.
- **Per-IP login limit: Cloudflare (11-4).** Done at the edge, not in the app: a Cloudflare rate
  limiting rule on POST /auth/login and /auth/signup (free plan: one rule, short windows). The app keeps
  its per-email lockout for slow password spraying. The security group accepts 443 only from
  Cloudflare's IPv4 ranges, so the origin cannot be reached directly. Recheck the ranges
  (https://www.cloudflare.com/ips-v4) every few months; they rarely change.
  
## Portfolio readiness

- **Start from an empty data folder.** Half done in 11-4: a truly empty `data/` now starts (the
  collection is created if missing, and a missing `sources.json` means no documents). Still open: a
  fresh clone has the committed `data/sources.json`, which seeds the AMAT filings as `ready` without
  their PDFs or chunks, so they get requeued and fail. Either seed only when the processed data exists,
  or drop the seed and let the user upload. Needed so a reviewer can run the README steps.

- **Home page** (beta feedback 2.5): product intro, how to use it, contact (contact@citedfinance.com).
  Lead with who it is for, in their words (feedback 4.6): professionals who compare official multi-year
  figures and are far from tech. Same positioning as the README's "Who it's for".

## Multi-year analysis (Phase 12, first; beta feedback round 4)
- **Eval first:** add "Broadcom net income CAGR FY2020-FY2025" (answer from the FY2022 10-K p52, FY2020
  column $2,960M, and the FY2025 10-K p50, $23,126M; 5-year CAGR 50.9%) to the golden set before fixing, so the fix is measured and stays fixed (feedback 4.4).
- ~~**Broadcom statements pass extraction**~~ Done (decision 068): full labels first, preferred dividends and
  discontinued operations as items. Reprocess existing Broadcom documents on the server.
- ~~**CAGR as a code metric**~~ Core done (decision 069): `backend/numbers/multiyear.py`. Still to wire into Ask,
  the comparison agent and the dashboard (12-2c, 12-2d). (last / first)^(1 / years) - 1, each year's input with
  its page; the LLM never does the arithmetic.
- ~~**Find why a year is missing** (Broadcom FY2020)~~ Found (decision 067): the router sent a 2020-2025
  question only to the FY2025 10-K (bare years were ignored, and a year was looked for only in its own and the
  next report). FY2020 is the third column of the FY2022 10-K (p52, $2,960M). Fixed in the router; decided for
  the CAGR metric: common stock's share by default ($2,663M; 54.1% vs 50.9% on net income), with the line named.
- **Multi-year table per company:** revenue, operating income, net income, EPS for every uploaded 10-K
  year, plus CAGR; each cell opens its source page. Ranked above the market overview: it is the core job.
- **Annual reports with the 10-K inside** (Amazon Annual Report: shareholder letter first): look for the
  10-K cover beyond the first pages (feedback 4.3). Also reproduce the SEC 2024 10-K failure.
- **More sample questions:** compare two CEOs' compensation (proxy statements); why net income growth and
  EPS growth differ (share count, buybacks).

## Accounts (after the closed beta)

- **Self-serve plan changes.** Upgrading to a paid plan needs payments (e.g. Stripe checkout and
  webhooks); until then the admin sets plans with `admin.py set-plan`. Settings shows the plan.
- **Admin screen.** Invites, plans, disabling users and unlocking sign-ins are CLI-only; an admin page
  in Settings would remove the need for server access.
- **Account emails.** Welcome email on sign-up, a notice when the plan changes, and password reset by
  email (open beta). Needs a sending service (AWS SES: leave the sandbox first) and our own domain
  with SPF/DKIM records, so it follows the domain and HTTPS setup in 11-4.
- **Public demo account for reviewers.** Recruiters rarely ask for an invite. A demo account listed in the
  README needs restrictions first: no password, name or email change, no uploads, a low daily question
  quota, read-only shared samples. Then add the credentials to the README.

### Sign in with Google / GitHub (after 11-4, needs the real domain)
- Uses the existing `identities` table (provider = google | github, subject = provider user id).
- Closed beta: OAuth signup still requires an invite code. Plans stay manual (`set-plan unlimited`).
- Auto-link to an existing account by email only when BOTH emails are verified:
  - Google: trust `email_verified`.
  - GitHub: use only a primary email marked `verified` (from the `/user/emails` API).
  - Password accounts are unverified until email verification exists (needs SES, see account emails).
- If the email matches an unverified password account: refuse auto-link and tell the user to log in
  with the password and connect Google/GitHub from Settings (linking while logged in is safe).
  Reason: prevents pre-account takeover (attacker pre-registers a victim's email with a password).
- Add `users.email_verified` (default 0) when building this.
- Callback URLs: https://citedfinance.com/auth/{google,github}/callback. Google needs a privacy policy page.

## Evaluation (before Phase 12)

- **Held-out eval set.** Golden questions were written from the same documents the pipeline was
  tuned on. Add questions written before tuning, or a company never seen during development
  (e.g. Marathon Petroleum), so the scores can be defended.
- Refine the `unstable_tools` metric in the agent eval.

## Extraction and analysis

- Cash-flow bridge (golden l14, q04).
- Magnitude checks for cash-flow label mappings (checks today are sums on the income statement).
- Company-name check against the SEC ticker list when a folder is created.
- 10-Qs for Lam and AMAT (need their newer 10-Ks first).

## Operations

- Store the LlamaParse job id, so a restart during parsing does not pay for a second parse.
- **PDFs in S3 (deferred from 11-4).** PDFs stay on the server disk for now: the nightly backup already
  copies them to S3, and Milvus Lite (one process) rules out running several servers anyway. Do this
  together with moving to a server Milvus/Zilliz or adding a second server. Needs a local cache, because
  parsing and the PDF viewer read local files.

## Technical debt

- **`sys.path` inserts in many modules.** Each module adds sibling folders to the import path, so a
  file placed in the wrong folder fails at import (happened in 11-3). Turning `backend/` into a real
  package with absolute imports would fix it; it touches every file, so do it in a quiet moment,
  not mid-phase.

## Filings that exist only as HTML (reopen if needed)
- Decision 064 withdrew .mht/.htm uploads. If users bring companies with no PDF filing, convert SEC HTML
  with WeasyPrint at a Letter-scaled page (10.2in x 13.2in, page numbers close to the official PDF), in a
  separate process capped at 1000 MB and under Cloudflare's 100 s, or in the background worker.

## Upload without choosing a folder (Phase 12 candidate)
- Drop a PDF anywhere: read the cover, put it in the folder of the same company, or offer a new folder named
  after the cover. Decision 061 keeps folder names required for now and fixes wrong warnings with a button.
- Match on the SEC CIK or ticker when available, not only the name (brand vs legal name).

## Shared filings for popular companies (Phase 13)
- Preprocess 10-Ks of popular companies (S&P 500 leaders, e.g. Broadcom) once, as shared sources.
- **Suggest, then ask for consent; never add automatically** (decided 2026-12-30): when a user's folder matches
  a shared company (ticker or cover name) and lacks a year that exists, show "FY2025 10-K is ready. Add it to
  this folder?". One click copies it like a sample copy (decision 060: no reprocessing). Duplicates are blocked
  by sha256. Not automatic: a folder with a wrong ticker would receive another company's filings and break the
  company boundary (decision 036).
- Why not "share as sample" today: samples are pushed to every user as a separate folder at the next server
  start, so users with their own Broadcom folder would get a second one.

## Market overview (Phase 12 candidate)
- Preloaded operating-margin history for the current top-20 S&P 500 companies by market cap.
- Source: SEC XBRL `companyfacts` API (free, structured). Coverage ~2009+, so 10–15 years, not 20.
- Each data point links to its source filing via the accession number (keeps the evidence-first rule).
- Banks/insurers have no operating margin: show "n/a" or a sector-appropriate metric.
- Tag differences across companies need a mapping, like `label_map`.
- Stock price: no dual-axis chart. Use stacked small multiples with a shared year axis, or index both to 100.
  Check the data license before showing prices in a public app; v1 ships margins only.
- Label clearly as "top 20 by current market cap" (the list changes over time).

## Frontend
- Redesign the frontend with /Unslop (after deployment is stable).