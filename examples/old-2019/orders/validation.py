from datetime import datetime

from orders import config

CATEGORIES = {"books", "games", "music", "tools"}


class ValidationError(Exception):
    def __init__(self, errors):
        super().__init__("invalid order")
        self.errors = errors


def validate_order(data):
    """Check a JSON body by hand and return a cleaned dict."""
    errors = {}
    if not isinstance(data, dict):
        raise ValidationError({"__root__": "expected an object"})

    try:
        user_id = int(data.get("user_id"))
        if user_id <= 0:
            errors["user_id"] = "must be positive"
    except (TypeError, ValueError):
        errors["user_id"] = "must be an integer"
        user_id = None

    category = data.get("category")
    if category not in CATEGORIES:
        errors["category"] = "must be one of %s" % sorted(CATEGORIES)

    try:
        amount = float(data.get("amount"))
        if not 0 < amount <= config.MAX_AMOUNT:
            errors["amount"] = "must be between 0 and %s" % config.MAX_AMOUNT
    except (TypeError, ValueError):
        errors["amount"] = "must be a number"
        amount = None

    email = data.get("email")
    if email is not None and (not isinstance(email, str) or "@" not in email):
        errors["email"] = "must be an email address"

    created = data.get("created")
    if created is None:
        created = datetime.utcnow()
    else:
        try:
            created = datetime.fromisoformat(created)
        except (TypeError, ValueError):
            errors["created"] = "must be an ISO 8601 datetime"

    if errors:
        raise ValidationError(errors)
    return {"user_id": user_id, "category": category, "amount": amount,
            "email": email, "created": created}
