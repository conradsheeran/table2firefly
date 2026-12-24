# Firefly III 手工文件导入契约（0.2.1 `/2` 与 0.1.0 基线）

**截至 2026-12-21，核查层级：官方文档、发布标签、锁定依赖与源码、合成数据隔离导入和账本回读。** 逐项实测状态及未覆盖场景见[验收记录](verification.md)，以下规范并不表示每种组合都已放行。用户确认当日 Core 与 Importer 均使用最新版本，时区 `Asia/Shanghai`，因此以下固定版本为验收目标。未访问生产实例核验；后续升级不能沿用“最新”作为可复现版本号。本文不是可直接使用的账户配置。项目只交付 CSV 和 JSON，不提交交易。下文把上游行为、本项目主动收窄的规则与版本场景分开。

## 0.2.1 `/2` 表示的导入边界（本地合成投影已验证，外部导入未测）

`/2` 的字段、证明与历史契约见 [v2 决定契约](decisions-v2.md) 与 [结算与基金内部证明](settlement.md)。`/2` 已按固定官方导入器格式生成本地 CSV/JSON 文件，但**尚未**在空白隔离的官方 Data Importer/Core 中做外部导入与账本回读；以下约束不改变已固定的上游版本事实，只是 `/2` 必须遵守的边界。

1. 程序只生成本地文件，不连接或写入正式账本；导入仍由用户按官方流程手工完成。历史签发与回读是本地记录，不查询或修改 Firefly 账本。
2. **CSV 每行对应一个交易组且只含一个分录**。不得依赖 Firefly 原生 split、多行合并成一个交易组、跨行原子提交或“多行同标识构造拆分”。同一经济活动的多个资金项或多个输出（如提现主笔与手续费）必须分别落在符合该行约束的独立行，并在本地修订/核对关系中关联；不能表示时阻断。
   - 提现手续费：主交易与每笔费用是独立行，费用行固定为 `withdrawal`，目标、描述和分类由独立费用属性决定；`fee_destination` 有费用时必需（缺失为 `account_unmapped`），费用行不继承主描述/目标/分类/预算，预算为空、标签沿用主交易、备注为空，不能把费用藏进备注、从扣款与到账差额反推或合并成一行分录。
   - 信用还款分配：消费是信用资产账户的 `withdrawal` 行，还款本金是资产到信用资产账户的 `transfer` 行；`settlement.allocations` 的跨事件分配保存在本地契约中，不依赖导入器原生 split，也不能因此新增第二笔支出；已有 `existing` 信用项只凭 canonical `matched` 证明与明确 journal 参与本地分配，不重新导出或改写已有交易。
   - 基金内部双腿：经 `fund_internal` 配对的非零内部划转输出为标准的资产到资产 `transfer` 行；配对双腿证明保存在本地决定中，不要求或假设导入器有特殊字段。
   - 0.2.1 的 `equivalent_set` 每笔平台订单对应一个普通 `withdrawal` 行，使用各自的 `t2f2_` 标识；银行证据只作集合证明，不追加行或扩展 CSV 列。部分成功后只补发确证缺失的原标识。`reconciliation_only` 与 `asset_reviewed` 仅用于本地审核，不进入 CSV、`reconcile.jsonl` 或签发历史。没有改变官方导入配置或判重字段。
3. 导入不是整批原子提交，且每行只含一组一分录，因此必须预期部分成功并逐行核对：回读未知时冻结相关项，部分成功只为回读确证缺失（`absent`）的项创建新修订补充并保留原外部标识；已确证入账（`active`）项改为 `existing` 只读，不再重导。不得换外部标识绕过重复检测。导出≠入账。回读冻结与依赖关联传导是独立执行状态，不替代待核原因的三类分类（`fact_unconfirmed`、`account_unmapped`、`unsupported_expression`）。
4. 既有多币多侧交易的匹配只属于本地账本核对，不通过导入器更新已有交易。`/2` 的 `matched` 核对项按真实 journal 逐侧核验（转账两侧同属一个 journal）；裸单侧匹配摘要不足以证明多侧交易。
5. 本地合成测试覆盖 `/2` 的 CSV/JSON 投影、外部标识、手续费多行、净额/核销零输出、多币多侧核对、清偿分配、基金内部双腿、历史只读/冻结/部分成功补充等，但通过 `firefly.render` 只证明本地约束。`/2` 任何新增表示仍需在隔离环境用合成数据做官方导入与回读验证（配置接受、列位置与角色、**每行一组一分录**、外部标识唯一、逐侧回读、重复检测及部分成功）；完成前不得宣称“官方兼容已验证”。失败则禁用对应路径，不能退回原生 split、丢列或伪造对方。

本文其余章节是 2026-12-21 对固定 Core 6.7.23 与 Data Importer 2.3.12 的 **0.1.0 基线**与已核验上游行为记录；0.1 的隔离导入结果只证明所列 0.1 场景，不自动证明 `/2` 新表示。

## 0.1.0 基线与已核验契约（2026-12-21）

### 0.1 · 1. 基线和证据

- GitHub 发布接口当时标为最新稳定版的 [Data Importer v2.3.12](https://github.com/firefly-iii/data-importer/releases/tag/v2.3.12)（2026-12-11；[DI 固定提交](https://github.com/firefly-iii/data-importer/tree/9b9473f8218b1d6088fc3bfbe5ea75ae0db215fc)）与 [Firefly III v6.7.23](https://github.com/firefly-iii/firefly-iii/releases/tag/v6.7.23)（2026-12-21；[Core 固定提交](https://github.com/firefly-iii/firefly-iii/tree/0c0fd18ba9ebe6d32bff54971aa283d72324df7e)）。标签只用于说明，测试记录另存镜像摘要和实际版本。
- [官方文档快照](https://github.com/firefly-iii/docs/tree/4d63a9824d9ad446f354dd2ee4243f392e65ac2a/docs/docs)（2026-12-19）：[导入文件](https://docs.firefly-iii.org/how-to/data-importer/import/file/)、[字段角色](https://docs.firefly-iii.org/references/data-importer/roles/)、[JSON](https://docs.firefly-iii.org/references/data-importer/json/)、[映射](https://docs.firefly-iii.org/how-to/data-importer/import/map-data/)、[转账](https://docs.firefly-iii.org/how-to/data-importer/import/transfers/)、[重复检测](https://docs.firefly-iii.org/references/data-importer/duplicate-detection/)。本次文档检索代理网络超时，实际核对的是上述官方文档仓库原文，不是搜索摘要。
- 源码阅读路径：DI 的 [CSV 角色、字段名和任务顺序](https://github.com/firefly-iii/data-importer/blob/v2.3.12/config/csv.php#L71-L571) → [读行](https://github.com/firefly-iii/data-importer/blob/v2.3.12/app/Services/CSV/Conversion/Routine/CSVFileProcessor.php#L66-L185) → [处理列](https://github.com/firefly-iii/data-importer/blob/v2.3.12/app/Services/CSV/Conversion/Routine/LineProcessor.php#L106-L204) → [组装交易](https://github.com/firefly-iii/data-importer/blob/v2.3.12/app/Services/CSV/Conversion/Routine/ColumnValueConverter.php#L82-L184) → [提交](https://github.com/firefly-iii/data-importer/blob/v2.3.12/app/Services/Shared/Import/Routine/ApiSubmitter.php#L199-L467)。Core 对照 [StoreRequest](https://github.com/firefly-iii/firefly-iii/blob/v6.7.23/app/Api/V1/Requests/Models/Transaction/StoreRequest.php#L87-L171)、[TransactionJournalFactory](https://github.com/firefly-iii/firefly-iii/blob/v6.7.23/app/Factory/TransactionJournalFactory.php#L317-L383) 与 [JournalServiceTrait](https://github.com/firefly-iii/firefly-iii/blob/v6.7.23/app/Services/Internal/Support/JournalServiceTrait.php#L154-L183)。

### 0.1 · 2. 手工上传的是一对文件

**不要把增强 CSV 作为正式导入文件。** DI 以位置而非列名指定角色；`headers=true` 只是跳过一行，不核对列名。逐格 trim 后空串跳过；缺列未必报错，未配置的额外列默认 `_ignore`，但可能参与整行去重。不追加自定义证据列：即使忽略，导入器调试日志也可能显示原值。空描述或空对方可能被填入占位名。单个 CSV 数据行在该路径只生成一个交易组中的一个分录；不能靠多行同标识构造拆分。

**本项目首版配置 `di-2.3.12-v1`**：`transactions.csv` 使用 UTF-8 无 BOM、英文逗号、CRLF、首行固定 ASCII 列名、双引号包裹并将内部双引号写两次。每行 15 列，含可空末列时也必须写全。文本含反斜杠邻接引号、控制符、会触发清洗的字符等，未通过往返测试前不得导出。禁止通过 Excel 打开后另存。以下是唯一列清单，由同一清单生成表头、角色、列数和索引：

|0 基索引|CSV 列|JSON roles 值|含义与约束|
|---:|---|---|---|
|0|date|`date_transaction`|必填；本地交易时间|
|1|description|`description`|必填；非空单行，最多 1000 字符|
|2|amount|`amount`|必填；相对主资产账户的有符号金额|
|3|currency_code|`currency-code`|必填；主资产账户币种|
|4|asset_id|`account-id`|必填；真实资产账户 ID，非卡号|
|5|opposing_id|`opposing-id`|与 6 互斥且二选一；转账强制此列|
|6|opposing_name|`opposing-name`|仅允许明确批准的新收支对方，1–255 字符|
|7|foreign_amount|`amount_foreign`|与 8 同有同无；正的另一币金额|
|8|foreign_currency_code|`foreign-currency-code`|与主币不同|
|9|category_id|`category-id`|可空；一个已有分类|
|10|budget_id|`budget-id`|可空；仅支出，一个已有预算|
|11|tags|`tags-comma`|可空；整格 CSV 引用；单个标签不可含英文逗号|
|12|notes|`note`|可空；不自动拼入任何原始证据，最多 32768 字符|
|13|book_date|`date_book`|可空；明确的入账日期，同一日期格式；不承诺账本保留附加时间精度|
|14|external_id|`external-id`|必填；稳定、非空、批内唯一的 ASCII 标识，最多 255 字符|

其他可用角色包括：`_ignore`、`amount_debit`、`amount_credit`、`amount_negated`、借贷指示、主/对方名称和编号、IBAN/BIC、`currency-id/name/symbol`（三个角色）、`category-name`、`budget-name`、账单、`tags-space`、`internal_reference`、`external-url`、其他日期与 SEPA。角色存在不等于此处使用，也不等于 Core 会按预期保留。没有用来强制覆盖账户推导的通用 `type` 角色。未选择的原始字段留在本地，不能把要求入账但不支持的业务字段直接剪掉。

#### `import.json` 的生成契约（0.1 基线）

[官方 JSON 示例](https://github.com/firefly-iii/docs/blob/4d63a9824d9ad446f354dd2ee4243f392e65ac2a/docs/docs/references/data-importer/json.md#L11-L70) 仍显示 `flow: "csv"`。Web [上传控制器](https://github.com/firefly-iii/data-importer/blob/v2.3.12/app/Http/Controllers/Import/UploadController.php#L331-L354) 先调用 [VerifyJSON](https://github.com/firefly-iii/data-importer/blob/v2.3.12/app/Console/VerifyJSON.php#L39-L76) 再读配置。该版 [v3 schema](https://github.com/firefly-iii/data-importer/blob/v2.3.12/resources/schemas/v3.json#L105-L196) 不接受 `csv`，不能依靠后续兼容转换。按文件流 `file` 生成。测试应同时覆盖 schema、[反序列化和保存](https://github.com/firefly-iii/data-importer/blob/v2.3.12/app/Services/Shared/Configuration/Configuration.php#L352-L510)、表单再提交和实际落账。

|配置键|本项目值或来源|
|---|---|
|`version`, `flow`, `delimiter`, `headers`, `conversion`|整数 `3`、`"file"`、`"comma"`、`true`、`false`|
|`default_account`|从私有账本目录指定的已存在资产账户取整数；手工[表单约束](https://github.com/firefly-iii/data-importer/blob/v2.3.12/app/Http/Request/ConfigurationPostRequest.php#L242-L245) 1–100000；不猜 1，不用它掩盖逐行缺失|
|`rules`, `skip_form`, `add_import_tag`|全部 `false`，保持手工核对，不追加动态标签；关闭 `rules` 是请求，不保证覆盖实例强制策略|
|`roles`, `do_mapping`, `mapping`|依上表的 15 项字符串数组、等长布尔 `false` 数组、空对象 `{}`；不用旧映射|
|`duplicate_detection_method`, `ignore_duplicate_lines`, `ignore_duplicate_transactions`|`"cell"`、`false`、`false`；最后一个只控制 classic 路径，非关闭 cell|
|`unique_column_index`, `unique_column_type`|整数 `14`、`"external-id"`；只使用一列，不拼接标识|
|另显式给出 `date`, `webhooks`|`"Y-m-d H:i:s"`、`false`。两者不在 17 个必填键内，但不依赖默认设置|

配置不含 token、URL、个人规则、用户名或日期过滤。不直接复用从实例下载的配置，其中可能有秘密、旧映射或不相关字段。JSON schema 未全面验证角色名、列索引、数据类型之间的关系，必须由适配器再检。保留人工配置、角色和预览核对步骤，禁止在页面忽略警告后盲目继续。

### 0.1 · 3. 方向、金额、账户

[账户推导](https://github.com/firefly-iii/data-importer/blob/v2.3.12/app/Services/CSV/Conversion/Task/Accounts.php#L74-L237) 先按账户类型决定类型，再视正负交换两侧；见[类型判断](https://github.com/firefly-iii/data-importer/blob/v2.3.12/app/Services/CSV/Conversion/Support/DeterminesTransactionType.php#L34-L88) 和[组合表](https://github.com/firefly-iii/data-importer/blob/v2.3.12/config/transaction_types.php#L28-L99)。最终 [PositiveAmount](https://github.com/firefly-iii/data-importer/blob/v2.3.12/app/Services/CSV/Conversion/Task/PositiveAmount.php#L39-L54) 送出绝对值。不能将 CSV 的主账户机械地当作最终 source，也不能只看金额符号。

|拟导入交易（合成）|主账户 → 对方，CSV 金额|必须回读到的 Core 语义|
|---|---|---|
|支出 12.30 CNY|资产 A → 支出对方 E，`-12.30`|`withdrawal`，A → E，12.30 CNY|
|收入 12.30 CNY|资产 A → 收入对方 R，`12.30`|`deposit`，R → A，12.30 CNY|
|同币转账|资产 A → 资产 B，`-12.30`|`transfer`，A 减、B 增；只产生一个组|
|跨币转账（所列组合已在沙箱回读）|资产 A → 资产 C，`-72.00` CNY；另一侧 `10.00` USD|A 减 72.00 CNY，C 增 10.00 USD；正负两侧和外币均回查|

- 本地以真实 source、destination、正数金额表示业务意图。导出时只使用一个 `amount`，不用借贷指示列，防止[重复变号和字段优先级](https://github.com/firefly-iii/data-importer/blob/v2.3.12/app/Services/CSV/Conversion/Task/Amount.php#L43-L104)。转账统一从转出资产出发，避免正数转账交换币种。单币外币账户流水只写该币种；非本位币不等于双币。双币收支主金额必须对应资产账户实际收付，另一币种和金额必须成对、有依据。只用币种代码，不混用 ID 和代码，不计算推测汇率。Core 在跨币转账入侧会交换币种和金额，故仅看导入文件主金额无法验收。
- DI 会按 ID、IBAN、号码、名称查找，名称可能命中资产或负债而改变交易类型；映射可将原值换成 ID，空主账户可回退默认账户。本项目优先使用已有 ID，与离线账本目录核对类型、币种和所有权范围；不允许同一侧既送 ID 又送名称。`opposing_name` 仅在明确允许新增、目录未碰撞且该路径已实测时开放。目录过期、名称歧义、负债、现金等未验证组合均阻断。不能靠本地文件证明实时账户存在。
- Core 会清除非支出的预算，不能给收入或转账套预算；分类、预算均只传一个有效 ID。标签不含空项、重复、首尾空白或内嵌逗号，最多 255 项且各不超过 255 字符；用 `tags-comma` 保留单个标签内的空格。对于上游清洗、截断、大小写合并等会改变用户意图的情况，阻断或先让用户修订业务字段，原文不改。
- [日期转换](https://github.com/firefly-iii/data-importer/blob/v2.3.12/app/Services/CSV/Converter/Date.php#L55-L88) 捕获解析异常后可能回退到今天，1984 年前会改年；空格子可能在更早阶段被跳过。先严格校验实际日历、跨日和精度；导入器输出无时区，源时区、导入器 TZ、Core 与用户时区须核对。主日期拒绝 1984 年以前；`date_book` 另受 Core 的日期范围限制，保守限于 1984-01-01 至 2038-01-16。时间不足的处理见设计稿，不以系统今天补缺。
- [金额转换](https://github.com/firefly-iii/data-importer/blob/v2.3.12/app/Services/CSV/Converter/Amount.php#L85-L170) 会剥除末尾减号，三位小数有千分位/地区歧义；[DI 全局计算精度](https://github.com/firefly-iii/data-importer/blob/v2.3.12/bootstrap/app.php#L29) 为 12 位，不能当作全链路无损承诺。Core [主金额校验](https://github.com/firefly-iii/firefly-iii/blob/v6.7.23/app/Rules/IsValidPositiveAmount.php#L54-L98) 与[数值上界](https://github.com/firefly-iii/firefly-iii/blob/v6.7.23/app/Support/Validation/ValidatesAmountsTrait.php#L28-L62) 要求正数、非科学记数、严格小于 `10019092020`。本项目两侧都限于此范围；只输出无分组的点小数、负号仅在最前；初始只允许实测通过的 0/2 位货币格式，超过币种精度的非零尾数或未验证的小数位不得舍入、截断或放大。归一化层仍完整保存。

### 0.1 · 4. 防重复不等于经济去重

1. `ignore_duplicate_lines` 是同文件整行值哈希，发生在角色过滤前；关闭。程序对所有待导出外部标识做全批唯一校验，碰撞报告双方，不能留第一条。
2. `none` 不做交易级判重。`classic` 交由 Core 处理 `error_if_duplicate_hash`；[Core 哈希](https://github.com/firefly-iii/firefly-iii/blob/v6.7.23/app/Factory/TransactionJournalFactory.php#L499-L512) 基于提交内容，映射和描述变化可能改变它。DI [保存配置](https://github.com/firefly-iii/data-importer/blob/v2.3.12/app/Services/Shared/Configuration/Configuration.php#L1162-L1169) 时只有 classic 将 `ignore_duplicate_transactions` 置真。
3. 优先 `cell` + 单列 `external-id`。DI 可把单列迁入 `pseudo_identifier`，多列组合则截为 8 个十六进制字符；不要交给 DI 生成业务标识。空值可能跳过判重。非空先按 `external_id_is` 搜索，再做计数；[锁定依赖](https://github.com/firefly-iii/data-importer/blob/v2.3.12/composer.lock#L597-L603) 的[计数请求](https://github.com/JC5/api-support-classes/blob/6478974f71e1b3a0caad24d0559b3257dc4f01e1/src/Request/GetCountTransactionsRequest.php) 默认包含软删除，[Core 按用户的元数据计数](https://github.com/firefly-iii/firefly-iii/blob/v6.7.23/app/Repositories/Journal/JournalRepository.php#L65-L73)，不是按资产账户隔离。搜索 HTTP 异常会进入计数，计数 HTTP 异常可被当成已存在。因此删除后重导、`[a115]` 或没报错都不能单独证明已记账。
4. 导入不是整批原子提交。由「衡」以本地导出清单为准逐个核对 external_id、实际交易组/分录、方向、两侧金额和账户、日期、分类预算标签；区分已存在、被跳过、失败、同标识不同内容。中断时先对账，已落账部分改为 `existing`，只为剩余部分重新审定导出；不得换 ID 重试绕过检测。项目不连接正式账本，也不能保证恰好一次写入。

### 0.1 · 5. 开放条件

新增支持路径前须在空白隔离环境用合成数据逐项验证：手工 Web 接受配置及回显列位置、单列标识不变、三类方向、同币与双币两侧、预算真实保存、跨日/附加日期、特殊字符与标签、空可选列、二次导入和软删除重导。新对方名称、双币、附加日期精度各自独立验收，失败则禁用对应路径，返回退出码 6 和具体诊断（如 `dual_currency_unsupported`），不能改用假对方、备注代替金额或丢列。基线变化时重新核对 schema、角色和任务顺序、Core 验证与落账；不能只更新版本号。
