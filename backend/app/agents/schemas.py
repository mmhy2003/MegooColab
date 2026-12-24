import uuid
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field

from app.agent_runs.schemas import RunningItem
from app.agents.models import AgentProgram, AnswerMode
from app.auth.schemas import UserOut
from app.core.text import NoNulStr

MaxRuns = Annotated[int, Field(ge=1, le=5)]
# a model name or alias ("opus", "gpt-5-codex"); blank is no choice: the program's own default
ModelName = Annotated[NoNulStr, Field(max_length=100), AfterValidator(lambda v: v.strip() or None)]
# a thinking effort ("high"); blank is the model's own default
EffortName = Annotated[NoNulStr, Field(max_length=40), AfterValidator(lambda v: v.strip() or None)]


# the workflow stages a model and effort can be chosen for (app.agents.stage_models.STAGE_ROWS)
StageRow = Literal["design", "plan", "build", "review", "finish"]


class StageChoice(BaseModel):
    """A stage's own model and effort; None: the agent's (or, for an effort with the stage's own model, that
    model's default)."""

    model: ModelName | None = None
    effort: EffortName | None = None


class AgentIn(BaseModel):
    program: AgentProgram
    name: NoNulStr | None = Field(default=None, max_length=200)
    answer_mode: AnswerMode = AnswerMode.manual
    max_concurrent_runs: MaxRuns = 1
    runner_token_id: uuid.UUID | None = None
    model: ModelName | None = None
    effort: EffortName | None = None


class AgentPatch(BaseModel):
    name: NoNulStr | None = Field(default=None, min_length=1, max_length=200)
    answer_mode: AnswerMode | None = None
    max_concurrent_runs: MaxRuns | None = None
    answers_first: bool | None = None  # only when sent
    runner_token_id: uuid.UUID | None = None  # only when sent: null unlinks
    model: ModelName | None = None  # only when sent: null or blank goes back to the program's default
    effort: EffortName | None = None  # only when sent: null or blank goes back to the model's default
    stage_models: dict[StageRow, StageChoice] | None = None  # only when sent: replaces them all


class BindingIn(BaseModel):
    project_ref: NoNulStr = Field(min_length=1, max_length=64)
    local_path: NoNulStr = Field(max_length=1000)


class BindingsIn(BaseModel):
    bindings: list[BindingIn]


class BindingOut(BaseModel):
    project_id: uuid.UUID
    project_key: str
    local_path: str | None


class RunnerInfo(BaseModel):
    """The owner's live runner, as its hello said (the frontend compares the version with the latest release)."""

    version: str
    os: str


class MachineOut(BaseModel):
    """The runner token an agent is linked to (shown to its owner and admins)."""

    token_id: uuid.UUID
    name: str
    expired: bool


class EffortOption(BaseModel):
    value: str
    name: str


class ModelOption(BaseModel):
    """A model the agent's program offered, as its runner reported it, with its effort levels (none: the model
    has no effort setting)."""

    value: str
    name: str
    efforts: list[EffortOption] = []


class AgentOut(BaseModel):
    id: uuid.UUID
    name: str
    program: AgentProgram
    answer_mode: AnswerMode
    max_concurrent_runs: int
    answers_first: bool = False  # questions from other projects go to it before agents without it
    owner: UserOut
    status: str  # busy: every one of its max_concurrent_runs slots is taken
    running: int = 0  # its running runs; above max_concurrent_runs after the owner lowered it
    runs: list[RunningItem] = []  # owner and admins only: what it works on now, newest first
    problems: list[str] = []
    answers_blocked: bool = False  # its runner says it can't answer questions; they are not sent to it
    bindings: list[BindingOut]
    runner: RunnerInfo | None = None  # None while the owner's runner is offline
    machine: MachineOut | None = None  # owner and admins only; None when unlinked
    model: str | None = None  # None: the program's own default
    effort: str | None = None  # None: the model's own default
    known_models: list[ModelOption] = []  # owner only
    stage_models: dict[str, StageChoice] = {}  # the stages with a model or effort of their own


class ProjectAgentOut(AgentOut):
    can_use: bool


class AdminAgentOut(AgentOut):
    """An agent on Admin → Agents (every agent in the workspace)."""
