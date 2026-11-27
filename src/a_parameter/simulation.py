"""使用 ngspice 批处理运行 ASM-HEMT 等温 DC 扫描。"""

from dataclasses import dataclass
from hashlib import sha256
from math import isclose, isfinite
from numbers import Integral, Real
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Literal, Mapping, Sequence

import numpy as np
import pandas as pd


_TARGETS = ("voff", "u0")
_SWITCHES = ("shmod", "trapmod", "rdsmod", "gatemod", "fastfpmod",
             "fp1mod", "fp2mod", "fp3mod", "fp4mod")
_READBACK = (*_TARGETS, "tnom", *_SWITCHES)
_FAILURE = re.compile(
    r"^\s*(error\b|fatal\b|warning:.*(?:unrecognized|unknown) parameter)|"
    r"simulation\(s\) aborted|timestep too small|no convergence",
    re.IGNORECASE | re.MULTILINE,
)


@dataclass(frozen=True)
class ModelConfig:
    """模型卡须含一个 asmhemt 模型，几何和外部温度用 SI 单位及 °C。"""

    osdi_path: Path
    model_card: Path
    model_name: str
    model_version: str
    device_id: str
    l_m: float
    w_m: float
    nf: int
    temperature_c: float
    osdi_sha256: str | None = None


@dataclass(frozen=True)
class DCSweep:
    """转移曲线固定 VDS，输出曲线固定 VGS。扫描含两个端点。"""

    curve_id: str
    sweep_kind: Literal["transfer", "output"]
    fixed_v: float
    start_v: float
    stop_v: float
    step_v: float

    def grid(self) -> np.ndarray:
        if not isinstance(self.curve_id, str) or not self.curve_id.strip():
            raise ValueError("曲线 ID 必须为非空字符串。")
        if self.sweep_kind not in ("transfer", "output"):
            raise ValueError(f"{self.curve_id} 的扫描类型应为 transfer 或 output。")
        _finite(self.fixed_v, "固定偏置")
        start = _finite(self.start_v, "起点")
        stop = _finite(self.stop_v, "终点")
        step = _finite(self.step_v, "步长")
        intervals = (stop - start) / step if step else 0.0
        if not isfinite(intervals):
            raise ValueError(f"{self.curve_id} 的步长方向或点数无效。")
        count = round(intervals)
        if count < 1:
            raise ValueError(f"{self.curve_id} 的步长方向或点数无效。")
        if not isclose(intervals, count, rel_tol=1e-12, abs_tol=1e-9):
            raise ValueError(f"{self.curve_id} 的步长无法正好到达终点。")
        grid = np.linspace(start, stop, count + 1)
        if not np.all(np.diff(grid) * np.sign(step) > 0):
            raise ValueError(f"{self.curve_id} 的步长小于可分辨电压间隔。")
        return grid


@dataclass(frozen=True)
class SimulationResult:
    curves: pd.DataFrame
    metadata: dict
    parameters: dict[str, float]
    log: str


class SimulationError(RuntimeError):
    """reason 表示启动、超时、求解/装载、读回或输出校验错误。"""

    def __init__(self, reason: str, message: str, log: str = "") -> None:
        super().__init__(message)
        self.reason = reason
        self.log = log


def _finite(value: float, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, Real) or not isfinite(value):
        raise ValueError(f"{label}必须为有限数值。")
    return float(value)


def validate_parameters(parameters: Mapping[str, float] | None) -> dict[str, float]:
    """核对可覆盖的模型参数，返回使用小写名称的数值映射。"""
    if parameters is not None and not isinstance(parameters, Mapping):
        raise ValueError("参数须为名称到数值的映射。")
    overrides = {}
    for name, value in (parameters or {}).items():
        if not isinstance(name, str) or name.lower() not in _TARGETS:
            raise ValueError(f"仅支持覆盖 VOFF 和 U0，收到 {name!r}。")
        key = name.lower()
        if key in overrides:
            raise ValueError(f"参数 {name} 重复。")
        overrides[key] = _finite(value, name)
    if "voff" in overrides and not -100 <= overrides["voff"] <= 5:
        raise ValueError("VOFF 超出 101.4.0 声明的 [-100, 5] V。")
    if "u0" in overrides and overrides["u0"] <= 0:
        raise ValueError("U0 必须为正，模型的饱和场计算使用迁移率的倒数。")
    return overrides


def _model_inputs(model: ModelConfig) -> tuple[bytes, bytes, str]:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", model.model_name):
        raise ValueError("模型名须为 ASCII 字母、数字及下划线组成的标识符。")
    if min(_finite(model.l_m, "L"), _finite(model.w_m, "W")) < 20e-9:
        raise ValueError("L 和单指宽 W 均须至少为 20 nm。")
    if isinstance(model.nf, bool) or not isinstance(model.nf, Integral) or model.nf < 1:
        raise ValueError("NF 须为正整数。")
    if _finite(model.temperature_c, "温度") <= -273.15:
        raise ValueError("仿真温度须高于绝对零度。")

    osdi = Path(model.osdi_path).read_bytes()
    digest = sha256(osdi).hexdigest()
    if model.osdi_sha256 is not None and model.osdi_sha256.lower() != digest:
        raise ValueError("OSDI 的 SHA-256 与配置不符，请核对发布件或构建记录。")
    card = Path(model.model_card).read_bytes()
    lines = [
        line.strip() for line in card.decode("utf-8-sig").splitlines()
        if line.strip() and not line.lstrip().startswith("*")
    ]
    header = rf"\.model\s+{re.escape(model.model_name)}\s+asmhemt(?:\s|\(|$)"
    if (not lines or not re.match(header, lines[0], re.IGNORECASE)
            or any(not line.startswith("+") for line in lines[1:])):
        raise ValueError("模型卡应包含单条 .model <名称> asmhemt 声明及其续行。")
    return osdi, card, digest


def _netlist(model: ModelConfig, sweeps: Sequence[DCSweep], overrides: Mapping[str, float]) -> str:
    name = model.model_name.lower()
    lines = [
        "ASM-HEMT DC sweeps",
        ".include model.inc",
        "vd d 0 dc 0",
        "vg g 0 dc 0",
        f"N1 d g 0 0 0 {name} l={model.l_m:.17g} w={model.w_m:.17g} nf={model.nf}",
        f".temp {model.temperature_c:.17g}",
        ".control",
        "pre_osdi ./model.osdi",
        "set wr_singlescale",
        "set wr_vecnames",
        "option numdgt=17",
    ]
    lines.extend(f"altermod {name} {key} = {value:.17g}" for key, value in overrides.items())
    for index, sweep in enumerate(sweeps):
        swept, fixed = ("vg", "vd") if sweep.sweep_kind == "transfer" else ("vd", "vg")
        lines.extend([
            f"alter {fixed} dc = {sweep.fixed_v:.17g}",
            f"dc {swept} {sweep.start_v:.17g} {sweep.stop_v:.17g} {sweep.step_v:.17g}",
            "let vgs_v = v(g)",
            "let vds_v = v(d)",
            "let id_a = -i(vd)",
            f"wrdata curve_{index}.dat vgs_v vds_v id_a",
        ])
    readback = " ".join(f"@{name}[{key}]" for key in _READBACK)
    lines.extend([f"print {readback}", "quit", ".endc", ".end", ""])
    return "\n".join(lines)


def _read_curve(path: Path, sweep: DCSweep, grid: np.ndarray, log: str) -> pd.DataFrame:
    try:
        with path.open(encoding="ascii") as stream:
            header = stream.readline().lower().split()
            data = np.loadtxt(stream, ndmin=2)
    except (OSError, ValueError) as exc:
        raise SimulationError("output", f"{sweep.curve_id} 的输出不可读。", log) from exc
    if header != ["v-sweep", "vgs_v", "vds_v", "id_a"]:
        raise SimulationError("output", f"{sweep.curve_id} 的输出列不匹配。", log)
    if data.shape != (len(grid), 4) or not np.isfinite(data).all():
        raise SimulationError("output", f"{sweep.curve_id} 的点数或数值无效。", log)

    fixed = np.full(len(grid), sweep.fixed_v)
    vgs, vds = (grid, fixed) if sweep.sweep_kind == "transfer" else (fixed, grid)
    expected = np.column_stack((grid, vgs, vds))
    if not np.allclose(data[:, :3], expected, rtol=1e-12, atol=1e-10):
        raise SimulationError("output", f"{sweep.curve_id} 的实测偏置与请求不一致。", log)
    return pd.DataFrame({
        "curve_id": sweep.curve_id,
        "point_index": np.arange(len(grid)),
        "vgs_v": data[:, 1],
        "vds_v": data[:, 2],
        "id_a": data[:, 3],
    })


def simulate(
    model: ModelConfig,
    sweeps: Sequence[DCSweep],
    *,
    parameters: Mapping[str, float] | None = None,
    executable: str | Path = "ngspice_con",
    timeout_s: float = 60.0,
) -> SimulationResult:
    """运行一批 DC 曲线，返回验证后的点表、模型读回及运行记录。"""
    sweeps = tuple(sweeps)
    grids = [sweep.grid() for sweep in sweeps]
    if not sweeps or len({sweep.curve_id for sweep in sweeps}) != len(sweeps):
        raise ValueError("至少需要一条曲线，且曲线 ID 不能重复。")
    if _finite(timeout_s, "超时") <= 0:
        raise ValueError("超时必须大于零。")
    overrides = validate_parameters(parameters)
    osdi, card, osdi_hash = _model_inputs(model)
    command = shutil.which(str(executable))
    if command is None:
        raise FileNotFoundError(f"找不到 ngspice 控制台程序 {executable}。")

    with TemporaryDirectory(prefix="asmhemt_") as directory:
        work = Path(directory)
        (work / "model.osdi").write_bytes(osdi)
        (work / "model.inc").write_bytes(card.removeprefix(b"\xef\xbb\xbf"))
        (work / "run.cir").write_text(_netlist(model, sweeps, overrides), encoding="ascii")
        start = perf_counter()
        try:
            completed = subprocess.run(
                [str(Path(command).resolve()), "-b", "-n", "run.cir"],
                cwd=work, stdin=subprocess.DEVNULL, capture_output=True,
                encoding="utf-8", errors="replace", timeout=timeout_s,
            )
        except subprocess.TimeoutExpired as exc:
            raise SimulationError("timeout", f"ngspice 运行超过 {timeout_s:g} 秒。") from exc
        except OSError as exc:
            raise SimulationError("launch", "无法启动 ngspice。") from exc
        elapsed = perf_counter() - start
        log = completed.stdout + "\n" + completed.stderr
        failure = _FAILURE.search(log)
        if completed.returncode or failure:
            detail = log[failure.start():].lstrip().splitlines()[0] if failure else f"退出码 {completed.returncode}"
            raise SimulationError("ngspice", f"ngspice 装载或仿真失败。{detail}", log)
        curves = pd.concat([
            _read_curve(work / f"curve_{index}.dat", sweep, grid, log)
            for index, (sweep, grid) in enumerate(zip(sweeps, grids, strict=True))
        ], ignore_index=True)

    name = model.model_name.lower()
    matches = re.findall(rf"^@{name}\[(\w+)\]\s*=\s*(\S+)", log, re.MULTILINE)
    try:
        readback = {key: float(value) for key, value in matches}
    except ValueError as exc:
        raise SimulationError("readback", "模型读回包含非数值字段。", log) from exc
    if not all(key in readback and isfinite(readback[key]) for key in _READBACK):
        raise SimulationError("readback", "缺少模型参数或开关的有效读回值。", log)
    if any(not isclose(readback[key], value, rel_tol=1e-12, abs_tol=1e-12)
           for key, value in overrides.items()):
        raise SimulationError("readback", "读回值与 VOFF/U0 覆盖值不一致。", log)
    if readback["shmod"] or readback["trapmod"]:
        raise SimulationError("readback", "等温 DC 模型卡须关闭 SHMOD 和 TRAPMOD。", log)

    version = re.search(r"^ngspice-(\S+) done", log, re.MULTILINE)
    solver = re.search(r"^Using (.+) as Direct Linear Solver", log, re.MULTILINE)
    metadata = {
        "simulator": {"name": "ngspice", "version": version[1] if version else None,
                      "solver": solver[1] if solver else None, "elapsed_s": elapsed,
                      "mode": "batch", "timeout_s": float(timeout_s)},
        "model": {
            "name": "asmhemt", "card_name": model.model_name, "version": model.model_version,
            "osdi_sha256": osdi_hash, "model_card_sha256": sha256(card).hexdigest(),
            "switches": {key: int(readback[key]) for key in _SWITCHES},
        },
        "device": {
            "device_id": model.device_id, "l_m": float(model.l_m), "w_m": float(model.w_m),
            "w_convention": "per_finger", "nf": int(model.nf),
            "temperature_c": float(model.temperature_c),
            "tnom_c": readback["tnom"],
            "ports": {"d": "d", "g": "g", "s": "0", "b": "0", "dt": "0"},
        },
        "current": {"unit": "A", "positive": "into_drain", "vector": "-i(vd)"},
        "curves": [
            {
                "curve_id": sweep.curve_id, "sweep_kind": sweep.sweep_kind,
                "fixed_v": float(sweep.fixed_v), "start_v": float(sweep.start_v),
                "stop_v": float(sweep.stop_v), "step_v": float(sweep.step_v),
                "point_count": len(grid),
            }
            for sweep, grid in zip(sweeps, grids, strict=True)
        ],
    }
    return SimulationResult(curves, metadata, {key.upper(): readback[key] for key in _TARGETS}, log)
