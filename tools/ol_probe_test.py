#!/usr/bin/env python3
"""ol_probe_test.py — 猜想 OL（单账二分，`docs/386`）三档杀手 K1/K2/K3、
第一阶段 `block_ladder`（§3.4）与 `¬H` 不可持有模式判据。

判据：
  1. `test_k1_same_ledgers_different_reach` — K1：在 H（允许句柄入体）下构造一对产物，
     `sites` 账（去掉 source 哈希）与 `gc_ladder` 逐字节相同，但运行时可达性与安全结果相反（实证 OL2）
  2. `test_block_ladder_separates_wiring` — `docs/386` §3.4 同名验收判据：旧两账逐字节相同，
     `block_ladder` 在 `free_site`/`rung` 上把两者分开
  3. `test_block_ladder_marks_multi_free_honestly` — 条件多处释放标记 `free_site: "multi"`，不假装单点
  4. `test_block_ladder_l1_and_l2_compiled` — 真实 `gc_auto_alpha` 的 L1 与 L2 块纪元产出合法 `block_ladder`
  5. `test_block_ladder_tamper_rejected_by_lnotary` — LNotary 拒收篡改的 `block_ladder`（含 schema 2 注入与计数不一致）
  6. `test_k2_interprocedural_return_holding` — K2：`¬H` 跨函数返回值持有，证实需要跨过程槽活跃性
  7. `test_k3_corpus_holding_census` — K3：扫描 `loment/{examples,selfhost,lib,tools}` 全部 `.lomt` 的真实持指针结构体比例
  8. `test_not_h_forbids_handle_stored_in_heap_body` — `lvm_hw(no_holding=True)` 将句柄写入堆体/结构体字段直接报 `F04`
  9. `test_not_h_allows_lexical_slot_handles` — `lvm_hw(no_holding=True)` 允许词法槽持有句柄并正常读写释放
  10. `test_not_h_strict_mode_rejects_any_ptr_store` — `no_holding="strict"`（纯 SSA `¬H`）连帧槽 `store ptr` 也拒收

用法: python tools/ol_probe_test.py
"""
from __future__ import annotations

import json
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "loment"))
import lms_sites  # noqa: E402
import loment_suite  # noqa: E402
import lomentc  # noqa: E402
import lvm_hw  # noqa: E402
from lnotary import sites as NS  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
TESTS: list = []


def test(fn):
    TESTS.append(fn)
    return fn


def _compile(src: str) -> tuple[str, dict]:
    with tempfile.TemporaryDirectory(prefix="ol-probe-") as td:
        f = Path(td) / "m.lomt"
        f.write_text(src, encoding="utf-8", newline="\n")
        mod = lomentc.load(f)
        deps = lomentc.resolve_deps(mod, ROOT, f.parent, entry=f)
        errs = lomentc.check(mod, deps=deps)
        assert not errs, errs[:3]
        ir = lomentc.emit_llvm(mod, ROOT, deps)
        pot = json.loads(lomentc.emit_potato(mod, ROOT))
        return ir, pot


def _ledger_shape(table: dict) -> dict:
    """剥去 source 哈希与 seal，只留旧版站点账本体（站点列表 + 计数 + gc_sites）。"""
    out = {
        "schema": table["schema"],
        "sites": table["sites"],
        "counts": table["counts"],
    }
    if "gc_sites" in table:
        out["gc_sites"] = table["gc_sites"]
    return out


# K1 夹具对：两份 IR 有**逐条完全相同**的访存站点坐标/操作/类型/等级、完全相同的分配点与释放点，
# 唯一差别是把哪一个句柄（%a 还是 %b）写进了堆容器 %box 的叶中（InBody / H）。
# %a 随后被释放，再经 %box 读出并访存：
#   * IR_P：把存活的 %b 写进 %box ⇒ 读回访存安全（rc = 42）
#   * IR_Q：把已释放的 %a 写进 %box ⇒ 读回访存悬垂（rc = 102, F02）
K1_IR_TEMPLATE = """; loment-memory: dismemory
define i64 @main() {
entry:
  %a = call ptr @__loment_alloc(i32 8)
  %b = call ptr @__loment_alloc(i32 8)
  %box = call ptr @__loment_alloc(i32 8)
  store i8 42, ptr %a
  store i8 42, ptr %b
  store ptr {HELD_PTR}, ptr %box
  call void @__loment_free(ptr %a)
  %p = load ptr, ptr %box
  %v = load i8, ptr %p
  %r = zext i8 %v to i64
  ret i64 %r
}
"""

# §3.4 block_ladder 接线对：相同的两处 alloc 与一处 free、完全相同的 sites 与 gc_ladder 四数，
# 差别在于 free 接在第一块还是第二块。
WIRING_IR_TEMPLATE = """; loment-memory: dismemory
define void @__loment_maybe_collect(i32 %n) {
entry:
  ret void
}
define i64 @main() {
entry:
  %pa = alloca ptr
  %pb = alloca ptr
  call void @__loment_maybe_collect(i32 8)
  %a = call ptr @__loment_alloc(i32 8)
  store ptr %a, ptr %pa
  call void @__loment_maybe_collect(i32 8)
  %b = call ptr @__loment_alloc(i32 8)
  store ptr %b, ptr %pb
  %t1 = load ptr, ptr {FREE_SLOT}
  call void @__loment_free(ptr %t1)
  ret i64 0
}
"""

MULTI_FREE_IR = """; loment-memory: dismemory
define i64 @main(i1 %cond) {
entry:
  %pa = alloca ptr
  %a = call ptr @__loment_alloc(i32 8)
  store ptr %a, ptr %pa
  br i1 %cond, label %then, label %else
then:
  %p1 = load ptr, ptr %pa
  call void @__loment_free(ptr %p1)
  ret i64 1
else:
  %p2 = load ptr, ptr %pa
  call void @__loment_free(ptr %p2)
  ret i64 2
}
"""


@test
def test_k1_same_ledgers_different_reach():
    """K1: H 成立（句柄可入体）时，旧站点账逐字节相同但可达性与悬垂真值相反（实证 OL2）。"""
    ir_safe = K1_IR_TEMPLATE.replace("{HELD_PTR}", "%b")
    ir_uaf = K1_IR_TEMPLATE.replace("{HELD_PTR}", "%a")

    tab_safe = lms_sites.census(ir_safe)
    tab_uaf = lms_sites.census(ir_uaf)
    assert lms_sites.canonical_bytes(_ledger_shape(tab_safe)) == \
        lms_sites.canonical_bytes(_ledger_shape(tab_uaf)), \
        "K1 夹具对的旧站点账应逐字节相同"

    # 运行时在 H（允许入体）下：一个合法返回 42，一个悬垂 F02 (102)
    rc_safe = lvm_hw.run_ir(ir_safe, no_holding=False)
    rc_uaf = lvm_hw.run_ir(ir_uaf, no_holding=False)
    assert rc_safe == 42 and rc_uaf == 102, (rc_safe, rc_uaf)

    # 关掉 H（no_holding=True）：两者把句柄写入堆体 %box 均当场被 F04 拒收！
    assert lvm_hw.run_ir(ir_safe, no_holding=True) == 104
    assert lvm_hw.run_ir(ir_uaf, no_holding=True) == 104
    print("      K1 成立：旧账逐字节同却一安全(42)一悬垂(102)；关掉 H 后两者均在入体处 F04(104)")


@test
def test_block_ladder_separates_wiring():
    """docs/386 §3.4 同名验收判据：旧两账同，block_ladder 在 free_site/rung 上分开接线。"""
    ir_a = WIRING_IR_TEMPLATE.replace("{FREE_SLOT}", "%pa")
    ir_b = WIRING_IR_TEMPLATE.replace("{FREE_SLOT}", "%pb")

    ta = lms_sites.census(ir_a, include_block_ladder=True)
    tb = lms_sites.census(ir_b, include_block_ladder=True)

    # 旧两账（sites + counts + gc_sites）逐字节相同
    assert lms_sites.canonical_bytes(_ledger_shape(ta)) == \
        lms_sites.canonical_bytes(_ledger_shape(tb))

    # block_ladder 把接线彻底分开
    assert ta["block_ladder"] != tb["block_ladder"]
    assert [(r["rung"], r["free_site"]) for r in ta["block_ladder"]] == [
        ("L1", "main:entry#9"), ("L3", None)
    ], ta["block_ladder"]
    assert [(r["rung"], r["free_site"]) for r in tb["block_ladder"]] == [
        ("L3", None), ("L1", "main:entry#9")
    ], tb["block_ladder"]
    assert NS.verify_sites(ta, ir_a.encode("utf-8")) == []
    assert NS.verify_sites(tb, ir_b.encode("utf-8")) == []
    print("      旧账逐字节同；block_ladder 精确区分 [L1,L3] vs [L3,L1] 并通过 LNotary")


@test
def test_block_ladder_marks_multi_free_honestly():
    """多释放点（条件分支双 free）不假装单点，明确标记 free_site='multi'。"""
    tab = lms_sites.census(MULTI_FREE_IR, include_block_ladder=True)
    bl = tab["block_ladder"]
    assert len(bl) == 1 and bl[0]["rung"] == "L1" and bl[0]["free_site"] == "multi", bl
    assert NS.verify_sites(tab, MULTI_FREE_IR.encode("utf-8")) == []
    print(f"      多释放点如实标记: {bl[0]}")


@test
def test_block_ladder_l1_and_l2_compiled():
    """真实编译器产出的 gc_auto_alpha（L1 定活 + L2 块纪元）生成合法 block_ladder 并过公证。"""
    src_l2 = """module ol_l2_epoch
choose gc_auto_alpha
choose runtime
choose lvm_dismemory_true

fn main() -> u64 {
    let i: u32 = 0;
    let sum: u32 = 0;
    let sz: u32 = 8;
    while i < 4 {
        let p: ptr = alloc(sz);
        store8(p, 0, i as u8);
        sum = sum + load8(p, 0);
        i = i + 1;
    }
    return sum as u64;
}
"""
    ir, pot = _compile(src_l2)
    tab = lms_sites.census(ir, include_block_ladder=True)
    assert pot["gc_ladder"]["l2"] == 1, pot["gc_ladder"]
    bl = tab["block_ladder"]
    assert any(r["rung"] == "L2" and r["free_site"] is None for r in bl), bl
    assert NS.verify_sites(tab, ir.encode("utf-8")) == []
    assert NS.verify_gc_cross(tab, pot) == []
    print(f"      真编译器 L2 块纪元 block_ladder={bl}，通过 LNotary 与 gc_ladder 交叉")


@test
def test_block_ladder_tamper_rejected_by_lnotary():
    """篡改 block_ladder（非法 rung / L2 非空 free_site / 计数矛盾 / schema 2 注入）必被公证拒。"""
    ir_a = WIRING_IR_TEMPLATE.replace("{FREE_SLOT}", "%pa")
    base = lms_sites.census(ir_a, include_block_ladder=True)

    def reseal(d: dict) -> dict:
        body = {k: v for k, v in d.items() if k != "seal"}
        d["seal"] = NS.sha256_hex(NS.canonical_bytes(body))
        return d

    # 1) 把 L1 的 free_site 抹成 None
    t1 = json.loads(json.dumps(base))
    t1["block_ladder"][0]["free_site"] = None
    assert NS.verify_sites(reseal(t1)), "L1 缺 free_site 居然通过"

    # 2) 把 L2 塞非空 free_site 且违背 gc_sites.l2
    t2 = json.loads(json.dumps(base))
    t2["block_ladder"][1]["rung"] = "L2"
    t2["block_ladder"][1]["free_site"] = "main:entry#9"
    assert NS.verify_sites(reseal(t2)), "L2 带 free_site 居然通过"

    # 3) schema 2 表强塞 block_ladder ⇒ LNT-SCHEMA
    t3 = json.loads(json.dumps(base))
    t3["schema"] = 2
    t3.pop("gc_sites", None)
    errs3 = NS.verify_sites(reseal(t3))
    assert any(e.code == "LNT-SCHEMA" for e in errs3), errs3

    # 4) 重复 alloc_site
    t4 = json.loads(json.dumps(base))
    t4["block_ladder"].append(dict(t4["block_ladder"][0]))
    assert NS.verify_sites(reseal(t4)), "重复 alloc_site 居然通过"
    print("      4 类 block_ladder 篡改均被 LNotary 拒收")


@test
def test_k2_interprocedural_return_holding():
    """K2: 句柄经返回值从 callee 传回 caller 的词法槽 —— ¬H 放行，证实需跨过程槽活跃性。"""
    ir = """; loment-memory: dismemory
define ptr @make_buf() {
entry:
  %h = call ptr @__loment_alloc(i32 4)
  store i8 77, ptr %h
  ret ptr %h
}
define i64 @main() {
entry:
  %slot = alloca ptr
  %p = call ptr @make_buf()
  store ptr %p, ptr %slot
  %q = load ptr, ptr %slot
  %v = load i8, ptr %q
  call void @__loment_free(ptr %q)
  %r = zext i8 %v to i64
  ret i64 %r
}
"""
    rc = lvm_hw.run_ir(ir, no_holding=True)
    assert rc == 77, f"K2 跨函数词法槽返回持有在 ¬H 下应跑通得 77，得 {rc}"
    print("      K2 实测：¬H 放行跨函数返回句柄至词法槽（rc=77），证实单账需跨过程槽活跃性")


@test
def test_k3_corpus_holding_census():
    """K3: 全仓语料结构体持指针字段实测普查（examples / selfhost / lib / tools）。"""
    struct_re = re.compile(r"\bstruct\s+([A-Za-z_]\w*)\s*\{([^}]*)\}", re.S)
    field_re = re.compile(r"([A-Za-z_]\w*)\s*:\s*([^,;\n]+)")

    def is_ptr_or_ref(ty: str) -> bool:
        t = ty.strip()
        return t == "ptr" or t.startswith("&") or "ptr" in re.findall(r"[A-Za-z_]\w*", t)

    def is_str_or_slice(ty: str) -> bool:
        t = ty.strip()
        return t == "str" or t.startswith("[")

    stats = {}
    for area in ("examples", "selfhost", "lib", "tools"):
        d = ROOT / "loment" / area
        files = sorted(d.glob("*.lomt"))
        n_structs = 0
        ptr_structs: list[str] = []
        view_structs: list[str] = []
        for f in files:
            txt = f.read_text(encoding="utf-8", errors="replace")
            for m in struct_re.finditer(txt):
                n_structs += 1
                sname, body = m.group(1), m.group(2)
                has_ptr = has_view = False
                for fm in field_re.finditer(body):
                    ft = fm.group(2)
                    if is_ptr_or_ref(ft):
                        has_ptr = True
                    elif is_str_or_slice(ft):
                        has_view = True
                if has_ptr:
                    ptr_structs.append(f"{f.name}::{sname}")
                if has_view:
                    view_structs.append(f"{f.name}::{sname}")
        stats[area] = (len(files), n_structs, ptr_structs, view_structs)

    # 核心事实：examples 与 lib 零持指针结构体；selfhost 除借用语料 ir_borrow.lomt 外核心编译器零持指针结构体
    assert len(stats["examples"][2]) == 0, stats["examples"]
    assert len(stats["lib"][2]) == 0, stats["lib"]
    core_selfhost_holding = [x for x in stats["selfhost"][2] if not x.startswith("ir_borrow.lomt")]
    assert len(core_selfhost_holding) == 0, core_selfhost_holding
    tot_files = sum(v[0] for v in stats.values())
    tot_structs = sum(v[1] for v in stats.values())
    tot_ptr = sum(len(v[2]) for v in stats.values())
    print(f"      K3 全仓普查: {tot_files} 文件 / {tot_structs} 结构体中仅 {tot_ptr} 个含 ptr/&T 字段 "
          f"(examples=0, lib=0, selfhost核心=0, 仅 ir_borrow::Holder 与 lomcapasserts::CapAssert)")


@test
def test_not_h_forbids_handle_stored_in_heap_body():
    """¬H 在结构体字段与堆体上均拦住句柄入体（F04）。"""
    ir_struct = """; loment-memory: dismemory
define i64 @main() {
entry:
  %s = alloca { i64, ptr }
  %h = call ptr @__loment_alloc(i32 4)
  %fp = getelementptr { i64, ptr }, ptr %s, i32 0, i32 1
  store ptr %h, ptr %fp
  ret i64 0
}
"""
    assert lvm_hw.run_ir(ir_struct, no_holding=False) == 0
    assert lvm_hw.run_ir(ir_struct, no_holding=True) == 104
    print("      结构体字段 store ptr：H 下通过(0)，¬H 下当场 F04(104)")


@test
def test_not_h_allows_lexical_slot_handles():
    """¬H 允许普通词法槽持有句柄并读写释放（典型非持有 Loment 代码）。"""
    src = """module ol_lexical_ok
choose runtime
choose lvm_dismemory_true

fn main() -> u64 {
    let p: ptr = alloc(8);
    store8(p, 0, 19);
    store8(p, 1, 23);
    let s: u32 = load8(p, 0) + load8(p, 1);
    free(p);
    return s as u64;
}
"""
    ir, _ = _compile(src)
    rc = lvm_hw.run_ir(ir, no_holding=True)
    assert rc == 42, f"词法槽读写在 ¬H 下应返回 42，得 {rc}"
    print("      真实编译的词法槽分配/读写/释放程序在 ¬H 下正常返回 42")


@test
def test_not_h_strict_mode_rejects_any_ptr_store():
    """no_holding='strict'（纯 SSA ¬H）连栈帧词法 ptr 槽也禁止写入句柄（F04）。"""
    ir_ssa = """; loment-memory: dismemory
define i64 @main() {
entry:
  %h = call ptr @__loment_alloc(i32 4)
  store i8 13, ptr %h
  %v = load i8, ptr %h
  call void @__loment_free(ptr %h)
  %r = zext i8 %v to i64
  ret i64 %r
}
"""
    ir_slot = """; loment-memory: dismemory
define i64 @main() {
entry:
  %slot = alloca ptr
  %h = call ptr @__loment_alloc(i32 4)
  store ptr %h, ptr %slot
  ret i64 0
}
"""
    assert lvm_hw.run_ir(ir_ssa, no_holding="strict") == 13
    assert lvm_hw.run_ir(ir_slot, no_holding="strict") == 104
    print("      strict ¬H: 纯 SSA 句柄通过(13)，任何 store ptr 入槽一律 F04(104)")


def main() -> int:
    return loment_suite.run(TESTS, "ol_probe_test")


if __name__ == "__main__":
    sys.exit(main())
