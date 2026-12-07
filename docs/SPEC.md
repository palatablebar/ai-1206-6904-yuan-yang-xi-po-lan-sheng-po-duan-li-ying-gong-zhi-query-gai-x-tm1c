# 远洋系泊缆绳查询改写引擎 技术规格契约

## 1. 数据契约与偏移对齐
- **原始词法跨度 (`LexemeToken`)**：
  - `char_span`: `[start, end)`，指向清洗前原始查询字符串的精确 Unicode 码位区间。
  - `utf8_byte_span`: `[byte_start, byte_end)`，指向原始查询 UTF-8 编码字节序列的精确字节区间。
  - 零宽控制字符（`\u200b`、`\u200c`、`\u200d`、`\ufeff`、`\u2060`、`\u00ad`）在 NFKC 折叠与词法扫描前剥离，同时保留每字符到原始字符串的映射索引数组，保证 `raw_query[start:end]` 与原始子串逐字吻合。

## 2. 物理量纲与高精度换算公式
- **破断力统一基准（`Decimal` 四舍五入至 `0.001 kN`）**：
  - $1\text{ tf (公吨力)} = 9.80665\text{ kN}$
  - $1\text{ LT (英吨力)} = 9.96401641818\text{ kN}$
  - $1\text{ ST (短吨力)} = 8.896443230521\text{ kN}$
  - $1\text{ kgf} = 0.00980665\text{ kN}$
- **缆绳公称直径归一（`mm`）**：
  - 英寸（含分数如 `2-1/2"`）：$d_{\text{mm}} = d_{\text{in}} \times 25.4$
  - 航海周长（`circ`）：$d_{\text{mm}} = \frac{\text{circ}_{\text{in}} \times 25.4}{\pi}$

## 3. 改写树消环与受限束搜索规则
- **Tarjan 强连通分量缩点**：对所有同义边构建有向图，提取强连通分量（SCC），记录环路节点序列，并以最高强度等级或字典序最小节点作为 SCC 代表元建立无环 DAG。
- **束搜索长度归一化得分**：
  $$\text{Score}(p) = \frac{\sum_{e \in p} \log(\max(w_e, 10^{-9}))}{\left(\frac{5 + |p|}{6}\right)^\alpha}, \quad \alpha = 0.65$$
- **物理安全阻断条件**：
  - 若候选目标 MBL 低于请求 MBL 的 `1 - mbl_tolerance_ratio`，阻断并标记 `MBL_DOWNGRADE_FORBIDDEN`。
  - 若查询包含浪涌缓冲诉求（`surge` / `tail` / `PA6`）而候选材质断裂伸长率低于基准下限（`< 12%`），阻断并标记 `ELONGATION_DOWNGRADE_FORBIDDEN`。
  - 束搜索维护路径节点集合与 2-gram 边前缀以防止局部循环。

## 4. 低温护套脆断与半开证书窗
- **极地低温门槛**：当工作环境温度 `ambient_temp_c <= polar_threshold_c`（默认 `-20.0°C`）或航区属于极地航区（`ARCTIC`、`NORTHERN_SEA_ROUTE`、`ANTARCTIC`、`BALTIC_ICE`），护套必须满足 `polar_rated == true` 且 `min_operating_temp_c <= ambient_temp_c`。
- **船级社严格准入（`required_society`）**：船方指定船级社时，仅该社证书可作为准入依据；其余船级社证书对该护套不可见，禁止跨社顶替。指定社无对应证书时标记 `REQUIRED_SOCIETY_CERT_MISSING` 并剔除该护套；目录中完全无证书的护套标记 `CERT_MISSING`。无有效证书的护套在 `cryo_sheath_gate` 阶段先行剔除，排序模块仅对放行分支打分，杜绝先排序后拦截。
- **船级社证书严格半开区间 `[start, end)` UTC**：
  - 带 `Z` 或显式时区偏移的 ISO-8601 时间统一换算至 UTC 秒级时间点，判定条件为 `valid_from <= query_utc < valid_until`。
  - 若同一 `(sheath_code, society)` 存在两个有效期区间交叉（`max(s1, s2) < min(e1, e2)`），直接标记 `CERT_WINDOW_OVERLAP` 并拒绝模糊放行。
- **旧询单缺时区的包络判定（禁止猜测 UTC）**：
  - 无时区后缀的时间戳不得静默按 UTC 处理。系统按候选偏移集合（默认覆盖 `UTC-12:00` 至 `UTC+14:00` 整小时）枚举全部合理 UTC 解释，形成闭包络 `[plausible_utc_from, plausible_utc_until]` 并固化进 `TimeWindowResolution`。
  - **自动放行条件**：证书在整个包络上均满足半开窗且温度达标（包络两端都有效），方可采信并放行，回执记录实际采信的唯一证书。
  - **跨换证点挂起**：若包络两端对同一证书有效性不一致（部分解释落在旧证、部分落在新证/空窗），标记 `CERT_TZ_AMBIGUOUS_HOLD`，挂起该护套等待人工确认时区；既不整单退回（其余护套仍独立判定，可用护套不丢失），也不猜测任一侧而误用过期证书。
  - 显式时区输入的包络塌缩为单一时间点，行为与既有半开判定一致。
- **采信证书回执**：每条放行分支在 `accepted_certificates` 中附实际采信的证书（`cert_id/society/[start,end)/min_temp_c/accepted_at_utc`），阻断项在 `blocked_items` 中列明原因；回执经 SHA-256 摘要签名并随台账持久化。
- **规则换版隔离**：换版广播清空 `cryo_sheath_gate` 决策缓存并更换 `config_hash`，缓存键同时绑定 `config_hash`、原始时间戳与 `required_society`。新询单一律按当前版规则重算，不得沿用旧结论；历史回执为只读写快照，永久保留其原发证依据（原 `config_hash`、采信证书与时区证据），不被新版规则重算或改写。

## 5. 平移 LogSumExp、概率校准与 OOD 自由能拒识
- **平移稳定 Softmax 与 LogSumExp**：
  - 对数域输入先限幅于 `[-600, 600]` 内的有限区间，令 $m = \max_i z_i$，计算 $\text{LSE}(z) = m + \log \sum_i \exp(z_i - m)$，确保极端输入 `±500` 相对 `Decimal` 参考值绝对误差 `< 1e-6`。
- **Helmholtz 自由能 OOD 判定**：
  - $E(x; T) = -T \cdot \text{LogSumExp}(z / T)$。
  - 当 $E(x; T) > \text{ood\_energy\_threshold}$ 或海事领域词覆盖率低于阈值时，状态置为 `OOD_REJECTED`。

## 6. 词典版本控制与下游缓存失效
- SQLite `BEGIN IMMEDIATE` 事务内比对 `expected_version == active_version`，不匹配则返回 `STALE_VERSION_CONFLICT`（HTTP `409`）。
- 发布或回滚成功后生成新 `config_hash = SHA256(canonical_json(rules_payload) + edition_version)`，同步调用 `fiber_alias_tree`、`cryo_sheath_gate` 与 `hawser_receipt_log` 的缓存失效接口。

## 7. 退化原因码表
| 原因码 | 触发模块 | 含义 |
|---|---|---|
| `EMPTY_OR_CONTROL_ONLY` | `hawser_term_lexer` | 空输入或仅含零宽控制字符 |
| `UNRECOGNIZED_UNIT` | `breakload_unit_norm` | 无法解析的力或直径单位 |
| `MBL_DOWNGRADE_FORBIDDEN` | `fiber_alias_tree` | 候选材质最小破断力低于基准下限 |
| `ELONGATION_DOWNGRADE_FORBIDDEN` | `fiber_alias_tree` | 浪涌系泊场景禁用低延展纤维替代 |
| `CRYO_GLASS_TRANSITION` | `cryo_sheath_gate` | 护套工作温区高于环境低温 |
| `CERT_EXPIRED_AT_BOUNDARY` | `cryo_sheath_gate` | 证书时间落在 `[start, end)` 区间外 |
| `CERT_WINDOW_OVERLAP` | `cryo_sheath_gate` | 同船级社同护套存在重叠有效区间 |
| `REQUIRED_SOCIETY_CERT_MISSING` | `cryo_sheath_gate` | 船方指定船级社无对应证书，禁止别家顶替 |
| `CERT_MISSING` | `cryo_sheath_gate` | 护套在当前目录下无任何船级社证书 |
| `CERT_TZ_AMBIGUOUS_HOLD` | `cryo_sheath_gate` | 无时区询单的 UTC 解释包络跨过换证点，挂起人工确认 |
| `OOD_REJECTED` | `mooring_rank_cal` | 自由能或领域覆盖度超限触发拒识 |
| `STALE_VERSION_CONFLICT` | `rope_lexicon_hub` | 乐观锁版本号过期拒绝覆盖 |
| `DEGRADED_EMPTY_HITS` | `rope_recall_probe` | 评测查询无正例或无召回命中 |
