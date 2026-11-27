# OfferBomber

Local-first, general-purpose AI job-hunting agent. Any user can install it, define their own JobSearchProfile (any industry/role/region/language), discover and match real jobs, generate tailored resumes, prepare and (after human approval) submit applications, track recruitment replies, and get daily reports. Version 0.5.0rc1 — Phases 1–6 implemented and release-candidate hardened. No occupational, school, city or employer assumptions are hardcoded; all preferences live in user-owned configuration.

## Status

| Capability | Status |
|---|---|
| Job discovery (Greenhouse / Lever / Ashby) | **Implemented & verified** |
| Personal experience knowledge base (facts, provenance, versioning, FTS5) | **Implemented & verified** |
| Intelligent resume planning (audit/skill/classification hardening in 3.2) | **Implemented & verified** |
| Reactive Resume (clone → fill → PDF → validation) | **Implemented & live-verified with a real key** |
| WorkBuddy model adapter | Adapter implemented; **not live-verified** (needs credentials) |
| DeepSeek Harness model adapter | Adapter implemented; **not live-verified** (needs `dsh` runtime) |
| Automatic job application sending | **Implemented** — durable pre-send records, idempotent replay, human approval required |
| Email management / sync | **Implemented** — IMAP/SMTP, Gmail API optional, loopback protocol verified |
| MCP Server (36 tools, stdio) | **Implemented & verified** at MCP protocol level; Phase 3.3 security hardened |
| JobSearchProfile campaigns | **Implemented** — multiple per user, all fields optional, no hardcoded preferences |
| Multi-source discovery | **Implemented** — ATS + official JSON-LD careers + user-configured search/community + CSV/JSON import |
| Universal matching | **Implemented** — profile dimensions + confirmed facts, hard/soft constraints separated |
| Applications & email | **Implemented** — drafts, human approval, idempotent submit; real send needs credentials |
| Feedback / scheduler / reports | **Implemented** — inbox sync, classification, SQLite task queue, Markdown+JSON daily report |
| MCP human approval (local CLI) | **Implemented** (`offerbomber mcp pending/preview/approve/reject`) |
| Scheduler | **Implemented** — SQLite queue, bounded worker, crash recovery |

See `CAPABILITY_STATUS` for the authoritative, machine-readable status list.

Host-orchestrated mode: WorkBuddy and DeepSeek Harness use their own models and call
OfferBomber over MCP — no model API key needed. See `docs/MCP_INTEGRATION.md` and
`src/offerbomber/integrations/mcp/server.py`. The server is verified at the real MCP
protocol level (stdio handshake + tools/list + tools/call); WorkBuddy/dsh host-side
integration still needs to be performed in the user's environment.

### Mailbox setup

```bash
offerbomber email setup          # choose a preset or enter custom IMAP/SMTP; code is requested once
offerbomber email list           # never prints credentials
offerbomber email doctor         # probes capabilities, reports failures honestly
offerbomber email test --confirm-self  # optional real self-send, requires explicit flag
offerbomber agent worker --cycles 1    # bounded local task execution
```

The credentials are stored in the OS keyring by default. If no keyring is available,
choose the `file` backend; the JSON file is written with `0600` permissions on POSIX.
No authorization code or access token is ever written to `config.yaml` or the database.

For QQ / Foxmail: enable IMAP/SMTP in webmail → Account → Security, generate a 16-character authorization code (not the login password), then run `offerbomber email setup`, pick the `qq` preset (auto-detected from the address), and choose the keyring or protected file backend. For 163 / 126: enable IMAP/SMTP and generate an app password in webmail settings, then pick the `163` or `126` preset. Verify with `offerbomber email doctor`; if the provider rejects the code, the command reports a specific failure instead of claiming success. Outlook uses the OAUTHBEARER/XOAUTH2 protocol adapter, but the interactive OAuth login and token-refresh wizard is **not implemented**; a valid access token must currently be supplied by the user.

### MCP security model (Phase 3.3)

- **L0** read-only tools; **L1** controlled job discovery (configured sources only, no arbitrary URL); **L2** file writes / external service operations.
- Fact access is user-scoped: a fact must exist, belong to the current user, be `CONFIRMED` and not deleted — one bad ID fails the whole request.
- **Human approval is out-of-band.** A host model can never approve its own write. `prepare_*` returns a preview plus a token; a human reviews it and runs `offerbomber mcp approve <token>` in a local terminal. Only then can `generate_resume`/`export_pdf` proceed. `allow_write` is a secondary gate, not the human signal. MCP Elicitation is intentionally not used: the MCP spec forbids using it to request credentials and it is not a reliable authorization signal.
- The approved plan is an immutable, SHA-256-bound snapshot. There is no `final_facts` override after approval; a changed fact version invalidates the approval.
- Confirmations live in SQLite (token hash only, atomic single consumption, TTL, cross-process). Resume versions are user-scoped.

`offerbomber model doctor` and `offerbomber resume generate` report the exact live status. Mock results are never presented as real model calls or real PDF generation.

`offerbomber status` / `offerbomber doctor` print the authoritative capability list. Config keys that exist for later phases are labelled `[NOT IMPLEMENTED]` in `config.example.yaml` and are never reported as working.

## Install

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
offerbomber init                   # creates config.yaml AND upgrades the DB to head
```

## Commands

### Phase 1 — discovery

```bash
offerbomber doctor
offerbomber discover                # all configured boards
offerbomber discover --limit 1
offerbomber jobs list --limit 20
offerbomber jobs stats
```

### Phase 2 — profile and experience knowledge base

```bash
# 1. Extract candidates from a PDF (nothing is written as confirmed fact yet)
offerbomber profile import examples/sample_resume.pdf
offerbomber profile import examples/sample_resume.pdf --json

# 2. Confirm selected candidates (or all) into the knowledge base
offerbomber profile confirm 1 --all
offerbomber profile confirm 1 --fields display_name,contact --experiences 0,1

# 3. Inspect and maintain
offerbomber profile show
offerbomber experience list --include-archived
offerbomber experience show 1
offerbomber experience add RESEARCH "Pretraining Research" --organization "AI Lab" \
  --fact "Designed the data mixture" --tag PyTorch
offerbomber experience edit 1 --title "Renamed" --note "after publication"
offerbomber experience history 1
offerbomber experience show-version 1 1
offerbomber experience restore 1 1
offerbomber experience archive 1
offerbomber experience unarchive 1

# 4. Atomic facts and verification
offerbomber fact add 1 "我的论文投了 ICML" --category RESULT --confirm
offerbomber fact verify 7
offerbomber fact delete 7

# 5. Retrieval and resume planning
offerbomber search facts "机器学习 预训练" --skill PyTorch --direction ai_infra
offerbomber search facts "distributed training" --skill PyTorch

# 6. Phase 3 — model-driven JD-to-resume pipeline (uses configured ModelProvider)
offerbomber model doctor                       # shows mock vs real, live-verified status
offerbomber model test                         # structured-output smoke test
offerbomber jobs analyze --job-id 42           # structured JobRequirements with JD evidence
offerbomber search rerank "pytorch" --job-id 42
offerbomber resume plan "pytorch" --job-id 42 --pages 1
offerbomber resume generate --job-id 42 --source-resume-id <your-rxresume-id>
offerbomber resume validate --file output/resumes/resume_42_x.pdf --name "Jane Doe"
offerbomber resume versions --job-id 42
offerbomber resume show --id 1
```

Every command accepts `--config PATH`. See `examples/README.md` for an end-to-end walkthrough using a generated sample PDF and an isolated demo database.

## Design principles

- **Truth source:** the experience database is authoritative. Models may only organize or rewrite confirmed facts; they may not invent experience, grades, companies or metrics.
- **Three-level verification:** `unit test` ≠ `mock end-to-end` ≠ `real host model / real Reactive Resume call`. Only a real credential-backed call sets `real_live_verified`; mock output is always labelled.
- **Explicit IDs:** retrieval results and ResumePlan items carry concrete `Experience ID` and `Fact ID`, plus source type, locator and PDF SHA-256.
- **Immutable history:** each experience change stores an immutable JSON snapshot. Restoring creates a new version; already-generated `resume_versions` snapshots are never modified.
- **Confirmed-only planning:** `ResumePlan` excludes `UNVERIFIED` facts. A statement like "我的论文投了 ICML" stays verbatim and never becomes "ICML Accepted Paper".
- **Bounded parsing:** `DeterministicResumeParser` stays as fallback. `profile import --parser model` uses a ModelProvider, but every candidate still requires human confirmation and quantitative/acceptance claims are checked against source text before entering candidates.
- **Host model access:** a host calling OfferBomber over MCP does not grant OfferBomber the right to call the host model in reverse. Real access uses dedicated adapters (WorkBuddy cloud tasks + ACP, DeepSeek Harness headless CLI) with explicit credentials — never internal account secrets.

## Model providers (verified interfaces, 2026-11-19)

| Provider | Interface | Live status |
|---|---|---|
| `mock` | deterministic offline | test/demo only, never real |
| `workbuddy` | `POST/GET /openapi/v2/tasks` + ACP SSE/JSON-RPC (`open.workbuddy.cn/docs/openapi`); no OpenAI-compatible endpoint | adapter implemented, **not live-verified** (needs `OFFERBOMBER_WORKBUDDY_TOKEN`) |
| `deepseek_harness` | `dsh --profile headless [--json] [--session-id]` (`deepseek-ai/deepseek-harness` official CLI help) | adapter implemented, **not live-verified** (needs `dsh` on PATH) |
| `openai_compatible` | generic `/chat/completions` for user-supplied endpoint | **live-verified** with a real DeepSeek key (2026-11-20): real structured `JOB_ANALYSIS` output passed Pydantic validation and analyzer invariants; off by default |

Task types: `RESUME_EXTRACTION`, `JOB_ANALYSIS`, `EXPERIENCE_RERANKING`, `RESUME_PLANNING`, `RESUME_REWRITING`, `FACT_CONSISTENCY_CHECK`. All calls are async, Pydantic-validated, timed out, cancellable, classified, bounded-retry and logged; failures fall back safely.

## Reactive Resume (verified interface, 2026-11-19)

Adapter uses the official `/api/openapi` REST API with `x-api-key` auth: list/get resumes, `POST /resumes/{id}/copies` (clone; the primary resume is **never** edited), update content while preserving metadata/design/template, `GET /resumes/{id}/pdf`, PyMuPDF validation. No key → explicit failure, no fake PDF. Rate limits and errors (`code` field, 429) are handled. `health_check` now verifies the key with an authenticated `GET /resumes` (distinguishes unavailable / auth failure / rate limit / transport / ok) and honours a custom `OFFERBOMBER_RXRESUME_URL`.

**Live status:** the full clone → fill → export → validate loop was verified against the real service with a real key (2026-11-20): a PDF was produced and passed all automated checks. Model-layer planning in that run used the deterministic provider (no host-model credentials were available); it is not a real model call.

## Data sources (verified 2026-11-19)

| Source | Endpoint | Auth | Verified result |
|---|---|---|---|
| Greenhouse | `GET boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true` | none | 781 jobs (token `stripe`) |
| Lever | `GET api.lever.co/v0/postings/{token}?mode=json` | none | 10 jobs (token `leverdemo`) |
| Ashby | `GET api.ashbyhq.com/posting-api/job-board/{token}?includeCompensation=true` | none | 81 jobs (token `ashby`) |

Field names come from official docs. Lever's public list has no `createdAt`; Ashby has no job `id` — neither is fabricated.

## Dedup and resilience

1. Same platform + external ID; 2. same canonical URL; 3. same company/title/location with description similarity ≥ 0.88.
`normalize_key` is Unicode-safe: NFKC, casefold, punctuation→separator, CJK characters preserved, whitespace inside CJK runs collapsed. Distinct Chinese company or job names are not merged.

A malformed response, a bad record or a failed DB write in one source is isolated (SAVEPOINT per record, commit per source) and logged; `sources_partial`, `record_errors` and `fully_succeeded` prevent a partial run from being reported as a full success.

## Retrieval

Structured skill tags + SQLite FTS5 BM25 + deterministic keyword scoring. Because SQLite's default tokenizer does not segment Chinese, CJK runs and their bigrams are indexed in a separate column, with a LIKE-style token fallback. A `Reranker` protocol is reserved for future semantic models; no vector database is used yet.

## Database

Alembic owns the schema:

```bash
alembic upgrade head
alembic current
```

The full 25-table task-book schema plus `resume_imports` and the FTS5 virtual table. Phase 1 writes discovery tables; Phase 2 writes profile/education/experience/fact/source/version/import tables. Default DB: `.offerbomber/offerbomber.db` (gitignored).

## Tests

```bash
PYTHONPATH=src pytest tests/ -q        # 207 passed, 1 skipped (verified 2026-11-27, 0.5.0rc1)
# The single skip is the real-Gmail integration test, enabled only with explicit
# user authorization (OFFERBOMBER_LIVE_GMAIL_TEST=1). No mock is counted as real.
```

The authoritative test count is the number reported by an actual `pytest -q` run, never a count of test functions. See `.github/workflows/ci.yml` — CI runs the same suite on Python 3.12 with no real credentials.

Coverage includes Chinese dedup, malformed source isolation, single-record isolation, PDF extraction, duplicate PDF import, full experience creation, fact addition, version history, archive/restore, Chinese and English retrieval, requirement ranking, unconfirmed-fact exclusion, snapshot immutability, restart persistence, a fresh Alembic upgrade, FTS/revision consistency and atomic rollback on index failure (Phase 3 Part A), all model failure classes and safety guards, model parsing truthfulness, JD evidence separation, reranking ID validation, smart-planning budget/provenance, Reactive Resume mapping/validation/mock-HTTP flow, four end-to-end scenarios (ML job, quant job, submission-not-accepted, service failure), and the Phase 3.2 hardening suite (`test_phase32_hardening.py`): FactAudit/body/snapshot text identity on rejected rewrites, untrusted-skill rejection, research-vs-publication classification, publication-status preservation, target-position resolution, and authenticated health-check codes (ok/401/429/503/timeout/no-key).

## Known limitations

- Scanned-PDF OCR is not available; the model parser explicitly reports unusable text instead of pretending success. Complex two-column reading order needs manual review.
- `official_careers` is implemented for configured career URLs. `search_engine`, `xiaohongshu_public` and `auto_expand_companies` still require the user's configured provider and are not enabled without it.
- WorkBuddy and DeepSeek Harness adapters are implemented against documented interfaces but **not live-verified** (no credentials/runtime here). The optional `openai_compatible` adapter was live-verified with a real DeepSeek key (2026-11-20) for structured JD analysis; it is off by default. Without any configured real provider, `auto` uses Mock and says so.
- Reactive Resume generation requires a real API key and a source resume id; automated PDF checks cannot certify visual layout — human preview is required.
- Email sending, applications, reports and scheduling ARE implemented locally. Gmail is only an optional provider; QQ, 163, 126, Outlook, 139, 189 and custom IMAP/SMTP accounts are configured with `offerbomber email setup` and stored in the OS keyring (or an explicit protected local file). Credentials are never written to config, SQLite or MCP output; real sends still require human approval. The MCP server is implemented (36 tools, stdio transport).
- Recruitment email classification, thread association and event extraction are implemented. Low-confidence or unassociated messages enter the human-review queue instead of changing application state.
- AUTO mode is off by default. A background worker sends only when a valid, revocable, scope-limited `AutomationGrant` exists; MANUAL mode still honours an explicit human-approved token and a global pause never cancels that single approved action. A 1000-message backlog, a failure in the middle of a batch, UIDVALIDITY changes, duplicate sync and user/account isolation are covered by loopback protocol tests.
- No real external mailbox, real recipient, Microsoft Graph login or host MCP session was used in this release candidate; those remain unverified and are never reported as passing.

## License

Apache License 2.0 (`LICENSE`), consistent with `pyproject.toml`.
