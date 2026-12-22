from __future__ import annotations

import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ConfigManager
from .models import (
    ArtifactInfo,
    GitCommit,
    GitFileChange,
    ProjectDetail,
    ProjectSummary,
    SessionDetail,
    SessionSummary,
    StepItem,
    TranscriptMessage,
)

USER_REQ_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)


def _iso_from_mtime(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _maybe_json(val: Any) -> Any:
    if isinstance(val, str):
        s = val.strip()
        if (s.startswith('"') and s.endswith('"')) or (s.startswith("{") and s.endswith("}")) or (s.startswith("[") and s.endswith("]")):
            try:
                return json.loads(s)
            except Exception:
                return val
    return val


def _clean_user_request(raw: str) -> str:
    m = USER_REQ_RE.search(raw)
    if m:
        return m.group(1).strip()
    return raw.strip()


def _run_git(cwd: Path, args: list[str], timeout: float = 3.0) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout
    except Exception:
        return 1, ""


SKIP_BROWSE_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", "DerivedData", "dist", "build", ".mypy_cache"}


def _detect_test_command(pdir: Path) -> list[str] | None:
    venv_pytest = pdir / ".venv" / "bin" / "pytest"
    if venv_pytest.exists():
        return [str(venv_pytest), "-q"]
    if (pdir / "pytest.ini").exists() or (pdir / "pyproject.toml").exists() or (pdir / "tests").is_dir():
        return ["pytest", "-q"]
    if (pdir / "package.json").exists():
        return ["npm", "test", "--", "--watchAll=false"]
    if (pdir / "Cargo.toml").exists():
        return ["cargo", "test"]
    if (pdir / "go.mod").exists():
        return ["go", "test", "./..."]
    return None


class WorkspaceWatcher:
    """Reads Antigravity transcripts/artifacts and local Git project progress."""

    def __init__(self, cfg_mgr: ConfigManager) -> None:
        self.cfg_mgr = cfg_mgr
        # Cache parsed transcripts keyed by (path, mtime_ns, size)
        self._transcript_cache: dict[str, tuple[int, int, dict[str, Any]]] = {}

    def _discover_project_dirs(self) -> list[Path]:
        found: list[Path] = []
        seen: set[str] = set()
        for root_str in self.cfg_mgr.config.workspace_roots:
            root = Path(root_str).expanduser()
            if not root.exists() or not root.is_dir():
                continue
            # If the root itself is a git repo, include it
            if (root / ".git").exists():
                key = str(root.resolve())
                if key not in seen:
                    seen.add(key)
                    found.append(root.resolve())
            try:
                for child in sorted(root.iterdir(), key=lambda p: p.name.lower()):
                    if not child.is_dir() or child.name.startswith("."):
                        continue
                    key = str(child.resolve())
                    if key not in seen:
                        seen.add(key)
                        found.append(child.resolve())
            except PermissionError:
                continue
        return found

    def _parse_transcript(self, conv_dir: Path, source_label: str, project_map: dict[str, str]) -> dict[str, Any]:
        transcript_path = conv_dir / ".system_generated" / "logs" / "transcript.jsonl"
        conv_id = conv_dir.name
        artifacts = self._scan_artifacts(conv_dir)

        if not transcript_path.exists():
            mtime = conv_dir.stat().st_mtime
            return {
                "summary": SessionSummary(
                    id=conv_id,
                    source_dir=source_label,
                    project_name="",
                    title=f"Session {conv_id[:8]}",
                    updated_at=_iso_from_mtime(mtime),
                    artifact_count=len(artifacts),
                ),
                "messages": [],
                "artifacts": artifacts,
                "mtime": mtime,
            }

        st = transcript_path.stat()
        cache_key = str(transcript_path)
        cached = self._transcript_cache.get(cache_key)
        if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
            data = cached[2]
            # Refresh is_active dynamically based on current wall clock
            age_s = max(0.0, time.time() - st.st_mtime)
            data["summary"].is_active = age_s < 25.0
            data["artifacts"] = artifacts
            data["summary"].artifact_count = len(artifacts)
            return data

        messages: list[TranscriptMessage] = []
        title = ""
        focus = ""
        model = ""
        steps: list[StepItem] = []
        last_preview = ""
        detected_project = ""
        path_counts: dict[str, int] = {}

        def _detect_project_in_text(text: str) -> None:
            for proj_path, proj_name in project_map.items():
                if proj_path in text:
                    path_counts[proj_name] = path_counts.get(proj_name, 0) + 1

        try:
            with transcript_path.open("r", encoding="utf-8", errors="replace") as f:
                for raw_line in f:
                    raw_line = raw_line.strip()
                    if not raw_line:
                        continue
                    try:
                        entry = json.loads(raw_line)
                    except json.JSONDecodeError:
                        continue

                    etype = entry.get("type", "")
                    step_idx = int(entry.get("step_index") or 0)
                    ts = str(entry.get("created_at") or "")

                    if etype == "USER_INPUT":
                        text = _clean_user_request(str(entry.get("content") or ""))
                        if text:
                            if not title:
                                title = text.splitlines()[0][:90]
                            last_preview = text[:160]
                            _detect_project_in_text(text)
                            messages.append(
                                TranscriptMessage(step_index=step_idx, role="user", timestamp=ts, text=text)
                            )

                    elif etype == "PLANNER_RESPONSE":
                        if entry.get("model"):
                            model = str(entry["model"])
                        text = str(entry.get("content") or "").strip()
                        thinking = str(entry.get("thinking") or "").strip()
                        raw_tcs = entry.get("tool_calls") or []
                        clean_tcs: list[dict[str, Any]] = []
                        for tc in raw_tcs:
                            if not isinstance(tc, dict):
                                continue
                            name = str(tc.get("name") or "")
                            raw_args = tc.get("args") or {}
                            parsed_args: dict[str, Any] = {}
                            if isinstance(raw_args, dict):
                                for ak, av in raw_args.items():
                                    pv = _maybe_json(av)
                                    parsed_args[ak] = pv
                                    _detect_project_in_text(str(pv))
                            clean_tcs.append({"name": name, "args": parsed_args})

                            if name == "update_focus":
                                fv = parsed_args.get("focus")
                                if isinstance(fv, str) and fv.strip():
                                    focus = fv.strip()
                            elif name == "update_steps":
                                sv = parsed_args.get("steps")
                                if isinstance(sv, list):
                                    parsed_steps: list[StepItem] = []
                                    for s_item in sv:
                                        if isinstance(s_item, dict) and s_item.get("title"):
                                            parsed_steps.append(
                                                StepItem(
                                                    title=str(s_item["title"]),
                                                    status=str(s_item.get("status") or "pending"),
                                                )
                                            )
                                    if parsed_steps:
                                        steps = parsed_steps

                        if text:
                            last_preview = text[:180]
                        if text or clean_tcs or thinking:
                            messages.append(
                                TranscriptMessage(
                                    step_index=step_idx,
                                    role="assistant",
                                    timestamp=ts,
                                    text=text,
                                    thinking=thinking[:800],
                                    tool_calls=clean_tcs,
                                    model=model,
                                )
                            )
                    elif etype == "GENERIC":
                        content = str(entry.get("content") or "")
                        _detect_project_in_text(content[:500])
        except Exception:
            pass

        if path_counts:
            detected_project = max(path_counts.items(), key=lambda kv: kv[1])[0]

        step_done = sum(1 for s in steps if s.status == "done")
        age_s = max(0.0, time.time() - st.st_mtime)
        summary = SessionSummary(
            id=conv_id,
            source_dir=source_label,
            project_name=detected_project,
            title=title or f"Conversation {conv_id[:8]}",
            focus=focus,
            model=model,
            is_active=age_s < 25.0,
            updated_at=_iso_from_mtime(st.st_mtime),
            message_count=len(messages),
            step_done=step_done,
            step_total=len(steps),
            steps=steps,
            artifact_count=len(artifacts),
            last_message_preview=last_preview,
        )
        result = {
            "summary": summary,
            "messages": messages,
            "artifacts": artifacts,
            "mtime": st.st_mtime,
            "conv_dir": str(conv_dir),
            "has_user_input": any(m.role == "user" for m in messages),
        }
        self._transcript_cache[cache_key] = (st.st_mtime_ns, st.st_size, result)
        return result

    def _scan_artifacts(self, conv_dir: Path) -> list[ArtifactInfo]:
        artifacts: list[ArtifactInfo] = []
        try:
            for item in sorted(conv_dir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
                if item.name.startswith(".") or item.is_dir():
                    continue
                if item.suffix.lower() in (".resolved", ".json") and item.name.endswith(".metadata.json"):
                    continue
                if ".resolved" in item.name:
                    continue
                st = item.stat()
                ext = item.suffix.lower()
                artifacts.append(
                    ArtifactInfo(
                        name=item.name,
                        rel_path=item.name,
                        size_bytes=st.st_size,
                        modified_at=_iso_from_mtime(st.st_mtime),
                        is_markdown=ext in (".md", ".markdown", ".txt"),
                        is_image=ext in (".png", ".jpg", ".jpeg", ".webp", ".gif"),
                    )
                )
        except Exception:
            pass
        return artifacts

    def _project_path_map(self) -> dict[str, str]:
        return {str(p): p.name for p in self._discover_project_dirs()}

    def list_sessions(self, limit: int = 30) -> list[SessionSummary]:
        project_map = self._project_path_map()
        candidates: list[tuple[float, Path, str]] = []
        for bdir_str in self.cfg_mgr.config.brain_dirs:
            bdir = Path(bdir_str).expanduser()
            if not bdir.exists() or not bdir.is_dir():
                continue
            label = bdir.parent.name
            try:
                for child in bdir.iterdir():
                    if not child.is_dir() or child.name.startswith("."):
                        continue
                    tpath = child / ".system_generated" / "logs" / "transcript.jsonl"
                    mtime = tpath.stat().st_mtime if tpath.exists() else child.stat().st_mtime
                    candidates.append((mtime, child, label))
            except PermissionError:
                continue

        candidates.sort(key=lambda x: x[0], reverse=True)
        sessions: list[SessionSummary] = []
        seen_ids: set[str] = set()
        for _, conv_dir, label in candidates[: limit * 4]:
            if conv_dir.name in seen_ids:
                continue
            seen_ids.add(conv_dir.name)
            parsed = self._parse_transcript(conv_dir, label, project_map)
            # Filter out internal subagent runs that have no real user prompt
            if not parsed.get("has_user_input", False):
                continue
            sessions.append(parsed["summary"])
            if len(sessions) >= limit:
                break
        return sessions

    def get_session(self, session_id: str, max_messages: int = 80) -> SessionDetail | None:
        if "/" in session_id or "\\" in session_id or ".." in session_id:
            return None
        project_map = self._project_path_map()
        for bdir_str in self.cfg_mgr.config.brain_dirs:
            conv_dir = Path(bdir_str).expanduser() / session_id
            if conv_dir.exists() and conv_dir.is_dir():
                parsed = self._parse_transcript(conv_dir, Path(bdir_str).parent.name, project_map)
                s: SessionSummary = parsed["summary"]
                msgs: list[TranscriptMessage] = parsed["messages"][-max_messages:]
                return SessionDetail(
                    **s.model_dump(),
                    messages=msgs,
                    artifacts=parsed["artifacts"],
                )
        return None

    def resolve_artifact_path(self, session_id: str, filename: str) -> Path | None:
        if any(bad in session_id for bad in ("/", "\\", "..")) or any(bad in filename for bad in ("/", "\\", "..")):
            return None
        for bdir_str in self.cfg_mgr.config.brain_dirs:
            conv_dir = (Path(bdir_str).expanduser() / session_id).resolve()
            candidate = (conv_dir / filename).resolve()
            if candidate.exists() and candidate.is_file() and candidate.parent == conv_dir:
                return candidate
        return None

    def _inspect_git(self, proj_dir: Path, include_commits: bool = True) -> dict[str, Any]:
        is_git = (proj_dir / ".git").exists()
        if not is_git:
            return {
                "is_git": False,
                "branch": "",
                "changes": [],
                "insertions": 0,
                "deletions": 0,
                "commits": [],
            }

        rc_b, out_b = _run_git(proj_dir, ["rev-parse", "--abbrev-ref", "HEAD"])
        branch = out_b.strip() if rc_b == 0 else "HEAD"

        rc_s, out_s = _run_git(proj_dir, ["status", "--porcelain=v1", "-uall"])
        changes_map: dict[str, GitFileChange] = {}
        if rc_s == 0:
            for line in out_s.splitlines():
                if len(line) < 4:
                    continue
                xy = line[:2]
                path = line[3:].strip()
                if " -> " in path:
                    path = path.split(" -> ", 1)[1]
                staged = xy[0] not in (" ", "?")
                status = xy.strip() or "M"
                changes_map[path] = GitFileChange(path=path, status=status, staged=staged)

        total_ins = 0
        total_del = 0
        for diff_args in (["diff", "--numstat"], ["diff", "--cached", "--numstat"]):
            rc_n, out_n = _run_git(proj_dir, diff_args)
            if rc_n == 0:
                for line in out_n.splitlines():
                    parts = line.split("\t")
                    if len(parts) >= 3:
                        ins = int(parts[0]) if parts[0].isdigit() else 0
                        dels = int(parts[1]) if parts[1].isdigit() else 0
                        fpath = parts[2]
                        total_ins += ins
                        total_del += dels
                        if fpath in changes_map:
                            changes_map[fpath].insertions += ins
                            changes_map[fpath].deletions += dels

        commits: list[GitCommit] = []
        if include_commits:
            rc_c, out_c = _run_git(
                proj_dir,
                ["log", "-n", "12", "--pretty=format:%H%x1f%h%x1f%an%x1f%ar%x1f%s"],
            )
            if rc_c == 0:
                for line in out_c.splitlines():
                    parts = line.split("\x1f")
                    if len(parts) == 5:
                        commits.append(
                            GitCommit(
                                sha=parts[0],
                                short_sha=parts[1],
                                author=parts[2],
                                relative_time=parts[3],
                                subject=parts[4],
                            )
                        )

        return {
            "is_git": True,
            "branch": branch,
            "changes": list(changes_map.values()),
            "insertions": total_ins,
            "deletions": total_del,
            "commits": commits,
        }

    def list_projects(self) -> list[ProjectSummary]:
        dirs = self._discover_project_dirs()
        sessions = self.list_sessions(limit=40)
        sessions_by_proj: dict[str, list[SessionSummary]] = {}
        for s in sessions:
            if s.project_name:
                sessions_by_proj.setdefault(s.project_name, []).append(s)

        projects: list[ProjectSummary] = []
        for pdir in dirs:
            g = self._inspect_git(pdir, include_commits=True)
            psess = sessions_by_proj.get(pdir.name, [])
            active_count = sum(1 for s in psess if s.is_active)
            latest_focus = ""
            latest_steps: list[StepItem] = []
            progress_pct: int | None = None
            updated_at = _iso_from_mtime(pdir.stat().st_mtime)

            if psess:
                top = psess[0]
                latest_focus = top.focus or top.title
                updated_at = max(updated_at, top.updated_at)
                for s in psess:
                    if s.steps:
                        latest_steps = s.steps
                        progress_pct = int(round((s.step_done / max(1, s.step_total)) * 100))
                        break

            projects.append(
                ProjectSummary(
                    name=pdir.name,
                    path=str(pdir),
                    is_git=g["is_git"],
                    branch=g["branch"],
                    dirty_count=len(g["changes"]),
                    insertions=g["insertions"],
                    deletions=g["deletions"],
                    last_commit=g["commits"][0] if g["commits"] else None,
                    active_sessions=active_count,
                    total_sessions=len(psess),
                    latest_focus=latest_focus,
                    progress_percent=progress_pct,
                    steps=latest_steps,
                    updated_at=updated_at,
                )
            )

        projects.sort(key=lambda p: (p.active_sessions > 0, p.dirty_count > 0, p.updated_at), reverse=True)
        return projects

    def get_project(self, name: str) -> ProjectDetail | None:
        dirs = {p.name: p for p in self._discover_project_dirs()}
        pdir = dirs.get(name)
        if not pdir:
            return None
        g = self._inspect_git(pdir, include_commits=True)
        psess = [s for s in self.list_sessions(limit=50) if s.project_name == name]
        active_count = sum(1 for s in psess if s.is_active)
        latest_focus = psess[0].focus or psess[0].title if psess else ""
        latest_steps: list[StepItem] = []
        progress_pct: int | None = None
        for s in psess:
            if s.steps:
                latest_steps = s.steps
                progress_pct = int(round((s.step_done / max(1, s.step_total)) * 100))
                break

        return ProjectDetail(
            name=pdir.name,
            path=str(pdir),
            is_git=g["is_git"],
            branch=g["branch"],
            dirty_count=len(g["changes"]),
            insertions=g["insertions"],
            deletions=g["deletions"],
            last_commit=g["commits"][0] if g["commits"] else None,
            active_sessions=active_count,
            total_sessions=len(psess),
            latest_focus=latest_focus,
            progress_percent=progress_pct,
            steps=latest_steps,
            updated_at=psess[0].updated_at if psess else _iso_from_mtime(pdir.stat().st_mtime),
            changes=g["changes"],
            recent_commits=g["commits"],
            sessions=psess,
        )

    def resolve_project_path(self, project_name: str) -> Path | None:
        if not project_name:
            return None
        for p in self._discover_project_dirs():
            if p.name == project_name:
                return p
        return None

    def create_project(self, name: str, *, init_git: bool = True, install_hooks: bool = True) -> Path:
        clean = name.strip()
        if not re.match(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$", clean) or ".." in clean:
            raise ValueError("Nume invalid. Folosește litere, cifre, '-', '_' sau '.' (fără spații/slash).")
        roots = self.cfg_mgr.config.workspace_roots
        if not roots:
            raise ValueError("Niciun workspace root configurat.")
        base_root = Path(roots[0]).expanduser().resolve()
        base_root.mkdir(parents=True, exist_ok=True)
        target = (base_root / clean).resolve()
        if target.parent != base_root:
            raise ValueError("Cale invalidă în afara folderului de proiecte.")
        if target.exists():
            raise FileExistsError(f"Folderul '{clean}' există deja.")
        target.mkdir(parents=True, exist_ok=False)

        if init_git:
            _run_git(target, ["init"], timeout=5.0)

        if install_hooks:
            try:
                from scripts.install_integrations import install_into_project

                install_into_project(target)
            except Exception:
                pass
        return target

    def list_project_files(self, project_name: str, rel_dir: str = "") -> dict[str, Any]:
        pdir = self.resolve_project_path(project_name)
        if not pdir:
            raise FileNotFoundError("Proiect negăsit")
        root = pdir.resolve()
        sub = (root / rel_dir).resolve() if rel_dir else root
        if not str(sub).startswith(str(root)) or not sub.is_dir():
            raise ValueError("Director invalid")

        entries: list[dict[str, Any]] = []
        for item in sorted(sub.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            if item.is_dir() and item.name in SKIP_BROWSE_DIRS:
                continue
            try:
                st = item.stat()
            except OSError:
                continue
            rel = str(item.relative_to(root))
            entries.append(
                {
                    "name": item.name,
                    "path": rel,
                    "is_dir": item.is_dir(),
                    "size_bytes": 0 if item.is_dir() else st.st_size,
                    "modified_at": _iso_from_mtime(st.st_mtime),
                }
            )
            if len(entries) >= 200:
                break
        return {
            "project": project_name,
            "dir": str(sub.relative_to(root)) if sub != root else "",
            "entries": entries,
        }

    def read_project_file(self, project_name: str, rel_path: str) -> dict[str, Any]:
        pdir = self.resolve_project_path(project_name)
        if not pdir:
            raise FileNotFoundError("Proiect negăsit")
        root = pdir.resolve()
        target = (root / rel_path).resolve()
        if not str(target).startswith(str(root)) or not target.is_file():
            raise FileNotFoundError("Fișier negăsit")
        size = target.stat().st_size
        raw = target.read_bytes()[:200_000]
        if b"\x00" in raw[:4096]:
            return {
                "project": project_name,
                "path": rel_path,
                "name": target.name,
                "size_bytes": size,
                "is_binary": True,
                "is_markdown": False,
                "content": "",
                "truncated": False,
            }
        text = raw.decode("utf-8", errors="replace")
        return {
            "project": project_name,
            "path": rel_path,
            "name": target.name,
            "size_bytes": size,
            "is_binary": False,
            "is_markdown": target.suffix.lower() in (".md", ".markdown"),
            "content": text,
            "truncated": size > 200_000,
        }

    def search_project(self, project_name: str, query: str, limit: int = 40) -> dict[str, Any]:
        pdir = self.resolve_project_path(project_name)
        if not pdir:
            raise FileNotFoundError("Proiect negăsit")
        q = query.strip()
        if not q:
            return {"project": project_name, "query": "", "files": [], "matches": []}

        root = pdir.resolve()
        ql = q.lower()
        file_hits: list[dict[str, Any]] = []
        code_hits: list[dict[str, Any]] = []

        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_BROWSE_DIRS)
            for fname in sorted(filenames):
                full = Path(dirpath) / fname
                rel = str(full.relative_to(root))
                if ql in rel.lower() and len(file_hits) < 20:
                    file_hits.append({"path": rel, "name": fname})
                if len(code_hits) >= limit:
                    continue
                try:
                    if full.stat().st_size > 250_000:
                        continue
                    raw = full.read_bytes()
                    if b"\x00" in raw[:2048]:
                        continue
                    for idx, ln in enumerate(raw.decode("utf-8", errors="replace").splitlines(), 1):
                        if ql in ln.lower():
                            code_hits.append({"path": rel, "line": idx, "text": ln.strip()[:160]})
                            if len(code_hits) >= limit:
                                break
                except OSError:
                    continue

        return {
            "project": project_name,
            "query": q,
            "files": file_hits,
            "matches": code_hits,
        }

    def run_project_action(self, project_name: str, action: str, message: str = "") -> dict[str, Any]:
        pdir = self.resolve_project_path(project_name)
        if not pdir:
            raise FileNotFoundError("Proiect negăsit")
        t0 = time.monotonic()

        if action == "run_tests":
            cmd = _detect_test_command(pdir)
            if not cmd:
                return {"ok": False, "exit_code": 1, "command": "", "output": "Nu am detectat pytest / npm / cargo / go în acest proiect.", "duration_ms": 0}
            proc = subprocess.run(cmd, cwd=str(pdir), capture_output=True, text=True, timeout=60, check=False)
            out = (proc.stdout + "\n" + proc.stderr).strip()
            return {
                "ok": proc.returncode == 0,
                "exit_code": proc.returncode,
                "command": " ".join(cmd),
                "output": out[:40000] or "(fără output)",
                "duration_ms": int((time.monotonic() - t0) * 1000),
            }

        if action == "git_commit":
            msg = message.strip() or "Update from AgyRemote"
            p1 = subprocess.run(["git", "add", "-A"], cwd=str(pdir), capture_output=True, text=True, timeout=15, check=False)
            if p1.returncode != 0:
                return {"ok": False, "exit_code": p1.returncode, "command": "git add -A", "output": p1.stderr, "duration_ms": int((time.monotonic() - t0) * 1000)}
            p2 = subprocess.run(["git", "commit", "-m", msg], cwd=str(pdir), capture_output=True, text=True, timeout=15, check=False)
            out = (p2.stdout + "\n" + p2.stderr).strip()
            return {"ok": p2.returncode == 0, "exit_code": p2.returncode, "command": f'git commit -m "{msg}"', "output": out, "duration_ms": int((time.monotonic() - t0) * 1000)}

        if action == "git_pull":
            p = subprocess.run(["git", "pull", "--rebase"], cwd=str(pdir), capture_output=True, text=True, timeout=30, check=False)
            out = (p.stdout + "\n" + p.stderr).strip()
            return {"ok": p.returncode == 0, "exit_code": p.returncode, "command": "git pull --rebase", "output": out, "duration_ms": int((time.monotonic() - t0) * 1000)}

        if action == "git_push":
            p = subprocess.run(["git", "push"], cwd=str(pdir), capture_output=True, text=True, timeout=30, check=False)
            out = (p.stdout + "\n" + p.stderr).strip()
            return {"ok": p.returncode == 0, "exit_code": p.returncode, "command": "git push", "output": out, "duration_ms": int((time.monotonic() - t0) * 1000)}

        raise ValueError(f"Acțiune necunoscută: {action}")

    def exec_project_command(self, project_name: str, command: str, timeout_s: int = 30) -> dict[str, Any]:
        pdir = self.resolve_project_path(project_name)
        if not pdir:
            raise FileNotFoundError("Proiect negăsit")
        cmd = command.strip()
        if not cmd:
            raise ValueError("Comanda nu poate fi goală")
        t0 = time.monotonic()
        try:
            proc = subprocess.run(
                cmd,
                shell=True,
                cwd=str(pdir),
                capture_output=True,
                text=True,
                timeout=max(2, min(90, timeout_s)),
                check=False,
            )
            out = (proc.stdout + ("\n" + proc.stderr if proc.stderr else "")).strip()
            return {
                "ok": proc.returncode == 0,
                "exit_code": proc.returncode,
                "command": cmd,
                "output": out[:40000] or "(fără output)",
                "duration_ms": int((time.monotonic() - t0) * 1000),
            }
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "exit_code": 124,
                "command": cmd,
                "output": f"Timeout după {timeout_s}s.",
                "duration_ms": int((time.monotonic() - t0) * 1000),
            }

    def get_project_diff(self, name: str, file_path: str | None = None) -> str:
        dirs = {p.name: p for p in self._discover_project_dirs()}
        pdir = dirs.get(name)
        if not pdir or not (pdir / ".git").exists():
            return ""
        args = ["diff", "HEAD"]
        if file_path:
            if ".." in Path(file_path).parts:
                return ""
            args.extend(["--", file_path])
        rc, out = _run_git(pdir, args, timeout=5.0)
        if rc != 0 or not out.strip():
            # Fallback for repos with no commits yet or untracked files
            args2 = ["diff"] + (["--", file_path] if file_path else [])
            _, out = _run_git(pdir, args2, timeout=5.0)
            if not out.strip() and file_path:
                target = (pdir / file_path).resolve()
                if str(target).startswith(str(pdir.resolve())) and target.is_file():
                    try:
                        txt = target.read_text(encoding="utf-8", errors="replace")[:20000]
                        lines = [f"+{ln}" for ln in txt.splitlines()]
                        return f"--- /dev/null\n+++ b/{file_path}\n@@ -0,0 +1,{len(lines)} @@\n" + "\n".join(lines)
                    except Exception:
                        pass
        return out[:120000]
