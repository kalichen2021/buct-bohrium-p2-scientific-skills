---
name: evidence-first-paper-deck
description: 将真实论文或研究材料按指定听众、时长、页数和模板转为可编辑学术 PPTX，并保留页级证据、非重复备注、OOXML 检查与真实渲染记录；适用于论文汇报、文献复盘和 starting deck 改编。
---

# 论文转学术 PPT：证据先行

## 输入与交付

读取 `/input/case.json`、`task.md` 及实际材料；不得按文件名猜论文内容。确认 `case_id`、完整 `output_contract`、听众、时长、准确页数、语言、模板、starting deck、软件/导出要求。工作文件放 `/app/work`，最终文件放 `/app/output`。

每个案例至少交付：
- 可编辑 `presentation.pptx`：原生文本、形状、表格化形状及每页 speaker notes；不能用整页图片替代。
- `slide_plan.json`、`evidence_map.json`：逐页主张、要点、视觉内容、备注、证据与不确定性。
- `result.json`：原样保留 `case_id` 和 **全部原始 output_contract 字段**，不得改成固定示例字段。
- `ooxml_check.json`、`render_report.json`；渲染成功时交真实 PDF/PNG 并记录检查。

## 执行流程

1. **先保存诚实状态**：材料缺失、PDF 加密/损坏、约束冲突或生成失败时仍写 `result.json`，状态为 `partial` 或 `failed`，列出已完成产物与原因。
2. **读取全文**：优先用已有 PDF 文本/OCR 工具；有 `pdftotext` 时运行 `pdftotext -layout paper.pdf work/paper.txt`。用换页符建立 1-based 物理 PDF 页码，勿与印刷页码混淆。扫描件或关键图表格式的文本不可靠时，渲染原 PDF 对应页并看图/OCR。
3. **建立证据账本**：记录研究问题、方法、关键结果、限制；每个数字保留值、单位、数据划分、指标、表/图/公式号、章节、物理页和必要原文。区分本文结果与他人基线、示意图与实验图、实测与估算、原文值与派生计算。发现版本或正文/表格冲突时并列披露，不静默择一。公式端口和机制措辞也须逐词对齐：自注意力的 Q/K/V 若来自同一层输出，应写“同一来源，经各自学习投影”，不得用 `Q=K=V` 暗示矩阵相等；原文若为 “We suspect … extremely small gradients”，应保留“作者推测/设计动机”和“极小梯度”口径，不得改成“控制梯度”或已单独实验证明的因果结论。
4. **重组而非切段落**：按“问题 → 方法 → 关键证据 → 消融/泛化 → 边界”选择主线，但须服从论文贡献。每页一个可判断的主张；准确满足页数，备注秒数之和等于总时长。只保留支撑主线的图表，不能把无证据推测写成结论。
5. **写 `slide_plan.json`**：顶层含 `case_id,title,paper,audience,duration_minutes,slide_count,slides`，可选 `font`。每页含 `claim,takeaway,seconds,bullets,visual,speaker_notes,evidence,uncertainty`。证据项含 `source,pdf_page,section,locator,supports`；可增加 `source_excerpt`。
6. **分离备注**：备注补充解释、过渡、限定条件和答问提示，不复述标题/要点；每页备注须不同。用中文口播时，数字读法与页面口径一致。
7. **检查模板**：解包/读取实际 PPTX 的 presentation、master、layout、theme、rels 和既有页面，记录尺寸、字体、页脚及必须保留的对象。有模板或 starting deck 时向 `build` 传 `--template`，保留其非页面资源和母版；不得把内嵌中性模板冒充指定模板。
8. **生成并复核**：运行下列 `build` 与 `check`。逐条把页面数字、图号、结论回查原 PDF；派生值须标公式。`visual.kind=bars` 不再直接绘制柱形和浮动值标签，而是一律降级为原生可编辑表格，保留标签、数值和可选说明；构建输出与 `evidence_map.json` 记录降级，`check` 验证实际页面已替换，避免末行图形侵入 takeaway/footer。OOXML 通过不代表科学内容正确。
9. **真实渲染**：运行 `render`，它先用 `shutil.which` 检测 `soffice`，再用跨平台 `subprocess` 导出 PDF；有 `pdftoppm` 时生成 PNG。实际逐页看图，检查溢出、遮挡、乱码、字体替换、图表对应和页脚。不得把自制示意图或缩略图冒充渲染。
10. **完成结果**：只有所需文件、科学复核、结构检查及实际渲染均完成才用 `complete`。无渲染器或渲染/看图失败时保留 PPTX，但 `status=partial`，明确“未渲染/未逐页检查”，记录命令、退出码和缺失项。

## 最小调用（接口示例，不是正式案例答案）

```bash
python /skills/weekly-skill/paper_deck.py build \
  --plan /app/work/slide_plan.json \
  --pptx /app/output/presentation.pptx \
  --evidence-out /app/output/evidence_map.json \
  --template /app/work/provided_template.pptx
python /skills/weekly-skill/paper_deck.py check \
  --plan /app/work/slide_plan.json --pptx /app/output/presentation.pptx \
  --case /input/case.json --result /app/output/result.json \
  --report /app/output/ooxml_check.json
python /skills/weekly-skill/paper_deck.py render \
  --pptx /app/output/presentation.pptx --outdir /app/output/rendered \
  --report /app/output/render_report.json
```

无模板时省略 `--template`，使用脚本内中性 OOXML 母版。`visual.kind` 接受 `flow/cards/table/formula/bars`；其中 `bars` 是兼容输入，实际强制采用可读表格而非柱图。仅需 Python 3 标准库；无需 python-pptx、PowerShell、PowerPoint 或 COM。渲染只依赖可选的 `soffice`，PNG 转换只依赖可选的 `pdftoppm`，均不得安装后冒充预装状态。

## 边界与失败处理

- 辅助脚本保留外部模板的 master/layout/theme 和非页面资源，但按计划替换页面与备注；若任务要求原样保留 starting deck 的页内锁定对象、 sections、动画、宏、嵌入 OLE 或特定占位符映射，须用 Python OOXML 做针对编辑并复查，否则标 `partial`，不得声称完整保留。
- 文本过多时先精简或拆页（页数固定则重写要点），不得靠极小字号隐藏溢出。字体不可用时选择已发现字体并记录替换风险。
- `render` 无 `soffice` 返回 3，渲染失败返回 4；这不是 PPTX 生成失败。`check` 的结构错误必须修复，不能仅写进不确定性。
- 不提交预写正式答案、不虚构对照提升、不覆盖输入文件；所有修改和复核写入 `result.json` 的变更记录。
