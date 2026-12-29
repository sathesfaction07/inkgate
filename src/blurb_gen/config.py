from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="BG_",
        env_file=".env",
        extra="ignore",
    )

    templates_path: Path = Path("data/templates.yaml")
    guidelines_path: Path = Path("data/guidelines.yaml")

    provider: Literal["rules", "bedrock", "vertex"] = "rules"
    quality_threshold: float = Field(default=75.0, ge=0, le=100)
    confidence_threshold: float = Field(default=60.0, ge=0, le=100)

    aws_region: str = "us-east-1"
    bedrock_model: str = "us.anthropic.claude-haiku-4-5-20251001-v1:0"

    gcp_project: str = ""
    gcp_location: str = "us-central1"
    gemini_model: str = "gemini-3.1-flash-lite"

    output_format: Literal["csv", "json", "excel"] = "csv"
    log_level: str = "INFO"

