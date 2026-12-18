---
name: offerbomber
description: >-
  Local-first domestic job & internship screening, dual-channel batch application,
  and status management skill for OfferBomber v1.0. Use when helping a user
  onboard (resumes, profile card, mailbox guidance), collect/parse job postings
  into structured JSON, score jobs against PDF resumes, draft personalized job
  application emails (DRAFT only), or sync/review recruitment replies.
---

# OfferBomber v1.0 — Universal AI Host Skill

Compatible with **WorkBuddy**, **DeepSeek Harness**, **Codex**, and **Claude Code**.

OfferBomber v1.0 is a **local-first, zero-LLM-key, zero-Node.js** All-in-One job-hunting engine. You (the AI host) supply all reasoning and language generation using your own host model; OfferBomber provides deterministic SQLite persistence, PyMuPDF PDF extraction, Chinese-safe deduplication, duplicate-send blocking, rate-limited SMTP sending, incremental IMAP reply sync, and a built-in local Web dashboard (`offerbomber ui`).

---

## 1. Strict Role Split

| Responsibility | AI Host (You) | OfferBomber Engine (CLI / MCP / Web UI) |
|---|---|---|
| **Onboarding** | Guide user through `offerbomber init`, uploading PDFs, editing profile card, and setting up email locally | Creates workspace & 8-table SQLite DB, extracts PDF text via PyMuPDF, stores secrets in OS Keyring / `0600` file |
| **Job Ingestion** | Web search for target roles; parse messy CSV/JSON/Nowcoder/Xiaohongshu/WeChat posts or URLs into structured job JSON | Imports jobs (`jobs import` / `import_jobs`), infers channel (`email`/`portal`/`both`), runs Chinese-safe dedup |
| **Screening & Scoring** | Read user profile + extracted resume text; evaluate each `NEW` job (`match_score` 0–100, `match_reason`, `recommended_resume_id`) | Persists scores, serves multi-criteria filtering & batch `SHORTLISTED`/`ARCHIVED` selection in Web UI |
| **Email Drafting & Portal Prep** | Write personalized `subject` & `body` drafts (`DRAFT` only) bound to `recommended_resume_id` and explicit `recipient_evidence` | Validates email format, PDF attachment, and evidence; blocks duplicate `(job_id, recipient_email)` sends |
| **Sending & Portal Execution** | **Never sends emails directly.** Direct user to `offerbomber ui` (Batch Approval tab) or local `offerbomber apply send` | Enforces human confirmation, `daily_send_limit`, `send_interval_seconds` jitter, and idempotent SMTP delivery |
| **Status & Inbox Sync** | Summarize kanban progress (`get_dashboard_summary`), trigger `sync_inbox` when asked, suggest review resolutions | Incremental IMAP UID/UIDVALIDITY sync, bilingual reply classification, safe high-confidence linking + human review queue |

---

## 2. Non-Negotiable Safety & Anti-Hallucination Rules

1. **NEVER bypass `DRAFT` status or trigger autonomous email sending**:
   - The MCP server intentionally exposes **no** send-email tool.
   - Always create drafts via `create_application_drafts` (MCP) or `offerbomber apply draft --json` (CLI), then instruct the user to review and confirm batch sending in `offerbomber ui` (Batch Approval tab) or run `offerbomber apply send --yes` explicitly in their local terminal.
2. **NEVER fabricate `recipient_email` or `recipient_evidence`**:
   - Only populate `recipient_email` when an email address is explicitly present in the JD, post text, or official careers page.
   - Always include a concrete `recipient_evidence` string quoting or referencing where the email came from (e.g., `"JD正文投递邮箱: hr@example.com"` or `"内推帖原文: 简历请投递至 intern@corp.cn"`).
   - If a posting only has an online portal URL and no verified email address, set `channel: "portal"` with `apply_url` instead of guessing an HR email.
3. **NEVER ask the user to paste mailbox passwords or authorization codes into AI chat**:
   - If the user has not configured an email account (`email_configured == false`), tell them to run `offerbomber email setup` in their local terminal OR configure it in `offerbomber ui` → **个人中心 (Settings / Email)** view.
   - Credentials are stored strictly in the OS Keyring or a `0600`-protected local file, never in `config.yaml`, SQLite, or chat transcripts.
4. **NEVER invent resume facts, GPA, graduation dates, or metrics**:
   - Base all scoring (`match_reason`) and email draft content strictly on `get_profile_and_resumes` output (the user's actual `user_profile` fields and `extracted_text` from their uploaded PDFs).
5. **Respect `offerbomber ui` local-only security**:
   - Default binding is `127.0.0.1:8765`. Never instruct the user to expose it on `0.0.0.0` unless they explicitly ask for LAN access.

---

## 3. Choosing Your Interface: MCP (Preferred) vs CLI (`--json`)

- **If MCP is configured** (see `docs/HOST_SETUP.md`): Prefer the 10 stdio MCP tools below for structured tool calls.
- **If running in a CLI-capable shell** (e.g., Codex, Claude Code, WorkBuddy terminal, DeepSeek Harness): Every data/action CLI command supports `--json` and returns valid UTF-8 JSON on stdout.

---

## 4. Exact 10 MCP Tools Reference (`offerbomber mcp serve`)

| # | Tool Name | Parameters | Purpose & Notes |
|---|---|---|---|
| 1 | `get_profile_and_resumes` | `include_resume_text: bool = True` | Read `user_profile` quick-copy card/preferences and all uploaded PDF resumes (`id`, `label`, `file_name`, `tags`, `is_default`, `extracted_text`). |
| 2 | `import_jobs` | `jobs: list[dict] \| None = None, file_path: str = "", raw_text: str = "", source_type: str = "host_search"` | Batch-import structured job dicts (or a local `.json`/`.csv` path or raw text), run Chinese-safe dedup, and create `NEW` jobs. |
| 3 | `list_jobs` | `stage: str = "", channel: str = "", location: str = "", min_score: float \| None = None, query: str = "", limit: int = 50, offset: int = 0` | Filter & paginate stored jobs (`stages`: `NEW`, `SHORTLISTED`, `APPLIED`, `ASSESSMENT`, `INTERVIEW`, `OFFER`, `REJECTED`, `ARCHIVED`). |
| 4 | `update_job_matches` | `matches: list[dict]` (`[{job_id, match_score, match_reason, recommended_resume_id?}]`) | Write host-computed scores (`0..100`), concise Chinese/English match reasons, and recommended PDF `resume_id`. |
| 5 | `update_job_stage` | `job_ids: list[int], stage: str, note: str = ""` | Batch transition jobs between valid stages (recorded in `status_events`). |
| 6 | `create_application_drafts` | `drafts: list[dict]` (`[{job_id, recipient_email, recipient_evidence, subject, body, resume_id?, email_account_id?}]`) | Create/update `DRAFT` email applications. Rejects missing `recipient_evidence`, invalid email/PDF, or duplicate `(job_id, recipient_email)` already `SENDING`/`SENT`/`UNKNOWN_DELIVERY`. |
| 7 | `list_applications` | `status: str = "", channel: str = "", job_id: int \| None = None, limit: int = 50` | Inspect `DRAFT`, `APPROVED`, `SENT`, `FAILED`, `UNKNOWN_DELIVERY`, or `APPLIED_MANUAL` applications. |
| 8 | `sync_inbox` | `account_id: int \| None = None, limit: int = 50` | Trigger incremental IMAP UID/UIDVALIDITY sync + bilingual classification; returns auto-linked updates and `human_queue` items needing user review. |
| 9 | `resolve_email_review` | `email_message_id: int, action: str, job_id: int \| None = None, new_stage: str = ""` | After user confirms, link a `PENDING` email (`action="confirm"`, `job_id=...`) or dismiss (`action="ignore"`). |
| 10 | `get_dashboard_summary` | *(none)* | Get counts by `stages`, `channels`, `daily_send` (`sent_today`, `daily_limit`, `remaining`, `send_interval_seconds`), `pending_drafts`, `pending_portal`, `pending_email_reviews`, and `email_configured`. |

### Structured Job Object Schema for `import_jobs`

When parsing web search results or pasted posts into `jobs: list[dict]`, use these exact fields:

```json
{
  "title": "后端开发实习生（Python/Go）",
  "company": "示例科技有限公司",
  "location": "北京",
  "job_type": "实习",
  "channel": "both",
  "apply_email": "intern-hr@example.com",
  "apply_url": "https://jobs.example.com/intern/123",
  "email_subject_rule": "【校招实习】姓名-学校-后端开发实习生",
  "description": "岗位职责与任职要求全文...",
  "source_type": "host_search",
  "source_url": "https://www.nowcoder.com/discuss/...",
  "external_id": ""
}
```

- `channel`: `"email"` | `"portal"` | `"both"` (optional; OfferBomber auto-infers from `apply_email` & `apply_url` if omitted).
- Keep `source_url` accurate; if multiple jobs come from one aggregation post, `source_url` is preserved without falsely deduplicating distinct `(company, title)` roles.

---

## 5. Exact 7 CLI Groups Reference (`--json`)

Every command accepts `--config PATH` (defaults to `./config.yaml`). Always pass `--json` when parsing outputs programmatically.

1. **`init`** — Initialize workspace, `config.yaml`, `.offerbomber/resumes/`, and 8-table SQLite schema:
   ```bash
   offerbomber init --json
   ```
2. **`ui`** — Launch local zero-Node.js Web dashboard (binds `127.0.0.1:8765` by default):
   ```bash
   offerbomber ui
   offerbomber ui --port 8765 --no-browser
   ```
3. **`resume`** — Manage 1–N PDF resumes (`add`, `list`, `show`, `delete`):
   ```bash
   offerbomber resume add ./resume_backend.pdf --label "后端实习版" --tags "Python,Go,MySQL" --default --json
   offerbomber resume list --json
   offerbomber resume show 1 --json
   offerbomber resume delete 1 --json
   ```
4. **`jobs`** — Import, inspect, score, and transition jobs (`import`, `list`, `show`, `score`, `stage`):
   ```bash
   offerbomber jobs import ./jobs.json --format json --source-type host_search --json
   offerbomber jobs list --stage NEW --limit 50 --json
   offerbomber jobs show 12 --json
   offerbomber jobs score --file ./scores.json --json
   offerbomber jobs score --job-id 12 --score 88 --reason "Python/FastAPI 经历高度匹配" --resume-id 1 --json
   offerbomber jobs stage 12 15 --to SHORTLISTED --note "重点投递" --json
   ```
5. **`apply`** — Draft applications, inspect queue, send with human confirmation, or mark portal applied (`draft`, `list`, `send`, `mark-portal`):
   ```bash
   offerbomber apply draft --file ./drafts.json --json
   offerbomber apply draft --job-id 12 --to intern-hr@example.com --evidence "JD原文投递邮箱" --subject "【后端实习】张三-XX大学" --body "..." --resume-id 1 --json
   offerbomber apply list --status DRAFT --json
   # NEVER run `apply send --yes` without explicit user confirmation in the current turn:
   offerbomber apply send --ids 1,2 --approve --yes --json
   offerbomber apply mark-portal 15 --resume-id 1 --note "官网已提交网申" --json
   ```
6. **`email`** — Mailbox setup, diagnostics, and incremental IMAP sync (`setup`, `list`, `doctor`, `sync`, `disconnect`):
   ```bash
   # Tell the user to run this themselves in a local terminal (NEVER ask for auth code in chat):
   offerbomber email setup
   # Safe read/diagnostics/sync commands for host use:
   offerbomber email list --json
   offerbomber email doctor --json
   offerbomber email sync --limit 50 --json
   offerbomber email disconnect 1 --json
   ```
7. **`mcp`** — Start the 10-tool stdio MCP server:
   ```bash
   offerbomber mcp serve --config config.yaml
   ```

---

## 6. Recommended End-to-End Agent Workflow

1. **Check workspace & onboarding**:
   - Call `get_dashboard_summary` and `get_profile_and_resumes`.
   - If `config.yaml` / DB is missing, guide user to run `offerbomber init` and `offerbomber ui` (or `offerbomber resume add ...`).
   - Check `resumes`: if empty, ask user to upload their PDF resume(s) in Web UI **个人中心** or via `offerbomber resume add`.
   - Check `email_configured`: if `false` and user wants email direct-apply/sync, remind them to configure their mailbox locally via `offerbomber email setup` or Web UI **个人中心** (do **not** collect auth codes in chat).
2. **Collect & Import Jobs**:
   - When the user asks to find jobs or pastes raw posts/tables/URLs, search or parse into structured JSON objects with `apply_email`, `apply_url`, `email_subject_rule`, `location`, `job_type`, and `description`.
   - Call `import_jobs` and report `{created, merged, skipped, errors}`.
3. **Score & Recommend Resumes**:
   - Call `list_jobs(stage="NEW")` and `get_profile_and_resumes(include_resume_text=True)`.
   - Score each job fairly against the user's preferences and resume text; write `match_score`, `match_reason`, and `recommended_resume_id` via `update_job_matches`.
   - Present top matches concisely and tell the user they can bulk-select in `offerbomber ui` (**岗位筛选库**) or tell you which IDs to move to `SHORTLISTED` / `ARCHIVED` via `update_job_stage`.
4. **Prepare Batch Drafts & Portal Checklist**:
   - For `SHORTLISTED` jobs with verified `apply_email` (`channel` in `{"email", "both"}`), generate personalized `subject` (following `email_subject_rule` if present) and concise tailored `body`, quoting exact `recipient_evidence`.
   - Call `create_application_drafts`.
   - Remind user to open `offerbomber ui` → **批量投递与审批台**:
     - **Tab A (邮件批量审批)**: review/edit drafts, check attachments, and click「确认批量发送」.
     - **Tab B (网申半自动清单)**: use the one-click copy Profile Card + portal links and click「标记已投递」.
5. **Sync Replies & Track Status**:
   - On user request, call `sync_inbox`. Report auto-updated interviews/assessments/offers/rejections and list any `human_queue` items with suggested job matches. Only call `resolve_email_review` after the user confirms which job to link or ignore.
