---
name: aggregate-table-cleaning
description: 当需要依据数据字典、逐指标单位/QC 规则和明确 workorder 清洗已发表汇总表转录（CSV/TSV/JSON/SQLite），并交付逐字段审计、重复/单位核验及可复核 result.json 时使用；不用于原始实验的总体统计推断、缺失/无效源值填补、自动异常修复或论文/海报生成。
---

# 汇总表转录的字段级清洗

## 目标与硬约束

把当前案例的材料和规则变成确定性、可复跑的清洗结果，而不是给一段通用建议。优先保证：源值可追、规则可追、动作可追、报告数字可重算。

- 这是**已发表汇总表转录的存储/编码故障清洗**，不是原始实验。不做总体统计推断或假设检验，不填补缺失/无效源值，不把未检测、低于检出限或空白改成 0。
- 只从当前案例的数据字典、逐指标单位/QC 约束和 workorder 生成规则。示例 token、单位、范围没有跨案例效力。
- 不假设存在 `quality-gold.md`、隐藏答案或任何预提取答案层。实际输入和原论文是事实依据。
- 原始材料只读；所有中间文件在 `/app/work`，最终可编辑结果在 `/app/output`。不覆盖输入或既有非空输出目录。
- 工具只依赖 Python 3.10+ 标准库，无需安装包，无随机操作。

## 正式案例运行流程

### 1. 先读合同和实际材料

1. 读取 `/input/case.json` 与实际 `task.md`（先在 `/input` 定位，不根据文件名猜内容）。逐项保留 `case_id` 和原始 `output_contract` 的**全部字段、字段名、类型和必需结构**。
2. 列出实际材料，读取数据字典、论文/汇总表、逐指标单位与 QC 规则、明确 workorder。记录来源文件、表/页/行定位；不要根据领域标签补造数据。
3. 将 workorder 拆成字段级动作：缺失/ND/BDL 语义、非法值、范围、单位、日期/编码、完全重复与业务键冲突、要求的统计或图表。若要求不明确，写 uncertainty，不自行创造规则。
4. 尽早在 `/app/output/result.json` 写诚实的合同骨架或 partial 状态，随后用实际结果更新；不能因后续失败只留下对话说明。骨架必须实际调用 `scripts/package_result.py init` 生成，而不是手工省略未知字段。

### 2. 在 `/app/work` 生成案例规则

参考 `<SKILL_DIR>/references/rules.md` 和 `<SKILL_DIR>/references/rules.schema.json`，写 `/app/work/rules.json`。列名逐字匹配，所有语义映射显式化：

- 区分 `0`、`missing_blank`、`sentinel_missing`、`not_detected`、`below_detection_limit`、`invalid`。
- 单位写源写法到目标单位的显式 factor/offset 映射；工具会核验逆换算。未知单位留作 unresolved，不猜。无舍入换算同时按实际位宽和指数跨度设置安全 Decimal `prec/Emax/Emin`；超出可表示范围时不得丢值后报 success，必须记 `unit_roundtrip_failed`、unresolved、失败自检并 partial。
- 越界默认 `flag_keep`；只有 workorder 明确时才 `flag_null`。不盖帽、不按均值/中位数填补。
- 完全重复只有明确 `exact_action:"exclude"` 才排除后续行；业务键冲突始终全保留并标记，不擅自选“最佳行”。
- 不把示例规则直接当作正式案例规则。

### 3. 真实执行，不伪造软件状态

设 `<SKILL_DIR>` 为当前安装 Skill 的目录（评测通常安装为 `/skills/weekly-skill`），运行：

```bash
python <SKILL_DIR>/scripts/clean_fields.py \
  --input /input/<实际材料文件> \
  --rules /app/work/rules.json \
  --output-dir /app/output/cleaning \
  --case-id '<原case_id>'
```

格式/编码/JSON records_path/SQLite table 可用命令参数或规则显式指定。多个独立表分别用不同的新子目录运行，再在 result.json 汇总；不要擅自跨表合并实体。

退出码必须真实记录：

- `0`：完成，QC review 项仍须报告。
- `2`：**已有部分产物**，存在 unresolved；读取 `cleaning_result.json` 和日志，最终状态如实写 partial，不能丢弃产物或声称完全成功。
- `1/3/4`：处理、空表或 I/O 失败；保留 `error.json`、stderr 和输入哈希（若已生成），在 result.json 写失败范围。权限问题不得伪称已写文件。

完整规则、状态与产物定义见 `<SKILL_DIR>/references/rules.md`。

### 4. 核对并只完成 workorder 要求的分析

- 打开 `cleaned.json`、`audit.csv`、`row_qc.csv`、`duplicates.csv`、`changes.jsonl`、`cleaning_result.json` 和 `run.log`，检查 `self_check.passed`、输入/保留行数、未决项及单位逆核验。
- 报告字段级缺失/异常/重复/转换统计必须取自 `cleaning_result.json`；若自行重算，直接由 `cleaned.json + audit.csv + changes.jsonl` 计算并核对，不手填数字。
- 只做 workorder 要求的描述性汇总、代码执行或图表。若要求图表，由真实结果表生成并保存实际 PNG/PDF 预览；没有要求不增加出版美化或总体推断。
- 对 out-of-range、未知语义、冲突、损坏/缺失材料逐项写 uncertainty/review；不把“已标记”说成“已修复”。

### 5. 最终 `/app/output/result.json`（必须执行工具）

以下命令均从实际文件生成结果。先初始化，再在清洗后合并；`$CLEAN_EXIT` 必须取上一条清洗进程的真实退出码，不得按期望填写：

```bash
python <SKILL_DIR>/scripts/package_result.py init \
  --case /input/case.json --output /app/output/result.json

# 执行第3节的 clean_fields.py 命令后：
CLEAN_EXIT=$?
python <SKILL_DIR>/scripts/package_result.py merge \
  --case /input/case.json --output /app/output/result.json \
  --cleaning-dir /app/output/cleaning --exit-code "$CLEAN_EXIT" \
  --command '<实际执行的清洗命令>'
python <SKILL_DIR>/scripts/package_result.py validate \
  --case /input/case.json --result /app/output/result.json
```

若需保留 stderr，清洗时重定向到 `/app/work/clean_fields.stderr`，合并时增加 `--stderr-file /app/work/clean_fields.stderr`。退出 4 且目录不可写时没有 error.json 也可以合并：工具只列真实存在的产物，并把缺失证据写入 quality_checks/uncertainty。多表分别清洗时，逐表保留 cleaning_dir、退出码和证据，在合同已有字段中汇总；不能把其中一个成功子进程当作整体成功。

工具在深副本上递归合并，保留 output_contract 的原始根字段、未知嵌套字段、数组和 null；`case_id` 强制等于 case.json，已声明的非空字段类型不得改变。非空合同数组按相同位置逐项递归合并，更新项数必须一致，否则明确退出 1；空数组可填入实际列表。`validate` 会递归到数组内对象检查必需键、locator、nullable null 和类型，并在存在这些证据字段时重新计算 `reproducibility.exit_code → status`，核对 `quality_checks.status_matches_run_exit`，不信任自报布尔。成功/部分/失败由真实退出码 `0/2/1/3/4` 决定；validate 会重读 cleaning_result/error，重算详细 checks 的自检布尔，交叉核对最终 status、unresolved、self_check 与证据副本。success 必须自检通过且未决为空，partial 必须有非空未决范围，failed 不得携带成功清洗证据。merge 后每次 validate 都重算 cleaning_result 声明的全部清洗产物与输入/规则快照 SHA-256，核对最终路径绑定和 clean_fields 脚本哈希；只有实际核验哈希的产物才列入 `artifact_sha256_verified`。失败证据若存在，error.status、可选 error.exit_code、code/message、case_id 必须与真实失败一致，否则 merge/validate 均拒绝。工具自身退出 0 只表示封装/校验成功，不代表清洗成功。

合并后仍须核对：

- `status`：`success` / `partial` / `failed`，与工具退出和未决项一致。
- 主结果及 `artifacts`：清洗表、要求的统计/图表/代码/查询结果的可访问路径；产物真实存在。
- `sources`：每个输入的原始路径、快照路径、SHA-256，以及数据字典/论文的表、页或记录定位。
- `rules` 与 `reproducibility`：规则快照及哈希、脚本版本、实际命令/退出码、日志路径。
- `uncertainty` / `unresolved` / `review_items`：无法解释、需人工确认、失败查询及部分完成范围。
- `change_records`：引用完整 `changes.jsonl`，并概括逐记录原值→新值、动作、原因、规则来源；不要只给汇总数字。
- `quality_checks`：工具自检结果及合同字段完整性检查。

最终再读一遍 result.json，逐键对照原 output_contract；不得遗漏原字段、替换 case_id、编造来源、科学数据、图表或分数。正式成绩由平台生成，不在结果中自称benchmark增益。

## 最小调用示例（全部为合成示例）

**合成输入**：`<SKILL_DIR>/examples/synthetic_measurements.csv`；**合成规则**：`<SKILL_DIR>/examples/synthetic_rules.json`。从 Skill 根目录执行：

```bash
python scripts/clean_fields.py \
  --input examples/synthetic_measurements.csv \
  --rules examples/synthetic_rules.json \
  --output-dir /app/work/synthetic-example-output \
  --case-id synthetic-example
```

该示例的 `conc.unit.decimal_places=4` 实际走显式 ROUND_HALF_EVEN 分支；四位小数足以保留示例中的 `0.5` 和 BDL 阈值 `0.01`，不是跨案例通用的有效位规则。合同封装最小示例：

```bash
python scripts/package_result.py init \
  --case examples/synthetic_case.json --output /app/work/synthetic-result.json
# 上述清洗真实退出码为 0 时：
python scripts/package_result.py merge \
  --case examples/synthetic_case.json --output /app/work/synthetic-result.json \
  --cleaning-dir /app/work/synthetic-example-output --exit-code 0 \
  --command 'python scripts/clean_fields.py --input examples/synthetic_measurements.csv --rules examples/synthetic_rules.json --output-dir /app/work/synthetic-example-output --case-id synthetic-example'
python scripts/package_result.py validate \
  --case examples/synthetic_case.json --result /app/work/synthetic-result.json
```

**合成示意输出（不是正式案例结果，也不是官方成绩）**：

```json
{
  "case_id": "synthetic-example",
  "status": "success",
  "record_counts": {"input": 4, "retained": 4, "excluded_exact_duplicates": 0},
  "observations": {
    "S002": "500 μg/mL -> 0.5 mg/L，逆换算通过",
    "S003": "conc=null；audit.csv 标记 not_detected",
    "S004": "conc=0 与 zero_value=0 均保留"
  },
  "self_check": {"passed": true}
}
```

实际调用还会生成完整清洗表、全字段审计、变更日志、重复组、输入/规则快照和哈希，而非只有上述摘要。

## 维护、自查与复用边界

- 修改规则语义时先更新案例规则与 `references/rules.md`/`rules.schema.json`，保留来源定位并审查变更差异；新增单位必须给显式 factor/offset，不能靠单位名称猜测。`references/data_dictionary_template.csv` 仅是从字典到规则的填写模板，示例行必须替换，不能直接充当清洗规则。
- 修改脚本后至少重跑：正常 success、unresolved partial、处理失败/空表（含 SQLite 零记录）/写拒绝、重复运行逐字节一致性；单位代码另测 `decimal_places=0/1/2`、ROUND_HALF_EVEN 正负中点、半 ulp 等号边界、无舍入长 value/factor/offset 与指数对齐、超出默认 Emax/Emin 的精确换算和超出可表示范围的结构化 partial，以及负数/小数/bool/字符串拒绝；合同工具另测 success/partial/failed、未知嵌套字段、数组对象内删字段/改 locator/删 null、状态/退出码/unresolved/自报布尔矛盾、case_id 不符、缺失产物、merge 后逐项篡改全部声明产物及 error.status/exit_code/code/message。
- 每次自查须确认 `self_check.passed=true` 才能报 success，并用 `package_result.py validate` 重读最终 JSON。对照 `cleaned.json`、`audit.csv` 与 `changes.jsonl` 重算行数、非空数、缺失率和变更数；0/ND/BDL/sentinel/空白不得串义，冲突不得静默选行。
- 输出只接受新目录或空目录；权限不足、磁盘满或中断时可能只留下骨架、部分文件或 stderr，不得宣称未核实产物存在。本工具未实现故障恢复、断点续跑、超大表流式处理、跨表实体解析、模糊重复、缺失填补或统计推断。全量审计内存/空间约随 `记录数 × 字段数` 增长；真实 ACL、磁盘满、服务暂停恢复和正式三案例仍须由相应运行环境验证。
- 复用时复制整个 Skill 相对目录，保持 `scripts/package_result.py` 与 `clean_fields.py` 同级；只依赖 Python 3.10+ 标准库。不要把合成示例、来源路径、单位或 QC 阈值当作新案例事实，也不要为了提高 success 比例隐藏 unresolved。

