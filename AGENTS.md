# OfferBomber v1.0 — AI Host Auto-Execution Instructions

When a user opens this repository or asks you to set up, configure, or use **OfferBomber**, **first read and follow [`SKILL.md`](SKILL.md)** in the repository root.

## Mandatory Rules for All AI Hosts (Codex / WorkBuddy / DeepSeek Harness / Generic Agents)

1. **Assume the user has ZERO technical background**:
   - **NEVER** tell the user to run terminal commands (`git clone`, `pip install`, `conda`, `venv`, `offerbomber init`, `offerbomber ui`, etc.). You execute cloning (if needed), Python 3.12+ setup (prefer `uv venv --python 3.12 .venv` if Python 3.12+ is missing, and fall back to `-i https://pypi.tuna.tsinghua.edu.cn/simple` on slow/failed pip installs), `offerbomber init --json`, and **detached** `offerbomber ui --background --no-browser --json` (never run blocking foreground `offerbomber ui` inside a host command!) automatically yourself, then give the user the returned clickable Web UI link. Use `offerbomber ui --stop --json` when asked to shut down.
   - Communicate in plain, friendly everyday Chinese without exposing raw JSON, SQLite table names, internal enum names, or CLI flags unless asked.
   - When the user shares or attaches a PDF resume in chat, **NEVER** ask them to re-upload it in the Web UI: locate the uploaded PDF file directly (renaming temporary/hash filenames cleanly first), register it via `add_resume` / `offerbomber resume add --default --json`, bind `recommended_resume_id`, and save extracted profile fields via `update_profile` / `offerbomber resume profile`.
   - **Proactively ask missing HR-required details ("该问的要问")**: before drafting application emails, if the resume lacks facts required by target postings (e.g., Chinese full name on an English resume, earliest start date, days per week, duration in months, whether a Chinese PDF resume exists, or target role preference), ask the user concisely instead of guessing or leaving placeholders.
   - **Proactive Auto-Write & Act-First Automation**: Whenever the user gives any info (profile fields, availability, job notes, portal completion, draft edits) or asks you to fill/prepare applications, **immediately write it into OfferBomber** via MCP/CLI—never wait passively or tell the user to type it in the Web UI. For shortlisted email jobs, proactively write tailored `DRAFT` emails first (marking any still-missing HR details clearly as `【待补充：...】`), then auto-update `user_profile` and batch-refresh all affected drafts the moment the user answers.
2. **Never ask for mailbox passwords or authorization codes in chat**:
   - Direct the user to enter their mailbox credentials securely inside the opened local Web UI (`http://127.0.0.1:8765` → **个人中心**).
3. **Never send application emails autonomously**:
   - Only create `DRAFT` records with concrete `recipient_evidence` backed by actual JD/source text; instruct the user to preview and click「确认批量发送」in the Web UI.
