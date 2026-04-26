from __future__ import annotations

from app.config import Settings, get_settings
from app.observability.logging import configure_logging
from app.observability.tracing import configure_tracing


def bootstrap_observability(settings: Settings | None = None) -> None:
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.service_name)
    configure_tracing(
        settings.service_name,
        settings.otel_exporter_otlp_endpoint,
        settings.otel_traces_sampler_arg,
    )
