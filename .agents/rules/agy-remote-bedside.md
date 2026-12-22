---
trigger: model_decision
description: Use AgyRemote mobile tools when the user is away from desk / in bed / using iPhone.
---

# AgyRemote Bedside Companion Rule

When the user is away from their desk / in bed / using iPhone via AgyRemote:
- **In Turbo mode (default)**: Do NOT ask the user for routine file-edit or command approvals on their phone. Only send:
  1. **Task completion notifications** (`send_mobile_progress` or `update_steps` milestones) when tasks finish.
  2. **Implementation / design questions** (`ask_user_mobile` with 2-4 crisp tappable `options`) when you genuinely need their input on *how* something should be built.
  3. **Post-task handoff**: after finishing the requested tasks, summarize briefly what was done and offer **2–4 concrete, project-specific next-step suggestions** (not generic prompts) so the user can pick one with a single tap on their iPhone.
- **In Request Review mode**: Tool execution permissions are automatically routed to the user's iPhone via the `PreToolUse` hook.
- Keep messages concise and easy to read on a phone screen.
