"""独立生成合成参考并发布拟合曲线。"""

import json
from pathlib import Path
from typing import Mapping, Sequence

from .artifacts import new_output, plot_curves, write_curves, write_json
from .simulation import DCSweep, ModelConfig, simulate


def generate_reference(
    model: ModelConfig,
    sweeps: Sequence[DCSweep],
    split: Mapping[str, str],
    *,
    dataset_id: str,
    truth_file: Path,
    public_dir: Path,
    evaluation_dir: Path,
    workspace: Path,
    executable: str | Path,
    timeout_s: float,
) -> None:
    """评估侧保管真实参数、完整日志和留出曲线。运行侧仅接收拟合集。"""
    truth_file, public_dir, evaluation_dir = (
        truth_file.resolve(), public_dir.resolve(), evaluation_dir.resolve()
    )
    workspace = workspace.resolve()
    if any(path.is_relative_to(workspace) or path.is_relative_to(public_dir)
           for path in (truth_file, evaluation_dir)):
        raise ValueError("真值文件与评估目录须位于工作区和发布目录之外。")
    if public_dir.is_relative_to(evaluation_dir):
        raise ValueError("发布目录须位于独立评估目录之外。")
    for directory in (public_dir, evaluation_dir):
        if directory.exists():
            raise FileExistsError(f"输出目录已存在：{directory}")
    if set(split) != {sweep.curve_id for sweep in sweeps} or set(split.values()) != {"fit", "holdout"}:
        raise ValueError("参考曲线均须指定 fit 或 holdout，且两个分区均须有曲线。")

    truth = json.loads(truth_file.read_text(encoding="utf-8"))
    if not isinstance(truth, dict) or set(truth) != {"VOFF", "U0"}:
        raise ValueError("独立真值文件须包含 VOFF 与 U0 两个数值。")
    result = simulate(model, sweeps, parameters=truth, executable=executable, timeout_s=timeout_s)
    scans = [{**scan, "split": split[scan["curve_id"]]} for scan in result.metadata["curves"]]
    fit_scans = [scan for scan in scans if scan["split"] == "fit"]
    fit_ids = {scan["curve_id"] for scan in fit_scans}
    fit_mask = result.curves["curve_id"].isin(fit_ids)
    fit, holdout = result.curves[fit_mask], result.curves[~fit_mask]

    # 按 nV 舍入消除扫描累加差异，记录交点并保留原始留出曲线。
    coordinates = ["vgs_v", "vds_v"]
    fit_biases = set(map(tuple, fit[coordinates].round(9).to_numpy()))
    overlap = [
        {"curve_id": row.curve_id, "point_index": int(row.point_index)}
        for row in holdout.itertuples(index=False)
        if (round(row.vgs_v, 9), round(row.vds_v, 9)) in fit_biases
    ]
    if len(overlap) == len(holdout):
        raise ValueError("留出曲线与拟合集的偏置完全重合。")

    header = {"dataset_id": dataset_id, "revision": 1, "source": "synthetic_ngspice"}
    with new_output(public_dir) as public, new_output(evaluation_dir, private=True) as private:
        fit_file = write_curves(public / "fit" / "curves.csv", fit)
        holdout_file = write_curves(private / "holdout" / "curves.csv", holdout)
        public_manifest = {
            **header,
            "simulator": {key: result.metadata["simulator"][key] for key in ("name", "version", "solver")},
            "model": {key: result.metadata["model"][key]
                      for key in ("name", "version", "osdi_sha256", "switches")},
            "device": result.metadata["device"],
            "current": result.metadata["current"],
            "curves": fit_scans,
            "files": {"fit/curves.csv": fit_file},
        }
        write_json(public / "manifest.json", public_manifest)
        plot_curves(fit, fit_scans, public)

        write_json(private / "truth.json", truth)
        write_json(private / "manifest.json", {
            **header, **result.metadata, "curves": scans, "active_parameters": result.parameters,
            "excluded_holdout_points": overlap,
            "files": {"holdout/curves.csv": holdout_file},
        })
        (private / "ngspice.log").write_text(result.log, encoding="utf-8")
