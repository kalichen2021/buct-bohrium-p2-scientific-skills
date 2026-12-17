# 论文转学术 PPT：证据先行的最小 Skill

## 好任务

论文汇报失败常常不是“没有 PPT”，而是页面主张与论文证据脱节：数字口径被改写、图表编号错位、备注复述页面、指定模板被破坏，或交付物只是一组不可编辑图片。本作品把转换过程约束为“全文读取 → 页级主张 → 证据映射 → 可编辑 OOXML → 结构检查 → 真实渲染”，让同行既能讲，也能按物理 PDF 页码、章节和图表复核。

适用边界是论文/研究材料的学术演示组织，不替代论文精读、科研绘图或实验结论生成。材料缺失、约束冲突、模板特殊对象和渲染失败必须显式报告。

## 好作品

提交本体只包含：

- `SKILL.md`：仅 `name/description` frontmatter，说明触发条件、输入输出、执行流程、接口示例、失败处理和边界。
- `paper_deck.py`：一个小型 Python 3 标准库辅助脚本，内嵌中性 OOXML 母版；支持外部 PPTX 模板、原生可编辑页面与备注、证据映射、关系/ZIP/XML 检查和可选真实渲染。`bars` 输入强制降级为可编辑表格并在 build/evidence/check 留痕；计划中的 `Q=K=V` 矩阵等式误导会被明确拒绝。
- `SUBMISSION.md`：本说明。

运行时读取实际 `case.json`、`task.md`、PDF、模板和 starting deck，完整保留原始 `case_id/output_contract`。Agent 先形成带物理 PDF 页码和图表定位的 `slide_plan.json`，再调用：

```bash
python /skills/weekly-skill/paper_deck.py build --plan /app/work/slide_plan.json --pptx /app/output/presentation.pptx --evidence-out /app/output/evidence_map.json --template /app/work/template.pptx
```

随后调用 `check` 和 `render`。核心生成/编辑不需要 python-pptx、PowerShell、PowerPoint 或 COM。`render` 优先检测 `soffice`，可选调用 `pdftoppm`；无渲染器仍保留 PPTX，但必须返回 `partial` 并明确未渲染，不能生成假预览。科学表述除核数字外还要核机制：同一来源、分别投影不能缩写成 Q/K/V 矩阵相等；“We suspect … extremely small gradients”须保留“作者推测、极小梯度”的设计动机口径。

外部模板的 master/layout/theme 和非页面资源会保留，页面与备注按计划替换。对必须原样保留的 starting-deck 页内对象、特定占位符、动画、宏或 OLE，应做针对性 Python OOXML 编辑；无法确认时标为部分完成，不能声称完整适配。

## 好效果

独立公开试验使用真实论文 **Attention Is All You Need** 的 15 页 PDF 和 layout 文本，构造“熟悉 seq2seq 的同行、10 分钟、严格 8 页”的本地案例；它不是官方案例。第一轮独立验证的本地评分为 **Skill 87.0、baseline 83.0，差值 +4.0**；这不是官方成绩，也不是本次修订后的重新评分。

本次针对性修订仍实际生成严格 8 页、600 秒的可编辑 PPTX 和 8 个独立备注 part，页级证据覆盖 Figure 1/2、Equation (1)、Tables 1–4、摘要和相关章节；28.4、41.8/41.0、26.36、2.04、25.8、24.9、91.3、92.7、93.3、300K steps、3.5 天和 8×P100 等事实与派生口径保持可回查。第 4 页明确“作者推测、极小梯度”和“Q/K/V 同一来源、经各自学习投影”。

修订后的 OOXML 检查通过：9 个本地合同字段齐全、ZIP CRC/XML 正常、内部断链为 0，形状数为 `[9,28,13,12,27,29,26,11]`，`layout_adaptations_verified=true`。第 7 页以 `bars` 为输入，实际生成 18 个表格单元格形状、0 个柱形/浮动值标签，视觉区域与 takeaway/footer 的几何交叠为 0。本机 PowerPoint 16.0 Build 20326 仅作可选验证，实际导出 8 页 PDF 和 8 张 1600×900 PNG，COM 文本溢出/页面越界均为 0；最终 PNG 已逐页实际查看，未见明显裁切、遮挡或中文缺字。

第三轮泛化以公开仓库的真实外部 PPTX（不同 master、11 个 layouts、不同 theme，10×5.625 英寸）将同一论文实际生成严格 6 页、480 秒演示：21/21 证据摘录匹配所引物理页、6/6 备注精确且唯一，外部 master/layout/theme1 逐字节保留；真实 PowerPoint 导出 6 页 PDF/PNG，最终溢出和越界均为 0。该轮发现并最小修复了无 notesMaster 模板的独立 notes theme 缺失及外部尺寸字号缩放问题，默认中性母版 8 页回归的全部未压缩 parts 与 round2 一致；详见 `../verification/generalization/` 和 `../reviews/round2-revision.md`。

这些结果证明公开样例上的可运行性和可核验性，不证明官方三案例覆盖、跨机稳定性或新增相对增益。复核记录位于 `../verification/round1/`、`../verification/revision1/`、`../reviews/round1-verifier.md` 和 `../reviews/round1-revision.md`；`../trials/` 与 `../reviews/` 是本地历史/复核记录，不作为 Skill 运行资源或预写正式答案打包。
