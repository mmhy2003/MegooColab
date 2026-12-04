from sqlalchemy import func, select

from app.audit.models import AuditLog
from app.auth.models import Role
from app.core.db import SessionLocal
from app.workflow import methodology
from app.workflow.models import MethodologyVersion, Stage
from tests.factories import login, make_user


async def _count(db) -> int:
    return (await db.execute(select(func.count()).select_from(MethodologyVersion))).scalar_one()


async def test_seed_creates_v1_for_all_sixteen_keys_once(db):
    await methodology.seed_defaults(db)
    await db.commit()
    await methodology.seed_defaults(db)
    await db.commit()
    assert await _count(db) == 16
    versions = set((await db.execute(select(MethodologyVersion.version))).scalars())
    assert versions == {1}
    assert sorted(methodology.ALL_KEYS) == sorted(
        (await db.execute(select(MethodologyVersion.key))).scalars().all()
    )


async def test_every_default_mentions_its_tools(db):
    await methodology.seed_defaults(db)
    body = {k: (await methodology.current(db, k)).body_md for k in methodology.ALL_KEYS}
    assert "ask_human" in body["brainstorm"] and "submit_design" in body["brainstorm"]
    assert "follow_ups" in body["brainstorm"] and "follow_ups" in body["design_revision"]
    assert "submit_plan" in body["plan"]
    assert "complete_step" in body["build_implement"]
    assert "submit_review" in body["build_step_review"]
    assert "submit_review" in body["review_final"]
    assert "report_finish" in body["finish"]
    assert "report_pr_fix" in body["pr_fix"] and "git push" in body["pr_fix"]
    assert "submit_pr_review" in body["pr_review"] and "<!-- megoo:agent-review -->" in body["pr_review"]
    assert "kb_draft_read" in body["kb_draft"] and "kb_draft_submit" in body["kb_draft"]
    for key, text in body.items():
        assert "<untrusted" in text, key
        if key != "finish":
            assert "docs/superpowers/specs" not in text, key


async def test_admin_edit_creates_new_version_and_audits(client, db):
    await methodology.seed_defaults(db)
    admin = await make_user(db, role=Role.admin)
    await db.commit()
    await login(client, admin)
    r = await client.put("/api/methodology/plan", json={"body_md": "new plan text"})
    assert r.status_code == 200, r.text
    assert r.json()["version"] == 2 and r.json()["body_md"] == "new plan text"
    assert (await methodology.current(db, "plan")).version == 2
    listed = {i["key"]: i for i in (await client.get("/api/methodology")).json()}
    assert len(listed) == 16 and listed["plan"]["version"] == 2 and listed["plan"]["stage"] == "plan"
    versions = (await client.get("/api/methodology/plan/versions")).json()
    assert [v["version"] for v in versions] == [2, 1]
    old = await client.get("/api/methodology/plan/versions/1")
    assert old.status_code == 200 and old.json()["body_md"] != "new plan text"
    assert (await client.get("/api/methodology/plan/versions/9")).status_code == 404
    audit = (await db.execute(select(AuditLog).where(AuditLog.action == "methodology.updated"))).scalars().all()
    assert len(audit) == 1 and audit[0].data == {"key": "plan", "version": 2}


async def test_reviewers_cannot_ask_human_everyone_else_can(db):
    await methodology.seed_defaults(db)
    reviewers = {"build_step_review", "review_final", "finish_fix_review", "pr_review"}  # a reviewer judges what is there
    for key in methodology.STAGE_OF:  # a workflow's texts (a draft's writer asks the person in its reply)
        text = (await methodology.current(db, key)).body_md
        assert ("ask_human" in text) is (key not in reviewers), key
    for key in reviewers:
        text = (await methodology.current(db, key)).body_md
        tool = "submit_pr_review" if key == "pr_review" else "submit_review"  # the pull request's reviewer reports its own way
        assert "changes_requested" in text and "important" in text and tool in text, key
    assert "complete_step" not in (await methodology.current(db, "review_fix")).body_md.replace(
        "Do not call `complete_step`", ""
    )


async def test_concurrent_edit_clash_is_409(client, db, monkeypatch):
    await methodology.seed_defaults(db)
    admin = await make_user(db, role=Role.admin)
    await db.commit()
    await login(client, admin)
    real = methodology.current

    async def stale(db_, key):  # another admin saved v2 between our read and our insert
        row = await real(db_, key)
        async with SessionLocal() as other:
            other.add(MethodologyVersion(key=key, version=row.version + 1, body_md="theirs"))
            await other.commit()
        return row

    monkeypatch.setattr(methodology, "current", stale)
    r = await client.put("/api/methodology/plan", json={"body_md": "mine"})
    assert r.status_code == 409 and r.json()["detail"] == "methodology_conflict"
    monkeypatch.setattr(methodology, "current", real)
    assert (await real(db, "plan")).body_md == "theirs"


async def test_lifespan_seeds_defaults(app, db, monkeypatch):
    monkeypatch.setattr("app.main.hub.start", _noop)
    monkeypatch.setattr("app.main.hub.stop", _noop)
    monkeypatch.setattr("app.main.hub.ready.wait", _noop)
    async with app.router.lifespan_context(app):
        pass
    assert await _count(db) == 16


async def _noop(*a, **k):
    return None


async def test_member_cannot_edit_403(client, db):
    await methodology.seed_defaults(db)
    member = await make_user(db)
    await db.commit()
    await login(client, member)
    assert (await client.get("/api/methodology")).status_code == 200
    assert (await client.put("/api/methodology/plan", json={"body_md": "x"})).status_code == 403
    assert await _count(db) == 16


async def test_unknown_key_404(client, db):
    admin = await make_user(db, role=Role.admin)
    await db.commit()
    await login(client, admin)
    assert (await client.put("/api/methodology/nope", json={"body_md": "x"})).status_code == 404
    assert (await client.get("/api/methodology/nope/versions")).status_code == 404
    assert (await client.get("/api/methodology/nope/versions/1")).status_code == 404


async def test_base_version_mismatch_is_409_and_match_saves(client, db):
    await methodology.seed_defaults(db)
    admin = await make_user(db, role=Role.admin)
    await db.commit()
    await login(client, admin)
    stale = await client.put("/api/methodology/plan", json={"body_md": "stale", "base_version": 5})
    assert stale.status_code == 409 and stale.json()["detail"] == "methodology_conflict"
    assert (await methodology.current(db, "plan")).version == 1
    ok = await client.put("/api/methodology/plan", json={"body_md": "fresh", "base_version": 1})
    assert ok.status_code == 200 and ok.json()["version"] == 2
    again = await client.put("/api/methodology/plan", json={"body_md": "late", "base_version": 1})
    assert again.status_code == 409


def test_default_history_ends_with_the_current_texts():
    """Changing a default text needs its new hash appended to methodology_history (the upgrade relies on it)."""
    import hashlib

    from app.workflow.methodology_history import DEFAULT_HISTORY

    assert sorted(DEFAULT_HISTORY) == sorted(methodology.ALL_KEYS)
    for key in methodology.ALL_KEYS:
        text = (methodology.DEFAULTS_DIR / f"{key}.md").read_text(encoding="utf-8")
        assert DEFAULT_HISTORY[key][-1] == hashlib.sha256(text.encode("utf-8")).hexdigest(), key
        assert len(set(DEFAULT_HISTORY[key])) == len(DEFAULT_HISTORY[key]), key


def test_finish_text_sorts_failing_tests():
    """The finish agent sorts failing tests (flaky, base, new) and reports them instead of stopping to ask."""
    body = (methodology.DEFAULTS_DIR / "finish.md").read_text(encoding="utf-8")
    for phrase in ("report_test_failures", "on_base=true", "git switch --detach", "Known failing tests", "flaky",
                   "Finish anyway"):
        assert phrase in body, phrase
    assert "If anything fails, **stop**" not in body


def test_baseline_texts():
    """The build and review texts use the task's test baseline (MC-99); the finish texts keep their own check."""
    def text(key: str) -> str:
        return (methodology.DEFAULTS_DIR / f"{key}.md").read_text(encoding="utf-8")

    expected = {
        "build_implement": ("## The test baseline", "baseline=true", "baseline?", "new_failing",
                            "Never fix, skip or weaken a baseline test"),
        "build_step_fix": ("## The test baseline", "baseline?", "Never fix, skip or weaken a baseline test"),
        "build_step_review": ("## Compared with the test baseline", "is not a finding"),
        "review_final": ("## Test baseline",),
    }
    for key, phrases in expected.items():
        for phrase in phrases:
            assert phrase in text(key), (key, phrase)
    for key in ("finish", "finish_fix", "finish_fix_review"):
        assert "baseline=true" not in text(key), key


def test_build_implement_runs_focused_tests_and_the_full_suite_on_the_last_step():
    """A step runs focused tests; the full suite runs for the baseline, on the last step and at the finish (MC-236)."""
    body = (methodology.DEFAULTS_DIR / "build_implement.md").read_text(encoding="utf-8")
    for phrase in ("## Which tests to run", "**focused tests**", "Step N of N", "whichever step caused it",
                   "On a one-step plan", "Parallel tests", "let it finish", "The one\n  exception"):
        assert phrase in body, phrase
    for phrase in ("the full suite before you finish", "now and in full"):
        assert phrase not in body, phrase


def test_build_step_fix_runs_focused_tests_and_the_full_suite_only_on_the_last_step():
    """A fix round runs focused tests; on the last step it runs the full suite again before the commit (MC-236)."""
    body = (methodology.DEFAULTS_DIR / "build_step_fix.md").read_text(encoding="utf-8")
    for phrase in ("Run focused tests", "Step N of N", "whichever step caused it", "Parallel tests", "let it finish",
                   "last step's full suite"):
        assert phrase in body, phrase
    for phrase in ("then the full suite", "now and in full"):
        assert phrase not in body, phrase


def test_reviewers_accept_focused_test_runs():
    """A step's evidence is a focused run; the last step's whole-suite run is the Build's whole-suite evidence
    (MC-236)."""
    def text(key: str) -> str:
        return (methodology.DEFAULTS_DIR / f"{key}.md").read_text(encoding="utf-8")

    step = text("build_step_review")
    for phrase in ("evidence is a focused run", "did not run the whole suite is not a finding", "cover the diff",
                   "Step N of N", "no recorded whole-suite run is an `important` finding", "parallel run"):
        assert phrase in step, phrase
    final = text("review_final")
    for phrase in ("Steps report focused runs", "whole-suite evidence"):
        assert phrase in final, phrase


def test_plan_asks_for_focused_step_commands_and_a_parallel_final_verification():
    """The planner writes focused test commands into steps and the full suite, in parallel, into the final
    verification (MC-236)."""
    body = (methodology.DEFAULTS_DIR / "plan.md").read_text(encoding="utf-8")
    for phrase in ("test command is focused", 'Never write "run the full suite"', "parallel form", "as installed",
                   "say so in one line"):
        assert phrase in body, phrase


def test_every_text_that_lists_ask_human_teaches_forms():
    """Every agent that can ask a person learns it may ask with a form (MC-172)."""
    keys = []
    for key in methodology.ALL_KEYS:
        body = (methodology.DEFAULTS_DIR / f"{key}.md").read_text(encoding="utf-8")
        if "`ask_human(" not in body:
            continue
        keys.append(key)
        for phrase in ("form?", "get_form_guide()", "**Forms.**"):
            assert phrase in body, (key, phrase)
    assert len(keys) == 10


def test_freestyle_and_finish_texts_teach_cards():
    """The agents that reply with a result learn they may show it as a card, and still reply in text (MC-173)."""
    for key in ("freestyle", "finish"):
        body = (methodology.DEFAULTS_DIR / f"{key}.md").read_text(encoding="utf-8")
        for phrase in ("`show_card(key, title, text, card)`", "get_card_guide()", "**Cards.**", "still reply in text"):
            assert phrase in body, (key, phrase)


def test_freestyle_text_teaches_mockups():
    """A freestyle chat's agent may show mockups when asked, and let the person pick by clicking (MC-290)."""
    body = (methodology.DEFAULTS_DIR / "freestyle.md").read_text(encoding="utf-8")
    for phrase in ("`show_mockup(key, html, title)`", "**Mockups.**", "mockup_html?", "mockup_choices",
                   "data-megoo-choice", "Never show one unprompted", "Still reply in text"):
        assert phrase in body, phrase


def _old_default(monkeypatch, key: str, text: str) -> None:
    """Pretend `text` shipped as an earlier default of `key`."""
    import hashlib

    from app.workflow import methodology_history

    history = dict(methodology_history.DEFAULT_HISTORY)
    history[key] = [hashlib.sha256(text.encode("utf-8")).hexdigest(), *history[key]]
    monkeypatch.setattr(methodology_history, "DEFAULT_HISTORY", history)


async def test_seed_upgrades_an_uncustomised_old_default_once(db, monkeypatch):
    _old_default(monkeypatch, "review_final", "# Old review text\n")
    db.add(MethodologyVersion(key="review_final", version=1, body_md="# Old review text\n", created_by=None))
    await db.commit()
    await methodology.seed_defaults(db)
    await db.commit()
    await methodology.seed_defaults(db)
    await db.commit()
    rows = (await db.execute(
        select(MethodologyVersion).where(MethodologyVersion.key == "review_final").order_by(MethodologyVersion.version)
    )).scalars().all()
    current = (methodology.DEFAULTS_DIR / "review_final.md").read_text(encoding="utf-8")
    assert [(r.version, r.body_md == current, r.created_by) for r in rows] == [(1, False, None), (2, True, None)]
    audits = (await db.execute(select(AuditLog).where(AuditLog.action == "methodology.default_upgraded"))).scalars().all()
    assert [(a.data["key"], a.data["version"]) for a in audits] == [("review_final", 2)]


async def test_seed_leaves_a_customised_text_alone(db, monkeypatch):
    admin = await make_user(db, role=Role.admin)
    _old_default(monkeypatch, "review_final", "# Old review text\n")
    db.add(MethodologyVersion(key="review_final", version=1, body_md="# Old review text\n", created_by=None))
    db.add(MethodologyVersion(key="review_final", version=2, body_md="# Our own review rules\n", created_by=admin.id))
    await db.commit()
    await methodology.seed_defaults(db)
    await db.commit()
    latest = await methodology.current(db, "review_final")
    assert (latest.version, latest.body_md) == (2, "# Our own review rules\n")


async def test_defaults_teach_the_disciplines(db):
    await methodology.seed_defaults(db)
    body = {r.key: r.body_md for r in await methodology.current_all(db)}
    for key in ("brainstorm", "design_revision"):
        assert "show_mockup" in body[key] and "design_submitted" in body[key], key
    for key in ("build_implement", "build_step_fix", "review_fix", "finish_fix", "finish"):
        text = body[key]
        assert "record_tests" in text and "## When something fails" in text, key
        assert "root cause" in text and "three" in text, key  # three failed fixes: stop and ask
        assert "Evidence before claims" in text, key
    for key in ("build_implement", "build_step_fix", "review_fix", "finish_fix"):
        assert "record_decision" in body[key] and "kb_write" in body[key], key
    assert "| Excuse |" in body["build_implement"]  # the TDD excuses table
    # final review fix: finish diagnoses a failure but never changes code after the final review
    assert "quick, clear fix" not in body["finish"]
    assert "Do not change any code in this stage" in body["finish"]
    for key in ("build_step_review", "review_final", "finish_fix_review"):
        assert "Decisions the agent recorded" in body[key] and "Recorded test runs" in body[key], key
        assert "record_tests" not in body[key] and "record_decision" not in body[key], key


def test_finish_fix_texts():
    """A fix round on the tests that failed at finish (MC-98) has its own fix and review texts in the Review stage."""
    assert methodology.KEYS[Stage.review] == ["review_final", "review_fix", "finish_fix", "finish_fix_review"]
    fix = (methodology.DEFAULTS_DIR / "finish_fix.md").read_text(encoding="utf-8")
    assert fix.startswith("# Review: fix the tests that failed at finish\n")
    for phrase in ("Tests that failed at finish", "Never skip, delete or weaken a test", "never rebase", "ask_human",
                   "Do not call `complete_step`"):
        assert phrase in fix, phrase
    review = (methodology.DEFAULTS_DIR / "finish_fix_review.md").read_text(encoding="utf-8")
    assert review.startswith("# Review: review the fix for the tests that failed at finish\n")
    for phrase in ("The fix to review", "git diff", "critical", "submit_review"):
        assert phrase in review, phrase


def test_cron_text_teaches_panels():
    """A cron's agent learns when a panel is worth sending, and that the report stands without it (MC-174)."""
    body = (methodology.DEFAULTS_DIR / "cron.md").read_text(encoding="utf-8")
    for phrase in ("panel?", "get_panel_guide()", "## A panel", "complete without it", "from the last panel",
                   "refused twice"):
        assert phrase in body, phrase


DESIGN_SECTIONS = ("**Goal**", "**Terms**", "**Decisions**", "**Locked decisions**", "**Routine choices**",
                   "**Verified facts**", "**Architecture**", "**Data and interfaces**",
                   "**Error handling and edge cases**", "**Testing**", "**Risks**", "**Deferred**", "**Open threads**",
                   "**Out of scope**")
LOCKED_TESTS = ("hard to reverse", "surprising without context", "real trade-off")


def test_brainstorm_text_rates_questions_and_shows_screens_after_their_questions():
    """A brainstorm question names its level, rates its choices and names the recommendation's weakest axis; a
    preview mockup comes after the questions that shape the screen, drawn by a subagent when there is one (MC-245)."""
    body = (methodology.DEFAULTS_DIR / "brainstorm.md").read_text(encoding="utf-8")
    for phrase in ("## How to ask a question", "**Skim**", "**Check**", "**Decide carefully**", "**Your call**",
                   "My lean", "weakest axis", "UX", "correctness", "risk", "cost", "never build effort", "300",
                   "don't invent a weakness", "**Terms.**", "Verified facts", "preview mockup", "**Visual question.**",
                   "subagent", "never the HTML", "assumed", "Reopen, never override",
                   "Never change an answered question on your own"):
        assert phrase in body, phrase
    assert "Show visuals when words are not enough" not in body
    assert len(body) <= 15_000


def test_design_texts_teach_the_design_template():
    """Both design texts list the same sections, in order, and the three tests of a locked decision (MC-245)."""
    keys = ("brainstorm", "design_revision")
    for key in keys:
        body = (methodology.DEFAULTS_DIR / f"{key}.md").read_text(encoding="utf-8")
        assert "## What a design contains" in body, key
        section = body.split("## What a design contains", 1)[1].split("\n## ", 1)[0]
        positions = [section.find(name) for name in DESIGN_SECTIONS]
        assert -1 not in positions, (key, [n for n, p in zip(DESIGN_SECTIONS, positions) if p == -1])
        assert positions == sorted(positions), key
        for phrase in LOCKED_TESTS:
            assert phrase in section, (key, phrase)


def test_design_revision_text_keeps_the_brainstorm_rules():
    """A revision, which may run in a fresh session, asks and draws as the brainstorm does, keeps an older design's
    sections, and passes its follow-up tasks again (MC-245)."""
    body = (methodology.DEFAULTS_DIR / "design_revision.md").read_text(encoding="utf-8")
    for phrase in ("**Skim**", "**Check**", "**Decide carefully**", "**Your call**", "My lean", "weakest axis", "300",
                   "never build effort", "don't invent a", "preview mockup", "visual question", "subagent",
                   "never the HTML", "assumed", "reopens it", "is not restructured",
                   "`submit_design(key, markdown, follow_ups?)` with the **complete**"):
        assert phrase in body, phrase
    assert "Call `submit_design(key, markdown)`" not in body
    assert len(body) <= 8_500
