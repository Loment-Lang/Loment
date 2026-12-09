#!/usr/bin/env python3
"""pangu_walls.py — `docs/359` §6 六堵墙定量账本（H1–H6）与 `docs/376` C7–C9 独立差分语料。

把此前只写在研究稿里的六条硬件墙判据落成机械可复算的定量账本：
  * **H1（影子内存账）**：核算 1:8 影子表 + 16B 红区相对 Loment 64 KiB 堆 arena 的确定性内存增量；
  * **H2（边界检查指令数账）**：对比无守卫 / `lms_guard` / `lms_pangu_true` / `dismemory`
    的确定性 IR 指令数与动态执行事件数（严守 `docs/226`：不用墙钟比值当门禁）；
  * **H3（解码器/验证器体量预算账）**：统计全部零 import 解码器与验证器的真实行数/字节数并核对上限；
  * **H4（本机硬件原语诚实探测）**：检测本机是否具备 CHERI / ARM MTE / Intel PT / `iverilog`，
    缺席一律记 `status="skipped"` + 明确理由，绝不伪造通过；
  * **H5（`docs/358` C1–C10 × `docs/359` W1–W6 × `docs/390`/`391` 覆盖矩阵）**：机械核对每条
    声明都对应 `tools/ci.py` 已登记的真实门禁套件；
  * **H6（公理入封印地板）**：核对 `lvm_seal` 封印里明确点名 `W6.host_cpu` / `W6.cheri_silicon` 公理。
  * **C7–C9（独立差分语料，`docs/376` §6）**：零 import 独立语义 oracle（`lvm_hw`）与参考解释器
    （`lvm`）及 `PANGU-PH1` 硬件仿真器在内容寻址语料 + 自指变异样本上的零分歧差分对账。
"""
from __future__ import annotations

import hashlib
import json
import platform
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"

LOMENT_ARENA_BYTES = 64 * 1024

#: 零 import 解码器与独立验证器各自的字节预算上限（`docs/359` H3 / `docs/358` C2）
VERIFIER_BUDGETS: dict[str, int] = {
    "tools/lvm_seal.py": 128 * 1024,
    "tools/lvm_receipt.py": 128 * 1024,
    "tools/nrc_verify.py": 64 * 1024,
    "tools/zcr_shape.py": 64 * 1024,
    "tools/trust_kernel.py": 128 * 1024,
    "tools/trust_kernel_l0_alt.py": 128 * 1024,
    "tools/lvm_hw.py": 128 * 1024,
    "tools/pangu_genesis.py": 64 * 1024,
    "tools/epistemic_substrate.py": 64 * 1024,
    "tools/pangu_hw.py": 128 * 1024,
    "tools/pangu_rtl.py": 128 * 1024,
    "tools/pangu_walls.py": 64 * 1024,
    "tools/pangu_ai.py": 64 * 1024,
    "tools/pangu_perf.py": 128 * 1024,
    "loment/tools/lomreceipt.lomt": 32 * 1024,
    "loment/tools/lompangu.lomt": 128 * 1024,
}


def canonical_bytes(obj: object) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def h1_shadow_memory_ledger(arena_bytes: int = LOMENT_ARENA_BYTES,
                            alloc_count: int = 64,
                            redzone_bytes: int = 16) -> dict:
    """H1: 影子内存（1:8 + 每分配两侧红区）相对 64 KiB arena 的精确增量账。"""
    shadow_bytes = arena_bytes // 8
    redzone_total = alloc_count * redzone_bytes * 2
    overhead_bytes = shadow_bytes + redzone_total
    return {
        "arena_bytes": arena_bytes,
        "shadow_ratio": "1:8",
        "shadow_bytes": shadow_bytes,
        "alloc_count": alloc_count,
        "redzone_bytes_each_side": redzone_bytes,
        "redzone_total_bytes": redzone_total,
        "total_overhead_bytes": overhead_bytes,
        "overhead_pct_of_arena": round(100.0 * overhead_bytes / arena_bytes, 2),
        "exceeds_no_runtime_zero_state": overhead_bytes > 0,
    }


def h2_bounds_check_instruction_ledger() -> dict:
    """H2: 同一源程序在三档下的确定性 IR 指令数与动态事件数（不拿墙钟比值当门禁）。"""
    sys.path.insert(0, str(TOOLS))
    import lomentc  # noqa: PLC0415
    import lvm_hw  # noqa: PLC0415
    import lvm_receipt  # noqa: PLC0415

    templates = {
        "unguarded": """module h2_probe
choose runtime
choose lvm_dismemory_true
choose close lms_guard
fn main() -> u64 {
    let p: ptr = alloc(8);
    store8(p, 0, 11);
    store8(p, 1, 31);
    let s: u32 = load8(p, 0) + load8(p, 1);
    return s as u64;
}
""",
        "lms_guard_skip": """module h2_probe
choose runtime
choose lvm_dismemory_true
choose lms_full
fn main() -> u64 {
    let p: ptr = alloc(8);
    store8(p, 0, 11);
    store8(p, 1, 31);
    let s: u32 = load8(p, 0) + load8(p, 1);
    return s as u64;
}
""",
        "lms_pangu_fault": """module h2_probe
choose runtime
choose lvm_dismemory_true
choose lms_full
set choose lms_pangu_true {}
choose lms_pangu_true
fn main() -> u64 {
    let p: ptr = alloc(8);
    store8(p, 0, 11);
    store8(p, 1, 31);
    let s: u32 = load8(p, 0) + load8(p, 1);
    return s as u64;
}
""",
    }
    rows: dict[str, dict] = {}
    for name, src in templates.items():
        with tempfile.TemporaryDirectory(prefix="pangu-h2-") as td:
            f = Path(td) / "m.lomt"
            f.write_text(src, encoding="utf-8", newline="\n")
            mod = lomentc.load(f)
            deps = lomentc.resolve_deps(mod, ROOT, f.parent, entry=f)
            errs = lomentc.check(mod, deps=deps)
            if errs:
                raise RuntimeError(f"H2 compile failed ({name}): {errs[:2]}")
            ir = lomentc.emit_llvm(mod, ROOT, deps)
        ir_lines = [ln for ln in ir.splitlines()
                    if ln.strip() and not ln.strip().startswith(";")]
        j = lvm_receipt.Journal()
        rc = lvm_hw.run_ir(ir, journal=j)
        if not j.closed:
            j.exit(rc)
        rows[name] = {
            "rc": rc,
            "ir_noncomment_lines": len(ir_lines),
            "ir_bytes": len(ir.encode("utf-8")),
            "dynamic_events": len(j.events),
        }
    return {
        "variants": rows,
        "guard_event_delta": rows["lms_guard_skip"]["dynamic_events"] - rows["unguarded"]["dynamic_events"],
        "pangu_event_delta": rows["lms_pangu_fault"]["dynamic_events"] - rows["unguarded"]["dynamic_events"],
        "all_rc_equal": len({v["rc"] for v in rows.values()}) == 1,
    }


def h3_verifier_budget_ledger() -> dict:
    """H3: 盘点全部独立解码器/验证器文件行数与字节数并核对预算天花板。"""
    entries: list[dict] = []
    all_ok = True
    for rel, max_bytes in VERIFIER_BUDGETS.items():
        p = ROOT / rel
        if not p.is_file():
            entries.append({"path": rel, "exists": False, "ok": False, "max_bytes": max_bytes})
            all_ok = False
            continue
        raw = p.read_bytes()
        lines = len(raw.decode("utf-8").splitlines())
        ok = len(raw) <= max_bytes
        if not ok:
            all_ok = False
        entries.append({
            "path": rel,
            "exists": True,
            "lines": lines,
            "bytes": len(raw),
            "max_bytes": max_bytes,
            "ok": ok,
        })
    return {
        "ok": all_ok,
        "total_bytes": sum(e.get("bytes", 0) for e in entries),
        "total_lines": sum(e.get("lines", 0) for e in entries),
        "entries": entries,
    }


def h4_detect_host_hw_features() -> dict:
    """H4: 诚实探测本机是否拥有 CHERI / ARM MTE / Intel PT / iverilog；无则标 skipped。"""
    arch = platform.machine().lower()
    sysname = platform.system().lower()
    pt_ok = False
    if sysname == "linux":
        pt_ok = Path("/sys/bus/event_source/devices/intel_pt").exists()
    cheri_ok = "cheri" in arch or "morello" in arch
    mte_ok = False
    if sysname == "linux" and Path("/proc/cpuinfo").exists():
        cpuinfo = Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="ignore")
        mte_ok = " mte" in cpuinfo.lower()
    iverilog_ok = shutil.which("iverilog") is not None

    def row(avail: bool, reason: str) -> dict:
        return {
            "available": avail,
            "status": "present" if avail else "skipped",
            "reason": "detected" if avail else reason,
        }

    return {
        "host": {"system": sysname, "machine": arch},
        "features": {
            "cheri_silicon": row(cheri_ok, "host CPU has no CHERI capability ISA"),
            "arm_mte": row(mte_ok, "host CPU has no ARM MTE hardware tags"),
            "intel_pt_aux": row(pt_ok, "no /sys/bus/event_source/devices/intel_pt on this host"),
            "iverilog_external": row(iverilog_ok, "iverilog not on PATH (built-in RTL sim used)"),
        },
    }


def h5_claim_coverage_matrix() -> dict:
    """H5: 核对 docs/358 C1–C10 × docs/359 W1–W6 × docs/390/391 全链路门禁覆盖。"""
    sys.path.insert(0, str(TOOLS))
    import ci  # noqa: PLC0415

    registered = set(ci.STATIC_CHECKS)
    mapping = {
        "C1_verify_without_compiler": "lvm_seal_test",
        "C2_verifier_budget_priced": "lvm_seal_test",
        "C3_site_completeness_lvm": "lvm_seal_test",
        "C4_proven_rule_refs": "lnotary_test",
        "C5_genesis_cap_attenuation": "pangu_genesis_test",
        "C6_genesis_tree_bounds": "lnotary_test",
        "C7_deterministic_derive_and_ckpt": "lvm_cp_test",
        "C8_independent_second_impl": "lvm_hw_test",
        "C9_no_runtime_fault_abi": "lms_bridge_test",
        "C10_seal_tamper_rejected": "notaryctf_test",
        "W1_zcr_shape_and_cfg_reconstruct": "zcr_test",
        "W2_W3_dismemory_and_ol_not_h": "ol_probe_test",
        "W4_W5_W6_post_hardware_quorum": "epistemic_substrate_test",
        "PH1_nextgen_silicon_and_rtl": "pangu_hw_test",
        "PH2_ai_and_perf_substrate": "pangu_part2_test",
    }
    missing = {k: v for k, v in mapping.items() if v not in registered}
    return {
        "ok": len(missing) == 0,
        "claims": len(mapping),
        "covered": len(mapping) - len(missing),
        "missing": missing,
        "mapping": mapping,
    }


def h6_check_seal_axioms() -> dict:
    """H6: 核对 lvm_seal 封印里明确写明硬件公理 W6.host_cpu / W6.cheri_silicon。"""
    sys.path.insert(0, str(TOOLS))
    import lvm_seal  # noqa: PLC0415

    probe = "define void @_start() {\nentry:\n  ret void\n}\n"
    s_sw = lvm_seal.build_seal(probe, "sw_cap")
    s_hw = lvm_seal.build_seal(probe, "hw_cap")
    sw_has_w6 = "W6.host_cpu" in s_sw["substrate"]["assumptions"]
    hw_has_w6 = "W6.cheri_silicon" in s_hw["substrate"]["assumptions"]
    return {
        "ok": sw_has_w6 and hw_has_w6,
        "sw_cap_assumptions": s_sw["substrate"]["assumptions"],
        "hw_cap_assumptions": s_hw["substrate"]["assumptions"],
    }


def c7_c8_c9_independent_differential() -> dict:
    """C7–C9 (`docs/376` §6): 独立零 import oracle 差分语料对账（3/4 引擎零分歧）。

    在同一批内容寻址的正常样本 + 变异故障样本上并行跑：
      * 引擎 1：`lvm`（参考解释器 `dismemory` / `sw_cap`）
      * 引擎 2：`lvm_hw`（零 import 硬件能力语义第二实现）
      * 引擎 3：`pangu_hw`（零 import PANGU-PH1 双平面硅片仿真器）
      * 引擎 4：`pangu_rtl`（零 import 可综合级 Verilog-2001 RTL 逐周期仿真器，覆盖全部纯 `¬H` 样本）
    """
    sys.path.insert(0, str(TOOLS))
    import lomentc  # noqa: PLC0415
    import lvm  # noqa: PLC0415
    import lvm_hw  # noqa: PLC0415
    import pangu_hw  # noqa: PLC0415
    import pangu_rtl  # noqa: PLC0415

    def _compile_src(src: str) -> str:
        with tempfile.TemporaryDirectory(prefix="pangu-diff-") as td:
            f = Path(td) / "m.lomt"
            f.write_text(src, encoding="utf-8", newline="\n")
            mod = lomentc.load(f)
            deps = lomentc.resolve_deps(mod, ROOT, f.parent, entry=f)
            errs = lomentc.check(mod, deps=deps)
            if errs:
                raise RuntimeError(f"diff corpus compile failed: {errs[:2]}")
            return lomentc.emit_llvm(mod, ROOT, deps)

    corpus: list[tuple[str, str, bool, bool]] = [
        # (name, ir_text, rtl_eligible, no_holding)
        (
            "sum_even_20",
            _compile_src("""module diff_even
choose no_runtime
choose lvm_dismemory_true
fn sum_even(n: u32) -> u32 {
    let i: u32 = 0;
    let acc: u32 = 0;
    while i < n {
        if (i & 1) == 0 { acc = acc + i; }
        i = i + 1;
    }
    return acc;
}
fn _start() {
    let r: u32 = sum_even(20);
    syscall4(60, r as u64, 0, 0);
}
"""),
            True,
            True,
        ),
        (
            "array_sum_4",
            _compile_src("""module diff_arr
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
"""),
            True,
            True,
        ),
        (
            "pure_start_branch",
            """; loment-memory: dismemory
define void @_start() {
entry:
  %a = alloca [4 x i32]
  %p0 = getelementptr [4 x i32], ptr %a, i32 0, i32 0
  store i32 10, ptr %p0
  %p1 = getelementptr [4 x i32], ptr %a, i32 0, i32 1
  store i32 32, ptr %p1
  %x = load i32, ptr %p0
  %y = load i32, ptr %p1
  %s = add i32 %x, %y
  %ok = icmp eq i32 %s, 42
  br i1 %ok, label %good, label %bad
good:
  ret void
bad:
  ret void
}
""",
            True,
            True,
        ),
        (
            "mut_f01_oob_gep",
            """; loment-memory: dismemory
define void @_start() {
entry:
  %a = alloca [4 x i8]
  %p = getelementptr [4 x i8], ptr %a, i32 0, i32 4
  store i8 7, ptr %p
  ret void
}
""",
            False,
            True,
        ),
        (
            "mut_f04_ptrtoint",
            """; loment-memory: dismemory
define void @_start() {
entry:
  %a = alloca i32
  %n = ptrtoint ptr %a to i64
  ret void
}
""",
            False,
            True,
        ),
        (
            "mut_f04_holding_not_h",
            """; loment-memory: dismemory
define void @_start() {
entry:
  %arr = alloca [2 x ptr]
  %x = alloca i32
  %slot = getelementptr [2 x ptr], ptr %arr, i32 0, i32 0
  store ptr %x, ptr %slot
  ret void
}
""",
            False,
            True,
        ),
    ]

    class _TntJournal:
        def __init__(self) -> None:
            self.tnt: list[int] = []
            self.fault_code: int | None = None

        def branch(self, taken: bool) -> None:
            self.tnt.append(1 if taken else 0)

        def fault(self, kind: int, *_args) -> None:
            self.fault_code = int(kind)

        def __getattr__(self, _name: str):
            return lambda *_a, **_kw: None

    import contextlib  # noqa: PLC0415
    import io  # noqa: PLC0415

    cases: list[dict] = []
    divergences = 0
    for name, ir_text, rtl_ok, no_holding in corpus:
        j_hw = _TntJournal()
        rc_hw = lvm_hw.run_ir(ir_text, journal=j_hw, no_holding=no_holding)
        ph1 = pangu_hw.run_dual_plane_silicon(ir_text, no_holding=no_holding)
        ph1_tnt = [int(c) for c in ph1["tnt_bits"]]

        # 引擎 1（lvm）：对不依赖 `¬H` 专属拒绝的样本完整四方对账
        rc_lvm: int | None = None
        if name != "mut_f04_holding_not_h":
            with contextlib.redirect_stderr(io.StringIO()):
                rc_lvm = lvm.run_ir(ir_text, io.BytesIO())

        rtl_row = None
        rtl_match = True
        if rtl_ok:
            art = pangu_rtl.compile_ir_to_verilog_rtl(ir_text)
            sim = pangu_rtl.simulate_verilog_rtl(art["verilog"], eg_quorum_ok=True)
            rtl_match = (sim["eg_committed"] and sim["eg_rc_out"] == rc_hw and sim["tnt_bits"] == j_hw.tnt)
            rtl_row = {"rc": sim["eg_rc_out"], "cycles": sim["cycles"], "tnt_len": len(sim["tnt_bits"])}

        same = (rc_hw == ph1["rc"] and j_hw.tnt == ph1_tnt and rtl_match
                and (rc_lvm is None or rc_lvm == rc_hw))
        if not same:
            divergences += 1
        cases.append({
            "name": name,
            "rc_lvm": rc_lvm,
            "rc_hw_cap": rc_hw,
            "rc_ph1": ph1["rc"],
            "rtl": rtl_row,
            "tnt_len": len(j_hw.tnt),
            "agreed": same,
        })

    corpus_sha = sha256_hex(canonical_bytes([(n, ir) for n, ir, _, _ in corpus]))
    return {
        "ok": divergences == 0,
        "corpus_count": len(cases),
        "divergences": divergences,
        "corpus_sha256": corpus_sha,
        "cases": cases,
    }


def build_full_wall_ledger() -> dict:
    doc = {
        "schema": 1,
        "H1_shadow_memory": h1_shadow_memory_ledger(),
        "H2_bounds_check_ir": h2_bounds_check_instruction_ledger(),
        "H3_verifier_budgets": h3_verifier_budget_ledger(),
        "H4_host_hw_probe": h4_detect_host_hw_features(),
        "H5_claim_matrix": h5_claim_coverage_matrix(),
        "H6_seal_axioms": h6_check_seal_axioms(),
        "C7_C8_C9_differential": c7_c8_c9_independent_differential(),
    }
    doc["seal"] = sha256_hex(canonical_bytes(doc))
    return doc
