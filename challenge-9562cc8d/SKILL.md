---
name: audited-scientific-visualization
description: 将真实科研表格或只读 SQLite 查询制成可复跑的发表级图件，交付源数据快照、清洗表、逐图数据、绘图代码、独立图注、PNG/SVG/PDF、源数据一致性检查和结构化 result.json；适用于比较、分布、关系、趋势、相关矩阵及矩阵热图，不适用于只做图型建议、图像后期美化、地理/显微比例尺重建或无数据推断。
---

# 可审计科研数据可视化

## 何时触发与不触发

**触发：** 用户给出科研数据表/数据库及要表达的问题，要求实际清洗、统计、出图、图注、导出或复核；输入可为宽表、长表、CSV/TSV/JSON 或 SQLite。字段可含缺失、重复、异常、中文或日期时间。

**邻近但不触发：** 只要文字建议而明确不要运行；纯图像修图；没有数据却要求补造科研结果；需要本工具未实现的地图比例尺、显微比例尺、复杂构成图、生存曲线或专门统计模型。后者可复用审计规范，但必须声明未覆盖，不能假装完成。

## 不可违反的运行原则

1. **先读实际材料，后决定图形。** 读取 `/input/case.json`、`/input/task.md`、实际材料、数据字典及 `output_contract`（在 case 内或 `/input/output_contract.json`）。列出文件、表、字段、类型、单位、行数和约束。不得根据 Concrete/Iris/Wine 等名称预填字段、数值或答案；`assets/` 全部是合成示例，不是正式输入。
2. **只读源数据。** 在 `/app/work` 写配置和中间文件，在 `/app/output` 写交付物；不修改 `/input`。SQLite 只用显式单列 SELECT/WITH 查询，程序以 `mode=ro` 打开。保留原快照、SQL、hash、清洗规则和变更记录。
3. **完成整个任务而非只画图。** 若 task 还要求查询、清洗表、统计量或数值结论，先用真实材料计算并保存代码/结果，再将这些路径和数值并入 result.json。图不能替代未完成的查询或分析；未完成部分标为 `partial` 并说明原因。
4. **不静默处理数据。** 缺失标记、完全重复/键重复、IQR 异常、筛选、聚合、变换全部显式写入 spec。默认保留重复与异常，仅标记；每图只对必需字段做完整且有限的案例排除，不插补。`NaN`、`+inf`、`-inf` 在清洗审计中逐源记录列出，图审计再逐记录给出字段、原因和排除动作；只要有缺失/非有限输入，整体不得标为静默 `success`，必需字段排除后为 `partial`，零有效样本为 `failed`。未参与图字段的原值仍保留在 cleaned snapshot，并明确其未使用口径。若科研口径要求其他排除，使用可审计 filter 或 `drop_exact` 并解释。
5. **不得编造单位、统计或来源。** 单位来自字典/任务；未知就写 unknown 并列为不确定性。显著性只能由 spec 请求的真实 Welch t 或 Mann–Whitney 检验计算；不根据视觉差异添加星号。先要求 `p_holm < significance.alpha`（含 `1e-12` 等严格值；等值为 ns），显著后才按 p<0.001/p<0.01 分 `***`/`**`，其余显著为 `*`。图、图注、audit 共用此规则并复算门禁。独立性、分布/秩估计解释、多重比较范围及非因果边界必须写入图注；软件计算不等于假设已成立。
6. **不完整就不标完整成功。** 非严格字体模式可以尽力导出，但所收集画布文字存在未解析字形时，audit/manifest/result 必须为 `partial`。缺字形的实际视觉表现因字体和渲染器而异，可能是方框（tofu）、空白/部分字符缺失，甚至整行文字不可见；字体覆盖审计不猜测具体视觉表现，必须实际查看 PNG 和外部渲染的 PDF/SVG。严格模式下回退或缺字形直接失败。小提琴每组仅当 n≥2 且值域非零才画 KDE；单点/零方差组自动降级为原始点+中位线，产生结构化 `violin_kde_unavailable` warning、图注明确“不估计 KDE”并标 `partial`，不得把细线称为核密度。

## 图型与视觉映射决策

| 任务意图与字段 | 首选 `chart` | 必须明确的映射/口径 | 不要这样做 |
|---|---|---|---|
| 无序类别比较，类别 + 数值 | `point`；长度从零有实际意义时可用 `bar` | x=类别位置，y=均值/中位数，颜色/点形=可选组；raw_points 展示观测；写 n 与聚合 | 无序类别默认饼图；非零基线条形图；只给均值而隐去 n |
| 单变量/分组分布 | `histogram`、`box`、`violin` | x=数值或类别，直方图 y=计数；箱线/小提琴叠加原始点；多组优先 facet；violin 仅对可估 KDE 组画密度 | 用均值条替代分布；把小提琴面积解释为样本量；把单点/零方差细线称为 KDE |
| 两个数值变量关系 | `scatter` | x/y=位置，颜色+点形=组；拟合线仅在 `trendline:true` 时计算并审计 | 仅报相关系数而隐藏点；把相关当因果 |
| 有序数值或日期时间趋势 | `line` | x 排序；raw 或 mean/median；组用颜色+点形+线型；重复 x 必须聚合或显式确认 | 把时间序列画成无序并列柱；未经说明连接重复 x |
| 多变量相关结构 | `heatmap`, `mode:correlation` | 行列=变量，颜色=Pearson/Spearman r，固定 [-1,1]，单元格显示数值；当前为所有所选列共同完整案例 | 用相关矩阵替代原始关系；省略色标范围和缺失定义 |
| 类别 × 类别的数值矩阵 | `heatmap`, `mode:matrix` | x/y=字符串或数值类别，颜色=value 的 mean/median；固定并记录 vmin/vmax、单位和聚合；常量矩阵省略两项时自动对称扩展色标 | 未记录色标范围；把自动扩展的均匀色误解为梯度；用面积/角度代替数值 |

补充规则：

- **误差线：** `sd`=样本标准差（ddof=1）；`se`=SD/√n；`ci95`=均值 ± t(0.975,n−1)×SE；`none`=无。CI 不能与中位数搭配。误差计算针对实际参与聚合的 n，并写入图注和 `.data.csv`。
- **基线和变换：** 条形图强制零基线。点图聚焦非零范围时必须给 `baseline_rationale`。`y_transform:log10` 要求全部 y>0，轴题标为 log10；条形图禁止对数长度编码。不支持双 y 轴，改用分面或有明确定义的派生变量。
- **极端 x 与显式自动变换：** 数值 scatter/line 默认 `x_scale:'linear'`。全正 x 最大值/最小值≥`linear_x_dynamic_range_warning`（默认 1e4）时仍写入结构化可读性 warning 和图注，但默认不改变数据或坐标。只有调用方显式设置 `x_scale:'auto'`，且所有保留 x 均为正并达到该阈值，才把实际绘图坐标设为 `__plotted_x=log10(x)`；原始 x 列、y 和科学统计不改，轴标为 log10(x)，图注和 audit 记录请求值、决策、原/变换后范围、动态范围和阈值，一致性检查独立重算 `__plotted_x`。全正但未达阈值保持线性。含零/负数的极端跨度即使 `auto` 也不取对数，保持线性并给结构化 warning，建议分面/局部范围；不静默删值或改值。趋势线和折线均使用所声明的绘图 x 坐标。预警/自动变换本身不把其他问题伪装为 success，仍须实际看图。
- **常量矩阵：** 所有聚合单元相同且 `vmin`/`vmax` 均省略时，以 `max(abs(value)*0.05,0.5)` 为半宽对称扩展，仅改善单色与色标解释，数据不变；audit 记录 `automatic_expansion`，图注声明均匀色不是梯度。显式色标继续有效；显式 `vmin>=vmax` 或非有限色标拒绝。
- **类别过多：** 默认单维超过 12 类即失败，不自动 top-N。依据任务选择显式 order/filter 或 facet，并记录被排除类别；facet 自动生成 (a)、(b)…面板号。不要为了出图而静默丢弃长尾。
- **颜色与灰度：** 使用 Okabe–Ito 衍生色板；散点/折线以点形、线型冗余编码，分组条形以纹理冗余，类别同时由位置和文字识别，相关热图打印数值。审计记录色值和相对亮度；最终仍须按实际栏宽人工检查灰度与可读性。
- **图注：** 独立说明源 hash、视觉映射、单位、每面板每组 n、缺失/NaN/±inf 的逐记录位置与处置、重复/异常口径、聚合、误差定义、x/y 变换与基线、alpha 严格判定、KDE 可估性与降级、常量色标扩展、x 动态范围及 auto 实际决策、检验假设与局限。没有比例尺适用信息时写“不适用”，不能从像素猜比例尺。

## 依赖、可移植性与提交文件

- Python 3.10+；numpy、pandas、scipy、matplotlib、Pillow。若独立环境尚无依赖，在该环境执行 `python -m pip install numpy pandas scipy matplotlib Pillow`，不要向提交/扫描目录安装；正式运行优先使用平台预置 scientific-python。
- 第 1、2、3 次修复及本轮 V3 主套件重跑的真实合成回归使用 Python 3.10.0、numpy 1.23.5、pandas 2.2.0、scipy 1.12.0、matplotlib 3.8.2、Pillow 10.2.0。需要严格复现这些开发试验可安装这些版本；这不是对所有平台/版本的兼容性承诺。
- 无网络、API Key 或个人绝对路径依赖。输入、配置和输出均通过命令行显式传入。Matplotlib 使用 Agg，不依赖显示服务器。正式 Skill 默认安装于 `/skills/weekly-skill`；本地使用仓库实际路径即可。
- `SKILL.md` 合并了原 README 的依赖、示例、配置、复跑、边界和维护说明；`scripts/visualize.py` 执行清洗、统计、绘图、导出和审计；`scripts/run_case.py` 保留合同并写 result；`assets/spec.schema.json` 是结构参考（运行不依赖 jsonschema 包）；`assets/caption_template.md` 供图注复核；两个 synthetic 文件是合成最小示例。
- 提交包只含 UTF-8 文本，不放入 PNG/SVG/PDF、数据库、虚拟环境、缓存或 `__pycache__`。SVG 虽是文本格式，预生成图也不应作为正式答案提交；它们在运行时生成。

## 标准调用（正式运行）

以下 `python` 指运行环境中可用的解释器，不写死开发机路径。Skill 安装根目录以实际 `/skills/weekly-skill` 为准。

1. 在 `/app/work/spec.json` 创建任务专属配置。字段定义见 `/skills/weekly-skill/assets/spec.schema.json`；最小结构为：

```json
{
  "case_id": "从实际case.json读取",
  "cleaning": {"missing_tokens": ["NA"], "duplicates": "flag", "outliers": "flag_iqr", "outlier_columns": ["实际数值列"]},
  "export": {"formats": ["png", "svg", "pdf"], "dpi": 300, "width_in": 7.2, "height_in": 4.8, "font_family": ["实际可用字体", "DejaVu Sans"], "strict_fonts": false},
  "uncertainty": ["实际未知项和未完成项"],
  "figures": [{"id": "comparison", "chart": "point", "title": "Actual task-specific title", "x": "实际类别列", "y": "实际数值列", "aggregation": "mean", "error": "sd", "raw_points": true, "baseline_rationale": "点位置编码且聚焦观测范围", "units": {"y": "实际单位或unknown"}, "limitations": "实际限制"}]
}
```

2. CSV/TSV/JSON 调用：

```bash
python /skills/weekly-skill/scripts/run_case.py \
  --case /input/case.json --task /input/task.md --input-dir /input \
  --input-data /input/实际文件.csv --spec /app/work/spec.json \
  --work-dir /app/work --output-dir /app/output --task-status success
```

SQLite 调用同上，但 `--input-data /input/实际.db`，并添加 `--query "SELECT 实际列1, 实际列2 FROM 实际表 WHERE 实际条件"`。只读连接拒绝多语句和写操作关键词。

若只完成部分任务，使用 `--task-status partial`，并在 `uncertainty` 逐项列出缺失。直接绘图而不需要 case 包装时，可调用 `scripts/visualize.py --input ... --spec ... --output-dir ... [--query ...]`。

3. 合同可在 case 的 `output_contract` 字段、`/input/output_contract.json` 或 `--output-contract` 指定。原合同另存为 `output_contract_snapshot.json`，所有原键保留，case_id 来自实际 case。

4. 若任务还有数值分析，需另行用真实输入计算并把代码、结果路径和结论合并到 `/app/output/result.json`；不要只交图。检查 audit、manifest、result、逐图数据和图注；实际打开 PNG，并在可用时用 Poppler 等外部渲染 PDF/SVG。

5. 只有全部任务完成、所有请求导出、一致性检查、必需值有限性、KDE 表述及字体完整性通过时才保持 `success`。任何 NaN/±inf 输入都会留下逐记录审计；必需字段排除、不可估 KDE 或缺字形的尽力产物为 `partial`，无有效样本或其他运行失败用非零退出和 `failed`，不得把旧图或示例图冒充本次结果。极端 x 默认只预警；需要自动改善全正极端跨度时在相应数值 scatter/line 的 figure 中显式加入 `"x_scale":"auto"`，再核对轴标、`__plotted_x`、图注和实际渲染。非正 x 不会被 auto 静默取对数。

## 最小合成示例

> 以下输入、数值、调用和示意输出全部是**合成示例**，只演示接口，不是 UCI 正式案例结果，也不是官方成绩或基础 Agent 对照。

`assets/synthetic_measurements.csv` 前四行：

```csv
treatment,day,replicate,response,biomarker,batch
Control,0,R1,10.2,2.1,A
Control,0,R2,11.0,2.4,A
Control,0,R3,9.8,2.0,B
```

完整合成输入有 24 行，2 个处理、3 个有序天数、每天每处理 4 个重复。配置实际生成：处理均值点图（SD 和原始点）、分组时间折线（SE）、分组散点（不自动回归、不推断因果）。

从提交目录运行：

```bash
python scripts/visualize.py \
  --input assets/synthetic_measurements.csv \
  --spec assets/synthetic_spec.json \
  --output-dir /app/work/synthetic-example
```

示意终端输出（合成示例）：`SUCCESS: audited figures written to /app/work/synthetic-example`。示意输出含三图的 `.png/.svg/.pdf/.data.csv/.caption.md`，以及 `source_snapshot.csv`、`cleaned_table.csv`、`executed_spec.json`、`plotting_code.py`、`audit.json`、`manifest.json`。实际图件是运行时产物，不包含在文本 Skill 包内。

## 配置与导出要点

每图 `id` 只能含 ASCII 字母/数字/`._-` 且唯一。常用字段：

| 字段 | 含义 |
|---|---|
| `chart` | point/bar/histogram/box/violin/scatter/line/heatmap |
| `x`, `y`, `value` | 实际源列；相关热图改用 `columns` |
| `group`, `facet` | 分组或分面列；分布图多组用 facet |
| `x_order`, `y_order`, `group_order`, `facet_order` | 显式顺序；order 元素为字符串，数值类别在内部统一规范化 |
| `aggregation` | mean/median；line 也可 raw；matrix heatmap 为 mean/median |
| `error` | none/sd/se/ci95 |
| `units` | 按轴或字段名提供单位，例如 `{"x":"days","y":"mmol/L"}` |
| `filters` | 全局清洗筛选，记录前后行数；不可静默 top-N |
| `y_transform` | linear/log10；log10 拒绝非正值，bar 拒绝变换 |
| `x_scale` | 仅数值 scatter/line：默认 `linear` 保持旧行为；显式 `auto` 在全正动态范围达阈值时使用 log10 绘图坐标并另存 `__plotted_x`，原值不变；未达阈值不变换，极端非正 x 保持线性并结构化预警 |
| `linear_x_dynamic_range_warning` | x 动态范围阈值，默认 10000；默认只预警，`x_scale:auto` 时同时是全正 x 自动 log10 的触发阈值；非正跨度预警沿用独立的 span 阈值 |
| `significance` | 真实计算 welch_t 或 mannwhitney；配置比较集合用 Holm 校正；`alpha` 是任何星号前必须通过的严格阈值，等值 ns |

`export.dpi>=300`，默认同时导出 PNG/SVG/PDF。PDF 使用 TrueType fonttype 42，SVG 保留文本。固定 `svg.hashsalt=audited-scientific-plot-v1` 并记录在 audit，使同代码、输入、配置与环境下跨进程 SVG 字节可复跑。`bbox_inches=tight` 会使最终像素尺寸略不同于 `width_in*dpi`，审计同时记录请求画布和实际像素。

## 输出与自检

每图至少交付请求的 `.png`、`.svg`、`.pdf`（若 formats 全选）、`.data.csv`、`.caption.md`。整体交付：

- `source_snapshot.*`、`cleaned_table.csv`、`executed_spec.json`：原始输入、清洗后表、实际配置；
- `plotting_code.py`、`run_case_code.py`、环境版本：复跑依据；
- `audit.json`：源/配置 hash、字段映射、每面板 n、逐源记录 NaN/±inf 清单和每图排除原因、缺失/重复/异常、聚合与误差、实际字体选择/回退/缺字形及可能视觉表现（不冒充实际观察）、画布、色板、alpha/标记/显著性、逐组 KDE 可估性、常量色标扩展、`x_transform` 的 auto 决策/原始与绘图范围/动态范围和逐文件校验；
- `manifest.json`：产物清单；`material_inventory.json`：实际材料清单；
- `result.json`：保留 output_contract 原键与 case_id，含 status/sources/uncertainty/change_records、分析结果和质量证据；`output_contract_snapshot.json` 留存原合同。

程序重读逐图 CSV，复算中心、n、SD/SE/CI、直方图计数、箱线/小提琴摘要、相关/矩阵或原始点值，并检查源快照 hash。另独立核对保留行+逐条排除行=输入行、所有保留必需数值有限、星号先过 alpha、退化 violin 确有 no-KDE partial 记录、常量矩阵色标有效；x auto 变换后逐行复算 `__plotted_x=log10(原始x)`，并检查全正/阈值决策和非正值未取对数。矩阵行/列类别在重读后统一为字符串，避免数值类别索引漂移。折线 `line_n_by_group` 是 panel→group→n；直方图 `histogram_by_panel` 是 panel→bin metadata，不覆盖前面板。PNG 用 Pillow 解码并检查像素、非空白、DPI 和来源元数据；SVG 检查根节点及文本；PDF 检查文件头与 EOF。检查通过不代替科研假设审查或外部视觉验收。

## 失败处理

- 缺列/非法配置=3；完整且有限案例后零样本=4；类别超限=5；非法对数值=6；导出失败=7；权限=8；导出或数据一致性校验失败=9；严格字体/缺字形=10；读取或非数值数据=11；意外内部错误=70。
- NaN/±inf 不作为普通有效数值进入统计。清洗审计逐记录列出全部此类单元；图审计按必需字段列出排除，状态为 partial。全部排除时返回 4 且 failed audit 仍含每条排除记录。审计中的 `sample_size`、n 汇总、图注和一致性复算均只针对过滤后的同一集合，cleaned/source snapshot 不改原值。
- 字体按请求顺序解析，以第一个完整覆盖所收集非 ASCII 画布文字的字体为选中项；若都不完整，选第一个可解析字体并标 `partial`。`fallback_used` 表示实际选中字体不同于第一请求字体，而不是“是否出现在请求列表中”。attempts 保留每个实际解析路径、错误与缺字形；`possible_visual_manifestations` 分列方框、空白/字符缺失和整行不可见，`visual_manifestation_observation` 明确覆盖审计本身不能判定实际表现。
- **缺字体可执行修复：** 简体中文可在目标系统安装 Noto Sans CJK SC 或 Source Han Sans SC（例如 Debian/Ubuntu 用 `apt-get install fonts-noto-cjk`，Windows 可安装 Noto Sans CJK SC；需遵守目标环境权限与字体许可），在 `export.font_family` 第一项写实际安装族名，并以 `strict_fonts:true` 重跑。若已安装但 Matplotlib 找不到，在可写目录重建字体缓存，例如设 `MPLCONFIGDIR=/app/work/mplconfig` 后重跑；不要跳过缺字检查。最后实际打开 PNG，并用 `pdftoppm -png -r 140 -singlefile figure.pdf preview` 等外部渲染检查标题是否完整；仅以“PDF 导出成功”或“扫描到嵌入字体”不能证明文字可见。
- `strict_fonts:true` 时，只要离开第一请求字体或仍有缺字形就返回 10；在输出目录可写时，最外层尽力保留含 font/attempts/failure 的 `audit.json`。包装器另保留 failed result。权限不足应报告实际路径，不尝试绕过。
- 其他失败同样保留 honest `audit.json`/`result.json`（若目录可写）和已完成的部分产物；不得声称完整成功。

## 维护、复用与变更门禁

1. **复用：** 保留 `scripts/` 与 `assets/` 相对结构，用任务真实数据新建 spec，不修改合成示例来冒充结果。直接复用绘图函数时应以 CLI 为稳定接口；跨任务共享配色、统计和审计逻辑，不在个案中复制另一套统计公式。
2. **维护边界：** `prepare_figure_data` 负责字段/类别与完整案例；`plot_one` 负责面板作用域内统计和映射；`consistency_check` 独立重读交付 CSV；`export_figure` 只负责导出与结构检查。新增图型必须同时更新 schema、图注、逐图数据和一致性检查，不能只增加绘图分支。
3. **面板数据模型：** 新元数据若随 facet 变化，必须键控到面板，禁止单值覆盖。折线 n 和直方图 bin 是回归门禁；缺失组应显式 n=0，不得借用其他面板样本量。
4. **确定性、坐标与字体：** 不改固定 SVG salt，除非明确升级全部复跑基线并记录原因。x_scale 改动必须分别覆盖默认 linear、auto 全正达阈值/未达阈值、auto 含零和负数，并独立重算原始/绘图坐标。字体改动必须保留实际 selected/resolved_path/fallback_used/attempts，并分别测试完整覆盖、非严格缺字形 partial、严格失败 audit；方框与整行消失都按缺字形处理，不能因未见方框就判成功。
5. **统计与语义维护：** 改动均值、SD/SE/CI、检验或 Holm 后，必须用不从 submission 调用统计函数的独立复算比对。alpha 门禁至少覆盖 1e-12、p=alpha、0.001/0.01/0.05 两侧，并同时检查 SVG/图注/audit。NaN、+inf、-inf 分开测逐记录排除与全排除 failed；violin 分测单点、零方差和混合可估组。Welch/Mann–Whitney 图注的独立性和估计解释不可删减，多重比较只覆盖配置集合。
6. **提交流程：** 用 Python 3.10 运行缺陷回归与全套成功/失败用例，重复至少两个独立进程并比较 PNG/SVG/PDF；实际查看 alpha、退化/混合 violin、常量矩阵、默认极端 x 与 auto log10 x、数值类别热图和不均衡分面。检查 frontmatter 只有 name/description、无 README 残留引用、无二进制/缓存。第 3 次开发证据保留在提交包外的 `trials/revision3/` 与 `reviews/round3-revision.md`，历史证据路径保留在对应报告中。
7. **证据边界：** 本地合成回归只证明所述软件路径，不构成正式 Linux/Harness、官方 Concrete/Iris/Wine、基础 Agent 质量/效率增益或官方评分证据。不得编造对照、三次正式重复或平台结论。

## 适用边界

当前不接受 Excel、SPSS、Parquet 等未显式转换的格式；不支持双轴、饼图、复杂构成、地图/显微比例尺、多数据集自动 join、自动统计模型选择。相关热图使用所有所选列共同完整且有限案例，不是逐对完整案例。分组 violin 需分面；分面热图未实现。自动检验只覆盖单组无序 x 的两个类别比较，不能替代重复测量、多重因子或协变量模型。x 自动变换仅覆盖显式 `x_scale:auto` 的数值 scatter/line 全正极端跨度；非正 x、日期 x 和其他图型不做 x log，非正极端跨度需分面/局部图或明确科研口径。

发表前仍需研究者确认统计假设、任务语义、期刊栏宽和最终缩放可读性。程序不会把“导出有效”误称为“科学结论有效”。完整方法、真实合成试验和限制另见 `SUBMISSION.md`。
