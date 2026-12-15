"""Follow one order through the app, stage by stage, and print what the data looks like.

    uv run python trace_order.py           # readable
    uv run python trace_order.py --json    # what the web page shows

Stages match the page's diagram: comes in -> checked at the edge -> your code -> goes out.
"""

import json
import logging
import sys
from datetime import datetime

from fastapi.testclient import TestClient
from pydantic import ValidationError

from orders.app import ORDERS, app, create_order
from orders.models import OrderIn

VALID = {
    "user_id": "7",
    "category": "books",
    "amount": "12.50",
    "email": "ada@example.com",
    "created": "2026-12-15T09:30:00Z",
}
INVALID = {"user_id": "seven", "category": "pets", "amount": -3}


class Capture(logging.Handler):
    """Keeps the app's log lines so the page can show them."""

    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(f"{record.levelname} {record.name}: {record.getMessage()}")


def show(value: object) -> str:
    return f"datetime({value.isoformat()})" if isinstance(value, datetime) else repr(value)


def trace(body: dict) -> dict:
    ORDERS.clear()
    stages: dict = {"in": {"method": "POST", "path": "/orders", "json": body}}

    # Checked at the edge: the same model FastAPI uses for the request body.
    try:
        order_in = OrderIn.model_validate(body)
        stages["edge"] = {
            "ok": True,
            "type": "OrderIn",
            "fields": [[name, type(value).__name__, show(value)] for name, value in order_in],
        }
    except ValidationError as err:
        order_in = None
        stages["edge"] = {
            "ok": False,
            "type": "ValidationError",
            "errors": [
                {"field": ".".join(map(str, e["loc"])), "problem": e["msg"], "got": e["input"]}
                for e in err.errors()
            ],
        }

    # Your code: the route function is a plain function, so call it directly.
    if order_in is not None:
        order = create_order(order_in)
        stages["code"] = {
            "ran": True,
            "returns": "Order",
            "fields": [[name, type(value).__name__, show(value)] for name, value in order],
        }
    else:
        stages["code"] = {"ran": False}

    # Goes out: now the real HTTP round trip through FastAPI, with the log line it writes.
    ORDERS.clear()
    handler, logger = Capture(), logging.getLogger("orders.app")
    level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        response = TestClient(app).post("/orders", json=body)
    finally:
        logger.removeHandler(handler)
        logger.setLevel(level)
    stages["out"] = {"status": response.status_code, "json": response.json(), "log": handler.lines}

    # The direct calls above must match what the HTTP path really did.
    if order_in is not None:
        assert response.status_code == 201
        assert response.json() == order.model_dump(mode="json")
    else:
        assert response.status_code == 422
    return stages


def main() -> None:
    result = {"valid": trace(VALID), "invalid": trace(INVALID)}
    if "--json" in sys.argv:
        print(json.dumps(result))
        return
    for case, stages in result.items():
        print(f"== {case}")
        for name, stage in stages.items():
            print(f"  {name}: {json.dumps(stage, default=str)}")


if __name__ == "__main__":
    main()
