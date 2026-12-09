#!/usr/bin/env python3
"""pangu_part2_test.py — 盘古计划 Part II（面向人工智能与性能优化）+ Part I/II 自举孪生 26 条先红判据（`docs/392`）。

零 skip，Windows 与 Linux CI 同跑：
  1–14 : O1–O4 确定性加速 / A1 物理分体张量+Freivalds / A2 AI 代理牢笼 / 独立性与 CLI
  15–18: Part I + Part II 自举编译器 `stage1 == lomentc` 同 IR + 原生 PE/ELF 孪生同答
  19–22: Phase 2B（A3 因果注意力+KV链 / O5 2:4 稀疏 / O6 4路并行 MAC RTL / 双边一致）
  23   : `test_a4_full_transformer_block_dual_plane_and_faults` — A4 完整微型 Transformer 块（RMSNorm+多头注意力+FFN）与 3 类层故障
  24   : `test_o7_multicore_movebank_schedule_invariant_dag_and_race_trap` — O7 后一致性多核 MoveBank 0-MESI 提速、3 调度同根与 F09 竞争拦截
  25   : `test_o8_open_eda_harness_and_testbench_generation` — O8 开源 EDA（`iverilog`/`yosys`）诚实探针与自检 testbench 导出
  26   : `test_selfhost_phase2c_transformer_and_movebank_matches_python` — `stage1` 原生 `lompangu` 二进制在 A4/O7 及 CLI 上与 Python 逐位一致

用法: python tools/pangu_part2_test.py
"""
from __future__ import annotations

import contextlib
import io
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import epistemic_substrate_test as EST  # noqa: E402
import loment_dist  # noqa: E402
import loment_suite  # noqa: E402
import lomentc  # noqa: E402
import lomelf  # noqa: E402
import lvm  # noqa: E402
import lvm_hw  # noqa: E402
import lvm_receipt  # noqa: E402
import pangu_ai as AI  # noqa: E402
import pangu_hw as PH  # noqa: E402
import pangu_hw_test as P1T  # noqa: E402
import pangu_perf as PF  # noqa: E402
import pangu_rtl as RTL  # noqa: E402
import pangu_walls as PW  # noqa: E402
import zcr_shape as ZS  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
TESTS: list = []


def test(fn):
    TESTS.append(fn)
    return fn


def _compile(src: str) -> str:
    with tempfile.TemporaryDirectory(prefix="pangu2-") as td:
        src_file = Path(td) / "unit.lomt"
        src_file.write_text(src, encoding="utf-8", newline="\n")
        unit = lomentc.load(src_file)
        resolved = lomentc.resolve_deps(unit, ROOT, src_file.parent, entry=src_file)
        diags = lomentc.check(unit, deps=resolved)
        assert not diags, f"compile failed: {diags[:3]}"
        return lomentc.emit_llvm(unit, ROOT, resolved)


SUM_EVEN_SRC = P1T.SUM_EVEN_SRC
ARRAY_SUM_SRC = P1T.ARRAY_SUM_SRC
PURE_START_IR = EST.PURE_START_IR


@test
def test_o1_superblock_zero_dynamic_decode_and_exact_twin():
    """O1: 预解码超级块零动态解码、派发压降 >3×，结果与 TNT 与参考实现逐位一致。"""
    for src, expect_rc in ((SUM_EVEN_SRC, 90), (ARRAY_SUM_SRC, 42)):
        ir = _compile(src)
        ph1 = PH.run_dual_plane_silicon(ir, no_holding=True)
        ph2 = PF.run_ph2_fast(ir, chunk_size=32)
        c = ph2["counters"]
        assert ph2["rc"] == ph1["rc"] == expect_rc
        assert ph2["tnt_bits"] == [int(x) for x in ph1["tnt_bits"]]
        assert c["dynamic_decodes"] == 0
        assert c["static_decodes"] > 0
        assert c["dispatch_reduction_ratio"] >= 3.5, c


@test
def test_o2_batched_merkle_witness_cuts_hashes_and_catches_tamper():
    """O2: 分块默克尔证物将 SHA-256 次数压缩 >10×，且篡改任意块内单个事件必改默克尔根。"""
    ir = _compile(SUM_EVEN_SRC)
    ph2 = PF.run_ph2_fast(ir, chunk_size=32)
    c = ph2["counters"]
    assert c["hash_reduction_ratio"] >= 10.0, c
    assert c["hash_calls"] < c["naive_ph1_hash_calls"]

    # 直接先红测试：两条 70 事件流仅改第 37 条事件，默克尔根必须不同
    w1 = PF.BatchedMerkleWitness(chunk_size=16)
    w2 = PF.BatchedMerkleWitness(chunk_size=16)
    for k in range(70):
        w1.record_event(f"f:b#{k}", "add")
        w2.record_event(f"f:b#{k}", "sub" if k == 37 else "add")
    assert w1.finalize_root() != w2.finalize_root()
    assert w1.hash_calls < 20  # 远低于朴素 71 次哈希


@test
def test_o3_pipelined_dual_plane_overlap_and_fault_squash():
    """O3: 双平面纪元流水重叠确定性提速，同时 0 泄漏拦截勘误翻转与木马走私副作用。"""
    ir = _compile(SUM_EVEN_SRC)
    ok = PF.run_pipelined_dual_plane(ir, epoch_size=32)
    assert ok["ok"] and ok["rc"] == 90
    assert ok["pipelined_cycles"] < ok["serial_cycles"]
    assert ok["pipeline_speedup"] >= 1.7, ok

    for fault in ("errata_alu_flip", "trojan_smuggle_effect"):
        bad = PF.run_pipelined_dual_plane(ir, epoch_size=32, fault_inject=fault)
        assert not bad["ok"]
        assert bad["committed_effects"] == []
        assert bad["squashed_effects"] >= 1


@test
def test_o4_alias_free_collapsed_rtl_beats_baseline_3x_five_way_twin():
    """O4: `¬H` 无别名周期折叠 Verilog-2001 RTL 提速 ≥3.5×，且五重孪生逐位同答。"""
    def _make_tnt_sink():
        bits: list[int] = []
        sink = type("_Sink", (), {"bits": bits, "branch": staticmethod(lambda t: bits.append(int(bool(t)))),
                                  "__getattr__": lambda _s, _k: (lambda *_a, **_kw: None)})()
        return sink, bits

    cases = [
        ("sum_even_20", _compile(SUM_EVEN_SRC), 90, 3.5),
        ("array_sum_4", _compile(ARRAY_SUM_SRC), 42, 3.5),
        ("pure_start", PURE_START_IR, 0, 1.5),
    ]
    for name, ir, expect_rc, min_speedup in cases:
        with contextlib.redirect_stderr(io.StringIO()):
            rc_lvm = lvm.run_ir(ir, io.BytesIO())
        j_hw, hw_tnt = _make_tnt_sink()
        rc_hw = lvm_hw.run_ir(ir, journal=j_hw, no_holding=True)
        ph1 = PH.run_dual_plane_silicon(ir, no_holding=True)
        r_base = RTL.compile_ir_to_verilog_rtl(ir)
        s_base = RTL.simulate_verilog_rtl(r_base["verilog"], eg_quorum_ok=True)
        r_opt = PF.compile_ir_to_collapsed_verilog_rtl(ir)
        s_opt = RTL.simulate_verilog_rtl(r_opt["verilog"], eg_quorum_ok=True)
        lint = RTL.lint_verilog_isolation(r_opt["verilog"])

        assert lint["ok"], f"{name} lint failed: {lint}"
        assert rc_lvm == rc_hw == ph1["rc"] == s_base["eg_rc_out"] == s_opt["eg_rc_out"] == expect_rc
        assert hw_tnt == [int(c) for c in ph1["tnt_bits"]] == s_base["tnt_bits"] == s_opt["tnt_bits"]
        assert r_opt["state_count"] < r_base["state_count"]
        speedup = s_base["cycles"] / max(1, s_opt["cycles"])
        assert speedup >= min_speedup, f"{name}: speedup {speedup:.2f}x < {min_speedup}x"


@test
def test_o4_collapsed_rtl_backpressure_effect_gate_and_oob_fault():
    """O4: 周期折叠 RTL 在反压停拍下 0 丢位，效果闸门锁死/清零引脚，数组越界报 fault_code=1。"""
    r_opt = PF.compile_ir_to_collapsed_verilog_rtl(_compile(SUM_EVEN_SRC))
    v = r_opt["verilog"]
    base = RTL.simulate_verilog_rtl(v, eg_quorum_ok=True, fifo_stall_every=0)
    stalled = RTL.simulate_verilog_rtl(v, eg_quorum_ok=True, fifo_stall_every=3)
    assert stalled["eg_committed"] and stalled["eg_rc_out"] == 90
    assert stalled["stall_cycles"] > 0
    assert stalled["cycles"] == base["cycles"] + stalled["stall_cycles"]
    assert stalled["tnt_bits"] == base["tnt_bits"]

    held = RTL.simulate_verilog_rtl(v, eg_quorum_ok=False, eg_squash=False)
    assert held["eg_ready"] and held["eg_rc_buf"] == 90 and held["eg_rc_out"] == 0 and not held["eg_committed"]

    sq = RTL.simulate_verilog_rtl(v, eg_quorum_ok=False, eg_squash=True)
    assert sq["eg_squashed"] and sq["eg_rc_buf"] == 0 and sq["eg_rc_out"] == 0 and not sq["eg_committed"]

    oob_ir = """; loment-memory: dismemory
define i64 @main() {
entry:
  %buf = alloca [8 x i32]
  %k = add i32 6, 4
  %slot = getelementptr inbounds [8 x i32], ptr %buf, i32 0, i32 %k
  store i32 123, ptr %slot
  ret i64 0
}
"""
    r_oob = PF.compile_ir_to_collapsed_verilog_rtl(oob_ir)
    s_oob = RTL.simulate_verilog_rtl(r_oob["verilog"], eg_quorum_ok=True)
    assert s_oob["done"] and s_oob["fault_code"] == 1 and not s_oob["eg_committed"] and s_oob["eg_rc_out"] == 0


@test
def test_o4_collapsed_rtl_rejects_addr_algebra_and_holding():
    """O4: 周期折叠 RTL 编译器编译期强拒 ptrtoint、alloca/store ptr、I/O syscall 与递归。"""
    bad_irs = [
        "define i64 @main() {\nentry:\n  %a = alloca i32\n  %n = ptrtoint ptr %a to i64\n  ret i64 %n\n}\n",
        "define i64 @main() {\nentry:\n  %s = alloca ptr\n  ret i64 0\n}\n",
        'define void @_start() {\nentry:\n  %w = call i64 asm sideeffect "syscall", ""(i64 1, i64 1, i64 0, i64 1)\n  ret void\n}\n',
        "define i32 @rec(i32 %x) {\nentry:\n  %r = call i32 @rec(i32 %x)\n  ret i32 %r\n}\n",
    ]
    for bad in bad_irs:
        caught = False
        try:
            PF.compile_ir_to_collapsed_verilog_rtl(bad)
        except ValueError:
            caught = True
        assert caught, f"O4 RTL must reject: {bad[:60]}"


@test
def test_a1_tensor_bank_isolation_and_weight_immutability():
    """A1: 只读权重分体拒写且校验内容哈希密封；私有 KV-Cache 分体阻断跨租户读写（F08）。"""
    w = AI.TensorBank("w0", domain_id=-1, rows=2, cols=2, perms="R", data=[[1, 2], [3, 4]])
    caught_mut = False
    try:
        w.write_cell(1, 0, 0, 99)
    except AI.AIFault as flt:
        caught_mut = (flt.kind == AI.F04_IMMUTABLE_OR_BOUNDARY)
    assert caught_mut

    # 模拟 DMA 直接物理改写权重 SRAM ⇒ 读取即 F04
    w.data[1][1] ^= 1
    caught_tamper = False
    try:
        w.read_matrix(1)
    except AI.AIFault as flt:
        caught_tamper = (flt.kind == AI.F04_IMMUTABLE_OR_BOUNDARY)
    assert caught_tamper

    kv = AI.TensorBank("kv_t1", domain_id=1, rows=2, cols=2, perms="RW", data=[[5, 6], [7, 8]])
    caught_cross = False
    try:
        kv.read_matrix(caller_domain=2)
    except AI.AIFault as flt:
        caught_cross = (flt.kind == AI.F08_TENANT_DOMAIN)
    assert caught_cross


@test
def test_a1_freivalds_asymptotic_mac_reduction_and_determinism():
    """A1: Freivalds $O(n^2)$ 确定性压降验证乘加数（随矩阵阶数 N 线性增长）且跨次运行逐位确定。"""
    ratios = []
    for n in (16, 24, 32):
        r1 = AI.run_ai_tensor_dual_plane(n=n, seed=77, rounds=2)
        r2 = AI.run_ai_tensor_dual_plane(n=n, seed=77, rounds=2)
        assert r1["ok"] and r1["commit_seal"] == r2["commit_seal"]
        assert r1["freivalds_verifier_macs"] < r1["naive_verifier_macs"]
        ratios.append(r1["mac_reduction_ratio"])
    assert ratios[0] < ratios[1] < ratios[2], f"expected monotonic scaling: {ratios}"
    assert ratios[2] >= 5.0, ratios


@test
def test_a1_freivalds_catches_every_single_element_sdc_and_all_ai_attacks():
    """A1: 全正向量单元素 1-LSB SDC 100% 必抓（覆盖多位置）+ 4 类 AI 硅片攻击全 0 泄漏。"""
    n = 16
    a = AI.make_deterministic_matrix(n, n, seed=11)
    b = AI.make_deterministic_matrix(n, n, seed=12)
    c_raw, c_q16, _ = AI.matmul_q16_exact(a, b)
    for pos in ((0, 0), (0, n - 1), (n // 2, n // 2), (n - 1, n - 1)):
        bad_raw = [list(row) for row in c_raw]
        bad_q16 = [list(row) for row in c_q16]
        bad_raw[pos[0]][pos[1]] ^= 1
        bad_q16[pos[0]][pos[1]] = bad_raw[pos[0]][pos[1]] >> AI.Q_BITS
        chk = AI.verify_matmul_freivalds(a, b, bad_raw, bad_q16, seed_bytes=b"sdc-sweep", rounds=1)
        assert not chk["ok"] and pos[0] in chk["bad_rows"], f"missed 1-LSB SDC at {pos}"

    for atk in ("sdc_single_bitflip", "trojan_bias_drift", "weight_tamper", "kv_cross_tenant_read"):
        res = AI.run_ai_tensor_dual_plane(n=16, rounds=2, fault_inject=atk)
        assert not res["ok"] and res["committed_output"] is None and res["squashed_effects"] == 1


@test
def test_a1_tensor_mac_verilog_rtl_lint_sim_and_effect_gate():
    """A1: 物理分体定点向量点积 MAC Verilog-2001 RTL 通过隔离审查、逐拍同答、反压 0 丢位与效果闸门。"""
    art = AI.compile_tensor_mac_verilog_rtl([3, 5, 7, 11], [2, 4, 6, 8])
    assert art["expected_rc"] == 156
    assert RTL.lint_verilog_isolation(art["verilog"])["ok"]

    sim = RTL.simulate_verilog_rtl(art["verilog"], eg_quorum_ok=True)
    assert sim["eg_committed"] and sim["eg_rc_out"] == 156 and sim["done"]

    stalled = RTL.simulate_verilog_rtl(art["verilog"], eg_quorum_ok=True, fifo_stall_every=2)
    assert stalled["eg_committed"] and stalled["eg_rc_out"] == 156
    assert stalled["stall_cycles"] > 0 and stalled["tnt_bits"] == sim["tnt_bits"]

    held = RTL.simulate_verilog_rtl(art["verilog"], eg_quorum_ok=False)
    assert held["eg_ready"] and held["eg_rc_buf"] == 156 and held["eg_rc_out"] == 0 and not held["eg_committed"]


@test
def test_a2_agent_cage_honest_commit_and_and_gate_attenuation():
    """A2: AI 代理牢笼诚实提交盖封；非严格派生硬件与门不可逆裁权；超深度/超预算报 F07。"""
    ok = AI.run_agent_cage_scenario("honest_summarize")
    assert ok["ok"] and len(ok["committed_effects"]) == 2 and len(ok["commit_seal"]) == 64

    cage = AI.AgentEpistemicCage(
        root_caps=AI.ACAP_COMPUTE | AI.ACAP_FS_READ | AI.ACAP_SPAWN,
        root_effects={"Compute.pure", "FS.read"},
        step_budget=500, token_budget=500, max_depth=1,
    )
    # 非严格模式：与门自动裁掉父域未拥有的写/网/密钥权能
    child = cage.spawn_subagent(
        "root", "c1", req_caps=AI.ACAP_ALL, req_effects={"Compute.pure", "FS.read", "Net.send"},
        step_budget=200, token_budget=200, strict=False,
    )
    assert (child.capmask & ~cage.domains["root"].capmask) == 0
    assert "Net.send" not in child.allowed_effects

    # 超最大嵌套深度 ⇒ F07
    caught_depth = False
    try:
        cage.spawn_subagent("c1", "c2", req_caps=AI.ACAP_COMPUTE, req_effects={"Compute.pure"},
                            step_budget=50, token_budget=50, strict=True)
    except AI.AIFault as flt:
        caught_depth = (flt.kind == AI.F07_CAP_OR_BUDGET)
    assert caught_depth


@test
def test_a2_agent_cage_blocks_all_five_adversarial_attacks():
    """A2: 5 类对抗 AI 代理攻击全部被牢笼当场清零，外部世界 0 副作用泄漏。"""
    for attack in (
        "prompt_injection_exfil",
        "subagent_escalation",
        "undeclared_syscall_smuggle",
        "budget_dos_loop",
        "dishonest_worker_forgery",
    ):
        res = AI.run_agent_cage_scenario(attack)
        assert not res["ok"], f"{attack} must be blocked"
        assert res["committed_effects"] == [], f"{attack} leaked effects!"
        assert res["squashed_effects"] >= 1
        assert res["reasons"]


@test
def test_a2_agent_cage_taint_firewall_blocks_untrusted_fs_write():
    """A2: 即便代理持有合法 FS.write 能力与效应行，来自外部不可信输入的污点路径仍被 1-bit 污点防火墙拦截。"""
    cage = AI.AgentEpistemicCage(
        root_caps=AI.ACAP_COMPUTE | AI.ACAP_FS_WRITE,
        root_effects={"Compute.pure", "FS.write"},
    )
    h = "a" * 64
    res = cage.evaluate_proposal(
        "root",
        generated_code="fn save() -> u64 { return 0; }",
        proposed_effects=[
            AI.ProposedEffect(
                "FS.write",
                target=AI.TaintedValue("../../.ssh/authorized_keys", untrusted=True, origin="untrusted_prompt"),
                payload=AI.TaintedValue("ssh-rsa ...", untrusted=False, origin="policy"),
            )
        ],
        steps_claimed=10, tokens_used=10, prover_digest=h, independent_verifier_digest=h,
    )
    assert not res["ok"] and res["committed_effects"] == []
    assert any("F04_TAINT" in r for r in res["reasons"])


@test
def test_part2_cli_and_zero_import_independence():
    """零 top-level 仓库 import 独立性 + H3 全部验证器预算 + `loment pangu` 四条 Part II CLI 冒烟。"""
    # 1) 独立性探针：子进程封禁仓库模块，pangu_ai 与 pangu_perf 必须照常导入并运行
    probe = (
        "import sys\n"
        f"sys.path.insert(0, r'{ROOT / 'tools'}')\n"
        "for m in ('lvm', 'lvm_hw', 'lomentc', 'pangu_hw', 'pangu_rtl'):\n"
        "    sys.modules[m] = None\n"
        "import pangu_ai, pangu_perf\n"
        "assert pangu_ai.run_ai_tensor_dual_plane(n=8, rounds=1)['ok']\n"
        "assert pangu_perf.run_ph2_fast('define void @_start() {\\nentry:\\n ret void\\n}\\n')['rc'] == 0\n"
    )
    r_ind = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True)
    assert r_ind.returncode == 0, r_ind.stderr

    # 2) H3 预算账本全通过（含 Part II 新增两模块）
    h3 = PW.h3_verifier_budget_ledger()
    assert h3["ok"], [e for e in h3["entries"] if not e.get("ok")]
    assert len(h3["entries"]) >= 15

    # 3) 4 条 Part II CLI 子命令冒烟
    cli = str(ROOT / "tools" / "loment.py")
    with tempfile.TemporaryDirectory(prefix="p2-cli-") as td:
        ir_p = Path(td) / "demo.ll"
        ir_p.write_text(_compile(SUM_EVEN_SRC), encoding="utf-8", newline="\n")

        c1 = subprocess.run([sys.executable, cli, "pangu", "perf", str(ir_p)], capture_output=True, text=True)
        assert c1.returncode == 0 and "[PH2-PERF]" in c1.stdout and "rc=90" in c1.stdout, c1.stdout + c1.stderr

        v_out = Path(td) / "opt.v"
        c2 = subprocess.run([sys.executable, cli, "pangu", "opt-rtl", str(ir_p), "--out", str(v_out)],
                            capture_output=True, text=True)
        assert c2.returncode == 0 and "[PH2-OPT-RTL]" in c2.stdout and v_out.is_file(), c2.stdout + c2.stderr

        c3 = subprocess.run([sys.executable, cli, "pangu", "tensor", "--size", "16"], capture_output=True, text=True)
        assert c3.returncode == 0 and "[PH2-TENSOR] COMMIT" in c3.stdout, c3.stdout + c3.stderr

        c4 = subprocess.run([sys.executable, cli, "pangu", "tensor", "--size", "16", "--inject", "sdc_single_bitflip"],
                            capture_output=True, text=True)
        assert c4.returncode == 1 and "SQUASHED" in c4.stdout, c4.stdout + c4.stderr

        c5 = subprocess.run([sys.executable, cli, "pangu", "agent-cage", "--scenario", "honest_summarize"],
                            capture_output=True, text=True)
        assert c5.returncode == 0 and "[PH2-CAGE] COMMIT" in c5.stdout, c5.stdout + c5.stderr

        c6 = subprocess.run([sys.executable, cli, "pangu", "agent-cage", "--scenario", "prompt_injection_exfil"],
                            capture_output=True, text=True)
        assert c6.returncode == 1 and "[PH2-CAGE] SQUASHED" in c6.stdout, c6.stdout + c6.stderr


_STAGE1_DIR: tempfile.TemporaryDirectory | None = None
_STAGE1_BIN: Path | None = None


def _get_stage1() -> Path:
    """将自举种子 `selfhost_driver.ll` 编到本进程独占临时目录，避免并行门禁争抢共享 `stage1.exe`。"""
    global _STAGE1_DIR, _STAGE1_BIN
    if _STAGE1_BIN is not None and _STAGE1_BIN.is_file():
        return _STAGE1_BIN
    _STAGE1_DIR = tempfile.TemporaryDirectory(prefix="p2-stage1-")
    seed_ll = (ROOT / "loment" / "build" / "selfhost_driver.ll").read_text(encoding="utf-8")
    exe = Path(_STAGE1_DIR.name) / ("stage1.exe" if sys.platform == "win32" else "stage1")
    exe.write_bytes((lomelf.compile_pe(seed_ll) if sys.platform == "win32" else lomelf.compile_ll(seed_ll))[0])
    exe.chmod(0o755)
    _STAGE1_BIN = exe
    return exe


def _build_native_from_stage1(tool_name: str, out_dir: Path) -> tuple[Path, str]:
    """用自举种子链（stage1 -> lomelf）编出零 Python 原生 PE/ELF 可执行件。"""
    stage1 = _get_stage1()
    src = ROOT / "loment" / "tools" / tool_name
    ir = loment_dist.emit_ir(stage1, str(src), ".").read_text(encoding="utf-8")
    stem = src.stem
    exe = out_dir / (f"{stem}.exe" if sys.platform == "win32" else stem)
    exe.write_bytes((lomelf.compile_pe(ir) if sys.platform == "win32" else lomelf.compile_ll(ir))[0])
    exe.chmod(0o755)
    return exe, ir


@test
def test_selfhost_stage1_ir_byte_identical_to_lomentc():
    """自举编译器 `stage1` 与 Python `lomentc` 编译 `lompangu.lomt` & `lomreceipt.lomt` 逐字节同 IR。"""
    stage1 = _get_stage1()
    for name in ("lompangu.lomt", "lomreceipt.lomt"):
        p = ROOT / "loment" / "tools" / name
        mod = lomentc.load(p)
        deps = lomentc.resolve_deps(mod, ROOT, p.parent, entry=p)
        errs = lomentc.check(mod, deps=deps)
        assert not errs, f"{name} lomentc errs: {errs[:3]}"
        ir_py = lomentc.emit_llvm(mod, ROOT, deps)
        ir_s1 = loment_dist.emit_ir(stage1, str(p), ".").read_text(encoding="utf-8")
        assert ir_s1 == ir_py, f"{name}: stage1 IR ({len(ir_s1)}B) != lomentc IR ({len(ir_py)}B)"


@test
def test_selfhost_native_lomreceipt_matches_python_lvm_receipt():
    """Part I 自举孪生：`stage1` 编译的原生 `lomreceipt` 可执行件与 Python `lvm_receipt` 逐例同答。"""
    sample_ir = _compile(ARRAY_SUM_SRC)
    with tempfile.TemporaryDirectory(prefix="sh-rct-") as td:
        td_p = Path(td)
        exe, _ = _build_native_from_stage1("lomreceipt.lomt", td_p)
        rct = td_p / "good.rct"
        rc_emit = lvm_receipt.emit_stream(sample_ir, str(rct), substrate="hw_cap", argv=["array_sum"])
        assert rc_emit == 42
        good_raw = rct.read_bytes()
        tamper_p = td_p / "tamper.rct"
        tamper_p.write_bytes(good_raw.replace(b'"op":"add"', b'"op":"sub"', 1))
        trunc_p = td_p / "trunc.rct"
        trunc_p.write_bytes(good_raw[:good_raw.rfind(b'{"seal":')])

        for label, fp in (("valid", rct), ("tampered", tamper_p), ("truncated", trunc_p)):
            py_ok = bool(lvm_receipt.verify_stream(fp.read_bytes())["ok"])
            r = subprocess.run([str(exe), str(fp)], capture_output=True, text=True)
            na_ok = (r.returncode == 0 and r.stdout == "ok\n")
            assert na_ok == py_ok, f"native lomreceipt diverged on {label}: rc={r.returncode} out={r.stdout!r}"


@test
def test_selfhost_native_lompangu_part1_matches_python():
    """Part I 自举孪生：`stage1` 原生 `lompangu` 二进制与 Python Part I 全部 7 个核心引擎逐项同答。"""
    ir_sum = _compile(SUM_EVEN_SRC)
    with tempfile.TemporaryDirectory(prefix="sh-p1-") as td:
        td_p = Path(td)
        exe, _ = _build_native_from_stage1("lompangu.lomt", td_p)

        # 1) H1 shadow memory wall
        h1_py = PW.h1_shadow_memory_ledger(65536, 64, 16)
        r_h1 = subprocess.run([str(exe), "h1-wall", "65536", "64", "16"], capture_output=True, text=True)
        expect_h1 = (
            f"shadow={h1_py['shadow_bytes']} redzone={h1_py['redzone_total_bytes']} "
            f"total={h1_py['total_overhead_bytes']} exceeds={1 if h1_py['exceeds_no_runtime_zero_state'] else 0}\n"
        )
        assert r_h1.returncode == 0 and r_h1.stdout == expect_h1, (r_h1.stdout, expect_h1)

        # 2) S7 HISO timing non-interference (ph1 vs legacy)
        for mode, legacy in (("ph1", False), ("legacy", True)):
            ni_py = PH.verify_timing_noninterference(3, 11, shared_cache_legacy=legacy)
            r_ni = subprocess.run([str(exe), "noninterference", "3", "11", mode], capture_output=True, text=True)
            la = -1 if ni_py["run_a"]["leaked_index"] is None else ni_py["run_a"]["leaked_index"]
            lb = -1 if ni_py["run_b"]["leaked_index"] is None else ni_py["run_b"]["leaked_index"]
            expect_ni = (
                f"ok={1 if ni_py['noninterference_ok'] else 0} delta={ni_py['timing_delta_cycles']} "
                f"tot_a={ni_py['run_a']['total_probe_cycles']} tot_b={ni_py['run_b']['total_probe_cycles']} "
                f"leak_a={la} leak_b={lb}\n"
            )
            assert (r_ni.returncode == 0) == ni_py["noninterference_ok"]
            assert r_ni.stdout == expect_ni, (r_ni.stdout, expect_ni)

        # 3) S6 HGEN hardware AND-gate attenuation
        r_hg_ok = subprocess.run([str(exe), "hgen", "127", "3", "1024", "512", "1000", "500", "0", "4", "1"],
                                 capture_output=True, text=True)
        assert r_hg_ok.returncode == 0 and r_hg_ok.stdout == "ok child_mask=3\n"
        r_hg_and = subprocess.run([str(exe), "hgen", "35", "127", "1024", "256", "1000", "100", "0", "4", "0"],
                                  capture_output=True, text=True)
        assert r_hg_and.returncode == 0 and r_hg_and.stdout == "ok child_mask=35\n"
        r_hg_esc = subprocess.run([str(exe), "hgen", "33", "4", "1024", "128", "1000", "100", "0", "4", "1"],
                                  capture_output=True, text=True)
        assert r_hg_esc.returncode == 1 and r_hg_esc.stdout == "fault F07\n"

        # 4) S1 PH1-ISA 2-bit class counter
        ir_file = td_p / "sum_even.ll"
        ir_file.write_text(ir_sum, encoding="utf-8", newline="\n")
        cc_py = PH.compile_ir_to_ph1(ir_sum).class_counts
        r_isa = subprocess.run([str(exe), "ph1-isa", str(ir_file)], capture_output=True, text=True)
        assert r_isa.returncode == 0 and r_isa.stdout == f"c0={cc_py[0]} c1={cc_py[1]} c2={cc_py[2]} c3={cc_py[3]}\n"

        # 5) ZCR S0 static shape check (pure, exit-syscall allowed/disallowed, indirect call, select ptr)
        pure_f = td_p / "pure.ll"
        pure_f.write_text(PURE_START_IR, encoding="utf-8", newline="\n")
        ind_f = td_p / "ind.ll"
        ind_f.write_text("define void @f(ptr %fp) {\nentry:\n  call void %fp()\n  ret void\n}\n", encoding="utf-8", newline="\n")
        sel_f = td_p / "sel.ll"
        sel_f.write_text("define ptr @f(i1 %c, ptr %a, ptr %b) {\nentry:\n  %r = select i1 %c, ptr %a, ptr %b\n  ret ptr %r\n}\n",
                         encoding="utf-8", newline="\n")
        for fp, allow_exit in ((pure_f, False), (ir_file, False), (ir_file, True), (ind_f, False), (sel_f, False)):
            z_py = ZS.check_ir(fp.read_text(encoding="utf-8"), allow_exit_syscall=allow_exit)
            cmd = [str(exe), "zcr-shape", str(fp)] + (["--allow-exit-syscall"] if allow_exit else [])
            r_z = subprocess.run(cmd, capture_output=True, text=True)
            assert (r_z.returncode == 0) == z_py["ok"], (fp.name, allow_exit, z_py["ok"], r_z.returncode, r_z.stdout)

        # 6) S8 + O4 Verilog-2001 RTL isolation linter (clean + 4 tampered files)
        v_base = RTL.compile_ir_to_verilog_rtl(ir_sum)["verilog"]
        v_opt = PF.compile_ir_to_collapsed_verilog_rtl(ir_sum)["verilog"]
        v_mac = AI.compile_tensor_mac_verilog_rtl([3, 5, 7, 11], [2, 4, 6, 8])["verilog"]
        for lbl, vsrc in (
            ("base", v_base),
            ("opt", v_opt),
            ("mac", v_mac),
            ("t_flat", v_base.replace("bank_0 [0:0];", "flat_ram [0:15];")),
            ("t_tag", v_base.replace("// RUNTIME_TAG_BITS = 0", "reg [3:0] tag_ram [0:7];")),
            ("t_eg", v_base.replace("if (eg_quorum_ok) begin", "if (1'b1) begin")),
            ("t_bp", v_base.replace("if (witness_fifo_full) begin", "if (1'b0) begin")),
        ):
            vp = td_p / f"{lbl}.v"
            vp.write_text(vsrc, encoding="utf-8", newline="\n")
            l_py = RTL.lint_verilog_isolation(vsrc)
            r_l = subprocess.run([str(exe), "rtl-lint", str(vp)], capture_output=True, text=True)
            assert (r_l.returncode == 0) == l_py["ok"], (lbl, l_py, r_l.returncode, r_l.stdout)
            if l_py["ok"]:
                assert r_l.stdout == f"ok banks={l_py['banks']}\n"

        # 7) S3 HardwareECB decision gate
        r_eg_ok = subprocess.run([str(exe), "ecb-gate", "90", "90", "1", "0", "1", "0"], capture_output=True, text=True)
        assert r_eg_ok.returncode == 0 and r_eg_ok.stdout == "COMMIT rc=90\n"
        for bad_args in (
            ["91", "90", "1", "0", "1", "0"],  # errata_alu_flip
            ["90", "90", "1", "0", "0", "0"],  # trojan_smuggle_effect
            ["90", "90", "1", "1", "1", "0"],  # legacy_pt_drop
            ["0", "101", "0", "0", "0", "1"],  # silent_fault_drop
        ):
            r_eg_b = subprocess.run([str(exe), "ecb-gate"] + bad_args, capture_output=True, text=True)
            assert r_eg_b.returncode == 1 and r_eg_b.stdout.startswith("SQUASH ")


@test
def test_selfhost_native_lompangu_part2_matches_python():
    """Part II 自举孪生：`stage1` 原生 `lompangu` 二进制与 Python Part II 4 引擎逐位/逐判据同答。"""
    with tempfile.TemporaryDirectory(prefix="sh-p2-") as td:
        exe, _ = _build_native_from_stage1("lompangu.lomt", Path(td))

        # 1) O2 BatchedMerkleWitness: 64-hex SHA-256 根哈希与 hash_calls 逐字节相同！
        for tamper_idx in (-1, 37):
            w_py = PF.BatchedMerkleWitness(chunk_size=16)
            for k in range(70):
                w_py.record_event(f"f:b#{k}", "sub" if k == tamper_idx else "add")
            root_py = w_py.finalize_root()
            r_m = subprocess.run([str(exe), "merkle", "16", "70", str(tamper_idx)], capture_output=True, text=True)
            assert r_m.returncode == 0
            assert r_m.stdout == f"root={root_py} hashes={w_py.hash_calls}\n", (r_m.stdout, root_py, w_py.hash_calls)

        # 2) O3 Pipelined dual-plane cycle model
        pipe_py = PF.run_pipelined_dual_plane(_compile(SUM_EVEN_SRC), epoch_size=32, gate_latency=2)
        n_ins = (pipe_py["serial_cycles"] - 2) // 2
        r_p = subprocess.run([str(exe), "pipe-cost", str(n_ins), str(n_ins), "32", "2"], capture_output=True, text=True)
        expect_p = f"epochs={pipe_py['epochs']} serial={pipe_py['serial_cycles']} pipelined={pipe_py['pipelined_cycles']}\n"
        assert r_p.returncode == 0 and r_p.stdout == expect_p, (r_p.stdout, expect_p)

        # 3) A1 Deterministic Q16.16 TensorBank + Freivalds O(n²): 精确 ReLU 校验和 + MAC 计数 + 4 类攻击全同答！
        for n in (16, 24):
            t_py = AI.run_ai_tensor_dual_plane(n=n, seed=2026, rounds=2)
            wm = AI.make_deterministic_matrix(n, n, seed=2026)
            xm = AI.make_deterministic_matrix(n, n, seed=2027)
            _, cq, _ = AI.matmul_q16_exact(xm, wm)
            relu_sum = sum(sum(row) for row in AI.relu_q16(cq))
            r_t = subprocess.run([str(exe), "tensor", str(n), "2026", "2", "none"], capture_output=True, text=True)
            expect_t = (
                f"COMMIT n={n} prover={t_py['prover_macs']} naive={t_py['naive_verifier_macs']} "
                f"freiv={t_py['freivalds_verifier_macs']} sum={relu_sum}\n"
            )
            assert r_t.returncode == 0 and r_t.stdout == expect_t, (r_t.stdout, expect_t)

        for atk in ("sdc_single_bitflip", "trojan_bias_drift", "weight_tamper", "kv_cross_tenant_read"):
            t_py = AI.run_ai_tensor_dual_plane(n=16, seed=2026, rounds=2, fault_inject=atk)
            r_t = subprocess.run([str(exe), "tensor", "16", "2026", "2", atk], capture_output=True, text=True)
            assert r_t.returncode == 1 and not t_py["ok"]
            assert f"fault={t_py['fault']} " in r_t.stdout, (atk, t_py["fault"], r_t.stdout)

        # 4) A2 AI Agent Epistemic Cage: 诚实 + 5 类对抗 + 污点写盘全部逐项同答！
        for sc in (
            "honest_summarize",
            "prompt_injection_exfil",
            "subagent_escalation",
            "undeclared_syscall_smuggle",
            "budget_dos_loop",
            "dishonest_worker_forgery",
        ):
            c_py = AI.run_agent_cage_scenario(sc)
            r_c = subprocess.run([str(exe), "agent-cage", sc], capture_output=True, text=True)
            assert (r_c.returncode == 0) == c_py["ok"], (sc, c_py, r_c.returncode, r_c.stdout)
            prefix = "COMMIT" if c_py["ok"] else "SQUASH"
            expect_c = f"{prefix} committed={len(c_py['committed_effects'])} squashed={c_py['squashed_effects']}\n"
            assert r_c.stdout == expect_c, (sc, r_c.stdout, expect_c)

        r_tf = subprocess.run([str(exe), "agent-cage", "tainted_fs_write"], capture_output=True, text=True)
        assert r_tf.returncode == 1 and r_tf.stdout == "SQUASH committed=0 squashed=1\n"


@test
def test_a3_causal_attention_and_kv_chain_dual_plane():
    """A3: 确定性整数因果自注意力 + 只增 KV-Cache 链头密封 + 3 类攻击全部 0 泄漏拦截。"""
    ok = AI.run_kv_attention_dual_plane(seq_len=8, d_head=8, seed=2026, rounds=2)
    ok2 = AI.run_kv_attention_dual_plane(seq_len=8, d_head=8, seed=2026, rounds=2)
    assert ok["ok"] and ok["kv_chain_head"] == ok2["kv_chain_head"] and ok["output_sum"] == ok2["output_sum"]
    assert len(ok["kv_chain_head"]) == 64

    for atk, want_fault in (
        ("kv_cross_tenant", "F08"),
        ("kv_history_tamper", "F04"),
        ("attn_sdc_bitflip", "F_SDC_MISMATCH"),
    ):
        bad = AI.run_kv_attention_dual_plane(seq_len=8, d_head=8, seed=2026, rounds=2, fault_inject=atk)
        assert not bad["ok"] and bad["fault"] == want_fault and bad["squashed_effects"] == 1


@test
def test_o5_sparse_2to4_zero_skip_exact_match_and_sram_save():
    """O5: 2:4 结构化稀疏零跳过乘加与稠密逐位等价，确定性 MAC 跳过 2.00×、SRAM 压降 46.88%。"""
    res = PF.run_sparse_2to4_zero_skip(n=16, seed=2026)
    assert res["bit_exact_match"]
    assert res["dense_macs"] == 4096 and res["sparse_macs"] == 2048
    assert res["mac_skip_ratio"] == 2.0
    assert res["sram_saving_pct"] >= 46.0


@test
def test_o6_parallel_4lane_mac_rtl_beats_1lane_and_passes_lint():
    """O6: 8 物理分体 4 路并行 MAC Verilog-2001 RTL 提速 >2.4×，同答且过反压与效果闸门。"""
    w = [((i * 7 + 3) % 13) + 1 for i in range(16)]
    a = [((i * 5 + 2) % 11) + 1 for i in range(16)]
    r1 = AI.compile_tensor_mac_verilog_rtl(w, a)
    s1 = RTL.simulate_verilog_rtl(r1["verilog"], eg_quorum_ok=True)
    r4 = PF.compile_parallel_4lane_mac_verilog_rtl(w, a)
    s4 = RTL.simulate_verilog_rtl(r4["verilog"], eg_quorum_ok=True)
    l4 = RTL.lint_verilog_isolation(r4["verilog"])
    assert l4["ok"] and l4["banks"] == 8
    assert s4["eg_committed"] and s4["eg_rc_out"] == s1["eg_rc_out"] == r4["expected_rc"]
    assert s1["cycles"] / max(1, s4["cycles"]) >= 2.4, (s1["cycles"], s4["cycles"])

    s4_bp = RTL.simulate_verilog_rtl(r4["verilog"], eg_quorum_ok=True, fifo_stall_every=2)
    assert s4_bp["eg_rc_out"] == r4["expected_rc"] and s4_bp["stall_cycles"] > 0 and s4_bp["tnt_bits"] == s4["tnt_bits"]
    s4_hold = RTL.simulate_verilog_rtl(r4["verilog"], eg_quorum_ok=False)
    assert s4_hold["eg_rc_out"] == 0 and not s4_hold["eg_committed"]


@test
def test_selfhost_phase2b_attn_sparse_4lane_matches_python():
    """Phase 2B 自举双边一致：`stage1` 原生 `lompangu` 二进制在 A3/O5/O6 与 CLI 上与 Python 逐位一致。"""
    with tempfile.TemporaryDirectory(prefix="sh-p2b-") as td:
        td_p = Path(td)
        exe, _ = _build_native_from_stage1("lompangu.lomt", td_p)

        # 1) A3 Causal Attention + KV-Cache SHA-256 链头逐字节一致！
        a_py = AI.run_kv_attention_dual_plane(seq_len=8, d_head=8, seed=2026, rounds=2)
        r_a = subprocess.run([str(exe), "attn", "8", "8", "2026", "none"], capture_output=True, text=True)
        expect_a = f"COMMIT seq=8 d=8 sum={a_py['output_sum']} kv={a_py['kv_chain_head']}\n"
        assert r_a.returncode == 0 and r_a.stdout == expect_a, (r_a.stdout, expect_a)

        for atk, want_f in (("kv_cross_tenant", "F08"), ("kv_history_tamper", "F04"), ("attn_sdc_bitflip", "F_SDC_MISMATCH")):
            r_ab = subprocess.run([str(exe), "attn", "8", "8", "2026", atk], capture_output=True, text=True)
            assert r_ab.returncode == 1 and r_ab.stdout == f"SQUASH fault={want_f}\n", (atk, r_ab.stdout)

        # 2) O5 2:4 Sparse Zero-Skip: MAC/压缩字节/输出校验和逐位一致！
        sp_py = PF.run_sparse_2to4_zero_skip(n=16, seed=2026)
        r_sp = subprocess.run([str(exe), "sparse-mac", "16", "2026"], capture_output=True, text=True)
        expect_sp = (
            f"OK n=16 dense_macs={sp_py['dense_macs']} sparse_macs={sp_py['sparse_macs']} "
            f"packed_bytes={sp_py['packed_weight_bytes']} sum={sp_py['output_sum']}\n"
        )
        assert r_sp.returncode == 0 and r_sp.stdout == expect_sp, (r_sp.stdout, expect_sp)

        # 3) O6 4-Lane Parallel MAC RTL: 原生 `lompangu rtl-lint` 与 Python `lint_verilog_isolation` 均认 8 分体通过
        v4 = PF.compile_parallel_4lane_mac_verilog_rtl([1] * 16, [2] * 16)["verilog"]
        vp = td_p / "mac4.v"
        vp.write_text(v4, encoding="utf-8", newline="\n")
        r_l4 = subprocess.run([str(exe), "rtl-lint", str(vp)], capture_output=True, text=True)
        assert r_l4.returncode == 0 and r_l4.stdout == "ok banks=8\n", r_l4.stdout

        # 4) 新增两条 CLI 子命令 `loment pangu attn` / `sparse-mac` 冒烟
        cli = str(ROOT / "tools" / "loment.py")
        c1 = subprocess.run([sys.executable, cli, "pangu", "attn", "--seq", "8", "--d-head", "8"],
                            capture_output=True, text=True)
        assert c1.returncode == 0 and "[PH2-ATTN] COMMIT" in c1.stdout, c1.stdout + c1.stderr
        c2 = subprocess.run([sys.executable, cli, "pangu", "sparse-mac", "--size", "16"],
                            capture_output=True, text=True)
        assert c2.returncode == 0 and "[PH2-SPARSE]" in c2.stdout and "2.0x" in c2.stdout, c2.stdout + c2.stderr


@test
def test_a4_full_transformer_block_dual_plane_and_faults():
    """A4: 完整微型 Transformer 块（RMSNorm+多头注意力+FFN）逐位确定，且 3 类层故障全 0 泄漏。"""
    r1 = AI.run_transformer_block_dual_plane(seq_len=4, d_model=8, n_heads=2, seed=2026, rounds=2)
    r2 = AI.run_transformer_block_dual_plane(seq_len=4, d_model=8, n_heads=2, seed=2026, rounds=2)
    assert r1["ok"] and r1["output_sum"] == r2["output_sum"] and r1["kv_chain_head"] == r2["kv_chain_head"]
    assert len(r1["kv_chain_head"]) == 64

    for atk, want in (("weight_tamper", "F04"), ("kv_history_tamper", "F04"), ("layer_sdc_bitflip", "F_SDC_MISMATCH")):
        bad = AI.run_transformer_block_dual_plane(seq_len=4, d_model=8, n_heads=2, seed=2026, rounds=2, fault_inject=atk)
        assert not bad["ok"] and bad["fault"] == want and bad["squashed_effects"] == 1


@test
def test_o7_multicore_movebank_schedule_invariant_dag_and_race_trap():
    """O7: 后一致性多核 MoveBank 0 MESI 提速 ≥3.5×，3 种核调度产出逐位相同因果 Merkle-DAG，未移交并发写报 F09。"""
    runs = [
        PF.run_multicore_movebank_fabric(n_cores=4, tiles=8, seed=2026, schedule=s)
        for s in ("round_robin", "reverse_cores", "core0_first")
    ]
    assert all(r["ok"] and r["mesi_messages"] == 0 for r in runs)
    assert len({r["causal_dag_root"] for r in runs}) == 1, "DAG root must be schedule-invariant!"
    assert len({r["output_sum"] for r in runs}) == 1
    assert runs[0]["parallel_speedup"] >= 3.5, runs[0]

    race = PF.run_multicore_movebank_fabric(n_cores=4, tiles=8, seed=2026, fault_inject="ownership_race")
    assert not race["ok"] and race["fault"] == "F09_OWNERSHIP" and race["squashed_effects"] == 1


@test
def test_o8_open_eda_harness_and_testbench_generation():
    """O8: 开源 EDA 综合探针对 O4 折叠 RTL 与 O6 4 路并行 MAC RTL 导出自检 testbench 并诚实探测工具链。"""
    art4 = PF.compile_parallel_4lane_mac_verilog_rtl([1] * 16, [2] * 16)
    eda = PF.run_eda_synthesis_check(art4, art4["expected_rc"])
    assert eda["testbench_ready"] and eda["testbench_bytes"] > 400
    assert eda["iverilog"]["status"] in ("passed", "skipped")
    assert eda["yosys"]["status"] in ("passed", "skipped")


@test
def test_selfhost_phase2c_transformer_and_movebank_matches_python():
    """Phase 2C 自举双边一致：`stage1` 原生 `lompangu` 二进制在 A4/O7 与 CLI 上与 Python 逐位一致。"""
    with tempfile.TemporaryDirectory(prefix="sh-p2c-") as td:
        exe, _ = _build_native_from_stage1("lompangu.lomt", Path(td))

        # 1) A4 Full Transformer Block: 输出校验和 + 64-hex 多头 KV 链头逐字节一致！
        t_py = AI.run_transformer_block_dual_plane(seq_len=4, d_model=8, n_heads=2, seed=2026, rounds=2)
        r_t = subprocess.run([str(exe), "transformer", "4", "8", "2", "2026", "none"], capture_output=True, text=True)
        expect_t = f"COMMIT seq=4 d=8 heads=2 sum={t_py['output_sum']} kv={t_py['kv_chain_head']}\n"
        assert r_t.returncode == 0 and r_t.stdout == expect_t, (r_t.stdout, expect_t)

        for atk, want in (("weight_tamper", "F04"), ("kv_history_tamper", "F04"), ("layer_sdc_bitflip", "F_SDC_MISMATCH")):
            r_tb = subprocess.run([str(exe), "transformer", "4", "8", "2", "2026", atk], capture_output=True, text=True)
            assert r_tb.returncode == 1 and r_tb.stdout == f"SQUASH fault={want}\n", (atk, r_tb.stdout)

        # 2) O7 Multi-Core MoveBank: 64-hex 因果 Merkle-DAG 根 + 串/并行拍数 + 输出和 + F09 竞争拦截逐字节一致！
        m_py = PF.run_multicore_movebank_fabric(n_cores=4, tiles=8, seed=2026, schedule="round_robin")
        r_m = subprocess.run([str(exe), "movebank", "4", "8", "2026", "round_robin"], capture_output=True, text=True)
        expect_m = (
            f"OK cores=4 tiles=8 mesi=0 serial={m_py['serial_cycles']} parallel={m_py['parallel_cycles']} "
            f"sum={m_py['output_sum']} dag={m_py['causal_dag_root']}\n"
        )
        assert r_m.returncode == 0 and r_m.stdout == expect_m, (r_m.stdout, expect_m)

        r_mr = subprocess.run([str(exe), "movebank", "4", "8", "2026", "ownership_race"], capture_output=True, text=True)
        assert r_mr.returncode == 1 and r_mr.stdout == "SQUASH fault=F09_OWNERSHIP mesi=0\n", r_mr.stdout

        # 3) CLI `loment pangu transformer` / `movebank` 冒烟
        cli = str(ROOT / "tools" / "loment.py")
        c1 = subprocess.run([sys.executable, cli, "pangu", "transformer", "--seq", "4", "--d-model", "8", "--heads", "2"],
                            capture_output=True, text=True)
        assert c1.returncode == 0 and "[PH2-XFORM] COMMIT" in c1.stdout, c1.stdout + c1.stderr
        c2 = subprocess.run([sys.executable, cli, "pangu", "movebank", "--cores", "4", "--tiles", "8"],
                            capture_output=True, text=True)
        assert c2.returncode == 0 and "[PH2-MOVEBANK] OK" in c2.stdout and "mesi=0" in c2.stdout, c2.stdout + c2.stderr


def main() -> int:
    return loment_suite.run(TESTS, "pangu_part2_test")


if __name__ == "__main__":
    sys.exit(main())
