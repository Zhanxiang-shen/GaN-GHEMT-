"""从 JSON 配置运行 DC 仿真、公开拟合或独立生成参考数据。"""

import argparse
from dataclasses import replace
import json
from pathlib import Path

from .artifacts import save_optimization, save_simulation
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
    fit = commands.add_parser("optimize", help="使用公开参考曲线联合拟合参数")
    for command in (normal, reference, fit):
        command.add_argument("config", type=Path, help="模型与扫描 JSON")
        command.add_argument("--out", required=True, type=Path, help="新的输出目录")
        command.add_argument("--ngspice", default="ngspice_con", help="控制台程序路径")
        command.add_argument("--timeout", type=float, default=60.0, help="批次超时秒数")
    normal.add_argument("--voff", type=float)
    normal.add_argument("--u0", type=float)
    reference.add_argument("--truth-file", required=True, type=Path, help="工作区外的真值 JSON")
    reference.add_argument("--evaluation-dir", required=True, type=Path, help="工作区外的新评估目录")
    fit.add_argument("--reference", required=True, type=Path, help="公开拟合数据目录")
    fit.add_argument("--settings", required=True, type=Path, help="初值、边界、预算与拟合阈值 JSON")
    args = parser.parse_args()
    try:
        dataset_id, model, sweeps, split = _load_case(args.config)
        if args.out.exists():
            raise FileExistsError(f"输出目录已存在：{args.out}")
        if args.command == "reference":
            from .reference import generate_reference

            source_root = Path(__file__).resolve().parents[2]
            workspace = source_root if (source_root / "pyproject.toml").is_file() else Path.cwd()
            generate_reference(
                model, sweeps, split, dataset_id=dataset_id,
                truth_file=args.truth_file, public_dir=args.out, evaluation_dir=args.evaluation_dir,
                workspace=workspace,
                executable=args.ngspice, timeout_s=args.timeout,
            )
        elif args.command == "optimize":
            from .fit_data import load_fit_dataset
            from .optimization import optimize

            if args.out.resolve().is_relative_to(args.reference.resolve()):
                raise ValueError("优化输出须位于公开参考目录之外。")
            dataset = load_fit_dataset(args.reference)
            reference_model = dataset.manifest["model"]
            reference_device = dataset.manifest["device"]
            osdi_hash = reference_model["osdi_sha256"].lower()
            if model.model_version != reference_model["version"] or (
                model.osdi_sha256 is not None and model.osdi_sha256.lower() != osdi_hash
            ):
                raise ValueError("公开参考与仿真配置的模型版本或 OSDI 哈希不一致。")
            fields = ("device_id", "l_m", "w_m", "nf", "temperature_c")
            if any(getattr(model, name) != reference_device[name] for name in fields):
                raise ValueError("公开参考与仿真配置的器件设置不一致。")
            settings = json.loads(args.settings.read_text(encoding="utf-8"))
            model = replace(model, osdi_sha256=osdi_hash)
            result = optimize(model, dataset.sweeps, dataset.curves,
                              executable=args.ngspice, timeout_s=args.timeout, **settings)
            save_optimization(result, dataset, args.out, settings)
            if not result.converged:
                parser.exit(1, f"优化终止（{result.termination_reason}）。记录保存至 {args.out}\n")
        else:
            parameters = {name: value for name, value in (("VOFF", args.voff), ("U0", args.u0))
                          if value is not None}
            result = simulate(model, sweeps, parameters=parameters,
                              executable=args.ngspice, timeout_s=args.timeout)
            save_simulation(result, args.out, dataset_id)
    except SimulationError as exc:
        message = f"参考仿真失败（{exc.reason}）。" if args.command == "reference" else str(exc)
        parser.exit(1, message + "\n")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, str(exc) + "\n")
    print(f"已保存至 {args.out}")


if __name__ == "__main__":
    main()
