"""Evidence shared by the poster benchmark runner and its publication reports."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from autodesign.util.io import sha256_file

BENCHMARK_REVISION = "posterbench-images-detectors-v2"
JUDGE_IMAGE_NAME = "judge_input.jpg"
REQUIRED_DETECTORS = {"ocr": "ok", "cv": "ok", "layout": "ok"}

# Keep the judging protocol independent from the app's generation defaults.
# Google now routes the former Flash ID to 3.6. An old requested ID alone
# cannot tell us which model scored a historical poster.
LEGACY_JUDGE_REVISION = "posterbench-judge-legacy"
LEGACY_BENCHMARK_JUDGE_MODEL = "gemini-3.5-flash"
JUDGE_REVISION = "posterbench-judge-v2"
DEFAULT_BENCHMARK_JUDGE_MODEL = "gemini-3.6-flash"
VLM_DIMS = [
    "paper_coverage",
    "source_faithfulness",
    "visual_evidence_use",
    "layout_readability",
    "professional_aesthetics",
]


def judge_metadata(model: str, response: Any = None) -> dict[str, Any]:
    """Bind a response to provider metadata, never to the judge's generated text."""
    resolved = getattr(response, "resolved_model", None)
    return {
        "judge_revision": JUDGE_REVISION,
        "judge_model": model,
        "judge_resolved_model": (resolved.strip() or None) if isinstance(resolved, str) else None,
    }


def verified_judge(report: dict[str, Any], model: str, *, dimensions: bool = False) -> bool:
    """Only a single pinned, observed model can supply comparable scores."""
    if not model or not isinstance(model, str) or model.endswith("-latest"):
        return False
    if model.removeprefix("models/").removeprefix("google/") in {
        LEGACY_BENCHMARK_JUDGE_MODEL, "gemini-3.7-flash", "gemini-2.5-pro",
    }:
        return False
    return (
        report.get("judge_revision") == JUDGE_REVISION
        and report.get("judge_model") == model
        and report.get("judge_resolved_model") == model
        and (not dimensions or report.get("judge_dimension_models") == dict.fromkeys(VLM_DIMS, model))
    )


def detector_status(report: dict[str, Any]) -> dict[str, str]:
    """Read actual per-poster coverage, independently of preflight and cached flags."""
    if "dimensions" in report:
        layout = next((
            dim for dim in report.get("dimensions") or []
            if isinstance(dim, dict) and dim.get("id") == "basic_layout_integrity"
        ), {})
    else:
        layout = (report.get("dimension_components") or {}).get("basic_layout_integrity")
    layout = layout if isinstance(layout, dict) else {}
    metrics = layout.get("metrics")
    metrics = metrics if isinstance(metrics, dict) else {}
    coverage = metrics.get("detector_coverage")
    coverage = coverage if isinstance(coverage, dict) else {}
    if not coverage:
        status = "missing"
    elif coverage.get("blind") is True:
        status = "blind"
    elif (
        metrics.get("available") is not True
        or coverage.get("blind") is not False
        or coverage.get("reduced_confidence_reasons") != []
        or metrics.get("status") not in {"ok", "warning"}
        or layout.get("status") not in {"ok", "warning"}
    ):
        status = "degraded"
    else:
        status = "ok"
    return {
        "ocr": str(coverage.get("ocr_status") or "missing"),
        "cv": str(coverage.get("cv_status") or "missing"),
        "layout": status,
    }


def verified_judge_image(report: dict[str, Any], candidate_dir: Path) -> Path | None:
    """Only the bytes bound to the individual judgment can enter the batch."""
    image = candidate_dir / JUDGE_IMAGE_NAME
    if (
        report.get("benchmark_revision") == BENCHMARK_REVISION
        and report.get("judge_input_path") == JUDGE_IMAGE_NAME
        and image.is_file()
        and report.get("judge_input_sha256") == sha256_file(image)
    ):
        return image
    return None
