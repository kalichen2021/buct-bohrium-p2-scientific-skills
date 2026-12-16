# 规则与产物参考

## 1. 规则原则

规则只能来自当前案例的数据字典、逐指标单位/QC 约束和明确 workorder。示例中的 `ND`、`-999`、单位及上下限不是通用事实，不能套用到其他案例。列名必须逐字匹配输入；脚本不会猜测列语义、猜测旧编码、填补缺失/无效值、盖帽异常值或选择业务冲突的“优胜行”。

`references/rules.schema.json` 描述可写字段；脚本在运行时还会校验结构和未知键，拼错的规则键会非零失败而不是被静默忽略。建议规则中的因子、偏移和上下限写成十进制字符串，避免规则编辑工具先把它们转成二进制浮点数。

## 2. 输入与调用

```text
python <SKILL_DIR>/scripts/clean_fields.py \
  --input <只读源文件> --rules <案例规则.json> \
  --output-dir <新目录或空目录> --case-id <原case_id>
```

- 格式由 `--format`、`input.format` 或后缀确定，支持 CSV、TSV、JSON、SQLite。
- CSV/TSV 默认严格 UTF-8 BOM 解码；可在 `input.encoding` 明确指定编码。`auto` 只识别 BOM/UTF-8，不猜 GBK 等旧编码。乱码风险应在规则中记录并由人工确认编码。
- 分隔符可显式指定；`auto` 只在 `,`、制表符、`;`、`|` 中检测并写 warning。
- JSON 可为记录数组，或以 `input.records_path` 指向嵌套记录数组；拒绝重复对象键和非对象记录。
- SQLite 必须给 `input.table` 或 `--table`，以 URI `mode=ro` 和 `PRAGMA query_only=ON` 查询。
- 原始文件只读，输出采用独占创建；非空输出目录会被拒绝，不能覆盖源文件或上次结果。

## 3. 字段规则

### 3.1 缺失、未检测和检出限

识别顺序为：null/空白与 `missing_tokens` → `sentinels` → `not_detected_tokens` → 检出限 → 类型解析。

- 真正数值 `0` 不在任何缺失 token 中，始终保留为 JSON 数字 `0`。
- 空白/null 的状态是 `missing_blank`。
- 例如仅在字典明确说明时写 `"sentinels":{"-999":"sentinel_missing"}`。
- 例如仅在字典明确说明时写 `"not_detected_tokens":["ND","未检测"]`，状态为 `not_detected`。
- `below_detection_limit_prefixes:["<"]` 可把 `<0.01` 解析为 qualifier `<` 和阈值 `0.01`；`cleaned` 数值仍为 null，不拿 LOD/2 等值替代。阈值在单位换算时也做逆核验。
- `below_detection_limit_tokens` 用于没有数值阈值的显式 censored token；阈值留空。
- 未配置的语义不会被猜测。例如没有 ND 规则时，`ND` 对数值字段只是 invalid，而不是自动解释为未检测。

### 3.2 数值、单位与范围

```json
{
  "type": "number",
  "unit": {
    "column": "unit",
    "target": "mg/L",
    "mapping": {"mg/L": "1", "μg/mL": "0.001", "µg/mL": "0.001"}
  },
  "valid_range": {"min": "0", "max": "1000"},
  "out_of_range_action": "flag_keep"
}
```

- `mapping` 的键是允许的源单位写法，值是乘法因子，或 `{factor, offset}` 对象；换算公式为 `target = source * factor + offset`。
- 也可写固定 `source/from`、`target/to`、`factor`、`offset`。
- 所有换算对实际输出的十进制值做有理数逆换算。未指定舍入时必须精确还原；Decimal 上下文精度按 value/factor 系数位数、乘积与 offset 的指数位置和小数对齐跨度动态设置，长 offset 不会先被固定 80 位上下文截断。`Emax/Emin` 也按本次运算的指数跨度设置并检查 `MAX_EMAX/MIN_EMIN/MAX_PREC`，因此 `1E+1000000`、`1E-1000000` 的恒等换算可精确完成；未请求舍入时 Inexact/Rounded/Overflow/Underflow 均不被静默接受。无法安全表示或逆核验失败时统一记一次 `roundtrip_failures` 和 `unit_roundtrip_failed` unresolved，将 audit 标为 `roundtrip_failed`、自检置失败并以 partial 结束，不能因同列有其他正常值而报 success。显式 `decimal_places` 使用 ROUND_HALF_EVEN，并只允许由该舍入引入的半 ulp 逆差（源单位容差为 `0.5 × 10^(-decimal_places) / abs(factor)`，含等号边界）。
- `decimal_places` 接受 JSON/schema 意义的非负整数，包括经 Decimal 装载的 `0/1/2` 和数值上为整数的 `1.0`；bool、负数、小数和字符串均拒绝。规则装载时即规范化，避免把合法配置误报为内部类型错误。
- 单位列同步为目标单位，并单独记录原标签、新标签、动作和规则来源。未知单位不换算，状态 `unknown_unit`，整个运行为 partial。
- 默认不做有效位舍入。十进制通过自定义 JSON 序列化直接输出为 JSON 数字，不先转 float；CSV 中也保留十进制文本。序列化使用 Decimal 的精确定点或科学计数法 JSON 数字表示，避免把极端指数强制展开为巨额定点字符串；超大运算系数只在十进制元组层无损删除尾随零，不调用默认精度上下文、不舍入有效数字，普通表示如 `1.2300` 不变。
- `thousands_separator`、`decimal_separator` 只在明确配置时处理。
- `valid_range` 在目标单位值上执行。`flag_keep` 保留异常原值并加 QC 标记；只有 workorder 明确要求时才用 `flag_null`。没有自动盖帽或分布推断。
- 无法解析/非有限数值默认 `marked_invalid` 并输出 null；`invalid_action:"keep"` 可明确保留。无论哪种都保留原值和原因。

### 3.3 字符串、日期时间

- 字符串只有 `normalize.trim/casefold` 显式开启时才改值；比较 token 时的临时 trim/casefold 不等于修改输出。
- `allowed_values` 可标记非法类别；动作仍由 `invalid_action` 控制。
- 日期必须配置 `input_formats`，默认输出 `%Y-%m-%d`。无效日期不滚动或猜测。
- datetime 使用 `input_formats` 和 ISO 8601 输出；`require_timezone:true` 时缺少时区会失败该单元格。只有 `assume_timezone:"UTC"` 可显式补 UTC 语义，其他时区名不被猜测。

## 4. 重复记录

```json
{
  "duplicates": {
    "exact_action": "exclude",
    "business_key": ["sample_id", "date", "replicate"],
    "key_normalization": {"trim": true, "casefold": true}
  }
}
```

- 完全重复按所有源字段的原值和字段是否存在分组；不由清洗后的相同值倒推源行相同。
- `flag` 保留所有完全重复；只有明确 `exclude` 才排除每组后续行。保留/排除均进入 `duplicates.csv`、`row_qc.csv` 和 `changes.jsonl`。
- 业务键默认仅为比较而 trim/casefold；不会因此改原字段。标准化日期等清洗结果可作为键。
- 同一业务键但源内容不同是 `business_key_conflict`，全部保留、列出差异列、状态 partial；绝不按“最后一行”等习惯静默选行。
- 缺失业务键不能参与去重，会记 unresolved。完全重复先按显式规则处理，再对保留行判业务冲突。

## 5. 输出与状态

| 文件 | 内容 |
|---|---|
| `input_snapshot.*`、`rules_snapshot.json` | 原输入与规则快照；SHA-256 复核 |
| `cleaned.json` | 主结果，保留十进制 JSON 数字；记录语义说明 |
| `cleaned.csv` | 同一保留行的可编辑表；空单元格必须结合 audit 状态解释 |
| `audit.csv` | 每个输入行 × 每个字段：定位、原值、新值、动作、原因、状态、规则来源、是否纳入输出、qualifier、LOD、目标单位、逆核验 |
| `changes.jsonl` | 所有非 kept 单元格事件及重复组事件 |
| `row_qc.csv` | 行级问题、排除状态与原因 |
| `duplicates.csv` | 完全重复与业务键冲突组、成员、差异列和动作 |
| `cleaning_result.json` | case_id、输入版本、字段统计、未决项、review 项、自检、产物哈希 |
| `manifest.json`、`run.log` | 运行版本与确定性信息、实际计数 |
| `error.json` | 可写输出目录中发生失败时的结构化错误；不伪造主结果 |

`missing_rate` 定义为 `unavailable_or_censored / input_records`，包含空白、sentinel、ND、BDL、invalid、未知单位、逆换算失败，以及被显式 `flag_null` 的越界值；保留的越界值不计入。各语义另有独立计数。`changed_cells` 包含解析、标记、排除前的单元格处理及单位标签更新，不等于“源数值被修正”的数量。

转换统计有两种不同口径：顶层 `unit_statistics.successful_value_conversions` 统计所有通过逆核验的非平凡换算执行（含 BDL 阈值、越界保留和越界置 null）；字段级 `field_statistics.<column>.unit_conversions` 只统计最终 audit 动作为 `converted_unit` 的单元格。因此对账式为“顶层 = 各字段 unit_conversions 之和 + 最终动作属于 BDL/越界且实际执行了非平凡换算的审计行数”，两者不应被当作同口径；未知单位、非法值和逆核验失败不计成功换算。

自检重读 `cleaned.json`，核对保留行数、审计单元格数、快照 SHA-256、单位逆核验、字段非空数（结果表与审计双向）、变更日志条数和重复组数。单位检查同时直接统计 audit 中的 `roundtrip_failed`，不能只信辅助计数器。任何失败都会记 `internal_consistency_failure` 并使状态 partial；字段统计另含 `roundtrip_failed` 计数，顶层失败数、unresolved、audit 与自检可交叉重算。

- 退出 `0`：流水线完成；可能仍有明确保留的 out-of-range review 项。
- 退出 `2`：已写出可用的部分产物，但有 unknown unit、业务键冲突、缺失业务键、全字段不可用或自检失败等 unresolved；必须保留并如实上报。
- 退出 `1`：编码、损坏文件、无效规则等处理失败；检查 `error.json`。
- 退出 `3`：空表/零记录。
- 退出 `4`：输出目录非空、不可写或其他 I/O 失败。权限不足时可能无法写 error.json，以 stderr 为准。

## 6. result.json 封装与合同校验

`scripts/package_result.py` 提供三个真实子命令：`init` 独占创建 pending 骨架，`merge` 按清洗进程实际退出码生成 success/partial/failed，`validate` 重读结果并逐键检查。合并从原 `output_contract` 的深副本开始，只更新合同已有的标准字段（`case_id`/`status` 除外），因此未知根字段、嵌套 marker、数组和未更新的 null 均保留；被更新字段的 JSON 类型必须一致，null 可作为可填占位。非空数组采用等长、按索引的模板语义，对每个数组元素递归合并并检查对象键/locator/null；长度变化会退出 1，而不是静默删项。原合同中的空数组不限制实际更新项数。

```text
python <SKILL_DIR>/scripts/package_result.py init --case <case.json> --output <result.json>
python <SKILL_DIR>/scripts/package_result.py merge --case <case.json> --output <result.json> \
  --cleaning-dir <清洗目录> --exit-code <真实退出码> --command '<实际命令>' [--stderr-file <stderr文本>]
python <SKILL_DIR>/scripts/package_result.py validate --case <case.json> --result <result.json>
```

退出 0/2 必须提供匹配 case_id、状态和自检的 `cleaning_result.json`；success 要求自检通过且 unresolved 为空，partial 要求非空 unresolved/失败范围。最终 `validate` 对含运行证据的结果重新计算退出码 `0/2/1/3/4` 对应的 `success/partial/failed`，拒绝 status 矛盾、非法/缺失 exit_code，以及与重算结果不符或非布尔的 `quality_checks.status_matches_run_exit`。它还会重读 cleaning_result，重算 `self_check.passed = all(self_check.checks)`，核对最终 unresolved/self_check 与清洗证据一致，并从 audit.csv 重算单位失败数及对应 unresolved；failed 必须自检失败，不得带 success/partial 清洗表证据。

merge 与每次独立 validate 都对 cleaning_result 声明的全部清洗产物重算 SHA-256，包括 cleaned、audit、changes、duplicates、row_qc 及输入/规则快照，同时核对原输入/规则哈希、最终产物路径绑定和 `reproducibility.clean_fields_sha256`。`artifact_sha256_verified` 只列实际完成哈希核验的 8 类声明产物；cleaning_result/manifest/run.log 是必需存在证据，不在没有声明哈希时伪称已核验。最终结果若以 `{path, sha256}` 声明其他产物，也会重算该哈希。

退出 1/3/4 形成 failed，只收录实际存在的 error.json，不伪造清洗表；没有错误文件时仍保留真实退出码、stderr 或“无可用错误证据”说明。error.json 若存在，根必须是匹配 case_id 的对象，`status="failed"`，`error.code/message` 为非空字符串；新版清洗器还写根 `exit_code`，merge/validate 会核对该值及错误副本与真实退出码一致。error.status/exit_code 矛盾或错误结构不完整时 merge/validate 均退出 1。封装器自身退出 0 仅表示 JSON 封装/校验通过，清洗真实退出码保存在 `reproducibility.exit_code`。

## 7. 边界、维护与复用

单文件、单记录表/单 SQLite 表；不做跨表实体解析、模糊重复合并、总体统计推断、假设检验、自动缺失填补、自动异常修复或旧编码启发式猜测。大表会产生 `行数 × 列数` 的全量审计，不是流式低内存实现。无规则列原样保留并标 `unruled`，其语义不会被擅自推断。真实 ACL、磁盘满、中断、服务暂停恢复及正式案例表现不能在无相应环境时预先承诺。

复用时保持两个脚本同级并使用相对 `<SKILL_DIR>`；`references/data_dictionary_template.csv` 用于登记字段语义、单位、QC 与来源定位，再人工转成案例规则，示例行必须替换。维护变更须同步 schema/文档并跑正常、partial、失败、确定性、舍入和合同三状态回归。不得把 unresolved 隐藏为 success，也不得把本机合成结果写成官方成绩。
