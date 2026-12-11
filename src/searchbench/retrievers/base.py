from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Hit:
    id: str
    doc_id: str
    score: float | None = None


@dataclass
class Result:
    hits: list[Hit]
    latency_ms: float
    request_units: float = 0.0
    semantic_calls: int = 0
    extra: dict = field(default_factory=dict)
