from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    APP_NAME: str = "Decision Service"
    DEBUG: bool = False

    BLACKLIST_ENABLED: bool = True

    NATS_URL: str = "nats://nats:4222"
    # subjects must match Infra/nats/streams/{ML_RESULTS,DECISIONS}.json
    NATS_INPUT_SUBJECT: str = "aion.ml.results"
    NATS_OUTPUT_SUBJECT: str = "aion.decisions"
    NATS_DURABLE: str = "decision"  # shared by all replicas, so they split the messages
    NATS_ENABLED: bool = True
    DEBOUNCE_SECONDS: int = 60

    LLM_URL: str = "localhost"
    LLM_API_KEY: str = "my-api-key"
    LLM_MODEL: str = "my-model"
    LLM_PROMPT_PATH: str = "llm/prompt.txt"
    LLM_SYSTEM_PATH: str = "llm/system.txt"
    LLM_DISCLAIMER_PATH: str = "llm/disclaimer.txt"
    LLM_TEMPERATURE: float = 0.3
    LLM_TOP_K: int = 10
    LLM_TOP_P: float = 0.9
    LLM_NUM_PREDICT: int = 1024
    LLM_REPEAT_PENALTY: float = 1.3
    LLM_TIMEOUT: int = 60
    DB_PATH: str = "/app/data/decision.db"

    @property
    def DATABASE_URL(self) -> str:
        return f"sqlite:///{self.DB_PATH}"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
