"""Exercise 3.4.2: the API over HTTP against the real seeded database.

    BEGIN                      -- db_conn fixture (outer transaction)
      SAVEPOINT ... RELEASE    -- PATCH: change_status
      SAVEPOINT ... RELEASE    -- GET: get_complaint (sees the PATCH: same connection)
    ROLLBACK                   -- after the test: the seed is untouched

Seed (python -m src.data.seed_database --reset): 120 complaints, 24 Open,
CMP005 In Review, CMP017 (customer CUS096) with 2 linked service requests.
Our IDs stand in for the brief's CP00001 / CP00005 / CP00017 / C0096.
"""
from src.data.database_manager import DatabaseManager
from src.data.seed_database import OPEN_COMPLAINTS, TOTAL_COMPLAINTS, seed_path
from tests.integration.conftest import count

ANALYST = {"X-Actor-Id": "EMP001", "X-Actor-Role": "Analyst", "X-Actor-Type": "human"}
SUPERVISOR = {"X-Actor-Id": "EMP002", "X-Actor-Role": "Supervisor", "X-Actor-Type": "human"}


def close_body(complaint_id, compensation="0.00"):
    return {"resolution": {"outcome": "upheld", "summary": "Refunded the disputed amount.",
                           "compensation_cad": compensation},
            "communication_date": "2026-09-01", "evidence_refs": [complaint_id]}


def test_patch_then_get(api, db_conn):
    patched = api.patch("/complaints/CMP001/status", headers=ANALYST,
                        json={"target_status": "In Review", "reason": "Picked up for review"})
    assert patched.status_code == 200

    complaint = api.get("/complaints/CMP001", headers=ANALYST).json()
    assert complaint["status"] == "In Review"
    assert complaint["history"][-1]["new_status"] == "In Review"


def test_seeded_complaint_with_linked_requests(api):
    response = api.get("/complaints/CMP017", headers=ANALYST)
    assert response.status_code == 200
    body = response.json()
    assert body["customer_id"] == "CUS096"
    assert len(body["linked_service_requests"]) == 2


def test_analyst_cannot_close_in_the_database(api, db_conn):
    response = api.post("/complaints/CMP005/close", headers=ANALYST, json=close_body("CMP005"))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "FORBIDDEN_ROLE"

    # Read the row back: the refusal must not have changed it.
    assert api.get("/complaints/CMP005", headers=ANALYST).json()["status"] == "In Review"


def test_close_at_the_approval_boundary(api, db_conn):
    response = api.post("/complaints/CMP005/close", headers=SUPERVISOR,
                        json=close_body("CMP005", compensation="1000.00"))
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "Closed"
    assert body["date_closed"]
    assert count(db_conn, "complaint", complaint_id="CMP005", status="Closed") == 1


def test_ready_with_the_real_database(api):
    response = api.get("/health/ready")
    assert response.status_code == 200
    assert response.json()["checks"]["complaint_db"] == "ok"


def test_database_is_unchanged_after_the_tests():
    """No fixture: its own DatabaseManager proves nothing the tests above did was committed."""
    db = DatabaseManager(f"sqlite:///{seed_path()}")
    try:
        with db.transaction() as session:
            assert count(session, "complaint", status="Open") == OPEN_COMPLAINTS        # 24
            assert count(session, "complaint") == TOTAL_COMPLAINTS                       # 120
            assert count(session, "complaint", complaint_id="CMP005", status="In Review") == 1
    finally:
        db.engine.dispose()
