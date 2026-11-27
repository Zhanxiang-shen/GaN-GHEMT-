"""加载 Phase 1 公开拟合数据。"""

from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path

import pandas as pd

from .simulation import DCSweep


@dataclass(frozen=True)
class FitDataset:
    manifest: dict
    sweeps: tuple[DCSweep, ...]
    curves: pd.DataFrame


def load_fit_dataset(directory: Path) -> FitDataset:
    """从公开目录读取经过哈希校验的拟合曲线及扫描定义。"""
    directory = Path(directory).resolve()
    relative_csv = "fit/curves.csv"
    csv_path = (directory / relative_csv).resolve()
    if not csv_path.is_relative_to(directory) or not csv_path.is_file():
        raise ValueError("目录须包含公开拟合文件 fit/curves.csv。")
    manifest_path = (directory / "manifest.json").resolve()
    if not manifest_path.is_relative_to(directory):
        raise ValueError("公开清单须位于拟合数据目录内。")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    scans = manifest["curves"]
    if set(manifest["files"]) != {relative_csv} or not scans or any(row["split"] != "fit" for row in scans):
        raise ValueError("公开清单须仅列出拟合文件与拟合扫描。")
    if manifest["current"]["unit"] != "A" or manifest["current"]["positive"] != "into_drain":
        raise ValueError("参考电流须以 A 为单位，流入漏端为正。")
    file_info = manifest["files"][relative_csv]
    content = csv_path.read_bytes()
    if sha256(content).hexdigest() != file_info["sha256"].lower():
        raise ValueError("公开拟合 CSV 的 SHA-256 与清单不符。")
    curves = pd.read_csv(BytesIO(content), dtype={"curve_id": str}, keep_default_na=False)
    sweeps = tuple(DCSweep(
        row["curve_id"], row["sweep_kind"], row["fixed_v"], row["start_v"], row["stop_v"], row["step_v"]
    ) for row in scans)
    if (len(curves) != file_info["rows"] or sum(row["point_count"] for row in scans) != len(curves)
            or any(row["point_count"] != len(sweep.grid())
                   for row, sweep in zip(scans, sweeps, strict=True))):
        raise ValueError("公开拟合 CSV 的点数与清单不符。")
    return FitDataset(manifest, sweeps, curves)
