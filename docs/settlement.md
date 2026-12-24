# `/2` 信用消费还款结算与基金内部证明（0.2 系列）

0.2.1 的 `equivalent_set` 及 `reconciliation_only` 不参与本页的信用清偿或 `fund_internal` 双腿证明。基金收益按资产整体对账并不等于发生了账户间划转，也不允许借此省略申赎或转入转出的另一侧。[决定契约](decisions-v2.md)说明新资金项的使用条件。

本文说明 `/2` 新增的两个跨事件/证明补充约定：[`settlement.py`](../src/table2firefly/settlement.py) 在规划完成逐事件金额证明、账本核对与 Firefly 可表示性校验后运行，结果并入事件的普通待核原因与依赖闭包。`/1`、既有 `/2` 字段和决定格式不被重解释；本文只补充可选字段及其客观约束。

## 1. 信用资产账户口径

信用账户使用账本中已存在的资产账户 ID，不把负债伪造成资产目录中的新类型。消费仍是一笔支出，还款本金仍是一笔转账：

| 角色 | 资金项与交易 | 要求 |
|---|---|---|
| 消费支出 | `new`（或 `net`）项输出单笔 `withdrawal`，或已入账 `existing` 的匹配 `withdrawal` journal | `source`/转出侧是该信用资产账户，`destination`/转入侧是费用账户/新费用对方 |
| 还款本金 | `new`（或 `net`）项输出单笔 `transfer`，或已入账 `existing` 的匹配 `transfer` journal | `source`/转出侧是实际出资的资产账户，`destination`/转入侧是与消费信用资产相同的信用资产账户 |

还款不得建模成第二笔 `withdrawal`/支出。两个账户、币种和金额必须由已有 `movement`/`ledger`/`firefly.render` 与本文共同验证；缺失账户映射或不可表示组合仍归原有待核分类。

### 1.1 结构化清偿分配

仅写 `links: [{"kind": "settles", "target": "<event>"}]` 不再足够，也不会被当成全额清偿。还款事件可带：

```json
{
  "decision_id": "e_pay",
  "members": ["r_pay"],
  "items": [{"item_id": "i_pay", "kind": "new", "refs": ["r_pay"], "primary": "r_pay", "anchor": "r_pay", "transaction": {"type": "transfer", "source": {"id": "101"}, "destination": {"id": "103"}, "amount_from": "r_pay.amount", "date_from": "r_pay.occurred_at", "description": "还款本金"}}],
  "links": [{"kind": "settles", "target": "e_buy1"}, {"kind": "settles", "target": "e_buy2"}],
  "links_complete": true,
  "reason": "信用资产账户消费与还款本金分配",
  "settlement": {
    "allocations": [
      {"item_id": "i_pay", "target": "e_buy1", "target_item": "i_buy1", "amount_from": "r_buy1.amount"},
      {"item_id": "i_pay", "target": "e_buy2", "target_item": "i_buy2", "amount_from": "r_buy2.amount"}
    ]
  }
}
```

规则：

- `settlement` 精确键为 `{"allocations": [...]}`，非空；每项精确键为 `{item_id, target, target_item, amount_from}`。`item_id` 必须是本事件中的还款项，`target` 是另一事件，`target_item` 是该事件中的消费项；`target` 不得等于本事件。
- `amount_from` 是 `<ref>.<amount_field>`，只允许 `actual_amount, amount, foreign_amount`。该证据引用必须属于 `item_id` 或 `target_item` 的 `refs`，且同一个 `<ref>` 全批只能被一个分配引用。分配给两边的 `amount_from` 必须与两边交易的 `currency_code` 一致；金额为正的精确 `Decimal`，不得与同一记录同币种其他金额字段冲突。
- 每条 `settles` 边必须被至少一个分配在相同两个事件之间支撑；有分配但无 `settles` 边为硬错误 `settlement_link_missing`。无分配的 `settles` 边使源事件待核 `settlement_allocation_unproven`（`fact_unconfirmed`），并沿关联合并到目标事件；严格模式阻断，部分模式整体暂缓该组件。
- 一个还款项可分配到多个消费事件/项（一对多），多个还款事件/项也可分配到一个消费项（多对一）。
- 同一 `(还款事件, 还款项, 消费事件, 消费项)` 分配对不得重复；重复引用金额证据也不得重复计入。单笔分配金额不得超过任一侧交易金额，分配合计也不得超过消费金额或还款本金；超额是硬错误 `settlement_overallocated`。
- 还款本金必须被全部分配，否则待核 `settlement_principal_unallocated`（`fact_unconfirmed`）。消费金额可以大于已分配合计，其差额只是未清偿余额，不会被自动当成费用或“已全部清偿”；要证明全额清偿，分配合计必须精确达到消费金额。
- 费用与本金分离：本金只进入上述 `transfer` 的分配；任何费用必须是独立资金项/记录，不能靠还款本金的未分配余额、文字描述或总额差隐式承担。若还款记录混有未分离费用，分配后仍会留下未分配本金并保持待核。
- 在真实规划中，所有事件仍先经过逐项 `movement` 守恒、`ledger` 核对和 `firefly.render` 账户/币种/角色校验；`settlement` 只补充跨事件份额语义。只有通过验证的选中交易才进入最终 CSV/JSON 导出。

### 1.2 已匹配现有信用消费/还款

已入账的信用消费或还款可作为分配任一侧，但只采信规划从 `ledger.check_batch` 取得的 canonical `matched` 证明，不能由决定文档自行提供证明：

- 还款事件 `settlement.allocations` 的 `item_id`/`target_item` 可指向 `existing` 项；其 `existing_proof` 必须是规范 `matched` 结果且 `group_id` 与 `existing_group_id` 一致、`check_id` 与项绑定一致。`existing_journal_id` 必须唯一确定证明 `journals` 中一个 journal（单候选可唯一采用；多候选未指定为待核 `settlement_existing_ambiguous`，无证明为 `settlement_existing_proof_unproven`）。
- 仅接受完整逐侧的普通 journal：日期与精度有效、至少各有一侧 `out`/`in`、方向/账户/金额/币种字段齐全且同币种精确平衡（跨币种须按已有显式外币报价连接）；不得使用未展开或缺侧记录。消费 journal `type` 必须为 `withdrawal`（转出资产账户、转入费用账户，信用转出侧唯一）；还款 journal `type` 必须为 `transfer`（两侧均为资产账户且互不重叠，信用转入侧唯一）。多信用侧/多转入侧无法唯一确定时保持 `settlement_existing_ambiguous` 待核；多费用转入侧消费或多资产转出还款在逐侧平衡与角色完整时允许。
- 每个 journal side 的账户必须在传入的已校验 `/2` ledger 中存在；资产侧账户类型必须为 `asset`、账户币种与 side 币种一致且币种在目录中。未映射账户为 `account_unmapped` 待核；非资产/不支持账户角色或币种不符为硬错误，不能伪造负债账户为资产。
- `existing` 绝不重新签发或改写：它没有输出交易，历史和 `external_id` 不分配；只有新记还款或新记消费交易进入导出与 `firefly.render`。分配去重、金额引用归属、同账户同币种、不可超额、还款本金全部分配和消费余额规则与 `new` 完全相同。

### 1.3 待核与硬错误

- 硬错误（退出码 5）：结构非法、目标/项不存在、角色不是消费 `withdrawal`/还款 `transfer`、同账户/同币种不符、金额证据不属于对应项、金额冲突或非正、重复分配、超额、缺少 `settles` 边、existing 证明/账本角色或币种矛盾、错向/不对等的基金腿等。
- 待核（`fact_unconfirmed` 等）：裸 `settles` 缺分配、分配给未决/无输出项、还款本金未分配、existing 缺 canonical `matched` 证明/多 journal 歧义/信用侧歧义（`settlement_existing_proof_unproven`、`settlement_existing_ambiguous`）或账户缺少映射/ID（`account_unmapped`）。这些不会静默导出。

## 2. 同一资产范围基金内部非零活动

为避免把非零的基金/理财内部活动仅凭单条 `neutral` 关键词“吞掉”或重复记账，非零内部划转必须有显式的配对来源记录证明。事件可带：

```json
{
  "decision_id": "e_fund",
  "members": ["r_out", "r_in"],
  "items": [{
    "item_id": "i_fund",
    "kind": "new",
    "refs": ["r_out", "r_in"],
    "primary": "r_out",
    "anchor": "r_out",
    "transaction": {"type": "transfer", "source": {"id": "101"}, "destination": {"id": "102"}, "amount_from": "r_out.amount", "date_from": "r_out.occurred_at", "description": "基金内部划转"},
    "basis": {"field": "kind_raw", "equals": "转出", "semantic": "fund_internal"}
  }],
  "fund_internal": {
    "item_id": "i_fund",
    "from": {"ref": "r_out", "amount_from": "r_out.amount"},
    "to": {"ref": "r_in", "amount_from": "r_in.amount"}
  },
  "links": [],
  "links_complete": true,
  "reason": "两条独立来源记录证明同一资产范围内基金内部非零划转"
}
```

规则：

- `fund_internal` 精确键为 `{item_id, from, to}`；`from`/`to` 精确键为 `{ref, amount_from}`，且 `amount_from` 的引用必须就是对应 `ref` 的金额字段。
- `item_id` 必须指向同一事件中的 `new`/`net` 转账项；其 `transaction.type` 必须为 `transfer`，`amount_from` 必须引用 `from` 腿。该资金项必须恰好输出一笔 `transfer`，金额/币种与两条腿一致；Firefly 校验其两端都是不同资产账户。不得伪造非资产账户或把负债写成资产。
- `from` 与 `to` 必须是该资金项 `refs` 内两条不同的真实来源记录，且各自可解析出正金额；方向必须分别为明确的 `out` 和 `in`；金额、币种和同一上海日期必须精确相等；两条记录不得共享同一个非空 `record_id`。证据不足（缺字段、无法解析日期/方向零金额等）返回待核；不对等、方向错误或自相矛盾为硬错误 `fund_internal_leg_mismatch`/`fund_internal_scope_invalid`。
- 仅用 `basis.semantic == "fund_internal"` 驱动非零输出而没有上述配对证据时，该事件待核 `fund_internal_unproven`（`fact_unconfirmed`）。单条非零 `neutral`、名称/关键词、状态词或手填字段都不再足以把金额变成内部转账或排除交易。
- 没有独立事实时保持待核；已入账可使用既有 `existing` 核对，重复证据使用保守重复/核销路径，不能增加绕过开关。零输出项仍按既有 `no_movement`/`net`/`write_off` 规则证明。

## 3. 接口与模块边界

- `settlement.validate_settlements(events, records_by_ref, *, ledger=None) -> dict[event_id, {"causes": [...], "codes": [...]}]` 是纯函数：输入为规划归一化事件视图（附带各 `item` 的 `outputs: [{"part", "transaction"}]`、existing 的 canonical `existing_proof`、可选 `settlement`/`fund_internal` 及原始证据行），`ledger` 为已校验 `/2` 快照用于现有分录的账户/币种角色核验；不读写文件、不联网。
- 返回值只包含新增待核项，规划合并进事件 `causes/codes` 后再做强候选耦合、依赖闭包、历史回读与严格/部分选择；硬错误直接抛出退出码 5 的 `Problem`。
- 模块不改变 `movement.resolve_event` 或 `ledger` 的既有独立契约；规划负责把扩展字段保留给 `settlement.py` 而不传给 `movement`/`ledger`/`history`。所有测试使用合成数据，见仓库中的 `tests/test_settlement.py`。
