# 技术培训登记的分站身份号更正与成绩认领

`records/` 中的资料供线下核对。人员、地点、设备和材料均为合成代号。每份 JSON 是对象数组，`id` 在文件内唯一。时间使用同一业务时钟的相对分钟。班次、证明或任命的结束时刻不计入有效时段。资料中没有标注结束时间的任职或限期表示尚未登记结束。

- `subjects.json` 存放各站本地号与核验变化。
- `registrations.json` 存放课程注册和成绩归属证据。
- `statements.json` 存放对外证明及历史交收。

采用 Python 3.11.2 标准库。可以在项目目录运行：

```sh
python3 -m unittest -v
python3 inspect_records.py
```

查看单个来源可用 `--source`，切换一组资料目录可用 `--directory`。这个入口仅核对已经提供的记录编号。

## 办理更正、出示与接收方核对

`training_ledger/` 在资料之上提供按角色受限的办理服务，`ledger_cli.py` 是它的命令行入口：

```sh
python3 ledger_cli.py show                          # 未办结的更正、争议与待补正证明
python3 ledger_cli.py file-correction enrol-v p8    # 受理某次课程注册的更正
python3 ledger_cli.py confirm-correction corr-1     # 核验经办确认
python3 ledger_cli.py confirm-dispute dispute-b p9  # 确认归属争议（内部就是一次更正）
python3 ledger_cli.py present p9 enrol-u co-op-2    # 本人向指定接收方出示指定课程
python3 ledger_cli.py receive co-op-2 stmt-1        # 接收方签收
python3 ledger_cli.py verify co-op-2 proof-old      # 接收方核对持有的证明
python3 ledger_cli.py trace proof-old               # 追查原证明与补正件
```

命令行默认把进度保存在 `ledger-state.json`，可用 `--state` 指定别的文件，`--reset` 丢弃进度、只按 `records/` 重新开始。

### 约定

- **按单次课程注册更正。** 一个站点本地号下可以有多条注册。确认其中某条属于另一人时，只更正这一条；同一本地号下其它已核对成绩仍按原归属办理。
- **角色受限。** 人员核验经办可核对全部来源并确认更正；站点只按本方编号办事，看不到统一人员编号、别站编号或接收方；学员只能看到与本人有关的注册并出示指定课程；接收方只凭持有的证明核对其中项目与有效性，不能反查别站关系或他人材料。越权访问统一报为“没有这条记录”。
- **争议期间不出示。** 有未办结争议或未确认更正时，该次注册不能出示或认领；已经提出的申请可以保留，等确认后再办。确认属于另一人时，原申请作废，不能由新归属人沿用；确认仍归原人时，原申请继续有效。
- **已交出的证明保留当时范围。** 更正不改写已经出具或签收的证明内容，只把它标为待补正。同一接收方收到接续它的补正件并签收后，原证明才解除待补正。
- **更正落到哪一条、就影响哪一条。** 与更正无关的已核对成绩、证明和认领不受影响；归属变更会使原归属人的认领失效。
- **可追查。** 每条证明都可通过 `superseded_by` / `corrects` 找到后来发出的补正件，并被 `trace` 串成一条链；更正记录同时列出引发它的争议与所涉注册。

## 测试

```sh
python3 -m unittest -v
```

`test_records.py` 核对资料编号；`test_ledger.py` 覆盖更正、出示、接收方核对与追查。

