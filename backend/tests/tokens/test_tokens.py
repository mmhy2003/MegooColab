from datetime import timedelta

from sqlalchemy import select

from app.auth.models import PersonalAccessToken, Role, TokenScope
from app.auth.service import now
from app.auth.tokens import resolve_bearer, token_level
from app.core.security import hash_token
from tests.factories import login, make_user


async def _mint(client, scopes=("mcp",), **extra) -> dict:
    r = await client.post("/api/tokens", json={"name": "t", "scopes": list(scopes), **extra})
    assert r.status_code == 201, r.text
    return r.json()


def _bearer(secret: str) -> dict:
    return {"Authorization": f"Bearer {secret}"}


async def test_create_token_shows_secret_once_and_stores_hash(client, db):
    u = await make_user(db)
    await login(client, u)
    r = await client.post("/api/tokens", json={"name": "laptop", "scopes": ["runner", "mcp"]})
    assert r.status_code == 201
    secret = r.json()["secret"]
    assert secret.startswith("mgc_") and r.json()["token"]["prefix"] == secret[:8]
    rows = (await db.execute(select(PersonalAccessToken.token_hash))).scalars().all()
    assert secret not in rows and hash_token(secret) in rows
    assert "secret" not in (await client.get("/api/tokens")).json()[0]


async def test_bearer_token_authenticates_and_ignores_cookies(client_factory, db):
    a = await make_user(db)
    b = await make_user(db)
    ca = client_factory()
    await login(ca, a)
    secret = (await _mint(ca))["secret"]
    cb = client_factory()
    await login(cb, b)  # cb has b's cookie...
    r = await cb.get("/api/auth/me", headers=_bearer(secret))
    assert r.json()["user"]["id"] == str(a.id)  # ...but the bearer wins
    r = await cb.get("/api/auth/me", headers={"Authorization": "Bearer mgc_bogus"})
    assert r.status_code == 401  # bad bearer never falls back to the cookie


async def test_revoked_token_rejected(client, client_factory, db):
    u = await make_user(db)
    await login(client, u)
    made = await _mint(client)
    anon = client_factory()
    assert (await anon.get("/api/auth/me", headers=_bearer(made["secret"]))).status_code == 200
    assert (await client.delete(f"/api/tokens/{made['token']['id']}")).status_code == 204
    assert (await anon.get("/api/auth/me", headers=_bearer(made["secret"]))).status_code == 401
    assert (await client.get("/api/tokens")).json()[0]["revoked_at"] is not None


async def test_expired_token_rejected(client, client_factory, db):
    u = await make_user(db)
    await login(client, u)
    made = await _mint(client, expires_in_days=7)
    assert made["token"]["expires_at"] is not None
    row = await db.get(PersonalAccessToken, made["token"]["id"])
    row.expires_at = now() - timedelta(seconds=1)
    await db.commit()
    anon = client_factory()
    assert (await anon.get("/api/auth/me", headers=_bearer(made["secret"]))).status_code == 401


async def test_scope_enforced(client, db):
    u = await make_user(db)
    await login(client, u)
    secret = (await _mint(client, scopes=["mcp"]))["secret"]
    assert await resolve_bearer(db, secret, scope=TokenScope.runner) is None
    assert await resolve_bearer(db, secret, scope=TokenScope.mcp) is not None
    assert await resolve_bearer(db, secret) is not None


async def test_last_used_touched_at_most_once_a_minute(client, db):
    u = await make_user(db)
    await login(client, u)
    secret = (await _mint(client))["secret"]
    await resolve_bearer(db, secret)
    row = (await db.execute(select(PersonalAccessToken))).scalar_one()
    first = row.last_used_at
    assert first is not None
    await resolve_bearer(db, secret)
    assert row.last_used_at == first
    row.last_used_at = first - timedelta(minutes=2)
    await resolve_bearer(db, secret)
    assert row.last_used_at > first - timedelta(minutes=1)


async def test_deactivation_revokes_tokens(client, client_factory, db, outbox):
    admin = await make_user(db, role=Role.admin)
    u = await make_user(db)
    cu = client_factory()
    await login(cu, u)
    secret = (await _mint(cu))["secret"]
    await login(client, admin)
    r = await client.post(f"/api/admin/users/{u.id}/deactivate")
    assert r.status_code == 204
    row = (await db.execute(select(PersonalAccessToken))).scalar_one()
    await db.refresh(row)
    assert row.revoked_at is not None
    assert (await client_factory().get("/api/auth/me", headers=_bearer(secret))).status_code == 401


async def test_bearer_post_passes_csrf_but_not_rest_auth(client_factory, db):
    u = await make_user(db)
    c = client_factory()
    await login(c, u)
    secret = (await _mint(c))["secret"]
    bare = client_factory()
    del bare.headers["X-Megoo-Client"]
    r = await bare.patch("/api/auth/me", json={"name": "Renamed"}, headers=_bearer(secret))
    assert r.status_code == 401 and r.json()["detail"] == "bearer_not_allowed"  # not csrf_header_missing
    r = await bare.patch("/api/auth/me", json={"name": "Again"})
    assert r.status_code == 403


async def test_cannot_revoke_someone_elses_token(client_factory, db):
    a = await make_user(db)
    b = await make_user(db)
    ca, cb = client_factory(), client_factory()
    await login(ca, a)
    await login(cb, b)
    made = await _mint(ca)
    assert (await cb.delete(f"/api/tokens/{made['token']['id']}")).status_code == 404
    assert (await cb.get("/api/tokens")).json() == []
    assert (await ca.get("/api/tokens")).json()[0]["revoked_at"] is None


async def test_scopes_required(client, db):
    await login(client, await make_user(db))
    r = await client.post("/api/tokens", json={"name": "t", "scopes": []})
    assert r.status_code == 422


async def test_cookie_only_endpoints_reject_bearer(client, client_factory, db):
    u = await make_user(db)
    await login(client, u)
    secret = (await _mint(client))["secret"]
    r = await client.post("/api/auth/logout", headers=_bearer(secret))
    assert r.status_code == 401


async def test_bearer_cannot_manage_tokens(client, client_factory, db):
    await login(client, await make_user(db))
    made = await _mint(client)
    h = _bearer(made["secret"])
    bare = client_factory()
    assert (await bare.get("/api/tokens", headers=h)).status_code == 401
    r = await bare.post("/api/tokens", json={"name": "x", "scopes": ["runner"]}, headers=h)
    assert r.status_code == 401
    assert (await bare.delete(f"/api/tokens/{made['token']['id']}", headers=h)).status_code == 401
    assert len((await client.get("/api/tokens")).json()) == 1


async def test_tokens_self_returns_scopes(client, client_factory, db):
    u = await make_user(db)
    await login(client, u)
    secret = (await _mint(client, scopes=("runner", "mcp")))["secret"]
    anon = client_factory()
    r = await anon.get("/api/tokens/self", headers=_bearer(secret))
    assert r.status_code == 200
    assert sorted(r.json()["scopes"]) == ["mcp", "runner"]
    # a cookie session describes no token
    assert (await client.get("/api/tokens/self")).status_code == 401
    assert (await anon.get("/api/tokens/self")).status_code == 401
    assert (await anon.get("/api/tokens/self", headers=_bearer("mgc_bogus"))).status_code == 401
    minted = await _mint(client, scopes=("runner",))
    assert (await client.delete(f"/api/tokens/{minted['token']['id']}")).status_code == 204
    assert (await anon.get("/api/tokens/self", headers=_bearer(minted["secret"]))).status_code == 401


async def test_create_each_level(client, db):
    u = await make_user(db)
    await login(client, u)
    for scopes in (["mcp_read"], ["mcp_knowledge"], ["mcp"], ["mcp_read", "runner"]):
        made = await _mint(client, scopes=scopes)
        assert made["token"]["scopes"] == scopes


async def test_two_mcp_levels_refused(client, db):
    u = await make_user(db)
    await login(client, u)
    for scopes in (["mcp", "mcp_read"], ["mcp_read", "mcp_knowledge"]):
        r = await client.post("/api/tokens", json={"name": "t", "scopes": scopes})
        assert r.status_code == 422
        assert r.json()["detail"] == "invalid_scopes"
    assert (await client.get("/api/tokens")).json() == []


async def test_token_self_returns_new_scopes(client, client_factory, db):
    u = await make_user(db)
    await login(client, u)
    secret = (await _mint(client, scopes=("mcp_read",)))["secret"]
    r = await client_factory().get("/api/tokens/self", headers=_bearer(secret))
    assert r.status_code == 200
    assert r.json() == {"scopes": ["mcp_read"]}


def test_token_level():
    assert token_level(["runner", "mcp_read"]) == "mcp_read"
    assert token_level(["mcp_read", "mcp"]) == "mcp"
    assert token_level(["runner"]) is None
