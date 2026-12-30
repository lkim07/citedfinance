# Architecture

How CitedFinance is put together: the components, how an upload and a question flow through them, where
data lives, how it is deployed and secured, and what would change at a larger scale. The README has the
short version; the reasons behind each choice are in [decisions.md](decisions.md) (numbers in brackets).

## Components

| Component | Code | Role |
|---|---|---|
| Web UI | `frontend/` (React, TypeScript, Vite, react-pdf) | Folders, uploads, dashboard, Q&A, comparison, PDF viewer with highlights |
| API | `backend/api/` (FastAPI) | Sign-in, uploads, questions, comparison stream (SSE), history, highlights |
| Accounts | `backend/auth/` | Invite-only accounts, argon2id, server-side sessions, quotas [051, 054] |
| Upload pipeline | `backend/ingest/` | Cover page detection, LlamaParse (cached by sha256), chunking with page and bbox, embeddings, registry, storage [052, 053] |
| Numbers | `backend/numbers/` | Statement extraction, label mapping with arithmetic checks, bridge, metrics, TTM |
| Retrieval and answers | `backend/rag/` | Off-topic gate, document router, query decomposition, structured answers, grounding checks [055] |
| Comparison agent | `backend/agent/` | Function tools over metrics, bridge and search; one period basis per answer [062] |
| Stores | `data/` (not committed) | `app.db` (accounts, registry, answers), `numbers.db` (checked facts), Milvus Lite (vectors), PDFs on disk [059] |

## An upload, step by step

```mermaid
sequenceDiagram
    participant U as User
    participant API as FastAPI
    participant W as Background worker
    participant LP as LlamaParse
    participant DB as SQLite / Milvus Lite
    U->>API: upload PDF (≤ 50 MB, quota checked)
    API->>DB: register document (state = queued)
    API-->>U: accepted, progress visible
    W->>W: read cover page: filing type, fiscal year, company name check
    W->>LP: parse (skipped if this sha256 was parsed before)
    W->>W: chunk, keep page + bounding boxes
    W->>DB: embeddings (bge-small) into the company's vectors
    W->>DB: statement facts, only if arithmetic checks pass
    W->>DB: state = ready
```

Every step is idempotent and its state lives in the database, so a crash or restart simply reprocesses
the document. Deletes and moves go through the same single worker, so chunks, numbers and files cannot
drift apart. A company name that does not match the folder gives a warning with a one-click fix, never a
block [061].

## A question, step by step

1. **Quota and off-topic gate.** The free plan's daily quota is checked, then questions far from every
   chunk of the company's filings are refused before any LLM call [055].
2. **Route.** Rules pick the filing (10-K, 10-Q, proxy, which year); an LLM is asked only when the rules
   are unsure.
3. **Compute.** For "why did profit change?", the net-income bridge is computed in Python from checked
   facts, and its largest drivers become targeted search queries.
4. **Retrieve.** Vector search within that company's documents (k = 10).
5. **Answer.** OpenAI structured outputs force a status (`answered` / `partial` / `no_evidence`) and
   citations per sentence. Computed numbers are a citable "COMPUTED" source.
6. **Check.** Code verifies that every cited chunk exists and that every number in a sentence appears in
   a cited source (or is a one-step calculation from them).
7. **Show.** The UI renders the answer; clicking a citation opens the PDF at that page with the lines
   highlighted. The answer is saved to history and marked stale if the documents change.

The comparison agent follows the same rules with tools instead of one fixed path: at most 6 steps, a
60-second budget, repeated calls de-duplicated, and a missing company reported as unavailable, never
substituted.

## Where data lives

| Data | Store | Backed up |
|---|---|---|
| Accounts, sessions, invites, usage, document registry, answer history | `data/app.db` (SQLite) | Nightly online backup to S3 |
| Checked statement facts, learned label mappings | `data/numbers.db` (SQLite) | Nightly online backup to S3 |
| Chunks (text, page, bbox) | JSONL files under `data/chunks/` | Nightly to S3 |
| Vectors | Milvus Lite file | Not copied: rebuilt from chunks on restore [056] |
| PDFs | server disk through a storage interface | Nightly to S3 [059] |
| Secrets (API keys, TLS key) | SSM Parameter Store | Managed by AWS |

All paths come from one module and move with one environment variable [052]. Tests redirect the data
folder before any module loads, and a test asserts it, so tests never touch real data.

## Deployment

```mermaid
flowchart LR
    User[Browser] --> CF[Cloudflare<br/>proxy, HTTPS,<br/>login rate limit]
    subgraph AWS["AWS us-west-2"]
        SG{{Security group<br/>443 from Cloudflare only}}
        subgraph EC2["EC2 t4g.small (Graviton), Docker Compose"]
            Caddy[Caddy<br/>Origin certificate] --> App[App container<br/>FastAPI, Milvus Lite, SQLite]
            App --> Disk[(EBS disk<br/>data/)]
        end
        SG --> Caddy
        Disk -- nightly backup --> S3[(S3<br/>35-day retention)]
        Disk -. daily snapshot, keep 7 .-> Snap[(EBS snapshots)]
        SSM[SSM Parameter Store<br/>API keys, TLS key] -. read at deploy .-> App
    end
    CF --> SG
    GHCR[GHCR<br/>arm64 image] -. pull .-> App
```

- **One small server, on purpose.** Milvus Lite and SQLite are single-process, so one Graviton instance
  with Docker Compose (app + Caddy) fits the closed beta at about US$19/month. Measured memory: 0.55 GiB
  idle, 1.06 GiB peak while reprocessing a filing, so 2 GB RAM plus 2 GB swap.
- **The origin is not reachable directly.** Cloudflare proxies all traffic and rate-limits sign-in and
  sign-up per IP; the security group accepts port 443 only from Cloudflare's IP ranges, and port 22 is
  closed (shell access goes through SSM Session Manager). The app keeps its own per-email lockout for
  slow password spraying.
- **No stored credentials on the server.** The instance uses an IAM role with least privilege (it can
  write backups but not delete them). API keys and the TLS key live in SSM Parameter Store and are written
  to root-only files at deploy time; nothing secret is in the image or the repository.
- **Backups in two layers.** A nightly app-consistent backup (SQLite online backup, PDFs, chunks; the
  vector index is rebuilt from chunks on restore) goes to S3 through a systemd timer; Data Lifecycle
  Manager takes daily disk snapshots. The restore path was tested by moving the local data to the server
  with the same scripts.
- **What the first deploy taught.** The app crashed on an empty data folder (no vector collection, no seed
  file) because every test environment had been prepared like the development machine. Both are fixed
  and tested, and CI now starts the image on an empty volume before anything ships ([CI/CD](#cicd-merge-to-main-the-server-updates-itself)).
- Server files: [`deploy/`](../deploy/) (production compose, Caddyfile, scripts, IAM and lifecycle policies).

## CI/CD: merge to `main`, the server updates itself

```mermaid
flowchart LR
    PR[Pull request] --> Checks[checks<br/>lint, 330+ tests]
    Checks --> Image[image<br/>build arm64,<br/>smoke test on an<br/>empty volume]
    Image -- merge to main --> Push[push to GHCR<br/>commit tag + latest]
    Push --> OIDC[GitHub OIDC token<br/>repo + main only]
    OIDC --> Role[AWS deploy role<br/>1-hour credentials]
    Role --> SSM[SSM Run Command<br/>on the tagged server]
    SSM --> Deploy[deploy.sh<br/>save running image as :previous,<br/>start the new tag]
    Deploy --> Health{/health<br/>ok?}
    Health -- yes --> Live[live]
    Health -- no --> Rollback[restart :previous,<br/>job fails]
```

- **What is tested is what ships.** Pull requests build the arm64 image on GitHub's Arm runner and start
  it with an empty data folder and fake keys (`/health` must answer, with `llm: error`). On merge, that
  same image is pushed, tagged with the commit and `latest`; it is not rebuilt.
- **No stored cloud keys.** CI pushes images with the job's `GITHUB_TOKEN` and deploys through GitHub
  OIDC: AWS hands out a one-hour role only to this repository's `main` branch, identified by immutable
  owner and repository IDs, so a renamed or recreated repository with the same name gets nothing. The
  role can only send a shell command to the server tagged `app=citedfinance` and read the result.
- **Automatic rollback.** `deploy/deploy.sh` tags the running image `:previous`, starts the new commit,
  and checks the public `/health` (`status` and `llm` ok) with `deploy/smoke.sh`. If it fails, the
  previous image comes back and the job turns red. The commit tag is the fixed name to return to;
  `latest` moves.
- **Main is the trust boundary.** Whatever reaches `main` runs on the server, so `main` accepts only
  pull requests with green checks.


## Security model

- **Edge:** Cloudflare proxies everything and rate-limits sign-in and sign-up; the security group accepts
  443 only from Cloudflare's ranges; no SSH port (SSM Session Manager instead) [058].
- **Accounts:** invite-only sign-up, argon2id hashes, server-side sessions in an HttpOnly / Secure /
  SameSite cookie, Origin checks on writes, per-email lockout. Every endpoint goes through one access check;
  another user's folder answers 404, tested request by request. Design: [design/auth.md](design/auth.md).
- **Cost control:** free-plan quotas (questions per day, uploads per month) are checked before any paid
  API call; uploads are capped at 50 MB.
- **No stored keys:** the server uses an IAM role (it can write backups but not delete them); CI uses
  `GITHUB_TOKEN` and GitHub OIDC; nothing secret is in the image or the repository.
- **Untrusted files:** only PDFs are accepted. The withdrawn HTML converter was the riskiest input (SSRF
  through embedded URLs); removing it removed that surface [064].

## What changes at a larger scale

The single server is a deliberate fit for a closed beta [050, 057], not the end state.

| Pressure | Today | Next step |
|---|---|---|
| More users asking at once | One process, Milvus Lite | Server-based vector DB (Milvus or pgvector), several app containers |
| Heavy uploads | Background worker in the app container | Separate worker with a queue, so parsing never slows answers |
| PDFs and backups | Server disk + nightly S3 copy | S3 as the primary store (the storage interface is ready) [053] |
| Popular companies | Each user uploads their own | Shared, preprocessed filings from SEC XBRL and PDFs |
| Visibility | Health check, manual logs | Uptime check, backup-missing alert, cost per question (Phase 11-6) |
