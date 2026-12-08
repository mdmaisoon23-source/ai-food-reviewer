"""Scaffold tests: prove pytest, the fixtures, and the TestClient work from a fresh checkout."""
import database as db_mod
from database import create_review, get_review
from services.cleanup import purge_old_jobs


def test_pytest_runs():
    assert True


def test_health_endpoint(client):
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True


def test_isolated_database(db):
    rid = create_review("Ambur Star Biryani, Anna Nagar", "biryani", "tamil", "arun")
    row = get_review(rid)
    assert row is not None
    assert row["shop_input"] == "Ambur Star Biryani, Anna Nagar"
    assert row["status"] == "queued"
    assert get_review("does-not-exist") is None


def test_status_410_and_404(client):
    # 404 for truly unknown id
    res_unknown = client.get("/api/status/nonexistent123")
    assert res_unknown.status_code == 404

    # create a review, set status to done so it's not queued/running, set created_at far in the past and purge
    rid = create_review("Test Shop", "dosa", "tamil", "arun")
    db_mod.update_review(rid, status="done", created_at=0.0)
    res_normal = client.get(f"/api/status/{rid}")
    assert res_normal.status_code == 200

    purged = purge_old_jobs(retention_hours=0)
    assert purged >= 1

    res_expired = client.get(f"/api/status/{rid}")
    assert res_expired.status_code == 410

    # Test root status path /status/{rid} as well
    res_root = client.get(f"/status/{rid}")
    assert res_root.status_code == 410

    res_root_unknown = client.get("/status/nonexistent123")
    assert res_root_unknown.status_code == 404
