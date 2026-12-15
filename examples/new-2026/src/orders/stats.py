import duckdb

from orders.models import CategoryRevenue


def revenue_by_category(path: str) -> list[CategoryRevenue]:
    reader = "read_csv_auto" if path.endswith(".csv") else "read_parquet"
    rows = duckdb.execute(
        f"""
        SELECT category, sum(amount) AS revenue, count(*) AS orders
        FROM {reader}($path) WHERE amount > 0
        GROUP BY category ORDER BY revenue DESC
        """,
        {"path": path},
    ).fetchall()
    return [CategoryRevenue(category=c, revenue=r, orders=n) for c, r, n in rows]
