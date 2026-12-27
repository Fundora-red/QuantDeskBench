"""Record task scores and distinguish submission failures from invalid evaluations. Each task computes its own score."""

import json
import math
from collections.abc import Mapping
from numbers import Real
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Literal


class EvaluationInvalid(RuntimeError):
    """A grader, ground truth, or data truncation error requires reevaluation."""


def write_reward(
    score: Real | None = None,
    *,
    status: Literal["ok", "failed", "invalid"] = "ok",
    reason: str | None = None,
    metrics: Mapping[str, Any] | None = None,
    components: Mapping[str, Any] | None = None,
    bounds: tuple[float | None, float | None] = (0.0, None),
    empty_on_failure: bool = False,
    log_dir: str | Path = "/logs/verifier",
) -> None:
    """Write the score, raw metrics, and components. Callers must pass a separate log_dir for each run; this function does not allocate one automatically.

    For a submission failure, pass status="failed" and a reason. The score
    defaults to 0. Use bounds=(None, None) for signed scores. For legacy runs,
    empty_on_failure=True leaves the score blank and writes an empty JSON
    object for Harbor. The status is recorded in metrics.json.
    For evaluation errors, pass status="invalid" and a reason. The function
    logs the error and raises EvaluationInvalid. Invalid scores or diagnostics
    trigger the same behavior.
    """
    try:
        if status not in {"ok", "failed", "invalid"}:
            raise ValueError(f"Unknown score status: {status!r}")
        if status == "ok":
            if reason is not None:
                raise ValueError("A valid score cannot include a failure reason")
            if isinstance(score, bool) or not isinstance(score, Real) or not math.isfinite(score):
                raise ValueError(f"The score must be a finite real number: {score!r}")

            lower, upper = bounds
            if lower is not None and not math.isfinite(lower):
                raise ValueError("The lower score bound must be finite")
            if upper is not None and not math.isfinite(upper):
                raise ValueError("The upper score bound must be finite")
            if (lower is not None and score < lower) or (upper is not None and score > upper):
                raise ValueError(f"Score {score!r} is outside the bounds {bounds!r}")
            output_score = float(score)
        else:
            if score is not None:
                raise ValueError("Failed or invalid results cannot specify a score")
            if not isinstance(reason, str) or not reason.strip():
                raise ValueError("Failed or invalid results require a reason")
            output_score = 0.0 if status == "failed" and not empty_on_failure else None

        result = {
            "status": status,
            "score": output_score,
            "reward": output_score,
            "reason": reason,
            "metrics": {} if metrics is None else dict(metrics),
            "components": {} if components is None else dict(components),
        }
        result_text = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    except (TypeError, ValueError, OverflowError, RecursionError) as error:
        status = "invalid"
        reason = str(error)
        output_score = None
        result_text = json.dumps(
            {"status": status, "score": None, "reward": None, "reason": reason, "metrics": {}, "components": {}},
            ensure_ascii=False,
            indent=2,
        ) + "\n"

    log_dir = Path(log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    harbor_reward = log_dir / "reward.json"
    has_empty_submission_score = status == "failed" and output_score is None
    if not has_empty_submission_score:
        harbor_reward.unlink(missing_ok=True)
    if output_score is None:
        (log_dir / "reward.txt").unlink(missing_ok=True)
    else:
        _write_text(log_dir / "reward.txt", f"{output_score}\n")
    _write_text(log_dir / "metrics.json", result_text)
    if has_empty_submission_score:
        # Preserve the legacy empty score format.
        _write_text(harbor_reward, "{}\n")
    if status == "invalid":
        raise EvaluationInvalid(reason)


def _write_text(path: Path, content: str) -> None:
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            file.write(content)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
