"""验证统一接口、真实 ngspice 行为与参考数据隔离。"""

from csv import reader
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest

from a_parameter.artifacts import new_output, save_simulation
from a_parameter.reference import generate_reference
from a_parameter.simulation import DCSweep, ModelConfig, SimulationError, simulate


@pytest.fixture(scope="module")
def example():
    config = Path(__file__).resolve().parents[1] / "examples" / "asmhemt_dc.json"
    raw = json.loads(config.read_text(encoding="utf-8"))
    model = raw["model"]
    for key in ("osdi_path", "model_card"):
        model[key] = config.parent / model[key]
    split = {row["curve_id"]: row.pop("split") for row in raw["sweeps"]}
    return ModelConfig(**model), [DCSweep(**row) for row in raw["sweeps"]], split


@pytest.fixture(scope="module")
def ngspice(example):
    executable = shutil.which("ngspice_con")
    if not executable or not example[0].osdi_path.is_file():
        pytest.skip("真实集成测试需要 ngspice_con 和示例发布版 OSDI。")
    return executable


@pytest.fixture(scope="module")
def baseline(example, ngspice):
    model, sweeps, _ = example
    return simulate(model, sweeps, executable=ngspice)


def test_multi_bias_result_and_repeatability(example, ngspice, baseline):
    model, sweeps, _ = example
    rerun = simulate(model, sweeps, executable=ngspice)
    pd.testing.assert_frame_equal(baseline.curves, rerun.curves, check_exact=True)
    assert list(rerun.curves) == ["curve_id", "point_index", "vgs_v", "vds_v", "id_a"]
    assert len(rerun.curves) == 2528
    assert rerun.metadata["simulator"]["version"]
    assert rerun.metadata["model"]["osdi_sha256"] == model.osdi_sha256
    assert rerun.metadata["model"]["switches"]["shmod"] == 0
    assert rerun.metadata["model"]["switches"]["trapmod"] == 0
    for sweep in sweeps:
        curve = rerun.curves[rerun.curves["curve_id"] == sweep.curve_id]
        fixed, swept = ("vds_v", "vgs_v") if sweep.sweep_kind == "transfer" else ("vgs_v", "vds_v")
        np.testing.assert_allclose(curve[fixed], sweep.fixed_v, atol=1e-10)
        np.testing.assert_allclose(curve[swept], sweep.grid(), atol=1e-10)
        np.testing.assert_array_equal(curve["point_index"], np.arange(len(curve)))
        assert curve["id_a"].iloc[-1] > curve["id_a"].iloc[0]


def test_matches_manual_dc_netlist(example, ngspice, baseline, tmp_path):
    # 按上游算例的独立电源连接和嵌套扫描核对两类曲线。
    model, _, _ = example
    shutil.copyfile(model.osdi_path, tmp_path / "model.osdi")
    netlist = """ASMHEMT independent transfer
.model nfet asmhemt (shmod=0 trapmod=0)
vd d 0 dc=3
vg g 0 dc=0
vs s 0 dc=0
vb b 0 dc=0
vthermal dt 0 dc=0
N1 d g s b dt nfet l=0.25u w=200u nf=1
.temp 27
.control
pre_osdi ./model.osdi
option numdgt=17
dc vg -3 3 0.01
wrdata direct_transfer.dat i(vd)
dc vd 0 3 0.1 vg -1 1 1
wrdata direct_output.dat i(vd)
quit
.endc
.end
"""
    (tmp_path / "direct.cir").write_text(netlist, encoding="ascii")
    subprocess.run([ngspice, "-b", "-n", "direct.cir"], cwd=tmp_path, check=True,
                   capture_output=True, timeout=20)
    vgs, branch_current = np.loadtxt(tmp_path / "direct_transfer.dat").T
    curve = baseline.curves[baseline.curves["curve_id"] == "transfer_vds_3"]
    np.testing.assert_allclose(curve["vgs_v"], vgs, rtol=1e-10, atol=1e-12)
    np.testing.assert_allclose(curve["id_a"], -branch_current, rtol=1e-10, atol=1e-12)
    vds, branch_current = np.loadtxt(tmp_path / "direct_output.dat").T
    output_ids = ["output_vgs_m1", "output_vgs_0", "output_vgs_1"]
    outputs = baseline.curves[baseline.curves["curve_id"].isin(output_ids)]
    np.testing.assert_allclose(outputs["vds_v"], vds, rtol=1e-10, atol=1e-12)
    np.testing.assert_allclose(outputs["id_a"], -branch_current, rtol=1e-10, atol=1e-12)


@pytest.mark.parametrize(("name", "value", "direction"), [
    ("VOFF", -1.95, -1),
    ("U0", 0.18, 1),
])
def test_parameter_override(example, ngspice, baseline, name, value, direction):
    model, sweeps, _ = example
    curve = sweeps[0]
    changed = simulate(model, [curve], parameters={name.lower(): value}, executable=ngspice)
    assert changed.parameters[name] == pytest.approx(value, rel=1e-13)
    untouched = ({"VOFF", "U0"} - {name}).pop()
    assert changed.parameters[untouched] == baseline.parameters[untouched]
    original = baseline.curves[baseline.curves["curve_id"] == curve.curve_id]
    assert direction * (changed.curves["id_a"].iloc[-1] - original["id_a"].iloc[-1]) > 1e-6


def test_descending_sweep(example, ngspice):
    model, _, _ = example
    scan = DCSweep("descending", "output", 0.0, 0.3, 0.1, -0.2)
    result = simulate(model, [scan], executable=ngspice)
    np.testing.assert_allclose(result.curves["vds_v"], [0.3, 0.1], atol=1e-10)


def test_model_card_continuation_with_spaced_paths(example, ngspice, baseline, tmp_path):
    model, sweeps, _ = example
    assets = tmp_path / "模型 文件"
    assets.mkdir()
    card = assets / "model card.inc"
    binary = assets / "ASM HEMT.osdi"
    card.write_text("* 等温配置\n.MODEL NFET ASMHEMT (\n+ SHMOD=0 TRAPMOD=0)\n", encoding="utf-8")
    shutil.copyfile(model.osdi_path, binary)
    before = card.read_bytes()
    result = simulate(replace(model, model_card=card, osdi_path=binary), sweeps[:1],
                      executable=ngspice)
    original = baseline.curves[baseline.curves["curve_id"] == sweeps[0].curve_id]
    pd.testing.assert_frame_equal(result.curves, original, check_exact=True)
    assert card.read_bytes() == before
    assert sha256(binary.read_bytes()).hexdigest() == model.osdi_sha256


@pytest.mark.parametrize("parameters", [
    {"unknown": 1.0}, {"VOFF": float("nan")}, {"VOFF": 20.0}, {"U0": 0.0},
    {"U0": float("inf")}, {"voff": -2.0, "VOFF": -2.0},
])
def test_rejects_invalid_overrides(example, parameters):
    model, sweeps, _ = example
    with pytest.raises(ValueError):
        simulate(model, sweeps[:1], parameters=parameters, executable=sys.executable)


@pytest.mark.parametrize("step", [0.0, -0.1, 0.3, float("nan")])
def test_rejects_invalid_grid(example, step):
    model, _, _ = example
    with pytest.raises(ValueError):
        simulate(model, [DCSweep("bad", "output", 0.0, 0.0, 1.0, step)],
                 executable=sys.executable)


def test_missing_or_mismatched_inputs(example, tmp_path):
    model, sweeps, _ = example
    with pytest.raises(FileNotFoundError, match="missing.osdi"):
        simulate(replace(model, osdi_path=tmp_path / "missing.osdi"), sweeps[:1])
    with pytest.raises(FileNotFoundError, match="missing.model"):
        simulate(replace(model, model_card=tmp_path / "missing.model"), sweeps[:1])
    with pytest.raises(ValueError, match="SHA-256"):
        simulate(replace(model, osdi_sha256="0" * 64), sweeps[:1])
    with pytest.raises(FileNotFoundError, match="ngspice"):
        simulate(model, sweeps[:1], executable=tmp_path / "missing.exe")


def test_invalid_osdi_fails_in_ngspice(example, ngspice, tmp_path):
    model, sweeps, _ = example
    invalid = tmp_path / "invalid.osdi"
    invalid.write_bytes(b"invalid")
    with pytest.raises(SimulationError) as error:
        simulate(replace(model, osdi_path=invalid, osdi_sha256=None),
                 sweeps[:1], executable=ngspice)
    assert error.value.reason == "ngspice"


def test_timeout(example, monkeypatch):
    model, sweeps, _ = example

    def fail(command, *, timeout, **kwargs):
        raise subprocess.TimeoutExpired(command, timeout)

    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises(SimulationError) as error:
        simulate(model, sweeps[:1], executable=sys.executable, timeout_s=0.5)
    assert error.value.reason == "timeout"


@pytest.mark.parametrize("invalid_data", [
    None,
    "v-sweep vgs_v vds_v id_a\n-2 -2 0.05 0.01\n",
    "v-sweep vgs_v vds_v id_a\n-2 -2 0.05 0.01\n-1 -1 0.05 nan\n",
    "v-sweep vgs_v vds_v id_a\n-2 -2 0.1 0.01\n-1 -1 0.1 0.02\n",
])
def test_rejects_missing_short_nonfinite_or_wrong_bias_output(example, monkeypatch, invalid_data):
    model, _, _ = example

    def corrupt(command, *, cwd, **kwargs):
        if invalid_data is not None:
            (cwd / "curve_0.dat").write_text(invalid_data, encoding="ascii")
        return subprocess.CompletedProcess(command, 0, "ngspice-47 done", "")

    monkeypatch.setattr(subprocess, "run", corrupt)
    with pytest.raises(SimulationError) as error:
        simulate(model, [DCSweep("broken", "transfer", 0.05, -2.0, -1.0, 1.0)],
                 executable=sys.executable)
    assert error.value.reason == "output"


def test_export_and_refuse_overwrite(baseline, tmp_path):
    directory = tmp_path / "output"
    save_simulation(baseline, directory, "test_dc")
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    csv = directory / "curves.csv"
    assert manifest["files"]["curves.csv"]["sha256"] == sha256(csv.read_bytes()).hexdigest()
    pd.testing.assert_frame_equal(pd.read_csv(csv), baseline.curves, rtol=1e-13, atol=1e-20)
    assert (directory / "transfer.png").is_file()
    assert (directory / "output.png").is_file()
    with pytest.raises(FileExistsError):
        save_simulation(baseline, directory, "test_dc")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 权限继承测试。")
def test_public_output_inherits_parent_acl(tmp_path):
    identity = subprocess.check_output(["whoami.exe", "/user", "/fo", "csv", "/nh"], encoding="oem")
    account, sid = next(reader([identity.strip()]))
    parent = tmp_path / "publication"
    parent.mkdir()
    subprocess.run(["icacls.exe", str(parent), "/grant", f"*{sid}:(OI)(CI)(RX)"],
                   capture_output=True, check=True)

    published = parent / "run"
    with new_output(published) as staging:
        (staging / "curves.csv").write_text("id_a\n0\n", encoding="utf-8")

    for path in (published, published / "curves.csv"):
        acl = subprocess.check_output(["icacls.exe", str(path)], encoding="oem")
        assert f"{account.casefold()}:(i)" in acl.casefold()


def test_blind_export_only_publishes_fit(example, ngspice, tmp_path):
    model, sweeps, split = example
    workspace = tmp_path / "workspace"
    public_dir, evaluation_dir = workspace / "reference", tmp_path / "evaluation"
    truth_path = tmp_path / "input.json"
    truth_path.write_text('{"VOFF": -1.987654321, "U0": 0.17123456789}', encoding="utf-8")
    generate_reference(
        model, sweeps, split, dataset_id="blind_test", truth_file=truth_path,
        public_dir=public_dir, evaluation_dir=evaluation_dir, workspace=workspace,
        executable=ngspice, timeout_s=20,
    )
    public_text = (public_dir / "manifest.json").read_text(encoding="utf-8")
    public = json.loads(public_text)
    private = json.loads((evaluation_dir / "manifest.json").read_text(encoding="utf-8"))
    assert "active_parameters" not in public
    assert "model_card_sha256" not in public["model"]
    assert "-1.987654321" not in public_text
    assert len(public["curves"]) == 6 and all(scan["split"] == "fit" for scan in public["curves"])
    assert pd.read_csv(public_dir / "fit" / "curves.csv").shape == (1896, 5)
    assert pd.read_csv(evaluation_dir / "holdout" / "curves.csv").shape == (632, 5)
    assert len(private["excluded_holdout_points"]) == 5
    assert sorted(path.name for path in public_dir.iterdir()) == [
        "fit", "manifest.json", "output.png", "transfer.png",
    ]
    assert (evaluation_dir / "truth.json").is_file()
    assert (evaluation_dir / "ngspice.log").is_file()


def test_rejects_truth_in_workspace(example, tmp_path):
    model, sweeps, split = example
    with pytest.raises(ValueError, match="工作区"):
        generate_reference(
            model, sweeps, split, dataset_id="blind_test", truth_file=tmp_path / "truth.json",
            public_dir=tmp_path / "public", evaluation_dir=tmp_path.parent / "private",
            workspace=tmp_path, executable=sys.executable, timeout_s=1,
        )
