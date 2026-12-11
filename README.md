# yangyang-horticulture-graft-provenance-chat

社区苗圃嫁接苗的接穗砧木谱系和转交同意书进入服务后，由嫁接花木谱系对话查证流程输出附授权范围和亲本证据的嫁接来源说明。 业务对象、数据边界和运维流程见[业务说明](DOMAIN.md)。

## 本地运行

```sh
python3 --version
python3 -m unittest
python3 -m service actions
python3 -m service --db state/demo.sqlite3 demo
python3 -m service --db state/demo.sqlite3 audit
python3 -m service --db state/demo.sqlite3 snapshot state/demo-backup.sqlite3
python3 -m service inspect-snapshot state/demo-backup.sqlite3
python3 -m service --db state/live.sqlite3 serve
```

使用 Python 3.11.2。已有 pytest 的环境也可以运行 `pytest -q`。`demo` 读取 `fixtures/demo.json` 并校验每一步的响应。首次演示使用新的 SQLite 路径，下一次完整演示可换一个路径。每个业务动作都是 CLI 子命令，可用 `--input` 接收 JSON 文件或标准输入。`snapshot` 如遇同名目标会返回结构化冲突，`inspect-snapshot --sha256` 可核对预期摘要。

## 停办晨报

社区苗圃的每日复核与分档隐私晨报实现在同一动作总线上：登记批号与一户一张问询单、柜员封存当天逐户结论（只改同意书标题记零户，改签只记实际失去资格的一户，封存后订正留待下次）、两班协商连续整数档宽并保证同批已贴范围合看时每户两态皆可解释、正式张贴与午班分组补报、报号回查、并发与幂等。完整规则见 [停办晨报操作说明](docs/MORNING_REPORT.md)，端到端场景：

```sh
python3 -m service --db state/morning-demo.sqlite3 demo --scenario fixtures/morning_report.json
python3 -m unittest tests.test_morning -v
```

HTTP 样例见 `examples/morning-report.http`。核心纯算法在 `service/domain/morning_bins.py`，持久化与动作在 `service/domain/morning.py`。

## 容器运行

```sh
docker compose up -d --build --wait
docker compose exec api python3 -m service demo
docker compose exec api python3 -m service audit
curl -fsS http://127.0.0.1:20017/health
docker compose down
```

Compose 默认绑定本机端口 20017，可用 `API_PORT` 覆盖。`SEARCH_DB` 指定本地 SQLite 路径，容器默认使用 `/data/service.sqlite3`。`docker compose down` 保留命名卷。容器内 CLI 和 HTTP 共享该卷。新库演示前可用 `docker compose exec api python3 -m service --db /data/second-demo.sqlite3 demo` 显式选择另一份数据库。

## 目录结构

```text
service/             业务服务包
  __main__.py       运行 python3 -m service 的入口
  cli.py            argparse 子命令及 JSON 输入
  application.py    事务分发、重试回执和审计记录
  http_api.py       ThreadingHTTPServer 接口与错误响应
  storage.py        建表、SQLite WAL 和事务管理
  maintenance.py   SQLite 快照与摘要校验命令
  snapshot.py      复制已提交状态并原子发布备份文件
  snapshot_report.py  备份完整性、摘要与表行数
  domain/           持久化业务状态、约束和计算
    audiences.py       Maintain current audience profiles with sponsor and channel constraints.
    decisions.py       Use structured domain evidence and preserve exact quoted provenance.
    desk.py            Capture follow-up questions and enforce reviewed handoff state transitions.
    index.py           Retrieve snapshot-local evidence and produce extractive, reader-bound proofs.
    releases.py        Stage immutable source snapshots and cut over atomically to a reviewed edition.
    morning.py         停办晨报：批号封存、逐户结论、张贴与午班补报动作
    morning_bins.py    分档划分、档宽协商、Pareto 选择与逐户两态隐私核对（纯函数）
    morning_report.py  停办晨报公共 API 的兼容导入面
    workflow.py        Wire each guide's actions through the same transactional operator interface.
tests/               领域规则、持久化、HTTP 与 CLI 的回归测试
  test_morning.py      停办晨报封存、协商、隐私、并发、性能与传输契约
fixtures/            演示步骤及可复用业务示例输入
  morning_report.json  停办晨报 21 步端到端场景
docs/                API、运维与业务操作步骤
  MORNING_REPORT.md    停办晨报业务规则、动作与经典示例结论
examples/            可执行的 HTTP 请求样例
  morning-report.http  停办晨报 HTTP 全流程样例
Dockerfile           Python 3.11.2 slim 镜像构建
compose.yaml         本机 API 服务、健康检查和 SQLite 命名卷
requirements.txt     依赖清单
pyproject.toml       Python 版本及项目元数据
Makefile             test、demo 和 run 快捷命令
```

## 操作资料

- [HTTP 接口](docs/API.md)与[HTTP 示例请求](examples/actions.http)
- [停办晨报操作说明](docs/MORNING_REPORT.md)与[晨报 HTTP 样例](examples/morning-report.http)
- [端到端演示](docs/SCENARIO.md)
- [备份与恢复](docs/OPERATIONS.md)
