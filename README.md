# RoleWatch

招聘岗位增量监测与订阅服务。数据源提供岗位列表快照，系统按稳定的来源标识核对每个岗位，区分新增、字段修订、下架和重新开放。无结果、来源异常或清单截断时保留上一版有效数据。

使用 Python 3.12。先执行 `python -m pip install -r requirements-dev.txt`，然后执行 `python -m pytest -q`。测试样例均为合成岗位。

设计起点来自 changedetection.io 的[检查历史与通知记录讨论](https://github.com/dgtlmoon/changedetection.io/issues/4731)。
