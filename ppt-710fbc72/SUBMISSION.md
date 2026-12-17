# 学术 PPT 模板与格式适配

## 好任务

学术汇报换模板的真实难点不是换封面或配色，而是整册内容仍要落在正确的母版、版式和占位符中，同时保持可读字号、图表比例、证据定位及导出一致性。本作品聚焦这条可复核链路，避免“看似套模板、实际全是游离文本框”和“靠缩字硬塞”。

## 好作品

- 本题目录中的入口为 `submission/SKILL.md`，唯一工具为 `submission/tools/pptx_adapt.py`；提交包根目录内则分别为 `SKILL.md` 与 `tools/pptx_adapt.py`。平台安装后使用 `/skills/weekly-skill/tools/pptx_adapt.py`。
- 仅使用 Python 标准库 ZIP、XML、JSON、subprocess 等；无 python-pptx、无安装步骤、无个人机器路径依赖，也不把 PowerShell 或 PowerPoint 设为核心依赖。
- `inspect` 读取 master/layout/placeholder/theme 和逐页关系；`adapt` 克隆指定模板并重建整册 slide→layout→master 关系；`render` 优先调用 soffice/libreoffice，并可用 pdftoppm 生成逐页 PNG。
- `check` 按同一字号阶梯检查标题 ≥28 pt，副标题/正文/claim/callout ≥18 pt，表格单元格 ≥16 pt，图注 ≥11 pt，页脚 ≥10.5 pt，页码 ≥10 pt；正文 `<18` 会报错，不再以 16 pt 兜底。文字适配覆盖普通形状和每个非空原生表格单元格，未知继承字号显式警告。
- 页级 plan 的 `claim` 以 18 pt `SLIDE_CLAIM` 实际显示；段落属性支持无 bullet、加粗的主题色栏标题。关键 locator 可带短精确 `excerpt`，输出空白归一化摘录的 SHA-256 和原文包含校验结果。
- 缺版式、占位符、图片、claim、字体和渲染器均有结构化异常；无渲染器时交付 PPTX 但状态保持 partial。外部 PowerPoint 只可作独立验证，不能冒充核心渲染能力或改写核心状态。
- 从本题目录运行最小冒烟：`python submission/tools/pptx_adapt.py make-template /app/work/smoke.pptx`，随后用 `inspect` 验证 1 个 master、5 个命名 layout 和主题。该示例只验证工具，不是预设科研答案。

正式提交 allowlist 仅 `submission/SKILL.md`、`submission/SUBMISSION.md`、`submission/tools/pptx_adapt.py`。`trials/`、`verification/` 与 `reviews/` 是本地开发证据，不是运行时必须资源；其中二进制由试验环境独立保留，不装入纯文本 Skill 提交包。

## 好效果

公开论文 **Attention Is All You Need**（arXiv:1706.03762v7）的非官方 8 页对照中，第一轮独立验证的本地加权分为 **Skill 88.56、Baseline 84.56，差值 +4.00**。但 Skill 的实际效果与使用增益合计落后 2.55 分，逐页视觉也未领先：缺 visible claim，第 4 页公式换行不佳，第 8 页栏标题误带 bullet，证据缺短精确摘录；这些失分没有被总分掩盖。

本轮在同一公开输入上做了定向回归，不扩展核心框架：

1. 8/8 页均实际显示 plan claim；第 4 页公式保持单行，第 8 页两个栏标题改为 20 pt、加粗、主题色且无 bullet。
2. 静态检查实测 `pass`，0 error / 0 warning，覆盖 44 个非空表格单元格；17 条短摘录全部通过源文本包含校验并带 SHA-256。
3. 核心 `adapt` 和独立 `render` 仍如实报告无 soffice，`result.json` 保持 `partial`，退出码分别为 0 和 3。
4. 可选外部 PowerPoint 16.0 验证实际导出 8 页 PDF 与 8 张 1600×900 PNG，原生文本、表格单元格和页面边界问题为 0；PPTX 在验证前后哈希不变。8 张新 PNG 均已逐页打开检查。
5. 8 页仍保留目标 S0 Academic Master、真实命名 layout、placeholder 继承、主题字体/颜色、2 张原生表格和 8 页非空备注。第 7 页继续披露 EN–FR 41.8/41.0 的原文冲突。

本轮复核入口：`verification/revision1/command-log.json`、`verification/revision1/revision-validation.json`、`verification/revision1/skill-output/result.json`、`final-static-check.json`、`evidence-map.json`、`powerpoint-native-check.json`、`visual-review.json`，以及 `reviews/round1-revision.md`。

### 第三轮新增实测：第二套模板泛化

1. 新构造真实 `Plum Research Master` 模板（2 个示例页、4 个命名 layout、Georgia/SimSun、accent1 `6D28D9`）和 6 页内容稿；与原 8 页、5 layout、Arial/Microsoft YaHei、`0F766E` fixture 不同。最终 6 页全部保留目标 master/layout/theme，10 个 Title/Subtitle/Body 形状真实继承 placeholder 几何，6 页备注和来源完整。
2. 真实渲染发现普通形状仍落到 Arial 的跨字体缺陷，仅在生成 run/endParaRPr 中补 `+mj/+mn` Latin/EA 主题字体引用；未写死字体、未引入依赖。最终 90 个文本 run 的主题引用通过审计，PowerPoint PDF 不再出现 Arial，使用 Georgia/Georgia-Bold；数学及其他字符仍有本机字体回退记录。
3. 最终静态检查 `pass`，0 error / 0 warning；6/6 claim 为可见 18 pt，2 张原生表的 **35/35** 非空单元格在静态与 PowerPoint 中均为 16 pt 且无溢出。11/11 精确摘录通过 hash、全文、PDF 页和文本行校验；2 张源图字节保留、锁定比例，最大相对比例误差约 `5.07e-8`。
4. 可选外部 PowerPoint 16.0 实际导出 6 页 PDF 和 6 张 1600×900 PNG，普通文本、35 格与页面边界共 0 issue，PPTX 哈希不变；6 张最终 PNG 全部逐页打开通过。核心 render 仍退出 3，`result.json` 保持 `partial`，外部文件未冒充核心导出。
5. 原 8 页输入用最终工具重新回归：静态 0 error / 0 warning、44 格通过，PowerPoint 0 issue，8 张新 PNG 全部看图通过。不宣称像素相同：第 1 页字节一致，第 2–8 页有小差异；标准库解码 RGB 的最大逐页平均绝对差为 **0.545343/255**，最大通道差 >20 的像素比例为 **0.004013**。

第三轮独立审计 **38/38 PASS**。入口：`verification/generalization/generalization-validation.json`、`final-command-log.json`、`defect-and-minimal-fix.json`、`pdf-font-audit.json`、`skill-output/visual-review.json`，以及 `reviews/round2-revision.md`。

未获取组织方 3 个官方固定案例或白板，上述数字仅为公开材料上的本地结果；本轮没有重新评分，也不声称官方分数或稳定视觉领先。第二套仍使用同一公开论文和本地构造模板，不能替代官方案例或任意模板/字体环境验收；核心无 soffice 时的 `partial` 限制不变。
