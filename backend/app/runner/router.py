import asyncio
import contextlib
import json
import logging
import time
import uuid

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import ValidationError
from sqlalchemy import select

from app.agent_runs.models import AgentRun
from app.agent_runs.service import (
    apply_update,
    apply_updates,
    claim_held_runs,
    dispatch_pending,
    fail_disconnected_runs,
    fail_unclaimed_runs,
    finish_run,
)
from app.agents.models import Agent, AgentBinding
from app.agents.service import bound_project_ids, publish_agents_updated
from app.auth.models import PersonalAccessToken, TokenScope
from app.auth.tokens import resolve_bearer
from app.core.db import SessionLocal
from app.core.events import Event, hub
from app.hub import importing as hub_importing
from app.hub import machines as hub_machines
from app.projects.models import Project
from app.ratelimit.ws import CLOSE_RATE_LIMITED, connect_allowed
from app.runner import grace
from app.runner.inbox import Inbox
from app.runner.protocol import (
    CLOSE_IDLE,
    CLOSE_PROTOCOL_ERROR,
    CLOSE_UNAUTHORIZED,
    AgentReport,
    AgentStatus,
    ConfigChanged,
    Hello,
    RunCancel,
    RunFinished,
    RunsHeld,
    RunSteerResult,
    RunUpdate,
    ToolsDrift,
    ToolsFound,
    ToolsReport,
    Welcome,
    WelcomeAgent,
    WelcomeBinding,
    WorktreesCheck,
    runner_message,
)
from app.runner.registry import RESUME_CAPABILITY, WORKTREES_CAPABILITY, RunnerClosed, RunnerConn, registry
from app.runner.worktrees import WORKTREES_RELEASED

log = logging.getLogger(__name__)
router = APIRouter()

# module-level so tests can monkeypatch them small
REVALIDATE_EVERY_SECONDS = 15
IDLE_TIMEOUT_SECONDS = 45
RECHECK_EVENTS = {"user.deactivated", "sessions.revoked", "tokens.revoked"}


def _bearer(websocket: WebSocket) -> str | None:
    scheme, _, value = websocket.headers.get("authorization", "").partition(" ")
    return value.strip() if scheme.lower() == "bearer" and value.strip() else None


async def _authorize(raw: str | None) -> tuple[uuid.UUID, uuid.UUID] | None:
    """(user id, token id) behind a live runner-scoped token, else None."""
    if raw is None:
        return None
    async with SessionLocal() as db:
        resolved = await resolve_bearer(db, raw, scope=TokenScope.runner)
        await db.commit()  # persists last_used_at
        return (resolved[0].id, resolved[1].id) if resolved else None


async def build_welcome(user_id: uuid.UUID, token_id: uuid.UUID) -> Welcome:
    """The agents linked to this runner's token, with their bindings."""
    async with SessionLocal() as db:
        agents = (
            (
                await db.execute(
                    select(Agent)
                    .where(Agent.owner_id == user_id, Agent.runner_token_id == token_id)
                    .order_by(Agent.created_at, Agent.id)
                )
            )
            .scalars()
            .all()
        )
        rows = await db.execute(
            select(AgentBinding.agent_id, Project.key, AgentBinding.local_path)
            .join(Project, Project.id == AgentBinding.project_id)
            .where(AgentBinding.agent_id.in_([a.id for a in agents]))
            .order_by(Project.key)
        )
        bindings: dict[uuid.UUID, list[WelcomeBinding]] = {}
        for agent_id, key, path in rows.all():
            bindings.setdefault(agent_id, []).append(WelcomeBinding(project_key=key, local_path=path))
        return Welcome(
            user_id=user_id,
            agents=[
                WelcomeAgent(
                    agent_id=a.id,
                    name=a.name,
                    program=a.program,
                    max_concurrent_runs=a.max_concurrent_runs,
                    bindings=bindings.get(a.id, []),
                    model=a.model,
                    effort=a.effort,
                )
                for a in agents
            ],
            grace_seconds=grace.seconds(),
        )


async def _publish_availability(user_id: uuid.UUID, agent_ids: set[uuid.UUID]) -> None:
    """agents.updated for the projects these agents are bound to (and the owner's own views)."""
    if not agent_ids:
        return
    async with SessionLocal() as db:
        projects: set[uuid.UUID] = set()
        for agent_id in agent_ids:
            projects |= await bound_project_ids(db, agent_id)
        await publish_agents_updated(db, user_id, projects)
        await db.commit()


async def _apply_reports(conn: RunnerConn, reports: list[AgentReport | AgentStatus]) -> None:
    """Record availability for this machine's own agents only; publish if anything changed."""
    owned = set(conn.owned_agents)
    changed: set[uuid.UUID] = set()
    for r in reports:
        if r.agent_id in owned and conn.set_availability(
            r.agent_id, r.available, r.problems, getattr(r, "read_only_tools", None)
        ):
            changed.add(r.agent_id)
    await _publish_availability(conn.user_id, changed)
    await _dispatch(conn.user_id)


async def _dispatch(user_id: uuid.UUID) -> None:
    """Send queued runs to agents that are now available. A failure must not kill the socket."""
    try:
        from app.a2a.routing import route_queued  # local: a2a imports the run service
        from app.workflow import engine

        async with SessionLocal() as db:
            await route_queued(db)  # queued questions may now have an answering agent (A2A-5)
            await engine.dispatch_queued(db)
            await dispatch_pending(db, user_id)
            await db.commit()
    except Exception:
        log.exception("runner: dispatching queued runs failed")


async def _fail_runs(conn: RunnerConn) -> None:
    from app.workflow import engine  # local: the engine imports the run service

    async with SessionLocal() as db:
        await fail_disconnected_runs(db, conn)
        await db.commit()
        await engine.dispatch_queued(db)  # a failed answering run's question may have gone to another agent


async def _fail_unclaimed(conn: RunnerConn) -> None:
    try:
        from app.workflow import engine  # local: the engine imports the run service

        async with SessionLocal() as db:
            await fail_unclaimed_runs(db, conn)
            await db.commit()
            await engine.dispatch_queued(db)  # as in _fail_runs
    except Exception:
        log.exception("runner: failing leftover running runs failed")


async def _run_message(handler, *args) -> None:
    """Apply one run update or finish in its own transaction. A failure must not kill the socket."""
    try:
        async with SessionLocal() as db:
            await handler(db, *args)
            await db.commit()
    except Exception:
        log.exception("runner: handling a run message failed")


async def _send_welcome(conn: RunnerConn, *, announce_change: bool) -> bool:
    """True if a welcome was sent."""
    welcome = await build_welcome(conn.user_id, conn.token_id)
    payload = welcome.model_dump(mode="json")
    conn.owned_agents = {a.agent_id for a in welcome.agents}
    conn.retain_agents(conn.owned_agents)
    if announce_change:
        if payload == conn.last_welcome:
            return False  # nothing the runner cares about changed (e.g. our own availability events)
        await conn.send(ConfigChanged())
    conn.last_welcome = payload
    await conn.send(welcome)
    # only once sent: a run_start for a raised limit must reach the runner after the welcome that allows it
    conn.run_limits = {a.agent_id: a.max_concurrent_runs for a in welcome.agents}
    return True


def machine_os(goos: str) -> str:
    """The hub's name for a runner's runtime.GOOS."""
    return {"darwin": "macos"}.get(goos, goos)[:10]


async def _remember_machine(conn: RunnerConn, goos: str) -> None:
    """The machine's system and capabilities as its hello said, kept on its token for while it is offline."""
    async with SessionLocal() as db:
        token = await db.get(PersonalAccessToken, conn.token_id)
        if token is None:
            return
        caps = sorted(conn.capabilities)
        if token.runner_os != machine_os(goos) or token.runner_capabilities != caps:
            token.runner_os = machine_os(goos)
            token.runner_capabilities = caps
            await db.commit()


async def _hub(conn: RunnerConn, work) -> None:
    """Tool Hub work for this connection's machine, in its own transaction."""
    async with SessionLocal() as db:
        token = await db.get(PersonalAccessToken, conn.token_id)
        if token is None or token.user_id != conn.user_id:
            return
        await work(db, token)
        await db.commit()


async def _handle(conn: RunnerConn, text: str) -> bool:
    """Process one runner message. False means a protocol error."""
    try:
        msg = runner_message.validate_python(json.loads(text))
    except (ValueError, ValidationError):
        return False
    conn.touch()
    await _apply(conn, msg)
    return True


async def _apply(conn: RunnerConn, msg) -> None:
    """Apply one valid runner message (the inbox's worker calls it, in the order the messages arrived)."""
    if isinstance(msg, Hello):
        conn.capabilities = set(msg.capabilities)
        conn.version, conn.os = msg.runner_version, msg.os
        await _remember_machine(conn, msg.os)
        if "tools/1" in conn.capabilities:
            await _hub(conn, lambda db, token: hub_machines.deliver(db, token))
        if not (RESUME_CAPABILITY in conn.capabilities and grace.seconds() > 0):
            await _fail_unclaimed(conn)  # a resume/1 runner's runs_held settles them instead
        await _apply_reports(conn, msg.agents)
    elif isinstance(msg, AgentStatus):
        await _apply_reports(conn, [msg])
    elif isinstance(msg, RunUpdate):
        await _run_updates(conn, [msg])
    elif isinstance(msg, RunFinished):
        if await _on_this_machine(conn, msg.run_id):
            await _run_message(finish_run, conn.user_id, msg.run_id, msg.outcome, msg.summary, msg.error, msg)
        conn.run_ids.discard(msg.run_id)
    elif isinstance(msg, ToolsReport):
        await _hub(conn, lambda db, token: hub_machines.apply_report(db, token, msg))
    elif isinstance(msg, ToolsDrift):
        await _hub(conn, lambda db, token: hub_machines.apply_drift(db, token, msg))
    elif isinstance(msg, ToolsFound):
        await _hub(conn, lambda db, token: hub_importing.apply_found(db, token, msg))
    elif isinstance(msg, RunSteerResult):
        if await _on_this_machine(conn, msg.run_id):
            from app.workflow import (
                instructions,  # local: the workflow imports this module's neighbours
            )

            await _run_message(instructions.on_steer_result, msg.run_id, msg.message_id, msg.outcome, msg.error)
    elif isinstance(msg, RunsHeld):
        await _runs_held(conn, msg)
    # Heartbeat only refreshes last_seen (the inbox's reader does that)


def _holds_runs(conn: RunnerConn) -> bool:
    """A connection that ended whose running runs wait for the runner to come back instead of failing now."""
    return (grace.seconds() > 0 and conn.close_code != CLOSE_UNAUTHORIZED
            and (RESUME_CAPABILITY in conn.capabilities or grace.pending(conn.token_id)))


async def _runs_held(conn: RunnerConn, msg: RunsHeld) -> None:
    """The runner lists the runs it still holds: they are this connection's; a listed run that is no longer running
    gets run_cancel; the running runs it did not list fail; the token's deadline is settled."""
    try:
        async with SessionLocal() as db:
            stale = await claim_held_runs(db, conn, msg.runs)
        for run_id in stale:
            with contextlib.suppress(RunnerClosed):
                await conn.send(RunCancel(run_id=run_id))
        await _fail_unclaimed(conn)
    finally:
        conn.runs_held_seen = True
        grace.cancel(conn.token_id)
    await _dispatch(conn.user_id)


async def _run_updates(conn: RunnerConn, updates: list[RunUpdate]) -> None:
    """A batch of run updates in one transaction, one task.updated per task; if it fails, one by one as before."""
    allowed: dict[uuid.UUID, bool] = {}
    for u in updates:
        if u.run_id not in allowed:
            allowed[u.run_id] = await _on_this_machine(conn, u.run_id)
    mine = [u for u in updates if allowed[u.run_id]]
    if not mine:
        return
    try:
        async with SessionLocal() as db:
            await apply_updates(db, conn.user_id, mine)
            await db.commit()
    except Exception:
        log.exception("runner: a batch of %d run updates failed; applying them one by one", len(mine))
        for u in mine:
            await _run_message(apply_update, conn.user_id, u.run_id, u.seq, u.kind, u.data)


async def _on_this_machine(conn: RunnerConn, run_id: uuid.UUID) -> bool:
    """Run messages count only from the machine the run belongs to: one it was sent over, or one whose
    agent is linked to this connection's token. Another machine of the same person is ignored."""
    if run_id in conn.run_ids:
        return True
    async with SessionLocal() as db:
        token_id = await db.scalar(
            select(Agent.runner_token_id).join(AgentRun, AgentRun.agent_id == Agent.id).where(AgentRun.id == run_id)
        )
    return token_id == conn.token_id


async def _cancel(*tasks: asyncio.Task) -> None:
    for t in tasks:
        t.cancel()
    for t in tasks:
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await t


@router.websocket("/api/runner/ws")
async def runner_socket(websocket: WebSocket) -> None:
    if not await connect_allowed(websocket):
        await websocket.close(code=CLOSE_RATE_LIMITED)
        return
    # subscribe before authorizing so nothing published after the handshake is missed
    queue = hub.subscribe()
    conn: RunnerConn | None = None
    inbox: Inbox | None = None
    raw = _bearer(websocket)
    try:
        who = await _authorize(raw)
        await websocket.accept()
        if who is None:
            await websocket.close(code=CLOSE_UNAUTHORIZED)
            return
        user_id, token_id = who
        conn = await registry.connect(token_id, user_id, websocket)
        await _send_welcome(conn, announce_change=False)
        inbox = Inbox(conn, _apply, _run_updates)
        await _serve(conn, queue, raw, inbox)
    except (WebSocketDisconnect, RunnerClosed):  # the runner went away
        pass
    finally:
        hub.unsubscribe(queue)
        if conn is not None:
            registry.disconnect(conn)
            # shielded: a cancelled handler (server shutdown) must still fail its runs
            await asyncio.shield(asyncio.ensure_future(_cleanup(conn, inbox)))


async def _cleanup(conn: RunnerConn, inbox: Inbox | None = None) -> None:
    lost = set(conn.available)
    # a run_finished queued before the drop still ends its run; a revoked token's messages are not applied
    if inbox is not None and conn.close_code != CLOSE_UNAUTHORIZED:
        try:
            await inbox.drain()
        except Exception:
            log.exception("runner disconnect: applying queued run messages failed")
    try:
        if _holds_runs(conn):  # the runner may come back within the grace period and list them in runs_held
            grace.hold(conn.token_id, conn.user_id, set(conn.run_ids))
        else:
            await _fail_runs(conn)
    except Exception:  # never let cleanup raise, but do not hide it
        log.exception("runner disconnect: failing running runs failed")
    try:
        await _publish_availability(conn.user_id, lost)
    except Exception:
        log.exception("runner disconnect: publishing availability failed")


async def _serve(conn: RunnerConn, queue: asyncio.Queue[Event], raw: str | None, inbox: Inbox | None = None) -> None:
    """Until the runner goes away: its messages are read and applied by the inbox (so the socket keeps being read
    however slow the database is), while this loop follows the hub's events, the idle limit and the token."""
    inbox = inbox or Inbox(conn, _apply, _run_updates)
    inbox.start()
    event = asyncio.create_task(queue.get())
    replaced = asyncio.create_task(conn.closed.wait())
    next_check = time.monotonic() + REVALIDATE_EVERY_SECONDS
    try:
        while True:
            now = time.monotonic()
            timeout = max(0.0, min(next_check - now, conn.last_seen + IDLE_TIMEOUT_SECONDS - now))
            done, _ = await asyncio.wait(
                {inbox.worker, event, replaced}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
            )
            if replaced in done:
                return  # already closed with 4409
            if inbox.worker in done:  # the runner went away, or sent what is not a valid message
                if inbox.end is not None and inbox.end.invalid:
                    await conn.close(CLOSE_PROTOCOL_ERROR)
                return
            recheck = False
            if event in done:
                ev: Event = event.result()
                event = asyncio.create_task(queue.get())
                if ev.user_id == conn.user_id and ev.project_id is None:
                    if ev.type in RECHECK_EVENTS:
                        recheck = True
                    elif ev.type == "agents.updated":
                        try:
                            changed = await _send_welcome(conn, announce_change=True)
                        except RunnerClosed:
                            return  # the runner is gone; the caller cleans up
                        if changed:
                            await _dispatch(conn.user_id)  # a raised runs-at-once limit starts waiting work
                    elif ev.type == WORKTREES_RELEASED and WORKTREES_CAPABILITY in conn.capabilities:
                        try:
                            await conn.send(WorktreesCheck())
                        except RunnerClosed:
                            return  # the runner is gone; the caller cleans up
            if time.monotonic() - conn.last_seen >= IDLE_TIMEOUT_SECONDS:
                await conn.close(CLOSE_IDLE)
                return
            if recheck or time.monotonic() >= next_check:
                next_check = time.monotonic() + REVALIDATE_EVERY_SECONDS
                if await _authorize(raw) is None:
                    await conn.close(CLOSE_UNAUTHORIZED)
                    return
    finally:
        await inbox.stop()
        await _cancel(event, replaced)
