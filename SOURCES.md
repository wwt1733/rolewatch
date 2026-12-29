# 设计参考与范围

[ChangeDetection.io 的检查历史与通知规划讨论](https://github.com/dgtlmoon/changedetection.io/issues/4731)启发了检查日志与通知追踪的设计。岗位模型、解析器、调度逻辑和订阅接口独立实现，未引入上游源码。

公开输入格式依据 [Greenhouse Job Board API](https://docs.greenhouse.io/job-board.html) 和 [Schema.org JobPosting](https://schema.org/JobPosting)。接入方须自行确认数据来源允许自动访问和再使用。示例仅包含虚构岗位及保留域名，不采集个人简历，也不自动投递。

初版工程、测试和演示数据由 AI 辅助生成。依赖版本见 [requirements.txt](requirements.txt)。
