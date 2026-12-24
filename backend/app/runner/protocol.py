"""Runner <-> server wire protocol: JSON text frames, each `{"type": ..., ...}`.

The Go runner (Task 11) mirrors these shapes exactly.
"""

import posixpath
import re
import uuid
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    TypeAdapter,
    field_validator,
)

from app.core.text import NoNulStr, strip_nul

CLOSE_UNAUTHORIZED = 4401  # missing, invalid or revoked token / deactivated user
CLOSE_REPLACED = 4409  # a newer connection for the same user took over
CLOSE_PROTOCOL_ERROR = 4400
CLOSE_IDLE = 4408  # nothing received for IDLE_TIMEOUT_SECONDS


class _FromRunner(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _trunc(limit: int):
    """NUL-free and cut to `limit` characters. For fields a v1 runner already sends: a long value must
    never make the whole message (and so the connection) invalid."""
    return BeforeValidator(lambda v: strip_nul(v)[:limit] if isinstance(v, str) else v)


def _problems(v):
    """At most 10 problems of 200 characters each, NUL stripped; the rest is dropped, not rejected."""
    if not isinstance(v, list):
        return v
    return [strip_nul(p)[:200] if isinstance(p, str) else p for p in v[:10]]


Problems = Annotated[list[str], BeforeValidator(_problems)]


class AgentReport(_FromRunner):
    agent_id: uuid.UUID
    available: bool
    problems: Problems = []


class Hello(_FromRunner):
    type: Literal["hello"]
    runner_version: Annotated[str, _trunc(100)]
    os: Annotated[str, _trunc(100)]
    arch: Annotated[str, _trunc(100)]
    agents: list[AgentReport] = []
    capabilities: list[Annotated[NoNulStr, Field(max_length=50)]] = Field(default=[], max_length=50)


class Heartbeat(_FromRunner):
    type: Literal["heartbeat"]


class AgentStatus(_FromRunner):
    type: Literal["agent_status"]
    agent_id: uuid.UUID
    available: bool
    problems: Problems = []
    # False: the agent can't call MegooColab's tools in read-only runs, so it can't answer questions. Sent only to a
    # server whose welcome asked (read_only_tools_report); None: no such report.
    read_only_tools: bool | None = None


class RunUpdate(_FromRunner):
    type: Literal["run_update"]
    run_id: uuid.UUID
    seq: int
    kind: Annotated[str, _trunc(40)]
    data: dict[str, Any]


class GitState(_FromRunner):
    head: str | None = Field(default=None, pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")  # SHA-1 or SHA-256 repos
    branch: Annotated[str, _trunc(200)] | None = None
    # anything the run changed, ignored files included (R1's question); in a git_before, what status shows
    dirty: bool
    # git_after only, from a runner asked with run_start.report_uncommitted: whether `git status` shows changes nobody
    # committed when the run ended. None: the runner is too old to say.
    uncommitted: bool | None = None


class RunFinished(_FromRunner):
    type: Literal["run_finished"]
    run_id: uuid.UUID
    outcome: Literal["completed", "failed", "cancelled"]
    summary: NoNulStr = Field(max_length=2000)
    error: Annotated[str, _trunc(10000)] | None = None
    session_id: NoNulStr | None = Field(default=None, max_length=200)
    git_before: GitState | None = None
    git_after: GitState | None = None


class RunSteerResult(_FromRunner):
    """What became of a run_steer: injected into the running turn, or not (the message waits for the next run)."""

    type: Literal["run_steer_result"]
    run_id: uuid.UUID
    message_id: uuid.UUID
    outcome: Literal["injected", "not_running", "unsupported", "failed"]
    error: Annotated[str, _trunc(200)] | None = None


# Tool Hub (plan 24, capability tools/1). Field names mirror runner/internal/protocol/tools.go.

_Text300 = Annotated[str, _trunc(300)]
_Name = Annotated[str, _trunc(100)]


class McpPayload(BaseModel):
    """An MCP server ready to write: secrets filled in, the command already the one for the machine's system."""

    model_config = ConfigDict(extra="forbid")

    transport: Literal["http", "stdio"]
    url: Annotated[str, _trunc(2000)] | None = None
    headers: dict[str, Annotated[str, _trunc(4000)]] = Field(default={}, max_length=1000)
    command: Annotated[str, _trunc(500)] | None = None
    args: list[Annotated[str, _trunc(4000)]] = Field(default=[], max_length=1000)
    env: dict[str, Annotated[str, _trunc(4000)]] = Field(default={}, max_length=1000)


class SkillFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: Annotated[str, _trunc(255)]
    content_b64: str


class ToolPayload(BaseModel):
    tool_id: str
    name: str
    kind: Literal["mcp", "skill"]
    rev: int
    read_only_safe: bool
    mcp: McpPayload | None = None
    files: list[SkillFile] | None = None


class ToolsPush(BaseModel):
    """The machine's whole wanted set; the runner removes what it installed and is no longer listed."""

    type: Literal["tools_push"] = "tools_push"
    push_id: str
    programs: list[str]
    tools: list[ToolPayload]
    take_over: list[str]  # tool names that may replace an entry made by hand
    keep: list[str] = []  # tool names still wanted but not sendable now (a key missing): left as installed


class ToolsScan(BaseModel):
    type: Literal["tools_scan"] = "tools_scan"
    scan_id: str


class ToolResult(_FromRunner):
    tool_id: _Name | None = None
    name: _Name
    kind: Literal["mcp", "skill"]
    program: _Name
    rev: int | None = None
    status: Literal["installed", "removed", "failed", "conflict", "not_supported", "not_available"]
    detail: _Text300 = ""


class ToolsReport(_FromRunner):
    type: Literal["tools_report"]
    push_id: _Name
    results: list[ToolResult] = Field(default=[], max_length=1000)


class ToolDrift(_FromRunner):
    name: _Name
    kind: Literal["mcp", "skill"]
    program: _Name
    status: Literal["changed", "missing"]


class ToolsDrift(_FromRunner):
    type: Literal["tools_drift"]
    items: list[ToolDrift] = Field(default=[], max_length=1000)


class FoundTool(_FromRunner):
    program: _Name
    kind: Literal["mcp", "skill"]
    name: _Name
    mcp: McpPayload | None = None
    files: list[SkillFile] | None = Field(default=None, max_length=100)
    problem: _Text300 | None = None


class ToolsFound(_FromRunner):
    type: Literal["tools_found"]
    scan_id: _Name
    items: list[FoundTool] = Field(default=[], max_length=500)


class RunsHeld(_FromRunner):
    """A resume/1 runner's runs still going after a drop: sent once per connection, after its first welcome with a
    grace period, also when empty."""

    type: Literal["runs_held"]
    runs: list[uuid.UUID] = Field(default=[], max_length=200)


RunnerMessage = Annotated[
    Hello
    | Heartbeat
    | AgentStatus
    | RunUpdate
    | RunFinished
    | RunSteerResult
    | ToolsReport
    | ToolsDrift
    | ToolsFound
    | RunsHeld,
    Field(discriminator="type"),
]
runner_message = TypeAdapter(RunnerMessage)


class WelcomeBinding(BaseModel):
    project_key: str
    local_path: str


class WelcomeAgent(BaseModel):
    agent_id: uuid.UUID
    name: str
    program: str
    max_concurrent_runs: int
    bindings: list[WelcomeBinding]
    model: str | None = None  # None: the program's own default
    effort: str | None = None  # None: the model's own default


class Welcome(BaseModel):
    type: Literal["welcome"] = "welcome"
    user_id: uuid.UUID
    agents: list[WelcomeAgent]
    grace_seconds: int = 0  # how long the runner may keep its runs going after a drop; 0: stop them at once
    read_only_tools_report: bool = True  # this server takes agent_status.read_only_tools


class RunTask(BaseModel):
    key: str
    title: str
    description_md: str
    project_key: str


MAX_FILES_BYTES = 2 * 1024 * 1024
FILES_PREFIX = ".megoocolab/"
REPO_FILES_PREFIX = "docs/superpowers/"


_COMPONENT = re.compile(r"[A-Za-z0-9._-]+")
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def _safe_component(c: str) -> bool:
    """No dot-segments, no trailing dot, no Windows device names (with or without an extension)."""
    return c not in (".", "..") and not c.endswith(".") and c.split(".")[0].upper() not in _RESERVED


def check_relative_path(path: str, prefix: str) -> str:
    """A normalised relative path strictly below `prefix`; ValueError otherwise."""
    if (
        "\\" in path
        or "\x00" in path
        or path.startswith("/")
        or not path.startswith(prefix)
        or len(path) == len(prefix)
        or posixpath.normpath(path) != path
        or not all(_COMPONENT.fullmatch(c) and _safe_component(c) for c in path.split("/"))
    ):
        raise ValueError(f"path not allowed: {path!r}")
    return path


class RunFile(BaseModel):
    path: str
    content: str


class McpAccess(BaseModel):
    url: str
    token: str


class RunBranchRepo(BaseModel):
    url: str
    default_branch: str


class RunBranch(BaseModel):
    """Where a task run's branch starts (Branch from). The runner matches its folder's origin against the
    repositories; a recorded start_branch wins once the task's branch exists."""

    branch_from: str = ""
    start_branch: str = ""
    repositories: list[RunBranchRepo] = []


class RunImage(BaseModel):
    """An image for the agent (capability images/1): the runner downloads it from /api/runner/images/{id}."""

    id: uuid.UUID
    filename: str
    content_type: str
    size: int


class RunDraft(BaseModel):
    """A Knowledge Base draft run (capability drafts/1): the agent works in a folder the runner keeps for the draft."""

    id: uuid.UUID


class RunCron(BaseModel):
    """A cron's run (capability crons/1): its own worktree, reset to `branch` before and after the run."""

    id: uuid.UUID
    branch: str


class RunSecret(BaseModel):
    """A secret for the agent's environment (capability secrets/1). Never logged, never stored by the runner."""

    name: str
    value: str


class RunModelChoice(BaseModel):
    """A run's own model and effort (its workflow stage's). "" is the program's starting model / the model's default
    effort: a resumed session is put back on them."""

    model: str = ""
    effort: str = ""


class RunStart(BaseModel):
    type: Literal["run_start"] = "run_start"
    run_id: uuid.UUID
    agent_id: uuid.UUID
    task: RunTask
    local_path: str
    policy: Literal["read_only", "workspace"]
    prompt: str
    # protocol v2: only sent for workflow runs
    role: str | None = None
    stage: str | None = None
    step: int | None = None
    resume_session_id: str | None = None
    resume_prompt: str | None = None
    mcp: McpAccess | None = None
    files: list[RunFile] = []
    repo_files: list[RunFile] = []
    commit_message: str | None = None
    images: list[RunImage] = []  # only to a runner with images/1, in the order the prompt names them
    # every task run, workflow or not (a branch/1 runner); None for answering runs
    branch: RunBranch | None = None
    # only for a Knowledge Base draft run, to a runner with drafts/1
    draft: RunDraft | None = None
    # only to a runner with secrets/1: the agent owner's and the project's secrets
    secrets: list[RunSecret] = []
    # only for a cron's run, to a runner with crons/1
    cron: RunCron | None = None
    # a workflow run: report git_after.uncommitted (an older runner ignores it and never sends the field)
    report_uncommitted: bool = False
    # only to a runner with stagemodel/1, for a workflow run of an agent with stages of their own
    model_choice: RunModelChoice | None = None

    @field_validator("files")
    @classmethod
    def _files_ok(cls, files: list[RunFile]) -> list[RunFile]:
        for f in files:
            check_relative_path(f.path, FILES_PREFIX)
        if sum(len(f.content.encode()) for f in files) > MAX_FILES_BYTES:
            raise ValueError("files exceed 2 MB")
        return files

    @field_validator("repo_files")
    @classmethod
    def _repo_files_ok(cls, files: list[RunFile]) -> list[RunFile]:
        for f in files:
            check_relative_path(f.path, REPO_FILES_PREFIX)
        return files


_V1_START_FIELDS = {"type", "run_id", "agent_id", "task", "local_path", "policy", "prompt"}
# sent with every task run: a runner without branch/1 is never sent a task run (agent_runs._claim_next)
_TASK_RUN_FIELDS = {"branch"}
# derived, so a future RunStart field cannot leak to a v1 runner
V2_START_FIELDS = set(RunStart.model_fields) - _V1_START_FIELDS - _TASK_RUN_FIELDS


class RunCancel(BaseModel):
    type: Literal["run_cancel"] = "run_cancel"
    run_id: uuid.UUID


class DraftDone(BaseModel):
    """The Knowledge Base draft was saved or discarded (capability drafts/1): the runner removes its folder."""

    type: Literal["draft_done"] = "draft_done"
    agent_id: uuid.UUID
    draft_id: uuid.UUID


class ConfigChanged(BaseModel):
    type: Literal["config_changed"] = "config_changed"


class RunSteer(BaseModel):
    """A person's message for the agent, for its running turn (capability steer/1)."""

    type: Literal["run_steer"] = "run_steer"
    run_id: uuid.UUID
    message_id: uuid.UUID
    text: str
    images: list[RunImage] = []  # only to a runner with images/1


class WorktreesCheck(BaseModel):
    """A worktree may have been released (capability worktrees/1): the runner checks its worktrees with the server."""

    type: Literal["worktrees_check"] = "worktrees_check"


ServerMessage = (
    Welcome | RunStart | RunCancel | DraftDone | ConfigChanged | RunSteer | ToolsPush | ToolsScan | WorktreesCheck
)
