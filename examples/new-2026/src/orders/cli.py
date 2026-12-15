import typer

from orders.stats import revenue_by_category

app = typer.Typer(help="Orders tools")


@app.command()
def stats(path: str, top: int = 5) -> None:
    """Revenue by category."""
    for row in revenue_by_category(path)[:top]:
        print(row.model_dump_json())
