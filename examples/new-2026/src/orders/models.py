from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, EmailStr, Field

from orders.config import settings

Category = Literal["books", "games", "music", "tools"]


class OrderIn(BaseModel):
    user_id: Annotated[int, Field(gt=0)]
    category: Category
    amount: Annotated[float, Field(gt=0, le=settings.max_amount)]
    email: EmailStr | None = None
    created: datetime = Field(default_factory=lambda: datetime.now(UTC))


class Order(OrderIn):
    id: int


class CategoryRevenue(BaseModel):
    category: str
    revenue: float
    orders: int
