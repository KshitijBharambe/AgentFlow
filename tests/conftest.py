from __future__ import annotations

import os

os.environ.setdefault("ENV", "test")
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://agentflow:agentflow@127.0.0.1:5433/agentflow")
os.environ.setdefault("DATABASE_DSN_SYNC", "postgresql://agentflow:agentflow@127.0.0.1:5433/agentflow")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6380/0")
