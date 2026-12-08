"""Scaffold tests: prove pytest, the fixtures, and the TestClient work from a fresh checkout."""
from database import create_review, get_review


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
