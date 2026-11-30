# 380 · R4 生命周期证明：站点表与 gc_ladder 的第一条交叉

> 状态: **最小纵切已落地（L1 一档）**（2026-11-29）
> 上游: `docs/356` §6.2（R4 的规则形状）· `docs/363` §4/§7.3（站点账本与缺口）·
> `docs/370` §6.6/§6.7（V3/V4 的边界）· `docs/210` §2（L1/L2 的定义）
> 一句话: **站点表（schema 3）里每个 `proven` 站点可以引用规则 `R4`；
> 它背靠的分配块必须真的在 `gc_ladder` 的 L1 上、访问没有跨过那条插入的 `free`；
> 两张账对不上，公证人直接红。**

---

## 0. 缺口是什么

`docs/356` §6.2 的 R4 写着：`该站点对应的块在 gc_ladder 里是 L1/L2，且没有跨过 free`。
`docs/363` §7.3 与 `docs/370` §6.6/§6.7 把它标成"未落"：`gc_ladder` 是**聚合的四层计数**，
不是站点地图；而**没有地图，"站点 → 层" 这句话就没有可以交叉的账**。

本轮落的是**最小纵切**：

- 只覆盖 **L1（定活，编译期插 `free`）** 一档；L2（块纪元）留到下一纵切；
- 层的信息**不是普查器猜的**，是从 IR 里**读出来**的：L1 的 `free` 是编译器的决定，
  在 IR 里长成 `call void @__loment_free(...)`，普查器照抄；
- 公证人**不重算生命周期**，只核两件事：R4 站点的形状合法、站点表自己的
  分层计数与 Potato 的 `gc_ladder` 一致。

## 1. L1/L2 的定义从哪来

不新造定义，直接引用 `docs/210` §2：

| 层 | 定义 | 在 IR 里长什么样 |
|---|---|---|
| **L1 定活** | `let NAME: ptr = alloc(...)`、声明在函数体顶层、只作为安全被调的整个实参透过；编译器在**最后用处之后 / 函数末尾**插 `free`（`docs/210` §2.5） | 用户函数内的 `call void @__loment_free(ptr %x)`，`%x` 经槽位链回到同一函数里的一次 `__loment_alloc` |
| **L2 纪元** | 循环体里每处 `alloc` 都不出体，体末尾把分配器前沿退回去（`docs/210` §2.3） | 循环体入口 `load @__loment_off`、体末尾 `store` 回前沿（本轮**不读**） |

**门控**：只有 IR 里 `__loment_alloc` 的紧前一条指令是 `@__loment_maybe_collect`
（自动档的"分配前回收"钩子，`docs/210` §2.4）时，那个分配点才进入 L1 判定。
`gc_manual`（默认档）一行都不动，它的产物里没有这个钩子；用户手写 `free` 在
`gc_auto` / `gc_auto_alpha` 下被 E464 拒收 —— 于是"用户函数里 free 一个本函数分配的块"
在 alpha 档里**只可能是编译器插的 L1 free**。

**诚实边界**：`gc_manual + lgc` 的组合本轮没有专门判（那一档没有逐分配点的
`maybe_collect` 钩子，按上面的门控自然落空；如果将来它的 IR 形状变了，
交叉对账会先把不匹配摆到台面上，见 §5）。

## 2. 产物形状（站点表 schema 3）

`tools/lms_sites.py` 派生。schema 2 → **3**：`proven` 站点可以带 `rule: "R4"` 与 `gc` 块；
表尾多一格 `gc_sites`。

```json
{
  "schema": 3,
  "source": { "sha256": "…", "bytes": 27882 },
  "sites": [
    { "fn": "_start", "blk": "entry", "idx": 17, "op": "store", "ty": "i8",
      "grade": "proven", "rule": "R4",
      "gc": { "tier": "L1", "free": false,
              "alloc_at": { "fn": "_start", "blk": "entry", "idx": 11 } } }
  ],
  "counts": { "sites": 2, "proven": 2, "checked": 0, "unsafe": 0 },
  "gc_sites": { "l1": 1 },
  "seal": "…"
}
```

| 字段 | 含义 | 谁写 | 谁核 |
|---|---|---|---|
| `gc.tier` | 站点背靠的分配块的层，今天只产出 `L1`（`L2` 是契约允许值，本轮普查器不产出） | 普查器（从 IR 读） | 公证人：形状 |
| `gc.free` | 这条访问**没有**跨过该块被 `free` 的位置（`false` = 没跨过） | 普查器（IR 上的文本序） | 公证人：R4 必须 `false` |
| `gc.alloc_at` | 背靠的 `alloc` 调用点坐标（`fn:blk#idx`） | 普查器 | 公证人：同坐标不许有两种 `tier`；不许多报 |
| `gc_sites.l1` | 普查器数到的 L1 **分配点**个数 | 普查器 | 公证人：必须等于 `gc_ladder.l1` |

`rule: "R4"` 是**组合**：界那一半沿用 R1 的形状（常量 GEP 偏移 + 可解的常量尺寸，
尺寸经槽位链从 IR 里读），活那一半就是 `gc` 块。只有两半都成立才标 `proven`；
界证得出来但活证不出来的堆站点**一个都不标**（落回 `checked` / `unsafe`）。

## 3. "没有跨过 free" 怎么在产物里可核

普查器在每个用户函数里维护槽位链（`store ptr %d, ptr %slot` / `load ptr, ptr %slot`），
把每条 `call void @__loment_free(ptr %x)` 绑回它释放的那次 `alloc`。站点的位置
（块在函数内的文本序 + 块内指令序号）与 free 的位置比较：

- 站点在 free **之前**（更早的块，或同块更小的序号）⇒ `gc.free = false`，可标 R4；
- 站点在 free **之后** ⇒ 跨过了 ⇒ **不标 R4**，站点如实落回 `unsafe` / `checked`。

"之后"的判据用**文本序**（普查器本来就是文本级工具，R1–R3 同口径），
不是支配树 —— 这是本轮明写的简化：编译器插的 L1 free 挂在函数末尾，
正常站点全部在其之前；跨 free 的形状只出现在手改/恶意的 IR 里，
文本序足够把那条路拦成红。

公证人**不重算**这一条（零工具链 import，它没有 IR）：它只核 `rule: "R4" ⇒
tier ∈ {L1, L2} ∧ free == false`，并靠 §4 的交叉对账把普查器钉在编译器数出来的
那层上。

## 4. LNotary 的验证规则（`verify_gc_cross`）

在 `verify_fault_coverage` 旁边加一条同形状的对账（`derive_lawspace` 与
`verify_lawspace` 都接，与 fault 账同一纪律）：

| 检查 | 错误码 |
|---|---|
| `gc_sites` 是对象、`gc_ladder` 是对象，`gc_sites.l1` 必须**等于** `gc_ladder.l1`（普查器少认/多认一层都会红） | `LNT-GC` |
| R4 站点必须有 `gc.tier ∈ {L1, L2}`、`gc.free == false`、合法的 `alloc_at` | `LNT-SITES` |
| 同一 `alloc_at` 的所有 R4 站点必须同 `tier`（改一条站点的层就地红，不等对账） | `LNT-SITES` |
| R4 站点点名的不同 `alloc_at` 数不得**超过** `gc_sites.l1`（不许凭空多报分配点） | `LNT-SITES` |

`verify_sites` 自身还照旧核封印：**改任何字节都是 `LNT-SEAL`**。上面的
"改一条就红"针对的是**重算过封印的假表**（说谎的普查器）—— 那是两张账
对不上的那一格。

## 5. 判据（`tools/lnotary_test.py`，新增 4 条）

| # | 判据 | 证伪方式 |
|---|---|---|
| **AL** | 正例：`gc_auto_alpha` 下 L1 形状（槽位尺寸 + `store8`/`load8` 常量偏移）⇒ 站点 `proven` + `rule: "R4"` + `gc {L1, free:false}`；`verify_sites` 与 `verify_gc_cross` 都收 | 普查器不产出 R4 ⇒ 红 |
| **AM** | 反例·改层：把其中一条 R4 站点的 `gc.tier` 从 `L1` 改成 `L2`（同 `alloc_at` 的其余不动）⇒ `LNT-SITES` | 改了还绿 ⇒ 判据是空的 |
| **AN** | 反例·跨 free：手写 IR，把 `__loment_free` 放在访问站点**之前**⇒ 普查器**不**给该站点 `rule: "R4"`（`gc.free` 或没有规则） | 标了 R4 ⇒ 红 |
| **AO** | 反例·两账对不上：把 Potato 的 `gc_ladder.l1` 改掉（和不变）⇒ `verify_gc_cross` 报 `LNT-GC` | 不改不红 ⇒ 交叉是装饰 |

登记：`lnotary_test 38 → 42`（`.github/gate-floors.txt` 同步）。

## 6. 我不主张

1. **不主张 R4 覆盖 L2。** 契约的 `tier` 允许 L2（`docs/356` §6.2 的原文），
   但普查器今天不产出 L2，`gc_sites` 也只有 `l1` 一格 —— L2 是下一纵切。
2. **不主张公证人能挡住重算封印的假表。** 与 R1–R3 同一条边界（`docs/370` §7.9）：
   一个说谎的普查器可以把站点级字段一起说谎。交叉对账兜住的是**两张账漂移**
   这一格，不是普查器本身的诚实。
3. **不主张"没跨过 free"用的是支配序。** 用文本序（§3），那是普查器的口径；
   要支配序就得把 IR 结构带进公证人，违反零 import 的硬约束。
4. **不主张默认档有任何变化。** `gc_manual` 产物没有 `maybe_collect` 钩子，
   普查器不产出任何 `gc` 字段；编译器一个字节没动。
5. **不主张原生孪生实现了 R4。** `loment/tools/lomlnotary.lomt` 的边界照旧是
   `docs/370` §6.8 写的那三条（封印重算 / 派生链 / R4 不做）；它这一版只跟着把
   `schema` 的门从 2 抬到 3。所以 AK 的对拍面是**两边的公共子集**：R4 与
   `gc_sites` 的判决只有 Python 侧有，靠 `lnotary_test` 里那几条篡改必红的用例
   自证（不是靠孪生对拍）。`schema` 那条边界两侧都有，因此补了 `schema-old`
   一格 —— 把 `.lomt` 的 `ju32(...) != 3` 退回 `!= 2` 时它会红。

## 7. 与其它文档的关系

* `docs/356` §6.2 —— R4 的规则原文。本页是它的产物形状与第一档落地。
* `docs/363` §4/§7.3 —— 站点账本与"缺一份 GC 层 → IR 站点的映射"。本页补上 L1 那一份。
* `docs/370` §6.6/§6.7 —— V3/V4 的边界与"不能在公证人里猜生命周期"。本页照办。
* `docs/210` §2 —— L1/L2 的定义。本页引用，不重述。
