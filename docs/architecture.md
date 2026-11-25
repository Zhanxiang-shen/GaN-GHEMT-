# 模块架构与接口

当前包为 `src/a_parameter/`。下列接口均为设计，按阶段在同一个包内引入。NumPy、Pandas、SciPy、Matplotlib 和 Pytest 已在项目虚拟环境验证可导入。Pydantic、LangGraph、Milvus 客户端、NetworkX、Embedding 和 LLM 接入留至各自阶段。 [复现路线](reproduction_plan.md)

## 数据流

```mermaid
flowchart LR
    docs["同版本模型与提取资料"] --> rag["Dynamic RAG 和知识图谱"]
    rag --> planner["LLM 分解、候选路径和评分"]
    task["用户任务"] --> planner
    planner --> agent["LangGraph 状态执行"]
    agent --> optimizer["SciPy 参数优化"]
    optimizer --> sim["ngspice 与 ASM-HEMT OSDI"]
    sim --> loss["曲线对齐与误差"]
    fit["拟合参考曲线"] --> loss
    loss --> optimizer
    optimizer --> agent
    agent --> result["参数、误差与终止原因"]
    result --> evaluation["独立评估"]
    holdout["留出曲线与私有真值"] --> evaluation
```

## 接口与约定

| 模块（阶段） | 拟定调用 | 输入、输出与失败约定 |
| --- | --- | --- |
| 数据（1） | `load_dataset(manifest) → Dataset` | 校验模型与器件配置、曲线键、单位、有穷数据和扫描网格，返回曲线及来源标识。运行端仅取得拟合分区和公开配置。 |
| 仿真（1） | `simulate(request, budget) → SimulationResult` | `SimulationRequest` 包含模型卡、器件配置和完整扫描定义。返回与参考表同结构的曲线、请求标识、耗时和日志，区分网格校验、模型装载、进程超时、求解失败和输出不全。参数覆盖及预算接入 Phase 2。 |
| 误差与优化（2） | `evaluate(predicted, reference) → FitMetrics`<br>`optimize(stage, parameters, fit_data, budget) → OptimizationResult` | 按曲线和偏置键对齐后计算误差。阶段指定允许修改的参数及拟合曲线或偏置窗口，其他参数从当前快照取得。返回有效候选、误差、消耗和终止原因。各基线调用同一工具。 |
| 知识（3–5） | `ingest(documents) → UpdateReport`<br>`retrieve(task) → KnowledgeBundle` | 返回适用版本和场景下的证据、依赖、约束及顺序建议。每条断言可回溯到语义块和文档修订。更新报告记录受影响条目、未决冲突及发布的知识版本。 |
| 规划（6） | `plan(task, knowledge, fit_catalog) → PlanningResult` | `TaskRequest` 包含用户任务、目标及配置标识，`fit_catalog` 为可用拟合曲线目录。返回候选分阶段路径、结构化依据与分数，以及有效最高分路径或失败原因。 |
| 执行（7） | `run(plan, fit_data, initial_parameters, limits) → RunResult` | 消费固定知识版本的已校验计划，通过 LangGraph 管理优化与评估。返回可用参数、曲线误差、阶段轨迹、仿真计数和终止状态。 |
| 独立评估（2、8） | `evaluate_run(result, evaluation_case) → EvaluationReport` | 运行结束后读取留出曲线，合成盲测另读私有真值。计算留出误差、适用的参数恢复误差和预算统计。Phase 2 支持数值基线核验，Phase 8 复用同一接口进行对照。 |

`ModelConfig` 记录 OSDI 和网表的身份、器件参数与开关。`ParameterSpec` 记录具体模型版本、大小写映射、模型或实例作用域、单位、合法域和适用条件。`StageSpec` 记录参数子集、曲线 ID 与可选偏置窗口、先行阶段、停止阈值与证据 ID。优化边界与阶段预算来自实验配置。 [参数知识](asm_hemt_parameters.md) · [曲线数据](dataset_design.md)

仿真接口封装控制台调用、输出规范化与错误检查。以批处理调用 `ngspice_con.exe`，在解析电路前显式加载已确认的 OSDI，记录日志、错误和扫描完成情况。Phase 2 加入数值覆盖，参数经合法名、作用域、边界和开关校验后写入独立运行目录的网表副本。优化器通过同一接口取得曲线。 [ngspice 47 手册第 9.3 节与第 13.5.57 节](https://ngspice.sourceforge.io/docs/ngspice-47-manual.pdf)

## 知识更新与检索

1. 用文档 ID、来源修订与位置标识语义块。分块保留公式、适用条件和参数表行的上下文。向量索引绑定 Embedding 版本并保存文档与块的正反映射。
2. LLM 多轮抽取实体、关系与出处，校验后形成局部图。候选实体按模型版本和类型缩小范围，再以余弦相似度比较。工程定义为 `s(a,b) = (a·b)/(‖a‖₂ ‖b‖₂)`，向量须非零。`s > τ` 触发 LLM 属性融合与冲突判断，`s ≤ τ` 走独立实体分支。`τ` 在 Phase 5 用有标注的小样例确定。
3. 同一条件下的冲突保留来源及待复核状态，不同适用条件可并存。增量更新只处理新增或修订的文档与受影响的索引和图谱，验证成功后发布知识版本。同版本重复导入应幂等。
4. 用语义召回定位语义块及图谱种子，从型号和条件适用的相邻关系补充证据，再回到原文。已核验、条件适用的约束可以校验计划。待复核关系用于提示缺失证据。

## 规划与执行

规划器以总体任务为根，LLM 按已有阶段前缀提出下一阶段的参数组、曲线与简短依据，展开成有限候选树。先剔除缺目标、参数或曲线不合法、违反已核实的硬约束或先行关系的路径。对其余完整路径采用项目评分 `S = w_dep·D + w_prior·P`。`D` 是满足的适用顺序建议比例，`P` 是与适用的参数—曲线先验一致的目标参数比例。各项按任务固定的证据集合归一化，缺证据的项对候选同分。候选数、深度、权重和固定并列顺序在 Phase 6 记录。有效路径为空时输出失败原因。

执行状态保存阶段索引、当前参数快照、对应曲线误差、已消耗仿真预算、轮次和最近故障。每轮将阶段交给 SciPy，取得有效拟合结果后检查阈值。阶段达标时提交参数并推进，超阈值且额度充足时继续。本次拟合全量曲线上的误差决定最终是否收敛。迭代或进程调用达到上限时输出对应终止原因，模型装载或配置错误直接终止。若有可用的全拟合曲线结果，同时返回全量误差最小的参数快照。

预算在仿真进程启动尝试前扣除，包括失败、超时及数值差分触发的调用。每次记录请求曲线和点数，使用统一的预算计数与终止规则。上线前分别通过真实仿真接口的烟测和各模块接口测试。规划与状态路由可用固定输入和测试替身验证，真实曲线验收使用 ASM-HEMT/ngspice。 [阶段验收](reproduction_plan.md) · [预算和指标](experiment_design.md)
