# 好任务

本 Skill 面向已有两张及以上科研系列图的素材复用与视觉统一，也覆盖向系列新增图、替换图或替换指定对象。典型输入是 `/input/case.json`、运行题面 `task.md`、已有图稿、对象/素材清单、参考样式和 `output_contract`；期望产出是科学内容不变、同类对象画法与字体配色统一的 SVG/PNG，以及可继续复用的 `style.json`、`assets.json` 和完整 `result.json`。

明确不处理科学结论推断、从原始数据统计重绘、单纯格式转换和无系列参考的艺术创作。这个任务值得做，因为直接整图重绘容易改字、改数值、增删节点；把“科学结构保护”和“素材视觉编辑”分开，才能让新增/替换内容仍沿用已确认规则。

# 好作品

提交包仅有 `SKILL.md` 与本说明，无脚本、二进制资源、README 或虚构仓库链接。`SKILL.md` 直接指导 Agent：实际读取案例、题面、素材和合同；建立科学锁定清单与字段核对表；先固化素材 ID 映射和语义样式，再调用环境实际提供的生图/编辑工具；优先编辑无文字素材，以可编辑矢量科学层确定性组图；最后重新打开图稿、校验哈希与合同。

复用时无需修改 Skill。新案例提供自己的图稿、映射、参考样式和合同即可；模型原始返回与处理素材均记录，素材按 ID 跨图复用。节点、文字、数值、单位、连边和横/纵布局由锁定清单约束。`result.json` 除案例合同外始终包含真实 `case_id/status/sources/uncertainty/change_records`。工具不可用时只能如实回退并标记未测模型；流程不要求 PowerShell，也不安装依赖。

# 好效果

仅在明确标注的自备本地合成案例 `trials/s1-local-synthetic` 验证，非官方案例、非官方 Harness、无官方分数。案例含两张已有图、一张新增图、一张参考样式，以及一个要求替换的五圆催化剂素材。

实际调用一次 `generate_image` 编辑，原素材与参考样式同时作为参考输入，返回 1254×1325 PNG；用 `read_image` 打开后目视确认仍为一个中心圆、四个卫星圆和四条连接，无科学文字。随后仅裁去实测从 y=1254 开始的生成器水印带及空白、透明化近白底并缩放，得到 512×512 规范素材。

三张最终图均为 1280×720，各有可编辑 SVG 和 PNG；节点数依次为 4、3、3，fig01/fig03 保持横向，fig02 保持纵向。脚本对源 SVG 与案例清单、输出 SVG 的节点文字/坐标、边文字/方向、标题和嵌入素材一致性做了断言；三个最终 PNG 均由 Pillow 重新打开，并逐张用 `read_image` 目视检查，未见裁切，蓝/琥珀色、Arial、圆角节点和素材画法一致。`result.json` 的合同字段、8 条来源、4 条变更记录及 10 项输出哈希由独立复核脚本验证。真实命令、失败修复、退出码和哈希见 trials 与 `reviews/round0-solver.md`。

Round 1 独立本地复核为 Skill=100/100、baseline=100/100、差值 0，均为本地非官方分，不是官方分或平台成绩；无质量增益，只有溯源与流程差异。针对实跑曾混用 work/output、生图后才落盘配置的非阻塞偏差，本说明与 Skill 已改为先生成 work 中的映射/样式初版，返回后核验更新，再交付验收文件；本地回归通过，详见 `reviews/round1-revision.md`。

Round 2 修订实测进一步消除了 PNG 来源限制：`verification/revision2/render_revision2.py` 可移植探测已有 Edge/Chrome/Chromium、`rsvg-convert` 或 Inkscape，无可用渲染器时写出 partial，不安装依赖。本机实际发现 Microsoft Edge 159.0.4402.55，版本命令及三次 headless SVG→PNG 命令退出码均为 0；三张 PNG 均由 `verification/round2/skill-output` 的最终 SVG 直接渲染，没有 Pillow 场景重绘。修订输出的三个 SVG 与 Round 2 逐字节同哈希，仅 PNG 哈希及其实测溯源说明更新；科学图内容未改。三个 1280×720 PNG 均经解码、场景/合同/路径/哈希断言和逐张 `read_image` 目视复核通过，78 个 baseline、案例及历史验证文件重算无变化。真实命令、退出码、哈希与看图记录见 `verification/revision2/` 和 `reviews/round2-revision.md`；原 trials 与 Round 2 历史产物保持原样，不回写历史。

局限：只实测了无文字素材编辑，未测整图生成式编辑；生成素材在 SVG 中仍是可移动/缩放的嵌入位图，其内部圆和连接不是矢量；早期 trials 与 Round 2 历史 PNG 仍是 Pillow 同场景双渲染并原样保留，revision2 已改由 Edge 从最终 SVG 真实导出，但尚未在 rsvg/Inkscape/其他浏览器间做跨渲染器一致性验证；未覆盖中文、复杂公式、密集网络或真实科研数据。官方数据因运行环境未注入 Vouch credential 而未获取。
