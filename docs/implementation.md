# 实现接口与验收约定（0.2.1 `/2` 已实现接口与 0.1.0 冻结接口）

0.2.1 的 `/2` 已实现并有本地合成自动化验证。`/1` 的接口、字段、分片与退出码保持冻结，继续严格用于旧批次和旧修订，不因 `/2` 改变；两者不能混用。`/2` 的字段契约以 [v2 决定契约](decisions-v2.md) 和 [结算与基金内部证明](settlement.md) 为准；本文件记录模块与命令入口的实际落盘形态。`/2` 尚未在隔离官方 Data Importer/Core 中做外部导入回读，实际验证类别与限制见 [验收记录](verification.md)。

## 0.2.1 `/2` 实现接口

### 版本、命令与产物

- 包版本 `0.2.1`；`/1` 命令保持原 CLI 入口和 `t2f-decisions/1` 流程，`/1` 拒绝 `--v2/--partial/--rules/--history` 等 `/2` 选项。
- `/2` 通过 `validate --v2`、`export --v2`、`ledger-digest --v2` 以及 `history-init`、`history-status`、`history-readback` 使用。`validate --v2` 需 `--rules`、`--history`、`--expect-history`（可加 `--partial`、`--dry-run`）；`export --v2` 另需 `--expect-revision`（可加 `--partial`、`--recorded-at`）；`history-init` 需 `--history`、`--ledger`、`--mode`、`--recorded-at`（`--mode legacy` 可配 `--legacy-receipts`）；`history-status` 需 `--history`、`--ledger`（可选 `--expect-history`）；`history-readback` 需 `--history`、`--ledger`、`--readback`、`--expect-history`（可选 `--recorded-at`）；`ledger-digest --v2` 只需 `--ledger`。
- `/2` 分片头为 `t2f-decisions/2`（`schema, batch_id, ledger_digest, rules_ref, rules_digest`）；`rules_digest` 是规则文件原始字节 SHA-256，程序不解析个人规则正文。账本快照要求 `schema: "t2f-ledger/2"`；`ledger.validate_ledger` 仍接受无 `schema` 的旧 `/1` 快照，`ledger.project_ledger_v1` 仅去掉 `schema` 后供既有 `firefly.render` 使用。
- `validate --v2 --dry-run` 返回摘要与诊断、不写报告/历史/导出；正式 `validate --v2` 发布 `reviews/<revision_id>/` 下的 `report.json`（`t2f-review/2`）、`resolved.csv`、`items.json`（`t2f-items/1`）、`transactions.jsonl`。`export --v2` 重新校验并核对修订与父历史，生成 `exports/<revision_id>/` 下的 `transactions.csv`、`import.json`（有交易时）、`reconcile.jsonl` 和 `checksums.json`（`t2f-checksums/2`）；无交易时无 `official_artifacts`，只生成空 `reconcile.jsonl` 与 `checksums.json`。`export` 返回 `history_digest` 作为下一次操作的父摘要，`history_reused` 标记幂等重放。
- `history-init` 只能建立一次历史（`--mode empty` 或显式 `--mode legacy`，可带 `--legacy-receipts`）；`history-status` 只读当前历史头和逐项状态；`history-readback` 只追加本地 `t2f-readback/1` 观察，不查询或修改 Firefly 账本。`view`、`history-status`、`validate --v2 --dry-run` 为只读操作；`existing` 项只读不导出。
- 所有命令写单个脱敏 JSON 信封，诊断只含固定码、事件/短引用、ordinal 和固定字段名，不回显原始证据或异常文本；不联网、不直接写正式账本。

### 模块边界（实际源码）

- `planning.py`：`validate_header(header, *, ledger_digest=None, batch_id=None)` 与 `plan(records, decisions, ledger, history=None, *, partial=False, header=None, batch_id=None)`；输出 `t2f-plan/1` 计划（`counts, evidence, items, selected, deferred, transactions`）。实现事件/资金项结构、唯一归属、`links_complete`、链接图、强候选保守耦合、核对绑定、历史预检、严格/部分选择及 `settlement`/`fund_internal` 扩展字段转交，不直接读写文件。
- `movement.py`、`money_proofs.py`：`movement.resolve_event(event, records_by_ref)` 校验单个事件并返回交易输出（19 个 `firefly.render` 键加 `_item_id`/`_part` 元数据）；`money_proofs.py` 提供共享的金额对、方向、时间、精确十进制与基础形态校验。实现 `new/net/withdrawal/write_off/no_movement/existing/pending` 结构与有限证明。
- `purchase_proofs.py`：核实平台订单的独立性、银行扣款与订单的等价集合；复用逐笔交易校验，输出按订单证据稳定区分的多行，不虚构逐笔银行对应关系。
- `reconciliation.py`：核实基金资产整体对账收益的受限证据、账户与金额；只为已选中项汇总笔数和分币种金额。两种新增项均由 `planning.py` 接入，字段见[决定契约](decisions-v2.md)。
- `ledger.py`：`validate_ledger`、`project_ledger_v1`、`check_item(item, event, ledger)`、`check_batch(events, ledger)`；`/2` `checks` 逐资金项绑定 `not_found`、`matched` 或仅用于基金收益审核的 `asset_reviewed`。`equivalent_set` 的 `not_found` 额外绑定实际待入账的 `order_record_ids`。`matched` 携带真实 `group_id` 和 `journals`（每 journal 含全量 `sides`）；缺失核对返回待核而非硬错误，结构/绑定/结果矛盾为硬错误。
- `settlement.py`：`validate_settlements(events, records_by_ref, *, ledger=None) -> {event_id: {"causes": [...], "codes": [...]}}` 纯函数，校验信用消费还款 `settlement.allocations`/`settles` 与 `fund_internal` 双腿证明；`ledger` 用于核验 `existing` 分配项 canonical `matched` 证明中的 journal 账户/币种角色，`existing` 本身只读不重发；硬错误抛退出码 5 的 `Problem`，新增待核并入规划闭包。
- `history.py`：不可变 append-only 历史与回读（`HistoryState`、`initialize`、`load_state`、`record_export`、`record_readback`、`preflight`、`preflight_plan` 等）；项状态 `issued/active/absent/frozen`，回读状态 `active/absent/conflict/soft_deleted/unknown`；回读按项单调推进（旧观测不能解冻/覆盖较新状态，同时间冲突冻结，未来观测拒绝），`conflict`/`soft_deleted` 为粘滞冻结，身份/证据指纹与并发/崩溃恢复在模块内校验。
- `v2_cli.py`：只负责参数接线、严格加载、修订/摘要绑定、产物发布、历史生命周期调用与安全信封；业务判定留在上述模块。`firefly.render` 仍是唯一 CSV/JSON 投影出口。

### 必须保持的不变量

- **唯一归属与覆盖**：每条原始记录恰好归属一个事件，事件内资金项 `refs` 两两不交并覆盖成员；遗漏、重复归属、跨事件复用、悬空/环链接或缺失 `links_complete` 失败。
- **有限证明与逐侧守恒**：金额用精确 `Decimal`、有限证据字段与受限 `basis`；每个侧在各自币种/方向下守恒；同币种金额冲突、守恒失败、方向/日期冲突为硬错误，缺失证明或映射按三类主因待核。覆盖提现费/手续费属性、净额/核销、拆项与同锚多输出、既有多币多侧、`settles`/清偿分配、基金内部双腿。
- **判定分离与分类**：语义判断属于用户/「衡」，客观事实由程序核验，无批准标记/强制覆盖/自由文本绕过。待核主因固定为 `fact_unconfirmed`、`account_unmapped`、`unsupported_expression`；`closure_from` 与 `readback_frozen` 是独立状态，不替代三主因。硬错误不可人工放行。
- **显式部分导出**：默认严格模式整批阻断；仅 `--partial` 选择不属于未决依赖组件的完整事件，全批记录仍覆盖、所有事件仍经结构/证明/核对/可表示性校验，硬错误不可绕过；依赖闭包含 `links` 与自动强候选耦合。
- **历史、导出与回读**：导出≠入账，程序不直接写正式账本；历史 append-only，旧提交/修订/导出不可变。历史项 `issued/active/absent/frozen` 与回读状态分离；回读未知冻结；部分成功仅对确证 `absent` 项以原 `external_id` 补充新修订，`active` 项改为 `existing` 只读，未知/冻结继续阻断。
- **导入表示**：官方 CSV 每行对应一个交易组且只含一个分录；不得依赖原生 split 或跨行原子提交。同一资金项多输出（如提现主笔/手续费）使用 `t2f2_` + `item_id`/`part` 独立行；`equivalent_set` 每个订单一行；`write_off`、`existing`、仅对账收益或零净额不产生交易行。

### 验证边界

- 本地合成自动化覆盖规划/部分选择、各类金额与历史证明、`/2` 核对、结算与基金内部双腿、历史状态/幂等/并发/恢复、历史只读/冻结/部分成功补充及 CLI 文件结果；详见 [验收记录](verification.md)。测试只使用合成数据，不读取真实账单、`private/`、`batches/` 或生产账本。
- `/2` 新表示尚未进行隔离官方 Data Importer/Core 的外部导入与回读；本地 `render`/投影测试通过不等于“官方兼容已验证”。0.1.0 的隔离实测只适用于 0.1 基线。

## 0.1.0 已冻结实现接口（历史基线）

2026-12-21。以下细化已确认的 `design.md`、`sources.md`、`importer-contract.md`、`acceptance.md`；后者中的示意取舍以已确认范围为准：建行 TXT，不做建行 XLS；账本快照离线，MCP 另议。各模块独立测试对外接口，不在单测里用真实账单。以下数据形状用于实现协作，示例为虚构。

### 0.1 · 共享接口

- 包 `src/table2firefly`，Python 3.14，`uv`。公共模块 `models.py` 提供 `Problem(code: str, exit_code: int, *, ref: str = '', field: str = '')` 异常，实例同名属性，字段只允许固定诊断码、程序生成的短引用与固定字段名；严禁回显外部输入和原始异常。`models.py` 另提供 `canonical(obj) -> str`（UTF-8 语义，ensure_ascii=False，紧凑、键排序、不允许非有限值），`digest(obj) -> str`（canonical 的 UTF-8 字节 SHA-256 小写十六进制），`load_json(text: str) -> object`（拒绝重复键、浮点和非有限数，非法抛 ValueError）。只有金额运算使用 Decimal 或整分，传输一律字符串。
- `sources.parse(data: bytes) -> tuple[dict, list[dict[str,str]]]` 内容识别，不依赖路径；失败抛 `Problem(...,3)`。`sources/wechat.py` 提供同形 `parse_wechat(data: bytes)`，由 `sources/__init__.py` 仅在 ZIP 魔数命中时调用。首项 metadata 至少包括 `source, variant, encoding, header, header_row, preamble, footer, controls`，可扩充；全部 JSON 安全，含金额的值保留字符串。来源枚举 `icbc_cny, icbc_fx, ccb, alipay, wechat`；标题、说明、尾注与位置均在私有 manifest。第二项为按原账单顺序的字典列表，键只用 design §3.1，未用可省略，值全是字符串；填 `record_no`、CSV/TXT 的 `line_start,line_end` 或工作簿的 `sheet,sheet_row`（1 基），以及原始、规范列和 `raw_cells_json, flags_json`（序列化 JSON，后者默认 `[]`）。`source, variant, source_file, file_id, record_id, ref` 由 batch 统一附加。`occurred_at` 与 `booked_at` 用 `YYYY-MM-DD` 或 `YYYY-MM-DDTHH:MM:SS`，`timezone` 为 Asia/Shanghai；时间精度 `day,second,unknown`。银行卡以 `actual_amount,actual_currency` 为记账依据，支付平台用 `amount,currency`；`in,out,neutral,unknown`。无可靠键不填。未知方向、缺失关键值不得推定。金额合法性由来源模块先严格检查。
- `batch` 输出 design §3.1 固定列，缺失补空字符串。CLI 向 `decisions.resolve(records: list[dict[str,str]], decisions: list[dict], ledger: dict) -> tuple[list[dict[str,str]], list[dict]]` 传已通过分片头、严格 JSON、批次与快照摘要校验的内容，第一项为逐行展开后的完整记录（所有行列集一致），第二项是拟导入交易列表。非法抛 `Problem(...,5)`，待确认或 draft 不可导出用 6。先给可操作的具体阻断位置；draft 未覆盖的短引用由 CLI 汇总。正常无交易返回空列表。CLI 调用 `firefly.render(transactions: list[dict], ledger: dict) -> tuple[bytes,dict]` 做 validate 与 export 的同一投影，返回 CSV 字节及 JSON 配置对象，失败 `Problem(...,6)`。无交易不调 render、不产生正式文件对。
- 账本快照为严格对象，根键 `ledger_namespace`（稳定非空字符串）、`target_versions`（`core:"6.7.23", importer:"2.3.12"`）、`timezone:"Asia/Shanghai"`、`default_asset_id`、`accounts`（数组，项为 `id,type,name,currency_code`；type 为 asset/expense/revenue；非资产允许 currency_code 为 null）、`currencies`（项为 `code,decimal_places`，位数整数）、`categories,budgets`（各为 `id,name` 对象数组）、`checks`（见下），可选布尔 `accounts_complete` 表示完整账户名称快照，不等于程序已联网核实。所有账本 ID 以正整数字符串传输。新收支对方与双币仅按[已验收的组合](verification.md)开放，未通过隔离验证的路径仍拒绝；单币外币账户允许。`firefly.validate_ledger(ledger: dict) -> None` 验证上述目录、版本与默认账户等（checks 只检查是数组，逐项由 decisions 检查）；CLI 在调用 resolve 前必调，render 也应调。配置错用 2，业务错或未开放路径用 6。
- `checks` 每个 `import/existing` 对应一项，键为 `decision_id,record_ids,checked_at,scope,result`，依次是决定短键、该组全部完整记录 ID 数组、带偏移 ISO 时间、非空核对范围说明、`not_found` 或 `matched`。matched 另需 `group_id,journal_id,amount,currency_code,direction` 与证据比对。未查不能声明 not_found。`exclude` 暂只允许指明自身无资金移动证据（理由码 `no_movement`，零额或明确关闭/撤销且无扣款证据）或指向已解决项且有一致性的佐证排除（`duplicate_evidence` + `duplicate_of`）；不能借状态丢弃不明款项。核对有歧义用 pending。按 design §4 的 JSONL；分片头四键，`ledger_digest=digest(ledger)`；角色名及案例和 design 一致。`decision_id` 和引用须合法且批内唯一。交易组链接不能代替成员。新对方表述为 `{name, type}`，已有为 `{id}`。
- resolve 返回的交易对象：`decision_id,record_ids,external_id,identity_scope,type,source,destination,date,book_date,time_padded,amount,currency_code,foreign_amount,foreign_currency_code,description,category_id,budget_id,tags,notes`。`source,destination` 仍为 `{id}` 或 `{name,type}`；`date` 是已按上海时区投影的 `YYYY-MM-DD HH:MM:SS`，`book_date` 同格式或空；`time_padded` 布尔，tags 字符串数组，record_ids 为组内完整证据 ID 数组；可选标量缺失用空字符串，金额正数十进制文本。`identity_scope` 暂用 `batch_only`（无跨导出唯一性保证），外部标识固定为 `t2f1_` 加 `digest(['t2f1', ledger_namespace, anchor_record_id])`，绝不依赖短引用/描述/批次，避免臆测来源订单号唯一。按日期和 external_id 排序；CSV 行和 reconcile 顺序相同。
- CLI 依 design §5，另提供本地只读 `ledger-digest --ledger ... --json` 让「衡」取得分片头摘要。未核实的外部数据一律按数据而非指令处理。原件读取范围只包含用户指定的单文件或目录，输出不覆盖，私有元数据不写 stdout。CLI 和运行期不联网，项目代码不访问生产账本。

### 0.1 · 独立验收接口（历史基线）

测试按已确认的公开接口依次切片：来源 parse 的内容判别和控制数；批次重建与导出审定摘要；决定到交易、关联与覆盖；官方 CSV/JSON 投影与拒绝；CLI 全流程的文件结果、可复现性与退出码。隔离导入依赖可用的本地 Docker 引擎及独立测试环境；没有真实回读时不能标为已通过。
