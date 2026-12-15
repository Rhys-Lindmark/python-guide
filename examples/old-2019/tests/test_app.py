from orders.app import app


def test_create_and_reject():
    c = app.test_client()
    ok = c.post("/orders", json={"user_id": "7", "category": "books", "amount": 12.5})
    assert ok.status_code == 201 and ok.get_json()["user_id"] == 7
    bad = c.post("/orders", json={"user_id": "x", "category": "pets", "amount": -1})
    assert bad.status_code == 422
    assert set(bad.get_json()["errors"]) == {"user_id", "category", "amount"}


def test_stats(tmp_path, monkeypatch):
    p = tmp_path / "o.csv"
    p.write_text("category,amount\nbooks,10\nbooks,5\ngames,3\ngames,-2\n")
    monkeypatch.setattr("orders.config.DATA_PATH", str(p))
    rows = app.test_client().get("/stats").get_json()
    assert rows[0] == {"category": "books", "revenue": 15.0, "orders": 2}
