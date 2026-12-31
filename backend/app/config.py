from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=BACKEND_DIR / ".env", extra="ignore", hide_input_in_errors=True)

    # Runs chat, and job analysis unless job_match_provider says otherwise.
    inference_provider: Literal["ollama", "runpod", "anthropic"] = "ollama"
    runpod_endpoint_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]+$")
    runpod_api_key: SecretStr | None = None
    # Includes queueing and cold start, rather than just model execution.
    runpod_timeout_seconds: float = Field(default=300, gt=0, le=300)
    # Match the endpoint's idle timeout: Runpod bills those seconds after a job too.
    runpod_idle_seconds: float = Field(default=30, ge=0, le=3600)
    # Daily spending limits, applied only with Runpod. Days are UTC; 0 minutes pauses the AI.
    daily_gpu_minutes: float = Field(default=60, ge=0, le=1440)
    daily_chats_per_visitor: int = Field(default=30, ge=1)
    daily_job_matches_per_visitor: int = Field(default=5, ge=1)
    # "anthropic" sends only job analysis to Claude; "default" uses inference_provider, as chat does.
    job_match_provider: Literal["default", "anthropic"] = "default"
    anthropic_api_key: SecretStr | None = None
    claude_model: Literal["claude-haiku-5-5", "claude-sonnet-5-6", "claude-opus-5-6"] = "claude-haiku-5-5"
    claude_chat_timeout_seconds: float = Field(default=60, gt=0, le=300)
    # Shared by all visitors for chat and job analysis per UTC day; 0 pauses everything on Claude.
    daily_claude_dollars: float = Field(default=1, ge=0, le=100)
    # Uploads are saved to disk, so these apply with every provider.
    daily_uploads_per_visitor: int = Field(default=10, ge=1)
    daily_uploads_total: int = Field(default=50, ge=0)
    # A document still being read after this long is abandoned, so a hostile file cannot block uploads.
    upload_extract_seconds: float = Field(default=20, gt=0, le=300)
    # The public start script turns off /docs, /redoc and /openapi.json.
    api_docs: bool = True
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "llama3.1:8b"
    ollama_num_gpu: int | None = Field(default=None, ge=0, le=256)
    ollama_timeout_seconds: float = Field(default=120, gt=0, le=300)
    frontend_origin: str = "http://localhost:3000"
    knowledge_path: Path = Path("data/knowledge.md")
    job_storage_path: Path = Path("storage/job_descriptions.sqlite3")
    requests_per_minute: int = Field(default=20, ge=1, le=1000)
    job_match_timeout_seconds: float = Field(default=240, gt=0, le=600)
    # Used by chat too, so switching features does not make Ollama reload the model.
    job_match_context_tokens: int = Field(default=16384, ge=8192, le=32768)
    job_match_output_tokens: int = Field(default=4096, ge=1024, le=8192)

    @model_validator(mode="after")
    def require_runpod_credentials(self):
        if self.inference_provider == "runpod" and (
            not self.runpod_endpoint_id or not self.runpod_api_key
            or not self.runpod_api_key.get_secret_value().strip()
        ):
            raise ValueError("Runpod requires RUNPOD_ENDPOINT_ID and RUNPOD_API_KEY in backend configuration.")
        return self

    @model_validator(mode="after")
    def require_anthropic_credentials(self):
        if self.uses_claude and (
            not self.anthropic_api_key or not self.anthropic_api_key.get_secret_value().strip()
        ):
            raise ValueError("Using Claude requires ANTHROPIC_API_KEY in backend configuration.")
        return self

    def provider_for(self, kind: str) -> str:
        if kind == "job_match" and self.job_match_provider == "anthropic":
            return "anthropic"
        return self.inference_provider

    @property
    def uses_claude(self) -> bool:
        return "anthropic" in (self.inference_provider, self.job_match_provider)

    @property
    def chat_model(self) -> str:
        return self.claude_model if self.inference_provider == "anthropic" else self.ollama_model

    @property
    def chat_timeout_seconds(self) -> float:
        return {"ollama": self.ollama_timeout_seconds, "runpod": self.runpod_timeout_seconds,
                "anthropic": self.claude_chat_timeout_seconds}[self.inference_provider]

    @property
    def resolved_knowledge_path(self) -> Path:
        if self.knowledge_path.is_absolute():
            return self.knowledge_path
        return BACKEND_DIR / self.knowledge_path

    @property
    def resolved_job_storage_path(self) -> Path:
        if self.job_storage_path.is_absolute():
            return self.job_storage_path
        return BACKEND_DIR / self.job_storage_path
