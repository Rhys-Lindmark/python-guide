from fastapi.testclient import TestClient

from orders.app import app
from orders.config import settings

client = TestClient(app)


def test_create_and_reject():
    ok = client.post("/orders", json={"user_id": "7", "category": "books", "amount": 12.5})
    assert ok.status_code == 201 and ok.json()["user_id"] == 7
    bad = client.post("/orders", json={"user_id": "x", "category": "pets", "amount": -1})
    assert bad.status_code == 422
    assert {e["loc"][-1] for e in bad.json()["detail"]} == {"user_id", "category", "amount"}


def test_stats(tmp_path, monkeypatch):
    p = tmp_path / "o.csv"
    p.write_text("category,amount\nbooks,10\nbooks,5\ngames,3\ngames,-2\n")
    monkeypatch.setattr(settings, "data_path", str(p))
    rows = client.get("/stats").json()
    assert rows[0] == {"category": "books", "revenue": 15.0, "orders": 2}
