# table2firefly

在本地把五种原始账单整理成一份可追溯的证据 CSV。由用户或「衡」提交处理决定，经校验后生成 **Firefly III 官方 Data Importer** 的 CSV 与配置文件。程序不连接 Firefly III、Notion、MCP 或任何模型；不替用户记账。

首版面向 Windows、Python 3.14、uv。目标为 Firefly III Core 6.7.23、Data Importer 2.3.12，时区 `Asia/Shanghai`。版本变化时先核对兼容性；[导入契约](docs/importer-contract.md) 说明为何不能直接把增强 CSV 交给导入器。

## 使用之前

1. 新建一个仅存放本批原始导出的目录，例如 `samples`。保留银行/平台原文件，不用 Excel 重存。支持工行人民币借记卡 CSV、工行外币账户 CSV、建行原生 TXT、支付宝 CSV（含蚂蚁财富）、微信支付 XLSX 的[已核验布局](docs/sources.md)。不要混入压缩包、旧建行工作簿、个人配置或生成文件。
2. 在项目根打开 PowerShell，执行 `uv sync --locked`。初次准备解释器和依赖可能需要联网，完成后使用下面的 `--offline --no-sync` 方式运行。命令不需要提供密码、令牌或账本地址。
3. 原件、`private/`、`batches/` 的所有内容均按敏感财务数据管理。请勿上传、提交 Git、贴进公共聊天或随意分享运行输出。`.gitignore` 不是访问控制。使用本机文件权限保护原件和独立保存的摘要。`view` 是给已授权人员或 Agent 的数据视图，不是公开日志。

## 首版能表示什么

- 支持普通支出、收入、同币转账和非人民币单币账户。对账本中已有的账户使用 ID，不使用银行卡号。只有完整账户目录可核实、名称不冲突时才允许以名称新增普通收支对方。资产、预算和分类都必须已存在。
- 双币收支只支持已有对方、CNY 资产金额与 USD 外币金额的组合。跨币转账要求已知的两个资产账户、对应币种和独立金额依据，实测组合是 CNY 转 USD。程序不补汇率；新对方加双币、拆分分录和其他不可表示组合均阻断。
- `pending` 阻断整批。程序不会自动净额化退款、推断中性流水的方向或排除零元记录。若没有可靠的账本核对或资金方向证据，即使文件转换成功，也可能暂时无法导出。

## 1. 建立证据批次

以下路径为示例，每批使用新的输出目录。输出必须在原件目录以外。

```powershell
uv run --offline --no-sync table2firefly convert --input samples --out batches/run01 --json
uv run --offline --no-sync table2firefly view --batch batches/run01 --limit 20 --json
```

成功后，独立保存 `convert` 回执中的 `batch_id`。不要让后续处理者以一份改写后的 manifest 自证。检查 `evidence/records.csv` 与 `evidence/manifest.json` 的来源、行数和控制数。原件有更新就另建一批，不覆盖已有证据。短引用如 `r17` 只在该批有效。

## 2. 生成处理决定

按[「衡」文件协作手册](docs/heng.md) 准备 `private/ledger.json` 和 `batches/run01/decisions/v1/*.jsonl`。没有 MCP 也可以用经核实的人工快照。不应把“未查询”当成“未入账”。

```powershell
uv run --offline --no-sync table2firefly ledger-digest --ledger private/ledger.json --json
```

每个分片绑定同一账本快照、批次和规则版本。决定只引用来源金额与时间字段，不编辑证据。两条流水是同一笔消费时，通过同一决定处理两条记录，不能把金额相加。已入账的交易引用实际交易组和分录。缺乏依据时标为 `pending`，不得编造交易或换个理由跳过。

## 3. 校验，再按通过的版本导出

将下面的占位符替换为本批回执中的完整值。校验失败时不要继续导出。

```powershell
uv run --offline --no-sync table2firefly validate --input samples --batch batches/run01 --expect-batch <批次摘要> --decisions batches/run01/decisions/v1 --ledger private/ledger.json --json
```

确认本次结果、每笔的来源依据、排除理由和导出计数，再使用 `validate` 通过时返回的 `revision_id`：

```powershell
uv run --offline --no-sync table2firefly export --input samples --batch batches/run01 --expect-batch <批次摘要> --decisions batches/run01/decisions/v1 --ledger private/ledger.json --expect-revision <修订摘要> --json
```

`export` 会重新验证，不能用修改后的 `resolved.csv` 替代决定，也不能复用已经过期的校验摘要。修改意见请创建完整的新修订，例如 `v2`，保留 `v1`。

## 4. 手工导入与对账

仅把该修订 `exports/` 下的 **`transactions.csv` 和 `import.json`** 在你自己的官方 Data Importer 文件导入界面配对使用。不要交给它原始账单、`records.csv`、`resolved.csv`、快照或对账清单。不要调整列顺序、删除空列或通过 Excel 另存。先检查默认账户、角色、外部标识列与预览中的交易方向，出现警告时先查明原因。

导出成功不等于账本已写入。让「衡」或用户以 `reconcile.jsonl` 为核对清单，对照实际账本中的 `external_id`、账户、金额、币种、日期、分类、预算和标签。中断或重复提示时先核对哪些已落账，不能直接换 ID 重传。程序能保证同一原件的标识可复现，不能保证银行重导重叠账期后仍有相同 ID。

## 重跑、修订与中断

- **转换中断**：原件未变时重新运行同一条 `convert`。同目录结果完全一致时，`data.reused` 为 `true`；若内容冲突则停止，不要为继续而清空旧结果。重新导出原件或更换模板时另建批次。
- **决定尚未完成**：用 `view --uncovered --decisions ...` 定位未认领记录。`pending` 是有去向但尚未解决，不会因未认领数变为 0 就被放行。`validate --draft` 不发布可供导出的批准结果。
- **校验后改动**：新的决定或快照都要重新校验。不能用旧修订摘要授权新内容，不要直接编辑生成的 `transactions.csv` 来修错。
- **官方导入中断**：先读账本。已落账的改为 `existing` 并写入核对依据，对未落账项重新审定。官方标识检测会拦截部分软删除记录；不要为了重试而清空账本、清除历史或换锚绕开检查。

## 返回码与开发

|退出码|处理方式|
|---:|---|
|0|读取状态与计数；没有待导入交易时不要上传空文件|
|2|检查参数、目标版本或账本目录|
|3|确认原件格式、表头、编码和来源控制数|
|4|核实原件、证据和可信摘要是否一致，勿手改摘要绕过|
|5|修正冲突、遗漏、错误引用或金额依据|
|6|处理待确认项或当前导入方式无法表示的交易|
|7|检查输出冲突、路径与权限；不要删除老批次解决问题|
|1|未预期错误，保留脱敏错误码并排查|

从开发目录核验：`uv run --no-sync pytest`、`uv run --no-sync ruff check src tests`、`uv run --no-sync ruff format --check src tests`、`uv run --no-sync mypy src/table2firefly`。测试只使用合成数据，禁止以真实账单或生产服务作为测试依赖。源码分发包有独立文件白名单，不包括开发测试目录和私有数据；wheel 仅分发运行包与包元数据。

参考：[术语](CONTEXT.md) · [技术设计及 MCP 备忘](docs/design.md) · [首版接口](docs/implementation.md) · [验收计划](docs/acceptance.md) · [实测记录与限制](docs/verification.md)。
