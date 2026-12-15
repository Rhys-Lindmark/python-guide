import logging

from flask import Flask, jsonify, request

from orders import config
from orders.stats import revenue_by_category
from orders.validation import ValidationError, validate_order

logging.basicConfig(level=logging.DEBUG if config.DEBUG else logging.INFO)
log = logging.getLogger(__name__)
app = Flask(__name__)
ORDERS = []


@app.route("/orders", methods=["POST"])
def create_order():
    try:
        order = validate_order(request.get_json(silent=True))
    except ValidationError as e:
        return jsonify({"errors": e.errors}), 422
    order["id"] = len(ORDERS) + 1
    ORDERS.append(order)
    log.info("created order %s", order["id"])
    body = dict(order, created=order["created"].isoformat())
    return jsonify(body), 201


@app.route("/stats", methods=["GET"])
def stats():
    return jsonify(revenue_by_category(config.DATA_PATH))
