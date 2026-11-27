"""在给定仿真预算内联合拟合 DC 曲线。"""

from dataclasses import dataclass
from math import isfinite
from numbers import Integral, Real
from pathlib import Path
from time import perf_counter
from typing import Mapping, Sequence

import numpy as np
import pandas as pd
from scipy.optimize import least_squares

from .simulation import DCSweep, ModelConfig, SimulationError, simulate, validate_parameters


_KEY = ["curve_id", "point_index"]
_VALUES = ["vgs_v", "vds_v", "id_a"]


@dataclass(frozen=True)
class FitError:
    nrmse: float
    rmse_a: float
    per_curve_nrmse: dict[str, float]


@dataclass(frozen=True)
class OptimizationResult:
    initial_parameters: dict[str, float]
    fixed_parameters: dict[str, float]
    final_parameters: dict[str, float] | None
    initial_error: FitError | None
    final_error: FitError | None
    simulation_calls: int
    max_simulations: int
    elapsed_s: float
    converged: bool
    termination_reason: str
    message: str
    solver_method: str
    solver_status: int | None
    history: pd.DataFrame
    comparison: pd.DataFrame | None
    simulation_metadata: dict | None


@dataclass(frozen=True)
class _Evaluation:
    parameters: dict[str, float]
    current: np.ndarray
    residual: np.ndarray
    error: FitError
    metadata: dict


class _BudgetExhausted(Exception):
    pass


class _EvaluationFailed(Exception):
    pass


def _positive(value: float, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, Real) or not isfinite(value) or value <= 0:
        raise ValueError(f"{label}须为正的有限数值。")
    return float(value)


def _bounds(
    initial: dict[str, float], bounds: Mapping[str, tuple[float, float]]
) -> tuple[np.ndarray, np.ndarray]:
    if not isinstance(bounds, Mapping):
        raise ValueError("参数边界须为名称到上下限的映射。")
    lower, upper = {}, {}
    for name, interval in bounds.items():
        try:
            lower[name], upper[name] = interval
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{name} 须指定两个边界值。") from exc
    lower, upper = validate_parameters(lower), validate_parameters(upper)
    if lower.keys() != initial.keys() or upper.keys() != initial.keys():
        raise ValueError("每个目标参数须有对应的上下限。")
    for name, value in initial.items():
        if lower[name] >= upper[name] or not lower[name] <= value <= upper[name]:
            raise ValueError(f"{name.upper()} 须满足下限小于上限，且初值位于边界内。")
    return (np.array([lower[name] for name in initial]),
            np.array([upper[name] for name in initial]))


def _expected_points(sweeps: Sequence[DCSweep]) -> pd.DataFrame:
    frames = []
    for sweep in sweeps:
        grid = sweep.grid()
        frames.append(pd.DataFrame({
            "curve_id": sweep.curve_id,
            "point_index": np.arange(len(grid)),
            "vgs_v": grid if sweep.sweep_kind == "transfer" else sweep.fixed_v,
            "vds_v": grid if sweep.sweep_kind == "output" else sweep.fixed_v,
        }))
    if not frames or len({sweep.curve_id for sweep in sweeps}) != len(frames):
        raise ValueError("至少需要一条拟合曲线，且曲线 ID 不能重复。")
    return pd.concat(frames, ignore_index=True).set_index(_KEY)


def _aligned_values(table: pd.DataFrame, points: pd.DataFrame, label: str) -> np.ndarray:
    if (not isinstance(table, pd.DataFrame) or not table.columns.is_unique
            or not set(_KEY + _VALUES).issubset(table.columns)):
        raise ValueError(f"{label}曲线表缺少必要列或存在重名列。")
    indexed = table.set_index(_KEY)
    if (not indexed.index.is_unique or len(indexed) != len(points)
            or not points.index.isin(indexed.index).all()):
        raise ValueError(f"{label}曲线的点键缺失、重复或多出。")
    try:
        values = indexed.reindex(points.index)[_VALUES].to_numpy(dtype=float)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"{label}曲线包含不可转换的电压或电流。") from exc
    if not np.isfinite(values).all():
        raise ValueError(f"{label}曲线包含非有限值。")
    if not np.allclose(values[:, :2], points.to_numpy(), rtol=1e-12, atol=1e-10):
        raise ValueError(f"{label}曲线的偏置网格与扫描定义不一致。")
    return values


def optimize(
    model: ModelConfig,
    sweeps: Sequence[DCSweep],
    reference: pd.DataFrame,
    initial_parameters: Mapping[str, float],
    bounds: Mapping[str, tuple[float, float]],
    *,
    max_simulations: int,
    fixed_parameters: Mapping[str, float] | None = None,
    current_floor_a: float = 1e-12,
    fit_tolerance: float = 1e-6,
    executable: str | Path = "ngspice_con",
    timeout_s: float = 60.0,
) -> OptimizationResult:
    """初值映射的键决定目标参数。每次 simulate 调用尝试占用一个预算单位。"""
    started = perf_counter()
    if isinstance(max_simulations, bool) or not isinstance(max_simulations, Integral) or max_simulations < 1:
        raise ValueError("仿真预算须为正整数。")
    current_floor_a = _positive(current_floor_a, "电流下限")
    fit_tolerance = _positive(fit_tolerance, "拟合阈值")
    timeout_s = _positive(timeout_s, "单次仿真超时")
    initial_values = validate_parameters(initial_parameters)
    fixed = {name.upper(): value for name, value in validate_parameters(fixed_parameters).items()}
    targets = tuple(name.upper() for name in initial_values)
    if not targets or set(targets).intersection(fixed):
        raise ValueError("至少需要一个目标参数，且目标与固定参数须互不重叠。")
    lower, upper = _bounds(initial_values, bounds)
    x0 = np.array(list(initial_values.values()))
    sweeps = tuple(sweeps)
    points = _expected_points(sweeps)
    reference_values = _aligned_values(reference, points, "参考")
    reference_current = reference_values[:, 2]

    ids = points.index.get_level_values("curve_id")
    masks = {sweep.curve_id: ids == sweep.curve_id for sweep in sweeps}
    current_scale, point_scale = np.empty(len(points)), np.empty(len(points))
    for mask in masks.values():
        current_scale[mask] = max(float(np.max(np.abs(reference_current[mask]))), current_floor_a)
        point_scale[mask] = np.sqrt(len(sweeps) * np.count_nonzero(mask))

    records = []
    best = None

    def evaluate(values: np.ndarray) -> _Evaluation:
        nonlocal best
        if len(records) >= max_simulations:
            raise _BudgetExhausted("达到最大仿真调用预算。")
        parameters = dict(zip(targets, map(float, values), strict=True))
        applied = fixed | parameters
        record = {"call": len(records) + 1, **applied}
        records.append(record)
        call_started = perf_counter()
        try:
            data = simulate(model, sweeps, parameters=applied, executable=executable, timeout_s=timeout_s)
            current = _aligned_values(data.curves, points, "仿真")[:, 2]
            with np.errstate(over="ignore", invalid="ignore"):
                difference = current - reference_current
                scaled = difference / current_scale
                residual = scaled / point_scale
                error = FitError(
                    nrmse=float(np.linalg.norm(residual)),
                    rmse_a=float(np.linalg.norm(difference / np.sqrt(len(points)))),
                    per_curve_nrmse={name: float(np.linalg.norm(scaled[mask] / np.sqrt(mask.sum())))
                                     for name, mask in masks.items()},
                )
            if not all(isfinite(value) for value in (error.nrmse, error.rmse_a, *error.per_curve_nrmse.values())):
                raise ValueError("仿真残差或误差无法表示为有限数值。")
        except (SimulationError, OSError, ValueError) as exc:
            record.update(status="failed", nrmse=None, rmse_a=None,
                          failure_reason=getattr(exc, "reason", type(exc).__name__), message=str(exc))
            raise _EvaluationFailed(str(exc)) from exc
        finally:
            record["elapsed_s"] = perf_counter() - call_started
        record.update(status="ok", nrmse=error.nrmse, rmse_a=error.rmse_a,
                      failure_reason=None, message=None)
        result = _Evaluation(parameters, current, residual, error, data.metadata)
        if best is None or error.nrmse < best.error.nrmse:
            best = result
        return result

    initial = None
    status = None
    # SciPy 1.17.1 的 TRF/LSMR 子问题在单变量时可能越界。
    method = "trf" if len(targets) > 1 else "dogbox"
    try:
        initial = evaluate(x0)

        def objective(values: np.ndarray) -> np.ndarray:
            if np.array_equal(values, x0):
                return initial.residual
            return evaluate(values).residual

        solved = least_squares(objective, x0, bounds=(lower, upper), jac="2-point",
                               method=method, tr_solver="lsmr", loss="linear",
                               x_scale=upper - lower, max_nfev=int(max_simulations))
        status = int(solved.status)
        message = str(solved.message)
        if solved.success:
            reason = "converged" if best.error.nrmse <= fit_tolerance else "fit_tolerance_not_met"
        else:
            reason = "budget_exhausted" if len(records) == max_simulations else "solver_stopped"
    except _BudgetExhausted as exc:
        reason, message = "budget_exhausted", str(exc)
    except _EvaluationFailed as exc:
        reason, message = "simulation_failed", str(exc)
        best = None
    except (np.linalg.LinAlgError, FloatingPointError) as exc:
        reason, message = "solver_failed", str(exc)

    comparison = None
    if initial is not None and best is not None:
        comparison = points.reset_index()
        comparison[["vgs_v", "vds_v"]] = reference_values[:, :2]
        comparison["id_reference_a"] = reference_current
        comparison["id_initial_a"] = initial.current
        comparison["id_final_a"] = best.current
    return OptimizationResult(
        initial_parameters=dict(zip(targets, map(float, x0), strict=True)),
        fixed_parameters=fixed,
        final_parameters=best.parameters if best else None,
        initial_error=initial.error if initial else None,
        final_error=best.error if best else None,
        simulation_calls=len(records),
        max_simulations=int(max_simulations),
        elapsed_s=perf_counter() - started,
        converged=reason == "converged",
        termination_reason=reason,
        message=message,
        solver_method=method,
        solver_status=status,
        history=pd.DataFrame.from_records(records),
        comparison=comparison,
        simulation_metadata=initial.metadata if initial else None,
    )
