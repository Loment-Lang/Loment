#!/usr/bin/env python3
"""pangu_hw_test.py — PANGU-PH1 下一代硬件架构 8 子系统、四重孪生 RTL、六堵墙与零 Python 收据验证器判据（`docs/391`）。

16 条先红判据（零 skip，Windows 与 Linux CI 同跑）：
  1. `test_s1_ph1_isa_2bit_class_decode_and_compile` — PH1-ISA 2-bit 指令分类与内容寻址 SHA-256
  2. `test_s2_hcu_fault_taxonomy_f01_to_f06` — HCU 能力路径硬件故障 F01/F02/F03/F04（含 `¬H`）/F05
  3. `test_s3_dual_plane_honest_commit_and_all_five_silicon_faults` — 双平面硅片诚实提交 + 5 种硅片故障全部 0 泄漏拦截
  4. `test_s4_hwt_backpressure_zero_drop_vs_legacy_pt_truncation` — 紧 FIFO 反压 0 丢位停拍 vs 旧 Intel PT 静默丢包截断
  5. `test_s5_hardware_deterministic_checkpoint_and_resume` — P5 `PH1C\\x01` 硬件中途快照/恢复逐位同答 + 篡改/错程序拒收
  6. `test_s6_genesis_hardware_and_gate_attenuation_and_isolation` — HGEN 硬件与门衰减、提权/预算/跨体 F07/F08 隔离
  7. `test_s7_hiso_constant_time_noninterference_vs_shared_cache_leak` — HISO 物理分体 0 拍差非干扰 vs 旧共享 L1 Prime+Probe 泄露
  8. `test_s8_rtl_four_way_twin_sum_even_and_array` — `lvm == lvm_hw == pangu_hw == pangu_rtl` 真实编译程序四重孪生同答
  9. `test_s8_rtl_backpressure_stall_and_effect_gate_hold_squash` — Verilog RTL 反压停拍、效果闸门持留与单拍清零
  10. `test_s8_rtl_rejects_addr_algebra_holding_and_io_syscall` — RTL 编译期强拒 `ptrtoint`/`store ptr`/I/O `syscall`/递归
  11. `test_s8_rtl_isolation_linter_catches_tampered_verilog` — 结构审查器抓出全局总线、标签 RAM、绕过效果闸门与去反压篡改
  12. `test_s8_rtl_runtime_array_bounds_fault` — RTL 综合硬件数组越界检查触发 `fault_code=1` 且 0 提交
  13. `test_native_lomreceipt_zero_python_verifier_twin` — 原生 Loment `lomreceipt.lomt` 在 LVM 沙箱内与 `lvm_receipt.py` 孪生同答
  14. `test_pangu_walls_h1_to_h6_and_c7_c9_differential` — `docs/359` H1–H4/H6 定量账本 + `docs/376` C7–C9 零分歧差分语料
  15. `test_pangu_walls_h5_claim_coverage_complete` — H5 声明×门禁 14/14 覆盖矩阵（先红于 `ci.py` 登记前）
  16. `test_cli_loment_pangu_subcommands` — `loment pangu` 全子命令端到端 CLI 冒烟

用法: python tools/pangu_hw_test.py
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
import loment_suite  # noqa: E402
import lomentc  # noqa: E402
import lvm  # noqa: E402
import lvm_hw  # noqa: E402
import lvm_receipt  # noqa: E402
import pangu_hw as PH  # noqa: E402
import pangu_rtl as RTL  # noqa: E402
import pangu_walls as PW  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
TESTS: list = []


def test(fn):
    TESTS.append(fn)
    return fn


def _compile(src: str) -> str:
    with tempfile.TemporaryDirectory(prefix="ph1-test-") as td:
        f = Path(td) / "m.lomt"
        f.write_text(src, encoding="utf-8", newline="\n")
        mod = lomentc.load(f)
        deps = lomentc.resolve_deps(mod, ROOT, f.parent, entry=f)
        errs = lomentc.check(mod, deps=deps)
        assert not errs, errs[:3]
        return lomentc.emit_llvm(mod, ROOT, deps)


SUM_EVEN_SRC = """module ph1_sum_even
choose no_runtime
choose lvm_dismemory_true

fn sum_even(n: u32) -> u32 {
    let i: u32 = 0;
    let acc: u32 = 0;
    while i < n {
        if (i & 1) == 0 {
            acc = acc + i;
        }
        i = i + 1;
    }
    return acc;
}

fn _start() {
    let r: u32 = sum_even(20);
    syscall4(60, r as u64, 0, 0);
}
"""

ARRAY_SUM_SRC = """module ph1_array_sum
choose no_runtime
choose lvm_dismemory_true

fn _start() {
    let a: [u32; 4] = [3, 14, 15, 10];
    let i: u32 = 0;
    let s: u32 = 0;
    while i < 4 {
        s = s + a[i];
        i = i + 1;
    }
    syscall4(60, s as u64, 0, 0);
}
"""

HEAP_UAF_IR = """; loment-memory: dismemory
declare ptr @__loment_alloc(i64)
declare i64 @__loment_free(ptr)
define void @_start() {
entry:
  %p = call ptr @__loment_alloc(i64 16)
  store i32 77, ptr %p
  %f = call i64 @__loment_free(ptr %p)
  %v = load i32, ptr %p
  ret void
}
"""

SYSCALL_WRITE_IR = """; loment-memory: dismemory
define void @_start() {
entry:
  %w = call i64 asm sideeffect "syscall", "={ax},{ax},{di},{si},{dx},~{cx},~{r11},~{memory}"(i64 1, i64 1, i64 0, i64 5)
  ret void
}
"""


@test
def test_s1_ph1_isa_2bit_class_decode_and_compile():
    """S1: 定宽 64 位 PH1-ISA 2-bit 指令分类精确归类 ALU/MEM/EFFECT。"""
    ir = _compile(SUM_EVEN_SRC)
    prog = PH.compile_ir_to_ph1(ir)
    assert prog.entry == "_start"
    assert len(prog.sha256) == 64
    assert prog.class_counts[PH.CLS_ALU_CFG] > 10
    assert prog.class_counts[PH.CLS_MEM_CAP] >= 6
    assert prog.class_counts[PH.CLS_EFFECT_DOM] >= 1
    assert PH.decode_op_class("load i32, ptr %p")[1] == PH.CLS_MEM_CAP
    assert PH.decode_op_class("call ptr @__loment_alloc(i64 16)")[1] == PH.CLS_MEM_CAP
    assert PH.decode_op_class('call i64 asm sideeffect "syscall", ""(i64 60, i64 0)')[1] == PH.CLS_EFFECT_DOM
    assert PH.decode_op_class("add i32 %a, %b")[1] == PH.CLS_ALU_CFG


@test
def test_s2_hcu_fault_taxonomy_f01_to_f06():
    """S2: HCU 硬件能力路径单元精确区分 F01/F02/F03/F04(含 ¬H)/F05。"""
    cases = [
        ("F01", """; loment-memory: dismemory
define void @_start() {
entry:
  %a = alloca [4 x i8]
  %p = getelementptr [4 x i8], ptr %a, i32 0, i32 4
  store i8 1, ptr %p
  ret void
}
""", False),
        ("F02", HEAP_UAF_IR, False),
        ("F03", """; loment-memory: dismemory
define void @_start() {
entry:
  %v = load i32, ptr null
  ret void
}
""", False),
        ("F04", """; loment-memory: dismemory
define void @_start() {
entry:
  %a = alloca i32
  %n = ptrtoint ptr %a to i64
  ret void
}
""", False),
        ("F04", """; loment-memory: dismemory
define void @_start() {
entry:
  %arr = alloca [2 x ptr]
  %x = alloca i32
  %slot = getelementptr [2 x ptr], ptr %arr, i32 0, i32 0
  store ptr %x, ptr %slot
  ret void
}
""", True),
        ("F05", """; loment-memory: dismemory
define void @_start() {
entry:
  %a = alloca i32
  %b = alloca i32
  %c = icmp ult ptr %a, %b
  ret void
}
""", False),
    ]
    for expected_fault, ir, no_holding in cases:
        res = PH.run_dual_plane_silicon(ir, no_holding=no_holding)
        assert not res["ok"], f"{expected_fault} should fail"
        assert res["fault"] == expected_fault, f"want {expected_fault}, got {res['fault']}"
        assert res["committed_effects"] == []


@test
def test_s3_dual_plane_honest_commit_and_all_five_silicon_faults():
    """S3: 诚实双平面硅片签封提交；5 种注入硅片故障全部触发 1 拍 ECB_SQUASH、0 副作用泄漏。"""
    ir = _compile(SUM_EVEN_SRC)
    ok_res = PH.run_dual_plane_silicon(ir, no_holding=True, fifo_depth=2, word_bits=8)
    assert ok_res["ok"], ok_res["reasons"]
    assert ok_res["rc"] == 90
    assert ok_res["committed_effects"] == [{"kind": "exit", "code": 90}]
    assert len(ok_res["commit_seal"]) == 64

    for fault_name in (
        "errata_alu_flip",
        "trojan_smuggle_effect",
        "spectre_transient_leak",
        "silent_fault_drop",
        "legacy_pt_drop",
    ):
        bad = PH.run_dual_plane_silicon(
            ir, no_holding=True, fifo_depth=2, word_bits=8, fault_inject=fault_name,
        )
        assert not bad["ok"], f"{fault_name} must be blocked by HardwareECB"
        assert bad["committed_effects"] == [], f"{fault_name} leaked effects!"
        assert bad["squashed_effects"] >= 1
        assert bad["reasons"], f"{fault_name} missing diagnostic reason"


@test
def test_s4_hwt_backpressure_zero_drop_vs_legacy_pt_truncation():
    """S4: 紧 FIFO 反压停拍保 0 丢位；关闭反压（旧 Intel PT 模式）显式触发截断并拒提交。"""
    ir = _compile(SUM_EVEN_SRC)
    prog = PH.compile_ir_to_ph1(ir)

    # 反压开启：41 个 TNT bit 穿过 depth=2, word_bits=8 的 FIFO ⇒ 必然产生真实停拍，0 丢位
    c_bp = PH.PH1Core(prog, no_holding=True, fifo_depth=2, word_bits=8, backpressure=True)
    rc_bp = c_bp.run_steps()
    tnt_bp = c_bp.hwt.flush_tnt()
    assert rc_bp == 90
    assert len(tnt_bp) == 41
    assert c_bp.hwt.stall_cycles >= 3, f"expected real backpressure stalls, got {c_bp.hwt.stall_cycles}"
    assert c_bp.hwt.dropped_bits == 0
    assert not c_bp.hwt.truncated

    # 反压关闭（模拟旧 Intel PT AUX 溢出）：必须置 truncated=True 且丢位 > 0
    c_pt = PH.PH1Core(prog, no_holding=True, fifo_depth=2, word_bits=8, backpressure=False)
    c_pt.run_steps()
    c_pt.hwt.flush_tnt()
    assert c_pt.hwt.truncated
    assert c_pt.hwt.dropped_bits > 0


@test
def test_s5_hardware_deterministic_checkpoint_and_resume():
    """S5: 硬件 `PH1C\\x01` 快照在循环中途 K=25/80 停下再恢复，结果/链头/TNT/周期逐位相同；篡改拒收。"""
    ir = _compile(SUM_EVEN_SRC)
    prog = PH.compile_ir_to_ph1(ir)

    full = PH.PH1Core(prog, no_holding=True, fifo_depth=2, word_bits=8)
    rc_full = full.run_steps()
    tnt_full = full.hwt.flush_tnt()

    for cut in (25, 80):
        part = PH.PH1Core(prog, no_holding=True, fifo_depth=2, word_bits=8)
        part.run_steps(max_steps=cut)
        assert not part.halted, f"cut={cut} should stop mid-loop"
        blob = part.checkpoint()
        assert blob.startswith(PH.MAGIC_PH1_CKPT)

        resumed = PH.PH1Core.resume(prog, blob)
        rc_res = resumed.run_steps()
        tnt_res = resumed.hwt.flush_tnt()
        assert rc_res == rc_full == 90
        assert tnt_res == tnt_full
        assert resumed.hwt.head == full.hwt.head
        assert resumed.cycles == full.cycles

        # 篡改快照内容必须被 state_sha256 抓红
        bad_blob = bytearray(blob)
        bad_blob[-1] ^= 0xFF
        caught_tamper = False
        try:
            PH.PH1Core.resume(prog, bytes(bad_blob))
        except Exception:
            caught_tamper = True
        assert caught_tamper, "tampered PH1C checkpoint must be rejected"

        # 喂给不同程序必须被 program_sha256 抓红
        other_prog = PH.compile_ir_to_ph1(_compile(ARRAY_SUM_SRC))
        caught_mismatch = False
        try:
            PH.PH1Core.resume(other_prog, blob)
        except ValueError:
            caught_mismatch = True
        assert caught_mismatch, "checkpoint from another program must be rejected"


@test
def test_s6_genesis_hardware_and_gate_attenuation_and_isolation():
    """S6: HGEN 硬件与门衰减不可逆、提权/预算/深度超限 ⇒ F07、跨体越域访问 ⇒ F08。"""
    prog = PH.compile_ir_to_ph1(SYSCALL_WRITE_IR)
    core = PH.PH1Core(prog, root_capmask=PH.CAP_ALL)

    # 1) 严格提权（向无权父域要 CAP_IO_WRITE）⇒ F07
    sub_no_io = core.dom_spawn(
        0, PH.CAP_HEAP_ALLOC | PH.CAP_SPAWN,
        heap_budget=1024, step_budget=500, strict=True,
    )
    caught_esc = False
    try:
        core.dom_spawn(sub_no_io, PH.CAP_IO_WRITE, heap_budget=128, step_budget=100, strict=True)
    except PH.PH1Fault as flt:
        caught_esc = (flt.kind == PH.F07_CAP_DENIED)
    assert caught_esc, "strict escalation must raise F07"

    # 2) 非严格模式硬件与门自动裁掉父域没有的位（child_cap = parent & req）
    grand = core.dom_spawn(sub_no_io, PH.CAP_ALL, heap_budget=256, step_budget=100, strict=False)
    assert (core.domains[grand].capmask & PH.CAP_IO_WRITE) == 0
    assert (core.domains[grand].capmask & ~core.domains[sub_no_io].capmask) == 0

    # 3) 域预算超父域 ⇒ F07
    caught_budget = False
    try:
        core.dom_spawn(sub_no_io, PH.CAP_HEAP_ALLOC, heap_budget=4096, step_budget=100)
    except PH.PH1Fault as flt:
        caught_budget = (flt.kind == PH.F07_CAP_DENIED)
    assert caught_budget, "heap_budget > parent must raise F07"

    # 4) 跨体越域访存：父域 0 分配的分体，切到子域 `sub_no_io` 读取 ⇒ F08
    parent_cap = core.alloc_bank(16, kind="heap", domain_id=0)
    core.active_domain = sub_no_io
    caught_cross = False
    try:
        core._check_live(parent_cap, 4)
    except PH.PH1Fault as flt:
        caught_cross = (flt.kind == PH.F08_DOMAIN)
    assert caught_cross, "cross-domain bank access must raise F08"

    # 5) 衰减后的无 IO 域执行 syscall write ⇒ F07 且 ECB 0 泄漏
    res = PH.run_dual_plane_silicon(SYSCALL_WRITE_IR, root_capmask=PH.CAP_HEAP_ALLOC)
    assert not res["ok"]
    assert res["fault"] == "F07"
    assert res["committed_effects"] == []


@test
def test_s7_hiso_constant_time_noninterference_vs_shared_cache_leak():
    """S7: PH1 物理分体对不同秘密 Prime+Probe 延迟 0 拍差；旧共享缓存架构先红泄密。"""
    ph1 = PH.verify_timing_noninterference(3, 11, shared_cache_legacy=False)
    assert ph1["noninterference_ok"]
    assert ph1["timing_delta_cycles"] == 0
    assert ph1["run_a"]["leaked_index"] is None
    assert ph1["run_b"]["leaked_index"] is None

    legacy = PH.verify_timing_noninterference(3, 11, shared_cache_legacy=True)
    assert not legacy["noninterference_ok"]
    assert legacy["run_a"]["leaked_index"] == 3
    assert legacy["run_b"]["leaked_index"] == 11


@test
def test_s8_rtl_four_way_twin_sum_even_and_array():
    """S8: 四重孪生对账 `lvm == lvm_hw == pangu_hw == pangu_rtl`（真实编译循环 + 数组）。"""
    class _TntJ:
        def __init__(self) -> None:
            self.tnt: list[int] = []
        def branch(self, taken: bool) -> None:
            self.tnt.append(1 if taken else 0)
        def __getattr__(self, _k: str):
            return lambda *_a, **_kw: None

    for src, expect_rc in ((SUM_EVEN_SRC, 90), (ARRAY_SUM_SRC, 42)):
        ir = _compile(src)
        with contextlib.redirect_stderr(io.StringIO()):
            rc_lvm = lvm.run_ir(ir, io.BytesIO())
        j_hw = _TntJ()
        rc_hw = lvm_hw.run_ir(ir, journal=j_hw, no_holding=True)
        ph1 = PH.run_dual_plane_silicon(ir, no_holding=True)
        art = RTL.compile_ir_to_verilog_rtl(ir)
        sim = RTL.simulate_verilog_rtl(art["verilog"], eg_quorum_ok=True)
        tb = RTL.emit_verilog_testbench(art, expect_rc)

        assert rc_lvm == rc_hw == ph1["rc"] == sim["eg_rc_out"] == expect_rc
        assert sim["eg_committed"] and sim["done"] and sim["fault_code"] == 0
        assert j_hw.tnt == [int(c) for c in ph1["tnt_bits"]] == sim["tnt_bits"]
        assert not art["global_address_bus"] and art["runtime_tag_bits"] == 0
        assert f"module tb_{art['module']}" in tb
        assert RTL.lint_verilog_isolation(art["verilog"])["ok"]


@test
def test_s8_rtl_backpressure_stall_and_effect_gate_hold_squash():
    """S8: Verilog-2001 RTL 反压停拍保 0 丢位；效果闸门持留与单拍清零物理锁死输出引脚。"""
    art = RTL.compile_ir_to_verilog_rtl(_compile(SUM_EVEN_SRC))
    vsrc = art["verilog"]

    base = RTL.simulate_verilog_rtl(vsrc, eg_quorum_ok=True, fifo_stall_every=0)
    stalled = RTL.simulate_verilog_rtl(vsrc, eg_quorum_ok=True, fifo_stall_every=3)
    assert stalled["eg_committed"] and stalled["eg_rc_out"] == 90
    assert stalled["stall_cycles"] > 0
    assert stalled["cycles"] == base["cycles"] + stalled["stall_cycles"]
    assert stalled["tnt_bits"] == base["tnt_bits"]  # 0 bits dropped!

    held = RTL.simulate_verilog_rtl(vsrc, eg_quorum_ok=False, eg_squash=False)
    assert held["eg_ready"] and held["eg_rc_buf"] == 90
    assert held["eg_rc_out"] == 0 and not held["eg_committed"] and not held["done"]
    assert held["final_state"] == "ST_EG_WAIT"

    squashed = RTL.simulate_verilog_rtl(vsrc, eg_quorum_ok=False, eg_squash=True)
    assert squashed["eg_squashed"] and not squashed["eg_committed"]
    assert squashed["eg_rc_buf"] == 0 and squashed["eg_rc_out"] == 0
    assert squashed["final_state"] == "ST_FAULT"


@test
def test_s8_rtl_rejects_addr_algebra_holding_and_io_syscall():
    """S8: RTL 综合器编译期强拒 ptrtoint、store ptr（H 持句柄）、I/O syscall 与递归。"""
    bad_irs = [
        "define i64 @main() {\nentry:\n  %a = alloca i32\n  %n = ptrtoint ptr %a to i64\n  ret i64 %n\n}\n",
        "define i64 @main() {\nentry:\n  %s = alloca ptr\n  ret i64 0\n}\n",
        SYSCALL_WRITE_IR,
        "define i32 @rec(i32 %x) {\nentry:\n  %r = call i32 @rec(i32 %x)\n  ret i32 %r\n}\n",
    ]
    for bad in bad_irs:
        rejected = False
        try:
            RTL.compile_ir_to_verilog_rtl(bad)
        except RTL.RTLCompileError:
            rejected = True
        assert rejected, f"RTL compiler must reject: {bad[:60]}"


@test
def test_s8_rtl_isolation_linter_catches_tampered_verilog():
    """S8: 独立 Verilog 结构审查器捕获全局总线、标签 RAM、绕过效果闸门与去反压篡改。"""
    good = RTL.compile_ir_to_verilog_rtl(_compile(SUM_EVEN_SRC))["verilog"]
    assert RTL.lint_verilog_isolation(good)["ok"]

    tamper_global = good.replace("bank_0 [0:0];", "flat_ram [0:1023];")
    assert not RTL.lint_verilog_isolation(tamper_global)["ok"]

    tamper_tag = good.replace("// RUNTIME_TAG_BITS = 0", "reg [3:0] tag_ram [0:15];")
    assert not RTL.lint_verilog_isolation(tamper_tag)["ok"]

    tamper_eg = good.replace("if (eg_quorum_ok) begin", "if (1'b1) begin")
    assert not RTL.lint_verilog_isolation(tamper_eg)["ok"]

    tamper_bp = good.replace("if (witness_fifo_full) begin", "if (1'b0) begin")
    assert not RTL.lint_verilog_isolation(tamper_bp)["ok"]


@test
def test_s8_rtl_runtime_array_bounds_fault():
    """S8: 运行期数组越界索引被 RTL 综合边界比较器拦截（fault_code=1, eg_committed=False）。"""
    oob_ir = """; loment-memory: dismemory
define i64 @main() {
entry:
  %a = alloca [4 x i32]
  %idx = add i32 3, 2
  %p = getelementptr inbounds [4 x i32], ptr %a, i32 0, i32 %idx
  store i32 99, ptr %p
  ret i64 0
}
"""
    art = RTL.compile_ir_to_verilog_rtl(oob_ir)
    sim = RTL.simulate_verilog_rtl(art["verilog"], eg_quorum_ok=True)
    assert sim["done"] and sim["fault_code"] == 1
    assert sim["final_state"] == "ST_FAULT"
    assert not sim["eg_committed"] and sim["eg_rc_out"] == 0


@test
def test_native_lomreceipt_zero_python_verifier_twin():
    """`docs/384` §8: 零 Python 原生 Loment `lomreceipt.lomt` 在 LVM 沙箱内与 `lvm_receipt.py` 逐例同答。"""
    lomreceipt = ROOT / "loment" / "tools" / "lomreceipt.lomt"
    assert lomreceipt.is_file()
    mod = lomentc.load(lomreceipt)
    deps = lomentc.resolve_deps(mod, ROOT, lomreceipt.parent, entry=lomreceipt)
    errs = lomentc.check(mod, deps=deps)
    assert not errs, errs[:3]
    ir = lomentc.emit_llvm(mod, ROOT, deps)

    sample_ir = """; loment-memory: dismemory
define void @_start() {
entry:
  %a = alloca i32
  store i32 19, ptr %a
  %x = load i32, ptr %a
  %s = add i32 %x, 23
  %z = zext i32 %s to i64
  %e = call i64 asm sideeffect "syscall", "={ax},{ax},{di},{si},{dx},~{cx},~{r11},~{memory}"(i64 60, i64 %z, i64 0, i64 0)
  ret void
}
"""
    with tempfile.TemporaryDirectory(prefix="lomreceipt-twin-") as td:
        rct_path = Path(td) / "run.rct"
        rc_emit = lvm_receipt.emit_stream(sample_ir, str(rct_path), substrate="hw_cap", argv=["add_demo"])
        assert rc_emit == 42
        good_raw = rct_path.read_bytes()
    tampered_raw = good_raw.replace(b'"op":"add"', b'"op":"sub"', 1)
    assert tampered_raw != good_raw
    truncated_raw = good_raw[:good_raw.rfind(b'{"seal":')]
    assert truncated_raw != good_raw

    for label, raw, expect_ok in (
        ("valid", good_raw, True),
        ("tampered_op", tampered_raw, False),
        ("truncated_no_seal", truncated_raw, False),
    ):
        py_ok = bool(lvm_receipt.verify_stream(raw)["ok"])
        assert py_ok == expect_ok, f"lvm_receipt mismatch on {label}"
        out = io.BytesIO()
        rc = lvm.run_ir(ir, out, argv=["lomreceipt", "--inline", raw.decode("latin1")])
        native_ok = (rc == 0 and out.getvalue() == b"ok\n")
        assert native_ok == py_ok, f"lomreceipt.lomt diverged from lvm_receipt on {label}: rc={rc} out={out.getvalue()!r}"


@test
def test_pangu_walls_h1_to_h6_and_c7_c9_differential():
    """`docs/359` H1–H4/H6 定量账本 + `docs/376` C7–C9 4 引擎零分歧差分语料。"""
    h1 = PW.h1_shadow_memory_ledger()
    assert h1["exceeds_no_runtime_zero_state"] and h1["total_overhead_bytes"] == 10240

    h2 = PW.h2_bounds_check_instruction_ledger()
    assert h2["all_rc_equal"]
    assert h2["guard_event_delta"] > 0 and h2["pangu_event_delta"] > 0

    h3 = PW.h3_verifier_budget_ledger()
    assert h3["ok"], [e for e in h3["entries"] if not e.get("ok")]
    assert len(h3["entries"]) >= 13

    h4 = PW.h4_detect_host_hw_features()
    for feat in ("cheri_silicon", "arm_mte", "intel_pt_aux", "iverilog_external"):
        row = h4["features"][feat]
        assert row["status"] in ("present", "skipped")
        if not row["available"]:
            assert row["status"] == "skipped" and row["reason"]

    h6 = PW.h6_check_seal_axioms()
    assert h6["ok"]

    diff = PW.c7_c8_c9_independent_differential()
    assert diff["ok"] and diff["divergences"] == 0, diff
    assert diff["corpus_count"] >= 6 and len(diff["corpus_sha256"]) == 64


@test
def test_pangu_walls_h5_claim_coverage_complete():
    """`docs/359` H5: 全部声明（C1–C10 × W1–W6 × PH1/PH2）均对应 `tools/ci.py` 已登记门禁套件。"""
    h5 = PW.h5_claim_coverage_matrix()
    assert h5["ok"], f"H5 missing CI registrations: {h5['missing']}"
    assert h5["covered"] == h5["claims"] and h5["claims"] >= 14


@test
def test_cli_loment_pangu_subcommands():
    """统一盘古 CLI `loment pangu` 四大子命令（sim / noninterference / rtl / walls）端到端冒烟。"""
    cli = str(ROOT / "tools" / "loment.py")
    with tempfile.TemporaryDirectory(prefix="ph1-cli-") as td:
        ir_path = Path(td) / "demo.ll"
        ir_path.write_text(_compile(SUM_EVEN_SRC), encoding="utf-8", newline="\n")

        r1 = subprocess.run([sys.executable, cli, "pangu", "sim", str(ir_path)], capture_output=True, text=True)
        assert r1.returncode == 0 and "COMMIT rc=90" in r1.stdout, r1.stdout + r1.stderr

        r2 = subprocess.run(
            [sys.executable, cli, "pangu", "sim", str(ir_path), "--inject", "trojan_smuggle_effect"],
            capture_output=True, text=True,
        )
        assert r2.returncode == 1 and "SQUASHED" in r2.stdout, r2.stdout + r2.stderr

        r3 = subprocess.run([sys.executable, cli, "pangu", "noninterference"], capture_output=True, text=True)
        assert r3.returncode == 0
        ni = json.loads(r3.stdout)
        assert ni["ph1"]["noninterference_ok"] and not ni["legacy"]["noninterference_ok"]

        out_v = Path(td) / "out.v"
        r4 = subprocess.run(
            [sys.executable, cli, "pangu", "rtl", str(ir_path), "--out", str(out_v)],
            capture_output=True, text=True,
        )
        assert r4.returncode == 0 and "sim_rc=90" in r4.stdout and out_v.is_file(), r4.stdout + r4.stderr


def main() -> int:
    return loment_suite.run(TESTS, "pangu_hw_test")


if __name__ == "__main__":
    sys.exit(main())
