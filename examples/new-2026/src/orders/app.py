import logging

from fastapi import FastAPI

from orders.config import settings
from orders.models import CategoryRevenue, Order, OrderIn
from orders.stats import revenue_by_category

logging.basicConfig(level=logging.DEBUG if settings.debug else logging.INFO)
log = logging.getLogger(__name__)
app = FastAPI(title="Orders")
ORDERS: list[Order] = []


@app.post("/orders", status_code=201)
def create_order(body: OrderIn) -> Order:
    order = Order(id=len(ORDERS) + 1, **body.model_dump())
    ORDERS.append(order)
    log.info("created order %s", order.id)
    return order


@app.get("/stats")
def stats() -> list[CategoryRevenue]:
    return revenue_by_category(settings.data_path)
