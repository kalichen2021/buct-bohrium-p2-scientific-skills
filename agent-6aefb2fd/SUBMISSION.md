# SUBMISSION — 多步骤科研数据分析 Skill

## 好任务

科研表格分析最容易失控的不是某个公式，而是导入、字段口径、清洗、统计、图形和报告之间的依赖：一处静默丢行或单位错配，后续所有数字都会失真。本作品解决一个明确、高频的问题：把单关系科研表从原始 CSV/JSON/SQLite 真正推进到可交回报告，同时保留行级来源、每次变化、计算代码和阶段检查点；失败后可从已验证检查点恢复，而不是从头静默重跑。

## 好作品

入口为 `scripts/pipeline.py`，编排和判断规范在 `SKILL.md`，报告模板与计划示例在 `assets/`。运行依赖 Python 3.10+、numpy、pandas、scipy、matplotlib，无网络或个人路径依赖。

```bash
python /skills/weekly-skill/scripts/pipeline.py \
  --case /input/case.json --task /input/task.md --materials /input \
  --plan /app/work/analysis_plan.input.json \
  --work /app/work --output /app/output
```

五段均可执行且有输入/输出 manifest、SHA-256、规则/代码版本、状态、日志和行数字段变化：

1. **导入**：CSV 多编码严格尝试、JSON records、SQLite 只读表/查询；保存原始快照、SQL 和行定位；NaN/±Infinity 在序列化前逐格审计。
2. **字段/清洗**：显式映射、类型和单位换算；数值字面量与单位换算使用 Decimal，最后只做一次显式 float64 转换，统计以 round-trip 解析清洗表；0 不当缺失；`non_finite_policy=error|to_missing` 显式拒绝或审计后转缺失；整数越界给带源行的 `INTEGER_OUT_OF_RANGE`；重复与 IQR 异常默认只标记，删除必须有计划并留下逐行/逐格审计。
3. **统计**：描述统计和均值 CI；按独立分组设计选择 Welch/ANOVA/Welch ANOVA 或非参数检验，事后 Holm；连续结局可 OLS。`confidence_level=1-alpha` 贯穿均值、差值、Hedges g、bootstrap 与回归 CI 及图文标签；主推断同时给 p、效应量和相应置信区间，保留前提诊断和不确定性。均值/SD 使用稳定居中与离差缩放；描述、清洗、bootstrap 与 R² 的所有分位数共用稳定线性插值，异号极值端点差溢出时共同缩放，不可安全表示则结构化失败；OLS 在居中缩放设计上判定秩并拟合，再回变换原尺度，按秩计算模型/残差自由度；秩不足时原设计最小范数系数仅作描述，系数级不可估计项明确为 NA。Welch ANOVA 的组内零方差返回结构化限制并保留组描述与图。
4. **可视化**：只读取统计 JSON 的 payload，输出 PNG、聚合数据和行级数据，以统计文件哈希绑定口径；直方图在归一化尺度布局、原值另存逐 bin 边界、计数、成员源行和每条记录 bin 归属。实际检查字体字符覆盖；无 CJK 字体时绘制可读 ASCII 别名，并在阶段、`figures.json` 和报告保留警告及原标签映射。
5. **报告**：由 JSON 自动回填，按表/行/列精确核对统计单元格，并核对所有图的源行；直方图逐 bin 独立重算，失败则不签发通过报告。

最终 `result.json` 保留 `case_id`、原 `output_contract` 及其全部字段，写真实 `status/sources/uncertainty/change_records`；递归核验深层 `type/properties/required/items` 与必填占位符，JSON Schema `number/integer` 兼容有限 Decimal/float/int 及零小数部语义，bool、字符串和非有限值仍拒绝；违规给 JSON path 且不得 success，主结果按实际值填充、未知字段保留。同时交付清洗表、统计、图、报告、计划、代码副本、日志和 checkpoints。同一命令加 `--resume` 可复用哈希验证通过的检查点；输入/规则/代码变化必须换新 work 目录。发布采用验证后的目录原子替换；失败时只含本次验证通过的上游和当前失败证据，不复制篡改 artifact、不保留旧 `consistency.passed=true`，回滚失败返回 4；异常后仅清理本次自有 staging，不扫描删除用户相似名称目录。

**合成示例**：输入为合成 SQLite（treatment、response、dose_g），计划见 `assets/analysis_plan.example.json`。示意输出为 `status=success`、两张分组图、描述/推断 JSON、自动回填报告和一致性清单。此例不是正式案例，不含 UCI 答案。

适用边界：单关系表、独立观测横断面分组比较和 OLS；不自动支持多表 join、配对/重复测量、混合模型、时间序列、生存或因果识别。自动设计识别必须经 task/数据字典复核，输出以 `design_origin=auto|explicit` 区分来源。

维护与复用：编排、计划、导入清洗、统计、图/报告和公共工具分别位于独立脚本；新增统计或图形须同步增加独立复算、报告单元格与图源行核验。版本和实际依赖记录在输出 `evidence_manifest.json`，代码变化后必须使用新 work/output，不能复用旧代码哈希检查点。维护回归应覆盖长小数、非默认 alpha、有限极值及独立 Decimal 分位数、JSON 数值合同正误类型、大截距与真实共线 OLS、整数域、CJK 降级、回滚清理，以及秩不足、零方差、自动设计、直方图逐 bin、报告篡改、恢复和三类 checkpoint 防篡改。未实测的依赖版本兼容性与相对基础 Agent 增益不作声明。

## 好效果

以下均为**真实合成开发试验，不是正式案例结果、不是基础 Agent 对照、不是官方成绩**：

最终阻断修复复核证据位于 `../trials/final-revision/`：

- py310 独立验证器真实退出 **0**，**169/169** 项检查通过；15 次产品 CLI/故障注入退出码均符合预置语义。正常五段数值合同实际 `status=success`、`schema_valid=true`，`mean=3.5`、`confidence_level=0.8`；故意把 mean/confidence 错定为 string 的合同仍退出 3、状态 partial 并定位两个类型错误。
- `[-1e308,1e308]` 的 Q1/中位数/Q3 分别为 `-5e307/0/5e307`，与独立 Decimal 参考一致，stderr 不再出现分位数溢出警告。另有 40 个独立 Decimal 分位数参考，覆盖异号/同号极值、常规奇偶样本、n=2、重复值、大截距小增量和 subnormal；常规数据与 NumPy linear 完全一致。极值中位数填补和 IQR 清洗路径也通过。
- 长小数、80% CI、同号极值、SQLite 恢复、空表、Int64 边界/越界、字段碰撞、数组 items 和占位符等相关回归同步通过。证据/包审计真实退出 **0**，**17/17** 项通过；详见 `verification_summary.json`、`quantile_decimal_reference.json`、`audit_summary.json` 和 `../reviews/final-revision.md`。

第 3 次改写后的复核证据位于 `../trials/revision3/`（工作区路径 `bohrium/p2/agent-6aefb2fd/trials/revision3/`）：

- 六套最终验证器在 py310 的实际退出码均为 **0**，合计 **373/373** 项检查通过，**88 次**产品 CLI/故障注入进程的真实退出码全部符合各自预置语义。最终清单见 `final_audit.json`；各套件 argv、stdout/stderr、检查和退出码文件均保留。
- 新独立数值套件 **30/30**、9 次进程退出码无偏差：长小数首行精确为 `1.000000000001`，四行 Decimal 参考均值 `0.500000000001`，产品 `0.5000000000010001` 在 1e-15 绝对容差内；`[8e307,9e307,1e308]` 均值 `9e307`、SD `1.0000000000000001e307`，完整直方图/报告通过；大截距 OLS rank=2、模型/残差 df=1/10，F=`73660.52294770483`、p=`1.1341131471814857e-20`、R²=`0.9998642604993166`，与独立标准化参考一致。
- `alpha=.20` 的组均值、Welch 差值、Hedges g、回归系数和 bootstrap 均为 80% CI；报告无固定 95% 标签，图例与 `figures.json` 同步。uint64 越界给 `INTEGER_OUT_OF_RANGE` 和源行/原值；真实 CJK 字体验证无缺字，强制无字体时给可视化警告、ASCII 别名和原标签映射；第二次 rename 故障实际退出 4，旧 output 逐字节回滚，本次 staging 清理且用户相似目录及文件保持不变。
- M3 C3 矩阵 **127/127**（20 次 CLI）、M3 补充攻击 **11/11**（4 次 CLI）通过；M2 全矩阵 **106/106**（23 次 CLI）、旧全回归 **71/71**（19 次 CLI）、边界套件 **28/28**（13 次 CLI）均在 revision3 新目录重跑通过。共线别名/自由度、深契约、失败隔离、checkpoint、报告定位、直方图逐 bin/source-row 负向检查均未回退。修订过程和开发期失败不冒充最终通过证据，详见 `../reviews/round3-revision.md`。

第 2 次改写后的历史复核证据位于 `../trials/revision2/`（工作区路径 `bohrium/p2/agent-6aefb2fd/trials/revision2/`）：

- py310 重跑 M2 矩阵：验证器退出 0，106/106 检查通过，23 次产品 CLI 实际退出码均符合预期。原 Infinity 的 `INTERNAL_ERROR` 变为清洗阶段 `NON_FINITE`、退出 2、诚实 partial，并保留导入/逐格审计；深契约错误类型和嵌套必填缺失均定位到 JSON path，退出 3，不再误报 success；artifact 篡改退出 2，失败 output 不含篡改 cleaned 或旧报告，当前 consistency 为 false。
- 原 revision1 全回归在 revision2 隔离目录重跑：退出 0，71/71 检查通过、19 次 CLI 退出码符合预期；rank/df、零方差、自动直方图 bin、报告定位和 19 个核心产物确定性未回退。
- 新增边界验证器退出 0，28/28 检查通过，13 次 CLI 退出码符合预期；覆盖 CSV/JSON/SQLite 的 NaN/±Infinity、描述/分组/回归、全非有限字段、嵌套数组 items/根类型/空占位符、已有成功 output 后的失败 finalize/恢复及原子回滚。完整 argv、日志、断言见 `m2_regression.py`、`legacy_full_regression.py`、`boundary_verify.py` 及各自 JSON 证据。

以上均为合成开发验证，不是基础 Agent 对照，不证明相对质量或效率增益。

第 1 次改写后的历史复核证据位于提交目录相邻的 `../trials/revision1/`（工作区路径 `bohrium/p2/agent-6aefb2fd/trials/revision1/`）：

- py310 独立验证器退出 0，71/71 检查通过；19 次产品 CLI 的真实退出码全部与预期一致，完整 argv/stdout/stderr 见 `commands.json` 与 `command_logs/`。
- M1 完全共线 OLS 失败用例现退出 0、五段产物完整：独立复算 rank=2、模型 df=1、残差 df=28，F=4820.584802986111、p=6.87480401096941e-33，与输出在数值容差内一致；VIF 以 `Infinity`/`not_estimable` 序列化，别名系数推断为 NA。
- M1 单组零方差 Welch ANOVA 用例现退出 3、状态 partial，`ZERO_VARIANCE`/`not_estimable` 不再是 INTERNAL_ERROR；三组 n/均值/SD/CI 独立复算一致，新增 auxiliary 结局仍 passed，图和报告完整。
- 新增 n=rank 回归残差 df=0 的 `NOT_ESTIMABLE` 部分结果；自动描述设计实际产生 `design_origin=auto` 警告；直方图 5 个 bin 的边界、计数、成员源行及 12 条源数据独立重算一致；报告单元格改成全文其他位置仍存在的值也能被定位检查拒绝。
- 故障恢复、artifact/输入/参数三类 checkpoint 防篡改均重跑通过；恢复前后 import/clean/statistics manifest 字节不变，确定性重跑的 19 个核心产物一致。

早期开发轮次证据（仅用于历史对照）：

- 合成 SQLite 五段端到端运行两次均退出 0；原始 46 行、删除 1 个计划内精确重复后 45 行，response 缺失 1 个且 dose 的有效 0 保留，g→mg 换算逐行独立复核通过。
- 两次独立 work/output 的 24 个核心产物（含统计、报告、PNG、图形数据、查询和原始快照）SHA-256 全部一致。
- response 的 Kruskal–Wallis 结果由独立脚本复算一致：H=27.857979797979795，p=8.927226389548071e-07，epsilon²=0.6306824340970681，bootstrap 95% CI [0.5370206226694083, 0.7614148035774218]。
- 在 visualization 注入真实失败：首次退出 2、`result.json=partial`；加 `--resume` 后退出 0，import/clean/statistics 三份 manifest 恢复前后逐字节哈希不变，失败 manifest 有归档。
- 合成 OLS 分支退出 0，自动排除 constant 零方差预测字段；独立复算系数和 R²=0.9056677146704445 一致。
- 零方差边界退出 3 并给 `partial`，其他字段仍完成；空表、缺列、类型不符、除零、编码错误和数据库失败 6 个子测试均以退出 2 返回预期结构化错误。
- 独立验证脚本共 26 项检查全部通过。未做基础 Agent 公平对照，因此不声称质量/效率相对增益。

无真实公开 GitHub URL，故不提供 `GITHUB_URL.txt`。
