# 389 · R4 第二档：块纪元站点（L2）与 `gc_sites` 的第二条账

> 状态: **已落地**（2026-11-30）。代码 + 判据 + 本页同一提交。
> 上游: `docs/356` §6.2（R4 的规则原文）· `docs/210` §2.3（L2 = 编译器推断的块纪元）·
> `docs/380`（R4 第一档 L1，站点表 schema 3）· `docs/363` §4（站点账本）
> 基准: `origin/main` `b54a8d32`（`#2162` 之后）
> 一句话: **循环体内"分配、体内用、体内不外逃"的那批站点，编译器早就把前沿回退了，
> 但站点表以前只认 L1，把它们一律记成 `unsafe`。本页把块纪元认出来，标成
> `R4 / tier: L2`，并让 `gc_sites.l2` 与 `gc_ladder.l2` 对账。**

---

## 0. 缺口是什么

`docs/380` 把 R4 的第一档（L1 定活）落了：分配紧前有 `@__loment_maybe_collect`、
用户函数里被 `__loment_free` 释放、访问在 free 之前 ⇒ `proven` + `rule: R4`。

L2 是另一回事（`docs/210` §2.3）：**`while`/`for` 的体里分配、体内用、体内不外逃**，
编译器在体末尾把分配器前沿整段退回去。它**没有 `free`** —— 所以 L1 那三条判据一条也不中，
这批站点在站点表里落成 `unsafe`。

实测（本文的样例，`gc_auto_alpha`）：

```
gc_ladder: {"l0": 0, "l0_5": 0, "l1": 0, "l2": 1, "l3": 0, "total_sites": 1}
普查器（改动前）: gc_sites={"l1": 0}；循环体里那两条 i8 访存 grade=unsafe
```

编译器说"这一处走纪元"，站点表说"不知道它活多久" —— 两张账各说各的，而**站点表这一侧
才是公证人要读的那一份**。`docs/363` §7.3 那张"缺一份 GC 层 → IR 站点的映射"里，
L2 那一格一直是空的。

## 1. 块纪元在 IR 里长什么样

它的 IR 证据只有一对：**体首把 bump 前沿存进一个 SSA 值，体尾把同一个值写回**。

```rust
; gc_auto_alpha，循环体（L4_wbody）
L4_wbody:
  %t12 = load i32, ptr @__loment_off      ; 存前沿（sv）
  call void @__loment_maybe_collect(i32 %t13)
  %t14 = call ptr @__loment_alloc(i32 %t13)
  ...
  store i8 3, ptr %t16                    ; 体内访问
  ...
  store i32 %t12, ptr @__loment_off       ; 写回 = 把前沿退回体首
  br label %L3_wcond
```

反过来，`keep = p` 那一句（指针出体）会让编译器**整格取消**纪元，IR 里就**没有**这对
存/写回 —— 这正是判据 AT 拿来做反例的形状。

选这个形状而不是"读懂循环结构"，理由与 `docs/380` §3 同一条：**读编译器已经做出的决定**，
不重新推一遍。`lomentc._l2_ok` 判"能不能回退"，普查器读"回退了没有"。

## 2. 普查器怎么认（两条规则）

`tools/lms_sites.py` 的 `_heap_facts`：

1. **分配点的层**：落在某一对 `(存前沿, 写回)` 之间的 `__loment_alloc` ⇒ `tier: L2`。
   嵌套纪元天然包含内层，取**最先**命中的那一对（层只有一个）。
2. **访问站点的层**：只有落在**同一对之间的**访问才标 R4。出体就没人还它，
   不标（保守 —— 与 L1 的"跨过 free 不标"同一取向）。

两条都只加**确认**，不放松既有判据：`tier: L2` 的前提仍是"界那一半已经证过"
（R1/R2/R3 之一），与 L1 完全同形。

## 3. `gc_sites` 为什么改成 `{l1, l2}` 恒在

改动前它是一格 `{"l1": n}`。只加一格 `l2` 也能跑，但那样会留一个洞：
**普查器整档漏认 L2 时，表里根本不出现 `l2` 键，`verify_gc_cross` 只比出现的键，
于是这一档的错误在产物里是隐形的。**

所以两个键**恒定出现**（含 0），与 `gc_ladder` 的"键集固定、哪怕为 0"同一条纪律
（`docs/210` §3）。代价是每张 alpha 表的 `gc_sites` 形状变了；收益是
"少认/多认一整档"必然表现为两账不等，而不是什么都不说。

## 4. 公证人的第二条计数闸门

`loment/lnotary/sites.py` 原来只查 L1 的"点名数 ≤ 表尾计数"：

```rust
for tier in ("L1", "L2") {                 // 原来只有 L1
    claimed = R4 站点里点名该层的分配点数;
    if claimed > gc_sites[tier] { LNT-SITES }
}
```

`verify_gc_cross` 不用改 —— 它本来就按 `gc_sites` 里出现的键逐档比 `gc_ladder`。
所以 `l2` 一出现就自动进了两账对账（`LNT-GC`）。

## 5. schema 不升版（仍是 3）

**3 → 4 是不必要的**，因为 #2153 已经把位置留好了：`tier ∈ {L1, L2}` 与
`gc_sites` 的 `{l1, l2}` 键都在 schema 3 的接受范围里。本页只是让产出方真的产出那一格。

因此**没有迁移问题**：

* 旧产物（`gc_sites` 只有 `l1`，或干脆没有 `gc_sites`）**照收**；
* 新产物多一个 `l2` 键，旧公证人（`< 本提交`）会因为"不认识的键"拒它 ——
  **这是版本方向正确的拒**，不是迁移债：站点表是**随产物一起生成**的，不存在
  "旧产物需要新公证人收"的场景；
* 判据 `AS`（`test_l1_only_table_is_still_accepted`）把"旧形状照收"钉住。

与 `docs/385` 的关系：那一份定的是**接受范围**（`{2,3}`，拒 1，字段闸门 G1–G4），
是**跨代**的事；本页是**第 3 代内部多一档**。两者正交，互不改写 —— 他的 G2/G3 落地后，
本页结论不变（`L2` 字段只属于 schema 3，出现在 schema 2 的表里本来就该被 G2 拒）。

## 6. 判据（`tools/lnotary_test.py`，42 → 47）

| # | 判据 | 钉什么 | 篡改后必须红 |
|---|---|---|---|
| **AP** | `test_l2_epoch_sites_are_r4` | L2 站点 = `proven` + `rule: R4` + `gc.tier: L2`；`gc_sites == {l1:0, l2:1}`；两账相等 | — |
| **AQ** | `test_l2_claim_exceeding_gc_sites_is_rejected` | 站点仍标 L2、表尾 `gc_sites.l2` 抹成 0 | `LNT-SITES` |
| **AR** | `test_l2_ladder_cross_mismatch_is_rejected` | 只改产物 `gc_ladder.l2`（和不变） | `LNT-GC` |
| **AS** | `test_l1_only_table_is_still_accepted` | 抹掉 `gc_sites.l2` 重新封印 = 旧形状 | 照收（不红） |
| **AT** | `test_escaped_alloc_is_not_an_epoch` | `keep = p` 使纪元整格取消 | 不冒认 L2；`gc_ladder.l2 == 0` |

**这两条反例不是空转的**，实测两次退回：

```
# 1) 关掉普查器的纪元标记（info["tier"] = None）
FAIL test_l2_epoch_sites_are_r4: AssertionError: [] is not true
FAIL test_l2_ladder_cross_mismatch_is_rejected: AssertionError: 0 != 1
FAIL test_l2_claim_exceeding_gc_sites_is_rejected: ...（没有 R4 站点可篡改）
lnotary_test: 44/47 通过, 3 失败

# 2) 公证人的计数闸门退回只查 L1（for tier in ("L1",)）
FAIL test_l2_claim_exceeding_gc_sites_is_rejected: AssertionError: False is not true : []
lnotary_test: 46/47 通过, 1 失败
```

第一次抓"普查器不认"，第二次抓"公证人不查 L2 的计数" —— 两条闸门各有各的反例。

回归（同一次提交）：`loment_lms_test` 21/21、`lms_bridge_test` 5/5、
`trust_kernel_test` 40/40、`loment_tools_test` 66/66（地板随 47 更新）、
`loment_gc_surface_test` 4/4、`loment_publish --check` 自洽。

## 7. 我不主张

1. **不主张 L2 覆盖所有循环体内的分配。** 只认编译器**真的开了纪元**的那些：
   体内有 `free`、有 `str_concat`、或有一个分配出体，`lomentc._l2_ok` 会整格取消，
   IR 里没有那对存/写回，普查器也就不认（AT 就是这一格）。这是"用表达力换零成本"的
   明写边界（`docs/210` §2.3），不是缺口。
2. **不主张支配序。** `docs/380` §6.3 的边界不变：要支配序就得把 IR 结构带进公证人，
   违反零 import。本页的"在同一对之间"仍是**文本序**口径。
3. **不主张原生孪生实现 R4。** `loment/tools/lomlnotary.lomt` 的边界照旧是
   `docs/370` §6.8（封印重算 / 派生链 / R4 不做）。AK 的对拍面仍是两边的公共子集，
   R4 的判决只有 Python 侧有，靠本页这五条与 `docs/380` 那四条自证。
4. **不主张 `gc.free = false` 说的是"逐个释放"。** L2 是**前沿批量回退**；
   这个字段在 L1/L2 上只表示"访问没跨过释放点"，不表示释放的粒度。
5. **不主张跨函数或跨块作用域的纪元。** 语言还没有块作用域（`docs/210` §7），
   普查器只按 IR 里真实存在的那一对认。

## 8. 与其它文档的关系

* `docs/210` §2.3 —— L2 的定义与四条边界；本页是它的产物形状。
* `docs/356` §6.2 —— R4 的规则原文（"该站点对应的块在 `gc_ladder` 里是 `L1`/`L2`"）。
* `docs/380` —— R4 第一档（L1）与 schema 3；本页补上第二档，**不升版**。
* `docs/363` §4 / §7.3 —— 站点账本；本页补上"GC 层 → IR 站点"里 L2 那一格。
* `docs/370` §6.6/§6.7 —— V3/V4 边界与"不能在公证人里猜生命周期"。本页照办。
* `docs/385` —— 站点表的接受范围（`{2,3}`，字段闸门）；与本页正交。

## 9. 下游影响

* **`lom/*.lom`：一个字节没动。** 这不是契约变更。
* **产物形状**：`gc_sites` 从 `{l1}` 变成 `{l1, l2}`（仍在站点表 schema 3 内，
  仍是 `lms_sites` 单方产出）。读到 `gc_sites` 的下游（LNotary、`lnotary_test` 的夹具）
  已同提交更新；不读它的（`trust_kernel`、原生公证人）不受影响。
* **编译器**：一个字节没动 —— `gc_ladder` 早就数 L2 了，本页只是让普查器读同一件事。
