"""Core configuration and logging for Baymax."""
import logging
import os
import sys
import time
from pathlib import Path
from logging.handlers import RotatingFileHandler
from pydantic_settings import BaseSettings, SettingsConfigDict


BASE_DIR = Path("C:/Baymax").resolve()
DATA_DIR = BASE_DIR / "data"
LOGS_DIR = BASE_DIR / "logs"

DATA_DIR.mkdir(parents=True, exist_ok=True)
LOGS_DIR.mkdir(parents=True, exist_ok=True)

START_TIME = time.time()


class Settings(BaseSettings):
    app_name: str = "Baymax"
    environment: str = "development"
    host: str = "127.0.0.1"
    port: int = 8420
    database_url: str = f"sqlite:///{(DATA_DIR / 'baymax.db').as_posix()}"
    ollama_base_url: str = "http://127.0.0.1:11434"
    default_model: str = "gpt-5.4-mini"
    ollama_timeout_seconds: float = 120.0
    max_concurrent_inferences: int = 1
    cpu_budget_percent: int = 75
    memory_budget_mb: int = 4096
    timezone: str = "America/Detroit"
    log_level: str = "INFO"

    model_config = SettingsConfigDict(
        env_prefix="BAYMAX_",
        env_file=str(BASE_DIR / ".env"),
        extra="ignore",
    )


settings = Settings()


def setup_logging() -> logging.Logger:
    logger = logging.getLogger("baymax")
    if logger.handlers:
        return logger

    logger.setLevel(getattr(logging, settings.log_level.upper(), logging.INFO))
    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    file_handler = RotatingFileHandler(
        LOGS_DIR / "baymax.log",
        maxBytes=5 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    return logger


logger = setup_logging()
