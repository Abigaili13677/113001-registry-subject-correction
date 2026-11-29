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
