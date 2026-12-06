import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.routing import Route

from app.a2a.context import register as register_a2a_context
from app.chats.context import register as register_chats_context
from app.a2a.router import router as a2a_router
from app.a2a.routing import route_loop
from app.crons.scheduler import cron_loop
from app.triggers.context import register as register_triggers_context
from app.triggers.fire import trigger_loop
from app.workflow.auto_start import auto_start_loop
from app.agent_runs.router import router as agent_runs_router
from app.agent_runs.service import fail_orphaned_runs
from app.agents.router import admin_router as admin_agents_router
from app.agents.router import project_agents_router
from app.agents.router import router as agents_router
from app.ai.client import usage_written
from app.ai.router import router as ai_router
from app.audit.router import router as audit_router
from app.auth.router import router as auth_router
from app.auth.passkeys_router import router as passkeys_router
from app.auth.tokens_router import router as tokens_router
from app.push.router import router as push_router
from app.auth.tokens_router import self_router as tokens_self_router
from app.core.config import get_settings
from app.core.csrf import CsrfHeaderMiddleware
from app.core.db import SessionLocal
from app.core.events import hub
from app.core.logs import setup_logging
from app.dashboard.router import router as dashboard_router
from app.git.router import names_router as git_names_router
from app.git.router import router as git_router
from app.git.router import webhook_router as git_webhook_router
from app.jobs.router import router as jobs_router
from app.kb.access import ensure_spaces
from app.kb.context import register as register_kb_context
from app.kb.router import router as kb_router
from app.kb_drafts.router import router as kb_drafts_router
from app.crons.router import router as crons_router
from app.triggers.router import router as triggers_router
from app.secrets.router import router as secrets_router
from app.mcp_server.server import MCP_PATH, build_mcp
from app.memory import dream as _memory_dream  # noqa: F401 - registers the dreaming jobs
from app.memory import extract as _memory_extract  # noqa: F401 - registers jobs and the reindex hook
from app.memory import fakes as _memory_fakes  # noqa: F401 - fake-mode model replies
from app.memory.context import register as register_memory_context
from app.memory.entities import ensure_core_entities
from app.memory.router import router as memory_router
from app.notifications import jobs as _notifications_jobs  # noqa: F401 - registers the email job
from app.notifications.router import router as notifications_router
from app.org.router import router as org_router
from app.projects.router import router as projects_router
from app.ratelimit.middleware import RateLimitMiddleware
from app.ratelimit.router import router as rate_limits_router
from app.ratelimit.store import RateLimited, rate_limited_response
from app.realtime.router import router as realtime_router
from app.runner import grace
from app.runner.router import router as runner_router
from app.search.router import router as search_router
from app.setup.router import router as setup_router
from app.sprints.router import router as sprints_router
from app.tasks.activity import router as activity_router
from app.tasks.router import router as tasks_router
from app.teams.router import router as teams_router
from app.hub.admin_router import admin_router as admin_hub_router
from app.hub.machines_router import machines_router as hub_machines_router
from app.hub.router import router as hub_router
from app.users.router import admin_router as admin_users_router
from app.users.router import users_router
from app.updates.router import router as updates_router
from app.telegram.router import router as telegram_router
from app.images.router import router as images_router
from app.images.runner_router import router as runner_images_router
from app.runner.worktrees_router import router as runner_worktrees_router
from app.workflow.methodology import seed_defaults
from app.workflow.router import router as workflow_router
from app.chats.router import router as chats_router

log = logging.getLogger(__name__)

BACKEND_DIR = Path(__file__).resolve().parent.parent
EXAMPLE_SECRET_KEY = "CHANGE_ME_generate_with_openssl_rand_hex_32"
MIN_SECRET_KEY_LENGTH = 16


def validate_secret_key(key: str) -> None:
    if key == EXAMPLE_SECRET_KEY or len(key) < MIN_SECRET_KEY_LENGTH:
        raise RuntimeError(
            "SECRET_KEY is missing, too short or still the example value. "
            "Generate one with `openssl rand -hex 32` and set it in .env."
        )


def run_migrations() -> None:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    command.upgrade(cfg, "head")


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    validate_secret_key(settings.secret_key)
    if settings.run_migrations_on_startup:
        # env.py uses asyncio.run(), so run it off the server's event loop
        await asyncio.to_thread(run_migrations)
    async with SessionLocal() as session:
        await seed_defaults(session)
        await ensure_spaces(session)
        await ensure_core_entities(session)
        await fail_orphaned_runs(session)  # runs of agents no runner can claim (from before per-machine runners)
        await session.commit()
    await hub.start(settings.database_url)
    try:
        await asyncio.wait_for(hub.ready.wait(), timeout=10)
    except TimeoutError:
        log.error("event hub not connected yet; live updates start once the database is reachable")
    # runs still running from before a restart wait for their runner, and fail if it never returns (MC-214)
    try:
        await grace.hold_at_startup()
    except Exception:
        log.exception("runner grace: scheduling startup deadlines failed")
    # agent-to-agent questions are routed here: runner connections live in this process (A2A-2)
    stop_routing = asyncio.Event()
    routing_task = asyncio.create_task(route_loop(stop_routing))
    # crons are started here too: their runs go to this process's runner connections
    cron_task = asyncio.create_task(cron_loop(stop_routing))
    # and triggered chats, for the same reason
    trigger_task = asyncio.create_task(trigger_loop(stop_routing))
    # and auto-start, for the same reason: the runs it queues go to this process's runners (MC-307)
    auto_start_task = asyncio.create_task(auto_start_loop(stop_routing))
    try:
        # a mounted sub-app's own lifespan never runs, so the host enters the session manager
        async with app.state.mcp.session_manager.run():
            yield
    finally:
        stop_routing.set()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(routing_task, 5)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(cron_task, 5)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(trigger_task, 5)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(auto_start_task, 5)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(usage_written(), 5)
        grace.cancel_all()  # no runner's deadline outlives the app
        await hub.stop()


def create_app() -> FastAPI:
    from app.search import (
        capture,  # local: installs session hooks that queue search index updates
    )

    setup_logging()  # after uvicorn's own setup, which runs before the app is imported
    capture.install()
    register_kb_context()
    register_memory_context()
    register_a2a_context()
    register_chats_context()
    register_triggers_context()
    app = FastAPI(
        title="MegooColab",
        lifespan=lifespan,
        openapi_url="/api/openapi.json",
        docs_url="/api/docs",
        redoc_url=None,
    )
    # bearer only, or (git webhooks) signed and cookie-free
    app.add_middleware(CsrfHeaderMiddleware, exempt_paths=frozenset({MCP_PATH}), exempt_prefixes=("/api/git/webhooks/",))

    # added last, so it runs first: a refused request does no other work
    app.add_middleware(RateLimitMiddleware)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError):
        # a refused secret is never echoed back: FastAPI's errors repeat the input they refused
        if "/secrets" in request.url.path:
            errors = [{k: v for k, v in e.items() if k not in ("input", "ctx")} for e in exc.errors()]
            return JSONResponse({"detail": errors}, status_code=422)
        return await request_validation_exception_handler(request, exc)

    @app.exception_handler(RateLimited)
    async def _rate_limited(_request: Request, exc: RateLimited) -> JSONResponse:
        return rate_limited_response(exc.retry_after)

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    for router in (
        setup_router,
        auth_router,
        passkeys_router,
        tokens_self_router,
        tokens_router,
        push_router,
        admin_users_router,
        users_router,
        org_router,
        audit_router,
        teams_router,
        hub_router,
        hub_machines_router,
        admin_hub_router,
        projects_router,
        agents_router,
        project_agents_router,
        admin_agents_router,
        tasks_router,
        activity_router,
        sprints_router,
        realtime_router,
        runner_router,
        agent_runs_router,
        workflow_router,
        chats_router,
        jobs_router,
        ai_router,
        kb_router,
        kb_drafts_router,
        secrets_router,
        crons_router,
        triggers_router,
        memory_router,
        a2a_router,
        git_router,
        git_names_router,
        git_webhook_router,
        notifications_router,
        dashboard_router,
        search_router,
        rate_limits_router,
        updates_router,
        telegram_router,
        images_router,
        runner_images_router,
        runner_worktrees_router,
    ):
        app.include_router(router)
    # added last, as a plain route: no other /api path can be shadowed, and no trailing-slash redirect
    app.state.mcp, mcp_endpoint = build_mcp()
    app.router.routes.append(Route(MCP_PATH, endpoint=mcp_endpoint))
    return app


app = create_app()
