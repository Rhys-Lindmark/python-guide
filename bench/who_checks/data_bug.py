from orders.models import OrderIn

raw = '{"user_id": 7, "category": "pets", "amount": 12.5}'  # arrives over HTTP
order = OrderIn.model_validate_json(raw)
