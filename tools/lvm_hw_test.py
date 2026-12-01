#!/usr/bin/env python3
"""lvm_hw_test.py — `hw_cap` 第二实现的完整闭环与常驻降级必红判据（`docs/360` §3.3，`docs/384` S2/S3）。

判据（每条先红）：

* **A** 最小字节码能跑：8 条事件、rc=0（与 `sw_cap` 同一份事件流见 `lvm_twin_test`）。
* **B** 空指针 ⇒ `F03`，站点与 `sw_cap` 同。
* **C** 句柄不是数：`add`/`sub` 接过句柄 ⇒ `F04`；`icmp` 比两个句柄 ⇒ `F05`。
* **D** 退休（代加一）后的句柄 ⇒ `F02`；序号不复用。
* **E** 这一档**不 import** 解释器：子进程挡住 `lvm`/`lomelf`/`lvm_receipt` 后照样跑完整形状。
* **F** 事件里没有地址代数：只有 `seq/site/op/ty/fault/trap/exit` 七个键，
  没有 slot / gen / 偏移 / 坐标。
* **G** GEP 类型化路径、聚合值、越界在派生时 `F01`、字节重解释 `F04`、能力格防洗白 `F04`。
* **H** 多函数调用与跨函数帧退休：返回局部 `alloca` 句柄，调用方访问 ⇒ 精确站点 `F02`。
* **I** 堆对象 `__loment_alloc`/`__loment_free` 悬垂 `F02`、`brk` 仅认堆根（非根 `F05`）、超限 `F06`。
* **J** 系统调用（`write` / `openat`+`read`+`close` / 确定性虚拟钟 `201`/`228`）、`command_main`、`llvm.trap`。
* **K** 深度 4 形状语料（7 份 `_SHAPES` + `user_hello` + `switch` + `dis_basic` + `dis_io`）
  与参考实现逐事件同答（rc + stdout + 规范事件流逐字节同）。
* **L** 真实前端 `ELF.CORPUS` 全集（含 `lumtui_demo` / `tour` / `all_loment` / `selfcheck` 等）
  与参考实现逐事件同答。
* **M** 常驻降级必红（`docs/384` §6 S3）：8 种降级机（吞 F01/F02/F03/F04/F05、偏站点、
  吞停机变 exit(0)、漏记一条指令事件）全被逐事件对拍抓红。
* **N** 共享无 `ptrtoint` 的 IR 在 `sw_cap` 与 `hw_cap` 上逐事件同答（含跨函数退休与空指针）。

用法: python tools/lvm_hw_test.py
"""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import loment_elf_test as ELF  # noqa: E402
import loment_suite  # noqa: E402
import lvm  # noqa: E402
import lvm_dismemory_test as DT  # noqa: E402
import lvm_hw  # noqa: E402
import lvm_receipt  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
HW = TOOLS / "lvm_hw.py"

PROBE = """define void @_start() {
entry:
  %p = alloca i64
  %q = add i64 1, 2
  store i64 %q, ptr %p
  %v = load i64, ptr %p
  %c = icmp eq i64 %v, 3
  br i1 %c, label %ok, label %bad
ok:
  ret void
bad:
  ret void
}
"""

NULL = """define void @_start() {
entry:
  %v = load i64, ptr null
  ret void
}
"""

RETIRE_ESCAPE_IR = """; loment-memory: dismemory
define ptr @mk() {
entry:
  %p = alloca [4 x i8]
  ret ptr %p
}
define void @_start() {
entry:
  %p = call ptr @mk()
  store i8 1, ptr %p
  ret void
}
"""

HEAP_UAF_SRC = """module hw_heap_uaf
choose lvm_dismemory_true
choose runtime
use bytes

struct Node { v: u32, next: ptr }

fn _start() {
    let q: ptr = alloc(8);
    store32(q, 0, 7);
    let n: Node = Node { v: 1, next: q };
    free(q);
    let x: u32 = load32(n.next, 0);
    syscall4(60, x as u64, 0, 0);
}
"""

BRK_OK_IR = """; loment-memory: dismemory
define void @_start() {
entry:
  %h = call i64 asm sideeffect "syscall", "={ax},{ax},{di},~{cx},~{r11},~{memory}"(i64 12, i64 0)
  %h2 = call i64 asm sideeffect "syscall", "={ax},{ax},{di},~{cx},~{r11},~{memory}"(i64 12, i64 %h)
  %eq = icmp eq ptr %h, %h2
  %rc = zext i1 %eq to i64
  %x = call i64 asm sideeffect "syscall", "={ax},{ax},{di},{si},{dx},~{cx},~{r11},~{memory}"(i64 60, i64 %rc, i64 0, i64 0)
  ret void
}
"""

BRK_BAD_IR = """; loment-memory: dismemory
define void @_start() {
entry:
  %p = alloca [4 x i8]
  %h = call i64 asm sideeffect "syscall", "={ax},{ax},{di},~{cx},~{r11},~{memory}"(i64 12, ptr %p)
  ret void
}
"""

PTRTOINT_IR = """; loment-memory: dismemory
@x = global [4 x i8] zeroinitializer
define void @_start() {
entry:
  %n = ptrtoint ptr @x to i64
  ret void
}
"""

HANDLE_ORDER_IR = """; loment-memory: dismemory
@x = global [4 x i8] zeroinitializer
@y = global [4 x i8] zeroinitializer
define void @_start() {
entry:
  %c = icmp ult i64 @x, @y
  ret void
}
"""


def _hw_run(ir: str, argv: list[str] | None = None, machine=None):
    j = lvm_receipt.Journal()
    out = io.BytesIO()
    rc = lvm_hw.run_ir(ir, out=out, argv=argv or ["prog"], journal=j, machine=machine)
    if not j.closed:
        j.exit(rc)
    return rc, out.getvalue(), j.events


def _ref_run(ir: str, substrate: str = "none", argv: list[str] | None = None):
    j = lvm_receipt.Journal()
    out = io.BytesIO()
    with contextlib.redirect_stderr(io.StringIO()):
        rc = lvm.run_ir(ir, out, None, argv or ["prog"], "t0",
                        substrate=substrate, journal=j)
    if not j.closed:
        j.exit(rc)
    return rc, out.getvalue(), j.events


def _twin_same(ir: str, ref_substrate: str = "none", machine=None) -> tuple[bool, str]:
    r_rc, r_out, r_ev = _ref_run(ir, substrate=ref_substrate)
    h_rc, h_out, h_ev = _hw_run(ir, machine=machine)
    if (r_rc, r_out) != (h_rc, h_out):
        return False, f"rc/out differ: ref=({r_rc},{r_out!r}) hw=({h_rc},{h_out!r})"
    if lvm_receipt.canonical(r_ev) != lvm_receipt.canonical(h_ev):
        return False, f"events differ: ref={len(r_ev)} hw={len(h_ev)}"
    return True, f"rc={r_rc} events={len(r_ev)}"


def _events(ir: str):
    rc, _out, ev = _hw_run(ir)
    return rc, ev


# ---------------------------------------------------------------- S2 基线判据（A–F）

def test_a_hw_cap_runs_the_minimal_bytecode() -> None:
    """判 A：最小字节码跑出 8 条事件、rc=0（不是空转：事件逐条在）。"""
    rc, ev = _events(PROBE)
    assert rc == 0, rc
    ops = [e.get("op") for e in ev if "op" in e]
    assert ops == ["alloca", "add", "store", "load", "icmp", "br", "ret"], ops
    assert ev[-1] == {"seq": 8, "exit": 0}, ev[-1]
    print(f"      {len(ev)} 条事件：{' '.join(ops)} + exit")


def test_b_null_is_f03() -> None:
    """判 B：空指针是 F03（在这一档里"0 不是句柄"），站点留在 load 那一条。"""
    rc, ev = _events(NULL)
    assert rc == 103, rc
    assert ev[0]["op"] == "load" and ev[0].get("ty") == "i64", ev[0]
    assert ev[-1].get("fault") == "F03", ev[-1]
    assert ev[-1]["site"] == ev[0]["site"], (ev[0], ev[-1])
    print("      null -> F03，站点与 load 同")


def test_c_handles_are_not_numbers() -> None:
    """判 C：句柄参与算术 ⇒ F04；两个句柄比较 ⇒ F05（没有地址序）。"""
    add_ir = """define void @_start() {
entry:
  %p = alloca i64
  %n = add i64 %p, 4
  ret void
}
"""
    rc, ev = _events(add_ir)
    assert rc == 104 and ev[-1].get("fault") == "F04", (rc, ev[-1])

    cmp_ir = """define void @_start() {
entry:
  %p = alloca i64
  %q = alloca i64
  %c = icmp eq i64 %p, %q
  ret void
}
"""
    rc2, ev2 = _events(cmp_ir)
    assert rc2 == 105 and ev2[-1].get("fault") == "F05", (rc2, ev2[-1])
    print("      add 句柄 -> F04；icmp 句柄 -> F05")


def test_d_a_retired_handle_is_f02() -> None:
    """判 D：退休（代加一）后旧句柄 ⇒ F02；新句柄不会指回同一颗体。"""
    m = lvm_hw.Machine()
    h = m.alloc(8)
    m.store("i64", h, 7)
    assert m.load("i64", h) == 7
    m.retire(h)
    try:
        m.load("i64", h)
    except lvm_hw.HwFault as e:
        assert e.kind == lvm_hw.F02, e.kind
    else:
        raise AssertionError("退休后的句柄还能读 —— 代没有生效")
    h2 = m.alloc(8)
    assert (h2.slot, h2.gen) != (h.slot, h.gen), "新句柄与旧句柄撞了"
    print("      退休 -> F02；新句柄与旧句柄不同")


def test_e_the_machine_imports_no_interpreter() -> None:
    """判 E：子进程挡住 `lvm`/`lomelf`/`lvm_receipt`/`lomentc` 后仍能跑完整形状。"""
    agg_ir = DT._ir(
        DT._SHAPE_BASE.format(name="agg_iso", body=DT._SHAPES["agg_param_ret"])
        .replace("choose runtime", "choose runtime\nchoose lvm_dismemory_true")
    )
    script = f'''
import sys
class Block:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in {{"lvm", "lomelf", "lomentc", "lvm_receipt",
                                   "lvm_t2", "lvm_t3", "lvm_seal", "loment"}}:
            raise ImportError("blocked: " + name)
        return None
sys.meta_path.insert(0, Block())
sys.path.insert(0, {str(TOOLS)!r})
import lvm_hw
class J:
    def __init__(self): self.n = 0
    def event(self, site, text): self.n += 1
    def fault(self, kind, site): self.n += 1
    def trap(self, site): self.n += 1
    def exit(self, code): self.n += 1
j1 = J()
rc1 = lvm_hw.run_ir({PROBE!r}, journal=j1)
j2 = J()
rc2 = lvm_hw.run_ir({agg_ir!r}, journal=j2)
print("OK" if rc1 == 0 and j1.n == 7 and rc2 == 34 and j2.n == 26
      else f"BAD rc1={{rc1}} n1={{j1.n}} rc2={{rc2}} n2={{j2.n}}")
'''
    r = subprocess.run([sys.executable, "-c", script], capture_output=True,
                       text=True)
    assert r.returncode == 0 and "OK" in r.stdout, (r.returncode, r.stdout,
                                                    r.stderr)
    print("      挡住工具链全部模块：最小字节码与聚合多函数均照常跑通")


def test_f_events_carry_no_addresses() -> None:
    """判 F：事件只有语义键 —— 没有 slot / gen / 偏移 / 坐标（含完整聚合与堆形状）。"""
    agg_ir = DT._ir(
        DT._SHAPE_BASE.format(name="ptr_no_addr", body=DT._SHAPES["ptr_field"])
        .replace("choose runtime", "choose runtime\nchoose lvm_dismemory_true")
    )
    heap_uaf_ir = DT._ir(HEAP_UAF_SRC)
    allowed = {"seq", "site", "op", "ty", "fault", "trap", "exit"}
    for ir in (PROBE, agg_ir, heap_uaf_ir):
        _rc, ev = _events(ir)
        for e in ev:
            extra = set(e) - allowed
            assert not extra, f"事件里混进了非语义字段: {extra} -> {e}"
        blob = json.dumps(ev, ensure_ascii=False).lower()
        for word in ("handle", "slot", "0x", "offset"):
            assert word not in blob, f"事件流里出现了 {word!r}: {blob}"
    print("      事件键只有 seq/site/op/ty/fault/trap/exit（无地址/槽号/偏移）")


# ---------------------------------------------------------------- S3 完整形状判据（G–N）

def test_g_gep_paths_aggregates_and_byte_reinterpret() -> None:
    """判 G：GEP 路径派生即查界（F01）、字节重解释 F04、能力格防洗白 F04、体无平坦缓冲。"""
    m = lvm_hw.Machine()
    h = m.alloc(16, kind="heap")
    assert not hasattr(m.slots[h.slot], "bytes"), "槽里仍残留平坦 bytearray"

    # 数组路径 + 越界在派生时即 F01
    e = m.gep(h, 0, "[4 x i32]", [3])
    assert e.path == (("E", 3, 4, 4),) and e.leaf == 4, (e.path, e.leaf)
    m.store("i32", e, 99)
    assert m.load("i32", e) == 99
    try:
        m.gep(h, 0, "[4 x i32]", [4])
    except lvm_hw.HwFault as x:
        assert x.kind == lvm_hw.F01, x.kind
    else:
        raise AssertionError("GEP 越界未在派生时 F01")

    # 字节重解释：i32 元素上再用 i8 GEP -> F04
    try:
        m.gep(e, 0, "i8", [])
    except lvm_hw.HwFault as x:
        assert x.kind == lvm_hw.F04, x.kind
    else:
        raise AssertionError("i32 元素被按 i8 重解释了")

    # 标签能力内存：存进 ptr 的句柄不可当 i64 读出（防经内存洗白）
    cell = m.alloc(8, kind="alloca")
    m.store("ptr", cell, e)
    assert m.load("ptr", cell) is e
    try:
        m.load("i64", cell)
    except lvm_hw.HwFault as x:
        assert x.kind == lvm_hw.F04, x.kind
    else:
        raise AssertionError("句柄被当成 i64 读出 —— 能力格标签失效")

    # 聚合 load/store 逐叶不拍扁
    pair_h = m.alloc(16, kind="alloca")
    agg = lvm_hw.Agg("{ i32, ptr }", (42, e))
    m.store("{ i32, ptr }", pair_h, agg)
    got = m.load("{ i32, ptr }", pair_h)
    assert isinstance(got, lvm_hw.Agg) and got.items == (42, e), got
    print("      GEP 派生 F01 / 字节重解释 F04 / 标签能力防洗白 F04 / 聚合逐叶保真")


def test_h_call_frames_and_cross_function_retirement() -> None:
    """判 H：跨函数 `alloca` 返回即退休 ⇒ 调用方访问精确 F02，且与参考逐事件同。"""
    ok, msg = _twin_same(RETIRE_ESCAPE_IR)
    assert ok, msg
    rc, _out, ev = _hw_run(RETIRE_ESCAPE_IR)
    assert rc == 102 and ev[-1]["fault"] == "F02", (rc, ev[-1])
    assert ev[-1]["site"] == "_start:entry#1", ev[-1]
    print(f"      跨函数栈逃逸：rc=102 F02 @ _start:entry#1，与参考逐事件同（{msg}）")


def test_i_heap_alloc_free_and_brk() -> None:
    """判 I：堆对象经结构体携带后 free ⇒ F02；brk 仅认堆根（非根 F05）；超限 F06。"""
    heap_uaf_ir = DT._ir(HEAP_UAF_SRC)
    for name, ir, want_rc in (
        ("heap_uaf", heap_uaf_ir, 102),
        ("brk_ok", BRK_OK_IR, 1),
        ("brk_bad", BRK_BAD_IR, 105),
    ):
        ok, msg = _twin_same(ir)
        assert ok, f"{name}: {msg}"
        rc, _out, _ev = _hw_run(ir)
        assert rc == want_rc, (name, rc, want_rc)

    m = lvm_hw.Machine()
    try:
        m.alloc(1 << 32)
    except lvm_hw.HwFault as x:
        assert x.kind == lvm_hw.F06, x.kind
    else:
        raise AssertionError("超 4 GiB 的体没被 F06 拒")
    print("      heap UAF (F02) / brk 堆根与非根 (1 / F05) / 超限 (F06) 全与参考逐事件同")


def test_j_syscalls_io_virtual_clock_and_trap() -> None:
    """判 J：`openat/read/close/write`、确定性虚拟钟、`command_main`、`llvm.trap` 全逐事件同。"""
    cmdline_ir = """; loment-memory: dismemory
@.p = private unnamed_addr constant [19 x i8] c"/proc/self/cmdline\\00"
define void @_start() {
entry:
  %buf = alloca [16 x i8]
  %pp = getelementptr [19 x i8], ptr @.p, i64 0, i64 0
  %fd = call i64 asm sideeffect "syscall", "={ax},{ax},{di},{si},{dx},~{cx},~{r11},~{memory}"(i64 257, i64 -100, ptr %pp, i64 0)
  %bp = getelementptr [16 x i8], ptr %buf, i64 0, i64 0
  %n = call i64 asm sideeffect "syscall", "={ax},{ax},{di},{si},{dx},~{cx},~{r11},~{memory}"(i64 0, i64 %fd, ptr %bp, i64 16)
  %w = call i64 asm sideeffect "syscall", "={ax},{ax},{di},{si},{dx},~{cx},~{r11},~{memory}"(i64 1, i64 1, ptr %bp, i64 %n)
  %c = call i64 asm sideeffect "syscall", "={ax},{ax},{di},~{cx},~{r11},~{memory}"(i64 3, i64 %fd)
  %t = call i64 asm sideeffect "syscall", "={ax},{ax},{di},~{cx},~{r11},~{memory}"(i64 201, i64 0)
  %x = call i64 asm sideeffect "syscall", "={ax},{ax},{di},{si},{dx},~{cx},~{r11},~{memory}"(i64 60, i64 %t, i64 0, i64 0)
  ret void
}
"""
    ok, msg = _twin_same(cmdline_ir)
    assert ok, f"cmdline/clock: {msg}"
    rc, out, _ev = _hw_run(cmdline_ir, argv=["hw-prog"])
    assert out == b"hw-prog\x00" and rc == 0, (rc, out)

    cmd_main_ir = """define i32 @command_main(ptr %argv, i32 %argc) {
entry:
  ret i32 7
}
"""
    ok2, msg2 = _twin_same(cmd_main_ir)
    assert ok2, f"command_main: {msg2}"
    assert _hw_run(cmd_main_ir)[0] == 7

    trap_ir = """declare void @llvm.trap()
define void @_start() {
entry:
  call void @llvm.trap()
  ret void
}
"""
    ok3, msg3 = _twin_same(trap_ir)
    assert ok3, f"trap: {msg3}"
    trc, _tout, tev = _hw_run(trap_ir)
    assert trc == 132 and tev[-1].get("trap") is True, (trc, tev[-1])
    print("      openat/read/write/close/time / command_main / llvm.trap 全逐事件同")


def test_k_shape_corpus_matches_reference_event_by_event() -> None:
    """判 K：全部 7 份深度 4 形状语料 + `user_hello` + `switch` + `dis_basic` + `dis_io` 逐事件同。"""
    cases = []
    for name, body in DT._SHAPES.items():
        src = DT._SHAPE_BASE.format(name=name, body=body).replace(
            "choose runtime", "choose runtime\nchoose lvm_dismemory_true"
        )
        cases.append((f"shape:{name}", DT._ir(src)))
    for rel in ("loment/examples/user_hello.lomt", "loment/examples/switch.lomt"):
        src = (ROOT / rel).read_text(encoding="utf-8")
        cases.append((Path(rel).stem, DT._ir(DT._inject_marker(src))))
    cases.append(("dis_basic", DT._ir(DT._BODY)))
    cases.append(("dis_io", DT._ir(DT._IO)))

    total_events = 0
    for name, ir in cases:
        ok, msg = _twin_same(ir)
        assert ok, f"{name}: {msg}"
        total_events += int(msg.split("events=")[1])
    print(f"      {len(cases)} 份深度 4 形状与示例（共 {total_events} 条事件）："
          f"rc / stdout / 事件流逐字节同")


def test_l_elf_corpus_matches_reference_event_by_event() -> None:
    """判 L：真实前端 `ELF.CORPUS` 全集（含 `switch` / `tour` / `lumtui_demo`）逐事件同。"""
    total_events = 0
    for rel in ELF.CORPUS:
        src = (ROOT / rel).read_text(encoding="utf-8")
        ir = DT._ir(DT._inject_marker(src))
        ok, msg = _twin_same(ir)
        assert ok, f"{rel}: {msg}"
        total_events += int(msg.split("events=")[1])
    print(f"      ELF.CORPUS {len(ELF.CORPUS)}/{len(ELF.CORPUS)}（共 {total_events} 条事件）："
          f"全集与参考逐事件同")


def test_m_downgrades_are_caught_by_per_event_twin() -> None:
    """判 M（`docs/384` §6 S3 常驻降级必红）：少一条检查 / 换站点 / 不停 / 漏事件，8 种全红。"""

    # 1. 吞掉 F01 GEP 越界检查
    class DropBounds(lvm_hw.Machine):
        def gep(self, h, delta, ty, rest):
            try:
                return super().gep(h, delta, ty, rest)
            except lvm_hw.HwFault as e:
                if e.kind == lvm_hw.F01:
                    return h
                raise

    # 2. 吞掉 F02 退休检查
    class DropRetire(lvm_hw.Machine):
        def retire(self, h):
            return None

    # 3. 吞掉 F03 空指针检查（静默读 0）
    class DropNull(lvm_hw.Machine):
        def load(self, ty, h):
            if h is None or h == 0:
                return 0
            return super().load(ty, h)

    # 4. 吞掉 F04 ptrtoint 拒绝
    class DropPtrCast(lvm_hw.Machine):
        def _check_ptr_cast(self, op, val):
            return 0

    # 5. 吞掉 F05 句柄比较拒绝
    class DropOrder(lvm_hw.Machine):
        def _check_icmp_handle(self, pred, ty, a, b):
            return 0

    # 6. 偏移故障站点（报相邻指令）
    class ShiftSite(lvm_hw.Machine):
        def _record_fault(self, kind, site):
            fn, blk, idx = site
            super()._record_fault(kind, (fn, blk, idx + 1))

    # 7. 不停机 / 伪装 exit(0) 取代 fault
    class SilentStop(lvm_hw.Machine):
        def _record_fault(self, kind, site):
            super()._record_exit(0)

    # 8. 漏记一条指令事件（验证逐事件完整性）
    class DropOneEvent(lvm_hw.Machine):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self._dropped = False

        def _record_event(self, site, body):
            if not self._dropped:
                self._dropped = True
                return
            super()._record_event(site, body)

    downgrades = [
        ("drop_f01_bounds", DT._HAND, "none", DropBounds),
        ("drop_f02_retire", RETIRE_ESCAPE_IR, "none", DropRetire),
        ("drop_f03_null", NULL, "sw_cap", DropNull),
        ("drop_f04_ptrcast", PTRTOINT_IR, "none", DropPtrCast),
        ("drop_f05_order", HANDLE_ORDER_IR, "none", DropOrder),
        ("shift_fault_site", DT._HAND, "none", ShiftSite),
        ("silent_stop", NULL, "sw_cap", SilentStop),
        ("drop_one_event", PROBE, "sw_cap", DropOneEvent),
    ]
    for name, ir, ref_sub, cls in downgrades:
        # 基线健康机必须绿，证明反例不是夹具本身坏了
        ok_good, msg_good = _twin_same(ir, ref_substrate=ref_sub)
        assert ok_good, f"基线失败 {name}: {msg_good}"
        # 降级机必须被逐事件对拍抓红
        ok_bad, _msg_bad = _twin_same(ir, ref_substrate=ref_sub, machine=cls())
        assert not ok_bad, f"降级变体 {name} 逃过了逐事件对拍！"
    print(f"      8 种降级（少 5 项检查 / 偏站点 / 吞停机 / 漏事件）：8/8 被逐事件对拍抓红")


def test_n_sw_cap_and_hw_cap_agree_on_shared_ir() -> None:
    """判 N：不带 dismemory marker 的共享无地址代数 IR，`sw_cap` 与 `hw_cap` 逐事件同。"""
    shared_cases = [
        ("minimal_legal", PROBE),
        ("null_f03", NULL),
        ("cross_fn_retire_f02", RETIRE_ESCAPE_IR.replace("; loment-memory: dismemory\n", "")),
        ("struct_fields_sw", DT._ir(DT._SHAPE_BASE.format(
            name="sw_sf", body=DT._SHAPES["struct_fields"]))),
        ("agg_param_ret_sw", DT._ir(DT._SHAPE_BASE.format(
            name="sw_agg", body=DT._SHAPES["agg_param_ret"]))),
        ("slice_arg_sw", DT._ir(DT._SHAPE_BASE.format(
            name="sw_sl", body=DT._SHAPES["slice_arg"]))),
    ]
    for name, ir in shared_cases:
        ok, msg = _twin_same(ir, ref_substrate="sw_cap")
        assert ok, f"sw_cap vs hw_cap [{name}]: {msg}"
    print(f"      {len(shared_cases)} 份共享 IR：sw_cap 与 hw_cap 逐事件同答（含跨函数 F02 与空指针 F03）")


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_")]


def main() -> int:
    return loment_suite.run(TESTS, "lvm_hw_test")


if __name__ == "__main__":
    sys.exit(main())
