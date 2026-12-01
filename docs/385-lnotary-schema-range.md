# 385 · 站点表 schema 的接受范围（`LNT-SCHEMA`）

> 状态: **已落地**（2026-11-30；`LNT-SCHEMA` + G1–G4 + SR1–SR6）
> 上游: `docs/363` §4（站点账本）· `docs/370` §1/§6.6/§6.7（V2/V3/V4）·
> `docs/380`（schema 3 与 R4 第一档）· `docs/381`（信任商团）
> 基准: `origin/main` `2a4f0768`
> 一句话: **站点表接受 `schema ∈ {2,3}`；`schema 1` 显式拒；谁带了不属于自己那一代的
> 字段就红。今天三个实现对这件事给了三种答案。**

---

## 0. 缺口：三个实现，三种范围

| 实现 | 今天认什么 | 落点 |
|---|---|---|
| Python 公证人（`origin/main`） | `schema == 2` 硬等值 | `loment/lnotary/sites.py:18,46` |
| Python 公证人（PR #2153） | `schema == 3` 硬等值 | 同文件，`SCHEMA = 3` |
| 原生公证人（`loment/tools/lomlnotary.lomt`） | 同 PR 翻成 `!= 3` | 第 789 行附近 |
| 信任内核（`tools/trust_kernel.py`） | `schema ∈ {1,2}`；PR 里 `{1,2,3}` | `_check_sites` |

实测（`origin/main`，2026-11-30）：

```
>>> verify_sites({"schema": 3, ...})
[('LNT-SITES', '站点表 schema 必须是 2，得到 3')]
```

后果不是"少收一张表"，而是**同一张表在公证人与商团那里判决相反**：
商团接受、公证人拒绝（今天），或者反过来（#2153 合入后商团仍收 1，公证人只收 3）。

**这条缺口最值钱的读法不是"范围写窄了"，而是：所谓"三处对账"里，有一处从来没被对过。**
今天的三处是 Python 公证人、原生公证人、信任内核。判据只对过前两处 ——
`lnotary_test::test_native_verifier_matches_python`（AK）拿同一批 JSON 比接受/拒绝；
信任内核只在**自己的** `trust_kernel_test` 里被验，它的格式范围从来没和公证人放过同一张表。
所以"三方一致"这件事在判据层是零覆盖，而 `docs/381` 的 T1 要求
"接受只依赖 `(a, D, φ)` 与 `R`" —— 两个内核连**格式范围**都不一致时，那条定理在实现层是空的。
（`tools/trust_kernel.py` 的 R3 明确不 import LNotary，这是对的；但"不共享代码"不等于
"不用对账"，反而是对账的理由。）

---

## 1. 决定：`{2, 3}`，并解释为什么拒 1

```rust
// 展示用 rust 围栏，理由见 AGENTS.md
SITE_SCHEMA_MIN = 2
SITE_SCHEMA_MAX = 3
```

* **`schema 1` 拒，不是懒得兼容**：schema 1 的 `checked` 站点只有 `fault`、没有 `edge`
  （`docs/363` §4 的原始形状）。没有 `edge` 就读不出坏块"真的做了什么"，V3 的
  `verify_fault_coverage` 只能猜 `F01` —— 那正是 `docs/370` §6.7 记下的那张假账。
  收下它就是"拒，而不是退化"的反面。拒绝理由必须写进 `LNT-SCHEMA` 的消息里，
  不能只说"版本不对"。
* **`schema 2` 继续收**：它是 V3 第一半的形状（`edge` + `fault` 二选一），今天仍在
  `lms_sites` 的历史产物与第三方表里。`#2153` 把产出方翻到 3，不等于要把 2 判死。
* **`schema 3` 收**：`docs/380` 的形状，多 `gc {tier, free, alloc_at}` 与 `gc_sites`。

已知代价，明写：`lms_sites` 只产出 3，所以 schema 2 的正例在仓里**没有现成夹具**，
判据要自己搭一张（见 §3 的 SR1）。这不是坏事 —— 夹具手搭，正例才不受产出方牵连。

---

## 2. 字段闸门：格式版本是"这一代允许出现什么"的断言

| 闸门 | 规则 | 错误码 |
|---|---|---|
| G1 | `schema ∉ {2,3}` | `LNT-SCHEMA` |
| G2 | `schema == 2` 时，任何站点带 `gc`、或 `rule == "R4"`、或表尾有 `gc_sites` | `LNT-SCHEMA` |
| G3 | `schema == 3` 且存在 `rule == "R4"` 站点，但表尾没有 `gc_sites` | `LNT-SCHEMA` |
| G4 | `schema == 3` 且 `gc_sites` 的键不 ⊆ `{l1, l2}`（沿用 #2153 的 `LNT-SITES`） | `LNT-SITES` |

为什么 G2 是一条**新规则**而不是现有检查的边角：今天（含 #2153）一张
`schema: 2` 的表带 `gc` 块、标 `R4`，两个公证人都会**放行** —— 它们的检查只看站点自身形状，
不看"这个字段属于哪一代格式"。一张自称 schema 2 却用 schema 3 字段的表，
是**对它自己格式的谎**；收下它，就等于承认版本号可以随便写。

`LNT-SCHEMA` 与现有码的分工：

* `LNT-SITES`：字段值不合法（`op` / `grade` / `rule` / `edge` / `counts`）。
* `LNT-SCHEMA`：字段**不属于这一代格式**，或格式本身不在接受范围。
* `LNT-GC`：两张账对不上（`gc_sites` vs `gc_ladder`），值各自合法。

---

## 3. 判据（先红后绿，六条）

| # | 判据 | 今天红在哪 | 篡改后必须红 |
|---|---|---|---|
| **SR1** | schema 2 真表（V2 形状）被接受 | `#2153` 上红：硬 `== 3` 拒它 | 把表翻成 schema 1 ⇒ `LNT-SCHEMA` |
| **SR2** | schema 3 真表被接受 | 回归钉：`#2153` 之前红在硬 `== 2`；合入后它是绿的 —— 它是"别为了让 SR1 绿而把 3 判死"的那道保险 | 改 `schema: 4` ⇒ `LNT-SCHEMA` |
| **SR3** | schema 1 ⇒ `LNT-SCHEMA`，消息里点名缺 `edge` | 今天红在**方向相反**：`origin/main` 收 1? 不——今天已拒 1，但消息是"sites 必须是 2"；#2153 的消息是"sites 必须是 3"。判据钉的是**理由**，不是拒这个动作 | 把消息改回"schema 必须是 N"⇒ 判据红（字符串断言） |
| **SR4** | schema 2 + `gc` 块 ⇒ `LNT-SCHEMA` | 今天两个实现都**放行**（`#2153` 只拒"非 R4 带 gc"） | 去掉 G2 那道门 ⇒ 判据红 |
| **SR5** | schema 3 + R4 但没有 `gc_sites` ⇒ `LNT-SCHEMA` | 今天 `#2153` 放行（`verify_gc_cross` 见不到 `gc_sites` 就返回空） | 去掉 G3 ⇒ 判据红 |
| **SR6** | 原生公证人对同一批 5 张表（2 正 + 3 反）与 Python 判决逐条一致 | 今天红：原生只认 3，SR1 的正例两边就分叉 | 原生侧把范围改回 `!= 3` ⇒ 判据红 |

SR3 的"今天红在哪"一栏故意写细：**先红**不一定是"功能不存在"，也可以是
"理由不成立"或"两个实现方向相反"。判据要能分辨这三种，否则回退一步看不出来。

### 3.5 落地（2026-11-30）

`LNT-SCHEMA` 已进验证器：`loment/lnotary/sites.py`（G1–G4）、
`loment/tools/lomlnotary.lomt`（同一范围 + G2/G3 的最小镜像）、
`tools/trust_kernel.py`（`_check_sites` 同范围同闸门）、`tools/lnotary_test.py`（SR1–SR6）。
`lnotary_test` 地板 42 → 48。

两只 NotaryCTF 作弊编译器在本刀被拦住，写在判据里（含"原来为什么漏"的反证行）：

| 变体 | 它怎么作弊 | 以前为什么漏 |
|---|---|---|
| **generation liar**（SR4） | 自称 schema 2，却带 schema 3 的 `gc`/R4 字段 | 两个公证人都只看站点自身形状，不看字段属于哪一代 |
| **account dropper**（SR5） | schema 3 有 R4，删掉表尾 `gc_sites` | `verify_gc_cross` 见不到 `gc_sites` 直接返回 `[]`，交叉空跑 |

SR5 的判据里有一行**反证断言**：`verify_gc_cross` 对删掉 `gc_sites` 的表确实返回 `[]`
—— 那是旧行为的直接证据，不是回忆。

---

## 4. 落点（#2153 合入后的一刀）

| 文件 | 改什么 |
|---|---|
| `loment/lnotary/sites.py` | `SCHEMA` 常量换成 `SCHEMA_MIN/MAX`；G1–G3；`LNT-SCHEMA` 消息带"缺 `edge`/属于 schema 3"的具体理由 |
| `loment/tools/lomlnotary.lomt` | `!= 3` → 范围 + G2/G3 的最小镜像（原生侧不做文案，与 `docs/370` §6.8 同一纪律） |
| `tools/trust_kernel.py` | `_check_sites` 收 `{2,3}` 并加同一组闸门；它的 `L0Safe:` 消息独立，不与公证人共享字符串 |
| `tools/lnotary_test.py` | SR1–SR6；`gate-floors.txt` 的 `lnotary_test` 计数同提交改 |
| `.github/gate-floors.txt` | `lnotary_test 38`（或 #2153 合入后的 42）→ 新数 |

**不碰**：`lom/*.lom`（契约面）、`tools/lomentc.py`、种子、`gc_ladder` 的语义。
这一刀只动"公证人接受什么格式"，不动产物怎么编出来。

---

## 5. 我不主张

1. **不主张 schema 2 的表能被完整交叉核对。** 它没有 `gc_sites`，R4 本来就不该出现；
   `verify_gc_cross` 对它是空跑。这是格式差异，不是缺口。
2. **不主张 G2/G3 能挡住说谎的产出方。** 一个把 schema 写成 2 的产出方仍可诚实产出
   schema 2 形状；闸门挡的是"版本号与字段面不一致"，不是产出方的意图。
3. **不主张三个实现共用一套判据就够。** SR6 只比接受/拒绝；文案与错误码条数留在
   Python 侧（`docs/370` §6.8 的孪生纪律）。
4. **不主张 schema 1 永远不该被收。** 如果将来有人为 schema 1 补一份"没有 edge 时按
   `fault` 推定"的**可核**证据，这一条可以重开；今天没有，所以拒。

---

## 6. 下一刀：NotaryCTF（本地规格，未入仓）

来源是本地规格 `D:\Dev\Loment-IDEA\ideas\2026-11-29-portfolio.md` 第 3 条，
**`ideas/` 在仓里是 untracked，所以本文只把它记成"本地规格，未入仓"，不当仓内文件引用**。

它要的最小实验：3–5 个最小作弊编译器（改 potato 字段 / 删站点 / 改 ladder 求和）各产一份
产物，**验证器必须 5/5 拒绝**；任何一个"假账产物"被接受就是证伪。
失败模式也写明了：作弊器必须**改产物、不改判据**，否则测的是测试自己的松紧。

我按这条把三个变体先定下来（与本文的闸门一一对位）：

| 变体 | 它作弊的地方 | 谁必须抓 | 对应判据 |
|---|---|---|---|
| **漏写站点** | 站点表少一条真站点，`counts` 却自洽 | 公证人（表与 `source.bytes`/封印的绑定）+ 普查器 | SR2 |
| **账上撒谎** | Potato 字段与旁挂/站点表对不上（`gc_ladder` 求和不变但分层挪位） | `LNT-GC` 交叉 | SR5 |
| **删检查** | `checked` 站点失去 `edge`，或 `lms_guard` 关掉但表仍声称 checked | `LNT-FAULT` | `docs/370` AH–AJ |
| **错代字段**（本文新增） | schema 2 的表带 schema 3 的 `gc`/R4 | `LNT-SCHEMA` | SR4 |
| **错范围**（本文新增） | `schema: 4` 或 `schema: 1` 冒充"新/旧两代都收" | `LNT-SCHEMA` | SR3 |

纪律两条：① 作弊器**只改产物字节**，判据文件一个字不动（否则是自证）；② CI 里除了
每个变体一条"必须被拒"，还要一条**目录级**判据 ——"作弊编译器目录非空，且每个变体的产物
都被拒"，防止有人把变体静默删掉换取绿灯。

**2026-11-30 首刀**：收进两只 —— generation liar（SR4）与 account dropper（SR5），
两条判据里都带"原来为什么漏"的反证。

**2026-12-01 完整动物园已落地（`tools/notaryctf_test.py`，10 条判据）**：补齐全部 9 只作弊编译器变体
（`site_omitter` / `ladder_shifter` / `guard_stripper` / `edge_liar` / `generation_liar` /
`account_dropper` / `range_smuggler` / `gc_sites_underreporter`+G4 / `receipt_forger`）
及目录级门禁（非空且全改产物、全被捕获）。先红实跑直接抓出独立信任内核 `tools/trust_kernel.py`
的两处真实漏检（缺 `_check_gc_cross` 导致放过 `ladder_shifter`，缺 R4 计数上界与 G4 键集检查导致放过
`gc_sites_underreporter`），同次修复后 `notaryctf_test` 10/10 绿。
