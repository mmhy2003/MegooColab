"""Prompt assembly: the text MegooColab sends to a coding agent for one workflow run.

Task text, thread items, answers, comments and findings are untrusted (NFR-3): each is wrapped in
<untrusted source="...">, and the content cannot close the wrapper from inside.
"""

import json
import logging
import unicodedata
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.a2ui.service import field_labels
from app.images.delivery import attached_line
from app.projects.models import Project
from app.tasks.activity import activity_items
from app.tasks.models import Task
from app.workflow import methodology
from app.workflow.models import (
    DocKind,
    DocStatus,
    MethodologyVersion,
    RunRole,
    WorkflowDocument,
)

log = logging.getLogger(__name__)

ContextProvider = Callable[[AsyncSession, Task, RunRole], Awaitable[str | None]]
# each returns a section (or None) to add after the built-in ones. They run under the task and workflow locks, so
# they only read the DB: anything that calls an AI provider goes in `late_providers`
context_providers: list[ContextProvider] = []
# what a resumed session is handed after its resume text (it never sees the full prompt's sections again)
resume_providers: list[ContextProvider] = []
# providers that may call an AI provider (the Knowledge Base and Memory): they never run under row locks. Their
# sections are added after the commit that queued the run (app/agent_runs/late_context.py), so they must only read
late_providers: list[ContextProvider] = []

ROLE_KEY: dict[RunRole, str] = {
    RunRole.brainstorm: "brainstorm",
    RunRole.plan: "plan",
    RunRole.implement: "build_implement",
    RunRole.step_review: "build_step_review",
    RunRole.step_fix: "build_step_fix",
    RunRole.final_review: "review_final",
    RunRole.final_fix: "review_fix",
    RunRole.finish: "finish",
    RunRole.pr_fix: "pr_fix",
    RunRole.pr_review: "pr_review",
    RunRole.freestyle: "freestyle",
}

MAX_PROMPT_CHARS = 60_000
MAX_THREAD_ITEMS = 50
MAX_RESUME_CHARS = 8_000
REPORTS_CHARS = 8_000

BUILD_ROLES = {
    RunRole.implement, RunRole.step_review, RunRole.step_fix,
    RunRole.final_review, RunRole.final_fix, RunRole.finish, RunRole.pr_fix, RunRole.pr_review,
}
STEP_ROLES = {RunRole.implement, RunRole.step_fix, RunRole.step_review}
FIX_ROLES = {RunRole.step_fix, RunRole.final_fix}

# every angle bracket (ASCII, fullwidth and small forms) becomes an entity, so no tag can form at all
_BRACKET_TABLE = str.maketrans(
    {"<": "&lt;", ">": "&gt;", "＜": "&lt;", "＞": "&gt;", "﹤": "&lt;", "﹥": "&gt;"}
)
_CLOSE = "\n</untrusted>"

# The runner's read-only policy (runner/internal/policy): every command is checked before it runs, and some
# agents (Codex) end their turn on the first refusal, so read-only sessions are told what passes.
READ_ONLY_NOTE = """## Read-only session
This session reads the repository and never changes it. MegooColab's runner checks every command before it runs,
and a command it refuses can end your session at once. Run only plain read-only commands:
- git status, log, show, diff, blame, grep, ls-files
- rg, grep, find, ls, cat, head, tail, wc, pwd
- in PowerShell also Get-ChildItem, Get-Content, Select-String, Select-Object, Sort-Object, Measure-Object,
  Get-Item, Test-Path, Get-Location
Combine commands only with ";" or "|". Do not use "&&", "||", redirection ("<", ">"), variables ("$x"), "$(...)"
or other parentheses, "{ }", a backslash, double quotes or comments. Put a pattern with special characters in
single quotes, and simplify a pattern that would need a backslash. Reading files with your own file tools is
always fine."""

# A run ends with the agent's turn, and so does a command left running in the background: its result is never read
# and the work stays unfinished. Sessions that change the repository run tests, often long ones, so they are told to
# wait for them (the runner also gives Claude Code no background commands and up to 3 hours per command).
FOREGROUND_NOTE = """## Long commands
Your session ends when your turn ends, and so does anything still running in the background: nothing wakes you
when it finishes, and its result is never read. Run long commands, such as a full test suite, in the foreground
and wait for them. If your shell tool takes a time limit, give the command one long enough for it to finish (up to
3 hours). Never end your turn to wait for a command."""

# Most of an agent's time went to running tests, often serially (MC-236): sessions that run tests are told to use the
# test runner's own workers whenever the project can, also when the project documents no parallel command.
PARALLEL_NOTE = """## Parallel tests
Run tests in parallel whenever the project can: a full suite always, and a focused run that covers more than a few
test files.
- If the project documents a parallel command (AGENTS.md, the README, `megoocolab.toml`, the plan), use it.
- If it documents none, check whether its test runner can run in parallel as installed (for example `pytest -n auto`
  when `pytest-xdist` is a dependency; `go test` and Vitest already do; Jest's `--maxWorkers`) and use that.
  Never add a dependency for it.
- Parallel means the test runner's own workers, in one command. Never start two test commands at the same time.
- A test that fails in a parallel run: run it again on its own and record both runs. If it passes alone, it is not
  parallel-safe: say so in your summary. If many tests do this, run the suite serially for this task and say so.
- Run the full suites of one task the same way (the baseline, the last step, the finish), so they can be compared.
- If the project's tests can't run in parallel at all, say so in your summary, so a person can add it."""

# What an agent remembers about a library may be out of date. Context7 (an MCP server a person may add through the
# Tool Hub) serves current library documentation; a session that doesn't have it carries on without it.
DOCS_NOTE = """## Library documentation
When you need facts about a library, framework, SDK, API or command-line tool (how to call or configure it, what
changed between versions), look in the Knowledge Base first (kb_search). If it doesn't answer and you have
Context7's tools, use them next: resolve-library-id to find the library, then query-docs with what you need to
know. Do this even for well-known libraries: what you remember may be out of date. Context7 covers libraries and
tools, not this project's own code.
If you don't have Context7's tools, or a call of one is refused, carry on without it."""


def _escape(text: str) -> str:
    """Neutralise text for the prompt: drop Unicode format (Cf) characters, escape every angle bracket."""
    return "".join(c for c in text if unicodedata.category(c) != "Cf").translate(_BRACKET_TABLE)


def wrap_untrusted(source: str, text: str) -> str:
    return f'<untrusted source="{source}">\n{_escape(text)}{_CLOSE}'


def _cut(text: str, overshoot: int) -> str:
    """Remove at least `overshoot` chars (plus a margin for escaping growth) from the end."""
    return text[: max(0, len(text) - overshoot - 100)]


def _finding_line(f: dict) -> str:
    where = str(f.get("file") or "")
    if where and f.get("line"):
        where = f"{where}:{f['line']}"
    return f"- [{f.get('severity', 'minor')}] {where or '(no file)'}: {f.get('summary', '')}"


def _findings_text(findings: list[dict]) -> str:
    return "\n".join(_finding_line(f) for f in findings)


def _get(obj: Any, name: str) -> Any:
    return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)


def _question_text(q: Any) -> str:
    """A question as its body, its choices or form fields as labels and, once answered, the answer."""
    choices = _get(q, "choices") or []
    labels = {_get(c, "id"): _get(c, "label") for c in choices}
    lines = [str(_get(q, "body") or "")]
    if choices:
        lines.append("Choices: " + ", ".join(str(_get(c, "label") or _get(c, "id")) for c in choices))
    if (form := _get(q, "form")) and (fields := field_labels(form)):
        lines.append("Form fields: " + ", ".join(fields))
    choice, text = _get(q, "answer_choice"), _get(q, "answer_text")
    if choice or text:
        answer = str(labels.get(choice) or choice or "")
        lines.append("Answer: " + " — ".join(p for p in (answer, str(text or "")) if p))
    if (data := _get(q, "answer_data")) is not None:
        lines.append("Form answer (JSON): " + json.dumps(data, ensure_ascii=False, sort_keys=True))
    return "\n".join(lines)


def _card_text(card: Any) -> str:
    """A card as its title and text: what stands in for it where it can't be drawn (never its surface)."""
    return f"{_get(card, 'title') or ''}\n{_get(card, 'text') or ''}"


def _item_text(item: Any) -> str:
    who = getattr(getattr(item, "actor", None), "name", None) or "system"
    if item.type == "question":
        body = _question_text(_get(item, "question"))
    elif item.type == "card":
        card = _get(item, "card")
        who = getattr(getattr(item, "actor", None), "name", None) or _get(_get(card, "agent"), "name") or "Agent"
        body = _card_text(card)
    else:
        body = getattr(item, "body_md", None) or ""
    images = getattr(item, "images", None) or []
    if images and item.type == "question":  # the answer's images: the run shows them (## Images)
        body += "\n" + attached_line([i.filename for i in images])
    elif images:  # a plain comment's are for people: the agent only learns they exist
        body += f"\n(this comment had {len(images)} images, for the people on the task)"
    return f"[{item.type} by {who} at {item.at:%Y-%m-%d %H:%M}]\n{body}"


async def _thread(db: AsyncSession, task: Task) -> list[str]:
    # events are bookkeeping, not conversation: fetch wider so they cannot crowd out the latest 50 items
    items = await activity_items(db, task, limit=MAX_THREAD_ITEMS * 4)
    # messages for the agent are instructions, in a section of their own (instructions.kept_in_mind, or for a
    # freestyle run freestyle.conversation_so_far)
    texts = [_item_text(i) for i in items
             if i.type in ("comment", "question", "card") and getattr(i, "to_agent", None) is None]
    return texts[-MAX_THREAD_ITEMS:]


def _report_section(reports: list[dict]) -> str:
    """The implementer's complete_step reports for a reviewer: the test evidence it judges (written by the agent,
    so wrapped as untrusted), within REPORTS_CHARS."""
    if not reports:
        return "## Implementer's report\n(The implementer reported nothing for this work: there is no test evidence.)"
    entries = []
    for r in reports:
        passed = "yes" if r.get("tests_passed") is True else "no"
        command = r.get("test_command") or "(none reported)"
        head = f"Step {r.get('step')}: tests passed: {passed}; test command: {command}"
        entries.append(f"{head}\n{r.get('summary') or ''}".rstrip())
    text = "\n\n".join(entries)
    if len(text) > REPORTS_CHARS:
        text = text[: REPORTS_CHARS - 1].rstrip() + "…"
    return "## Implementer's report\n" + wrap_untrusted("implementer_report", text)


async def _approved(db: AsyncSession, task_id: uuid.UUID, kind: DocKind) -> WorkflowDocument | None:
    return (
        await db.execute(
            select(WorkflowDocument)
            .where(
                WorkflowDocument.task_id == task_id,
                WorkflowDocument.kind == kind,
                WorkflowDocument.status == DocStatus.approved,
            )
            .order_by(WorkflowDocument.version.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def _provided(db: AsyncSession, task: Task, role: RunRole, provider: ContextProvider) -> str | None:
    """A provider's section; a failing provider is logged and skipped, never fails the run it builds."""
    try:
        async with db.begin_nested():
            return await provider(db, task, role)
    except Exception:
        log.exception("context provider %s failed", getattr(provider, "__name__", provider))
        return None


async def resume_extra(db: AsyncSession, task: Task, role: RunRole) -> str | None:
    """The resume providers' sections, joined; None when there is nothing to add."""
    parts = [s for p in resume_providers if (s := await _provided(db, task, role, p))]
    return "\n\n".join(parts) or None


async def late_sections(db: AsyncSession, task: Task, role: RunRole) -> list[str]:
    """The late providers' sections, in order; a failing provider is logged and skipped."""
    return [s for p in late_providers if (s := await _provided(db, task, role, p))]


async def _files_section(db: AsyncSession, task: Task) -> str | None:
    """The files in the task's Attachments: they never reach the agent by themselves, so it is told they are there
    and how to get them. Their names are the person's text."""
    from app.tasks import file_links  # local: the tasks modules import the workflow modules

    files = await file_links.task_files(db, task)
    if not files:
        return None
    return (
        f"## Attached files\nThe task has {len(files)} {'file' if len(files) == 1 else 'files'} in its Attachments. "
        "get_attachment gives you one "
        "(a download link, and the picture of an image); list_attachments lists them all.\n"
        + wrap_untrusted("attachments", "\n".join(file_links.prompt_lines(files)))
    )


async def build_prompt(
    db: AsyncSession,
    task: Task,
    role: RunRole,
    *,
    step: int | None = None,
    findings: list[dict] | None = None,
    previous_findings: list[dict] | None = None,
    extra_sections: list[str] | None = None,
    reports: list[dict] | None = None,
    key_override: str | None = None,
    records: tuple[list, list] | None = None,
) -> tuple[str, MethodologyVersion]:
    role = RunRole(role)
    meth = await methodology.current(db, key_override or ROLE_KEY[role])
    key = f"{(await db.get(Project, task.project_id)).key}-{task.number}"
    thread = await _thread(db, task)
    from app.workflow.instructions import (
        kept_in_mind,  # local: instructions imports this module
    )

    if role == RunRole.freestyle:  # the person's messages and the agent's replies, for a session starting fresh
        from app.workflow.freestyle import (
            conversation_so_far,  # local: freestyle imports the engine, which imports this module
        )

        instructions = await conversation_so_far(db, task)
    else:
        instructions = await kept_in_mind(db, task)

    design = await _approved(db, task.id, DocKind.design) if role == RunRole.plan or role in BUILD_ROLES else None
    plan = await _approved(db, task.id, DocKind.plan) if role in BUILD_ROLES else None
    design_body = design.body_md if design and role == RunRole.plan else None

    docs: list[str] = []  # reference sections after the thread
    for title, doc, name in (("Approved design", design, "design"), ("Approved plan", plan, "plan")):
        if doc is not None and role in BUILD_ROLES:
            docs.append(
                f"## {title}\nThe approved {name} is at `.megoocolab/{name}.md` in your worktree "
                f"(read-only). Read it before you start."
            )

    step_section = None
    report_section = _report_section(reports) if reports is not None else None
    record_sections: list[str] = []
    if records is not None:
        from app.workflow import (
            records as run_records,  # local: records imports the engine, which imports this
        )

        record_sections = [run_records.decisions_section(records[0]), run_records.test_runs_section(records[1])]
    if role in STEP_ROLES and step is not None:
        if plan is None:
            raise ValueError("no approved plan")
        steps = plan.steps or []
        step_section = f"## Step {step} of {len(steps)}"
        if 1 <= step <= len(steps):
            s = steps[step - 1]
            # approved by a human, so not wrapped; escaped so it cannot open a fake wrapper
            step_section += _escape(f"\n{s.get('title', '')}\n\n{s.get('detail', '')}").rstrip()

    finding_lines = [_finding_line(f) for f in findings] if role in FIX_ROLES and findings is not None else None
    shown = len(finding_lines) if finding_lines is not None else 0
    # a re-review checks that the previous round's findings were addressed
    prev_lines = [_finding_line(f) for f in previous_findings] if previous_findings else None
    prev_shown = len(prev_lines) if prev_lines is not None else 0

    extra = [s for p in context_providers if (s := await _provided(db, task, role, p))]

    description = task.description_md or ""
    files_section = await _files_section(db, task)
    dropped = 0
    notes: set[str] = set()

    from app.workflow.engine import (
        READ_ONLY_ROLES,  # local: the engine imports this module
    )

    def render() -> str:
        parts = [meth.body_md.rstrip()]
        if role in READ_ONLY_ROLES:
            parts.append(READ_ONLY_NOTE)
        else:
            parts.extend((FOREGROUND_NOTE, PARALLEL_NOTE))
        parts.append(DOCS_NOTE)
        desc_note = "\n(Description truncated to fit the prompt size limit.)" if "desc" in notes else ""
        parts.append(
            f"## Task {key}\n"
            + wrap_untrusted("task", f"{task.title}\n\n{description}".rstrip())
            + desc_note
        )
        if files_section:
            parts.append(files_section)
        if instructions:  # MegooColab's framing around escaped, quoted text: never trimmed for the thread
            parts.append(instructions)
        thread_note = f"\n({dropped} older thread items omitted to fit the prompt size limit.)" if dropped else ""
        body = wrap_untrusted("thread", "\n\n".join(thread)) if thread else "(no thread items)"
        parts.append("## Thread\n" + body + thread_note)
        if role == RunRole.plan and design_body is not None:
            note = "\n(Design truncated to fit the prompt size limit.)" if "design" in notes else ""
            parts.append("## Approved design\n" + _escape(design_body) + note)
        parts.extend(docs)
        if step_section:
            parts.append(step_section)
        if report_section:
            parts.append(report_section)
        parts.extend(record_sections)
        if finding_lines is not None:
            omitted = len(finding_lines) - shown
            note = f"\n({omitted} more findings omitted to fit the prompt size limit.)" if omitted else ""
            parts.append("## Review findings\n" + wrap_untrusted("findings", "\n".join(finding_lines[:shown])) + note)
        if prev_lines is not None:
            omitted = len(prev_lines) - prev_shown
            note = f"\n({omitted} more findings omitted to fit the prompt size limit.)" if omitted else ""
            parts.append(
                "## Previous review findings (verify each was addressed)\n"
                + wrap_untrusted("previous_findings", "\n".join(prev_lines[:prev_shown]))
                + note
            )
        parts.extend(extra_sections or [])  # MegooColab's own text (e.g. the finishing option): not wrapped
        parts.extend(extra)
        return "\n\n".join(parts)

    prompt = render()
    while len(prompt) > MAX_PROMPT_CHARS:
        over = len(prompt) - MAX_PROMPT_CHARS
        if extra:  # optional context (other projects, earlier rounds) goes before anything about the task itself
            extra.pop()
        elif thread:
            thread.pop(0)
            dropped += 1
        elif prev_shown:
            prev_shown -= 1
        elif shown:
            shown -= 1
        elif design_body:
            design_body = _cut(design_body, over)
            notes.add("design")
        elif description:
            description = _cut(description, over)
            notes.add("desc")
        else:
            break
        prompt = render()
    if len(prompt) > MAX_PROMPT_CHARS:
        # methodology / providers alone are too big: slice, but never leave a wrapper open
        prompt = prompt[: MAX_PROMPT_CHARS - len(_CLOSE)]
        body = prompt[len(meth.body_md.rstrip()):]  # the methodology prose mentions the tags itself
        if body.count("<untrusted") > body.count("</untrusted"):
            prompt += _CLOSE
    return prompt, meth


def _bounded(prefix: str, source: str, content: str, suffix: str = "") -> str:
    """prefix + untrusted block + suffix, with the block's content cut so the whole is <= 8,000 chars."""
    overhead = len(prefix) + len(suffix) + len(wrap_untrusted(source, ""))
    escaped = _escape(content)
    budget = MAX_RESUME_CHARS - overhead
    if len(escaped) > budget:
        escaped = escaped[: max(0, budget - 15)] + " …[truncated]"
    return f'{prefix}<untrusted source="{source}">\n{escaped}\n</untrusted>{suffix}'


NUDGE_DEFAULT = (
    "Your last run ended without asking a question or submitting your design. Continue: ask the human "
    "with ask_human, or submit your design with submit_design."
)


PROJECT_ANSWERS_HEADER = "Answers from other projects arrived.\n"
UNANSWERED_LINE = (
    "{ref} wasn't answered. Carry on with what you have, say plainly which assumptions you made, and ask the "
    "person if you can't decide."
)


def _project_answers_text(payload: dict) -> str:
    """The answers a waiting agent picks up again with (each wrapped as untrusted), then a line for each
    question it goes on without; within MAX_RESUME_CHARS, the answers cut first."""
    tail = "".join(f"\n{UNANSWERED_LINE.format(ref=ref)}" for ref in payload.get("unanswered") or [])
    out = PROJECT_ANSWERS_HEADER if payload.get("answers") else ""
    for a in payload.get("answers") or []:
        lines = [str(a.get("answer_md") or "").strip()]
        if a.get("citations"):
            lines += ["", "Sources:"] + [
                f"- {c['path']}:{c['start_line']}-{c['end_line']}" for c in a["citations"]
            ]
        header = f"\n### {a.get('ref')}: {_escape(' '.join(str(a.get('title') or '').split()))}\n"
        room = MAX_RESUME_CHARS - len(out) - len(tail) - len(header) - len(wrap_untrusted("answer", "")) - 1
        if room < 100:
            break
        text = _escape("\n".join(lines))
        if len(text) > room:
            text = text[: room - 15] + " …[truncated]"
        out += header + wrap_untrusted("answer", text) + "\n"
    if not payload.get("answers"):
        out = out.rstrip("\n")
    return (out.rstrip("\n") + tail)[:MAX_RESUME_CHARS]


def resume_text(kind: str, payload: Any) -> str:
    """The short text sent when a session is resumed. Payload by kind:
    answer {choice_label?, text?, data?}; rejection {comment, kind: "design"|"plan"};
    nudge {text?} (or a str); findings: list of finding dicts;
    failures_accepted {by, names, failing_total} (MC-97: a person chose Finish anyway)."""
    if kind == "answer":
        parts = []
        if payload.get("choice_label"):
            parts.append(f"Chosen: {payload['choice_label']}")
        if payload.get("text"):
            parts.append(str(payload["text"]))
        if payload.get("data") is not None:
            parts.append("Form answer (JSON):\n" + json.dumps(payload["data"], ensure_ascii=False, indent=2))
        return _bounded("The human answered your question.\n", "answer", "\n".join(parts) or "(no answer text)")
    if kind == "rejection":
        tool = "submit_plan" if payload.get("kind") == "plan" else "submit_design"
        return _bounded(
            f"The reviewer rejected your {payload.get('kind', 'design')}.\n",
            "rejection",
            str(payload.get("comment") or "(no comment)"),
            f"\nRevise and resubmit with {tool}.",
        )
    if kind == "nudge":
        text = payload if isinstance(payload, str) else (payload or {}).get("text")
        return (text or NUDGE_DEFAULT)[:MAX_RESUME_CHARS]
    if kind == "project_answers":
        return _project_answers_text(payload)
    if kind == "findings":
        return _bounded(
            "Review findings to address:\n", "findings", _findings_text(payload),
            "\nFix these, then complete the step again.",
        )
    if kind == "failures_accepted":
        names = payload.get("names") or []
        more = (payload.get("failing_total") or 0) - len(names)
        listed = "\n".join(names) or "(you named no tests)"
        if more > 0:
            listed += f"\n…and {more} more"
        return _bounded(
            f"{payload.get('by') or 'A person'} chose Finish anyway: they accepted the failing tests you reported.\n",
            "accepted_tests", listed,
            "\nCarry out the finishing option now. In the pull request description, list these tests under \"Known "
            "failing tests\" as accepted by that person. Then call report_finish with tests_passed=false and the same "
            "failures.",
        )
    raise ValueError(f"unknown resume kind {kind!r}")
