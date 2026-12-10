from sqlalchemy import delete, select

from app.audit.models import AuditLog
from app.jobs.models import Job
from tests.kb.test_api import _as, _create, _world


async def _pin(client, doc_id, pinned=True, status=200):
    r = await client.post(f"/api/kb/documents/{doc_id}/pin", json={"pinned": pinned})
    assert r.status_code == status, r.text
    return r.json()


async def _tree_pins(client, space_id) -> dict[str, bool]:
    tree = (await client.get(f"/api/kb/spaces/{space_id}/tree")).json()
    return {d["id"]: d["pinned"] for d in tree["documents"]}


async def _actions(db, doc_id) -> list[str]:
    rows = await db.execute(
        select(AuditLog.action).where(AuditLog.target_id == doc_id, AuditLog.action.like("kb.document.%pinned"))
        .order_by(AuditLog.created_at)
    )
    return list(rows.scalars())


async def test_pin_and_unpin(client, db):
    w = await _world(client, db)
    await _as(client, w["member"])
    doc = await _create(client, w["team"].id)
    assert doc["pinned"] is False
    assert (await _tree_pins(client, w["team"].id)) == {doc["id"]: False}

    pinned = await _pin(client, doc["id"])
    assert pinned["pinned"] is True
    assert pinned["updated_at"] == doc["updated_at"] and pinned["latest_revision"] == doc["latest_revision"]
    assert (await client.get(f"/api/kb/documents/{doc['id']}")).json()["pinned"] is True
    assert (await _tree_pins(client, w["team"].id)) == {doc["id"]: True}
    assert await _actions(db, pinned["id"]) == ["kb.document.pinned"]
    log = (await db.execute(select(AuditLog).where(AuditLog.action == "kb.document.pinned"))).scalar_one()
    assert log.actor_user_id == w["member"].id and log.data == {"space_id": str(w["team"].id)}

    # pinning again changes nothing
    await _pin(client, doc["id"])
    assert await _actions(db, pinned["id"]) == ["kb.document.pinned"]

    unpinned = await _pin(client, doc["id"], pinned=False)
    assert unpinned["pinned"] is False and unpinned["updated_at"] == doc["updated_at"]
    assert (await _tree_pins(client, w["team"].id)) == {doc["id"]: False}
    assert await _actions(db, pinned["id"]) == ["kb.document.pinned", "kb.document.unpinned"]


async def test_pin_queues_no_memory_extraction(client, db):
    w = await _world(client, db)
    await _as(client, w["member"])
    doc = await _create(client, w["team"].id)
    await db.execute(delete(Job))
    await db.commit()
    await _pin(client, doc["id"])
    await _pin(client, doc["id"], pinned=False)
    kinds = (await db.execute(select(Job.kind))).scalars().all()
    assert "mem.extract" not in kinds and "kb.embed" not in kinds


async def test_eleventh_pin_is_refused(client, db):
    w = await _world(client, db)
    await _as(client, w["member"])
    docs = [await _create(client, w["team"].id, title=f"Doc {i}") for i in range(11)]
    for d in docs[:10]:
        await _pin(client, d["id"])
    r = await client.post(f"/api/kb/documents/{docs[10]['id']}/pin", json={"pinned": True})
    assert r.status_code == 409 and r.json()["detail"] == "pin_limit"
    # the limit is per space
    other = await _create(client, w["org"].id, title="Elsewhere")
    await _pin(client, other["id"])
    # unpinning one frees a place
    await _pin(client, docs[0]["id"], pinned=False)
    assert (await _pin(client, docs[10]["id"]))["pinned"] is True


async def test_reader_cannot_pin(client, db):
    w = await _world(client, db)
    await _as(client, w["member"])
    doc = await _create(client, w["team"].id)
    await _as(client, w["viewer"])
    assert (await client.get(f"/api/kb/documents/{doc['id']}")).status_code == 200
    r = await client.post(f"/api/kb/documents/{doc['id']}/pin", json={"pinned": True})
    assert r.status_code == 403
    await _as(client, w["outsider"])
    r = await client.post(f"/api/kb/documents/{doc['id']}/pin", json={"pinned": True})
    assert r.status_code == 404


async def test_move_to_another_space_unpins(client, db):
    w = await _world(client, db)
    await _as(client, w["member"])
    doc = await _create(client, w["org"].id, title="Movable")
    await _pin(client, doc["id"])
    # a move inside the space keeps the pin
    folder = (await client.post(f"/api/kb/spaces/{w['org'].id}/folders", json={"name": "Sub"})).json()
    r = await client.post(f"/api/kb/documents/{doc['id']}/move",
                          json={"space_id": str(w["org"].id), "folder_id": folder["id"]})
    assert r.status_code == 200 and r.json()["pinned"] is True
    r = await client.post(f"/api/kb/documents/{doc['id']}/move", json={"space_id": str(w["team"].id)})
    assert r.status_code == 200 and r.json()["pinned"] is False


async def test_deleted_document_frees_its_place(client, db):
    w = await _world(client, db)
    await _as(client, w["member"])
    docs = [await _create(client, w["team"].id, title=f"Doc {i}") for i in range(11)]
    for d in docs[:10]:
        await _pin(client, d["id"])
    await _as(client, w["manager"])
    assert (await client.delete(f"/api/kb/documents/{docs[0]['id']}")).status_code == 204
    await _as(client, w["member"])
    assert (await _pin(client, docs[10]["id"]))["pinned"] is True
