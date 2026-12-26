"""写评分结果。题目负责计算公式，评价无效与提交失败使用不同状态。"""

import json
import math
from collections.abc import Mapping
from numbers import Real
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Literal


class EvaluationInvalid(RuntimeError):
    """评分器、真值或截断数据出错，需要重评。"""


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
    """写题分、原始指标和分项，调用方应为每次评测使用专用日志目录。

    提交失败传 status="failed" 和 reason，题分默认为 0。使用
    bounds=(None, None) 可保留有符号原值。旧版记录可设置 empty_on_failure=True，
    留空失败分并写空 JSON 对象供 Harbor 读取。状态记录在 metrics.json。
    评测侧故障传 status="invalid" 和 reason，记录后会抛出 EvaluationInvalid。
    无效的结果数值或诊断内容也会走相同的评测无效路径。
    """
    try:
        if status not in {"ok", "failed", "invalid"}:
            raise ValueError(f"未知评分状态：{status!r}")
        if status == "ok":
            if reason is not None:
                raise ValueError("有效评分不能带失败原因")
            if isinstance(score, bool) or not isinstance(score, Real) or not math.isfinite(score):
                raise ValueError(f"题分必须为有限实数：{score!r}")

            lower, upper = bounds
            if lower is not None and not math.isfinite(lower):
                raise ValueError("题分下界必须有限")
            if upper is not None and not math.isfinite(upper):
                raise ValueError("题分上界必须有限")
            if (lower is not None and score < lower) or (upper is not None and score > upper):
                raise ValueError(f"题分 {score!r} 超出范围 {bounds!r}")
            output_score = float(score)
        else:
            if score is not None:
                raise ValueError("失败或无效结果不能手工设置题分")
            if not isinstance(reason, str) or not reason.strip():
                raise ValueError("失败或无效结果必须注明原因")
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
        # 兼容旧记录的空分格式。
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
