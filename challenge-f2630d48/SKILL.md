---
name: scientific-figure-text-correction
description: 按输入给定的正确文字或中英对照修正科研图标签并排版；支持确定性 SVG 文本补丁和真实栅格图编辑，保持非目标图形，输出指定语言图片、标签核对与完整 result.json。
---

# 科研图文字修正与双语排版

## 1. 读取契约，锁定范围
1. 读取 `/input/case.json`、`task.md` 和原图；记录 `case_id`、`output_contract`、目标位置、准确替换文字/中英对照、语言版本和字体要求。
2. 只使用输入明确给出的正确文本和对照。不得自创或“改进”翻译，不得删限定语、上下标、希腊字母、数字、单位或标点；提示语言不改变要求的图稿语言。
3. 只生成要求的中文、英文或双语版本。双语顺序照输入；换行不等于删词，也不额外生成其他语言版本。
4. 建立目标清单：对象/位置、原文、给定新文、语言、字体。冻结非目标文字、曲线、坐标轴、标记、颜色、箭头和逻辑关系。

## 2. 先排布，再出图
- 保留原字号层级和指定字体；长标签优先在自然语义边界换行，再适当缩小目标文字或调整其锚点/位置，不得缩写或改写。
- 检查目标文字边界：互不重叠、不越画布、不遮关键图形或其他文字；上下标不裁切，行距可读。
- 只改目标 `<text>`/`tspan` 的内容、位置、字号和换行。无法仅靠目标文字解决时如实报告，不擅动非目标图形。

## 3A. SVG：确定性替换
1. 保留原始 SVG，以 UTF-8 文本处理；不要用 XML 库重写整个文件。
2. 为每个目标记录完整且唯一的旧 `<text>…</text>` 和新元素，运行：
   `python /skills/weekly-skill/scripts/svg_text_tool.py SOURCE.svg PLAN.json OUTPUT.svg --audit AUDIT.json --labels LABEL_CHECK.json`
3. PLAN 为 `{"case_id":"…","language":"…","patches":[{"id":"…","old":"<text …>…</text>","new":"<text …>…</text>","expected_text":"…","expected_lines":["…"],"forbidden":["…"]}]}`。预期字符串逐字来自输入；`expected_lines` 仅表达排版换行。
4. 工具要求完整、唯一、同 id 的目标元素，只允许多层 `tspan`，核对文本/行并做反向补丁逐字节比较；还必须在最终整份 SVG 中逐项搜索所有 `forbidden`，而非只查目标节点。审计和标签核对以 `forbidden_absent`、`forbidden_checks`（含出现次数及行/列）记录结果；任一残留即退出 2、不得写最终 SVG，其他失败也同样停止，不得跳过。
5. 每次运行使用新建的空输出目录，`OUTPUT.svg` 必须不存在。工具先在同目录写临时文件，再以不可替换既有路径的硬链接原子发布；路径已存在或发布冲突即退出 2，绝不覆盖或删除预存文件。失败审计必须为 `output_written=false`、`output_sha256=null`，不得把内存候选内容或其哈希称为新产物。
6. 用宿主 SVG 渲染器实际导出 PNG 并打开检查。没有渲染器时只能交付真实 SVG 并按契约报告缺失，不得改扩展名冒充 PNG。

## 3B. PNG/JPEG：实际图像编辑
1. 必须调用宿主图像编辑工具（如 `generate_image`），把原图传入 `reference_images`；建议或重画相似图不算完成。提示写明目标位置、给定准确文字、语言顺序、字体/排版，并明确其余像素、图形、颜色和指示关系不变。
2. 中文、密集文字或精细符号使用精细编辑模式。多区域可分批编辑，每批复核先前目标和非目标区域；保存工具真实返回的 PNG/JPEG。
3. 不伪造 OCR。实际打开最终图逐项核对；错误、模糊或非目标被改时重试，仍失败则标记失败及限制，不能宣称通过。

## 4. 核对与交付
- SVG：程序核对所有目标文本/行、全部禁用旧字符串在最终整份文件中消失、非目标文字及反向字节审计；打开 PNG 检查重叠、遮挡、裁切和语言。栅格：实际打开最终图并比较非目标区域。
- 标签核对至少含 `case_id`、要求语言、逐项 expected/actual 或可见性、通过状态、检查方法及限制；未检查项不得写成通过。本例 `result.json` 的 `verification.forbidden_absent` 必须与审计的全文件禁用串结论一致。
- 在 `/app/output` 写实际图片和标签核对文件。按本案 `output_contract` 写 `/app/output/result.json`，含正确 `case_id` 和全部必填字段；键名、类型、路径严格照契约，不套固定 schema。`label_check`、`audit` 使用相对于 `result.json` 可解析且指向实际产物的路径。
- `result.json` 另记 `output_written`，仅在本轮实际写出 SVG 后为 true。失败时写 `status=failed`、`output_written=false`，`image`、`svg` 均为空字符串，不得引用预存的 `corrected.svg`、未生成的 PNG 或内存候选内容；`label_check`、`audit` 只指向本轮实际写出的失败记录，限制中明确旧文件不是本轮产物。调用方必须同时检查 `status=completed` 与 `output_written=true`，不得仅凭同名文件存在认定成功。
- 路径必须指向真实文件，状态与限制如实填写。最后重读并校验 JSON、字段和文件存在性，不输出未要求的语言版本。
