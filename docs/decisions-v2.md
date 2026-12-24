# v2 决定契约与规划接口（0.2.1）

本文件冻结 `/2` 决定、离线账本核对、规划 `plan()`、`movement.resolve_event()`、`ledger` 与 `history.preflight()` 的公开接口。`t2f-decisions/1`、`decisions.resolve()` 与既有批次/证据/导入契约保持不变，不被静默重解释。跨事件信用消费/还款分配与基金内部证明的补充约束见 [`docs/settlement.md`](settlement.md)。

## 1. 分片头与识别

`/2` 每个 JSONL 分片首行头对象，键恰为：

```json
{"schema":"t2f-decisions/2","batch_id":"<64位小写十六进制>","ledger_digest":"<64位小写十六进制>","rules_ref":"<非空规则引用>","rules_digest":"<64位小写十六进制>"}
```

- `ledger_digest = digest(raw_ledger)`，即完整账本快照对象的规范 JSON SHA-256。
- `rules_digest` 是规则内容摘要（64 位小写十六进制），由调用方计算；程序只校验形状与绑定。
- `planning.validate_header(header, *, ledger_digest=None, batch_id=None) -> None` 校验头；错误码：`invalid_header`、`unsupported_decisions_schema`、`ledger_digest_mismatch`、`batch_id_mismatch`（均退出码 5）。
- 一个决定集混用 `/1` 与 `/2` 分片应显式失败；`/1` 路径不提供 `--partial`。

## 2. 账本快照 `/2` 与核对项

`/2` 快照根键与 `/1` 相同（`ledger_namespace, target_versions, timezone, default_asset_id, accounts, currencies, categories, budgets, checks`，可选 `accounts_complete`），并要求 `schema: "t2f-ledger/2"`。`ledger.validate_ledger` 接受 `/2` 与无 `schema` 的旧 `/1`；其他 `schema` 为配置错误（退出码 2）。`ledger.project_ledger_v1(ledger)` 是投影到既有 `firefly.render` 的唯一入口，仅去掉 `schema`。

`checks` 每项绑定一个 `new`/`net`/`withdrawal`/`existing`/`equivalent_set`/`reconciliation_only` 资金项。除下述专用字段外不得扩展：

- 基础键恰为：`check_id`（唯一短键）、`decision_id`、`item_id`、`record_ids`（完整证据 ID 非空唯一数组）、`checked_at`（带偏移 ISO 时间）、`scope`（非空）、`result`（`not_found`、`matched` 或 `asset_reviewed`）。
- `equivalent_set` 只能用一个 `not_found`，另需非空、唯一的 `order_record_ids`。`record_ids` 是**整个资金项**银行和平台证据的完整 ID 集；`order_record_ids` 是逐笔核实未入账的**平台订单**完整 ID 集，必须恰为本次应输出的订单（首次为全部订单，部分成功补发时不含历史可信回读已 `active` 的订单）。不得写成银行与订单行的配对，也不能将这个专用字段用于普通 `not_found`。
- `reconciliation_only` 只能用 `asset_reviewed`，另需 `asset_account_id` 和 `policy:"aggregate_fund_income"`，须与资金项一致。绑定的是一条收益证据、现有资产账户和审核范围，不是某笔已入账交易；不得带 `journals`、`group_id` 或 `order_record_ids`。`checked_at` 是带时区的实际审核时点，不得早于收益发生时间；`scope` 写明核实过的产品、账户范围、期间和政策依据。审核的真实性与范围完整性仍由审核方负责，程序不解析规则正文。
- `matched` 另需：`group_id`（正整数 ID 字符串）与 `journals`（非空数组）。
- `journals` 每项对应**一条真实 Firefly 分录（journal）**，键恰为：`journal_id, type, date, precision, sides`。转账的两个资金侧属于同一 `journal` 的 `sides`，不得拆成两个 journal。
- `sides` 每项键为 `{account_id, direction, amount, currency_code}`，可选成对 `{foreign_amount, foreign_currency_code}`；`account_id` 必须在账本账户目录存在，`currency_code` 必须在币种目录存在；同一 journal 内 `(account_id, direction)` 不得重复；每类 journal 都必须至少有一个转出侧和一个转入侧：`withdrawal` 为资产→费用，`deposit` 为收入→资产，`transfer` 为资产→资产且两侧账户不重叠；各币种主侧金额精确平衡；外币字段表示定价而非主金额，同币种外币报价须一致，跨币种 journal 须用外币报价显式连接对侧合计。
- 全局约束：`check_id` 唯一；`(decision_id, item_id)` 唯一；每个 `new`/`net`/`withdrawal` 项必须恰有 `not_found` 核对，每个 `existing` 项必须恰有 `matched` 核对；`write_off`、`no_movement`、`pending` 不允许绑定核对；证据 `record_ids` 不得跨检查重叠；检查 `record_ids` 必须等于对应项 `refs` 的完整记录 ID 集合。同组 `group_id` 可由多个已核实 `existing` 项独立认领，但各核对的完整 journals 规范视图必须严格一致（否则 `group_journals_mismatch` 硬错误），且每项必须显式指定互不相同的 `existing_journal_id`；同一 journal 不得重复认领，`journal_id` 不得跨组复用。
- 缺失核对不是硬错误，而是证明待核（`fact_unconfirmed`）；`ledger.check_batch` 省略该项，`ledger.check_item` 抛 `Problem("missing_check", 6)`。多分录 `existing` 未指定 `existing_journal_id` 时同样按待核处理（`existing_journal_ambiguous`）。
- 其余核对结构错误、结果矛盾、绑定不一致、重复认领均为硬错误（退出码 5）。
- `ledger.check_batch(events, ledger) -> dict["<decision_id>/<item_id>", proof]`；`proof` 含 `result, check_id, decision_id, item_id, record_ids` 以及 `matched` 时的 `group_id, journals`（journals 按 `journal_id`、sides 按 `(account_id, direction, currency_code, amount)` 排序）。`ledger.check_item(item, event, ledger)` 为单项入口，`item` 需带 `event_id` 与排序后的 `record_ids`。`net`/`withdrawal` 在台账视图中按 `new` 的 `not_found` 语义绑定。`equivalent_set` 的规范证明另含排序后的 `order_record_ids`，`asset_reviewed` 另含经核验的 `asset_account_id, policy, checked_at, scope`。
- 既有多币多侧仅用于本地核对；不得借导入器改写既有交易。

## 3. 事件与资金项

一个决定集是完整整批输入：每条批内原始记录必须**恰好归属一个事件**（`members`），不得遗漏或重复认领。

事件对象键：

```json
{
  "decision_id": "e1",
  "members": ["r1", "r2"],
  "items": [ ... ],
  "links": [{"kind": "refund_of", "target": "e2"}],
  "links_complete": true,
  "reason_code": "optional_code",
  "reason": "非空说明",
  "pending": {"code": "needs_confirmation", "reason": "待确认事项", "causes": ["fact_unconfirmed"]}
}
```

- `decision_id` 批内唯一；`members` 非空唯一引用。
- `links` 必填（可为空数组），项恰为 `{kind, target}`；`kind ∈ {refund_of, cancellation_of, settles, shares_total_with, depends_on, duplicate_of}`，`target` 必须是批内另一事件；拒绝自指、重复和环。
- `links_complete` 必须显式为 `true`。缺失或 `false` 表示关联影响范围未声明/不完整，整批在严格与部分模式下都全局阻断（`links_scope_undeclared` / `links_scope_incomplete`，退出码 6）；空 `links` 本身不能放行。
- 可选 `pending` 精确键 `{code, reason, causes}`：`code` 为小写固定码（非 `other`），`causes` 是下方三个主因的非空子集。仅有事件级 `pending` 时 `items` 允许为空（此时省略 `item.refs` 分区）。
- 无事件级 `pending` 时 `items` 非空；只要 `items` 非空，其中**所有**资金项（含项级 `kind: "pending"`）的 `refs` 必须非空唯一、两两不交且并集恰为 `members`（逐记录唯一归属）。

资金项公共键：`item_id`（事件内唯一）、`kind`、`refs`（非空唯一成员引用）；除 `pending` 和 `equivalent_set` 外必须有 `primary`（属于 `refs`）。`kind` 只能为 `new, existing, net, withdrawal, write_off, no_movement, pending, equivalent_set, reconciliation_only`。后两种及 `new.independence` 的约束见下节。

- `new`：`anchor`（属于事件 `members`，可与其他项共锚）、`transaction`、可选 `basis` 及下述受限 `independence`。`transaction` 沿用 `/1` 字段与约束（`type, source, destination, amount_from, date_from, description`，可选 `book_from, foreign_from, category_id, budget_id, tags, notes`）；所有来源引用必须在 `refs` 内，`amount_from.ref == primary`。
- `net`（净额）：与 `new` 相同的 `anchor/transaction/可选 basis`，另必需 `offsets` 非空数组，每项 `{ref, amount_from, basis}`。`basis` 键为 `{field, equals, semantic}`，字段限 `status_raw, kind_raw, item_raw, method_raw, category_raw, direction_raw, account_raw`，以证据原值精确相等核验；`semantic ∈ {refund, reversal, cancellation}`，且须符合受限语义词表（`refund` 仅 `status_raw` 退款成功/已全额退款/对方已退还/已退回/已退款*；`reversal` 撤销/冲正等；`cancellation` 交易关闭/已取消/已关闭/取消），否则 `basis_semantic_invalid` 硬错误。同账户证明规则（无新增证据字段）：先判显式冲突——两侧 `account_raw` 均非空且不等，或两侧 `method_raw` 均非空且不等，一律 `net_account_mismatch` 硬错误（即使同文件，不回退）。通过仅限：(a) 两侧相同且非泛化的具体 `account_raw`（泛化值 `"" "/" "其他" "未知" "未知账户" "无" "-" "—" "N/A"` 不接受）；(b) 已知单账户银行模板 `icbc_cny/icbc_fx/ccb` 的同 `source + file_id`；(c) 多渠道平台 `alipay/wechat` 的同 `source + file_id` 且两侧 `method_raw` 均可定位且相等（定位符为尾号/掩码卡号或 `余额宝/零钱/花呗/借呗/月付/白条/分付/账户余额` 等具体钱包工具；裸渠道名和通用值不是定位符，平台任一侧携带具体 `account_raw` 时不得改用文件回退）。不满足为 `net_account_unproven` 证明待核。冲减项须方向明确且与主项相反、同币种、金额为正、不冲突账户证据；净额 = 主金额 − 各冲减金额之和，按 `Decimal` 精确计算且不得为负。净额 > 0 时导出一笔交易；净额 = 0 时不导出但该项仍必须有 `not_found` 核对（零输出不得仅凭声明抵消）。
- `withdrawal`（提现手续费）：与 `new` 相同的 `anchor/transaction/可选 basis`，并必需 `received_from`（`ref.field`，在 `refs` 内且方向为 `in`）与 `fees` 数组（可为空；项结构同 `offsets`，`basis.semantic` 限 `fee`，字段限 `item_raw/kind_raw/category_raw/method_raw/status_raw` 且值属于固定手续费词表）。主记录与手续费记录须满足上述同一账户证明（显式冲突 `fee_account_mismatch` 硬错误；银行单账户模板同文件或平台同文件+相同可定位资金工具可证；缺失/混合为 `fee_unproven` 证明待核）。`received_from` 必须具备可追溯账户身份（具体 `account_raw`、银行模板 `source+file_id`，或平台 `source+file_id+可定位 method`），且必须与主记录身份可区分（缺失/混合 `fee_unproven`，身份相同 `fee_conservation_mismatch` 硬错误）。主金额毛额 = 实收金额 + 手续费合计（同币种、`Decimal` 精确守恒）；未声明手续费而毛额 ≠ 实收为证明待核（`fee_not_declared`）。
  可选键：`fee_destination`（账户引用，`fees` 非空时必需；缺失/空为 `account_unmapped` 待核；可与主 `destination` 不同，但不得等于 `transaction.source` 或 `transfer` 的主 `destination`，否则 `fee_destination_invalid` 硬错误）、`fee_description`（可选有效描述；缺省取各手续费记录 `item_raw`，不可得为 `fee_description_unproven` 待核）、`fee_category_id`（可选分类 ID）。
  导出主交易（金额为实收，类型/来源/目的/描述/日期取自主交易）及每笔手续费交易（独立 `part`，依次 `main`, `fee`, `fee2`...）。手续费交易固定 `type:"withdrawal"`、`source=transaction.source`、`destination=fee_destination`、`date/book_date/time_padded` 同主交易、金额为该手续费证据对、币种为主币种、`foreign_amount/foreign_currency_code` 为空、`description=fee_description` 或该手续费记录 `item_raw`、`category_id=fee_category_id`、`budget_id=""`、`tags=主交易 tags`、`notes=""`；不继承主交易 `destination/description/category_id/budget_id`。每笔都参与全局可表示性校验，且该资金项需要 `not_found` 核对。
- `existing`：`existing_group_id` 必需，可选 `existing_journal_id`。规划按主证据的方向、金额与币种匹配命中 journal 的一侧；指定 journal 时须命中该 journal，未指定且唯一命中则采用，多个命中为证明待核（`existing_journal_ambiguous`），0 命中或方向/金额冲突为硬错误。主证据所有币种必须被所选 journal 的 sides（含 `foreign_currency_code`）覆盖；否则为证明待核（`existing_currency_unexplained`）。`matched` 的 `group_id` 与 item 的 `existing_group_id` 双向一致，所选 `journal_id` 必须来自该核对。
- `write_off`（核销/合计核对）：`offsets`（非空唯一目标项 ID，目标只能为同事件 `new` 或 `existing`，每项全局最多被核销一次）、`amount_from`（等于 `primary.field`）、`relation ∈ {same, opposite}`。
  - `same`：目标仍正常导出；各目标主侧须同币种同方向，核销主金额等于目标主金额精确合计（支持已有 + 新记混合合计）。
  - `opposite`：一对一冲正/撤销，`offsets` 必须恰有 1 个目标且为 `new`（多目标 opposite 为硬错误 `write_off_target_invalid`）；核销证据方向与目标明确相反、同币种、金额精确相等；核销主记录与目标主记录须满足上述同一账户证明（同一原件若为银行单账户模板可证；多渠道平台须同文件且相同可定位资金工具，裸渠道名/通用值不算；显式不等为 `write_off_account_mismatch` 硬错误，缺失/混合为 `write_off_account_unproven` 证明待核）；被核销的 `new` 项取消导出（无交易），其余正项不得被吞掉。
  - 核销本身不导出交易、不绑定核对（保持无核对；目标 `new` 仍保留其 `not_found` 核对）。
- `no_movement`：只有公共键与 `primary`；`/2` 收窄为：全部 `refs` 不得有正金额对（存在正金额即硬错误 `no_movement_counter_evidence`），且每个引用须满足明确零额（可解析金额对全为 `0`）或（无金额对、方向非明确收付且状态为 `交易关闭`/`已撤销`）；既不满足零额又无取消/关闭依据则为证明待核（`no_movement_unproven`）。非零 neutral + 关闭/撤销仅凭状态词不再放行。`/1` 原语义保持不变。
- `pending`：精确键 `{item_id, kind, refs, code, reason, causes}`；`causes` 非空子集为三主因，不做业务证明。
- 可选 `basis`（`new/net/withdrawal`）：允许主证据方向为 `neutral/unknown` 时依据精确原始字段证明方向；`semantic ∈ {fund_income, fund_internal, wallet_transfer, credit_repayment}`，字段与语义词表受 movement 固定规则限制（如 `fund_income` 仅允许收益/利息/分红且交易类型须 `deposit`；`fund_internal` 须 `transfer`；`wallet_transfer` 须 `transfer`/`withdrawal`；`credit_repayment` 须 `transfer`）。缺依据或原始字段为空为待核（`direction_unproven`/`basis_unproven`），原值不符为硬错误（`basis_mismatch`），语义/字段/交易类型不合法为硬错误（`basis_semantic_invalid`）。禁止关键词推断。
- `/2` 对同一选中记录内同币种金额字段相互不一致（如 `amount` 与 `actual_amount` 同为 CNY 但数值不同）一律为硬错误 `amount_basis_conflict`，不再静默取优先级高者；`/1` 不变。

### 0.2.1 扩展：同额与仅对账

仍使用原五键分片头、`/2` 账本和同一历史命名空间。以下扩展是证据契约，不是批准开关。完整合成示例见[衡的手册](heng.md#同额独立消费等价集合及仅对账收益)。

1. `new` 可选 `independence`，精确为 `{order_ref}`；该引用须为本项唯一记录，且等于 `primary` 和 `anchor`。仅适用于普通单币平台支出（`withdrawal`）：`amount_from` 须为 `<ref>.amount`，`date_from` 须为 `<ref>.occurred_at`，禁止 `foreign_from` 和 `book_from`，`source` 须为已映射资产账户 `id`，支付工具须为带银行前缀与 4 位尾号的银行卡（拒绝钱包工具和组合支付）。两项都出具证明时，程序核验同来源、文件、具体出资工具和资产账户，以及可靠且不同的流水、订单、时间或商户等证据。只解除这对资金项的粗匹配，不解除相同来源标识、缺核对、其他候选或历史冻结。不能靠调整目标费用账户或交易描述证明独立；同批消费的同身份证据若映射到不同 `source.id`，以硬错误 `batch_source_mapping_conflict`（退出码 5）阻断。
2. `equivalent_set` 作为事件唯一项（所在事件禁止同时声明 `settlement`、`fund_internal` 或事件级 `pending`），键恰为 `{item_id,kind,refs,bank_refs,orders}`。每个 `orders[]` 恰为 `{ref,transaction}`，每个 `transaction` 为以该订单自身 `<ref>.amount` 与 `<ref>.occurred_at` 举证的单币 `withdrawal`（禁止 `foreign_from` 和 `book_from`，`source` 须为已映射的同一资产账户 `id`）。不得提交 `primary`、`anchor` 或手写 `part`。`bank_refs` 和各订单引用各自唯一、互斥，并集为 `refs`；完整集合归一个资金项，银行和平台不是两份收入或支出。
   - 至少两笔。在同一上海交易日、同一出资资产、同方向同币种下，银行扣款和成功支付各自独立；银行侧限工行/建行单账户模板（`icbc_cny`/`icbc_fx`/`ccb`）同一原件且每条须有非空、互不相同的同币种余额，支付侧来自同一平台原件且工具须为带银行前缀与 4 位尾号的非信用卡银行卡（拒绝信用卡、钱包工具和组合支付）。同批同身份消费若映射到不同 `source.id`，以硬错误 `batch_source_mapping_conflict`（退出码 5）阻断。核验全批候选范围、重复和关联反证，不能从更大的未解释候选组中任取子集。额外的未解释扣款或平台支付，即使商户不同、不触发原粗键碰撞，也要和整组一起进入依赖闭包，不得由 `--partial` 单独放行。
   - 精确比较两侧的**金额多重集**，同时检查每笔输出与平台订单及总额守恒；总和相同不代表等价。不能推测汇率、混入退款/费用、合计为单笔或按列表位置臆造配对。证据不足暂缓，确定的结构、方向和金额矛盾为硬错误。
   - 取完整 `record_id` 字典序最小的平台记录作确定性锚。每个订单的 `part = "order_" + digest(["t2f-order/1", 订单的 record_id])`，沿用 `t2f2_`，每个输出共享本项的全套证据 ID。成员顺序不改变交易身份，签发后成员不可增删或重新分组。可信回读部分成功时保留整组，仅补发原身份的 `absent` 输出，并在 `omitted_active` 列明已入账部分。不同资金项不能共享证据。
3. `reconciliation_only` 作为事件唯一项（所在事件禁止同时声明 `settlement`、`fund_internal` 或事件级 `pending`），键恰为 `{item_id,kind,refs,primary,amount_from,asset_account_id,policy,basis}`。`refs` 仅一条，`amount_from` 须为 `<primary>.amount`，`policy` 固定 `aggregate_fund_income`，`basis` 精确为 `{field:"item_raw",equals:原值,semantic:"fund_income"}` 且与 `item_raw` 精确相等。必须同时具备有效规则绑定、独立的已完成中性基金收益证据、正的单币金额、匹配币种的既有资产账户及本项的 `asset_reviewed`。不根据金额大小、名称关键词、规则摘要或人工勾选直接放行。
   - 0.2.1 仅支持支付宝（`alipay`）账单的受限形态：方向 `neutral`、`direction_raw` 为空或 `不计收支`、状态 `交易成功`、分类 `投资理财`；`method_raw` 与 `counterparty_raw` 去首尾空白后须相等且限于受支持钱包产品（`余额宝`/`零钱通`/`理财通`）或具体 `*基金`（名称长度 > 2）。`item_raw` 与 `basis.equals` 精确相等，且去空白后须由产品名、可选的连字符/破折号/空格和收益动作（`收益发放`、`收益到账`、`收益入账`、`收益`）构成；仅含收益关键词不够，且明确禁止含 `分红` 等受禁词（触发硬错误 `reconciliation_event_conflict`）。必须有可靠、独立的来源流水，不能存在退款等关联反证。资产映射按核对和目录验证，不按资产名称猜测。
   - 它既不是 `no_movement`，也不是 `pending` 或 `existing`。普通收付、申赎、退款、利息费用、内部划转不得借此免记。不得设置 `transaction`、`anchor`、认领已有分录、用于核销、清偿或基金内部双腿。
   - 审核通过后为 `selected`，零交易、零签发、无 `external_id`；仍检查原始证据唯一归属、候选、历史及关联闭包。缺审核、证据不足或账户未映射仍暂缓，审核错绑和客观矛盾仍阻断。仅对账的政策不改变普通逐笔 `fund_income` 对交易类型 `deposit` 的要求。

### 三个主因与独立状态

所有待核/暂缓事件报告的主因只能是以下三个（可多选）；不输出 `semantic_pending`/`proof_pending`/`readback_pending` 等内部阶段名，语义/证明/回读仅作内部校验阶段：

- `fact_unconfirmed`：事实未确认（显式待核、缺核对、证据/金额/方向/核销不足、疑似重复/共享总额关联、强候选重叠、回读未确认导致的待核事实等）；
- `account_unmapped`：账户缺失/名称或映射未确认（如 `accounts_incomplete`、`account_name_conflict`、`new_account_type_unsupported`、`unknown_account`）；
- `unsupported_expression`：当前受支持表达式无法表达（如双币/新对方受支持组合之外、`same_currency_transfer_foreign_unsupported` 等）。

**闭包传导与回读冻结是独立状态，不替代主因**：

- `closure_from`：因关联（`links` 或自动强候选耦合）传导而暂缓时，列出根因事件 ID；纯闭包事件 `causes` 可为空。
- `readback_frozen`：历史回读未确认/冻结时置真，并在 `codes` 保留历史模块返回码；不得被改写为三主因之一。

**自动保守耦合**：除 `links` 外，规划对没有独立性证明的强候选保守关联并标记 `fact_unconfirmed`（detail code `strong_overlap_candidate`），不能只依赖 `links_complete` 布尔值。筛查覆盖 `new/net/withdrawal/equivalent_set/reconciliation_only` 以及 `pending` 资金项的原始证据（纯 pending 事件无交易也参与）：按证据粗指纹（来源/上海日期/金额/币种/方向/账户/对方）、可靠来源标识（同来源的非空 `transaction_id` 或 `order_id`）及拟导出交易粗指纹（类型/双方账户/金额/币种/日期）相交判定。关联只表示保守暂缓并进入闭包，绝不据此宣布同笔、合并或去重。显式 `duplicate_of`/`shares_total_with` 链接触发 `fact_unconfirmed`；其目标通过闭包一并暂缓。

## 4. 身份（外部标识）

- 普通独立资金项（同一锚在批内仅一个 `new/net/withdrawal` 项且只导出一笔交易）保持 `/1` 三元组公式：`"t2f1_" + digest(["t2f1", ledger_namespace, anchor_record_id])`，不加入 `item_id`。
- 共锚新增项（同一锚下有多个 `new/net/withdrawal` 项）或多输出项（`withdrawal` 主交易与手续费交易，以及 `equivalent_set` 各订单输出）使用：`"t2f2_" + digest(["t2f2", ledger_namespace, anchor_record_id, item_id] + ([part] if part else []))`；`part` 为 `main`、`fee`、`fee2` 等，`equivalent_set` 使用确定性 `order_<digest>`（公式与确定性锚见 §3）。不得静默替换已签发锚；历史模块对同锚旧标识冲突保持硬阻断。
- 交易记录的 `decision_id` 为事件 ID；`record_ids` 为该资金项 `refs` 对应完整记录 ID 的排序数组；`identity_scope` 固定 `batch_only`。

## 5. `movement.resolve_event`

`movement.resolve_event(event, records_by_ref) -> list[dict]`：校验一个事件的新记/净额/提现/核销金额证明与逐侧守恒，返回导出交易列表（每笔为 19 个 `firefly.render` 键 + `_item_id` + `_part` 元数据；规划剥离元数据、注入 `external_id` 与排序后的 `record_ids`）。

- 硬错误退出码 5（结构非法、引用/成员冲突、金额依据冲突、方向冲突、同日约束冲突、未声明币种的明确冲突、核销合计/方向/账户不符、basis 原值不符或语义词表不符、未证明目标等）。
- 证明不足退出码 6（`amount_unproven`、`direction_unproven`、`basis_unproven`、`fee_not_declared`、`fee_unproven`、`net_account_unproven`、`write_off_account_unproven`、`no_movement_unproven` 等），规划在部分模式下转为 `fact_unconfirmed`。
- 缺失核对、待核项、既有项由 planning/ledger 判断；`/2 no_movement` 收窄规则 movement 同样执行（正金额 `no_movement_counter_evidence` 硬错误，证明不足 `no_movement_unproven` 待核），`/1` 不变。
- 同事件佐证须同日、同币种/金额一致；转账另一侧可显式 `in` 作为对侧。

## 6. `history.preflight`

历史模型以 `history.py` 的 `HistoryState`（`issued|active|absent|frozen` 与 `t2f-readback/1`）为唯一权威。规划调用：

`history.preflight_plan(history, ledger, planned_new)` 返回 `{pending, exclude_external_ids, excluded}`，分别是按事件的历史待核码数组映射、只读省略的标识列表及按标识的 `{event_id, item_id, part, status:"active_read_only"}`。存在纯本批碰撞时另有 `batch_pairs`，每项是按外部标识排序的两元素数组。规划必须逐对处理，包括同事件内的不同输出；未证明独立的两端附加 `fact_unconfirmed` / `strong_overlap_candidate` 并参与依赖闭包，不能当作历史回读冻结。凡候选涉及真实历史，仍走历史保护。本批证明不授权解除历史冻结。

- `history` 可为 `None`、已加载 `HistoryState` 或 `to_dict()` 快照。
- `planned_new` 每项：`{event_id, item_id, part, external_id, anchor_record_id, record_ids, evidence_fingerprints, transaction}`；多输出资金项按输出分别列出并共享该资金项证据 `record_ids`（同一 `event_id/item_id`、不同 `part` 允许共享）。
- 局部分辨（部分成功补充导出）：仅当同一 t2f2 共享证据组存在可重试兄弟输出（new 或已确认 absent）时，已 `active` 的输出列入 `exclude_external_ids`（只读已入账，不再重发）；规划将其从该资金项 `outputs`、事件交易与最终 `transactions` 中剔除，并记录在 `items[].omitted_active`。该组没有可重试兄弟时，active 保持硬错误 `history_item_active`（退出码 5），不得被静默省略。
- 零输出历史预检：规划为所有非 `existing` 且无导出交易的项（`write_off/no_movement/pending` 及无导出的 `new/net/withdrawal`，含 `net=0`、被 opposite 取消的 `new`）追加 `evidence_only: true` 的预检项（精确键 `{evidence_only, event_id, item_id:"", kind, anchor_record_id?, record_ids}`），与正式 `planned_new` 一并通过 `history.preflight_plan` 校验。历史中任何已存在项若共享该锚点或覆盖/重叠这些记录 ID，返回硬错误 `history_conflict`，阻止以零输出/核销方式绕过已入账或已签发核对；即使没有正式导出交易（空计划）也照常执行；`history=None` 时返回 `history_uninitialized` 待核。`item_id` 留空使共享证据组不参与同组豁免，同一锚点/证据不能借槽位相同绕过。`existing` 项由账本核对处理，不重复纳入。
- 来源证据防绕过：`planned_new` 每项附带 `evidence_fingerprints`（对资金项全部 `refs` 原始证据行调用 `history.evidence_candidate_fingerprint(row)`，排序去重）；历史同时按交易候选键与来源证据候选键比对，使换源文件或改账户映射后仍暴露候选重叠。`history.record_export` 的 issue item 也应携带对应证据指纹（CLI 由批次行按 `record_ids` 计算或传 `source_evidence`）。
- `pending` 只包含回读待核事件及固定码（如 `history_uninitialized, history_issued, history_unknown, history_frozen, history_overlap_candidate` 等），规划将其写入 `readback_frozen` 与 `codes`，不改写三主因。
- 回读单调与防旧回读：每个历史项维护 `last_observed_at`，回读按项单调推进；`observed_at` 早于该项最新观测的旧回读不能解冻、改写或清除较新的冻结/冲突状态（旧 `absent` 不能覆盖较新的 `incomplete/unknown/conflict/stale/expired` 冻结），同 `observed_at` 出现冲突状态时冻结为 `conflict`，未来观测时间被硬拒绝 `history_readback_invalid`。只有过期/未完成/不可信/陈旧冻结解除后，且回读完整可信、观测时间晚于该项最近签发时间并覆盖该项、同业务指纹的确认 `absent` 才允许原 `external_id` 重试；任何冻结/冲突状态继续返回 `readback_frozen` 待核，严格阻断、部分暂缓，不得重导或换 ID。历史链、索引、旧提交与已签发项保持不可变，旧修订产物不得被覆盖。
- 畸形/命名空间不符/身份或活跃冲突、篡改分别按 `Problem` 退出码 5/4 阻断；已确认 `absent` 且同指纹重试允许。强候选重叠可返回 `history_overlap_candidate`（与规划自身耦合叠加也不漏放）。
- `history.preflight(history, ledger, planned_new) -> dict[event_id, list[code]]` 保留严格行为（任何 active 即硬错误），没有规划层证明的本批候选返回 `strong_overlap_candidate`。
- `reconciliation_only` 的 `evidence_only` 检查额外携带 `evidence_fingerprints`，以主记录身份检查历史锚占用；已签发证据或锚的精确冲突为硬错误，换文件后来源粗键命中历史也会暂缓。它不登记为已签发交易；跨期整体对账须核实覆盖期间，不得把本地审核报告当作账本已入账证明。
- 不修改旧提交、历史索引格式或原外部标识。旧 `/2` 纯本批碰撞的诊断归类可能改变 `plan_digest`。仅对已签发修订、在其原父摘要上验证精确重放时，允许还原旧候选分类并验证修订和签发内容；禁止把兼容路径用于新工作或重传。

## 7. `planning.plan` 接口与输出

```python
plan(
    records: list[dict[str, str]],
    decisions: list[dict[str, Any]],
    ledger: dict[str, Any],
    history: Any = None,
    *,
    partial: bool = False,
    header: dict[str, Any] | None = None,
    batch_id: str | None = None,
) -> dict[str, Any]
```

纯函数，无 I/O、不修改入参。默认严格（`partial=False`）；`header` 在底层 `planning.plan(...)` 中可选，提供时校验并与 `digest(ledger)` 绑定，但包含 `reconciliation_only` 项时必须传入带有效规则绑定（`rules_ref`、`rules_digest`）的 `header`，否则该事件以 `rules_unbound` 暂缓；`decisions` 为事件对象列表（分片头由调用方校验）。

返回：

```json
{
  "schema": "t2f-plan/1",
  "mode": "strict",
  "ledger_digest": "...",
  "rules_ref": "...",
  "rules_digest": "...",
  "counts": {"records":0,"events":0,"items":0,"selected_events":0,"deferred_events":0,"selected_items":0,"deferred_items":0,"transactions":0},
  "evidence": [{"record_id":"","ref":"","event_id":"","item_id":"","status":"selected","causes":[],"closure_from":[],"readback_frozen":false}],
  "items": [{"event_id":"","item_id":"","kind":"","refs":[],"primary":"","status":"selected","causes":[],"closure_from":[],"readback_frozen":false,"check_id":"","external_id":"","external_ids":[],"outputs":[{"external_id":"","part":""}],"omitted_active":[{"external_id":"","part":""}],"anchor_record_id":"","existing_group_id":"","existing_journal_id":"","offsets":[],"relation":"","code":"","reason":""}],
  "selected": [{"event_id":"","item_ids":[],"transaction_count":0,"reason_code":"","reason":""}],
  "deferred": [{"event_id":"","causes":[],"closure_from":[],"readback_frozen":false,"codes":[],"reason_code":"","reason":""}],
  "transactions": []
}
```

- 仅当存在 `reconciliation_only` 项时增加 `counts.reconciliation_only`（已选项数）与计划顶层 `reconciliation_only: {items,records,amounts}`。`amounts` 为按币种分组的精确十进制字符串合计，只统计 `selected` 项。审核明细在 `items[].reconciliation`，与原始记录、审核核对和规则摘要关联。本地 `items.json` 和 `report.json` 保存汇总；常规 CLI 信封不回显明细或金额。纯已审核零交易且没有暂缓时是 `nothing_to_import`，不是 pending；零输出无需签发、不写交易对账清单行。
- `items[]` 条件审计键（仅在对应形态出现时附加）：`equivalent_set` 附加 `bank_refs` 与 `orders`（`{ref: part}` 映射）；带 `independence` 的 `new` 附加 `independence`（`{"order_ref": ...}`）；`reconciliation_only` 附加 `rules_digest` 与 `reconciliation`（`{amount, currency_code, asset_account_id, policy, amount_from, basis, checked_at, scope}`）。
- `evidence` 按输入记录顺序逐条审计；`items` 按 `(event_id, item_id)` 排序；`selected/deferred` 按 `event_id` 排序；`transactions` 为选中事件的 19 键 `firefly.render` 可渲染行，按 `(date, external_id)` 排序。回读已确证 `active` 且同组存在可补发输出的部分，仅从 `outputs/transactions/counts.transactions` 剔除，不改变事件选择状态；`omitted_active` 记录被剔除的 `{external_id, part}`。
- 无导出交易时不生成正式导入文件；`plan` 仍返回空 `transactions` 与计数。显式部分模式下若选中事件存在但全部为零输出（`existing`/`no_movement`/零净额/已回读 `active` 剔除等）且仍有暂缓事件：计划为 `mode:"partial"`、`counts.transactions==0`、`selected_events>0`、`deferred_events>0`，CLI 只发布空本地 `reconcile.jsonl` 与校验和，不生成 `transactions.csv`/`import.json`，也不得重放/覆盖既有导出；严格模式遇任何暂缓仍阻断，若既无交易也无待核才为 `nothing_to_import`。
- **严格模式**：任何事件被暂缓即抛 `Problem(code, 6, ref=event_id, field="items")`；`code` 优先取该根因事件最小的主因，纯回读冻结用 `readback_frozen`，纯闭包用 `dependency_closure`。硬错误始终优先并抛退出码 5（历史篡改 4、配置 2/6）。
- **部分模式**：选中所有不属于任何暂缓组件的事件；暂缓组件整体保留并报告。硬错误仍阻断整批；所有事件（含未选中）仍进行结构、覆盖、链接、核对绑定、金额证明及可行表示全局校验。
- 跨事件结算/基金内部语义（详见 [`docs/settlement.md`](settlement.md)）：事件可选键 `settlement`（`allocations`）与 `fund_internal`（`item_id/from/to`）由规划结构解析并原样保留，但不传给 movement/ledger/history。规划在全部交易构建与逐事件校验后调用 `settlement.validate_settlements(events_view, records_by_ref, ledger=ledger) -> {event_id: {"causes": [...], "codes": [...]}}`，并合并其待核主因/细节码后参与强候选耦合与闭包；硬矛盾由其抛 `Problem(..., 5)`，裸 `links.kind="settles"` 或未证明的基金内部项由其返回待核，不得静默通过。视图含每项 `outputs:[{part,transaction}]` 映射；每个 `existing` 项的视图 `existing_proof` 由规划内部 `ledger.check_batch` 的规范 matched proof 原样深拷贝传入（含 `check_id,result,group_id,journals`，journals/sides 已按规范排序；未绑定/证明待核时为 `null`），并附规划选定的 `existing_journal_id`；调用同时传入已校验的 `/2` 账本对象（用于账户角色/类型/币种核对）。证明与账本只来自规划内部校验，决定输入不得自行携带或覆盖 `existing_proof`/ledger。
- 可导出性：规划将全部已构建交易（含未选中可构建项）交 `firefly.render(..., ledger.project_ledger_v1(ledger))` 校验；账户映射不足归 `account_unmapped`，受支持表达式不足归 `unsupported_expression`，其余为硬错误。`transactions` 可直接作为 `firefly.render(transactions, ledger.project_ledger_v1(ledger))` 的输入，也可由 CLI 写入 `transactions.jsonl`。

## 8. 错误分层

|类别|退出码|例子|
|---|---:|---|
|配置/目录|2|账本 schema 不符、版本/时区/目录非法|
|证据/历史篡改|4|批次证据或历史链被改动|
|硬错误|5|结构非法、覆盖/重复归属、悬空/环引用、核对绑定/结果矛盾、金额/方向/日期冲突、守恒失败、强候选外的未声明非法、外部标识/历史活跃冲突|
|待核/阻断|6|三主因待核事件、缺核对、金额/证明不足、`links_complete` 缺失、`readback_frozen`、纯闭包阻断；严格模式下任一暂缓事件|

诊断只含固定码、事件/短引用与字段名，不回显原始证据或异常文本。
