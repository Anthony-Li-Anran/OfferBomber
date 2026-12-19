# OfferBomber v1.0 — Claude Code Instructions

Before responding to any user request in this repository, **read and follow [`SKILL.md`](SKILL.md)**.

## Core Directives

1. **Zero-Tech User Default**:
   - Never ask the user to type shell/terminal commands (`pip`, `conda`, `venv`, `offerbomber init`, `offerbomber ui`, etc.). Automatically detect/prepare Python 3.12+, install the package if needed, run `offerbomber init --json`, launch `offerbomber ui --no-browser` in the background, check `http://127.0.0.1:8765/api/health`, and give the user the clickable link `http://127.0.0.1:8765`.
   - Never ask the user to re-upload a PDF resume they already sent/attached in chat: locate the uploaded PDF file directly (renaming temporary/hash filenames cleanly first), register it via `add_resume` / `offerbomber resume add --default --json`, bind `recommended_resume_id`, and save extracted profile fields via `update_profile` / `offerbomber resume profile`.
   - Proactively ask missing HR-required details before drafting emails (Chinese full name if missing, earliest start date, weekly availability, duration in months, Chinese resume availability, and target role preference) rather than guessing or leaving placeholders.
   - **Proactive Auto-Write & Act-First**: Whenever the user provides any info or asks you to fill/prepare something, immediately write it into OfferBomber via MCP/CLI—never leave it unpersisted or ask the user to manually fill it in the Web UI. For shortlisted email jobs, proactively write tailored `DRAFT` emails immediately (marking missing HR details clearly with `【待补充：...】`) and batch-refresh them once the user replies.
   - Keep responses in plain everyday Chinese with zero developer jargon unless requested.
2. **Credential Safety**:
   - Never ask the user to paste email passwords or authorization codes into chat; guide them to enter credentials locally in the opened Web UI **个人中心**.
3. **Human Confirmation Before Sending**:
   - Only create `DRAFT` email records with explicit `recipient_evidence`; direct the user to the Web UI **批量投递与审批台** to preview and click「确认批量发送」.
