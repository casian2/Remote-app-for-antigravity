#!/usr/bin/env python3
"""Safely installs AgyRemote hooks & bedside rule into a target project's .agents/ folder."""
from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def install_into_project(project_dir: Path) -> None:
    agents_dir = project_dir / ".agents"
    rules_dir = agents_dir / "rules"
    rules_dir.mkdir(parents=True, exist_ok=True)

    hooks_src = json.loads((REPO_ROOT / "integrations" / "hooks.example.json").read_text(encoding="utf-8"))
    # Rewrite script path dynamically to match current repo location
    hook_script = str((REPO_ROOT / "integrations" / "hooks" / "agy_remote_hook.py").resolve())
    for event_list in hooks_src["agy-remote-bedside"].values():
        if isinstance(event_list, list):
            for entry in event_list:
                if isinstance(entry, dict) and "command" in entry:
                    ev = entry["command"].split("--event ")[-1]
                    entry["command"] = f"python3 {hook_script} --event {ev}"
                elif isinstance(entry, dict) and "hooks" in entry:
                    for h in entry["hooks"]:
                        ev = h["command"].split("--event ")[-1]
                        h["command"] = f"python3 {hook_script} --event {ev}"

    hooks_dst = agents_dir / "hooks.json"
    existing: dict = {}
    if hooks_dst.exists():
        try:
            existing = json.loads(hooks_dst.read_text(encoding="utf-8"))
        except Exception:
            existing = {}
    existing["agy-remote-bedside"] = hooks_src["agy-remote-bedside"]
    hooks_dst.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")

    rule_dst = rules_dir / "agy-remote-bedside.md"
    shutil.copyfile(REPO_ROOT / "integrations" / "bedside_rule.md", rule_dst)

    mcp_script = str((REPO_ROOT / "integrations" / "mcp" / "agy_remote_mcp.py").resolve())
    print(f"[OK] Installed hooks into {hooks_dst}")
    print(f"[OK] Installed bedside rule into {rule_dst}")
    print("\nTo register the optional MCP server globally with Antigravity CLI, run:")
    print(f"  agy mcp add agy-remote -- python3 {mcp_script}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Install AgyRemote hooks into a project workspace")
    parser.add_argument("--project", required=True, help="Path to target workspace directory")
    args = parser.parse_args()
    target = Path(args.project).expanduser().resolve()
    if not target.exists() or not target.is_dir():
        raise SystemExit(f"Project directory does not exist: {target}")
    install_into_project(target)


if __name__ == "__main__":
    main()
