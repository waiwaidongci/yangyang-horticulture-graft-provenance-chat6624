# HTTP 接口

| 方法 | 路径 | 响应 |
| --- | --- | --- |
| GET | /health | 数据库就绪状态与 WAL 模式 |
| GET | /v1/actions | 可执行的业务动作名 |
| POST | /v1/actions/{action} | 执行 JSON 对象并返回 result 及 replayed |
| GET | /v1/audit?limit=25 | 最近已提交动作，limit 可取 1–100 |

POST 请求使用 application/json 和固定 Content-Length，最多 256 KiB。错误返回
`{"error":{"code":"…","message":"…"}}`。400 表示请求格式错误，404 表示路由或动作
不存在，409 表示状态冲突，422 表示业务参数非法，503 表示暂时不可用。

只有明确声明可重放的动作才使用 Idempotency-Key。业务读取始终重新读取状态或权限。
审计接口只返回动作、时间和输入摘要。

## 停办晨报动作

`register-morning-batch`、`seal-morning-review`、`read-morning-batch`、
`record-morning-correction`、`trial-morning-bins`、`plan-morning-report`、
`publish-morning-report`、`supplement-morning-report`、`read-morning-report`、
`list-morning-reports`、`verify-morning-privacy` 及其同义别名都通过上面的
`POST /v1/actions/{action}` 调用，响应同样是 `{"result":…,"replayed":…}`。
业务规则、字段与甲乙丙/乙丙丁示例见[停办晨报操作说明](MORNING_REPORT.md)，
可直接执行的 HTTP 样例见 [`examples/morning-report.http`](../examples/morning-report.http)。
张贴与封存写动作声明了 Idempotency-Key 重放；报告按 `(batch_no, group_id)`
自然去重，并发补报由 SQLite 写事务串行化，重试不会重复张贴。
