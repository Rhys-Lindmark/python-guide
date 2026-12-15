import os

DATA_PATH = os.environ.get("ORDERS_DATA_PATH", "orders.csv")
MAX_AMOUNT = float(os.environ.get("ORDERS_MAX_AMOUNT", "10000"))
DEBUG = os.environ.get("ORDERS_DEBUG", "false").lower() in ("1", "true", "yes")
