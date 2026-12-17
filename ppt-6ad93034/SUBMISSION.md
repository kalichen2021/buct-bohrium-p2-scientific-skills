# 学术 PPT 证据绑定局部编辑 Skill

## 好任务

解决“只改指定页，却破坏母版、后续页或来源；多轮修改后无法核对和回退”的实际问题。Skill 聚焦一个可复核的最小闭环：按页/形状局部编辑、插入论文原图、替换备注、全稿逐页证据映射、逐页 diff、非目标页字节哈希保护、v0/v1/v2 版本与真实导出/视觉审核。它不从零生成整套幻灯片，不生成替代科研图，也不承担论文精读或数据重绘。

## 好作品

提交目录为 `submission/`，仅含三个 UTF-8 文本作品文件，根目录不保留重复副本：

- `submission/SKILL.md`：仅 `name`/`description` frontmatter，说明触发条件、调用、计划格式、验证和失败边界。
- `submission/pptx_local_edit.py`：唯一工具；核心只使用 Python 标准库 ZIP/OOXML、XML、哈希、JSON 和子进程，不使用或要求 `python-pptx`、PowerShell、PowerPoint、COM。
- `submission/SUBMISSION.md`：本说明。

平台实际调用：

```bash
python /skills/weekly-skill/pptx_local_edit.py /app/work/edit_plan.json
```

本 checkout 的回归调用使用同一工具的新路径 `submission/pptx_local_edit.py`。输入为现有 PPTX、实际论文/材料、目标页和编辑计划。计划必须带实际 `case_id`，实例化案例 `output_contract` 的每个字段，并为每个非目标页提供 `page_evidence` 的 `source.paper`/`source.locator`。支持 `set_text`、`delete_shape`、`insert_figure`、`set_notes`；图片为真实 PNG/JPEG，位置使用 EMU。文本、图片和备注的事实性修改必须给出来源定位。

输出包括可编辑 PPTX、覆盖所有页的 `page_evidence_map`、`page_diff.json`、`non_target_comparison.json`、`versions.json`、`export_checks.json`、`run_log.json` 和完整字段的 `result.json`。目标页聚合 `claims`/`figure`/`notes`/`locators`；非目标页明确 `status=unchanged`、继承来源和保护哈希。v0 是输入保护副本，v1 是修改版，v2 是回退版；工具强制 v2 与 v0 字节一致。除目标页 XML/关系/备注、必要内容类型及新增媒体外，原包部件必须保持原字节，否则失败。

真实渲染优先自动检测 `soffice`/`libreoffice`，再由 `pdftoppm` 生成逐页 PNG，并记录 PDF/PNG 哈希。没有真实 PDF/PNG 时仍交付 PPTX，但状态为 `partial`。即使程序导出成功，没有逐页实际目检记录也仍为 `partial`；只有真实导出和 `visual_review_file` 中每页明确通过的观察、路径及哈希同时验证后才可为 `success`。外部 PowerPoint 检查可单独证明本机视觉结果，但不冒充便携渲染器成功。图注使用独立可编辑文本时，原图裁图应排除位图内嵌图注，避免图号和页面文字重复。

## 好效果：公开本地试例与第一轮对照（非官方分）

试例为 `trials/public_attention/case.json` 的 `public-attention-local-edit-v1`，`official=false`。起始稿共 3 页，只改第 2 页：三条论文支持的架构陈述、真实 Figure 1、图注/来源和讲稿备注；第 1、3 页是保护对照。论文依据为摘要（PDF p.1）、§3.1（N=6，p.3）、§3.2.2（h=8、dk=dv=64，p.4）、Figure 1（p.3）及第 3 页继承的 Table 2/§6.1（p.8）。

第一轮独立验证的公开 16 项评分为 **Skill 72、baseline 54，差值 +18**，证据见 `reviews/round1-verifier.md` 和 `verification/round1/scores.json`。这不是组织方三个固定案例的官方得分，也不外推普遍效果。

必须如实解释该差值：**第一轮双方最终三页 PowerPoint PNG 逐字节相同，页面质量增益为 0，页面内容相同；双方还存在相同的图注重复。** +18 主要来自可复用工程闭环——通用计划驱动、来源强制、动态关系/媒体分配、非目标页保护、版本回退、负例和文档，而非页面更美。核心执行也没有可靠速度优势，不声称加速倍数或减少返工的普遍结论。

## R1 最小修复与真实回归

本轮未改 `baseline/`、`verification/round1/` 或第一轮报告，新增证据在 `verification/revision/`，报告为 `reviews/round1-revision.md`：

1. **全稿证据映射**：新计划 `verification/revision/edit_plan.json` 提供第 1、3 页继承来源；`run1/result.json` 按 1、2、3 页输出三条映射，目标页合并文本、图片哈希、原图注和备注来源，非目标页标 `unchanged` 并带保护哈希。
2. **图注去重**：直接从论文 PDF p.3 以 150 dpi、`x=390 y=130 W=495 H=690` 重裁原 Figure 1 图形，排除位图内嵌图注；独立重裁字节一致。新图 `source/figure-1-graphic.png` 为 495×690，SHA-256 `3e5b7b1830415641845891e70447892e554a1872236ee4f8180539ff76fe8222`。页面只保留一次独立可编辑的 `Figure 1. The Transformer - model architecture.`，图片高度按比例改为 3972560 EMU，未重绘数据。
3. **仅目标页与回退**：两次新路径运行均退出 0、原生状态均为 `partial`，v1 字节一致，SHA-256 `713cb7e6e3fa35fbe761d54b4ab3198e8770c49325ff8dc8323b91635dc44ee4`；v0/v2 均为 `aaff6909ffb116e650a220b69756be8ccf7ba6c511507dc6bc7fde545567c1c8`。独立审计确认只有第 2 页内容变化，原包仅改 `[Content_Types].xml`、目标 slide/rels/notes，新增 `ppt/media/image1.png`；第 1、3 页及母版、版式、主题、presentation 保持原字节。
4. **负例保留并扩展**：越界到第 3 页、缺少操作来源、缺少非目标页来源三个真实子进程均退出 1、`status=failed`、无 v1 且保留 v0。
5. **真实可选视觉检查**：本机 Microsoft PowerPoint 16.0 实际只读打开 v0/v1/v2，导出 3 份 PDF 和 9 张 1600×900 PNG。已逐张实际查看全部 9 张 PNG：目标页文字和原图完整，图注只出现一次，无裁切、溢出、重叠或模板损伤；第 1、3 页与起始版 PNG 字节一致，回退版三页均与起始版一致。记录见 `verification/revision/visual-inspection.json` 和 `independent-audit.json`。由于便携工具没有 soffice/libreoffice，`run1/result.json` 主状态仍诚实保留 `partial`。

## R2 第三轮泛化：4 页新起始稿、只改第 4 页（无代码修复）

本轮新增证据在 `verification/generalization/`，报告为 `reviews/round2-revision.md`。针对此前仅有 3 页、目标第 2 页的边界，实际构造 `start-4slides.pptx`：从原公开起始稿派生第 4 页及 notes，页脚为 `GENERALIZATION | n/4`；原 trial、baseline 和历史证据均未修改。新案例 `public-attention-generalization-4page-target4-r3` 仍为公开非官方案例，只证明同论文、同模板下的页数/目标页泛化，不外推为跨论文或跨模板保证。

1. **实际运行与全页证据**：两次正例均退出 0、原生状态均为 `partial`，重复 v1 字节一致。`run1/result.json.page_evidence_map` 按页序覆盖 1、2、3、4 页；第 1–3 页为带来源和保护哈希的 `unchanged`，第 4 页聚合 4 项文本 claims、原 Figure 1、备注及 6 个来源定位。独立审计 78 项检查全部通过。
2. **仅授权页与原图比例**：原包仅改 `[Content_Types].xml`、第 4 页 slide/rels 和 notesSlide4，新增 `ppt/media/image1.png`；第 1–3 页及母版、版式、主题、presentation 保持原字节。新裁图为 495×690，SHA-256 `3e5b7b1830415641845891e70447892e554a1872236ee4f8180539ff76fe8222`；内嵌媒体逐字节相同，`2849880×690 = 3972560×495`，图片比例严格一致、无裁切，图注仅一次。
3. **版本与负例**：v0/v2/新起始稿 SHA-256 均为 `e0a39fe62c55e9080e489b72bb10512270f852a2225f4f1f1563b93bd8239538`，v1 与 repeat v1 均为 `4d559d254ed5c6c5343dc4e0764a6998000bfad24fd1c02d492ac87c4abe2c62`；v2 完整字节回退。越界到第 3 页、缺操作来源、缺第 2 页继承来源三个真实子进程均退出 1、`status=failed`，保留 v0 且无 v1/v2。
4. **可选真实视觉验证**：本机 PowerPoint 16.0 实际只读打开 v0/v1/v2，导出 3 份四页 PDF 和 12 张 1600×900 PNG；12 张已全部逐张实际查看。只有第 4 页渲染改变，第 1–3 页 edited/start PNG 逐字节相同，rollback 四页均与 start 相同；未见裁切、溢出、重叠、图片变形或图注重复。该外部证据不把原生 `partial` 改写为 `success`。
5. **无缺陷停止与历史保护**：未发现需要修复的代码缺陷，`pptx_local_edit.py` 和 `SKILL.md` 未改，不做无谓修复。前后快照确认 287 个受保护的代码、baseline、输入和历史文件完全一致；本说明因记录真实新增结果而更新。未安装依赖、未重新评分、未发布。

## 证据边界

组织方固定的 3 个官方案例、正式白板和官方测评结果仍未提供；72/54 只是第一轮公开本地试例的独立评分。本轮修复不重新打分，也不声称新的相对页面质量增益。soffice/libreoffice 分支及“真实导出+目检后 success”分支未在本机实际执行，不能声称通过。工具限于已有 PPTX、唯一命名直接形状、已有唯一 notes body 和 PNG/JPEG 原图插入；复杂 SmartArt/组合形状内部编辑、自动排版修复和无起始稿建页不在最小范围内。本轮未安装依赖、未发布作品。
