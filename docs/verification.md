# 验收记录（0.2.1 `/2` 合成验证范围与 0.1.0 保留实测）

**版本状态**：0.2.1 的 `/2` 已落盘实现，并已由本地合成自动化测试覆盖；本轮复核运行 `uv run --offline --no-sync pytest -q` 通过。**尚未进行** `/2` 在空白隔离官方 Data Importer/Core 中的外部导入与账本回读，因此 `/2` 不能宣称“官方兼容已验证”。以下 0.1.0 的隔离导入实测和本地记录原样保留，仅属于 0.1.0 基线与所列固定版本/场景。

## 0.2.1 `/2` 已验证的合成类别与限制

所有 `/2` 自动化输入均为虚构的 CCB/Alipay 等合成账单、账本、规则、决定、回读与临时目录；不读取真实账单、`private/`、`batches/`、生产账本，不联网，不写正式账本。本轮本地合成测试覆盖：

- **事件、资金项与规划**（`tests/test_planning.py`、`tests/test_v2_acceptance.py`、`tests/test_movement.py`）：每条记录唯一归属事件、资金项 `refs` 分区覆盖、`links_complete`、链接图与环拒绝、强候选保守耦合与 `closure_from`、严格模式与 `--partial` 依赖闭包选择、保留 deferred 且硬错误始终阻断；`existing + new` 同向合计守恒与不守恒拒绝。
- **有限金额证明与资金项种类**：`new`、`net` 净额冲减、`withdrawal` 提现费/多手续费、`write_off` 同向合计/反向核销、`no_movement`、`pending` 与 `existing`；精确 `Decimal`、同币种金额冲突、逐侧守恒、中性/未知方向的受限 `basis`。提现费测试覆盖实收身份与主记录可区分、手续费独立目标/描述/分类属性（`fee_destination` 缺失为 `account_unmapped`、非法目标、`fee_description` 回退 `item_raw`/缺失待核、`fee_category_id`、费用行不继承主预算/备注等）、多手续费不同 `part`、主交易为 `withdrawal` 或 `transfer`、未声明费用不回推；账户证明限制（具体 `account_raw`、单账户银行来源同一原件范围、平台来源须同文件并有具体可定位工具）按实际实现暴露为待核，不以同一平台文件单独证明同账户。
- **`/2` 账本核对**（`tests/test_ledger.py`）：`not_found`/`matched` 核对项、真实 `journal_id` 与 `sides`、同一转账两侧同属一个 journal（不能拆成两个 journal 认领）、逐侧金额/币种/方向/账户、多币多侧与外币报价、多候选 journal 歧义待核、缺失核对为待核而非硬错误、核对结构与绑定矛盾为硬错误。
- **清偿分配与基金内部双腿**（`tests/test_settlement.py`）：信用消费 `withdrawal` 与还款本金 `transfer` 不重复记支出；一对多/多对一分配、部分还款保留消费未清偿余额、还款本金必须全部分配、超额/重复分配/缺少 `settles` 边硬错误、裸 `settles` 待核、费用独立于本金；已有 `matched` 的 `existing` 信用项凭 canonical `matched` 证明与明确 journal 可参与分配且只读不重发；`fund_internal` 必须使用配对的不同来源记录（`out`/`in`、同币同额同日、记录 ID 不同）并投影为一笔资产到资产的 `transfer`，单条 `neutral` 或仅 `basis.semantic="fund_internal"` 保持待核。
- **历史、回读与部分成功**（`tests/test_history.py`、`tests/test_v2_acceptance.py`、`tests/test_cli_v2.py`）：append-only 历史、`issued/active/absent/frozen` 状态与 `active/absent/conflict/soft_deleted/unknown` 回读状态、完整/可信/时效回读质量、逐项单调与旧回读不能解冻/覆盖、同时间冲突与未来观测拒绝、粘滞冻结、旧历史 `--mode legacy` 显式冻结、同父并发与崩溃恢复、身份/证据指纹及来源映射变化检测、`issue` 与 `readback` 幂等/冲突、`active` 输出只在有可重试兄弟时剔除并记 `omitted_active`、零输出历史预检、部分成功只对 `absent` 项保留原 `external_id` 补充导出、`active` 项改为 `existing` 只读；只读模式（`view`、`history-status`、`validate --v2 --dry-run` 不写文件/历史，`history-readback` 只追加本地历史）亦在测试中断言。
- **`/2` CLI 与文件投影**（`tests/test_cli_v2.py`、`tests/test_v2_acceptance.py`）：`--v2` 专属选项与 `/1` 选项拒绝、分片头/账本/规则/批次/历史摘要绑定、严格与 `--partial` 状态及无空 CSV、`reviews/<revision_id>/` 与 `exports/<revision_id>/` 产物、历史幂等重放、提现主笔+手续费多行和拆项多输出经 `firefly.render` 的 CSV/JSON 投影、`t2f1_`/`t2f2_` 身份、对账与校验和；文件只写本地输出目录，不发布半成品。
- **0.2.1 同额独立消费、等价集合与仅对账收益**（`tests/test_purchase_proofs.py`、`tests/test_reconciliation.py`、`tests/test_planning_021.py`、`tests/test_cli_021.py`、`tests/test_v021_acceptance.py` 及 `tests/test_history.py` 0.2.1 增量用例）：覆盖 `new.independence` 独立平台支出逐对验证、`equivalent_set` 金额多重集守恒与 `order_<digest>` 确定性 `part`/部分成功补发（`order_record_ids`、`omitted_active`）、同批消费来源映射冲突（`batch_source_mapping_conflict`）、`reconciliation_only` 与 `asset_reviewed` 审核/规则绑定及按币种汇总，以及纯本批候选归类（`batch_pairs`）与 `reconciliation_only` 历史证据防绕过。
- **0.1 回归**：既有来源识别、证据批次、`/1` 决定解析、导入投影与 PowerShell/CLI 合成测试继续作为回归基线，`tests/test_merge_flow.py` 等保留；这些只证明 0.1 冻结路径。

### 尚未验证 / 不得外推

- **未做 `/2` 外部导入回读**：本轮没有启动隔离 Data Importer/Core 沙箱，也没有对 `/2` 的多行/手续费/拆项/清偿分配/基金内部/历史部分成功等表示做官方配置接受、提交、账本回读或重复检测实测。`/2` 仅可称通过本地合成约束与投影测试，不能称“官方兼容已验证”。
- 0.1.0 下方记录的隔离导入实测来自 2026-12-21 的固定版本环境；它们不能证明 `/2` 新表示或不同币种组合，也不能外推到生产账本、真实原件或未见模板。
- 合成测试中的 `complete`、`trusted`、`scope`、查询范围、真实账本存量与人工确认均为测试输入；程序不能替用户证明查询完整性或真实落账，真实使用须按回读契约人工核对。
- 真实业务去重、分类、预算选择、实际账本状态核对与个人规则不在自动化验证范围内；账本快照只能校验本地声明。`/2` 的账户证明受现有来源字段限制：需具体 `account_raw`、单账户银行来源的同源同文件范围，或平台来源同文件加具体可定位工具；同一平台文件本身不足，缺少证明的净额、提现费或反向核销会停在待核，不能通过伪造字段绕过。

## 0.1.0 实测记录（2026-12-21，保留）

2026-12-21，Windows 本地开发机。这里区分自动化测试、原件只读核验和导入器隔离实例回读。没有对生产账本做查询、写入或版本探测。实际业务去重、分类和入账也不属于本次验证。

### 0.1 · 1. 证据与导入文件

开发基线：Python 3.14.11、uv 0.14.0，`uv.lock` 中应用版本 0.1.0，运行依赖 `defusedxml 0.7.1` 与 `tzdata 2026.6`。开发测试使用 pytest 9.2.0、Ruff 0.17.8、mypy 2.5.0、jsonschema 4.26.0。下述结果针对这一组合。

- 五个来源的本地原件仅用于手工只读验证；统一 `convert` 成功，第二次在同一输出目录执行得到相同的 `batch_id`，并返回 `data.reused=true`。原始文件名、业务标识、金额和批次摘要不写入开发文档。原件非测试依赖；本地统计单独保存在 Git 忽略区。
- 真实批次另用精简视图验证首页和末页，按五个来源单独筛选，返回条数与各原件明细数相符。仅核对条数，不向输出日志写明细。不把转换通过等同于已完成真实账本语义核对。
- 合成双来源测试通过：建行 TXT 和支付宝 CSV 各一条，`convert → ledger-digest → validate → export` 只生成一笔支出，使用银行金额、支付时间，保留两行证据及角色，复跑的业务文件一致。参见 `tests/test_merge_flow.py`。
- 直接读取固定版本 Data Importer 的 `resources/schemas/v3.json`，用 `jsonschema` 对程序生成的 JSON 做一次性离线验证，通过。常规测试不依赖本地官方仓库克隆。

#### 本地回归结果（0.1）

- `uv run --offline --no-sync pytest -q`：554 项通过。新增的全既有、待确认组合测试曾因测试构造复用相同既有交易引用而返回 5；改成不同的合成分录后通过，未放宽业务校验。早期收集时未写完的模块、格式差异均已消除。
- `uv lock --check --offline`、`uv pip check --offline`、Ruff 检查与格式检查通过，mypy 覆盖 14 个源文件且无错误。缺失账本快照按预期返回 2 和 `path_not_found`，不回显路径。
- `uv build --offline --wheel` 成功，检查归档仅有运行包与元数据。在独立 `uv run --offline --no-project --isolated` 环境从该 wheel 安装后，CLI 报告版本 `0.1.0`。
- 用独立临时 Git 元数据核实忽略规则，项目根未初始化版本库。原件、私有报告、批次和环境均不在常规 Git 候选路径内。

### 0.1 · 2. 官方导入器实测

沙箱使用独立 internal Docker 网络和临时数据卷；无真实账单、现有数据库挂载或生产凭据。时区 `Asia/Shanghai`，地区 `en_US`，关闭规则、webhook 及自动导入标签。第一轮无宿主端口，容器内回环访问。以下是第一轮使用的镜像摘要：

|镜像|摘要|
|---|---|
|`fireflyiii/core:version-6.7.23`|`sha256:7dcdf25e2cbed5370c4e42ddd641835f04e30fd11818befc88a3831b08214613`|
|`fireflyiii/data-importer:version-2.3.12`|`sha256:a63769142257d4a49b6f94e8bd283e836dbc91c5b5d7847b67b1166d7f815da7`|
|`postgres:16-alpine`（16.16）|`sha256:e7642ac3e515e24afb33f63eb6a21f3326e4c0ae6110129f5ef206ee48502c93`|

#### 第一轮：程序出口 + 官方 `importer:import` + Core 回读（0.1）

|场景|实测|
|---|---|
|程序 `firefly.render` 输出的 15 列 CSV 与 JSON|7 笔基线导入成功，官方 CLI 退出 0。回查覆盖 CNY 收支、同币转账、同日同额但不同 external_id、USD 单币收支、中文引号、含逗号备注、带空格标签、分类与支出预算、记账日期与日级补零|
|原文件完整重导|官方 CLI 退出 1，新增 0，重复错误 7。该非零退出是上游判重表现，不是适配器导出失败|
|同 external_id 改描述|官方 CLI 退出 1，新增 0，重复错误 1。重导并不更新已有交易|
|软删除后再导入|官方 CLI 退出 1，新增 0，重复错误 7。另在一次性沙箱中，彻底清除已删项后单条导入成功。此项只解释判重现象，不是生产恢复建议|
|手工合成 CSV 对照，非程序输出|新支出对方、CNY 转 USD、带 USD 原币金额的 CNY 支出均可落账；不能据此单独宣称程序已支持|

本轮结束后专用容器、网络、卷和一次性凭据已清理；复查本次命名前缀无残留。未操作其他容器、既有卷或共享镜像。

#### 第二轮：官方 Web 文件流程（0.1）

使用另一套独立容器与临时数据卷，以合成账户/交易自动提交 Data Importer 官方 Web 的上传、配置、角色、转换、提交表单并从 Core 读回。这里测的是实际 Web 表单端点，不是人工点击的可用性，也不是适配器自带网络接入。以下金额仅为合成测试输入。

|来源|实测|
|---|---|
|程序生成|普通 CNY 支出、收入、同币转账 3 笔，核对分类、预算、标签和记账日|
|程序生成|完整目录下新增不重名的支出对方，支付 9.87 CNY，新账户类型为支出|
|程序生成|跨币转账，转出资产减 72 CNY，转入资产增 10 USD，核对了转入侧实际余额|
|程序生成|已有对方的双币支出，主资产扣 20 CNY，外币金额 3 USD|
|程序生成|新增不重名收入来源，8.88 CNY 入账，核对了新建账户类型、实际资产账户、外部 ID、日期、标签及备注|
|程序生成|已有对方的双币收入，入账 30 CNY，外币金额 4 USD，回读两侧币种及金额|
|手工合成对照|另有新收入对方和双币收入各 1 笔，不计入上面 8 笔程序输出|

源码与测试在并行实现期间曾短暂出现目录对象字段尚未接齐的错误，未提交该次交易。完成后重新生成文件，上述程序路径均达到 `submission_done`，无警告或错误，已回查实际结果。第二轮合计 8 笔程序生成、2 笔手工对照，不含任何真实数据。结束后已清理本轮专用容器、卷、网络与临时凭据。

**范围**：这里验证的是 `firefly.render` 到官方导入器再到测试账本的真实链路，CLI 解析到导出的端到端另用合成文件验证；两者不等于把真实原件交给导入器。普通收支新增对方须满足完整目录和无名称冲突，不能与双币组合。双币收支限已有 ID、资产币种 CNY 及外币 USD。跨币转账校验两端账户和金额，实测方向 CNY → USD；其他币种组合不能声称已经实际导入验证。

### 0.1 · 3. 仍需人工把关

- 对账必须看真实落账字段，而不是成功页或退出码。重叠账期重新导出的原件可能生成不同身份，`cell` 判重不能替代「衡」的语义匹配。
- 账本快照只能校验本地声明。未核对、无法证明方向或金额、无法无损表达的交易必须保留待确认；不能为清空待办而伪造排除决定。
- 本次未演练生产迁移、生产回滚或实际用户数据入账。中断后部分成功、跨版本配置迁移、未见银行导出布局和各类币种精度极值仍需额外验证。版本变化应重跑[验收矩阵](acceptance.md)。
