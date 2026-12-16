---
name: multistep-scientific-data-analysis
description: >-
  当科研任务要求把 CSV、JSON 或 SQLite 原始表实际完成导入、字段/单位对齐、缺失/重复/异常清洗、描述与推断统计、可视化和可复核报告时触发；尤其适用于需要检查点、失败恢复、行级溯源和报告数字自动回填的多步骤数据分析。也可用于 Concrete 强度回归、Iris/Wine 分组比较等同构表格任务，但必须先读实际数据字典与题目。邻近但不触发：只解释统计概念而不运行数据、纯文本/论文总结、图像或分子结构分析、需要联网检索的文献题、只做单张图而无数据质量/报告要求、时间序列/重复测量/生存分析等本流程未声明支持的专门设计。
---

# 多步骤科研数据分析

## 目标与硬性顺序

本 Skill 是**可执行流水线**，不是流程建议。默认只使用实际输入和 Python 科学栈；不得依据文件名或领域标签编造数据、单位、分组或正式答案。

1. 读取 `/input/case.json`、`/input/task.md`、实际材料、数据字典和 `/input/output_contract.json`（若存在；否则读取 case 中的 `output_contract`）。记录 `case_id`、题目要求的表/字段/设计、全部契约字段。
2. 盘点实际 CSV/JSON/SQLite；SQLite 只读连接，确认表、查询、字段和行定位。不要用任务书中的标签代替材料。
3. 按下方计划规范在 `/app/work/analysis_plan.input.json` 写配置。字段映射、单位、清洗优先级、分析设计须和题目一致；无单位就写 `unspecified`，不能猜。
4. 在 `/app/work` 运行五段流水线，最终写 `/app/output`。后续阶段只消费上游通过检查的 artifact 和 manifest；不得手工修改中间表、报告数字或图形数据。
5. 检查 `result.json`、`consistency.json`、`checklist.json` 和契约字段。失败或部分完成也保留真实状态、来源、不确定性和变化记录。

## 最小调用

```bash
python /skills/weekly-skill/scripts/pipeline.py \
  --case /input/case.json --task /input/task.md --materials /input \
  --plan /app/work/analysis_plan.input.json \
  --work /app/work --output /app/output
```

依赖：Python 3.10+、numpy、pandas、scipy、matplotlib；无网络、无个人绝对路径、无隐藏服务。所有路径都可由参数替换。任一阶段失败退出非零；成功为 0，推断部分完成为 3，阶段/输入失败为 2，无法写最终结果时为 4。

只有在**唯一无歧义数据源**且能可靠自动识别设计时才可省略 `--plan`。自动规则仅作启动：类别字段或 class/target/species/group/cultivar/wine/label/category 可识别为分组；无分组且字段名含 strength 时识别为 OLS 回归；否则只做描述。正式案例优先按 task/数据字典写显式计划，并检查 `statistics.json:resolved_design`。其中 `design_origin=auto|explicit` 保留设计来源；自动设计会同时出现在统计警告和报告人工确认项中。

## 分析计划

从 `assets/analysis_plan.example.json` 复制，不要改模板。核心结构：

- `source`：`type=csv|json|sqlite`、相对 materials 的 `path`；SQLite 给 `table` 或只读 `query`。CSV 可给 `encodings`，默认依次尝试 UTF-8-SIG、UTF-8、GB18030，解码尝试会记录，绝不替换错误字节。
- `fields`：以规范字段名为键；`source` 为原字段，`dtype=auto|float|int|string|category`，`unit_in/unit_out/factor/offset` 显式。换算公式为 `输出=输入*factor+offset`；CSV/JSON 数值字面值与换算先按 Decimal 解析/计算，最后只做一次显式 float64 边界转换，统计读取清洗表使用 round-trip 解析，避免长小数被二次浮点转换静默损坏。不同单位但未给换算规则会失败。显式类型的非法值默认 `TYPE_MISMATCH`，只有明确设 `on_type_error=to_missing` 才转缺失并逐格记录；整数在转换前检查有符号 Int64 上下界，越界给带源行/原值的 `INTEGER_OUT_OF_RANGE`。
- `cleaning`：`missing_tokens` 不含数值 0；`required`；`missing_policy=retain|drop_required|median`；`non_finite_policy=error|to_missing`（默认 `error`）；`duplicate_policy=flag|drop_exact|error`；`outlier_policy=flag|exclude`。中位数填补与 IQR 分位数使用同一稳定线性插值；原始 IQR/fence 不可表示时在共同缩放域比较，不能用 Infinity fence 冒充有效计算。NaN、+Infinity/-Infinity（含常见文本拼写）在导入序列化前逐格审计；`error` 在清洗边界以 `NON_FINITE` 拒绝，`to_missing` 仅在显式选择后转缺失并记录源行、定位器、原值与类别。普通 SQL/JSON null 仍是缺失，不与 NaN 混淆。默认只标记、不静默删除。精确重复按全部分析列判断，排除内部溯源列。
- `analysis`：`kind=group` 时给 `group` 和 `outcomes`；`kind=regression` 时给连续 `outcome` 和 `predictors`；`kind=descriptive` 不做虚构推断。`alpha` 默认 0.05，`confidence_level=1-alpha` 贯穿均值 t CI、Welch 均值差 CI、Hedges g 正态近似 CI、bootstrap/回归 CI 以及报告表头、方法文字、图例和 `figures.json`；例如 `alpha=.20` 全部给 80% CI，不使用固定 1.96 或 95%。`bootstrap_resamples` 默认 300，随机种子由字段/设计稳定派生。Levene 分支选择采用 `p<alpha`，等于 alpha 不触发方差不等分支。
- `report.label`：开发示例必须写“合成示例 / SYNTHETIC EXAMPLE”；正式运行不能写成平台成绩。

## 五段检查点（不可跳步）

| 阶段 | 实际输入 → 实际输出 | 通过检查与证据 |
|---|---|---|
| 1 导入 | 原始 CSV/JSON/SQLite → `01_import/imported_raw.csv`、原始快照、`import_schema.json`、`non_finite_audit.json`、`query.sql`（若有） | 非空表/字段；只读 SQL；源 SHA-256；`__source_row` 与 `__source_locator`；编码/查询/表定位；NaN/±Infinity 在 CSV 序列化前逐格审计；manifest、日志 |
| 2 字段/清洗 | 仅上述通过产物 → `02_clean/cleaned_data.csv`、`quality.json`、逐行/逐格变化和异常表 | 显式映射/单位/类型；0 与缺失分离；按 `non_finite_policy` 拒绝或审计后转缺失；重复不静默；IQR 规则；行数和字段变化；removed rows 保留原值 |
| 3 统计 | 仅清洗通过产物 → `03_statistics/statistics.json`、`descriptive_statistics.csv` | 每字段 n/缺失/均值/SD/分位数/均值 CI；均值/SD 用精确求和居中与离差缩放避免有限极值溢出；Q1/中位数/Q3 及 bootstrap/R² 分位数先选相邻次序统计量，端点差溢出时共同缩放插值，无法有限表示则结构化失败；设计解析与 `design_origin`；前提诊断；推断 p + 效应量 + `1-alpha` CI；零方差/秩不足等单字段限制结构化，其他结果保留 |
| 4 可视化 | 仅 `statistics.json` 的 visualization payload → PNG、聚合数据、行级数据、直方图逐 bin 数据、`figures.json` | 图与统计 SHA-256 绑定；分组箱线图叠加均值和 `1-alpha` t CI；回归实际-预测/残差图；无推断时直方图在归一化尺度布局、原值入 CSV，保存每条源记录的 bin 归属及每 bin 边界/计数/源行，不另取一份数据改口径；字体实际覆盖字符，缺 CJK 字体时绘制可读 ASCII 别名并在 stage/figures/report 留警告和原标签映射 |
| 5 报告 | 全部上游通过产物和模板 → `report.md`、`report_values.json`、`consistency.json`、`checklist.json` | 数字由 JSON 自动格式化；按 `report_locator` 的表/行/列精确核对单元格，不用全文子串；逐图核对源行、聚合/预测/残差；直方图逐 bin 重算边界、计数和成员；任一不一致则报告阶段失败 |

每个 manifest 包含状态、输入路径与 SHA-256、参数/规则/代码包版本、行数、字段变化、来源、警告/错误、输出 SHA-256 和时间。全局及阶段日志均保留。

## 统计选择与解释

- 两组：组内 Shapiro 诊断未触发严重非正态时用 Welch 独立样本 t（均值差 CI、Hedges g 及近似 CI）；Shapiro p<0.01 时用 Mann–Whitney（秩双列相关及 bootstrap CI）。所有临界值按 alpha 计算，Hedges g 使用 `norm.ppf(1-alpha/2)`，均值/差值使用相应 t 临界值。
- 三组及以上：根据正态性和 Levene 选经典 ANOVA、Welch ANOVA 或 Kruskal–Wallis；报告 eta²/epsilon² 及 bootstrap CI。Welch ANOVA 在任一组 n<2、组方差为 0/非有限或自由度修正不可估计时，主检验结构化标为 `not_estimable`，错误为 `ZERO_VARIANCE` 或 `NOT_ESTIMABLE`；组描述、描述性 eta² 和图形仍保留，最终状态为 partial，不把非有限值写成正常推断。事后比较与主检验的参数/非参数口径一致，并在每个 outcome 内做 Holm 校正。
- 回归：完整案例 OLS；整体 F/p、R² 及行重采样 CI、调整 R²、RMSE、系数/SE/p/CI、标准化 β、VIF、残差诊断。连续预测字段先精确求和居中、按样本 SD 缩放，在稳定设计上判定秩并拟合，再回变换原尺度系数/协方差，避免大截距把满秩设计误判为秩 1。模型自由度为 `rank-1`、残差自由度为 `n-rank`。零方差预测字段会明确排除并记录。秩不足时保留原始设计的最小范数拟合、预测、R² 与按稳定秩计算的整体检验；最小范数系数仅作描述，所有别名的系数 SE/t/p/CI 标为不可单独估计，VIF 完全共线以可序列化的 `Infinity` 加 `not_estimable` 原因表示。若按秩后的自由度仍非正，则该回归结构化 `NOT_ESTIMABLE`，保留描述/直方图与其他产物。
- Shapiro/Levene 只是诊断，不证明前提成立；独立性、重复测量、抽样和因果必须结合设计。缺失采用各分析的完整案例，不把 NA 当 0。

## 失败、部分结果与恢复

- 典型结构化代码：`NON_FINITE`、`EMPTY_TABLE`、`MISSING_COLUMNS`、`TYPE_MISMATCH`、`INTEGER_OUT_OF_RANGE`、`DIVIDE_BY_ZERO`、`ZERO_VARIANCE`、`NOT_ESTIMABLE`、`ENCODING_ERROR`、`DATABASE_FAILURE`、`PERMISSION_DENIED`、`SOURCE_AMBIGUOUS`、`CONSISTENCY_FAILURE`。统计和绘图入口还会再次拒绝非有限值，直方图/图形布局失败及意外字体缺字是领域错误而非 `INTERNAL_ERROR`。无 CJK 字体时允许带明确警告的可读别名图，原始中文标签仍在 CSV 和 `figures.json:rendering.group_label_mapping`，不静默交付方框字。
- 阶段失败只发布**本次尝试已重新验哈希的上游**及本次失败 manifest，写 `/app/output/result.json`；已有通过阶段为 `partial`，没有通过阶段为 `failed`。失败/未完成报告时生成当前 `consistency.passed=false`，绝不沿用旧 `passed=true`，也不发布被篡改或旧下游文件。不覆盖原始数据。
- 输出先在同文件系统临时目录完整生成，验证后用目录 rename 替换；已有 output 会先改名为备份，第二步失败则回滚并退出 4。异常路径在确认回滚后只清理本次 mkdtemp 创建且名称/父目录均匹配的 staging，不做前缀通配删除，用户已有的相似名称目录不受影响。失败发布会隔离掉旧代 sentinel/报告/一致性文件；`publication.json` 和 `publication_id` 标明本次已验证/排除阶段。
- 同一输入、同一计划、同一代码的恢复：在**原命令末尾**加 `--resume`，并移除故障原因。通过检查点逐文件验哈希后复用，只重建失败/下游阶段；失败 manifest 归档到 `failure_history/`。
- 输入、规则或代码变化时不得强行 resume；换新的空 work/output 目录。非空目录不带 `--resume` 会拒绝运行，避免静默从头重跑。
- `MDA_TEST_FAIL_STAGE=visualization` 只供明确合成开发试验注入失败；`MDA_TEST_FORCE_NO_CJK_FONT=1` 只供验证无字体降级。正式运行必须确保这些测试环境变量未设置。

## 最终交付自查

`/app/output` 至少包含实际生成的 `result.json`、清洗表、统计 JSON/CSV、PNG 及其数据、报告、原始快照、查询（若有）、计划、日志、代码副本、checkpoints 和 evidence manifest。`result.json` 保留原 `output_contract` 对象，并将其全部字段置于结果顶层；未填必填字段会列入 `contract_compliance.required_fields_unpopulated`，不能伪造。对支持的 JSON Schema 子集递归核验 `type/properties/required/items`，数组逐元素检查，必填的 null/空字符串/空对象/空数组也算未填充；`number` 接受内部有限 Decimal/float/int（含 NumPy 数值，排除 bool），`integer` 按零小数部语义判断而非只接受 Python int，非有限值和字符串仍拒绝。违规 JSON path 在 `contract_compliance.violations`，`schema_valid=false` 时最终退出 3、状态 partial。主结果按实际统计填充，契约外已有字段保留，不为嵌套必填项编造值。不要仅写“已完成”而不给 artifacts。

## 合成示例（非正式案例）

输入：含 treatment、response、dose_g 的合成 SQLite；0 为有效值，1 个精确重复，response 有 1 个缺失。计划见 `assets/analysis_plan.example.json`，完整字段须按实际文件调整。调用同“最小调用”，路径替换为合成材料目录。示意输出（**合成示例**）：`status=success`、清洗表、`statistics.json` 中 p/效应量/CI、分组 PNG、`report.md` 和全通过的一致性检查。示意不代表正式案例或官方成绩。

## 维护与复用

- 代码边界：`pipeline.py` 只负责参数、检查点、状态与交付；`plan.py` 解析计划/契约；`stages_import_clean.py` 负责导入和清洗；`stage_statistics.py` 负责统计与 visualization payload；`stage_output.py` 负责图、报告和结构化一致性；`common.py` 统一 JSON 安全、哈希与原子写。新增方法应放在对应阶段，不绕过上游 artifact。
- 修改统计口径时须同步更新独立复算测试、报告结构化表、文档和 `common.py` 的版本/规则版本；不得复用旧代码哈希的 checkpoint，应使用新 work/output。新增图形必须同时提供行级数据、源行核对和相应聚合/分 bin 核验。
- 复用计划时只替换数据源、字段映射、单位、清洗和显式设计；先用小规模合成边界验证，再运行实际材料。依赖版本以输出 `evidence_manifest.json:runtime` 为准；升级 numpy/pandas/scipy/matplotlib 后应重跑全回归，不宣称未实测的跨版本兼容性。
- 维护自查至少覆盖：满秩/大截距/完全共线 OLS、按秩自由度与别名不可估计、长小数 Decimal 首行和均值独立复核、alpha=.20 的均值/差值/Hedges g/回归 80% CI 与图文标签、有限极值均值/SD/直方图、异号极值及大截距小增量的独立 Decimal 分位数、Decimal/float/int 数值合同与真类型错误拒绝、uint64 越界定位、真实 CJK 字体与强制无字体降级、整体/组内零方差、自动设计警告、直方图逐 bin/源行一致性、报告单元格篡改拒绝、五段恢复及输入/参数/artifact 篡改拒绝；另覆盖 CSV/JSON/SQLite 的 NaN/±Infinity 拒绝与转缺失、全非有限字段、深层/数组 items/占位符契约、成功输出后的失败 finalize、原子回滚后自有 staging 清理与用户相似目录保留。开发证据与正式案例结果分开保存；没有同条件基础 Agent 对照时不声称质量或效率增益。

## 适用边界

当前实现面向单关系表、独立观测的横断面分组比较和 OLS；不自动做多表 join、配对/重复测量、混合模型、时间序列、生存分析、因果识别或大数据分布式计算。自动异常规则不是领域异常真值；IQR 默认只标记。多来源有歧义时必须显式选择，不能擅自拼接。比例/计数等分布明显不匹配时需扩展模型，而不是硬套 OLS。
