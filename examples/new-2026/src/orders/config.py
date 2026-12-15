from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ORDERS_")

    data_path: str = "orders.parquet"
    max_amount: float = 10_000
    debug: bool = False


settings = Settings()
