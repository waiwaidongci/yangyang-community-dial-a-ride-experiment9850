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
