"""保存规范化曲线、数据清单与实测图。"""

from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Iterator

import numpy as np
import pandas as pd

from .simulation import SimulationResult


@contextmanager
def new_output(directory: Path) -> Iterator[Path]:
    """完成整组文件写入后发布到新目录。"""
    directory = directory.resolve()
    if directory.exists():
        raise FileExistsError(f"输出目录已存在：{directory}")
    directory.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".asmhemt_", dir=directory.parent) as temp:
        staging = Path(temp) / "result"
        staging.mkdir()
        yield staging
        if directory.exists():
            raise FileExistsError(f"输出目录已存在：{directory}")
        staging.rename(directory)


def write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                    encoding="utf-8")


def write_curves(path: Path, curves: pd.DataFrame) -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    curves.to_csv(path, index=False, encoding="utf-8", float_format="%.17g", lineterminator="\n")
    return {"rows": len(curves), "sha256": sha256(path.read_bytes()).hexdigest()}


def plot_curves(curves: pd.DataFrame, scans: list[dict], directory: Path) -> None:
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    for kind, x_column, x_label, bias_label in (
        ("transfer", "vgs_v", r"$V_\mathrm{GS}$ (V)", r"V_\mathrm{DS}"),
        ("output", "vds_v", r"$V_\mathrm{DS}$ (V)", r"V_\mathrm{GS}"),
    ):
        family = [scan for scan in scans if scan["sweep_kind"] == kind]
        if not family:
            continue
        is_transfer = kind == "transfer"
        fig = Figure(figsize=(9.4, 3.8) if is_transfer else (6.0, 3.9), layout="constrained")
        FigureCanvasAgg(fig)
        axes = fig.subplots(1, 2 if is_transfer else 1, squeeze=False)[0]
        for scan in family:
            curve = curves[curves["curve_id"] == scan["curve_id"]]
            x = curve[x_column]
            current_ma = 1e3 * curve["id_a"]
            label = rf"$ {bias_label}={scan['fixed_v']:g}$ V"
            axes[0].plot(x, current_ma, linewidth=1.7, label=label)
            if is_transfer:
                positive = np.where(current_ma > 0, current_ma, np.nan)
                axes[1].semilogy(x, positive, linewidth=1.7, label=label)
        for ax in axes:
            ax.set(xlabel=x_label, ylabel=r"$I_\mathrm{D}$ (mA)")
            ax.grid(True, color="#b0bec5", alpha=0.35)
            ax.legend(loc="best", fontsize=9, frameon=True)
        if is_transfer:
            axes[0].set_title("Linear scale")
            axes[1].set_title("Log scale")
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
