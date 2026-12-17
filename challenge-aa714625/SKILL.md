---
name: artwork-export-preflight
description: 按 JSON 规范调用已有 matplotlib make_figure()，导出并实测 TIFF/PDF/EPS 科研图稿，生成真实的 preflight.json，并在官方案例模式下自动深合并完整 result.json；适用于尺寸、DPI、色彩、压缩、字体、透明度、线宽、文件大小及裁切检查。
---

# 规范导出与文件检查

1. **先读取运行时实际的 `/input/case.json`** 和作图脚本，确认真实 `output_contract`；保持 `file_name`、扩展名和科学内容不变。要求 JSON 仍作为第一个参数传入，完整 case 用于交付合同，不凭猜测解包嵌套要求。Skill 安装目录是 `/skills/weekly-skill`，工作目录是 `/app/work`，必须使用 Skill 内脚本的绝对路径，不能假设当前目录下有 `scripts/`，无需 PowerShell；官方案例模式的输出目录使用 `/app/output`：
   ```sh
   python /skills/weekly-skill/scripts/export_artwork.py <要求.json> <作图脚本.py> /app/output
   ```
   非官方案例目录仍可使用任意 `<输出目录>`。只要 `/input/case.json` 存在，脚本就会自动完成结果合同，**不要在脚本后再手工拼接 result**。
2. 脚本真实导入输入模块并调用 `make_figure()`，设置物理尺寸、已安装字体及最小线宽，再按扩展名导出。TIFF 直接渲染到目标像素，不以后续插值冒充原生细节。
3. 检查真实输出而非仅检查 Figure：TIFF 用 Pillow 读取像素、DPI、色彩和压缩；PDF 检查 MediaBox、字体、矢量/透明度及线宽结构，并在有 `pdftoppm` 时实际渲染；EPS 检查 EPSF、HiResBoundingBox、字体、绘图操作符和栅格证据。未调用 EPS 渲染器时明确记为 `structure_only`。
4. 原生 PDF/EPS 需要扁平透明度时，将半透明颜色合成到白底而保留路径，不主动栅格化透明艺术家。EPS 栅格签名只在剥离 DSC/普通注释、括号字符串、十六进制及 ASCII85 字符串后的可执行文本中扫描，文件名或注释中的单词不算操作符；其中出现 `colorimage`、独立 `image`/`imagemask`、`/ImageType 1`、`/Subtype /Image` 或 `/ImageMatrix` 等任一真实栅格证据时，`preserve_vector.measured` 必须如实给出 `rasterized=true`、`vector=false`；若要求 `preserve_vector=true`，该项必须 `pass=false`，并令 `all_pass=false`、进程退出 2。纯矢量页没有固有 DPI，不把配置回显冒充栅格 DPI 实测。
5. `preflight.json` 的每个 `checks` 项必须含 `required`、`measured`、布尔值 `pass`，`all_pass` 是全部单项的逻辑与。打开生成的 `*.preflight.png`（如有），检查文字、特殊符号、边缘裁切和排版；自动边缘检查不能代替这次目检。未运行的软件兼容性一律不得写成已验证。
6. 退出码 0 表示全部通过，2 表示图已生成但至少一项不合格，1 表示执行/导出/解析失败。非零即不能报告成功；保留图文件和真实失败报告，不删除或改写失败项。
7. **同一个三参数脚本自动完成 `result.json`。** 检测到 `/input/case.json` 时，脚本以完整 case/已有 `result` 为基底递归深合并运行时字段，完整保留 `output_contract`、`case_id`、嵌套自定义对象、有序数组、null 和其余原有字段，只更新运行时负责的导出状态及 figure/preflight 产物。结果写到 `/app/output/result.json` 或合同在交付根内指定的 `result_file`；locator 按合同基址解析到本轮真实文件，并记录实际字节数/SHA-256，缺失产物明确记为缺失且哈希为 null。旧 result 和旧目标图不会被当成本轮产物。
8. 成功、技术失败和执行错误在统一退出路径都自动写结果并回读自检：退出 0 且 `all_pass=true` 才使用合同通过状态；退出 2/1 均保留 `all_pass=false`、真实失败集合/原因和合同失败状态。脚本采用临时文件加原子替换，并核验完整合同、深字段/数组、locator、字节/哈希及退出/status 一致性。**Agent 仍须独立复核，不再手工深合并**：重新加载 case、preflight 和 result，递归检查原字段与数组顺序，独立解析 locator 并重算文件字节/SHA-256、逻辑与和状态；同时打开图稿或预览目检。
9. **官方案例模式缺少完整 `result.json` 不是最终交付。** 合同无法初始化、结果无法写入或回读核验失败时脚本明确报错并以 1 退出，禁止把图和 preflight 的存在当作成功。无 `/input/case.json` 的旧三参数模式只产出图与 preflight，保持原有本地兼容性。仅为本地测试，可用环境变量 `EXPORT_ARTWORK_CASE_FILE` 和 `EXPORT_ARTWORK_RESULT_ROOT` 注入临时 case 与交付根，也可调用 `main(argv, case_file=..., result_root=...)`；正式运行无需设置，不在代码中写本机绝对路径。

限制：请求字体必须已安装；EPS 不声称保留实时透明度，要求保留时会失败；PDF/EPS 的 CMYK/灰度回退为栅格时，若同时要求矢量会如实失败。缺少外部渲染器只降低验证范围，不等于验证通过该软件兼容性。
