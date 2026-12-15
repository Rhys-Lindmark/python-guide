from orders.models import OrderIn


def has_email(order: OrderIn) -> bool:
    if order.email == None:
        return False
    return True
