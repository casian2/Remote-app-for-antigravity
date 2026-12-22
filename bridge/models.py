from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, Field


RiskLevel = Literal["low", "medium", "high"]
ApprovalKind = Literal["permission", "question", "stop_reply", "acp_permission"]
ApprovalSource = Literal["hook", "mcp", "acp", "manual"]
ApprovalStatus = Literal["pending", "resolved", "expired"]


class ApprovalOption(BaseModel):
    id: str
    label: str
    kind: str = "choice"  # allow_once | allow_always | reject_once | choice | continue | stop
    description: str = ""


class ApprovalItem(BaseModel):
    id: str
    kind: ApprovalKind
    source: ApprovalSource
    conversation_id: str = ""
    project_name: str = ""
    tool_name: str = ""
    title: str
    summary: str = ""
    args: dict[str, Any] = Field(default_factory=dict)
    options: list[ApprovalOption] = Field(default_factory=list)
    allow_freeform: bool = True
    multi_select: bool = False
    risk_level: RiskLevel = "medium"
    created_at: str
    expires_at: str | None = None
    status: ApprovalStatus = "pending"
    decision: str | None = None
    option_id: str | None = None
    answer_text: str | None = None
    selected_options: list[str] = Field(default_factory=list)
    decided_at: str | None = None


class DecisionRequest(BaseModel):
    decision: Literal["allow", "deny", "answer", "continue", "stop"]
    option_id: str | None = None
    answer_text: str | None = None
    selected_options: list[str] = Field(default_factory=list)


class ActivityEvent(BaseModel):
    id: str
    timestamp: str
    kind: str  # tool_start | tool_done | approval_requested | approval_decided | progress | turn_stopped | acp_event | error
    project_name: str = ""
    conversation_id: str = ""
    title: str
    detail: str = ""
    level: Literal["info", "success", "warning", "error"] = "info"
    meta: dict[str, Any] = Field(default_factory=dict)


class ModeUpdateRequest(BaseModel):
    bedside_mode: bool | None = None
    execution_mode: Literal["turbo", "request_review"] | None = None
    strict_mode: bool | None = None
    auto_allow_readonly_commands: bool | None = None
    permission_timeout_s: int | None = None
    stop_hook_wait_s: int | None = None
    stop_hook_enabled: bool | None = None
    timeout_fallback: Literal["ask", "deny"] | None = None
    gate_tools: list[str] | None = None


class PairExchangeRequest(BaseModel):
    code: str
    device_name: str = "iPhone"


class PairExchangeResponse(BaseModel):
    token: str
    machine_name: str
    bedside_mode: bool


class PushSubscriptionRequest(BaseModel):
    endpoint: str
    keys: dict[str, str]
    device_label: str = "iPhone Safari"


class StepItem(BaseModel):
    title: str
    status: str  # pending | in_progress | done | skipped | failed


class ArtifactInfo(BaseModel):
    name: str
    rel_path: str
    size_bytes: int
    modified_at: str
    is_markdown: bool = False
    is_image: bool = False


class TranscriptMessage(BaseModel):
    step_index: int
    role: Literal["user", "assistant", "tool"]
    timestamp: str = ""
    text: str = ""
    thinking: str = ""
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    model: str = ""


class SessionSummary(BaseModel):
    id: str
    source_dir: str = ""
    project_name: str = ""
    title: str
    focus: str = ""
    model: str = ""
    is_active: bool = False
    updated_at: str
    message_count: int = 0
    step_done: int = 0
    step_total: int = 0
    steps: list[StepItem] = Field(default_factory=list)
    artifact_count: int = 0
    last_message_preview: str = ""


class SessionDetail(SessionSummary):
    messages: list[TranscriptMessage] = Field(default_factory=list)
    artifacts: list[ArtifactInfo] = Field(default_factory=list)


class GitFileChange(BaseModel):
    path: str
    status: str  # M | A | D | R | ??
    staged: bool = False
    insertions: int = 0
    deletions: int = 0


class GitCommit(BaseModel):
    sha: str
    short_sha: str
    author: str
    relative_time: str
    subject: str


class ProjectSummary(BaseModel):
    name: str
    path: str
    is_git: bool = False
    branch: str = ""
    dirty_count: int = 0
    insertions: int = 0
    deletions: int = 0
    last_commit: GitCommit | None = None
    active_sessions: int = 0
    total_sessions: int = 0
    latest_focus: str = ""
    progress_percent: int | None = None
    steps: list[StepItem] = Field(default_factory=list)
    updated_at: str = ""


class ProjectDetail(ProjectSummary):
    changes: list[GitFileChange] = Field(default_factory=list)
    recent_commits: list[GitCommit] = Field(default_factory=list)
    sessions: list[SessionSummary] = Field(default_factory=list)


class AcpCreateSessionRequest(BaseModel):
    cwd: str
    title: str = ""
    initial_prompt: str = ""
    model_id: str = ""
    mode_id: str = ""


class AcpPromptRequest(BaseModel):
    text: str


class CreateProjectRequest(BaseModel):
    name: str
    init_git: bool = True
    install_hooks: bool = True
    start_session: bool = False
    initial_prompt: str = ""


class SessionReplyRequest(BaseModel):
    text: str
    model_id: str = ""
    mode_id: str = ""


class ProjectActionRequest(BaseModel):
    action: Literal["run_tests", "git_commit", "git_pull", "git_push"]
    message: str = ""


class ProjectExecRequest(BaseModel):
    command: str
    timeout_s: int = 30


class AcpSetModelRequest(BaseModel):
    model_id: str


class AcpSetModeRequest(BaseModel):
    mode_id: str


class ScreenStartRequest(BaseModel):
    fps: int = 4
    width: int = 1280
    quality: int = 72
    force_picker: bool = False


class SystemActionRequest(BaseModel):
    action: Literal["restart_bridge", "lock_screen", "mute_toggle", "volume_down", "volume_up", "sleep"]


class SuggestionsRequest(BaseModel):
    project: str = ""
    session_id: str = ""
    last_text: str = ""


class PreToolHookRequest(BaseModel):
    conversationId: str = ""
    workspacePaths: list[str] = Field(default_factory=list)
    cwd: str = ""
    lastUserInput: str = ""
    toolCall: dict[str, Any] = Field(default_factory=dict)
    stepIdx: int | None = None


class PostToolHookRequest(BaseModel):
    conversationId: str = ""
    workspacePaths: list[str] = Field(default_factory=list)
    cwd: str = ""
    toolCall: dict[str, Any] = Field(default_factory=dict)
    error: str = ""
    stepIdx: int | None = None


class StopHookRequest(BaseModel):
    conversationId: str = ""
    workspacePaths: list[str] = Field(default_factory=list)
    cwd: str = ""
    lastUserInput: str = ""
    terminationReason: str = ""
    error: str = ""
    fullyIdle: bool = True
    continuationActive: bool = False
    executionNum: int = 0
    transcriptPath: str = ""


class SessionStartHookRequest(BaseModel):
    conversationId: str = ""
    workspacePaths: list[str] = Field(default_factory=list)
    cwd: str = ""
    modelName: str = ""


class McpAskRequest(BaseModel):
    question: str
    options: list[str] = Field(default_factory=list)
    context: str = ""
    project_name: str = ""
    conversation_id: str = ""
    allow_freeform: bool = True
    multi_select: bool = False
    risk_level: RiskLevel = "medium"
    kind: ApprovalKind = "question"
    timeout_s: int = 300


class McpProgressRequest(BaseModel):
    project_name: str = ""
    conversation_id: str = ""
    summary: str
    percent: int | None = None
    status: Literal["info", "success", "warning", "error"] = "info"
