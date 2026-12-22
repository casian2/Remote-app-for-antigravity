#!/usr/bin/env python3
"""Safely installs AgyRemote hooks & bedside rule into a target project's .agents/ folder."""
from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _global_config_dirs() -> list[Path]:
    home = Path.home()
    dirs = [home / ".gemini" / "config"]
    snap_cfg = home / "snap" / "antigravity-cli" / "common" / ".gemini" / "config"
    if snap_cfg.parent.exists():
        dirs.append(snap_cfg)
    return dirs


def _write_hooks(hooks_dst: Path) -> None:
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

    existing: dict = {}
    if hooks_dst.exists():
        try:
            existing = json.loads(hooks_dst.read_text(encoding="utf-8"))
        except Exception:
            existing = {}
    existing["agy-remote-bedside"] = hooks_src["agy-remote-bedside"]
    hooks_dst.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")


def install_global(*, include_hooks: bool = False) -> None:
    rule_src = REPO_ROOT / "integrations" / "bedside_rule.md"
    for cfg_dir in _global_config_dirs():
        rules_dir = cfg_dir / "rules"
        rules_dir.mkdir(parents=True, exist_ok=True)
        rule_dst = rules_dir / "agy-remote-bedside.md"
        shutil.copyfile(rule_src, rule_dst)
        print(f"[OK] Installed universal bedside rule into {rule_dst}")
        if include_hooks:
            hooks_dst = cfg_dir / "hooks.json"
            _write_hooks(hooks_dst)
            print(f"[OK] Installed global hooks into {hooks_dst}")


def install_into_project(project_dir: Path) -> None:
    agents_dir = project_dir / ".agents"
    rules_dir = agents_dir / "rules"
    rules_dir.mkdir(parents=True, exist_ok=True)

    hooks_dst = agents_dir / "hooks.json"
    _write_hooks(hooks_dst)

    rule_dst = rules_dir / "agy-remote-bedside.md"
    shutil.copyfile(REPO_ROOT / "integrations" / "bedside_rule.md", rule_dst)

    mcp_script = str((REPO_ROOT / "integrations" / "mcp" / "agy_remote_mcp.py").resolve())
    print(f"[OK] Installed hooks into {hooks_dst}")
    print(f"[OK] Installed bedside rule into {rule_dst}")
    print("\nTo register the optional MCP server globally with Antigravity CLI, run:")
    print(f"  agy mcp add agy-remote -- python3 {mcp_script}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Install AgyRemote hooks & universal bedside rule")
    parser.add_argument("--project", help="Path to target workspace directory")
    parser.add_argument(
        "--global",
        dest="install_global_flag",
        action="store_true",
        help="Install universal bedside rule globally for all Antigravity projects",
    )
    parser.add_argument(
        "--with-hooks",
        action="store_true",
        help="When used with --global, also install hooks.json globally (avoid if projects already have .agents/hooks.json)",
    )
    args = parser.parse_args()
    if not args.project and not args.install_global_flag:
        parser.error("Provide --project <dir> and/or --global")
    if args.install_global_flag:
        install_global(include_hooks=args.with_hooks)
    if args.project:
        target = Path(args.project).expanduser().resolve()
        if not target.exists() or not target.is_dir():
            raise SystemExit(f"Project directory does not exist: {target}")
        install_into_project(target)


if __name__ == "__main__":
    main()
