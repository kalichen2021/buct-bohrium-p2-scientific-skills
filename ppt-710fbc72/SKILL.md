---
name: academic-pptx-template-adapter
description: 用跨平台 Python 标准库直接处理 PPTX 的 ZIP/OOXML，将论文或既有内容稿真实适配到指定 master/layout/placeholder/theme，并交付可编辑整册、页级证据、字号/版心/图片比例检查及诚实导出记录。适用于“论文+模板+可选起始稿→PPTX+PDF/PNG”；无渲染器时保留 PPTX 并标记 partial。
---

# 学术 PPT 模板与格式适配

## 原则与边界

- 以 `/input/case.json`、`task.md` 和实际材料为准；先识别模板、起始稿、论文及图表，不按文件名猜内容。
- 核心只用 Python 标准库；不使用 python-pptx，不安装依赖。提交包内工具为 `tools/pptx_adapt.py`，安装后调用 `/skills/weekly-skill/tools/pptx_adapt.py`。
- 指定模板是事实来源：不得用新建默认主题冒充。每页须有 slide→slideLayout→slideMaster 关系；主题字体和主题色保留。
- 原生文本、表格和备注可编辑；PNG/JPEG 图以 contain 等比缩放，不拉伸。复杂 SmartArt、宏、矢量图或原生图表若不迁移，须明确记为限制，不能谎称完整保留。
- 所有运行文件放 `/app/work`，最终产物放 `/app/output`。先保存可用 PPTX 和 `result.json`，再迭代。

## 1. 读取合同并检查输入

1. 读取原始 `case_id` 和完整 `output_contract`，记录页数、受众、时长及材料约束；最终逐字段保留，不能换成自定义合同。
2. 若已有内容稿，记为 `DRAFT`；若只有论文/材料，先从实际内容建立页级计划，再生成文字内容稿。
3. 对模板和起始稿分别执行：

```bash
python /skills/weekly-skill/tools/pptx_adapt.py inspect TEMPLATE.pptx --output /app/work/template-before.json
python /skills/weekly-skill/tools/pptx_adapt.py inspect DRAFT.pptx --output /app/work/draft-before.json
```

4. 从报告读取真实 layout 名称、placeholder type/idx/box、master、theme 和页面尺寸。缺 layout/placeholder、图片缺失、ZIP/CRC 异常都要结构化记录；不得静默换模板。

## 2. 建立页级计划

在 `/app/work/plan.json` 写 `case_id`、`source_material`、`uncertainties`、`slides`。每页字段：

- `layout`：inspect 报告中的真实名称；`title`、`claim`、`notes`。`claim` 会以 18 pt 的 `SLIDE_CLAIM` 真正显示在每页，不只是写入 evidence/notes；可用英寸 `claim_box` 调整位置，并同步避让正文、表格和图片。
- `body`：字符串或段落数组；或 `columns`（双栏）；表格页用 `table.rows`，它仍是可编辑表格。段落可用 `{"text":...,"bullet":false,"bold":true,"size":20,"color":"accent1"}` 形成无 bullet 的栏标题，其余项目保留 bullet。
- `sources`：短引用；`source_locators`：PDF 页、章节、图/表、必要的文本行及关键 `excerpt` 短精确摘录；工具对空白归一化摘录计算 UTF-8 SHA-256，并在 `source_material.text` 可用时做包含校验。`source_footer` 为页脚短格式。
- 图片页用 `image.path/caption`，路径相对 plan；可选 `box:[x,y,w,h]`（英寸）。表格/callout 也支持英寸 `box`。
- 每页一个主张，数字、单位、图号直接对照原文；源内冲突并列披露。备注写讲解顺序和限定条件。

只有文字材料时可生成内容稿（这是中间稿，不替代指定模板）：

```bash
python /skills/weekly-skill/tools/pptx_adapt.py build --draft --plan /app/work/plan.json --output /app/work/content-draft.pptx
```

## 3. 整册适配

```bash
python /skills/weekly-skill/tools/pptx_adapt.py adapt \
  --template TEMPLATE.pptx --draft DRAFT.pptx \
  --plan /app/work/plan.json --case /input/case.json --out-dir /app/output
```

工具克隆目标 master/layout/theme，移除模板示例页，给每页重连命名 layout，并生成 `adapted.pptx`、`evidence-map.json`、`ooxml-evidence.json`、`layout-report.json`、`versions.json`、`render-record.json`、`result.json`。

- 字号下限与 `check` 完全一致：标题 ≥28 pt；副标题、正文、claim、callout 及其他普通文本 ≥18 pt；表格单元格 ≥16 pt；图注 ≥11 pt；来源页脚 ≥10.5 pt；页码 ≥10 pt。封面标题可用 34 pt。模板另有更严格要求时从严。
- `check` 对普通形状及每个非空原生表格单元格检查上述下限和文字适配估算；任一已知正文 run `<18` 即 `FONT_BELOW_FLOOR`，不能用 16 pt 兜底。未知继承字号产生 `FONT_SIZE_UNKNOWN`，不静默算作通过。
- 所有文本用 `noAutofit`。溢出时优先删重复、改写、拆成续页或调整容器；不得靠极小字号硬塞。静态适配估算不能替代渲染检查。
- 多页标题位置、页脚、页码、版心和主题一致；不能只做封面或前几页。
- `LAYOUT_MISSING`、`PLACEHOLDER_MISSING`、`IMAGE_MISSING`、`CLAIM_MISSING` 等替代/缺项必须结构化记录，并说明回退位置；plan 的 claim 不得只留在证据或备注中。

## 4. 导出并逐页复核

`adapt` 自动寻找 soffice/libreoffice，先转真实 PDF；有 pdftoppm 时再生成逐页 PNG。也可显式执行：

```bash
python /skills/weekly-skill/tools/pptx_adapt.py render /app/output/adapted.pptx --out-dir /app/output
python /skills/weekly-skill/tools/pptx_adapt.py check /app/output/adapted.pptx --output /app/work/final-static-check.json
```

- 打开全部渲染页，检查裁切、重叠、字体/符号、图例坐标轴、图片缺失及整册一致性；把逐页结论写入 `visual-review.json`。
- 静态文字适配只是估算，不能替代真实渲染。发现溢出后修改 plan 并重跑适配、检查和导出。
- 无 soffice、PDF 失败或 PNG 工具缺失：仍交付 PPTX，`status=partial`，在 `export_issues` 写实际代码/退出码；不得伪造预览或将状态写成 success。
- 可在 Skill 外可选使用本机 PowerPoint 做独立打开、导出和原生边界验证，但它不是核心依赖；不得为此引入 PowerShell 运行依赖，也不得用外部验证把核心 `partial` 静默改写为 `success`。
- `check` 退出码 2 表示布局失败；`render` 退出码 3 表示无完整渲染。`adapt` 即使退出 0 也必须读取 result 的 status。

## 5. 最终合同与异常

`result.json` 必须含原样完整的 `output_contract`、正确 `case_id`、实际文件路径、来源覆盖、版本/哈希、修改记录和不确定性。资源、字体、导出分别写入 `resource_issues`、`font_issues`、`export_issues`。字体未枚举时明确 unknown，不能声称未替换。

若工具提前异常，仍在 `/app/output/result.json` 写 `failed` 或 `partial`、原合同、错误类型/消息和已保存文件。官方固定案例不可用时，只能把其他试验标为 public/local，不能冒充正式结果。

## 本地最小冒烟（非正式案例）

```bash
python /skills/weekly-skill/tools/pptx_adapt.py make-template /app/work/smoke-template.pptx
python /skills/weekly-skill/tools/pptx_adapt.py inspect /app/work/smoke-template.pptx --output /app/work/smoke.json
```

预期 1 个真实 master、5 个命名 layout 和主题记录；此例只验证工具，不是科研答案。
