"""保存规范化曲线、数据清单与实测图。"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict
from hashlib import sha256
from importlib.metadata import version
import json
from pathlib import Path
from shutil import rmtree
from typing import TYPE_CHECKING, Iterator
from uuid import uuid4

import numpy as np
import pandas as pd

from .simulation import SimulationResult

if TYPE_CHECKING:
    from .fit_data import FitDataset
    from .optimization import OptimizationResult


@contextmanager
def new_output(directory: Path, *, private: bool = False) -> Iterator[Path]:
    """先写入同级暂存目录，再发布整组文件。"""
    directory = directory.resolve()
    if directory.exists():
        raise FileExistsError(f"输出目录已存在：{directory}")
    directory.parent.mkdir(parents=True, exist_ok=True)
    staging = directory.parent / f".asmhemt_{uuid4().hex}"
    # 公开产物继承发布位置的权限，评估产物使用受限目录。
    staging.mkdir(mode=0o700 if private else 0o777)
    try:
        yield staging
        if directory.exists():
            raise FileExistsError(f"输出目录已存在：{directory}")
        staging.rename(directory)
    finally:
        if staging.exists() and staging.resolve().parent == directory.parent:
            rmtree(staging)


def write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                    encoding="utf-8")


def write_curves(path: Path, curves: pd.DataFrame) -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    curves.to_csv(path, index=False, encoding="utf-8", float_format="%.17g", lineterminator="\n")
    return {"rows": len(curves), "sha256": sha256(path.read_bytes()).hexdigest()}


def plot_curves(
    curves: pd.DataFrame, scans: list[dict], directory: Path, *, fit_comparison: bool = False
) -> None:
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    from matplotlib.lines import Line2D

    styles = {"id_a": {"linewidth": 1.7}}
    if fit_comparison:
        styles = {
            "id_initial_a": {"linestyle": "--", "linewidth": 1.3},
            "id_final_a": {"linewidth": 1.8},
            "id_reference_a": {"linestyle": "none", "marker": "o", "markersize": 3.6,
                               "markerfacecolor": "none"},
        }

    for kind, x_column, x_label, bias_label in (
        ("transfer", "vgs_v", r"$V_\mathrm{GS}$ (V)", r"V_\mathrm{DS}"),
        ("output", "vds_v", r"$V_\mathrm{DS}$ (V)", r"V_\mathrm{GS}"),
    ):
        family = [scan for scan in scans if scan["sweep_kind"] == kind]
        if not family:
            continue
        is_transfer = kind == "transfer"
        width, height = (9.4, 3.8) if is_transfer else (6.0, 3.9)
        fig = Figure(figsize=(width, height + 0.42 * fit_comparison), layout="constrained")
        FigureCanvasAgg(fig)
        axes = fig.subplots(1, 2 if is_transfer else 1, squeeze=False)[0]
        for index, scan in enumerate(family):
            curve = curves[curves["curve_id"] == scan["curve_id"]]
            x = curve[x_column]
            bias = rf"$ {bias_label}={scan['fixed_v']:g}$ V"
            for column, style in styles.items():
                current_ma = 1e3 * curve[column]
                label = bias if column in ("id_a", "id_final_a") else "_nolegend_"
                options = {**style, "color": f"C{index % 10}", "label": label}
                if column == "id_reference_a":
                    options["markevery"] = max(1, len(curve) // 12)
                axes[0].plot(x, current_ma, **options)
                if is_transfer:
                    positive = np.where(current_ma > 0, current_ma, np.nan)
                    axes[1].semilogy(x, positive, **options)
        for ax in axes:
            ax.set(xlabel=x_label, ylabel=r"$I_\mathrm{D}$ (mA)")
            ax.grid(True, color="#b0bec5", alpha=0.35)
            ax.legend(loc="best", fontsize=9, frameon=True)
        if is_transfer:
            axes[0].set_title("Linear scale")
            axes[1].set_title("Log scale")
        if fit_comparison:
            handles = [Line2D([], [], color="#303030", label=label, **styles[column])
                       for column, label in (("id_reference_a", "Reference"),
                                             ("id_initial_a", "Initial"),
                                             ("id_final_a", "Fitted"))]
            fig.legend(handles=handles, loc="outside upper center", ncol=3, frameon=False)
        fig.savefig(directory / f"{kind}.png", dpi=170)


def save_simulation(result: SimulationResult, directory: Path, dataset_id: str) -> None:
    """普通仿真保留公开的参数读回及日志。"""
    with new_output(directory) as out:
        file_info = write_curves(out / "curves.csv", result.curves)
        manifest = {
            "dataset_id": dataset_id, "revision": 1, "source": "ngspice_dc",
            **result.metadata,
            "parameters": result.parameters,
            "files": {"curves.csv": file_info},
        }
        write_json(out / "manifest.json", manifest)
        (out / "ngspice.log").write_text(result.log, encoding="utf-8")
        plot_curves(result.curves, manifest["curves"], out)


def save_optimization(
    result: OptimizationResult, dataset: FitDataset, directory: Path, settings: dict
) -> None:
    """发布优化结论、每次调用记录及可用的初末曲线。"""
    with new_output(directory) as out:
        files = {"history.csv": write_curves(out / "history.csv", result.history)}
        if result.comparison is not None:
            files["comparison.csv"] = write_curves(out / "comparison.csv", result.comparison)
            plot_curves(result.comparison, dataset.manifest["curves"], out, fit_comparison=True)
        write_json(out / "optimization.json", {
            "reference": {
                "dataset_id": dataset.manifest["dataset_id"],
                "revision": dataset.manifest["revision"],
                "sha256": dataset.manifest["files"]["fit/curves.csv"]["sha256"],
            },
            "settings": settings,
            "solver": {"version": version("scipy"), "method": result.solver_method,
                       "tr_solver": "lsmr", "status": result.solver_status},
            "initial_parameters": result.initial_parameters,
            "fixed_parameters": result.fixed_parameters,
            "final_parameters": result.final_parameters,
            "initial_error": asdict(result.initial_error) if result.initial_error else None,
            "final_error": asdict(result.final_error) if result.final_error else None,
            "simulation_calls": result.simulation_calls,
            "max_simulations": result.max_simulations,
            "elapsed_s": result.elapsed_s,
            "converged": result.converged,
            "termination_reason": result.termination_reason,
            "message": result.message,
            "simulation": result.simulation_metadata,
            "files": files,
        })
