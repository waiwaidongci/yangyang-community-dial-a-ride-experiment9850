# 电话预约回拨问句变体与车队处理事件的操作演示

在工程根目录对新库运行 `python3 -m service --db state/demo.sqlite3 demo`。输出逐步列出结构化响应。使用 `python3 -m service actions` 获取其余操作，`assign-callback-question-set` 是一个可单独调用的业务入口。按下表准备前置状态后，再执行该动作。

| 步骤 | 动作 | 核对字段或状态 |
| --- | --- | --- |
| 1 | `stage-callback-question-sets` | `edition`、`accepted` |
| 2 | `activate-callback-question-sets` | `edition`、`epoch` |
| 3 | `bind-fleet-timer` | `generation` |
| 4 | `ingest-line-utilization` | `recorded` |
| 5 | `bind-fleet-timer` | `generation` |
| 6 | `ingest-line-utilization` | `recorded` |
| 7 | `assign-callback-question-set` | `selected`、`epoch` |
| 8 | `record-callback-result` | `recorded`、`item` |
| 9 | `ingest-line-utilization` | `recorded` |
| 10 | `diagnose-current-inputs` | `violations`、`findings` |
| 11 | `assign-callback-question-set` | `selected` |
| 12 | `compare-receipt-inputs` | `repeatable_inputs` |
| 13 | `ingest-line-utilization` | `recorded` |
| 14 | `diagnose-current-inputs` | `violations`、`findings` |
| 15 | `assign-callback-question-set` | `selected` |
| 16 | `assign-callback-question-set` | `selected` |
| 17 | `bind-fleet-timer` | `generation` |
| 18 | `ingest-line-utilization` | `recorded` |
| 19 | `bind-fleet-timer` | `generation` |
| 20 | `ingest-line-utilization` | `recorded` |
| 21 | `assign-callback-question-set` | HTTP 409 |
| 22 | `record-callback-result` | `recorded` |
| 23 | `assign-callback-question-set` | `selected` |
| 24 | `ingest-line-utilization` | HTTP 409 |
| 25 | `sample-outcomes` | 业务成功 |

## 整班停投判断

`assign-callback-question-set` 现在同时回读整班判断。12 通一班，约成的回单先到、
超时回单晚到时，班内已收约成回单的比例低于三分之一，下一位来电者仍拿短问句；等
超时回单补齐、失败占比达到三分之一，回执改发原问句。回执的 `stop` 字段记录当时的
计数与结论，`review` 为 `decided`、`pending_review` 或 `stopped`：

- `stop.verdict=stop`：失败数已占整班三分之一，缺失回单至多让比例维持或升高。
- `stop.verdict=continue`：已收失败低于已收回单的三分之一，缺失回单不按失败计算。
- `stop.verdict=pending_review`：已收回单会停投，但补齐缺失回单后整班可能不足三分之一；
  回执标待核，来电者先用原问句。

`read-decision-receipt` 按原回执号返回当时发出的问句和当时的 `stop`/`review`。

## 听录音申请

| 动作 | 用途 |
| --- | --- |
| `apply-listening-request` | 提交一班的听录音申请；写明 `deadline`、`budget`，以及候选录音卷。两班都仍能按各自限额定案时才受理。 |
| `update-listening-receipts` | 补记该班晚到的回单计数与剩余待回单，服务重排听录音计划。 |
| `start-listening-volume` | 按听卷单号开始听一卷；整卷费用由受理时定下的一班一次承担。 |
| `record-listening-result` | 记录一卷听过后每通电话是否异常，服务重排其余各卷。 |
| `read-listening-schedule` | 按申请号、听卷单号或无参回读计划、费用与听卷结果。 |

计划按两班全部定案的最长时间与两班合计最多费用比较：省钱又不耽误交班、或提早
交班又不多花钱的安排占优；两者各有利弊时由服务选，本实现取更早交班、再取更低
费用。晚到回单先让两班都能定案的卷免听免收；已开听的卷保留听卷单号和承担班次，
重试不重复收费。
