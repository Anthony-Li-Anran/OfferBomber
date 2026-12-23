# OfferBomber v1.0 — AI Host Setup & End-to-End Walkthrough

This guide covers connecting **WorkBuddy**, **DeepSeek Harness**, **Codex**, and **Claude Code** to OfferBomber v1.0, followed by step-by-step textual walkthroughs of the entire job-hunting workflow.

## 0. One-Sentence Zero-Command Auto-Setup (Recommended for All Users)

OfferBomber v1.0 ships [`AGENTS.md`](../AGENTS.md), [`CLAUDE.md`](../CLAUDE.md), and [`SKILL.md`](../SKILL.md) in the repository root so **WorkBuddy**, **DeepSeek Harness**, **Codex**, and **Claude Code** automatically know how to install and configure everything without asking non-technical users to run shell commands.

Once the repo is cloned or opened in your AI host, the user simply says:
> *“请帮我把 https://github.com/Anthony-Li-Anran/OfferBomber 下载到本地，先阅读项目里的 `SKILL.md`，按里面的全自动配置流程帮我装好并启动 OfferBomber 本地网页看板，然后一步步带我开始找工作/实习。”*

The host automatically checks/provisions Python 3.12+ (via `uv` if missing, with Tsinghua PyPI mirror fallback), runs `offerbomber init --json`, starts detached `offerbomber ui --background --no-browser --json` (`http://127.0.0.1:8765`, surviving host command exit), collects the user's PDF resume paths and profile preferences in conversation (`add_resume` + `update_profile` or CLI equivalents), and directs them to the opened Web UI only for entering their mailbox authorization code (**个人中心**) and confirming batch email sends (**批量投递与审批台**). Use `offerbomber ui --status --json` to check or `offerbomber ui --stop --json` to stop.

---

## 1. Host Integration Snippets (Optional Manual / MCP Registration)

OfferBomber works with any AI host in **two ways**:
1. **Skill + CLI (`--json`)**: Point the host at `SKILL.md` / `AGENTS.md` / `CLAUDE.md` in the repository root and let it invoke `offerbomber ... --json` commands in your workspace.
2. **Stdio MCP Server (14 Tools)**: Register `offerbomber mcp serve` (or `python -m offerbomber.integrations.mcp.server`) in your host's MCP configuration with `OFFERBOMBER_MCP_CONFIG` pointing to your `config.yaml`.

> **Security reminder**: Never put mailbox passwords or authorization codes in MCP configs or AI chat. Configure your mailbox in the local Web UI (`offerbomber ui` → **个人中心**) or `offerbomber email setup` in a local terminal.

---

### 1.1 WorkBuddy

1. **Register the Skill**:
   - Place or symlink `SKILL.md` into your WorkBuddy skills directory (or open `d:\OfferBomber` as the active project workspace so WorkBuddy reads `./SKILL.md`).
2. **Configure MCP (`~/.workbuddy/mcp.json`)**:

   **Linux / macOS**:
   ```json
   {
     "mcpServers": {
       "offerbomber": {
         "type": "stdio",
         "command": "/path/to/OfferBomber/.venv/bin/python",
         "args": ["-m", "offerbomber.integrations.mcp.server"],
         "env": {
           "OFFERBOMBER_MCP_CONFIG": "/path/to/OfferBomber/config.yaml"
         }
       }
     }
   }
   ```

   **Windows**:
   ```json
   {
     "mcpServers": {
       "offerbomber": {
         "type": "stdio",
         "command": "D:/OfferBomber/.venv/Scripts/python.exe",
         "args": ["-m", "offerbomber.integrations.mcp.server"],
         "env": {
           "OFFERBOMBER_MCP_CONFIG": "D:/OfferBomber/config.yaml"
         }
       }
     }
   }
   ```
3. **Verify**: Start a WorkBuddy session in the workspace and ask: *"Call `get_dashboard_summary` to verify OfferBomber is connected."*

---

### 1.2 DeepSeek Harness

DeepSeek Harness supports both `SKILL.md` skill loading and stdio MCP server entries.

1. **Skill Path**:
   - Run DeepSeek Harness from the OfferBomber repository root (or copy `SKILL.md` into your DeepSeek Harness skills folder, e.g., `~/.deepseek-harness/skills/offerbomber/SKILL.md`).
2. **MCP Config (JSON / YAML)**:

   **JSON (`~/.deepseek-harness/mcp.json` or project `.mcp.json`)**:
   ```json
   {
     "mcpServers": {
       "offerbomber": {
         "command": "/path/to/OfferBomber/.venv/bin/offerbomber",
         "args": ["mcp", "serve", "--config", "/path/to/OfferBomber/config.yaml"],
         "env": {
           "OFFERBOMBER_MCP_CONFIG": "/path/to/OfferBomber/config.yaml"
         }
       }
     }
   }
   ```

   **YAML equivalent (when using YAML harness config)**:
   ```yaml
   mcp_servers:
     offerbomber:
       transport: stdio
       command: /path/to/OfferBomber/.venv/bin/offerbomber
       args:
         - mcp
         - serve
         - --config
         - /path/to/OfferBomber/config.yaml
       env:
         OFFERBOMBER_MCP_CONFIG: /path/to/OfferBomber/config.yaml
   ```
3. **CLI Fallback**: If running without MCP, DeepSeek Harness can execute `offerbomber ... --json` directly as instructed in `SKILL.md`.

---

### 1.3 Codex (OpenAI Codex CLI)

1. **Skill Path**:
   - Codex automatically discovers `SKILL.md` in the workspace or under `~/.codex/skills/offerbomber/SKILL.md`:
   ```bash
   # Linux / macOS
   mkdir -p ~/.codex/skills/offerbomber
   cp /path/to/OfferBomber/SKILL.md ~/.codex/skills/offerbomber/SKILL.md
   ```
   ```powershell
   # Windows PowerShell
   New-Item -ItemType Directory -Force "$HOME\.codex\skills\offerbomber" | Out-Null
   Copy-Item "D:\OfferBomber\SKILL.md" "$HOME\.codex\skills\offerbomber\SKILL.md"
   ```
2. **Configure MCP (`~/.codex/config.toml`)**:
   ```toml
   [mcp_servers.offerbomber]
   command = "/path/to/OfferBomber/.venv/bin/python"
   args = ["-m", "offerbomber.integrations.mcp.server"]

   [mcp_servers.offerbomber.env]
   OFFERBOMBER_MCP_CONFIG = "/path/to/OfferBomber/config.yaml"
   ```
   *(On Windows, set `command = "D:/OfferBomber/.venv/Scripts/python.exe"` and `OFFERBOMBER_MCP_CONFIG = "D:/OfferBomber/config.yaml"`.)*
3. **CLI Mode**: Inside the repo directory, Codex can also run any of the 7 CLI groups (`offerbomber jobs list --json`, `offerbomber apply draft --file ... --json`, etc.) directly.

---

### 1.4 Claude Code

1. **Skill Path**:
   - Copy `SKILL.md` into project or user Claude skills:
   ```bash
   mkdir -p ~/.claude/skills/offerbomber
   cp /path/to/OfferBomber/SKILL.md ~/.claude/skills/offerbomber/SKILL.md
   ```
   *(Or keep `.claude/skills/offerbomber/SKILL.md` inside your local project directory.)*
2. **Configure MCP (one-liner via CLI or `.mcp.json`)**:

   **Option A — `claude mcp add`**:
   ```bash
   claude mcp add offerbomber \
     -e OFFERBOMBER_MCP_CONFIG=/path/to/OfferBomber/config.yaml \
     -- /path/to/OfferBomber/.venv/bin/python -m offerbomber.integrations.mcp.server
   ```

   **Option B — Project `.mcp.json`**:
   ```json
   {
     "mcpServers": {
       "offerbomber": {
         "command": "/path/to/OfferBomber/.venv/bin/python",
         "args": ["-m", "offerbomber.integrations.mcp.server"],
         "env": {
           "OFFERBOMBER_MCP_CONFIG": "/path/to/OfferBomber/config.yaml"
         }
       }
     }
   }
   ```

---

## 2. End-to-End Textual Walkthrough

Because OfferBomber v1.0 pairs conversational AI hosts with a local zero-Node.js Web UI (`offerbomber ui`), here is the complete step-by-step workflow across all 4 phases.

### Phase 1: Onboarding (Zero-Command Auto-Setup, Multi-Resume PDFs, Profile Card & Mailbox)

1. **AI host initializes the local workspace & launches the detached Web dashboard automatically**:
   - The host installs OfferBomber if needed (via `uv` + Tsinghua mirror fallback), runs `offerbomber init --json`, and launches `offerbomber ui --background --no-browser --json` (`http://127.0.0.1:8765`, bound strictly to localhost and detached so it stays alive after the command finishes).
2. **Share PDF resumes & job preferences in chat (or upload directly in View 4: 个人中心)**:
   - In conversation, the user drops PDF file paths (e.g., `后端实习_字节版.pdf`, `AI算法实习_通用版.pdf`) and shares target roles/cities/education; the AI host saves them immediately via `add_resume` + `update_profile` (or `offerbomber resume add` + `offerbomber resume profile`).
   - OfferBomber extracts PDF text via PyMuPDF and deduplicates by SHA-256 (scanned image-only PDFs surface an explicit warning). Users can also inspect or edit everything anytime in **个人中心**.
3. **Configure your domestic mailbox safely** (**View 4: 个人中心**):
   - Open `http://127.0.0.1:8765` → **个人中心**, enter your email address (e.g., `123456@qq.com` or `name@163.com`). The UI auto-detects the preset (`qq`, `163`, `126`, `139`, `189`, `outlook`, or `custom`) and displays the official instructions for generating a client authorization code (授权码).
   - Enter your authorization code in the local password-masked field (never paste the code into AI chat).
   - Click **保存并测试连通性 (`doctor`)** to verify live IMAP and SMTP authentication. The secret is stored exclusively in your OS Keyring (or a `0600` credential file).

---

### Phase 2: Job Ingestion & Screening

1. **Collect and parse jobs in your AI host**:
   - Prompt your host (WorkBuddy / DeepSeek Harness / Codex / Claude Code):
     > *"帮我整理北京和上海的 2026 暑期后端开发实习岗位，优先有直投邮箱的；再帮我解析下面这段牛客内推帖，一起导入 OfferBomber。"*
   - The host extracts structured fields (`title`, `company`, `location`, `job_type`, `channel`, `apply_email`, `apply_url`, `email_subject_rule`, `description`) and calls `import_jobs` (or `offerbomber jobs import --json`).
   - OfferBomber runs Chinese-safe deduplication (`JobDeduplicator`) and creates `NEW` jobs while merging any duplicate entries without losing stages.
   - *(Alternatively, click **导入岗位** in Web UI View 1 to paste JSON, CSV, or raw text directly.)*
2. **AI host scores and recommends resumes**:
   - Prompt your host: *"读取我的简历文本，对所有 NEW 岗位打分并推荐最匹配的简历。"*
   - The host calls `get_profile_and_resumes` + `list_jobs(stage="NEW")`, evaluates each JD against your actual resume text, and calls `update_job_matches` to save `match_score` (0–100), `match_reason`, and `recommended_resume_id`.
3. **Bulk-screen in Web UI** (**View 1: 岗位筛选库**):
   - Filter by stage (`NEW`), channel (`email`, `portal`, `both`), city, minimum `match_score` (e.g., `>= 75`), or keyword.
   - Review the `match_score` badge, `match_reason`, and recommended resume tag per row.
   - Check the jobs you want to apply to (or click Select All) and click **加入待投递 (`SHORTLISTED`)**; check unwanted postings and click **淘汰归档 (`ARCHIVED`)**.

---

### Phase 3: Batch Email Approval & Semi-Auto Portal Checklist

1. **Generate personalized email drafts in your AI host**:
   - Prompt your host: *"为所有 SHORTLISTED 且支持邮箱投递的岗位撰写个性化求职邮件草稿。"*
   - For each `SHORTLISTED` job with a verified `apply_email`, the host writes a tailored `subject` (respecting `email_subject_rule`) and `body`, cites the exact `recipient_evidence` from the JD/post, binds `recommended_resume_id`, and calls `create_application_drafts`.
   - All records enter `applications` strictly as `DRAFT`—nothing is sent yet.
2. **Review, edit, and batch-send emails** (**View 2 → Tab A: 邮件批量审批**):
   - Open **批量投递与审批台 → 邮件批量审批**.
   - Inspect each draft card: sender account, `recipient_email` + `recipient_evidence` badge, attached PDF resume selector, `subject`, and `body`. Edit any field inline if needed.
   - Select the drafts you approve, click **确认批量发送**, and confirm in the modal dialog.
   - OfferBomber blocks any duplicate `(job_id, recipient_email)` already sent/in-flight, checks `daily_send_limit` (default 30/day), sends via SMTP with randomized `send_interval_seconds` pacing (default 8s), transitions sent jobs to `APPLIED`, and shows a per-item delivery summary.
   - *(If an SMTP connection drops mid-delivery and produces `UNKNOWN_DELIVERY`, OfferBomber blocks blind retries until you explicitly click **标记已发送** or **允许重试** after checking your Sent folder.)*
3. **Complete online portals rapidly** (**View 2 → Tab B: 网申半自动清单**):
   - Switch to **网申半自动清单** to see all `SHORTLISTED` jobs with `portal` or `both` channels.
   - Use the sticky right-hand **网申快捷资料卡** to copy your phone, email, school/major, project links, or self-introduction in one click.
   - Click **一键打开网申链接** to fill the employer's web form using the recommended PDF resume path, then click **标记已投递** back in OfferBomber to move the job to `APPLIED`.

---

### Phase 4: Status Kanban & One-Click Mailbox Sync

1. **Manage full-funnel progress** (**View 3: 投递进度看板**):
   - View applications across columns: `SHORTLISTED` → `APPLIED` → `ASSESSMENT` → `INTERVIEW` → `OFFER` / `REJECTED` (plus optional `ARCHIVED` view).
   - Use the stage dropdown on any card to update status manually, and click the timeline toggle to inspect `status_events`.
2. **Sync recruitment replies in one click**:
   - Click **一键同步邮箱回信** at the top of View 3 (or ask your AI host to call `sync_inbox`).
   - OfferBomber fetches only new messages since `last_uidvalidity` / `last_synced_uid`, classifies them with bilingual rules (`APPLICATION_RECEIVED`, `ASSESSMENT_INVITATION`, `INTERVIEW_INVITATION`, `OFFER`, `REJECTION`, etc.), and checks reply headers (`In-Reply-To` / `References`) plus strong company+title signals:
     - **High-confidence matches** automatically link to the job, advance its stage (never regressing `OFFER`/`REJECTED`/`ARCHIVED`), and log a `StatusEvent` (`trigger="email_sync"`).
     - **Low-confidence, ambiguous, or untrusted emails** land safely in the **待人工确认回信区** panel without modifying any job stage.
3. **Resolve pending reviews**:
   - In **待人工确认回信区**, inspect the email snippet, choose the matching job from the dropdown + **关联并更新阶段**, or click **忽略** for non-recruitment mail.
