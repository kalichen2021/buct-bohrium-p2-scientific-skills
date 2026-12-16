---
name: auditable-statistical-analysis
description: 面向科研表格或 SQLite 的可复核统计分析与结果解读；当任务要求数据审计、缺失/重复/异常处理、描述统计、独立或配对两组、多组、分类关联、效应量、置信区间、图表或复算证据时触发。不用于实验方案设计、样本量估算、论文代写、因果推断、生存/纵向混合模型，也不应在字段语义或单位未核实的情况下硬算。
---

# 可审计统计分析与结果解读

## 目标与不可逾越的规则

先确认**字段语义、单位、观测单位与设计**，再从实际材料计算。不得按文件名猜数据，不得把 Iris 的变体、数据库表或单位当成已知事实，不得把合成示例当正式答案。

运行时：

1. 读取 `/input/case.json`、平台实际 `task.md`、`output_contract`、数据字典及全部相关材料；记录路径和哈希。
2. 在 `/app/work` 写 `analysis_spec.json`。从 `assets/analysis_spec.schema.json` 和 `assets/synthetic_example/` 复制结构，不复制其数值。
3. 运行确定性脚本；向 `/app/output` 写 `result.json`、清洗表、统计表、报告、图、查询和复算证据。
4. 检查退出码、状态、异常与关键数字。主结论必须对应设计、估计目标、方向、单位、CI 和校正口径。
5. 失败也要保留真实 `result.json`；材料缺失、单位不明、数据库失败与统计不适用分别记录，不伪造成功。

## 调用

在 Skill 根目录执行（将输入路径替换为平台实际路径）：

```bash
python scripts/analyze.py \
  --case /input/case.json \
  --task /input/task.md \
  --material-dir /input \
  --spec /app/work/analysis_spec.json \
  --work /app/work \
  --output /app/output
```

依赖：Python 3.10+、numpy、pandas、scipy；2×2 条件 MLE/精确条件 CI 需要 scipy >=1.10，图表需 matplotlib。无 statsmodels、网络、个人路径或隐式工作目录依赖。输入/规范/数据库致命错误、独立/多组实际非缺失组未被 `group_order` 完整覆盖、重复键冲突、无法填充的空契约占位符，以及固定对象数组的长度/元素类型不符退出 **2**；正常或已结构化记录的统计边界退出 **0**，后者可能为 `partial`。每次都以退出码、顶层及嵌套 `status` 双重核查。

## 最小合成示例（非正式案例）

`assets/synthetic_example/input.csv` 是人为构造的 12 个独立个体，浓度单位 mg；`task.md` 明确 A、B 为独立组，`spec.json` 固定 A−B 方向、Welch 主检验和异常只标记。该目录只展示接口，不是官方输入或预置答案。在本目录运行：

```bash
python ../../scripts/analyze.py \
  --case case.json --task task.md --material-dir . \
  --spec spec.json --work ./work --output ./output
```

Windows PowerShell 可写成一行。这组合成输入的真实试运行得到 n=6/6、A−B=-1.2333333333333343 mg、95% CI [-2.3549106620813354, -0.11175600458533319]、t=-2.6633182777701716、df=6.265601345668626、p=0.03584132929150926、Hedges g=-1.419385407330701；`status=success` 只表示该示例运行完成，不是官方状态或分数，p<0.05 也不证明实际重要或因果。`work/output` 是运行产物，不属于提交资源。

## 规范填写要点

- `datasets`：CSV 给相对材料根目录的 `path`；SQLite 给 `path` 和只读 `SELECT/WITH query`。查询实际执行，失败不转向假数据。
- `variables`：每个分析数值字段给 `kind: numeric` 和经数据字典确认的 `unit`。无量纲明确写 `unitless`；未知、空白、`?` 会阻断。分类字段无需虚构单位。
- `analyses`：`kind` 为 `descriptive`、`independent`、`paired`、`multi` 或 `categorical`。每个分析显式指定 `dataset` 和字段；独立/多组用 `group_order` 固定差值方向，配对用 `before/after`。**`group_order` 是对实际全部非缺失组的完整覆盖与方向声明，不是筛选器**：独立分析必须恰列 2 组且第一组减第二组，多组至少列 3 组且两两比较按所列顺序；省略时按观测组名排序并自动完整覆盖。任何实际非缺失组未列出都在选择组前失败关闭，退出 2、顶层 `failed`，`issues[0].type=group_order_coverage`，列出分析 ID、全部观测组及行数、未知组及其受影响总行数/完整案例行数、缺失组行数和 `complete_case_rows_excluded`，并在 `change_records` 留 `rows_removed=0` 的审计记录；不得只分析所列子集却报告成功。相反，已声明但数据中不存在的组不是可伪造的空组，仍按统计边界 `blocked/partial`、退出 0；CSV 空字符串及默认/声明缺失样式组键是缺失并计入完整案例排除，不作为未知组，SQLite 空文本除非显式声明为缺失 token 否则是实际组名，也必须完整列入。合法结果的 `group_coverage` 同样保留过滤前观测组计数和排除审计。若研究只需子集，必须在生成输入/SQL 查询等独立、显式且有任务依据的步骤筛选并记录，不能用 `group_order` 隐式筛选。
- `cleaning`：默认 `duplicate_policy: none`、`outlier_policy: flag`。仅在有依据时设 `exact` 去重或 `exclude` 异常；键去重为 `key_first` 且必须给互不重复的 `key`。CSV 在任何类型推断前以 `dtype=str, keep_default_na=False` 保留原始视图，SQLite 查询值也先形成字符串审计视图（SQL NULL 保留为缺失）；`exact` 和 `key_first` 的冲突/完全重复判断及删除掩码都只使用原始键和原始全部非键字段，之后才对**实际参与分析的声明数值变量**转换数值。`01/1`、`1/1.0`、`1/01.0`、`1/1e0`、大小写科学计数形式及前后空格均为不同原始字符串；键默认**不 trim、不改大小写、不做数值/Unicode 规范化**。逐个完整重复键组只有在原始完整非键记录一致时才保留首行；即使 `1` 与 `1.0` 后来数值相同，原始非键记录不同仍报冲突。任一冲突即退出 2、该数据集一行不删，并记录原始键、源行号和不同记录。CSV 空字符串及默认/声明缺失样式键、SQL NULL/空文本键不参与键删除，全部保留并记录 `missing_key_rows_preserved`，因为相同未知键不能证明是同一个体；纯空格不是空键且不会被 trim。所有删除均记录行数、原始字符串审计与键规范化规则。异质数据集可在各自 `datasets.<name>.cleaning` 显式覆盖全局策略。
- `alpha` 默认 0.05，`confidence_level` 默认 `1-alpha`；所有检验双侧。

## 判断与统计决策

### 数据审计先于推断

- 描述统计至少给总行数、缺失、有效 n、均值、样本 SD、中位数、Q1/Q3、最小/最大值和单位；分位数采用 pandas 线性插值，SD 使用 `n-1`。
- 缺失不改成 0；推断采用分析变量完整案例并逐项报告排除数。独立/多组先在高缺失阻断和任何组选择之前审计全部非缺失组，未知组错误中的受影响行数按完整值筛选前计算，同时单列完整案例排除数，二者不得互相替代。变量缺失 >20% 警告，>50% 默认阻断该分析的推断（阈值可显式配置），提示选择偏倚；纯描述分析仍给可用观测统计并标为 `partial`，不冒充完整样本结论。
- 原始审计完成后，仅将分析实际使用的声明数值字段做数值转换；非数值/无穷值转为缺失并记录。未参与分析的数值外观字段保持原始字符串。默认/声明缺失标记只影响声明分析字段，不改写未参与分析的键；显式 `missing_tokens` 仍在原始重复审计后应用。完全重复、键重复分别按原始字符串审计；不默认可重复测量为重复行。
- 1.5×IQR 越界只作统计标记，不等于错误。默认保留；只有任务或领域规则明确时才排除并留痕。
- 原始快照、SHA256、实际 SQLite 查询、清洗规则、代码环境、中间表均保留。流程无随机计算，`random_seed=null`。

### 设计决定方法，不能互换

- **独立两组**：Welch 两样本 t 为默认；估计第一组减第二组的均值差及 Welch t CI，效应量为 pooled-SD Hedges g。绝不把独立观测当配对。
- **配对**：仅对同一个体的 `after-before` 差做配对 t；报告平均配对差、差值 SD、t CI 和 Cohen dz（分母为配对差 SD）。不完整配对不成对填充。
- **多组（至少三组）**：Welch 单因素 ANOVA 为整体主检验；eta²/omega² 明确标为普通平方和分解口径。事后做全部两两 Welch 比较，p 用 Holm 控制 FWER，同时给保守 Bonferroni 家族-wise CI。
- **分类关联**：给观察/期望频数、Pearson 卡方和无校正 Cramér V。2×2 同时给 Fisher 精确检验、固定边际下的**条件 OR MLE** 和反演精确检验得到的**精确条件 CI**；`odds_ratio_sample` 仅为另行标识的样本 OR，绝不回退冒充条件 MLE。稀疏 2×2 以 Fisher 为证据。条件 MLE 或 CI 失败时保留可用的 Fisher p，将该分析及整体降为 `partial`，写 `conditional_odds_ratio_degraded`、失败阶段和原因；条件估计未成功则为 null，CI 不成功则区间为 null 且 `ci_method=unavailable`。零单元格导致的合法无穷端点以 `"Infinity"` 明示。更大的稀疏表不伪造卡方结论，标为部分完成并请求有依据的类别处理或精确/Monte Carlo 扩展。
- **描述**：可按一个字段分组，但不把描述统计写成组间推断。

### 假设与敏感性分析

- 对独立/多组各组运行 Shapiro-Wilk（3≤n≤5000 且足够不同取值），并做 median-centered Levene 诊断；配对检验检查的是**配对差**。
- 小样本正态性检验功效低，大样本又对轻微偏离敏感，因此不得按 Shapiro p 自动切换主检验。结合 n、Q-Q/分布图与领域知识解释；Welch 不要求方差齐性，不因 Levene p 切换。
- 独立/多组给 Mann-Whitney/Kruskal-Wallis 敏感性证据，配对给 Wilcoxon signed-rank；它们回答分布、秩或伪中位数问题，**不自动等于均值/中位数差检验**。报告 HL pairwise difference 或 Walsh 伪中位数并解释估计目标。
- 每组至少 n=2；配对至少 2 对。两组总方差均零、配对差 SD=0、任一组 Welch ANOVA 方差为零时阻断相关推断，不硬算无穷 t/p；仍保留可用观测的描述统计并明确其不能替代推断。
- Hedges g 和配对 dz 的 CI 为大样本近似，不能冒充精确 Welch CI。均值差 CI 是总体参数区间，不是个体范围。p≥alpha 不证明无效应或等效，p<alpha 不证明实际重要或因果。

## 输出与完成检查

`result.json` 深复制原 `output_contract` 的常量与嵌套结构，递归填充 `case_id`、主分析/主结论、质量/运行状态、来源、不确定性、问题与变更记录，再写真实 `status/sources/uncertainty/change_records`。`success` 和 `partial` 的嵌套主分析不得为空；`failed` 不伪造分析结果（可为空数组），但嵌套状态与失败结论必须非空。未识别的空字符串/空数组/空对象/Null 契约占位符不能靠猜测补造，正常完成时列出路径并退出 2，禁止“嵌套空壳却 success”。

当 `analysis_results`、`sources` 或其他已识别字段是**非空对象数组**时，该数组是固定长度模板：按索引把实际对象递归合并进每个模板元素，实际统计字段补充进去，原 `analysis_id`、非空 `required_unknown`、`nested.constant` 等未知字段和非空常量不丢失，禁止用整个实际数组覆盖模板。嵌套对象和数组继续递归；异构的非合同列表保留标量并填充其中的合同对象。空数组仍是可变长度占位符，直接接收实际数组，不套用固定元素模板。固定对象数组长度不一致、任一元素不是对象、实际对应元素不是对象，或必填未知字段仍为 `""`/null 等空占位符时，记录精确路径，退出 2 并写 `failed`；结构错误位于 `output_contract_errors`，必填缺失位于 `unmapped_output_contract_fields`。失败结果保留原模板、未知空值和常量，不虚构实际分析，也不因失败时没有计算列表而新增假的长度错误。同时生成：

- `analysis_results.json`、`report.md`、每分析 PNG 图；
- `cleaned_*.csv`、`audit.csv`、`descriptive.csv`、`inference.csv`、`effects.csv`；
- `analysis_spec.resolved.json`、`queries.sql`、`source_manifest.json`、`environment.json`、`change_records.json`、`reproduction.md` 和输入快照。

交付前逐项确认：设计与字段方向无误；n 与缺失一致；检验、自由度、p、效应量、CI 和单位可互相定位；多重比较已校正；图与数据设计一致；异常未静默；复算命令不含作者个人路径。

## 对抗自测与维护

```bash
python scripts/self_test.py
# 可选：python scripts/self_test.py --work-root /app/work/self-test
```

自测只生成临时合成输入，覆盖每种冲突值自身重复、完全重复键组不误报、`01/1` 等原始键碰撞、前后空格、科学计数外观、复合键、空/null 键、SQLite 原始键、仅声明分析数值列转换、条件 MLE/CI 数值、MLE 与 CI 分别失败、零结果不伪造，以及深层 `success/partial/failed` 和未映射空契约。组覆盖回归使用 A/B/C/D 及额外缺失行，覆盖独立两组遗漏 C/D、多组遗漏 D 的退出 2 与结构化行数、完整合法覆盖及反向差值/多组对比方向、CSV 空/NA 组键排除审计，以及已声明但缺失组的 `blocked/partial`。对象数组回归还覆盖实际结果递归合并、其他合同对象数组、空数组、异构嵌套列表、`required_unknown` 空值、required null、数组长度/元素类型错误，以及 partial/致命失败路径的模板保留。它不含官方案例或基础 Agent 对照。

- 维护版本：**1.4.0（final revision，2026-12-16）**。维护责任属于本题作品提交维护者；未声称机构背书，也未提供未核验的公开仓库或 issue 渠道。
- 兼容实测矩阵：Python 3.10.0、numpy 1.23.5、pandas 2.2.0、scipy 1.12.0、matplotlib 3.8.2。其他版本须重跑自测；不把未测版本写成已验证。
- 变更要求：统计方法、清洗或契约映射变化必须同步更新本文件、`SUBMISSION.md`、对抗自测和开发复核记录；至少复核退出码、顶层/嵌套状态、关键数值与零删除证据。
- 1.1.0 维护记录：修复完整键组冲突漏检、样本 OR 错标条件 MLE、OR/CI 静默失败，以及嵌套契约只浅复制的问题；新增结构化降级与契约完成校验。
- 1.2.0 维护记录：修复 CSV 读取阶段 `01/1` 等原始键碰撞及错误删行；CSV/SQLite 先保留原始字符串审计视图，精确/键去重均先于分析转换，明确不 trim/规范化及缺失键保护；新增原始键、复合键、科学计数、空/null 和数值转换回归。
- 1.3.0 维护记录：修复已识别非空对象数组被实际数组整体覆盖及顶层上下文二次覆盖的问题；按索引递归合并实际对象并保留未知字段/常量，空数组仍可变长度填充；新增固定长度、元素类型、required null、异构嵌套及 success/partial/failed 路径验证，合同结构错误以精确路径失败关闭。
- 1.4.0 维护记录：修复 S4-F1 独立/多组按 `group_order` 静默缩样假成功；组选择前完整覆盖预检、结构化致命问题与零删除审计、合法结果 `group_coverage`、A/B/C/D 和缺失/空组键回归。py310 的 `trials/final-revision/` 最终总控真实退出 0、39/39，其中 11 个应用进程与提交内自测均符合各自预期；原 S4 两组与单独多组反例均退出 2，主 CSV/SQLite 退出 0，自测 37/37。仅为合成回归，不是官方分数或基础 Agent 对照。

## 边界

本 Skill 不自动处理生存数据、重复测量混合模型、时间序列自相关、非独立聚类、因果识别、样本量设计或多重插补。遇到这些设计，保留描述与来源并明确需要专门方法。更大稀疏列联表、标准化效应量精确 CI 和非参数区间是已知限制；不得用未经说明的替代目标掩盖。
