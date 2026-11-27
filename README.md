# RF_Parameter_Agent

本项目复现《A Parameter Extraction Method for RF Transistors Based on AI Agent》公开的参数提取流程，并迁移到 ASM-HEMT 101.4.0 与 ngspice。当前范围为 DC 转移和输出特性。方法由三部分协作完成。Dynamic RAG 增量维护可追溯器件知识，LLM 生成并评估分阶段提取路径，状态模块控制 SciPy 优化与 ngspice 仿真闭环。 [论文分析](docs/paper_analysis.md)

## 进度

**已完成 Phase 2 传统数值优化的公开算例验收。** Phase 1 已验证 ASM-HEMT 101.4.0 与 ngspice 47 的多偏置 DC 接口。Phase 2 使用 Phase 1 的公开拟合集完成 VOFF/U0 联合拟合，生成可复查的误差、调用记录及前后曲线。项目自有器件的模型卡、网表和参考曲线待提供。后续阶段须由用户确认。 [Phase 0 复现路线](docs/reproduction_plan.md)

## 现有资产

| 项目 | 实际检查结果 |
| --- | --- |
| 仓库 | `docs/` 保留论文及 Phase 0 设计。`examples/` 提供用于验收的公开算例模型卡和扫描配置。 |
| Python 环境 | Windows 项目 `.venv` 为 CPython 3.11.18。PATH 上的 `python` 是 Anaconda 3.10.9，项目检查使用 `.venv\Scripts\python.exe`。现有 uv 为 0.13.7，Git 为 2.55.0.windows.2。 |
| 可复用 Python 依赖 | 已验证 NumPy 2.4.6、Pandas 3.1.1、SciPy 1.17.1、Matplotlib 3.11.2 与 Pytest 9.2.0 可导入。Agent 依赖按后续阶段引入。 |
| ngspice | 用 `D:\soft\Spice64\bin\ngspice_con.exe` 47 运行批处理，日志显示直接求解器为 SPARSE 1.3。 |
| 本机安装的 OSDI | `D:\soft\Spice64\lib\ngspice\asmhemt.osdi` 已通过加载烟测，SHA-256 为 `7BE080F3074A85E65B92B515ABA48FC8685D8EFC2CCCFCEDB7A2BD63EE8FC8C6`，具体版本与构建来源待核。 |
| 验收使用的 OSDI | `models/va-models-v2.2/asmhemt.osdi` 来自 VA-Models v2.2 的 Windows 预编译发布件，源文件头标注 101.4.0。模型 SHA-256 为 `5d18305037794301530bcbb90e225dea6aa1df046fc411a904a0c28959db1c27`。 |

验收复用上游 `nfet` 样例的模型类型、端口与漏极电流定义。几何采用同版本源码给出的 `L=0.25 µm`、单指宽 `W=200 µm` 和 `NF=1`，固定 `TEMP=TNOM=27 °C`。模型卡显式设置 `SHMOD=0`、`TRAPMOD=0`，栅偏与漏偏在独立源上施加，源、体和热端接地。 [VA-Models v2.2 发布](https://github.com/dwarning/VA-Models/releases/tag/v2.2) · [101.4.0 源文件](https://github.com/dwarning/VA-Models/blob/v2.2/code/ASMHEMT/vacode/asmhemt.va) · [上游网表](https://github.com/dwarning/VA-Models/blob/v2.2/examples/ASMHEMT/nfet_id_vd_vg.sp)

## Phase 1 运行

在仓库根目录使用现有 Python 虚拟环境。命令应指定新的输出目录。`--voff` 的单位为 V，`--u0` 的单位为 m²/(V·s)。下例为接口覆盖测试取值。

```powershell
& '.\.venv\Scripts\python.exe' -B -m a_parameter.cli simulate '.\examples\asmhemt_dc.json' --out '.\outputs\phase1\trial' --ngspice 'D:\soft\Spice64\bin\ngspice_con.exe' --voff -1.95 --u0 0.18
& '.\.venv\Scripts\python.exe' -B -m pytest -q -p no:cacheprovider
```

Python 入口为 `a_parameter.simulation.simulate(model, sweeps, parameters=..., executable=...)`。`ModelConfig` 指定 OSDI、单条 `.model … asmhemt` 模型卡及器件设置，`DCSweep` 指定曲线类型、固定电压和规则扫描网格。接口在临时目录复制输入并建网表，调用 ngspice 批处理，使用 `altermod` 写入 VOFF/U0 并核对读回，使用 `wrdata` 提取外端偏置及 `-i(vd)`。检查模型哈希、步长、点数、网格和有限数据后才返回结果。普通仿真保存 CSV、JSON 清单、曲线图和 ngspice 日志。 [算例配置](examples/asmhemt_dc.json) · [仿真接口](src/a_parameter/simulation.py) · [ngspice 47 手册](https://ngspice.sourceforge.io/docs/ngspice-47-manual.pdf)

如需用自有器件，提供该器件的模型卡、OSDI 来源和允许偏置，将算例 JSON 中的路径、尺寸、温度和扫描定义替换为核实后的值。第一版接口适用源、体、热端接地的等温 DC 接线，模型卡支持 SPICE `+` 续行。

**独立生成合成参考。** 评估侧在仓库之外准备只包含 `VOFF` 和 `U0` 数值的 UTF-8 JSON。为 `$phase1TruthFile` 和 `$phase1EvaluationDir` 指定该真值文件及新的评估目录，再运行下列命令。

```powershell
& '.\.venv\Scripts\python.exe' -B -m a_parameter.cli reference '.\examples\asmhemt_dc.json' --out '.\outputs\phase1\reference_next' --truth-file $phase1TruthFile --evaluation-dir $phase1EvaluationDir
```

公开发布目录包含拟合曲线、公开清单及拟合曲线图。评估目录保管真值、模型读回、完整日志和留出曲线。后续运行侧的数据入口只挂载公开发布目录。完整留出曲线按原始点表保存，与拟合集重复的偏置在评估清单中标记，供后续评分排除。 [数据协议](docs/dataset_design.md) · [独立生成入口](src/a_parameter/reference.py)

## Phase 1 实测与验证

已生成一套公开算例的合成参考。两项盲测真值来自经实际读回和扫描验证的测试设置之间，其他设置保持算例配置。转移扫描沿用上游的 `VGS=-3…3 V`、步长 `0.01 V`，加入低漏压 `0.05 V` 及中间漏压。输出扫描取上游漏压范围的 `0…3 V`、步长 `0.1 V`。 [低漏压选取依据](https://iitk.ac.in/asm/asm_package/ASMHEMT101.0.0_Manual.pdf#page=41)

| 公开拟合曲线 | 固定偏置 (V) | 每条点数 | 扫描终点的漏极电流 (mA) |
| --- | --- | --- | --- |
| 转移 `ID–VGS` | `VDS` 为 0.05、1、3 | 601 | 106.17、847.21、915.66 |
| 输出 `ID–VDS` | `VGS` 为 −1、0、1 | 31 | 108.66、289.81、490.93 |

公开拟合集 6 条、1,896 点。独立评估集 2 条、632 点，其中 5 个偏置与拟合集重合。相同真值和扫描重跑，两份曲线表的 SHA-256 均一致。Pytest **26 项通过**，覆盖独立网表的转移与输出对照、逐点重复性、参数覆盖、异常处理、输出导出及盲测隔离。 [曲线 CSV](outputs/phase1/reference/fit/curves.csv) · [公开清单](outputs/phase1/reference/manifest.json) · [转移曲线](outputs/phase1/reference/transfer.png) · [输出曲线](outputs/phase1/reference/output.png) · [测试](tests/test_simulation.py)

## Phase 2 联合拟合与验收

`a_parameter.optimization.optimize(model, sweeps, reference, initial_parameters, bounds, max_simulations=...)` 是独立的 Python 入口。初值映射的键决定目标参数，可另传 `fixed_parameters`。初值、固定值及边界共用 Phase 1 的参数校验。CLI 通过 `load_fit_dataset()` 读取公开清单及经过 SHA-256 校验的 `fit/curves.csv`，按清单所列的拟合扫描调用 `optimize()`。真值和留出曲线由独立评估端保管。 [拟合数据入口](src/a_parameter/fit_data.py) · [优化接口](src/a_parameter/optimization.py)

`optimize()` 调用 SciPy `least_squares`，多参数采用有界 TRF，单参数使用 Dogbox，两者均配置 `tr_solver="lsmr"`。目标函数用已有 `simulate()` 获取新参数点的曲线，按 `(curve_id, point_index)` 对齐并校验外端电压。对曲线 `c`，逐点残差为 `(I_sim - I_ref) / (s_c · sqrt(C · n_c))`，其中 `s_c = max(max(abs(I_ref)), I_floor)`，`n_c` 为该曲线点数，`C` 为参与拟合的曲线数。残差的二范数为 NRMSE，各曲线等权。默认 `I_floor = 1e-12 A`。 [残差定义](docs/experiment_design.md#指标) · [SciPy least_squares](https://docs.scipy.org/doc/scipy/reference/generated/scipy.optimize.least_squares.html)

预算按进入 `simulate()` 的调用尝试计数，包含初始仿真、数值差分及失败调用。同一轮求解可以复用与初值完全相同的成功评估。收敛要求 SciPy 成功停止且最佳有效 NRMSE 达到配置阈值。预算耗尽时返回已计算的最佳点，并标记 `budget_exhausted`。仿真或对齐失败时，失败调用的误差为空，结果标记 `simulation_failed`，最终参数、误差及对比曲线为空。

公开实验使用三个转移偏置与三个输出偏置，共 1,896 点。初值和搜索边界是围绕公开模型名义值设定的实验配置，单位与模型声明一致。 [参数证据](docs/asm_hemt_parameters.md) · [实验配置](examples/asmhemt_fit.json)

| 参数 | 初值 | 搜索边界 | 拟合值 |
| --- | ---: | --- | ---: |
| VOFF (V) | −2.20 | [−2.50, −1.50] | −1.98368972 |
| U0 (m²/(V·s)) | 0.150 | [0.10, 0.25] | 0.17312573 |

| 公开拟合集指标 | 初始 | 拟合后 |
| --- | ---: | ---: |
| NRMSE | 9.0617e−2 | 3.3326e−10 |
| RMSE (A) | 1.3005e−2 | 1.2579e−10 |

此次运行耗时约 **1.65 秒**，使用 **18/60 次仿真调用**，满足 `NRMSE ≤ 1e-6` 并以 `gtol` 收敛。Pytest **47 项通过**，包含 Phase 1 的 26 项和 Phase 2 的 21 项。产物包括结构化结果、逐次调用记录、逐点前后对比及两类曲线图。 [优化结果](outputs/phase2/joint_fit/optimization.json) · [调用记录](outputs/phase2/joint_fit/history.csv) · [对比 CSV](outputs/phase2/joint_fit/comparison.csv) · [转移对比](outputs/phase2/joint_fit/transfer.png) · [输出对比](outputs/phase2/joint_fit/output.png)

在项目根目录执行人工验收，输出使用新目录。

```powershell
& '.\.venv\Scripts\python.exe' -B -m pytest tests -q -p no:cacheprovider
$phase2Run = Join-Path '.\outputs\phase2' ('acceptance_' + [guid]::NewGuid().ToString('N'))
& '.\.venv\Scripts\python.exe' -B -m a_parameter.cli optimize '.\examples\asmhemt_dc.json' --reference '.\outputs\phase1\reference' --settings '.\examples\asmhemt_fit.json' --out $phase2Run --ngspice 'D:\soft\Spice64\bin\ngspice_con.exe'
Get-Content -Encoding UTF8 -Raw -LiteralPath (Join-Path $phase2Run 'optimization.json')
```

通过标准为测试全部通过、`converged=true`、`final_error.nrmse ≤ 1e-6`，且 `simulation_calls ≤ 60`。`comparison.csv` 应有 1,896 个对齐点，图中优化后实线应与参考点重合。

## 文档

| 入口 | 内容 |
| --- | --- |
| [论文方法分析](docs/paper_analysis.md) | 第二节 A/B、图表、公开机制与工程差异 |
| [模块架构](docs/architecture.md) | 模块接口、数据流、知识更新、规划与状态 |
| [ASM-HEMT 参数知识](docs/asm_hemt_parameters.md) | 14 项参数、来源、启用条件及待核信息 |
| [DC 参考数据](docs/dataset_design.md) | 曲线族、数据格式、元数据和真值隔离 |
| [分阶段计划](docs/reproduction_plan.md) | Phase 0–9、Phase 1 步骤与验收、缺失资产 |
| [实验协议](docs/experiment_design.md) | 基线、消融、仿真预算与指标定义 |
| [开发约束](CLAUDE.md) | 阶段确认、记录要求及资料保护 |
