import pandas as pd


def revenue_by_category(path):
    df = pd.read_csv(path)
    df = df[df["amount"] > 0]
    out = df.groupby("category")["amount"].agg(["sum", "count"]).reset_index()
    out = out.sort_values("sum", ascending=False)
    return out.rename(columns={"sum": "revenue", "count": "orders"}).to_dict("records")
