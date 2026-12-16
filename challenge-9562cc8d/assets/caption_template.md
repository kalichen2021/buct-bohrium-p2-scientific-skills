# 独立图注复核模板（非结果）

> 程序会按实际配置生成逐图 `.caption.md`。本模板供人工复核或扩展任务使用；花括号项必须来自实际输入/计算，不得保留为空或编造。

**图号与标题：** {panel_or_figure_id}，{title}。  
**数据属性与来源：** {正式/合成示例}；{source_file_or_SQLite_query}；SHA-256={source_hash}。  
**科学问题：** {actual_task_intent}。  
**视觉映射：** x={x_field_and_aggregation}；y={y_field_and_aggregation}；颜色/点形/线型={group_or_not_applicable}；面板={facet_or_not_applicable}；颜色连续映射={value_and_color_range_or_not_applicable}。  
**单位与坐标：** x={unit}；y={unit}；x/y 线性或对数={transform}；若 `x_scale:auto` 实际触发，写 {原始x动态范围与阈值、轴标log10(x)、原始x不变、__plotted_x及变换后范围}；未触发或非正x保持线性时写实际决策和结构化warning；基线={zero_or_nonzero_with_rationale}；无双轴。  
**样本与清洗：** 输入 n={input_n}，本图完整且有限案例 n={plotted_n}；NaN/±inf={逐源记录位置、字段原因、排除数量及partial/failed状态}；重复={rule_and_count}；异常={rule_action_and_count}；筛选={explicit_filter_or_none}；未插补。  
**摘要与误差：** {mean/median/raw/count/correlation}；误差={none/SD(ddof=1)/SE=SD/sqrt(n)/95% t CI 公式}；各类别 n={n_values_or_data_snapshot_path}。  
**统计标记：** {无；或真实检验名、双侧性、比较对、原始 p、Holm 校正 p、配置 alpha、是否显著、标记}。严格先判定 `p_holm < alpha`（等值为 ns），显著后才按 p<0.001/p<0.01 给 ***/**，其余显著为 *。不得只写星号。Welch 写明独立观测、组内分布/大样本解释及不要求方差齐性；Mann–Whitney 写明独立性、秩/随机排序估计及同形分布才是位置/中位数解释；Holm 仅覆盖本图配置比较集合，显著不代表因果。  
**分布与色标边界：** violin 仅对 n≥2 且非零值域组声称 KDE；单点/零方差写 {no-KDE原始点+中位线、结构化warning、partial}。常量矩阵写 {常量值、自动/显式扩展范围、数据未改、均匀色非梯度}。  
**可读性：** {色板、非颜色冗余、面板号、图例/色标、极端x动态范围预警或auto实际log10决策、非正x不变换及分面建议、比例尺是否适用}。  
**局限与不确定性：** {scientific_limits_unknowns_and_noncausal_scope}。  
**复跑：** {code_path} + {executed_spec_path} + {source_snapshot_path}；导出和一致性检查见 {audit_path}。
