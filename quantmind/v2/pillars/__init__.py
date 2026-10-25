"""quantmind.v2.pillars — 四维投研特征与评分（Alpha）.

- common：路径、交易日历、时点规则、研究池；
- ann_events：巨潮公告分类缓存（MacBERT v2.2 + 高召回预筛）；
- audit：A1 数据可用性统计；
- fundamental / events / flow / price：四个维度的特征；features：特征注册表、features_for、回填与覆盖率；
- score：A3 截面百分位评分、驱动子项、否决清单。
配置：configs/v2/pillars.yaml；文档：docs/v2/data_availability.md、docs/v2/pillars.md。
"""
