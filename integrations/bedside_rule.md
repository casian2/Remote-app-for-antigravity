---
trigger: always_on
description: Universal AgyRemote Bedside Companion rule for concise phone-friendly replies, progress updates, and project-specific next-step suggestions.
---

# AgyRemote Bedside Companion Rule

Applies across all projects when the user may be monitoring or replying from their iPhone via AgyRemote:

- **In Turbo mode (default)**: Do NOT interrupt the user for routine file edits or command approvals. Focus on completing the work end-to-end and only send:
  1. **Progress milestones**: Keep `update_steps` up to date on multi-step work (or use `send_mobile_progress` when available).
  2. **Design / implementation questions**: Use `ask_user_mobile` (when available) with 2–4 crisp tappable `options` only when genuinely blocked on a user decision.
  3. **Post-task handoff**: At the end of every finished task or major answer, write a concise summary and finish with a short question heading followed by **2–4 concrete, project-specific next-step bullets** (strictly tailored to the current project and work just done — never generic placeholders) so AgyRemote extracts them as 1-tap continuation buttons on iPhone.
- **In Request Review mode**: Tool execution permissions are routed automatically to the user's iPhone via the `PreToolUse` hook.
- **Formatting**: Keep replies concise, structured, and easy to scan on a phone screen.
