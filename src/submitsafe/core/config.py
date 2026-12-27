"""Cross-platform configuration management for SubmitSafe.

Stores user settings (provider, API key, student profile defaults) in the OS
standard config directory via `platformdirs` with restricted 0600 permissions on
Unix, and supports environment-variable overrides for automation/CI.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Literal

from platformdirs import user_config_dir, user_data_dir
from pydantic import BaseModel, Field

APP_NAME = "submitsafe"

PROVIDER_DEFAULT_MODELS: dict[str, str] = {
    "gemini": "gemini/gemini-3.5-flash-lite",
    "groq": "groq/llama-3.3-70b-versatile",
    "ollama": "ollama/llama3.1",
}


class AppConfig(BaseModel):
    llm_provider: Literal["gemini", "groq", "ollama"] = "gemini"
    llm_model: str = "gemini/gemini-3.5-flash-lite"
    gemini_api_key: str = ""
    groq_api_key: str = ""
    ollama_api_base: str = "http://localhost:11434"
    student_name: str = ""
    student_id: str = ""
    default_course: str = ""
    max_repair_retries: int = Field(default=2, ge=0, le=5)
    docker_timeout_sec: int = Field(default=30, ge=5, le=300)
    docker_memory_limit: str = "512m"
    docker_image: str = "python:3.11-slim"
    cpp_docker_image: str = "gcc:13"

    def active_api_key(self) -> str:
        if self.llm_provider == "gemini":
            return self.gemini_api_key
        if self.llm_provider == "groq":
            return self.groq_api_key
        return ""

    def is_llm_configured(self) -> bool:
        if self.llm_provider == "ollama":
            return bool(self.ollama_api_base)
        return bool(self.active_api_key().strip())


class ConfigManager:
    """Reads and writes AppConfig cleanly across Linux, macOS, and Windows."""

    def __init__(self, config_dir: Path | None = None, data_dir: Path | None = None) -> None:
        self.config_dir = config_dir or Path(user_config_dir(APP_NAME))
        self.data_dir = data_dir or Path(user_data_dir(APP_NAME))
        self.config_file = self.config_dir / "config.json"
        self.db_file = self.data_dir / "memory.db"

    def exists(self) -> bool:
        return self.config_file.is_file()

    def load(self) -> AppConfig:
        data: dict = {}
        if self.config_file.is_file():
            try:
                data = json.loads(self.config_file.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                data = {}

        # Environment variable overrides (useful for CI/evals/power users)
        env_map = {
            "SUBMITSAFE_LLM_PROVIDER": "llm_provider",
            "SUBMITSAFE_LLM_MODEL": "llm_model",
            "GEMINI_API_KEY": "gemini_api_key",
            "GROQ_API_KEY": "groq_api_key",
            "OLLAMA_API_BASE": "ollama_api_base",
            "SUBMITSAFE_STUDENT_NAME": "student_name",
            "SUBMITSAFE_STUDENT_ID": "student_id",
        }
        for env_key, field_name in env_map.items():
            val = os.environ.get(env_key)
            if val:
                data[field_name] = val

        return AppConfig.model_validate(data)

    def save(self, config: AppConfig) -> Path:
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.config_file.write_text(
            config.model_dump_json(indent=2),
            encoding="utf-8",
        )
        # Restrict permissions on Unix so API keys are readable only by owner
        if os.name != "nt":
            try:
                os.chmod(self.config_file, stat.S_IRUSR | stat.S_IWUSR)
            except OSError:
                pass
        return self.config_file

    def ensure_data_dir(self) -> Path:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        return self.data_dir
