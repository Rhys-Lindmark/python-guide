from trace_order import INVALID, VALID, trace


def test_valid_order_flows_through_every_stage():
    stages = trace(VALID)
    fields = {name: (kind, value) for name, kind, value in stages["edge"]["fields"]}
    assert fields["user_id"] == ("int", "7")  # the string "7" became an int at the edge
    assert stages["code"]["ran"] and stages["out"]["status"] == 201
    assert stages["out"]["json"]["id"] == 1
    assert stages["out"]["log"] == ["INFO orders.app: created order 1"]


def test_invalid_order_stops_at_the_edge():
    stages = trace(INVALID)
    assert {e["field"] for e in stages["edge"]["errors"]} == {"user_id", "category", "amount"}
    assert not stages["code"]["ran"]
    assert stages["out"]["status"] == 422 and stages["out"]["log"] == []
