# RoleWatch　招聘岗位增量监测

[![verification](https://github.com/wwt1733/rolewatch/actions/workflows/verify.yml/badge.svg)](https://github.com/wwt1733/rolewatch/actions/workflows/verify.yml)　[来源配置](catalog.example.toml) · [版本算法](rolewatch/revisions.py) · [回放结果](sample/workload.json) · [设计参考](SOURCES.md)

一条招聘信息的地点从杭州变成杭州和上海，截止日期也延长了。RoleWatch 保留修改前后的字段，把变更交给匹配的订阅。主键取自岗位来源，所以列表调序、标题空白和链接跟踪参数的变化不会创建一批“新岗位”。

![展示地点、截止日期与岗位职责的修改前后对照](sample/preview.png)

## 先试一遍

在 Python 3.12 虚拟环境中运行以下命令，打开 [本机工作台](http://127.0.0.1:8212)。默认绑定回环地址，数据保存在 `var/` 的 SQLite WAL 数据库。没有默认外部来源或推送地址。

```sh
python -m pip install -r requirements.txt
python -m rolewatch serve
```

1. 点击「导入示例与订阅」。第一份清单建立基线，第二份新增一条岗位并修改一条岗位。点选左侧记录查看修改的字段。
2. 点击「推进一轮」。Java 岗位首次缺失，仍列在全部岗位中。再推进一轮才确认下架。第三次推进时岗位重新开放，可以翻看同一编号的三个版本。
3. 在收件箱核对通知，暂停或新增订阅。示例为手动驱动的合成岗位，通知只进站内收件箱，不请求示例域名。

## 连接获准使用的完整清单

复制 [catalog.example.toml](catalog.example.toml) 为 `catalog.toml`。将示例地址替换为有权访问的数据源，原生进程设置环境变量 `ROLEWATCH_CONFIG` 为该文件路径。重启服务后在「来源管理」中选择关注。每个来源保持唯一稳定的 `code`，更换组织或岗位 ID 语义时使用新代码。

| kind | 预期格式 | 关键检查 |
| --- | --- | --- |
| `greenhouse` | [Greenhouse Job Board API](https://docs.greenhouse.io/job-board.html) 的完整 jobs 响应，建议请求带 `content=true` 的列表 | 列表长度必须和 `meta.total` 一致 |
| `jsonld` | 静态 HTML 中的 [JobPosting](https://schema.org/JobPosting) 结构化数据 | 支持数组与 `@graph`，需要职位链接，优先使用稳定标识 |
| `snapshot` | 下面所示的 UTF-8 JSON | 提供方须显式声明完整清单，记录需要稳定的 id |

```json
{
  "complete": true,
  "jobs": [
    {
      "id": "dev-040",
      "title": "Python 后端实习生",
      "city": "杭州",
      "department": "数据平台",
      "contract": "实习",
      "summary": "开发数据接入服务",
      "deadline": "2027-04-28",
      "url": "https://jobs.example.org/roles/dev-040"
    }
  ]
}
```

只处理单次完整响应。前端渲染、登录、分页、跳转或需授权令牌的站点应先由获授权的上游导出完整清单。程序不会自行打开职位描述里的链接。接入前确认对方许可、使用条款和访问频率要求。

## 为什么有些检查没有产生变更

```mermaid
flowchart LR
 A[到期来源] --> B[抢占租约]
 B --> C[条件 HTTP 请求]
 C --> D{完整且有效}
 D -->|否| E[保留快照并记录原因]
 D -->|是| F[按来源和岗位编号比较]
 F --> G[(同一事务写入版本与收件箱)]
 G --> H[按通知编号投递]
 H --> I[接收端去重]
```

- **调度**　工作节点通过 PostgreSQL 行锁和 `SKIP LOCKED` 领取到期来源，请求在事务外执行。返回时再验证租约，旧节点的迟到结果无法改写新版本。连续两次无变化后延长间隔，出现变更后回到基础间隔。失败时指数退避并加入抖动，尊重上游 Retry-After。最小间隔按租户和来源计算，多个租户共用上游时还需控制汇总频率。
- **确认下架**　同一岗位必须连续缺席两份有效清单。首次缺失会清空 ETag 与 Last-Modified，下一轮要求获取完整清单。304、解析失败、空列表、编号冲突、限流和连接失败都不能确认下架。
- **异常保护**　在招岗位至少 8 个且单次缺失超过 60% 时暂停应用这份清单，保留上一次的岗位状态，在检查日志中记为 `suspicious_drop`。全部下架的真实情况也会触发保护，需要人工核对。每次最多 4 MiB、1,200 个岗位。只接受 UTF-8 与未压缩响应。
- **订阅**　关键词和地点各自按任一词匹配，两组同时满足。排除词作用于标题。修订前后任一版本匹配就通知，防止地点改走时静默消失。初始导入只建立基线，单来源最多 32 条规则。
- **投递**　版本与通知同事务写入，规则和事件的组合有唯一约束。管理员可为指定租户在配置文件中声明 HTTPS Webhook。发送时携带稳定的 `Idempotency-Key`，接收方需把编号和业务变更一并落库。网络失败、429 和 5xx 会重试，默认最多 5 次，死信可在收件箱手动重放。暂停规则会取消尚未发出的请求，在途 HTTP 请求无法撤回。

## 运行多个工作节点

```sh
python checks/setup_env.py
docker compose up --build -d --wait --scale worker=2
docker compose ps
```

启动脚本会新建私有 `.env` 和空的 `catalog.toml`，保留现有文件。Compose 使用 PostgreSQL 16、独立 API 和工作进程。工作台输入 `.env` 中的 `TENANT_KEY`，默认租户为 team。用 `docker compose down` 停止并保留数据卷。

原生多进程部署分别执行 `python -m rolewatch api` 和 `python -m rolewatch worker`。二者使用相同的 `DATABASE_URL`、来源和渠道配置。API 的 `TENANT_KEYS` 接受多对逗号分隔的 `租户名=密钥`，每个密钥至少 24 个 ASCII 字符。工作节点通过 `WORKERS` 配置轮询并发，默认每进程 2 个轮询槽和一个投递循环。关闭演示用 `DEMO=0`。

| 接口 | 用途 |
| --- | --- |
| `GET /live`、`GET /ready` | API 存活与工作节点心跳 |
| `GET /api/overview`、`POST /api/sources` | 已关注来源及可选目录，按 code 关注 |
| `GET /api/sources/{id}` | 最近 40 轮检查和订阅规则 |
| `GET /api/sources/{id}/events` | 版本变更，传 role_id 可查询含初始基线的完整岗位历史 |
| `GET /api/sources/{id}/roles`、`/inbox` | 岗位或通知，支持 limit 和 offset |
| `POST /api/sources/{id}/rules`、`/schedule` | 新增订阅或申请一次遵守频率约束的检查 |
| `POST /api/notices/{id}/read`、`/retry` | 标为已读或重试死信 |

使用请求头 `X-API-Key`，本机免密模式的写请求可传 `local`。写请求需要 Content-Length，JSON 上限为 16 KiB。完整参数见 [API 实现](rolewatch/api.py)。对外部署前还需配置 TLS、连接速率限制、密钥轮换、数据库备份和数据保留周期。历史表默认不自动删除。

## 复现实验

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q
python -m checks.workload
python -m playwright install chromium
python -m checks.dashboard
```

默认使用临时 SQLite。指定 `TEST_DATABASE_URL` 时必须使用独占的 PostgreSQL `roles_test` 库，测试会清空其中的监测数据。脚本只对本机的测试来源和测试接收端发请求，轮询时钟由脚本加速。

[本机 PostgreSQL 回放](sample/workload.json)从 1,000 个合成岗位开始。每轮 12 个竞争者，9 轮共发出 9 次清单请求。清单乱序、空响应、限流和异常缩减均未产生变更。确认新增 20、修改 30、下架 10、重开 10。测试接收端对其中 10 条在写入后故意回复 503。80 次投递请求最终形成 70 条唯一记录。这依赖接收端去重，不能保证任意外部系统只执行一次。
