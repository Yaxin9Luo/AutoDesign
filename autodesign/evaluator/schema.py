"""Shared schema objects for independent artifact evaluation.

The evaluator report shape is intentionally artifact-neutral. Poster, deck,
landing, and video rubrics can add their own payloads later without changing the
common adapter/metric contract.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal


ArtifactType = Literal["poster", "deck", "landing", "video"]
FindingSeverity = Literal["P0", "P1", "P2"]


@dataclass
class ArtifactSnapshot:
    artifact_path: str
    artifact_kind: str
    resolved_files: dict[str, str] = field(default_factory=dict)
    text: str = ""
    html: str | None = None
    preview_image: str | None = None
    dom_layers: list[dict[str, Any]] = field(default_factory=list)
    width: int | None = None
    height: int | None = None
    page_count: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class MetricBundle:
    name: str
    metrics: dict[str, Any] = field(default_factory=dict)
    status: str = "ok"  # ok | warning | degraded | skipped | error
    findings_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class EvaluationFinding:
    id: str
    severity: FindingSeverity
    message: str
    metric: str | None = None
    category: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
