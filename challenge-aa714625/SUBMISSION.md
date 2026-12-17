# 好任务

本 Skill 面向已有 matplotlib 科研图稿的规范交付：输入为技术要求 JSON 和提供 `make_figure()` 的 Python 脚本，脚本产出严格按 `file_name` 命名的 TIFF/PDF/EPS，以及逐项包含 `required`、`measured`、`pass` 和汇总 `all_pass` 的 `preflight.json`。它处理尺寸、分辨率、色彩、压缩、字体、透明度、线宽、大小、可读性及边缘裁切，避免“预览正常但交付文件不合格”。

不重做科学分析，不篡改数据，不把插值放大或修改 DPI 标签当作细节恢复，也不在未实际运行时声称通过 Adobe、Ghostscript 等外部软件兼容性测试。字体缺失、互相矛盾或格式本身不支持的要求应明确失败。同一个三参数脚本负责导出、preflight，并在检测到运行时 `/input/case.json` 时自动深合并完整 `result.json`，保留全部 `output_contract`、`case_id`、既有 result 及嵌套字段；Agent 的职责是独立复核而非手工拼接。官方案例模式缺少该结果不是最终交付。

# 好作品

提交代码与说明仍为 `SKILL.md`、`SUBMISSION.md` 和 `scripts/export_artwork.py` 三个文件，另保留既有 `GITHUB_URL.txt`，不增加运行资源。`SKILL.md` 给出固定调用、真实文件检查、失败退出、脚本自动结果合同及 Agent 独立复核责任；唯一运行脚本为 `scripts/export_artwork.py`，无 PowerShell 依赖。下文提及的 reviews、verification、trials 证据均只位于原工作树的对应目录，不属于提交包，也不作为包内链接或运行依赖；历史实测使用当时可用的 Python 3.10 环境，本机解释器绝对路径只留在工作树执行记录中。

脚本真实调用 `make_figure()`，统一单位与常见字段别名，设置画布、字体和最小线宽。TIFF 按目标像素直接渲染并由 Pillow 回读标签和像素；PDF 解析页框、字体、流内绘图操作符，并可用 Poppler 实际渲染；EPS 做页框、字体、矢量和栅格证据检查。原生 PDF/EPS 扁平透明度改为白底颜色合成，不再主动把透明艺术家栅格化。

`preserve_vector` 不再把“页面仍有部分路径”当成全矢量：EPS 的 `colorimage`、`image`/`imagemask`、图像字典及 `/ImageMatrix` 等证据会写入 `raster_evidence`，并如实形成 `rasterized=true`、`vector=false`；要求矢量时对应 `pass=false`、`all_pass=false`、退出 2。后端透明度警告同时进入报告和 stderr。纯矢量页明确无固有 DPI，不把配置回显作为栅格 DPI 实测。

# 好效果

## 第一轮问题与本地评分

第一轮独立验证发现 `eps_normal` 含 `colorimage`，17 个透明艺术家被栅格化，却在 `preserve_vector=true` 下报告通过并以 0 退出。该轮本地评分为 **Skill 85/100、baseline 98/100**，历史记录位于工作树 reviews/round1-verifier.md（包外证据）。两者都不是官方分数；本轮没有官方成绩，也不虚构修复后的官方分或新评分。

## 修复后新路径实测

使用当时的 Python 3.10 环境、matplotlib 3.8.2、Pillow 10.2.0 和现有 Poppler，从 `submission/scripts/export_artwork.py` 重新运行七个历史案例及两个新增 EPS 案例。九例耗时 13.047 s；完整 argv、实际退出码、stdout/stderr、字节数和 SHA-256 保存在工作树 verification/round1-revision/execution.json 与 verification/round1-revision/logs/（均为包外证据）。

| 案例 | 修复后实测结果 | `all_pass` | 实际退出码 |
|---|---|---:|---:|
| `tiff_normal` | 1200×900，4×3 in，300 DPI，RGB，LZW tag 5，155312 bytes | true | 0 |
| `tiff_boundary` | 192×144，2×1.5 in，96 DPI，RGBA，deflate tag 8，alpha 0..255，4900 bytes | true | 0 |
| `pdf_normal` | 4.8×3.2 in，Type 42 嵌入，纯矢量，fill alpha 0.25/0.8/1，19820 bytes；独立 Poppler 通过 | true | 0 |
| `pdf_boundary` | 2.5×1.5 in，Type 3 嵌入，纯矢量，透明度白底合成，14001 bytes；独立 Poppler 通过 | true | 0 |
| `eps_normal` | 4×3 in，Type 42 嵌入；19 个检测到的半透明艺术家全部颜色合成，栅格化 0；无栅格证据，51450 bytes | true | 0 |
| `eps_boundary` | 2×1 in，Type 3 嵌入，无栅格证据，最小线宽 0.3 pt，18487 bytes | true | 0 |
| `expected_failure` | 600×450、300 DPI、RGB、无压缩；810192 bytes 超过 500 bytes，仅 `file_size` 失败 | false | 2 |
| `eps_vector_opaque`（新增正例） | 3×2 in，源图无半透明艺术家（计数 0），纯矢量、无栅格证据，26831 bytes | true | 0 |
| `eps_transparent_vector_required`（新增负例） | 透明带被源图显式栅格化，实测 `colorimage`；`rasterized=true`、`vector=false`、`rasterized_transparent_artists=1`；矢量、透明度及栅格 DPI 项失败，1668677 bytes | false | 2 |

七个正常/正例均为 `all_pass=true`、退出 0；两个预期负例均如实 `all_pass=false`、退出 2。独立复核程序不导入导出器，重新解码 TIFF、解析 PDF/EPS、检查报告字段/逻辑与/实际退出码，并再次以 144 DPI 调用 Poppler 渲染两份 PDF；九例预期全部满足，汇总 `all_pass=true`，记录位于工作树 verification/round1-revision/independent-verification.json（包外证据）。

已实际打开新 TIFF normal/boundary 预览及两份新独立 PDF 渲染图：标题、坐标、图例、曲线和 γ、µ、±、Å、→ 等符号完整，无边缘裁切，记录位于工作树 verification/round1-revision/visual-review.json（包外证据）。EPS 环境没有渲染器，仍只做结构检查，未声称外部软件兼容或视觉渲染通过；PDF 外部渲染也只实测 Poppler。

工作树 trials/ 中的历史日志保持原样，不能用作修复后结果证据。CMYK/灰度 PDF/EPS 使用真实栅格回退，不能同时保证矢量要求；极端尺寸、不可用字体和无法达到的大小限制仍会如实失败。未安装依赖，未发布，未声称任何官方基准分数。

## 第二轮修订：词法扫描与结果合同实测

第二轮发现 `%%Title: pure image .eps` 中的 `image` 被误判为操作符。现在 EPS 栅格签名扫描先剔除 DSC/普通注释、嵌套及转义括号字符串、十六进制和 ASCII85 字符串，再对可执行内容做 PostScript token 化，以独立 `image` token 识别操作符，并检查真实 `colorimage`、`imagemask` 与图像字典；空白及 `{}`、`[]`、`<>` 等分隔符不会并入名称，字典 `<< ... >>` 不会被误删。透明度白底合成、真实栅格失败及 0/2/1 退出语义保持原实现。

在工作树 verification/round2-revision/（包外证据）从零重跑原七例、第一轮修订两例、第二轮既有 flatten 负例和文件名攻击例，并新增 DSC Title 含 `colorimage` 的纯矢量正例，共 12 例。两个文本攻击正例均为 `all_pass=true`、退出 0；两个真实 `colorimage` 负例均如实退出 2；`expected_failure` 仍仅文件大小项失败并退出 2。11 个聚焦探针同时覆盖文本诱饵和六类真实栅格签名，独立复核器未导入导出器，12 例全部通过。真实命令、退出码和 SHA-256 见同一工作树中的 reviews/round2-revision.md 及 verification/round2-revision/ 下 execution.json、raster-evidence-probes.json 与 independent-verification.json（均为包外证据）。

另用含嵌套自定义对象、数组、null 和既有 result 字段的本地 `case.json/output_contract`，模拟当时 Agent 递归合并真实 `pure image .eps`、preflight、退出码、状态及 `case_id`，生成 `result-contract/result.json`。独立校验器重新解析 locator、核对实际字节/SHA-256、重算 preflight/status，并验证全部原字段保留；18 项检查及删除深层字段的反向自检均通过。这是历史本地合成合同闭环证据，不冒充官方运行时或官方 result schema。当前版本已把这一收尾职责并入三参数导出器，成功、技术失败和执行错误均自动写 result，Agent 不再依赖手工深合并。

## 官方 Attempt 167657 零分后的交付链修复

委托方提供的官方事实是：Attempt **167657** 已评分且执行完成，但 `harbor_reward=0`，完整评分为 **0**；没有官方 Agent 轨迹、真实 `/input/case.json`、逐案例 verifier 日志或官方 result schema。此前本地 98/100 不是官方成绩，也不能反驳这次零分。代码审查确定存在的工程缺口是：旧 SKILL 把必需的 result 深合并留给 Agent 在脚本后手工完成，裸三参数脚本不生成 result，非零退出后尤其可能中断交付。这是最可疑根因而非有官方日志证实的唯一原因。

本次保持 `export_artwork.py <要求.json> <作图脚本.py> <输出目录>` 不变，把完整 case/已有 result 的递归深合并、真实 locator/字节数/SHA-256、合同状态映射、原子写入和回读核验收进统一退出路径。`/input/case.json` 存在时，成功、技术失败 2、执行错误 1 都生成真实结果；不存在时保留旧本地模式。临时 case 和交付根仅通过函数参数或 `EXPORT_ARTWORK_CASE_FILE`、`EXPORT_ARTWORK_RESULT_ROOT` 注入，不写本机路径。此次修改针对交付闭环，不声称已提高官方分；是否恢复得分只能由新的官方 Attempt 证明。

本轮在全新工作树 verification/official-zero-revision/（包外证据）只做一次三参数直接调用、无任何 Agent 后处理：嵌套成功例退出 0，单项技术失败和三项技术失败例均退出 2，缺失 artwork 的执行错误退出 1，四者都自动写出完整 result；错误 locator 被拒绝且旧 result 不残留。独立复核确认深字段、既有 result、有序数组、Unicode/null、带空格及中文路径、真实字节/SHA-256 和状态一致，五种篡改反向自检均被检出。原 14 个 EPS 探针与 16 个导出例全部重跑并由独立解析器复核通过，旧模式仍不写 result。上述均为本地合成合同与回归证据，不是新的官方评分。

官方 Attempt 167755 再次为 0 后，自查发现文档仍要求在 `submission/` 目录运行相对路径 `python scripts/export_artwork.py`；官方运行时 Skill 挂载在 `/skills/weekly-skill`、工作目录为 `/app/work`，该相对路径会导致找不到脚本。现已改为 `python /skills/weekly-skill/scripts/export_artwork.py <要求.json> <作图脚本.py> /app/output`，并明确所有运行时调用都使用 Skill 安装目录的绝对路径。此修复只纠正调用说明，导出与结果合同代码不再改动；修复后的官方结果仍须由新 Attempt 验证。
