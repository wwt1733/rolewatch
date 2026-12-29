"""Offline, deterministic observations with stable example.org identities."""

from .feeds import role
from .monitor import Observation


def snapshot(index):
    phase = index % 6
    day = "2027-04-12" if phase in (0, 5) else "2027-04-28"

    def item(ref, name, city, dept, summary, deadline="2027-04-30"):
        return role(ref, name, city, f"https://jobs.example.org/{ref}", summary, dept, "实习", deadline)

    data = [
        item(
            "R-017",
            "Python 后端开发实习生",
            "杭州" if phase in (0, 5) else "杭州 / 上海",
            "数据平台",
            "维护数据接入服务，参与异步任务的设计与测试。"
            if phase in (0, 5)
            else "维护数据接入服务，参与异步任务的设计与测试。新增 PostgreSQL 慢查询分析和任务失败回放。",
            day,
        ),
        item("R-022", "测试开发实习生", "苏州", "质量工程", "维护接口回归用例与测试环境。"),
        item("R-031", "机器学习平台实习生", "深圳", "算法基础设施", "协助模型服务监控与部署。"),
        item("R-048", "前端开发实习生", "上海", "数据可视化", "参与研发监控控制台与组件库。"),
        item("R-060", "数据分析实习生", "杭州", "运营分析", "核对仓储指标与数据质量。"),
    ]
    if phase not in (2, 3):
        data.append(
            item(
                "R-011",
                "Java 后端研发实习生",
                "上海",
                "供应链技术",
                "参与库存预留、订单一致性和接口治理。",
            )
        )
    if phase in (1, 2, 3, 4):
        data.append(
            item(
                "R-078",
                "后端工程实习生 · 调度平台",
                "南京",
                "平台工程",
                "参与分布式调度服务、任务重试与幂等处理。",
            )
        )
    return Observation({r.ref: r for r in data})


def advance(monitor, tenant, sid):
    ticket = monitor.claim((tenant, sid))
    return monitor.finish(ticket, snapshot(ticket["polls"]))
