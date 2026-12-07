import os
import sys
from pathlib import Path
from dotenv import load_dotenv
from pydantic_settings import BaseSettings, SettingsConfigDict

# Absolute path to the repository root where .env is stored
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
ENV_PATH = PROJECT_ROOT / ".env"

# Load explicitly without overriding platform/environment-injected variables
loaded = load_dotenv(dotenv_path=ENV_PATH, override=False)

class Settings(BaseSettings):
    github_token: str | None = None
    
    model_config = SettingsConfigDict(
        env_file=str(ENV_PATH),
        env_file_encoding='utf-8',
        extra='ignore'
    )

# Instantiate globally
settings = Settings()
