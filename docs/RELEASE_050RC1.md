# OfferBomber 0.5.0rc1

Release candidate for general-purpose job hunting. No new product scope was added in
this cycle; the work hardens the existing flows and makes the release installable.

## What changed

- IMAP sync now reads UIDs in ascending order, takes the oldest unseen batch and
  advances the persistent cursor only after each message commits. UIDVALIDITY
  changes, deleted UIDs, gaps, empty mailboxes, duplicate sync, two accounts and
  two users are covered by loopback protocol tests.
- `MANUAL` mode honours a single out-of-band human approval. The global pause
  blocks background automation only, never that explicit approved action.
- AUTO mode now has a real worker: scoped, revocable grants are checked for
  user, account, profile, channel, job/company/recipient evidence, daily, weekly
  and per-company limits. Sends use an atomic SQLite reservation, audit records
  and delivery reconciliation. `UNKNOWN_DELIVERY` is never retried blindly.
- Keyring is a declared runtime dependency. `offerbomber email setup` detects
  provider presets from the address, asks for an authorization code without
  echoing it, offers an explicit protected-file fallback, and reports the
  actual IMAP/SMTP probe result.
- Recruitment email handling keeps unassociated, low-confidence, ambiguous-time
  and instruction-like messages in the human queue instead of changing status.
- Verified company sources and periodic discovery tasks are persisted and
  reused; search snippets are not treated as full job descriptions.

## Verification levels

- Offline unit and integration tests: `207 passed, 1 skipped` on 2026-11-27.
- Local protocol: loopback SMTP/IMAP covers a 1000-message backlog, mid-batch
  failure and recovery, two users, two mailboxes, concurrent workers and the
  send → receive → sync → classify → report loop.
- Fresh install: clean Python 3.12 venv, editable install, `init`, `doctor`,
  `agent status` and a non-interactive `email setup` smoke check all passed.
- Migration: upgrade → downgrade → upgrade plus data retention from the
  Phase 4.1 schema passed on an isolated database.
- Not verified: real external mailboxes, real recipients, Microsoft Graph
  OAuth login, Reactive Resume live rendering, hosted MCP session and host
  connectors. The single skipped test needs explicit real-mail authorization.

## Known limitation

Outlook has an OAUTHBEARER/XOAUTH2 protocol adapter, but the interactive OAuth
login and refresh wizard is not implemented. Users must supply a valid access
token themselves; that limitation is reported in `CAPABILITY_STATUS`.
