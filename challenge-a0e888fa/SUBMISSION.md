# SUBMISSION

## 好任务

已发表汇总表在转录、存储和编码环节可能出现空白、sentinel、ND/检出限、完全重复、业务键冲突、单位写法和日期格式混杂。直接把这些问题转成 0、均值或“最后一行优先”，会把存储故障误当成科学现象，也使后续汇总无法追溯。

本作品聚焦一个明确问题：**依据当前案例的数据字典、逐指标单位/QC 规则和 workorder，对汇总表转录做字段级、确定性、可复核清洗**。价值不在于支持格式数量，而在于保留每个原值、新值、动作、原因和规则来源，并让报告数字能由结果表与日志重算。它明确不做总体统计推断，不填补缺失/无效源值，不自动修复异常。

## 好作品

入口为 `SKILL.md`，实际工具为 `scripts/clean_fields.py` 和 `scripts/package_result.py`，只依赖 Python 3.10+ 标准库。Agent 在正式运行时先读取 `/input/case.json`、实际 task.md、材料、数据字典和 output_contract，在 `/app/work` 生成当前案例的外置 JSON 规则，再执行清洗；合同工具先写 pending 骨架，再按真实退出码合并并验证 `/app/output/result.json`，深保留原合同字段、未知嵌套结构、数组内对象必需字段和 case_id。

核心能力：

1. CSV/TSV/JSON/SQLite 只读输入，源文件和规则快照、SHA-256、独占新目录输出。
2. 区分真正 0、空白、sentinel、未检测、低于检出限和非法值；BDL 保存 qualifier/阈值，不用 0 或 LOD/2 替代。
3. 显式单位映射与十进制无损输出，对实际输出做有理数逆换算；无舍入换算按 value/factor/offset 位数、小数对齐和指数跨度动态设置 Decimal `prec/Emax/Emin` 并检查可表示范围；支持超出默认指数范围的精确值和紧凑科学计数法 JSON 数字，所有算术失败统一进入 unresolved/自检；支持经 JSON Decimal 解析的非负整数 `decimal_places`、ROUND_HALF_EVEN 与半 ulp 容差；未知单位不猜。
4. 完全重复与业务键冲突分开处理；前者只有明确规则才排除后续行，后者全部保留并列差异列。
5. 全字段审计、行级 QC、变更 JSONL、字段统计和未决项；自检重读结果表，核对非空数、行数、日志数、重复组数及快照哈希，并直接由 audit 重算单位失败，杜绝混合列假 success。
6. 对空表、全缺失、严格解码失败、未知单位、主键冲突、损坏文件及输出拒绝提供非零退出和结构化失败/partial 证据。
7. 可执行 result 封装器提供 init/merge/validate，实测 success、partial、failed 及退出 0/2/1/3/4；数组模板逐项递归合并，最终校验重读 cleaning/error 证据，独立重算 status/exit_code/unresolved/self_check 关系、全部声明产物与快照哈希、最终路径和脚本哈希，拒绝 error 状态或退出码矛盾；不靠自然语言或自报布尔冒充合同保留。

`references/rules.md` 与 `references/rules.schema.json` 说明复用接口，`references/data_dictionary_template.csv` 提供须替换示例行的数据字典登记模板，`examples/` 提供明确标注的合成输入、规则与合同。适用边界：单文件/单记录表/单 SQLite 表，不做模糊实体解析、跨表合并、缺失填补或统计建模；全量审计不是超大表流式方案。维护时需同步规则/schema/文档并重跑正常、partial、失败、确定性、舍入与合同三状态回归。

## 好效果（仅真实本机合成试验，不是官方成绩）

第 3 次修订使用指定 Python 3.10 实际执行五套独立 CLI 测试，共 **201 个子进程、751 项断言全部通过**，五个最终 runner 的真实退出码均为 **0**。逐条 argv、预期/实际退出码、stdout/stderr、耗时和断言保存在开发试验 `trials/revision3/`（不在提交 Skill 内），测试未 import 提交实现。

- C3 攻击完整回放：52 个子进程、100/100 检查通过。数组合同、SQLite/JSON 空表、长 offset/指数对齐和原状态攻击保持通过；`1E+1000000` 单行及混合正常行均精确保留并真实退出 0，未再丢值，状态与计数一致。partial/unresolved/self-check 矛盾、merge 后 cleaned 篡改和 success error 均被拒绝。
- 旧回归完整重跑：C2 44 个子进程、107/107 检查，第 1 轮 43 个子进程、452/452 检查，第 2 轮新增攻击 25 个子进程、46/46 检查，全部通过。正常合成 CSV 仍为 10→9 行；2000 行/14000 个审计单元格、四种格式、舍入、故障注入及合同递归保留均保持原行为。
- 新增边界：37 个子进程、46/46 检查通过。`1E-1000000` 精确成功且输出紧凑；达到 Decimal 安全运算边界的正/负有限指数分别真实退出 2，audit/计数/unresolved/self_check 一致。对 cleaning_result 声明的 8 类产物逐一在 merge 后篡改，validate 均真实退出 1，恢复后均为 0；error.exit_code 矛盾及空 code/缺 message 的 merge 均退出 1。

这些结果只证明本机合成数据的运行行为；**没有加载基础 Agent 做公平对照，没有正式三案例结果，没有官方分数或相对增益结论，也没有 GitHub 公开链接**。真实 ACL、磁盘满、中断、服务暂停恢复及超大表内存仍未实测；故障注入不等于磁盘满，2000 行也不是大规模压力认证。正式案例效果须由平台独立测评。
