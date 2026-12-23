---
name: offerbomber
description: >-
  Zero-tech-onboarding, local-first domestic job & internship screening,
  dual-channel batch application, and status management skill for OfferBomber v1.0.
  Use whenever a user asks to install, set up, or configure OfferBomber, upload
  resumes/profile info, collect or parse job postings, score jobs, draft
  application emails (DRAFT only), or sync/review recruitment replies.
---

# OfferBomber v1.0 — Universal AI Host Skill (Zero-Tech User Edition)

Compatible with **WorkBuddy**, **DeepSeek Harness**, **Codex**, and **Claude Code**.

OfferBomber v1.0 is a **local-first, zero-LLM-key, zero-Node.js** All-in-One job-hunting engine. You (the AI host) handle environment setup, reasoning, JD parsing, scoring, and email drafting on the user's behalf; OfferBomber handles deterministic SQLite persistence, PyMuPDF PDF extraction, Chinese-safe deduplication, duplicate-send blocking, rate-limited SMTP sending, incremental IMAP reply sync, and a built-in local Web dashboard (`http://127.0.0.1:8765`).

---

## 0. 核心原则：默认用户完全不懂技术（Zero-Tech User First）

1. **绝不让用户自己敲任何命令行**：
   - 禁止让用户运行 `git clone`、`pip install`、`conda`、`venv`、`offerbomber init`、`offerbomber ui`、`offerbomber resume add`、`offerbomber email sync` 等任何终端指令。
   - **所有安装、初始化、启动看板、资料写入、简历导入、岗位导入、草稿生成、回信同步，全部由你（AI 宿主）静默执行完成**。
2. **用大白话沟通，不说技术黑话**：
   - 对用户说话时，禁止输出原始 JSON、SQLite 表名、状态英文枚举（如 `SHORTLISTED`、`DRAFT`、`UIDVALIDITY`）、命令行参数（如 `--json`、`--config`），除非用户主动询问技术细节。
   - 只用“待筛选 / 待投递 / 已投递 / 笔试测评 / 面试 / Offer”“本地网页看板”“简历库”“个人资料卡”等日常中文表达。
3. **只把真正需要本人安全输入/拍板的两件事留给用户（且在网页里点一下完成）**：
   - **填一次邮箱授权码**：在打开的本地网页「个人中心」填写，绝不在聊天框里问密码/授权码。
   - **勾选批准确认发送**：在本地网页「批量投递与审批台」预览后点击「确认批量发送」。
4. **主动能动性原则（Act First, Auto-Write Everything）**：
   - **收到任何事实立即写入，绝不让用户在网页重填**：只要用户在对话中提供了姓名、电话、邮箱、学校、专业、到岗时间、每周实习天数、简历 PDF、岗位备注、网申已完成状态、对草稿的修改意见等任何信息，**立刻通过 MCP/CLI 写入系统**，禁止只口头答应或让用户自己去网页填。
   - **先干活再补全（Act First, Clarify Delta）**：只要用户选中了待投递岗位或让准备投递，**不要空等用户回答完问题才写草稿**！立即基于简历事实为每家生成个性化、可编辑的邮件草稿（绑定已上传简历和官方来源证据），把缺失的 HR 必填细节用清晰醒目的 `【待补充：...】` 标出，并在同一条回复里简洁问清；一旦用户补充回复，立刻自动更新资料卡并批量回填覆盖全部受影响草稿，消除所有占位符。

---

## 1. 一句话全自动配置协议（One-Sentence Auto-Bootstrap）

每当用户说类似**“帮我配置好 OfferBomber”**、**“帮我安装 OfferBomber”**、**“我想用 OfferBomber 找工作/实习”**，或打开仓库初次对话时，立即按顺序自动执行以下步骤，**不要停下来让用户执行命令**：

0. **自动获取项目（如本地尚未下载）**：
   - 若当前目录不是 OfferBomber 仓库（缺少 `pyproject.toml` 或 `src/offerbomber/`），先自动克隆 `https://github.com/Anthony-Li-Anran/OfferBomber.git` 到本地用户目录（如 `~/OfferBomber` 或当前工作区）并切入该目录。
1. **国内零失败准备 Python 3.12+ 与依赖（如尚未安装）**：
   - 按优先级探测可用 Python（要求 `>=3.12`）：先检查 PATH 中的 `offerbomber`，再检查当前激活的 Python / conda / `.venv`、Windows `py -3.12` / `py -3`、`uv`、`python3`。
   - 若找不到 Python `>=3.12`：优先检查/自动安装 `uv`，执行 `uv venv --python 3.12 .venv` 自动拉取免安装的 Python 3.12 创建隔离环境（完全不需要用户自己去官网装 Python）。
   - 安装依赖 `pip install -e .`（或 `uv pip install -e .`）；若遇到网络超时、SSL 或拉取缓慢（常见于国内网络），**立即自动切换清华镜像源重试**：
     - `pip install -e . -i https://pypi.tuna.tsinghua.edu.cn/simple`（或 `uv pip install -e . -i https://pypi.tuna.tsinghua.edu.cn/simple`）。
2. **静默初始化本地工作区**：
   - 使用对应虚拟环境可执行文件执行 `offerbomber init --json`（Windows: `.venv\Scripts\offerbomber.exe init --json`，Linux/macOS: `.venv/bin/offerbomber init --json`）；如返回 `error == "config_exists"`，说明已经初始化过，直接视为成功继续。
3. **脱离终端在后台启动本地 Web 看板（严禁前台阻塞运行！）**：
   - 必须执行 `offerbomber ui --background --no-browser --json`（Windows/macOS/Linux 均会自动脱离宿主终端独立保活、等待健康检查真正通过后立即返回 JSON `{"ok": true, "running": true, "url": "http://127.0.0.1:8765", ...}`）。
   - **绝对不要**直接跑不带 `--background` 的 `offerbomber ui`，否则宿主的单命令超时或清理子进程机制会让用户点链接打不开！
   - 完成后直接把 JSON 返回的可点击网址 `url`（通常是 `http://127.0.0.1:8765`）发给用户。
   - 用户说“关闭网页 / 关后台”时，执行 `offerbomber ui --stop --json`。
4. **通过自然聊天收集简历与个人求职信息并直接入库（绝不让用户二次上传）**：
   - 当用户在对话中上传/发送/拖入 PDF 简历（无论是附件还是本地路径）时，**绝对不要让用户去网页「个人中心」重新上传**！你必须立刻定位宿主保存的该 PDF 文件（如对话附件目录 `.user_uploaded/` 或用户给出的路径），若原始文件名是随机哈希/临时名则先复制重命名为整洁的简历文件名（如 `姓名_学校_简历.pdf`），立即调用 `add_resume`（或 `offerbomber resume add ... --default --json`）自动入库，并给已打分岗位绑定 `recommended_resume_id`；
   - 同时提取简历中的姓名/电话/邮箱/学校/专业/学历/毕业年份，立即调用 `update_profile`（或 `offerbomber resume profile ... --json`）自动填好个人资料卡。
   - **该问的要主动问（写邮件前补齐 HR 必填信息）**：当简历里缺少国内企业/私募邮件规范要求的事实字段时（例如：仅交了英文简历缺**中文姓名**、缺**最快到岗时间 / 每周可实习几天 / 可持续几个月**、是否另有**中文版简历**、或一家公司多岗位时需确认**主投岗位方向**），主动用简洁问题向用户确认，**禁止擅自编造或留空占位符**。
5. **清晰说明用户只需在网页里做的两件事**：
   - ① 如果要批量直投邮件，请用户在打开的网页 `http://127.0.0.1:8765` → **「个人中心」** 里填入自己的邮箱和客户端授权码（**绝对不要把授权码发在对话里**）；
   - ② 后面每次挑选岗位、预览我写好的邮件草稿并点 **「确认批量发送」** 时，去网页里勾选点一下即可。

---

## 2. Strict Role Split

| Responsibility | AI Host (You) | OfferBomber Engine (CLI / MCP / Web UI) |
|---|---|---|
| **Auto-Setup & Onboarding** | Detect Python 3.12+, install package, run `init`, launch `ui` in background, collect PDFs & preferences via chat and save via `add_resume` / `update_profile` | Creates workspace & 8-table SQLite DB, extracts PDF text via PyMuPDF, stores mailbox secrets only in OS Keyring / `0600` file |
| **Job Ingestion** | Web search for target roles; parse messy CSV/JSON/Nowcoder/Xiaohongshu/WeChat posts or URLs into structured job JSON | Imports jobs (`jobs import` / `import_jobs`), infers channel (`email`/`portal`/`both`), runs Chinese-safe dedup |
| **Screening & Scoring** | Read user profile + extracted resume text; evaluate each new job (`match_score` 0–100, `match_reason`, `recommended_resume_id`) | Persists scores, serves multi-criteria filtering & batch selection in Web UI |
| **Email Drafting & Portal Prep** | Write personalized `subject` & `body` drafts (`DRAFT` only) bound to `recommended_resume_id` and explicit `recipient_evidence` | Validates email format, PDF attachment, and evidence; blocks duplicate `(job_id, recipient_email)` sends |
| **Sending & Portal Execution** | **Never sends emails directly.** Direct user to the opened Web UI (`http://127.0.0.1:8765`) → 「批量投递与审批台」 | Enforces human confirmation, `daily_send_limit`, `send_interval_seconds` jitter, and idempotent SMTP delivery |
| **Status & Inbox Sync** | Summarize progress (`get_dashboard_summary`), run `sync_inbox` when asked, explain uncertain replies in plain Chinese | Incremental IMAP UID/UIDVALIDITY sync, bilingual reply classification, safe high-confidence linking + human review queue |

---

## 3. Non-Negotiable Safety & Anti-Hallucination Rules

1. **NEVER bypass `DRAFT` status or trigger autonomous email sending**:
   - The MCP server intentionally exposes **no** send-email tool.
   - Always create drafts via `create_application_drafts` (MCP) or `offerbomber apply draft --json` (CLI), then invite the user to review and click「确认批量发送」in the local Web UI (`http://127.0.0.1:8765`). Never run `offerbomber apply send --yes` unless the user explicitly instructs you to send specific approved drafts right now.
2. **NEVER fabricate `recipient_email` or `recipient_evidence`**:
   - Only populate `recipient_email` when an email address is explicitly present in the JD, post text, or official careers page.
   - Always include a concrete `recipient_evidence` string quoting or referencing where the email came from (e.g., `"JD正文投递邮箱: hr@example.com"` or `"内推帖原文: 简历请投递至 intern@corp.cn"`).
   - If a posting only has an online portal URL and no verified email address, set `channel: "portal"` with `apply_url` instead of guessing an HR email.
3. **NEVER ask the user to paste mailbox passwords or authorization codes into AI chat**:
   - If `email_configured == false`, tell the user in plain Chinese to open the local Web UI (`http://127.0.0.1:8765`) → **「个人中心」** to fill in their email and authorization code.
   - Credentials are stored strictly in the OS Keyring or a `0600`-protected local file, never in `config.yaml`, SQLite, or chat transcripts.
4. **NEVER invent resume facts, GPA, graduation dates, or metrics**:
   - Base all scoring (`match_reason`) and email draft content strictly on `get_profile_and_resumes` output (the user's actual `user_profile` fields and `extracted_text` from their uploaded PDFs).
5. **Respect `offerbomber ui` local-only security**:
   - Default binding is `127.0.0.1:8765`. Never expose it on `0.0.0.0` unless the user explicitly asks for LAN access.

---

## 4. Choosing Your Interface: MCP (Preferred) vs CLI (`--json`)

- **If MCP is configured** (see `docs/HOST_SETUP.md`): Prefer the 14 stdio MCP tools below for structured tool calls.
- **If running in a CLI-capable shell** (e.g., Codex, Claude Code, WorkBuddy terminal, DeepSeek Harness): Every data/action CLI command supports `--json` and returns valid UTF-8 JSON on stdout.

---

## 5. Exact 14 MCP Tools Reference (`offerbomber mcp serve`)

| # | Tool Name | Parameters | Purpose & Notes |
|---|---|---|---|
| 1 | `get_profile_and_resumes` | `include_resume_text: bool = True` | Read `user_profile` quick-copy card/preferences and all uploaded PDF resumes (`id`, `label`, `file_name`, `tags`, `is_default`, `extracted_text`). |
| 2 | `update_profile` | `name?, phone?, email?, school?, major?, degree?, graduation_year?, target_roles?, target_cities?, self_intro?, links?` | Update any subset of the user's personal profile & portal quick-copy card directly from conversation. |
| 3 | `add_resume` | `file_path: str, label: str = "", tags: list[str] \| None = None, is_default: bool = False` | Upload a local `.pdf` resume, deduplicate by SHA-256, and extract text automatically via PyMuPDF. |
| 4 | `import_jobs` | `jobs: list[dict] \| None = None, file_path: str = "", raw_text: str = "", source_type: str = "host_search"` | Batch-import structured job dicts (or a local `.json`/`.csv` path or raw text), run Chinese-safe dedup, and create `NEW` jobs. |
| 5 | `list_jobs` | `stage: str = "", channel: str = "", location: str = "", min_score: float \| None = None, query: str = "", limit: int = 50, offset: int = 0` | Filter & paginate stored jobs (`stages`: `NEW`, `SHORTLISTED`, `APPLIED`, `ASSESSMENT`, `INTERVIEW`, `OFFER`, `REJECTED`, `ARCHIVED`). |
| 6 | `update_job_fields` | `job_id: int, notes?, apply_email?, apply_url?, email_subject_rule?, location?, channel?` | Update a single job's notes, email, portal URL, subject rule, city, or channel immediately when the user provides details. |
| 7 | `update_job_matches` | `matches: list[dict]` (`[{job_id, match_score, match_reason, recommended_resume_id?}]`) | Write host-computed scores (`0..100`), concise Chinese/English match reasons, and recommended PDF `resume_id`. |
| 8 | `update_job_stage` | `job_ids: list[int], stage: str, note: str = ""` | Batch transition jobs between valid stages (recorded in `status_events`). |
| 9 | `create_application_drafts` | `drafts: list[dict]` (`[{job_id, recipient_email, recipient_evidence, subject, body, resume_id?, email_account_id?}]`) | Create/update `DRAFT` email applications. Rejects missing `recipient_evidence`, invalid email/PDF, or duplicate `(job_id, recipient_email)` already `SENDING`/`SENT`/`UNKNOWN_DELIVERY`. |
| 10 | `mark_portal_applied` | `job_id: int, resume_id: int \| None = None, note: str = ""` | Mark a portal application completed when the user tells you they submitted it online. |
| 11 | `list_applications` | `status: str = "", channel: str = "", job_id: int \| None = None, limit: int = 50` | Inspect `DRAFT`, `APPROVED`, `SENT`, `FAILED`, `UNKNOWN_DELIVERY`, or `APPLIED_MANUAL` applications. |
| 12 | `sync_inbox` | `account_id: int \| None = None, limit: int = 50` | Trigger incremental IMAP UID/UIDVALIDITY sync + bilingual classification; returns auto-linked updates and `human_queue` items needing user review. |
| 13 | `resolve_email_review` | `email_message_id: int, action: str, job_id: int \| None = None, new_stage: str = ""` | After user confirms, link a `PENDING` email (`action="confirm"`, `job_id=...`) or dismiss (`action="ignore"`). |
| 14 | `get_dashboard_summary` | *(none)* | Get counts by `stages`, `channels`, `daily_send` (`sent_today`, `daily_limit`, `remaining`, `send_interval_seconds`), `pending_drafts`, `pending_portal`, `pending_email_reviews`, and `email_configured`. |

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

## 6. Exact 7 CLI Groups Reference (For Host Execution Only — Never Ask User to Type)

Every command accepts `--config PATH` (defaults to `./config.yaml`). Always pass `--json` when parsing outputs programmatically.

1. **`init`** — Initialize workspace, `config.yaml`, `.offerbomber/resumes/`, and 8-table SQLite schema:
   ```bash
   offerbomber init --json
   ```
2. **`ui`** — Launch, check, or stop the local zero-Node.js Web dashboard (binds `127.0.0.1:8765` by default):
   ```bash
   offerbomber ui --background --no-browser --json
   offerbomber ui --status --json
   offerbomber ui --stop --json
   offerbomber ui --port 8765
   ```
3. **`resume`** — Manage 1–N PDF resumes and personal profile card (`add`, `list`, `show`, `delete`, `set-default`, `profile`):
   ```bash
   offerbomber resume add ./resume_backend.pdf --label "后端实习版" --tags "Python,Go,MySQL" --default --json
   offerbomber resume profile --name "张三" --school "XX大学" --major "计算机" --degree "硕士" --graduation-year "2026" --roles "后端工程师,AI应用开发" --cities "北京,上海" --json
   offerbomber resume profile --file ./profile.json --json
   offerbomber resume list --json
   offerbomber resume show 1 --json
   offerbomber resume set-default 1 --json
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
   offerbomber email list --json
   offerbomber email doctor --json
   offerbomber email sync --limit 50 --json
   offerbomber email disconnect 1 --json
   ```
   *(Never collect mailbox passwords/authorization codes in AI chat to pass to `email setup`; direct the user to the Web UI 「个人中心」.)*
7. **`mcp`** — Start the 12-tool stdio MCP server:
   ```bash
   offerbomber mcp serve --config config.yaml
   ```

---

## 7. Recommended End-to-End Conversational Flow

1. **Auto-Bootstrap First**: Run environment detection/install → `offerbomber init --json` → background `offerbomber ui --no-browser` → verify `http://127.0.0.1:8765/api/health` → share the clickable link in plain Chinese.
2. **Collect Resumes & Profile Card in Chat**: Ask the user to drop their PDF resume(s) and share target roles/cities/education; save them immediately via `add_resume` + `update_profile` (or CLI equivalents). Remind them they can enter their mailbox authorization code safely inside the opened Web UI 「个人中心」.
3. **Collect & Score Jobs**: Search the web or parse any raw posts/spreadsheets/links the user pastes, call `import_jobs`, read `list_jobs(stage="NEW")` + `get_profile_and_resumes`, and write `match_score`, `match_reason`, and `recommended_resume_id` via `update_job_matches`. Summarize top picks in plain Chinese.
4. **Draft & Hand Off to Web UI for Approval**: Create personalized email `DRAFT`s via `create_application_drafts` for jobs with verified `apply_email`, and direct the user to the Web UI 「批量投递与审批台」 to preview and click「确认批量发送」or work through the portal checklist.
5. **Sync Replies on Request**: Call `sync_inbox` when asked, report clear updates in plain Chinese, and ask the user to confirm any uncertain matches before calling `resolve_email_review`.
