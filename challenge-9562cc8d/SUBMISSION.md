# 好任务

科研图件常见的问题不是“没有图”，而是图形与字段类型不匹配、聚合与缺失口径不明、误差线含义缺失、颜色成为唯一分组编码、位图分辨率不足，以及图源无法重跑。此类错误会把正确的原始表变成误导性的视觉结论。

本作品解决一个明确问题：**把真实表格或只读 SQLite 查询转成可复跑、可逐元素核对的科研图件，同时交付代码、图注和审计证据。** 它面向比较、分布、关系、趋势和矩阵关系，不试图覆盖整个科研统计领域。固定正式案例由平台提供；提交包不包含正式答案或预生成正式结果。

# 好作品

## 使用方式

Agent 按 `SKILL.md` 读取实际 case、task、数据字典和 output_contract，在 `/app/work` 编写任务专属 JSON，再调用：

```bash
python /skills/weekly-skill/scripts/run_case.py \
  --case /input/case.json --task /input/task.md --input-dir /input \
  --input-data /input/实际数据.csv --spec /app/work/spec.json \
  --work-dir /app/work --output-dir /app/output --task-status success
```

SQLite 使用实际 `.db` 路径并添加显式只读 `--query`。全部输入、查询、配置、输出均显式传参；无个人路径、网络服务或凭据依赖。`SKILL.md` 已合并依赖、配置、维护说明和明确标注为“合成示例”的最小输入、调用与示意输出。

## 关键流程

1. 记录实际材料、源文件 hash、SQLite 查询、字段和运行版本，保留原快照。
2. 显式记录缺失 token、完全重复/键重复、IQR 异常和筛选；默认保留重复/异常，不插补。NaN/+inf/-inf 逐源记录审计，必需字段排除后图和总体状态为 partial，全部无效则 failed；cleaned snapshot 保留原值。输出 `cleaned_table.csv`。
3. 根据意图与字段选点图/条形图、直方图/箱线图/小提琴图、散点图、折线图或热图。禁止无序类别默认饼图、时间无序柱、非零条形基线、对数条形和双 y 轴。
4. 明确位置、颜色、点形、线型、纹理、分面、聚合、单位与 n。误差线区分 SD、SE、95% t CI；显著性只来自实际 Welch/Mann–Whitney 计算和 Holm 校正，任何星号都先满足 p_holm<配置 alpha。单点/零方差 violin 不伪称 KDE，降级原始点+中位线并标 partial；常量矩阵自动给经审计的扩展色标；极端 x 默认只预警，显式 `x_scale:auto` 才对达阈值的全正数值 scatter/line 使用 log10 绘图坐标，保留原始 x 并另存 `__plotted_x`，轴标/图注/审计记录动态范围和实际决策，非正 x 不静默变换。
5. 用色觉友好色板和非颜色冗余编码；超类别不自动 top-N，而是要求显式筛选/排序/分面。面板自动标 (a)、(b)…。
6. 导出至少 300 dpi PNG，以及 SVG/PDF；固定 `svg.hashsalt` 保证同环境重复 SVG 字节确定；记录画布、实际像素、实际字体回退/缺字形和导出元数据。中文等未解析字形可能表现为方框、空白/字符缺失或整行不可见；覆盖审计不猜具体视觉结果，非严格模式明确标 `partial`，严格失败尽力保留 failed audit，发表前须安装覆盖字体并实际检查外部渲染。
7. 重读逐图数据并复算统计/计数/相关/原始值，另核对 alpha 标记、有限性、逐行排除守恒、KDE 可估性与常量色标；使用 Pillow 解码 PNG 并检查尺寸、DPI、非空与来源元数据，同时检查 SVG/PDF 结构；数值矩阵类别重读后统一索引类型，折线 n 与直方图 bin 按面板保存。
8. 写 `result.json`，保留全部原 output_contract 键和实际 case_id，诚实记录 status/sources/uncertainty/change_records。部分完成与失败不冒充成功。

## 资源与边界

配置 schema、合成最小示例和图注模板位于 `assets/`；确定性执行位于 `scripts/`；判断规则、完整调用与维护/复用门禁位于 `SKILL.md`。维护时新增图型必须同步 schema、逐图数据、图注和独立一致性检查；面板元数据按键保存，统计修改必须独立复算，字体和 SVG 修改必须跑专项回归。当前不支持双轴、饼图、复杂构成、多表自动 join、地图/显微比例尺或自动模型选择；相关热图使用所选列共同完整案例。统计假设和最终栏宽可读性仍需研究者确认。

# 好效果

以下为**真实合成开发试验，不是正式案例结果、基础 Agent 对照或官方成绩**：

- 主合成用例实际生成比较点图、时间折线、分组散点三类图；每图均导出 PNG/SVG/PDF。300 dpi PNG 由 Pillow 实际解码，主图实际约 1896×1273/1276 px（tight bounding box 会使高度略变），DPI 元数据约 299.9994，SVG 含文本，PDF 文件头/EOF 有效。
- 边界用例含缺失 token、完全重复和 IQR 异常；实际生成直方图和箱线图。缺失按必需字段排除，重复/异常保留并记录，30.0 异常点在箱线图中可见。
- 全缺失失败用例真实返回绘图程序退出码 4，未生成伪造空图，audit 记录 `failed`。
- 扩展合成试验实际覆盖条形图、真实 Welch 检验与 ns 标记、小提琴图、Spearman 热图、矩阵热图、分面折线和显式 log10 散点；发现并修复了分面汇总的 n 跨面板混用，再由一致性检查通过。
- 合成 SQLite 快照通过只读 SELECT 实际生成三类图；case 包装器试验确认自定义合同键和嵌套字段保留，实际 case_id 正确写入。
- 第 1 次修复以 Python 3.10 重跑 V1 缺陷与主/异常/包装器回归：20 个实际进程命令、29 项检查全部通过。数值 x/y 类别矩阵正常导出；不均衡分面图注列全 PanelA/PanelB 每组 n；中文缺字形实测为方框且状态为 partial，严格字体退出 10 并保留 failed audit；直方图保留两个面板的 bin 元数据。
- 第 2 次修复以 Python 3.10 重跑 V2 全部缺陷、V1/旧失败路径及新增边界：最终 **54 个实际进程命令、134 项检查全部通过**。alpha=1e-12 的攻击图由独立 Welch 复算 p=6.077960694342532e-07，图/SVG/图注/audit 均为 ns；另覆盖 p=alpha、0.001/0.01/0.05 邻域。+inf、-inf、NaN 分别逐记录过滤并标 partial，全无效返回 4；单点/零方差/混合 violin 只对可估组画 KDE，常量 5/0/-5 和单单元矩阵均可用，极端 x 有预警且原始值不变。
- 第 2 次主套件两个独立进程仍为 46 个科学/复跑文件逐项字节一致（含 24 个 PNG/SVG/PDF，audit 仅排除 completed_utc）。实际打开 alpha、非有限过滤、单点/零方差/混合 violin、常量矩阵、极端 x、主 comparison、数值热图和不均衡分面 PNG；并用 Poppler 渲染 11 份 PDF，实际打开 alpha、混合 violin、常量矩阵预览。含 NaN 的主套件现诚实标为 partial，不再把过滤当静默 success。
- 第 3 次只处理残余非阻断项。以 py310 重跑 V3 主套件（176 检查/22 子进程）、V0-R2（134/54）和 V0-R1（29/20）均零失败；新增 R3 总控 63 检查、19 个顶层命令零失败。显式 `x_scale:auto` 在 x=1e-9…1e9 时生成原始 x 及独立一致的 `__plotted_x=-9…9`，轴标/图注/审计均为 log10，散点、原始/聚合折线和趋势线采用该绘图坐标；默认 linear 不变。含零、全负极端 x 保持线性并给结构化 warning，非有限 x 仍逐行排除并强制 partial。auto 两进程的 11 个文件集合一致，除 audit 时间戳外其余 10 个文件（含 PNG/SVG/PDF）逐字节一致。
- 第 3 次中文缺字测试非严格为 partial、严格退出 10；实际打开 Poppler 渲染图，观察到中文标题整行不可见，而非断言一定出现方框。审计现区分方框、空白/字符缺失、整行不可见等可能表现，并明确这些可能性不等于实际视觉观察；文档给出安装覆盖字体、严格重跑、缓存重建与外部渲染检查步骤。实际查看 auto 正/零/负、默认极端 x、聚合折线，以及 V3 comparison、混合 violin 和常量负矩阵，未把本地合成结果冒充正式对照。

完整命令、退出码、产物路径和校验证据见开发报告 `../reviews/round0-solver.md`、`../reviews/round1-revision.md`、`../reviews/round2-revision.md`、`../reviews/round3-revision.md`，以及 `../trials/round0/`、`../trials/revision1/`、`../trials/revision2/`、`../trials/revision3/`；本轮还实际重跑 `../trials/verify3/`（开发证据不属于文本 Skill 最小运行资源）。未进行正式平台运行、三次正式重复、基础 Agent 对照或官方评分，因此不声称使用增益分数或官方效果。
