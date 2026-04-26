from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ProviderName = Literal["openai", "anthropic", "openrouter", "lmstudio"]
AgentRole = Literal["supervisor", "tool_worker", "memory_agent", "validator"]
ValidatorMode = Literal["rules", "llm", "hybrid"]
MCPTransport = Literal["stdio", "http"]


class ProviderConfig(BaseModel):
    name: ProviderName
    base_url: str | None = None
    api_key_env: str
    default_model: str


class AgentRoleConfig(BaseModel):
    role: AgentRole
    provider: ProviderName
    model: str


class MCPServerConfig(BaseModel):
    name: str
    transport: MCPTransport
    # stdio fields
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] | None = None
    # http / streamable-http fields
    url: str | None = None
    # per-server retry override (None = use global retry config)
    retry: "RetryConfig | None" = None


class RetryConfig(BaseModel):
    max_attempts: int = 3
    initial_backoff_seconds: float = 0.5
    max_backoff_seconds: float = 8.0
    backoff_multiplier: float = 2.0


class ConcurrencyConfig(BaseModel):
    per_session_max_inflight: int = 4
    per_tool_max_inflight: int = 8
    queue_visibility_timeout_seconds: int = 60
    worker_consumer_block_ms: int = 5000
    worker_batch_size: int = 4
    dead_letter_after_attempts: int = 5


class GraphConfig(BaseModel):
    max_steps: int = 20


class MemoryConfig(BaseModel):
    embedding_model: str = "text-embedding-3-small"
    embedding_dim: int = 1536
    hnsw_m: int = 16
    hnsw_ef_construction: int = 64
    hot_cache_ttl_seconds: int = 600


class StreamConfig(BaseModel):
    keepalive_seconds: int = 15


class IdempotencyConfig(BaseModel):
    reuse_window_hours: int = 24


class RateLimitConfig(BaseModel):
    requests_per_minute: int = 120
    burst: int = 30


class Settings(BaseSettings):
    """Single settings object. Loaded once. No URL hardcoded outside this module."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_nested_delimiter="__",
        extra="ignore",
        case_sensitive=False,
    )

    env: Literal["dev", "test", "prod"] = "dev"
    log_level: str = "INFO"
    service_name: str = "agentflow"

    api_host: str = "0.0.0.0"
    api_port: int = 8000

    database_url: str = (
        "postgresql+psycopg://agentflow:agentflow@postgres:5432/agentflow"
    )
    database_dsn_sync: str = "postgresql://agentflow:agentflow@postgres:5432/agentflow"
    redis_url: str = "redis://redis:6379/0"

    queue_stream: str = "queue:tasks"
    queue_dlq_stream: str = "queue:tasks:dlq"
    queue_consumer_group: str = "agentflow-workers"
    queue_consumer_name_prefix: str = "worker"

    validator_mode: ValidatorMode = "rules"

    providers: list[ProviderConfig] = Field(
        default_factory=lambda: [
            ProviderConfig(
                name="openai", api_key_env="OPENAI_API_KEY", default_model=""
            ),
            ProviderConfig(
                name="anthropic",
                api_key_env="ANTHROPIC_API_KEY",
                default_model="",
            ),
            ProviderConfig(
                name="openrouter",
                base_url="https://openrouter.ai/api/v1",
                api_key_env="OPENROUTER_API_KEY",
                default_model="openrouter/auto",
            ),
            ProviderConfig(
                name="lmstudio",
                base_url="https://lmstudio.kshitij.space",
                api_key_env="",
                default_model="",
            ),
        ]
    )

    agent_roles: list[AgentRoleConfig] = Field(
        default_factory=lambda: [
            AgentRoleConfig(role="supervisor", provider="openai", model="gpt-4o-mini"),
            AgentRoleConfig(role="tool_worker", provider="openai", model="gpt-4o-mini"),
            AgentRoleConfig(
                role="memory_agent", provider="openai", model="gpt-4o-mini"
            ),
            AgentRoleConfig(role="validator", provider="openai", model="gpt-4o-mini"),
        ]
    )

    retry: RetryConfig = Field(default_factory=RetryConfig)
    concurrency: ConcurrencyConfig = Field(default_factory=ConcurrencyConfig)
    graph: GraphConfig = Field(default_factory=GraphConfig)
    memory: MemoryConfig = Field(default_factory=MemoryConfig)
    stream: StreamConfig = Field(default_factory=StreamConfig)
    idempotency: IdempotencyConfig = Field(default_factory=IdempotencyConfig)
    rate_limit: RateLimitConfig = Field(default_factory=RateLimitConfig)

    mcp_servers: list[MCPServerConfig] = Field(default_factory=list)
    # {agent_role: [tool_name, ...]}  — empty dict = no allowlist restrictions
    mcp_allowlists: dict[str, list[str]] = Field(default_factory=dict)

    otel_exporter_otlp_endpoint: str | None = None
    otel_traces_sampler_arg: float = 1.0

    def provider(self, name: ProviderName) -> ProviderConfig:
        for p in self.providers:
            if p.name == name:
                return p
        raise KeyError(f"provider not configured: {name}")

    def agent(self, role: AgentRole) -> AgentRoleConfig:
        for a in self.agent_roles:
            if a.role == role:
                return a
        raise KeyError(f"agent role not configured: {role}")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
