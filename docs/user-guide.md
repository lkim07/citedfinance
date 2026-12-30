# CitedFinance user guide

[한국어](user-guide.ko.md)

CitedFinance answers questions about a company's SEC filings, and every sentence of the answer links to
the page it came from. Numbers are read and calculated by code and checked before you see them; the AI
writes the explanation and must cite the filing for it. If the filing does not say why something changed,
the answer says so instead of guessing.

It is a closed beta at [citedfinance.com](https://citedfinance.com). Ask the author for an invite.

## 1. Sign in

Open the invite link, choose a password, and sign in. Your folders are private: other users cannot see
them. **Account** (top right) lets you change your display name and password and shows your plan and usage.

## 2. Start with a sample

Your account starts with sample filings (marked **Sample**), already processed, so you can ask a question
right away. If you delete them, **Restore samples** brings them back.

## 3. Add a company and upload filings

1. In **Folders**, create a folder with the company name (ticker optional).
2. Click **Upload** and choose a PDF: a **10-K** (annual report), **10-Q** (quarterly report) or
   **proxy statement (DEF 14A)**.
3. The cover page is read to find the filing type and fiscal year. Processing takes a few minutes and
   shows its progress; you can keep working meanwhile.

Where to get the PDF: most companies' investor relations sites offer the 10-K and 10-Q as PDF downloads.
Uploads are **PDF only**, up to 50 MB.

Good to know:

- If the cover page names a different company than the folder ("cover page says Alphabet Inc."), you get
  a warning with a one-click **Rename** fix. Nothing is blocked.
- If the fiscal year was read wrong, you can correct it on the document.
- Rename, move or delete documents from the folder list.

## 4. Ask a question

Pick a company and type a question in plain English. Examples:

- Why did net income change in the latest fiscal year?
- Why did diluted EPS change more than net income?
- How much was spent on share repurchases and dividends?
- How much was the CEO paid, and what made up the total? (needs the proxy statement)

Press **Ctrl+Enter** (Cmd+Enter on Mac) to send.

**Reading the answer**

| Status | Meaning |
|---|---|
| Answered | The filing states the answer; every sentence is cited |
| Partial | The filing shows what changed but not fully why; the answer says what is missing |
| No evidence | The uploaded filings do not cover this; nothing is invented |

Click a citation and the PDF opens at that page with the evidence highlighted. If an answer looks wrong,
use the report button under it and say what is wrong; confirmed problems become evaluation questions, so they stay fixed.

Past answers stay in your history. If the documents change, an old answer is marked stale; click it to
ask again.

## 5. Dashboard: why did profit change?

With a 10-K uploaded, the dashboard shows key metrics and a **net income bridge**: a waterfall from last
year's net income to this year's, split into gross profit, operating expenses (R&D, SG&A and others), interest, taxes and other items. All
figures come from the statements and pass arithmetic checks. With only 10-Qs, it compares the latest
quarter with the same quarter a year earlier.

## 6. Compare companies

In **Compare**, ask something like "Compare net margin of Lam Research and Valero". The comparison uses
the same period basis for every company (fiscal year, trailing twelve months, or latest quarter) and never
mixes them. If a company has no data, the answer says it is unavailable rather than substituting another.

## 7. Limits in the beta

- Free plan: **30 questions a day** and **10 uploads a month** (UTC). Account shows what is left.
- US SEC filings in English, PDF only. Annual reports that put a shareholder letter before the 10-K do not
  upload yet.
- Questions across many years can miss a year; a multi-year table is coming next.
- CitedFinance explains what the filings say. It is not investment advice.

## 8. Privacy

Your uploads and questions are visible only to you. Filings are sent to the parsing service (LlamaParse)
and the relevant passages to the AI model (OpenAI) to produce answers. Data is backed up nightly.

## Feedback

Use the report button on an answer, or contact the author. Every round of beta feedback so far has changed
the product; see [feedback.md](feedback.md).
