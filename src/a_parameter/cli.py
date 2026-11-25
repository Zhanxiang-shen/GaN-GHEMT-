"""从 JSON 配置运行 DC 仿真或独立生成参考数据。"""

import argparse
import json
from pathlib import Path

from .artifacts import save_simulation
from .reference import generate_reference
from .simulation import DCSweep, ModelConfig, SimulationError, simulate


def _load_case(path: Path) -> tuple[str, ModelConfig, list[DCSweep], dict[str, str]]:
    path = path.resolve()
    case = json.loads(path.read_text(encoding="utf-8"))
    model_data = case["model"]
    for key in ("osdi_path", "model_card"):
        model_data[key] = path.parent / model_data[key]
    sweeps, split = [], {}
    for row in case["sweeps"]:
        partition = row.pop("split", None)
        sweep = DCSweep(**row)
        if partition is not None:
            split[sweep.curve_id] = partition
        sweeps.append(sweep)
    return case["dataset_id"], ModelConfig(**model_data), sweeps, split


def main() -> None:
    parser = argparse.ArgumentParser(description="ASM-HEMT 等温 DC 批处理")
    commands = parser.add_subparsers(dest="command", required=True)
    normal = commands.add_parser("simulate", help="运行并保存普通仿真")
    reference = commands.add_parser("reference", help="在独立评估侧生成合成参考")
    for command in (normal, reference):
        command.add_argument("config", type=Path, help="模型与扫描 JSON")
        command.add_argument("--out", required=True, type=Path, help="新的输出目录")
        command.add_argument("--ngspice", default="ngspice_con", help="控制台程序路径")
        command.add_argument("--timeout", type=float, default=60.0, help="批次超时秒数")
    normal.add_argument("--voff", type=float)
    normal.add_argument("--u0", type=float)
    reference.add_argument("--truth-file", required=True, type=Path, help="工作区外的真值 JSON")
    reference.add_argument("--evaluation-dir", required=True, type=Path, help="工作区外的新评估目录")
    args = parser.parse_args()
    try:
        dataset_id, model, sweeps, split = _load_case(args.config)
        if args.command == "reference":
            source_root = Path(__file__).resolve().parents[2]
            workspace = source_root if (source_root / "pyproject.toml").is_file() else Path.cwd()
            generate_reference(
                model, sweeps, split, dataset_id=dataset_id,
                truth_file=args.truth_file, public_dir=args.out, evaluation_dir=args.evaluation_dir,
                workspace=workspace,
                executable=args.ngspice, timeout_s=args.timeout,
            )
        else:
            if args.out.exists():
                raise FileExistsError(f"输出目录已存在：{args.out}")
            parameters = {name: value for name, value in (("VOFF", args.voff), ("U0", args.u0))
                          if value is not None}
            result = simulate(model, sweeps, parameters=parameters,
                              executable=args.ngspice, timeout_s=args.timeout)
            save_simulation(result, args.out, dataset_id)
    except SimulationError as exc:
        message = str(exc) if args.command == "simulate" else f"参考仿真失败（{exc.reason}）。"
        parser.exit(1, message + "\n")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, str(exc) + "\n")
    print(f"已保存至 {args.out}")


if __name__ == "__main__":
    main()
