# ASM-HEMT 101.4.0 参数知识

## 证据范围

- Si2 的下载申请表列出 ASM-HEMT v101.4.0，提交表单后通过邮件接收有时效的链接。本阶段核验了获取途径，尚未取得 CMC 同版技术手册和原始发布包。CMC 主席的 2023 年度报告将该版本列为当年 5 月 2 日发布。[Si2 下载申请表](https://si2.org/cmc-standard-models/#standard-cmc-model-download-request-form) [CMC 年度报告第 4 页](https://www.mos-ak.org/silicon_valley_2023/presentations/Lee_CMC_MOS-AK_Silicon_Valley_2023.pdf#page=4)
- 下表采用 VA-Models 固定提交中的 `asmhemt.va`。源码文件头标注 101.4.0，`Changelog` 记载其 Si2 来源及工作点量与头文件调整。14 项均有同名小写模型参数声明。本机 ngspice 安装目录中的 `asmhemt.osdi` 仍需确认源码、编译产物和项目模型卡的对应关系。[源文件头](https://github.com/dwarning/VA-Models/blob/f04299a330591a591f309f4be1e208f83883ba2a/code/ASMHEMT/vacode/asmhemt.va#L1-L21) [移植变更记录](https://github.com/dwarning/VA-Models/blob/f04299a330591a591f309f4be1e208f83883ba2a/code/ASMHEMT/vacode/Changelog)
- IIT Kanpur 的 101.0.0 手册可读。§3 提供物理背景，§4.2–4.3 提供旧版参数表，§5.1 提供 DC 曲线选择和人工提取顺序的依据。旧版手册中 `RDSMOD` 的默认值为 1，公开 101.4.0 副本声明为 0。Martinez 等在同版器件拟合工作中引用了 2023 年技术手册，其数据与取值范围属于该项实验。[开发者 101.0.0 手册](https://iitk.ac.in/asm/asm_package/ASMHEMT101.0.0_Manual.pdf) [Martinez 等的论文及参考文献第 21 条](https://web.stanford.edu/~boyd/papers/pdf/compact_model_parameter_extraction.pdf)

## 14 个候选参数

单位、默认值和区间来自公开副本的参数声明。`空` 表示源码 `units` 属性为空字符串。区间端点按声明宏展开，实际模型卡可覆盖默认值。末列是依据源码关系及旧版手册 §5.1 拟选的偏置窗口，灵敏度尚无本项目数据验证。核心沟道参数进入主体电流计算，接触参数的显式开关见表后说明。[声明宏](https://github.com/dwarning/VA-Models/blob/f04299a330591a591f309f4be1e208f83883ba2a/code/ASMHEMT/vacode/asmhemt.va#L57-L73) [核心参数声明](https://github.com/dwarning/VA-Models/blob/f04299a330591a591f309f4be1e208f83883ba2a/code/ASMHEMT/vacode/asmhemt.va#L462-L487) [接触参数声明](https://github.com/dwarning/VA-Models/blob/f04299a330591a591f309f4be1e208f83883ba2a/code/ASMHEMT/vacode/asmhemt.va#L492-L515)

| 候选 | 声明单位 | 默认值 | 声明区间 | 源码作用及关联 | 拟验证 DC 曲线与偏置区 |
| --- | --- | ---: | --- | --- | --- |
| `VOFF` | V | −2.0 | [−100, 5] | 截止电压基准，进入 `Voff_dibl_temp` 和栅过驱动计算。与 `ETA0`、`VDSCALE` 的漏压修正共享这一作用项。 | 低 VDS 转移曲线的导通起始和近阈值区，结合高 VDS 比较位移。 |
| `NFACTOR` | 空 | 0.5 | [0, ∞) | 亚阈值斜率基项，和 `CDSCD` 项共同修正 `Vtv`。 | 低 VDS 转移曲线的对数亚阈值段，避开电流下限或其他漏电主导段。 |
| `U0` | m²/(V·s) | 0.170 | [0, ∞) | 低场迁移率基值，按 `UTE` 作温度修正，与 `UA`、`UB` 共同形成有效迁移率，与 `VSAT` 一同决定饱和电压。 | 低 VDS 转移曲线的导通区，并用高 VDS 曲线检查和速度饱和项的耦合。 |
| `UA` | V⁻¹ | 0 | [0, ∞) | 有效垂直场相关迁移率退化的一阶系数，和 `UB` 共用分母。 | 低 VDS 导通区，比较多个栅过驱动下的曲线形状。 |
| `UB` | V⁻² | 0 | [0, ∞) | 有效垂直场相关迁移率退化的二阶系数，与 `U0`、`UA` 共作用。 | 低 VDS 转移曲线中跨度足够的导通区，重点检查较高栅过驱动。 |
| `RSC` | Ω·m | 1.0e−4 | [0, ∞) | 源端宽度归一化接触电阻，除以总栅宽后与源侧接入区项相加。 | 多 VGS 输出曲线的低 VDS 导通段和高电流转移段，待验证能否与 `RDC` 及接入区项区分。 |
| `RDC` | Ω·m | 1.0e−4 | [0, ∞) | 漏端宽度归一化接触电阻，除以总栅宽后与漏侧接入区项相加。 | 多 VGS 输出曲线的低 VDS 导通段和高电流转移段，待验证能否与 `RSC` 及接入区项区分。 |
| `VSAT` | m/s | 1.9e5 | [1.0e3, ∞) | 沟道载流子饱和速度，与有效迁移率构成饱和场，并通过 `Vdsat` 影响 `Vdeff`。 | 高 VDS 转移曲线的导通区和输出曲线的饱和拐点附近。 |
| `ETA0` | 空 | 1.0e−9 | [0, ∞) | DIBL 系数，和 `VDSCALE` 共同修正截止电压。 | 多 VDS 转移曲线的近阈值位移，覆盖低漏压和较高漏压。 |
| `CDSCD` | 空 | 1.0e−3 | [0, ∞) | 亚阈值斜率修正中的漏压项系数，与 `NFACTOR` 共作用于 `Vtv`。 | 多 VDS 转移曲线的对数亚阈值段，比较斜率随漏压的变化。 |
| `LAMBDA` | V⁻¹ | 0 | [0, ∞) | 沟道长度调制系数，电导乘子含 `Vdsx − Vdeff`，通过 `Vdeff` 关联 `DELTA` 和 `VSAT`。 | 多 VGS 输出曲线的饱和区斜率。 |
| `THESAT` | V⁻² | 1 | [1, ∞) | 内禀电流中的速度饱和校正系数，和源漏表面势差共同进入电导的分母。 | 高 VDS 转移曲线的导通区和多 VGS 输出曲线接近饱和的区段，与 `VSAT` 联查。 |
| `VDSCALE` | V | 5 | (0, ∞) | DIBL 项中的漏压尺度，作用幅度随 `ETA0` 及同项修正而变。 | 多 VDS 近阈值转移曲线，取可用偏置覆盖尺度两侧或过渡附近。 |
| `DELTA` | 空 | 2 | [2, ∞) | `Vdeff` 平滑式的指数，与 `Vdsat` 一起决定线性区到饱和区的过渡。 | 多 VGS 输出曲线的拐点及两侧。 |

`NFACTOR`、`ETA0`、`DELTA` 的空单位可由其参与的公式推断为无量纲。`UA`、`UB`、`THESAT` 的声明单位以及 `CDSCD` 的空单位需用同版手册和公式量纲复核。知识库先保留声明原文与公式位置，单位未确认的字段保留待核状态。`U0` 的声明区间包含零，饱和场计算含有效迁移率的倒数，数值可用域还需验证。有限优化区间待模型卡、器件先验与目标 DC 偏置域确定。[有效迁移率及饱和电压](https://github.com/dwarning/VA-Models/blob/f04299a330591a591f309f4be1e208f83883ba2a/code/ASMHEMT/vacode/asmhemt.va#L173-L184) [内禀电流宏](https://github.com/dwarning/VA-Models/blob/f04299a330591a591f309f4be1e208f83883ba2a/code/ASMHEMT/vacode/asmhemt.va#L239-L248) [斜率、DIBL 与表面势调用](https://github.com/dwarning/VA-Models/blob/f04299a330591a591f309f4be1e208f83883ba2a/code/ASMHEMT/vacode/asmhemt.va#L970-L996)

## 启用条件与提取约束

- `RSC`、`RDC` 在公开副本的 `RDSMOD=1` 分支生效。接触项分别通过 `KRSC`、`KRDC` 随温度修正，再除以总栅宽 `W × NF`。接入区长度、迁移率和载流子密度也影响端电阻，拟合时冻结或记录这些参数，并检查参考数据与模型卡的开关一致性。`RDSMOD=0` 的数据集将这两项设为固定。[接触电阻及开关分支](https://github.com/dwarning/VA-Models/blob/f04299a330591a591f309f4be1e208f83883ba2a/code/ASMHEMT/vacode/asmhemt.va#L1052-L1112)
- `NFACTOR`、`CDSCD` 在单一内禀 `Vdsx` 上只提供斜率修正的一个组合。DIBL 系数近零时 `VDSCALE` 的作用随之变弱，单一漏压也难以解释两个 DIBL 参数的共同影响。以上是源码关系的推论，参数分开恢复的能力需由后续数据检验。[内禀偏置和温度](https://github.com/dwarning/VA-Models/blob/f04299a330591a591f309f4be1e208f83883ba2a/code/ASMHEMT/vacode/asmhemt.va#L862-L878) [斜率和 DIBL 公式](https://github.com/dwarning/VA-Models/blob/f04299a330591a591f309f4be1e208f83883ba2a/code/ASMHEMT/vacode/asmhemt.va#L970-L988)
- 首批等温、无陷阱合成数据的暂定开关为 `SHMOD=0`、`TRAPMOD=0`，由实际模型和端口连接验证。每个数据集固定并记录 `TEMP`、`TNOM`、`DTEMP`、几何参数、`RDSMOD`、`GATEMOD`、场板及其快速计算开关。公开副本的 `SHMOD` 默认值是 1，需显式检查。已有参考数据按原配置留存。[自热与陷阱声明](https://github.com/dwarning/VA-Models/blob/f04299a330591a591f309f4be1e208f83883ba2a/code/ASMHEMT/vacode/asmhemt.va#L488-L539) [场板开关声明](https://github.com/dwarning/VA-Models/blob/f04299a330591a591f309f4be1e208f83883ba2a/code/ASMHEMT/vacode/asmhemt.va#L591-L600) [自热分支](https://github.com/dwarning/VA-Models/blob/f04299a330591a591f309f4be1e208f83883ba2a/code/ASMHEMT/vacode/asmhemt.va#L2050-L2057)

## 知识记录与核实流程

| 记录 | 最小字段与用途 |
| --- | --- |
| 参数 | 按 `model_version`、`source_revision`、`name` 定位。保存 `spice_name`、物理含义、`declared_unit`、已确认单位、`declared_default`、`declared_range`（含开闭端点）、`effective_when`、适用曲线和偏置窗口。模型卡取值和实验的有限 `fit_bounds` 在各自配置中记录出处。 |
| 关系 | 保存主语、谓词、宾语及适用条件。`RSC` 依赖 `RDSMOD=1` 属于启用规则（`requires`）。`ETA0` 与 `VDSCALE` 共用 DIBL 项属于公式耦合（`coupled_with`）。曲线影响（`affects`）和提取先后（`precedes`）以带条件的证据记录。 |
| 证据 | 逐条声明或关系记录 `document_id`、`chunk_id`、版本、提交或文件哈希、章节或源码行、`status`。状态可表示公开副本已核、本地待核、项目已核或冲突。保留不同版本及冲突记录，声明和实测观察附各自出处。 |

1. 取得与项目 OSDI 对应的 101.4.0 源码和手册，记录来源、SHA-256、编译器与构建来源、模型类型、端口顺序和模型卡。逐项比对参数宏及启用分支，以当前公开副本提供交叉核对的依据。二进制版本及加载列入 Phase 1 核实。 [复现计划](reproduction_plan.md)
2. 用源码调用路径和同版手册交叉核对单位、默认值、合法区间和适用开关，保留技术冲突及未核字段。模型卡固定项和计划目标应能追到有效版本及启用条件。提取顺序需关联证据和适用场景，写入规划候选路径的依据。
3. 优化器使用经审核的参数名、单位、开关及有限边界。按数据协议登记敏感偏置窗口。合成盲测真实参数仅由独立评估模块读取，知识记录使用公开来源和经审核的实验先验。 [数据集设计](dataset_design.md)
