# 停办晨报：复核封存、分档协商与隐私范围

社区苗圃每天复核“前一天还能领苗”的家庭，一户留一张问询单。本模块在现有
动作总线（CLI / HTTP / `Application.dispatch`）上实现停办晨报：

1. 柜员选定旧单，封存当天逐户复核结果，得到批号下各户“原来 / 当天”的领苗
   结论和停办户数；
2. 柜台与两个班（互助组、接苗班）协商每组的连续整数分档和可接受档宽；
3. 按封存真数贴出每组所在档的范围，并保证把同批所有已贴范围合在一起看，
   每一户仍“照常领苗”和“已经停办”两种情况都说得通；
4. 午班可凭同一封存结果补报别的分组；旧报号永远能查回原名单、分档和当时
   贴出的范围；并发补报与重试不会重复张贴。

纯算法在 [`service/domain/morning_bins.py`](../service/domain/morning_bins.py)，
持久化与动作处理在 [`service/domain/morning.py`](../service/domain/morning.py)，
可执行的完整步骤见 [`fixtures/morning_report.json`](../fixtures/morning_report.json)，
回归测试见 [`tests/test_morning.py`](../tests/test_morning.py)。

## 动作一览

所有动作都走统一入口：`python3 -m service --db <db> <action> --json '<对象>'`，
或 `POST /v1/actions/<action>`。除下列规范名外还注册了一组同义别名
（如 `seal-morning-report`、`trial-morning-report`、`supplement-morning-report`），
完整列表见 `python3 -m service actions`。

| 动作 | 用途 | 关键字段 |
| --- | --- | --- |
| `register-morning-batch` | 登记批号与一户一张旧问询单（含同意书快照） | `batch_no`、`actor`、`day`、`slips[]` |
| `seal-morning-review` | 柜员选定旧单并封存当天复核结果 | `batch_no`、`review[]`、`selected?` |
| `read-morning-batch` | 内勤凭批号回读逐户原/当天结论、停办户数、订正与报数 | `batch_no` |
| `record-morning-correction` | 登记封存后才到的订正，留待下次复核 | `batch_no`、`household`、`correction` |
| `trial-morning-bins` | 试报：一方定自己的档宽上限，问另一方最窄能报多宽 | `groups[]`、`ask_group`、`turn_group?`、`cap?`、`privacy?` |
| `plan-morning-report` | 柜台定档 dry-run：枚举安全分档、Pareto 前沿与选定方案 | `groups[]`、`protect?`、`privacy?` |
| `publish-morning-report` | 正式张贴晨报（首班，可一次一或两组） | `batch_no`、`groups[]`、`protect?` |
| `supplement-morning-report` | 午班补报别的分组，每次一组或两组 | `batch_no`、`groups[1..2]` |
| `read-morning-report` | 凭报号回查原名单、分档、当时范围 | `report_no` |
| `list-morning-reports` | 列出同批已公开的整批晨报 | `batch_no` |
| `verify-morning-privacy` | 对一批已贴范围做逐户两态核对 | `batch_no` 或 `households`+`constraints` |

写动作同时登记在 `workflow.REPLAY_ACTIONS`，HTTP 可带 `Idempotency-Key`，
CLI 可带 `--request-id`；即便不带键，`(batch_no, group_id)` 唯一约束与
动作内的已张贴检查也保证重试不重复张贴。

## 封存与停办户数

每张旧单记录一户的原来结论（默认 `eligible`，即前一天还能领苗）和当时的
同意书快照（`doc/title/assignee`）。当天复核逐条给出 `conclusion`
（`eligible`/`active`/`照常` 或 `suspended`/`停办` 等别名均可）以及当前
同意书快照。引擎对同意书差异分类：

- **只改标题**（同一文书、同一受让人，仅 `title` 变化）：`title_only`，
  不产生资格变化。四户旧单即使都因标题变更而显示“有变化”，逐户复核后
  全部仍可领，本批 `suspended_count = 0`。
- **改签给别人**（`assignee` 变化）：`reassignment`。只有原来持有同意书、
  实际失去领苗资格的那一户记为停办；新受让人若不在本批复核名单内，也只
  计失去的那一户。`suspended_count` 按“原来可领 → 当天停办”的实际失去
  过渡计数，响应同时给出 `lost_households` 与 `suspended_households`。
- 封存后再次提交不同复核结果返回 `409 morning_batch_sealed`；相同载荷的
  自然重试返回原封存结果（`already_sealed: true`）。
- 封存后的订正写入 `morning_corrections`，处置恒为
  `deferred_next_review`，不修改封存快照与停办户数；`read-morning-batch`
  会带回这些订正。下一批次（新批号）自然承接下次复核。

封存结果（含每户结论、同意书前后快照、计数与请求摘要）以 JSON 不可变快照
存入 `morning_batches.seal_data`；报告行另存名单、分档、范围与协商元数据。
因此午间档案再换版，旧报号仍能查回当时的原名单、分档和贴出范围。

## 分档与隐私的精确含义

组 `g` 有 `n_g` 户，真数 `k_g ∈ {0,…,n_g}` 是该组停办户数。分档是
`0..n_g` 的一个划分：若干首尾都算、互不重叠、首尾相接的整数区间
`[lo, hi]`，覆盖每个整数恰好一次；档宽 `w = hi - lo`（单值档宽度为 0，
整组一档 `[0,n]` 宽度为 `n`）。张贴时只公开真数所在档的区间。

设同批所有已贴范围为约束 `l_g ≤ Σ_{h∈g} x_h ≤ u_g`，其中
`x_h∈{0,1}` 表示某户停办。把满足全部约束的分配枚举出来：对每户 `h`，
若可行分配中同时存在 `x_h=0`（照常领苗）和 `x_h=1`（已经停办），则该户
仍“说得通两种情况”。所有户都满足时整份晨报通过隐私核对
（`check_transcript` 返回 `private: true` 及 `leaks`）。

规划器提供两种保证口径：

- `privacy="scheme"`（晨报默认）：对候选分档集合，枚举**所有**可能的停办
  组合，要求每一种结果贴出的范围都通过上述核对——即“无论这批哪些户
  停办”。
- `privacy="transcript"`（午班补报默认）：已贴范围是固定事实，只要求
  封存真实结果对应的整份实际转录通过核对；这正是“按办妥后街坊实际看
  得到的整批晨报决定新档宽”。

### 试报、冲突与 Pareto 选择

- 每个组可报一个能接受的最大档宽 `max_width`（该组最宽档不得超过它）。
- `trial-morning-bins` 的轮询语义：一方用 `turn_group`+`cap` 给自己的
  档宽定上限，`ask_group` 是被询问的另一方；`narrowest_width` 从 0 到
  组大小递增搜索，返回在联合隐私约束下另一方最窄可报到的宽度及达成方案。
  两班可以轮流调用更新各自上限。
- `plan-morning-report` / `publish-morning-report` 枚举所有安全分档组合：
  若存在全部满足各自上限的方案，取档宽 Pareto 前沿中总宽最小的确定性
  方案（`selection="within_requested_widths"`）。
- 若上限无法同时满足（`conflict: true`），柜台用 `protect` 指定保哪边的
  精度；选择在超额向量 `excess_g = max(0, widest_g - requested_g)` 的
  Pareto 前沿上，优先最小化受保方超额，再最小化最大超额与总和。未指定
  `protect` 时采用确定性的均衡兜底（`balanced_conflict`）。响应的
  `width_report` 逐组给出 `requested_width`、`widest_width`、
  `excess_households`（“最宽会差几户”）以及最终分档；`frontier` 列出
  全部 Pareto 候选，供两班核对。
- 若调用方显式给出分档但该分档通不过核对，或根本不存在安全方案，张贴
  返回 `409 no_suitable_partition`（错误 `details.diagnosis` 给出诊断），
  即“没有合适的分档就直说”，且事务回滚、不留报告。
- 选择规则保证：若另一份方案能让一边少超几户而另一边不多超，当前选择必
  已在该 Pareto 前沿上（测试
  `test_counter_priority_resolves_conflict_and_reports_excess` 固化）。

### 经典示例的确定结论

四户 `jia/yi/bing/ding`（甲乙丙丁），互助组
`M={jia,yi,bing}`、接苗班 `R={yi,bing,ding}`，两班都想用二分档
`[0,1]|[2,3]`（最宽 1 户）回答“本组是否至少两户停办”。当实际为
`{jia,yi}` 停办、`{bing,ding}` 照常（即甲、乙停办）时，双方都贴
`[2,3]` 与 `[0,1]`：联合约束迫使 `jia=1`、`ding=0`，街坊据此知道
“甲家停办、丁家照常”。

在 `scheme` 口径下枚举全部 8×8 种分档，只有三组宽度向量
`(M,R)=(1,3)`、`(3,1)`、`(3,3)` 始终安全（至少一组必须整组一档
`[0,3]`）。因此双方上限都为 1 时构成冲突：

- 试报：互助组把自己的上限定为 1，问接苗班最窄宽度 → **3**（只能
  `[0,3]`），伴随互助组分档 `[0,1]|[2,3]`。
- 柜台 `protect="mutual-aid"`：正式方案为互助组宽 1（真数 2 贴
  `[2,3]`，保留“至少两户”的答案），接苗班宽 3（贴 `[0,3]`）；
  对接苗班“最宽会差 2 户”（申报 1、实得 3）。合并后 8 个可行分配中
  每户两态皆可。
- 若保接苗班则对称得到 `(3,1)`。

`tests/test_morning.py::PerformanceTests` 用该四户两组载荷连续办理 20 次
试报（经完整动作总线与审计事务），断言至少 19 次耗时低于 150 毫秒；本机
实测中位数约 16 毫秒、最大约 46 毫秒。

## 午班补报与并发

- 补报动作用 `supplement-morning-report`，每次 `groups` 为 1–2 组；新组
  的名单必须是本批号家庭的子集。规划时把库内所有已贴范围作为固定约束，
  并以封存逐户结论核对“整份实际转录”。
- 两个柜员并发补报时，`Application` 的 `BEGIN IMMEDIATE` 写事务把张贴
  串行化：后提交者在自己的事务内读到先提交者已办妥的整批晨报，再据此
  决定新档宽；最终统一再做一次全转录隐私核对，失败则整体回滚。
- 同一 `(batch_no, group_id)` 只有一行：并发提交同一组时，后到者走
  “已张贴”幂等返回；相同 `Idempotency-Key` 的并发重试由回执表保证只
  执行一次。测试覆盖两种并发形态与 6 线程同键重试。
- `read-morning-report` 的公开快照只含名单、分档、贴出范围、相位与协商
  宽度/核对结果，不含封存精确真数；精确逐户结论只在
  `read-morning-batch`（内勤柜内视图）中返回。

## 本地走查

```sh
# 完整 21 步场景（标题改 0 户、改签 1 户、隐私协商、张贴、报号回查、补报、
# 不安全分档被拒、两组合并补报）
python3 -m service --db /tmp/morning-demo.sqlite3 demo \
  --scenario fixtures/morning_report.json

# 单个试报（内联四户两组，无需先建库数据）
python3 -m service trial-morning-bins --json '{
  "households": ["jia","yi","bing","ding"],
  "groups": [
    {"group_id":"mutual-aid","members":["jia","yi","bing"],"max_width":1},
    {"group_id":"reception-shift","members":["yi","bing","ding"],"max_width":1}
  ],
  "turn_group":"mutual-aid","cap":1,"ask_group":"reception-shift"
}'

# 回归（新增 36 个用例；全量 119 个用例）
python3 -m unittest tests.test_morning -v
python3 -m unittest          # 全量
pytest -q
```

HTTP 示例见 [`examples/morning-report.http`](../examples/morning-report.http)。
