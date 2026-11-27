"""独立验证残差、预算、失败处理与真实 DC 联合拟合。"""

from hashlib import sha256
import json
from pathlib import Path
import shutil

import numpy as np
import pandas as pd
import pytest

from a_parameter import optimization
from a_parameter.cli import _load_case
from a_parameter.fit_data import load_fit_dataset
from a_parameter.simulation import DCSweep, ModelConfig, SimulationError, SimulationResult


@pytest.fixture
def test_case():
    model = ModelConfig(Path("stub.osdi"), Path("stub.model"), "device", "101.4.0",
                        "test", 0.25e-6, 2e-4, 1, 27.0)
    sweeps = [
        DCSweep("transfer", "transfer", 0.05, -1, 0, 1),
        DCSweep("output", "output", 0.25, 0, 3, 1),
    ]
    reference = pd.DataFrame({
        "curve_id": ["transfer"] * 2 + ["output"] * 4,
        "point_index": [0, 1, 0, 1, 2, 3],
        "vgs_v": [-1, 0, 0.25, 0.25, 0.25, 0.25],
        "vds_v": [0.05, 0.05, 0, 1, 2, 3],
        "id_a": [0, 0.001, 0, 1, 2, 4],
    })
    return model, sweeps, reference


def test_equal_curve_weight_and_key_alignment(test_case, monkeypatch):
    model, sweeps, reference = test_case
    original = reference.copy()
    prediction = reference.assign(id_a=reference.id_a + np.repeat([0.00025, 1.0], [2, 4]))
    prediction = prediction.iloc[::-1]
    monkeypatch.setattr(optimization, "simulate", lambda *args, **kw: SimulationResult(prediction, {}, {}, ""))
    result = optimization.optimize(model, sweeps, reference.iloc[::-1], {"VOFF": -2.0},
                                   {"voff": (-2.5, -1.5)}, max_simulations=1)

    assert result.initial_error.per_curve_nrmse == pytest.approx({"transfer": 0.25, "output": 0.25})
    assert result.initial_error.nrmse == pytest.approx(0.25)
    assert result.initial_error.rmse_a == pytest.approx(np.sqrt((4 + 2 * 0.00025 ** 2) / 6))
    np.testing.assert_array_equal(result.comparison.id_reference_a, reference.id_a)
    pd.testing.assert_frame_equal(reference, original)


def test_zero_reference_current_uses_floor(test_case, monkeypatch):
    model, sweeps, reference = test_case
    reference.loc[:1, "id_a"] = 0.0
    prediction = reference.copy()
    prediction.loc[:1, "id_a"] = 1e-8
    monkeypatch.setattr(optimization, "simulate", lambda *args, **kw: SimulationResult(prediction, {}, {}, ""))
    result = optimization.optimize(model, sweeps, reference, {"VOFF": -2},
                                   {"VOFF": (-2.5, -1.5)}, max_simulations=1, current_floor_a=1e-7)
    assert result.initial_error.per_curve_nrmse == pytest.approx({"transfer": 0.1, "output": 0})
    assert result.initial_error.nrmse == pytest.approx(0.1 / np.sqrt(2))


def test_single_target_and_fixed_parameter(test_case, monkeypatch):
    model, sweeps, reference = test_case
    calls = []

    def simulate(_, __, *, parameters, **kwargs):
        calls.append(parameters)
        delta = parameters["U0"] - 0.19
        prediction = reference.assign(id_a=reference.id_a + delta * np.repeat([0.001, 4], [2, 4]))
        return SimulationResult(prediction, {}, {}, "")

    monkeypatch.setattr(optimization, "simulate", simulate)
    result = optimization.optimize(model, sweeps, reference, {"u0": 0.05},
                                   {"U0": (0.05, 0.25)}, fixed_parameters={"voff": -2.2},
                                   max_simulations=20)
    assert result.converged
    assert result.initial_parameters == {"U0": 0.05}
    assert result.final_parameters == pytest.approx({"U0": 0.19}, abs=1e-6)
    assert result.initial_error.nrmse == pytest.approx(0.14)
    assert result.simulation_calls == len(calls)
    assert all(call["VOFF"] == -2.2 for call in calls)


@pytest.mark.parametrize("budget", [1, 2])
def test_budget_counts_initial_and_finite_difference_calls(test_case, monkeypatch, budget):
    model, sweeps, reference = test_case
    attempts = []

    def simulate(_, __, *, parameters, **kwargs):
        attempts.append(parameters)
        prediction = reference.assign(id_a=reference.id_a + parameters["VOFF"] ** 2)
        return SimulationResult(prediction, {}, {}, "")

    monkeypatch.setattr(optimization, "simulate", simulate)
    result = optimization.optimize(model, sweeps, reference, {"VOFF": -2.0, "U0": 0.15},
                                   {"VOFF": (-2.5, -1.5), "U0": (0.1, 0.25)},
                                   max_simulations=budget)
    assert result.termination_reason == "budget_exhausted"
    assert result.simulation_calls == len(attempts) == budget
    assert not result.converged
    assert result.final_parameters in attempts
    assert result.final_error.nrmse <= result.initial_error.nrmse
    assert result.comparison is not None


@pytest.mark.parametrize("fail_on", [1, 2])
def test_simulation_failure_has_no_final_data(test_case, monkeypatch, fail_on):
    model, sweeps, reference = test_case
    attempts = 0

    def simulate(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == fail_on:
            raise SimulationError("timeout", "测试注入超时。")
        return SimulationResult(reference.assign(id_a=reference.id_a + 0.1), {}, {}, "")

    monkeypatch.setattr(optimization, "simulate", simulate)
    result = optimization.optimize(model, sweeps, reference, {"VOFF": -2.0},
                                   {"VOFF": (-2.5, -1.5)}, max_simulations=10)
    assert result.termination_reason == "simulation_failed" and not result.converged
    assert result.simulation_calls == attempts == fail_on
    assert result.final_parameters is result.final_error is result.comparison is None
    assert (result.initial_error is None) == (fail_on == 1)
    assert result.history.iloc[-1]["status"] == "failed"
    assert result.history.iloc[-1]["failure_reason"] == "timeout"
    assert pd.isna(result.history.iloc[-1]["nrmse"])


def test_wrong_simulation_bias_stops_without_residual(test_case, monkeypatch):
    model, sweeps, reference = test_case
    prediction = reference.assign(vds_v=reference.vds_v + 0.1)
    monkeypatch.setattr(optimization, "simulate", lambda *args, **kw: SimulationResult(prediction, {}, {}, ""))
    result = optimization.optimize(model, sweeps, reference, {"VOFF": -2.0},
                                   {"VOFF": (-2.5, -1.5)}, max_simulations=10)
    assert result.termination_reason == "simulation_failed"
    assert result.simulation_calls == 1 and result.final_error is None
    assert "偏置网格" in result.message


def test_solver_stop_without_meeting_fit_tolerance(test_case, monkeypatch):
    model, sweeps, reference = test_case
    prediction = reference.assign(id_a=reference.id_a + 0.2)
    monkeypatch.setattr(optimization, "simulate", lambda *args, **kw: SimulationResult(prediction, {}, {}, ""))
    result = optimization.optimize(model, sweeps, reference, {"VOFF": -2.0},
                                   {"VOFF": (-2.5, -1.5)}, max_simulations=10)
    assert result.solver_status > 0
    assert result.termination_reason == "fit_tolerance_not_met" and not result.converged
    assert result.final_error.nrmse == result.initial_error.nrmse


@pytest.mark.parametrize("changes", [
    {"initial_parameters": {"ETA0": 0.0}},
    {"bounds": {"VOFF": (-1.5, -2.5)}},
    {"bounds": {"U0": (0.1, 0.25)}},
    {"bounds": {"VOFF": (-1.9, -1.5)}},
    {"fixed_parameters": {"voff": -2.1}},
    {"max_simulations": 0},
])
def test_invalid_settings_fail_before_simulation(test_case, monkeypatch, changes):
    def unexpected(*args, **kwargs):
        pytest.fail("无效配置不应启动仿真。")

    monkeypatch.setattr(optimization, "simulate", unexpected)
    settings = dict(initial_parameters={"VOFF": -2.0}, bounds={"VOFF": (-2.5, -1.5)},
                    max_simulations=10)
    with pytest.raises(ValueError):
        optimization.optimize(*test_case, **(settings | changes))


@pytest.mark.parametrize("change", ["missing", "duplicate", "nonfinite"])
def test_invalid_reference_points_fail_before_simulation(test_case, monkeypatch, change):
    model, sweeps, reference = test_case
    if change == "missing":
        reference = reference.iloc[:-1]
    elif change == "duplicate":
        reference.loc[1, "point_index"] = 0
    else:
        reference.loc[0, "id_a"] = np.nan

    def unexpected(*args, **kwargs):
        pytest.fail("无效参考曲线不应启动仿真。")

    monkeypatch.setattr(optimization, "simulate", unexpected)
    with pytest.raises(ValueError, match="参考"):
        optimization.optimize(model, sweeps, reference, {"VOFF": -2.0},
                              {"VOFF": (-2.5, -1.5)}, max_simulations=10)


def test_loader_checks_for_fit_csv_before_reading_manifest(tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("缺少公开拟合 CSV 时不应打开清单。")

    monkeypatch.setattr(Path, "read_text", unexpected)
    with pytest.raises(ValueError, match="fit/curves.csv"):
        load_fit_dataset(tmp_path)


def test_loader_rejects_modified_csv(tmp_path):
    root = Path(__file__).resolve().parents[1] / "outputs" / "phase1" / "reference"
    (tmp_path / "fit").mkdir()
    shutil.copyfile(root / "manifest.json", tmp_path / "manifest.json")
    (tmp_path / "fit" / "curves.csv").write_bytes((root / "fit" / "curves.csv").read_bytes() + b"\n")
    with pytest.raises(ValueError, match="SHA-256"):
        load_fit_dataset(tmp_path)


def test_joint_fit_runs_real_ngspice_on_public_curves():
    root = Path(__file__).resolve().parents[1]
    _, model, _, _ = _load_case(root / "examples" / "asmhemt_dc.json")
    executable = shutil.which("ngspice_con")
    if not executable or not model.osdi_path.is_file():
        pytest.skip("真实优化试验需要 ngspice_con 和示例 OSDI。")
    settings = json.loads((root / "examples" / "asmhemt_fit.json").read_text(encoding="utf-8"))
    public = root / "outputs" / "phase1" / "reference"
    dataset = load_fit_dataset(public)
    result = optimization.optimize(model, dataset.sweeps, dataset.curves,
                                   executable=executable, **settings)
    assert result.converged and result.termination_reason == "converged"
    assert result.final_error.nrmse < settings["fit_tolerance"]
    assert result.final_error.nrmse < 1e-4 * result.initial_error.nrmse
    assert 3 <= result.simulation_calls <= settings["max_simulations"]
    assert len(result.history) == result.simulation_calls
    assert len(result.comparison) == 1896
    assert {sweep.sweep_kind for sweep in dataset.sweeps} == {"transfer", "output"}
    assert sha256((public / "fit" / "curves.csv").read_bytes()).hexdigest() == (
        dataset.manifest["files"]["fit/curves.csv"]["sha256"]
    )
