# OfferBomber v1.0

**Local-First, All-in-One Domestic Job & Internship Screening, Batch Application, and Status Management System.**

OfferBomber v1.0 is built for students and job seekers targeting domestic full-time and internship roles (校园招聘 / 实习内推 / 社招直投). Instead of forcing heavy backend pipelines, extra LLM API keys, or Node.js build toolchains, OfferBomber pairs your existing AI host (**WorkBuddy / DeepSeek Harness / Codex / Claude Code**) with a fast, deterministic Python + SQLite engine and a built-in zero-build Web dashboard (`offerbomber ui`).

---

## Why OfferBomber v1.0?

- **Local-First & Zero Extra LLM API Key**: OfferBomber contains zero built-in LLM adapters or API key configs. Your AI host handles web search, raw post parsing, JD-vs-resume scoring, and personalized email drafting via `SKILL.md`, `--json` CLI, or stdio MCP.
- **Zero Node.js Build Step**: `pip install -e .` installs everything—including a pure-Python FastAPI/Uvicorn Web dashboard (`HTML + vanilla ES6 JS + CSS`) served on `127.0.0.1`.
- **Domestic Job & Internship All-in-One**:
  - **Dual-Channel Ingestion**: Import from AI host web searches, CSV/JSON campus spreadsheets, or raw Nowcoder/Xiaohongshu/WeChat referral posts with Unicode/Chinese-safe deduplication.
  - **Multi-Resume PDF Library**: Upload 1–N tailored PDF resumes (`PyMuPDF` text extraction) so the host matches each JD to the best resume.
  - **Email Direct-Apply + Semi-Auto Portal Checklist**: Batch-draft personalized emails with evidence-verified recipients alongside a quick-copy Profile Card for online portals.
- **Batch Human Confirmation & Anti-Duplicate Send**:
  - MCP exposes **no** email-sending tool—hosts only write `DRAFT` records.
  - Batch sending requires explicit human confirmation, blocks duplicate `(job_id, recipient_email)` sends (`uq_app_active_job_recipient`), enforces `daily_send_limit`, and paces SMTP deliveries with randomized `send_interval_seconds` jitter.
- **Keyring / `0600` Credential Safety**: Mailbox authorization codes (`QQ`, `163`, `126`, `139`, `189`, `Outlook`, or custom IMAP/SMTP) are stored exclusively in the OS Keyring or a `0600`-protected credential file—never in `config.yaml`, SQLite, logs, or MCP output.

---

## Architecture Overview

```mermaid
flowchart TB
    subgraph Host["AI Host Layer (Zero Extra API Key)"]
        H["WorkBuddy / DeepSeek Harness / Codex / Claude Code"]
        S["SKILL.md / AGENTS.md / CLAUDE.md"]
        M["Stdio MCP Server (14 Tools)"]
    end

    subgraph Interface["Local Interface Layer"]
        CLI["Typer CLI (7 Groups, --json)"]
        UI["Built-in Web Dashboard (offerbomber ui, 127.0.0.1)"]
    end

    subgraph Engine["Deterministic Python Engine"]
        Resumes["Multi-PDF Resume Library (PyMuPDF)"]
        Jobs["Job Store & Chinese-Safe Dedup"]
        Apply["Batch Draft / Approval / Rate-Limited Send"]
        Sync["Incremental IMAP Sync & Bilingual Classifier"]
    end

    subgraph Storage["Local Storage & Credentials"]
        DB[("SQLite (8 Core Tables + Alembic)")]
        Creds["OS Keyring / 0600 Credential File"]
        Mail["IMAP / SMTP (QQ, 163, 126, 139, 189, Outlook, Custom)"]
    end

    H --> S
    S --> CLI
    H --> M
    M --> Engine
    CLI --> Engine
    UI --> Engine
    Engine --> DB
    Apply --> Creds
    Apply --> Mail
    Sync --> Creds
    Sync --> Mail
```

---

## Quickstart

### 零门槛上手（不懂技术也能用）

不需要懂 Python，也不需要自己敲任何终端命令。直接打开你的 AI 宿主（**WorkBuddy / DeepSeek Harness / Codex / Claude Code**），把本项目拉取或打开到本地工作区后，发给它这一句话：

> **“请帮我把这个项目安装到本地并自动配置好 OfferBomber，帮我打开网页看板，然后一步步带我开始找工作/实习。”**

项目内置的 [`SKILL.md`](SKILL.md)、[`AGENTS.md`](AGENTS.md) 与 [`CLAUDE.md`](CLAUDE.md) 会指导 AI 自动完成环境检查、安装、初始化、后台启动本地网页看板（`http://127.0.0.1:8765`），并通过聊天帮你导入 PDF 简历和求职资料卡。你唯一需要自己在网页里操作的只有两件事：
1. 在打开的网页「个人中心」填写邮箱客户端授权码（安全起见绝不发在聊天里）；
2. 在「批量投递与审批台」预览后点击「确认批量发送」。

### 开发者手动安装（可选）

Requires **Python 3.12+** (no Node.js, no Docker, no external database required).

```bash
# 1. Create and activate a virtual environment (or conda env)
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate

# 2. Install OfferBomber (zero Node.js build step)
pip install -e .

# 3. Initialize config.yaml, .offerbomber/resumes/, and the 8-table SQLite DB
offerbomber init

# 4. Launch the local Web dashboard (binds 127.0.0.1:8765 and opens browser)
offerbomber ui
```

For development and running tests:

```bash
pip install -e ".[dev]"
pytest -q
```

---

## Built-in Web Dashboard (`offerbomber ui`) — 4 Views

Running `offerbomber ui` starts a local FastAPI server strictly bound to `127.0.0.1` by default:

1. **岗位筛选库 (Job Screening Library)**
   - Import jobs via JSON, CSV, or pasted raw text.
   - Filter by stage (`NEW` / all), channel (`email` / `portal` / `both`), city, minimum `match_score`, and keyword.
   - Inspect host-written `match_score`, `match_reason`, and recommended PDF resume, then bulk-move selected rows to `SHORTLISTED` or `ARCHIVED`.
2. **批量投递与审批台 (Batch Approval & Portal Checklist)**
   - **Tab A — 邮件批量审批**: Preview recipient address + `recipient_evidence` badge, edit `recipient_email`/`subject`/`body` inline, switch attached PDF resume, resolve any `UNKNOWN_DELIVERY` items, and check rows for **「确认批量发送」** with live daily-quota and rate-limit progress.
   - **Tab B — 网申半自动清单**: View `SHORTLISTED` portal jobs with one-click portal URL open, recommended resume path copy, **「标记已投递」**, and a sticky **网申快捷资料卡** (one-click copy for name, phone, email, school/major/degree/graduation year, links, and self-intro).
3. **投递进度看板 (Status Kanban + Inbox Sync)**
   - Track jobs across `SHORTLISTED` → `APPLIED` → `ASSESSMENT` → `INTERVIEW` → `OFFER` / `REJECTED` (plus `ARCHIVED` toggle) with full `status_events` timeline history.
   - Click **「一键同步邮箱回信」** to fetch new replies incrementally via IMAP UID/UIDVALIDITY, auto-link high-confidence matches, and inspect uncertain/unmatched replies in **待人工确认回信区**.
4. **个人中心 (Profile / Resumes / Email Settings)**
   - Upload 1–N PDF resumes (`PyMuPDF` text preview, tags, default selection, delete).
   - Edit personal job preferences and the portal quick-copy profile card.
   - Configure domestic mailboxes with preset auto-detection (`qq`, `163`, `126`, `139`, `189`, `outlook`, `custom`), run `doctor` connectivity probes, and tune `daily_send_limit` / `send_interval_seconds`.

---

## CLI Reference (7 Command Groups)

Every command supports `--config PATH` (defaults to `./config.yaml`), and data/action commands support `--json`:

| Group | Subcommands | Description |
|---|---|---|
| `offerbomber init` | *(top-level)* | Create `config.yaml`, initialize `.offerbomber/`, run Alembic `upgrade head`, and seed default settings. |
| `offerbomber ui` | *(top-level)* | Start the local zero-Node.js Web UI (`--host 127.0.0.1`, `--port 8765`, `--no-browser`). |
| `offerbomber resume` | `add`, `list`, `show`, `delete`, `set-default`, `profile` | Upload PDF resumes (PyMuPDF text extraction & SHA-256 dedup), manage tags/default, and view/update the profile quick-copy card. |
| `offerbomber jobs` | `import`, `list`, `show`, `score`, `stage` | Import JSON/CSV/text jobs, Chinese-safe dedup, inspect details, write match scores, transition stages. |
| `offerbomber apply` | `draft`, `list`, `send`, `mark-portal` | Create/inspect `DRAFT` applications, confirm & rate-limit send (`--yes`), or mark portal applications done. |
| `offerbomber email` | `setup`, `list`, `doctor`, `sync`, `disconnect` | Guided mailbox setup (Keyring / `0600` file), live IMAP/SMTP diagnostics, incremental sync, disconnect. |
| `offerbomber mcp` | `serve` | Run the 14-tool stdio MCP server (`OFFERBOMBER_MCP_CONFIG`). |

---

## MCP Server (14 Tools, `stdio`)

Start via `offerbomber mcp serve` (or `python -m offerbomber.integrations.mcp.server`):

1. `get_profile_and_resumes` — Fetch `user_profile` and PDF resumes (metadata + extracted text).
2. `update_profile` — Update the personal job-preference & portal quick-copy profile card directly from conversation.
3. `add_resume` — Upload a local PDF resume, deduplicate by SHA-256, and extract text via PyMuPDF.
4. `import_jobs` — Import structured job dicts, local JSON/CSV files, or raw text with Chinese-safe dedup.
5. `list_jobs` — Filter & paginate jobs by stage, channel, location, min score, or keyword.
6. `update_job_fields` — Update a job's notes, email, portal URL, subject rule, city, or channel.
7. `update_job_matches` — Persist `match_score`, `match_reason`, and `recommended_resume_id`.
8. `update_job_stage` — Batch transition jobs between stages and record `status_events`.
9. `create_application_drafts` — Create/update `DRAFT` emails with `recipient_evidence` & anti-duplicate checks.
10. `mark_portal_applied` — Mark an online-portal application completed and advance stage to `APPLIED`.
11. `list_applications` — List `DRAFT`, `APPROVED`, `SENT`, `FAILED`, `UNKNOWN_DELIVERY`, and `APPLIED_MANUAL` records.
12. `sync_inbox` — Run incremental IMAP sync + bilingual reply classification; returns `human_queue` for uncertain items.
13. `resolve_email_review` — Confirm a manual email-to-job match (with optional stage transition) or ignore it.
14. `get_dashboard_summary` — Return stage counts, channel breakdown, daily send quota, and pending action counts.

---

## Mailbox Setup & Credential Safety

- Run `offerbomber email setup` in your terminal or configure it in `offerbomber ui` → **个人中心**.
- **Presets included**: QQ / Foxmail (`qq`), NetEase 163 (`163`), NetEase 126 (`126`), China Mobile 139 (`139`), China Telecom 189 (`189`), Outlook/Hotmail (`outlook`), and custom IMAP/SMTP (`custom`).
- For QQ / 163 / 126 / 139 / 189: enable IMAP/SMTP in webmail settings and generate a **client authorization code (授权码)**—do not use your login password, and **never** paste authorization codes into AI chat.
- Credentials are written only to the OS Keyring (or a `0600` local file when `--backend file` or keyring is unavailable). `config.yaml` and SQLite store zero secrets.

---

## Database Schema (8 Core Tables)

Managed cleanly by Alembic (`src/offerbomber/migrations/versions/0001_v1_initial_schema.py`):

1. `user_profile` — Personal preferences & portal quick-copy profile card.
2. `resumes` — Uploaded PDF resumes, SHA-256 dedup, extracted text, tags, default flag.
3. `jobs` — Deduplicated postings (`NEW`, `SHORTLISTED`, `APPLIED`, `ASSESSMENT`, `INTERVIEW`, `OFFER`, `REJECTED`, `ARCHIVED`).
4. `applications` — Email drafts/deliveries and manual portal records, guarded by partial unique index `uq_app_active_job_recipient` on `(job_id, lower(recipient_email))` for active/sent email applications.
5. `email_accounts` — IMAP/SMTP connection metadata + UID/UIDVALIDITY sync cursor (`credential_ref` only, zero secrets).
6. `email_messages` — Synced replies, bilingual classification, confidence, and human review status.
7. `status_events` — Full audit timeline of stage transitions.
8. `app_settings` — Runtime defaults (`daily_send_limit`, `send_interval_seconds`).

---

## Documentation

- [`SKILL.md`](SKILL.md) — Universal AI host skill instructions (zero-tech one-sentence onboarding for WorkBuddy / DeepSeek Harness / Codex / Claude Code).
- [`AGENTS.md`](AGENTS.md) / [`CLAUDE.md`](CLAUDE.md) — Auto-discovered entry instructions for Codex, Claude Code, and generic agents.
- [`docs/HOST_SETUP.md`](docs/HOST_SETUP.md) — Step-by-step host configuration (`mcpServers` JSON/YAML/CLI) & full end-to-end textual walkthroughs.
- [`docs/V1_PRD_AND_ARCHITECTURE.md`](docs/V1_PRD_AND_ARCHITECTURE.md) — Full product requirements and v1.0 architecture specification.
- [`config.example.yaml`](config.example.yaml) — Minimal v1.0 configuration template.

## License

Apache License 2.0 (`LICENSE`).
