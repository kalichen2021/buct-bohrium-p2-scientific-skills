---
name: artwork-export-preflight
description: 按 JSON 规范调用已有 matplotlib make_figure()，导出并实测 TIFF/PDF/EPS 科研图稿，生成真实的 preflight.json；适用于尺寸、DPI、色彩、压缩、字体、透明度、线宽、文件大小及裁切检查。
---

# 规范导出与文件检查

1. **先读取运行时实际的 `/input/case.json`** 和作图脚本，按其中真实合同定位技术要求、输出位置及已有结果对象；保持 `file_name`、扩展名和科学内容不变。在本 `submission/` 目录直接运行，无需 PowerShell：
   ```sh
   python scripts/export_artwork.py <要求.json> <作图脚本.py> <输出目录>
   ```
2. 脚本真实导入输入模块并调用 `make_figure()`，设置物理尺寸、已安装字体及最小线宽，再按扩展名导出。TIFF 直接渲染到目标像素，不以后续插值冒充原生细节。
3. 检查真实输出而非仅检查 Figure：TIFF 用 Pillow 读取像素、DPI、色彩和压缩；PDF 检查 MediaBox、字体、矢量/透明度及线宽结构，并在有 `pdftoppm` 时实际渲染；EPS 检查 EPSF、HiResBoundingBox、字体、绘图操作符和栅格证据。未调用 EPS 渲染器时明确记为 `structure_only`。
4. 原生 PDF/EPS 需要扁平透明度时，将半透明颜色合成到白底而保留路径，不主动栅格化透明艺术家。EPS 栅格签名只在剥离 DSC/普通注释、括号字符串、十六进制及 ASCII85 字符串后的可执行文本中扫描，文件名或注释中的单词不算操作符；其中出现 `colorimage`、独立 `image`/`imagemask`、`/ImageType 1`、`/Subtype /Image` 或 `/ImageMatrix` 等任一真实栅格证据时，`preserve_vector.measured` 必须如实给出 `rasterized=true`、`vector=false`；若要求 `preserve_vector=true`，该项必须 `pass=false`，并令 `all_pass=false`、进程退出 2。纯矢量页没有固有 DPI，不把配置回显冒充栅格 DPI 实测。
5. `preflight.json` 的每个 `checks` 项必须含 `required`、`measured`、布尔值 `pass`，`all_pass` 是全部单项的逻辑与。打开生成的 `*.preflight.png`（如有），检查文字、特殊符号、边缘裁切和排版；自动边缘检查不能代替这次目检。未运行的软件兼容性一律不得写成已验证。
6. 退出码 0 表示全部通过，2 表示图已生成但至少一项不合格，1 表示执行/导出/解析失败。非零即不能报告成功；保留图文件和真实失败报告，不删除或改写失败项。
7. **脚本只负责导出和 preflight，不生成 `result.json`。** Agent 必须在脚本结束后再次读取实际 `/input/case.json`，按 `output_contract` 定位结果文件；以完整 case/已有结果对象为基底递归深合并运行时字段，不能用精简手写对象覆盖。完整保留 `output_contract`、`case_id`、嵌套自定义对象/数组及其余原有字段，只更新自己负责的产物、preflight 和 status：关联目标图与 `preflight.json`，写入真实进程退出码、`all_pass`、失败检查及原因，产物 locator 必须能相对结果文件或按合同解析到真实文件。
8. 写入后重新加载原 case 和新 `result.json` 独立核验：递归逐项确认原合同及自定义字段未丢失或被改值，嵌套数组长序不变；解析产物 locator，并核对实际文件存在、字节数/哈希、preflight 的逻辑与、导出退出码、最终 status、失败检查及原因相互一致。成功必须是退出 0 且 `all_pass=true`；技术项不合格必须保留退出 2、`all_pass=false` 和真实失败状态，执行错误保留退出 1，不得改写成成功。
9. **缺少完整 `result.json` 的裸脚本输出不是最终案例交付，禁止当作成功交付。** 如果运行时无法生成或核验完整结果合同，必须明确报告交付未完成；不得用图文件和 `preflight.json` 的存在替代 `result.json`，也不得伪造未实际运行的状态。

限制：请求字体必须已安装；EPS 不声称保留实时透明度，要求保留时会失败；PDF/EPS 的 CMYK/灰度回退为栅格时，若同时要求矢量会如实失败。缺少外部渲染器只降低验证范围，不等于验证通过该软件兼容性。
