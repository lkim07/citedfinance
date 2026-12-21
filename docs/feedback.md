# User Feedback

Feedback from real users of the closed beta, newest round first. Each item: what the user reported,
the cause we found (with evidence), what we did, and its status. Design choices link to docs/decisions.md.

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
- **Status.** Planned.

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
- **Status.** Measuring.