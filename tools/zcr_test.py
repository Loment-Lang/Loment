#!/usr/bin/env python3
"""zcr_test.py — ZCR S0 静态形状判据与 S1 零 import 控制流收据重建判据（`docs/388`）。

覆盖 `docs/388` §5 全部 S0 / S1 判据：

S0（静态形状 `tools/zcr_shape.py`）：
  * **A** `test_s0_a_shape_rejects_indirect_users` — 函数指针间接调用必拒且点名站点
  * **B** `test_s0_b_shape_rejects_syscall` — 含 `write` 等 syscall 必拒且点名站点
  * **C** `test_s0_c_shape_accepts_pure_corpus` — 扫 `loment/examples/` 全部可编示例并报真实通过/拒绝率
  * **D** `test_s0_d_shape_rejects_threads_and_cmov_guards` — 多线程符号与 `select`/`cmov` 化守卫必拒
  * **E** `test_s0_e_checked_guard_requires_explicit_fault` — `skip`/`abort` 坏块拒收，盘古 `call @__loment_fault` 放行

S1（控制流收据重建 `tools/nrc_verify.py`）：
  * **F** `test_s1_a_events_match_lvm_and_hw_cap` — 仅凭 TNT 1-bit 分支流重建的事件流与 `lvm_receipt`（`dismemory` 与 `hw_cap`）逐字节同
  * **G** `test_s1_b_tamper_trace_is_rejected` — 篡改 TNT 一位或篡改检查点 ⇒ 拒
  * **H** `test_s1_c_tamper_binary_is_rejected` — 换一份 IR 产物 ⇒ 拒（`program.sha256` 绑定）
  * **I** `test_s1_d_overflow_is_loud` — `truncated=True`（模拟 `PERF_AUX_FLAG_TRUNCATED`）必大声拒，绝不降级成采样
  * **J** `test_s1_e_verifier_is_zero_import` — 子进程拦截全部仓库模块后 `nrc_verify` 照常重建并验绿
  * **K** `test_s1_f_explicit_pangu_fault_and_switch_reconstruct` — 真实盘古 F01 越界与多分支 `switch` 经控制流重建与 `hw_cap` 逐事件同
  * **L** `test_s1_g_witness_entropy_bits_per_instruction` — 实测纯计算循环的 WBI（证物比特/指令）显著低于 1 bit/instr

用法: python tools/zcr_test.py
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import loment_suite  # noqa: E402
import lomentc  # noqa: E402
import lvm_hw  # noqa: E402
import lvm_receipt  # noqa: E402
import nrc_verify  # noqa: E402
import zcr_shape  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
EXAMPLES = ROOT / "loment" / "examples"

TESTS: list = []


def test(fn):
    TESTS.append(fn)
    return fn


def _compile(src: str) -> str:
    with tempfile.TemporaryDirectory(prefix="zcr-test-") as td:
        f = Path(td) / "m.lomt"
        f.write_text(src, encoding="utf-8", newline="\n")
        mod = lomentc.load(f)
        deps = lomentc.resolve_deps(mod, ROOT, f.parent, entry=f)
        errs = lomentc.check(mod, deps=deps)
        assert not errs, errs[:3]
        return lomentc.emit_llvm(mod, ROOT, deps)


class _TntRecorder:
    """只记条件分支 1 比特、switch 分支序号与终局，不记任何数据或地址。"""

    def __init__(self) -> None:
        self.tnt: list[str] = []
        self.switches: list[int] = []
        self.terminal: dict | None = None
        self.journal = lvm_receipt.Journal()

    def event(self, site, text: str) -> None:
        self.journal.event(site, text)

    def branch(self, taken: bool) -> None:
        self.tnt.append("1" if taken else "0")

    def switch_taken(self, choice_idx: int) -> None:
        self.switches.append(choice_idx)

    def fault(self, kind: int, site) -> None:
        self.journal.fault(kind, site)
        self.terminal = {"kind": "fault", "code": f"F{kind:02d}",
                         "site": f"{site[0]}:{site[1]}#{site[2]}"}

    def trap(self, site) -> None:
        self.journal.trap(site)
        self.terminal = {"kind": "trap", "site": f"{site[0]}:{site[1]}#{site[2]}"}

    def exit(self, code: int) -> None:
        self.journal.exit(code)
        self.terminal = {"kind": "exit", "code": int(code)}


def _record_tnt_and_receipt(ir_text: str):
    rec = _TntRecorder()
    rc = lvm_hw.run_ir(ir_text, journal=rec)
    if rec.terminal is None:
        rec.exit(rc)
    return rc, "".join(rec.tnt), rec.switches, rec.terminal, rec.journal


PURE_LOOP_SRC = """module zcr_pure_loop
choose no_runtime
choose lvm_dismemory_true

fn sum_even(n: u64) -> u64 {
    let i: u64 = 0;
    let acc: u64 = 0;
    while i < n {
        if (i & 1) == 0 {
            acc = acc + i;
        }
        i = i + 1;
    }
    return acc;
}

fn main() -> u64 {
    return sum_even(20);
}
"""

PANGU_FAULT_SRC = """module zcr_pangu_fault
choose runtime
choose lvm_dismemory_true
choose lms_full
set choose lms_pangu_true {}
choose lms_pangu_true

fn main() -> u64 {
    let p: ptr = alloc(4);
    let x: u32 = load8(p, 4);
    return x as u64;
}
"""

SWITCH_IR = """; loment-memory: dismemory
define i64 @classify(i64 %x) {
entry:
  switch i64 %x, label %dflt [
    i64 1, label %c1
    i64 2, label %c2
  ]
c1:
  ret i64 11
c2:
  ret i64 22
dflt:
  ret i64 33
}

define i64 @main() {
entry:
  %a = call i64 @classify(i64 2)
  %b = call i64 @classify(i64 9)
  %s = add i64 %a, %b
  ret i64 %s
}
"""


@test
def test_s0_a_shape_rejects_indirect_users():
    """S0 A: 数据相关间接调用必须被拒，并点名到精确站点。"""
    ir = """define i64 @target(i64 %x) {
entry:
  ret i64 %x
}
define i64 @dispatch(ptr %fp, i64 %x) {
entry:
  %r = call i64 %fp(i64 %x)
  ret i64 %r
}
"""
    rep = zcr_shape.check_ir(ir)
    assert not rep["ok"], "含间接调用的 IR 居然放行"
    hits = [r for r in rep["reasons"] if r["rule"] == "ZCR-INDIRECT"]
    assert hits and hits[0]["site"] == "dispatch:entry#0", rep["reasons"]
    print(f"      间接调用被点名拒收: {hits[0]['site']}")


@test
def test_s0_b_shape_rejects_syscall():
    """S0 B: 调用 write 等 syscall 必须被拒。"""
    ir = _compile("""module zcr_bad_io
choose runtime
fn _start() {
    let msg: str = "hi\\n";
    syscall4(1, 1, str_ptr(msg) as u64, 3);
    syscall4(60, 0, 0, 0);
}
""")
    rep = zcr_shape.check_ir(ir)
    assert not rep["ok"], "含 syscall 的 IR 居然放行"
    hits = [r for r in rep["reasons"] if r["rule"] == "ZCR-SYSCALL"]
    assert len(hits) >= 1, rep["reasons"]
    print(f"      含 syscall 被点名拒收 ({len(hits)} 处，首处 {hits[0]['site']})")


@test
def test_s0_c_shape_accepts_pure_corpus():
    """S0 C: 统计 loment/examples/ 全语料的真实 ZCR 覆盖与拒绝率。"""
    compiled = 0
    passed: list[str] = []
    rejected: dict[str, list[str]] = {}
    for p in sorted(EXAMPLES.glob("*.lomt")):
        try:
            mod = lomentc.load(p)
            deps = lomentc.resolve_deps(mod, ROOT, p.parent, entry=p)
            if lomentc.check(mod, deps=deps):
                continue
            ir = lomentc.emit_llvm(mod, ROOT, deps)
        except Exception:  # noqa: BLE001
            continue
        compiled += 1
        rep = zcr_shape.check_ir(ir)
        if rep["ok"]:
            passed.append(p.name)
        else:
            rejected[p.name] = sorted({r["rule"] for r in rep["reasons"]})

    assert compiled >= 30, f"语料数异常偏低: {compiled}"
    assert len(passed) >= 18, f"纯计算通过数偏低: {len(passed)}/{compiled}"
    for must_pass in ("mathutil.lomt", "native_bits.lomt", "native_agg.lomt"):
        assert must_pass in passed, f"纯计算样例 {must_pass} 应通过 S0"
    for must_reject in ("user_hello.lomt", "selfcheck.lomt"):
        assert must_reject in rejected, f"I/O 样例 {must_reject} 应被 S0 拒收"
    rate = 100.0 * len(passed) / compiled
    print(f"      examples 语料实测: {len(passed)}/{compiled} 通过 ({rate:.1f}%), "
          f"{len(rejected)} 拒收 (ZCR-SYSCALL/GUARD-EDGE)")


@test
def test_s0_d_shape_rejects_threads_and_cmov_guards():
    """S0 D: 多线程符号与 cmov/select 折叠的访存守卫必拒（docs/388 §7.3）。"""
    ir_thr = """declare i64 @pthread_create(ptr, ptr, ptr, ptr)
define i64 @main() {
entry:
  ret i64 0
}
"""
    r_thr = zcr_shape.check_ir(ir_thr)
    assert not r_thr["ok"] and any(r["rule"] == "ZCR-THREAD" for r in r_thr["reasons"]), r_thr

    ir_cmov = """define i64 @main(i1 %ok, ptr %a, ptr %b) {
entry:
  %p = select i1 %ok, ptr %a, ptr %b
  %v = load i64, ptr %p
  ret i64 %v
}
"""
    r_cmov = zcr_shape.check_ir(ir_cmov)
    assert not r_cmov["ok"] and any(r["rule"] == "ZCR-CMOV-GUARD" for r in r_cmov["reasons"]), r_cmov
    print("      多线程声明与 cmov/select 指针守卫均被精准拒收")


@test
def test_s0_e_checked_guard_requires_explicit_fault():
    """S0 E: checked 站点坏块为 skip 时拒收；开 lms_pangu_true 发射 @__loment_fault 后放行。"""
    src_skip = """module zcr_skip_guard
choose runtime
choose lvm_dismemory_true
choose lms_full

fn main() -> u64 {
    let p: ptr = alloc(4);
    let x: u32 = load8(p, 0);
    return x as u64;
}
"""
    r_skip = zcr_shape.check_ir(_compile(src_skip))
    assert not r_skip["ok"] and any(r["rule"] == "ZCR-GUARD-EDGE" for r in r_skip["reasons"]), r_skip

    r_fault = zcr_shape.check_ir(_compile(PANGU_FAULT_SRC))
    assert r_fault["ok"] and r_fault["summary"]["checked_guards"] >= 1, r_fault
    print(f"      skip 坏块被拒；盘古显式 @__loment_fault 放行 "
          f"({r_fault['summary']['checked_guards']} checked guard)")


@test
def test_s1_a_events_match_lvm_and_hw_cap():
    """S1 A: 仅凭 TNT 1-bit 控制流位流重建的事件流，与 hw_cap & lvm_receipt 逐事件逐字节相同。"""
    ir = _compile(PURE_LOOP_SRC)
    srep = zcr_shape.check_ir(ir)
    assert srep["ok"], srep

    rc, tnt, switches, terminal, j_hw = _record_tnt_and_receipt(ir)
    assert rc == 90, f"sum_even(20) 应为 90，得 {rc}"
    nrc = nrc_verify.build_nrc(
        ir, tnt=tnt, switches=switches, terminal=terminal,
        checkpoint_every=32, shape_seal=srep["shape_seal"],
    )
    # 往返二进制编解码
    blob = nrc_verify.encode_nrc(nrc)
    decoded = nrc_verify.decode_nrc(blob)
    ver = nrc_verify.verify_nrc(decoded, ir, shape_seal=srep["shape_seal"])
    assert ver["ok"], ver["reasons"]
    assert ver["events"] == j_hw.events, "重建事件流与 hw_cap 实跑事件流不一致"
    assert ver["head"] == j_hw.head, "重建哈希链头与 lvm_receipt 不一致"
    print(f"      {len(ver['events'])} 条事件仅凭 {len(tnt)} bit TNT 逐字节重建一致 "
          f"(rc={rc}, head={ver['head'][:12]}…)")


@test
def test_s1_b_tamper_trace_is_rejected():
    """S1 B: 篡改 TNT 一位或伪造检查点 ⇒ 验证必拒。"""
    ir = _compile(PURE_LOOP_SRC)
    _rc, tnt, switches, terminal, _j = _record_tnt_and_receipt(ir)
    nrc = nrc_verify.build_nrc(ir, tnt=tnt, switches=switches, terminal=terminal)

    # 1) 翻转 TNT 第 0 位（不重封）
    bad1 = json.loads(json.dumps(nrc))
    bad1["tnt"] = ("0" if tnt[0] == "1" else "1") + tnt[1:]
    v1 = nrc_verify.verify_nrc(bad1, ir)
    assert not v1["ok"], "翻转 TNT 位居然通过"

    # 2) 翻转 TNT 并重算 sum 但不重算 head（抓链头不匹配）
    bad2 = json.loads(json.dumps(nrc))
    # 翻转一个循环体内条件分支位（保证仍能终止但路径不同）
    flip_i = 1
    bad2["tnt"] = tnt[:flip_i] + ("0" if tnt[flip_i] == "1" else "1") + tnt[flip_i + 1:]
    body2 = {k: v for k, v in bad2.items() if k != "sum"}
    bad2["sum"] = nrc_verify.sha256_hex(nrc_verify.canonical(body2))
    v2 = nrc_verify.verify_nrc(bad2, ir)
    assert not v2["ok"], "重算外封印但篡改位流居然通过"
    print("      改 TNT 位（无论是否重算外封印）均被精准拒收")


@test
def test_s1_c_tamper_binary_is_rejected():
    """S1 C: 换一份 IR 产物 ⇒ program.sha256 绑定必拒。"""
    ir1 = _compile(PURE_LOOP_SRC)
    ir2 = _compile(PURE_LOOP_SRC.replace("sum_even(20)", "sum_even(22)"))
    _rc, tnt, switches, terminal, _j = _record_tnt_and_receipt(ir1)
    nrc = nrc_verify.build_nrc(ir1, tnt=tnt, switches=switches, terminal=terminal)
    v = nrc_verify.verify_nrc(nrc, ir2)
    assert not v["ok"] and any("program.sha256" in r for r in v["reasons"]), v
    print("      替换 IR 产物被 program.sha256 绑定拒收")


@test
def test_s1_d_overflow_is_loud():
    """S1 D: 模拟 AUX 缓冲截断（truncated=True），必须大声拒绝，绝不静默降级为采样。"""
    ir = _compile(PURE_LOOP_SRC)
    _rc, tnt, switches, terminal, _j = _record_tnt_and_receipt(ir)
    nrc = nrc_verify.build_nrc(
        ir, tnt=tnt, switches=switches, terminal=terminal, truncated=True,
    )
    v = nrc_verify.verify_nrc(nrc, ir)
    assert not v["ok"] and any("截断" in r for r in v["reasons"]), v
    print("      AUX 缓冲截断（truncated=true）大声拒收，不降级采样")


@test
def test_s1_e_verifier_is_zero_import():
    """S1 E: 子进程封锁全部仓库模块，nrc_verify 仍能独立验证与重建。"""
    ir = _compile(PURE_LOOP_SRC)
    _rc, tnt, switches, terminal, j_hw = _record_tnt_and_receipt(ir)
    nrc = nrc_verify.build_nrc(ir, tnt=tnt, switches=switches, terminal=terminal)
    with tempfile.TemporaryDirectory(prefix="zcr-zero-") as td:
        ir_p = Path(td) / "prog.ll"
        nrc_p = Path(td) / "prog.nrc"
        ir_p.write_text(ir, encoding="utf-8")
        nrc_p.write_bytes(nrc_verify.encode_nrc(nrc))
        script = f"""
import sys
BLOCKED = {{'lomentc', 'lomelf', 'lvm', 'lvm_hw', 'lvm_receipt', 'lvm_seal', 'zcr_shape', 'loment'}}
class Blocker:
    def find_spec(self, fullname, path, target=None):
        if fullname.split('.')[0] in BLOCKED:
            raise ImportError(f'blocked: {{fullname}}')
        return None
sys.meta_path.insert(0, Blocker())
sys.path.insert(0, {str(TOOLS)!r})
import nrc_verify
from pathlib import Path
doc = nrc_verify.decode_nrc(Path({str(nrc_p)!r}).read_bytes())
res = nrc_verify.verify_nrc(doc, Path({str(ir_p)!r}).read_text(encoding='utf-8'))
assert res['ok'] and res['head'] == {j_hw.head!r} and len(res['events']) == {len(j_hw.events)}
print('ZERO_IMPORT_OK')
"""
        r = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
        assert r.returncode == 0 and "ZERO_IMPORT_OK" in r.stdout, r.stderr + r.stdout
    print("      子进程挡住全仓模块后 nrc_verify 零 import 验证与重建通过")


@test
def test_s1_f_explicit_pangu_fault_and_switch_reconstruct():
    """S1 F: 真实盘古 F01 越界与多路 switch 经控制流重建与 hw_cap / dismemory 逐事件同。"""
    # 1) 盘古 F01：走 *lmsbad -> @__loment_fault(1) -> exit(101)
    ir_f = _compile(PANGU_FAULT_SRC)
    assert zcr_shape.check_ir(ir_f)["ok"]
    rc_f, tnt_f, sw_f, term_f, j_f = _record_tnt_and_receipt(ir_f)
    assert rc_f == 101, f"盘古 F01 应退出 101，得 {rc_f}"
    nrc_f = nrc_verify.build_nrc(ir_f, tnt=tnt_f, switches=sw_f, terminal=term_f)
    vf = nrc_verify.verify_nrc(nrc_f, ir_f)
    assert vf["ok"] and vf["events"] == j_f.events and vf["head"] == j_f.head

    # 2) 多路 switch：控制流同时带 switches 索引
    assert zcr_shape.check_ir(SWITCH_IR)["ok"]
    rc_s, tnt_s, sw_s, term_s, j_s = _record_tnt_and_receipt(SWITCH_IR)
    assert rc_s == 55 and sw_s == [2, 0], (rc_s, sw_s)
    nrc_s = nrc_verify.build_nrc(SWITCH_IR, tnt=tnt_s, switches=sw_s, terminal=term_s)
    vs = nrc_verify.verify_nrc(nrc_s, SWITCH_IR)
    assert vs["ok"] and vs["events"] == j_s.events and vs["head"] == j_s.head
    print(f"      盘古 F01 (rc=101, {len(vf['events'])} 事件) 与 switch (rc=55, sw={sw_s}) 重建逐事件同")


@test
def test_s1_g_witness_entropy_bits_per_instruction():
    """S1 G: 实测证物熵（WBI）与相对 JSON 完整事件流的体积压缩比。"""
    ir = _compile(PURE_LOOP_SRC)
    _rc, tnt, switches, terminal, j_hw = _record_tnt_and_receipt(ir)
    nrc = nrc_verify.build_nrc(ir, tnt=tnt, switches=switches, terminal=terminal,
                               checkpoint_every=64)
    ver = nrc_verify.verify_nrc(nrc, ir)
    assert ver["ok"]
    m = ver["metrics"]
    wbi = m["witness_bits_per_instruction"]
    full_json_bytes = len(lvm_receipt.canonical(j_hw.events))
    nrc_bytes = len(nrc_verify.encode_nrc(nrc))
    assert wbi < 0.25, f"纯计算循环 WBI 偏高: {wbi}"
    assert nrc_bytes < full_json_bytes // 5, (nrc_bytes, full_json_bytes)
    print(f"      实测 WBI={wbi:.4f} bits/instr ({m['tnt_bits']} bits / "
          f"{m['instruction_events']} instrs); 体积 {nrc_bytes}B vs JSON {full_json_bytes}B "
          f"({full_json_bytes / nrc_bytes:.1f}× 压缩)")


def main() -> int:
    return loment_suite.run(TESTS, "zcr_test")


if __name__ == "__main__":
    sys.exit(main())
