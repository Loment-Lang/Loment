#!/usr/bin/env python3
"""epistemic_substrate_test.py — 后硬件（Post-Hardware）四原语 Q1–Q4 判据（`docs/390`）。

判据（12 条，每条先红）：
  * **Q1 效果闸门与盲算硅片**：
    1. `test_q1_honest_prover_commits_through_heterogeneous_quorum` — 诚实盲算器通过异构 3-of-3 商团（ZCR-CFG + hw_cap + dismemory）放行副作用并产出提交封印
    2. `test_q1_errata_cpu_blocked_zero_effects_leaked` — 硬件勘误 CPU 算错退出码 ⇒ 效果闸门拒收，0 副作用泄漏
    3. `test_q1_trojan_cpu_forged_effect_blocked` — 木马 CPU 企图走私 `write("PWNED")` 额外副作用 ⇒ 效果闸门拒收，0 副作用泄漏
    4. `test_q1_fault_swallowing_cpu_blocked` — 吞掉 F01 故障并伪装 `exit(0)` 的坏硅片 ⇒ 被独立 `hw_cap` 抓红，0 副作用泄漏
    5. `test_q1_truncated_trace_blocked_loudly` — AUX 截断证物 ⇒ 效果闸门大声拒绝，0 副作用泄漏
    6. `test_q1_buffer_tamper_after_digest_blocked` — 绕过承诺篡改 `proposed_effects` ⇒ 效果闸门当场拦截
  * **Q2 最小证物熵机**：
    7. `test_q2_witness_entropy_zero_addr_zero_tag_zero_heap` — 实测真实编译 Loment 循环的 WBI 与香农分支熵，核验地址/标签/堆图比特全为 0
  * **Q3 拓扑即权能编译器**：
    8. `test_q3_topology_synthesis_and_verilog_skeleton` — 真实 `¬H` IR 综合成零全局地址总线、零运行期标签位的物理分体网表并导出 Verilog-2001 骨架
    9. `test_q3_topology_rejects_addr_algebra_and_h_holding` — `ptrtoint` 与 `H` 持句柄入体在综合期直接拒收
    10. `test_q3_topology_verifier_catches_cross_bank_wire_and_bypass` — 篡改网表注入跨体越权导线、全局总线或绕过 EffectGate 的引脚 ⇒ 隔离验证器全部捕获
  * **Q4 基质试镜协议**：
    11. `test_q4_audition_grades_hw_cap_full_and_degrades_commodity_cpu` — `hw_cap(¬H)` 拿 `post_hardware_full` 证书，缺能力检查的商品 CPU 自动降级为 `degraded_untrusted_prover`（仅限效果闸门后方盲算）
    12. `test_q4_audition_rejects_leaking_silicon` — 故障路径泄漏副作用的硅片直接判 `rejected`

用法: python tools/epistemic_substrate_test.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import epistemic_substrate as ES  # noqa: E402
import loment_suite  # noqa: E402
import lomentc  # noqa: E402
import lvm_hw  # noqa: E402
import nrc_verify  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
TESTS: list = []


def test(fn):
    TESTS.append(fn)
    return fn


def _compile(src: str) -> str:
    with tempfile.TemporaryDirectory(prefix="post-hw-") as td:
        f = Path(td) / "m.lomt"
        f.write_text(src, encoding="utf-8", newline="\n")
        mod = lomentc.load(f)
        deps = lomentc.resolve_deps(mod, ROOT, f.parent, entry=f)
        errs = lomentc.check(mod, deps=deps)
        assert not errs, errs[:3]
        return lomentc.emit_llvm(mod, ROOT, deps)


PURE_KERNEL_SRC = """module post_hw_kernel
choose no_runtime
choose lvm_dismemory_true

fn checksum(n: u64) -> u64 {
    let i: u64 = 0;
    let acc: u64 = 1;
    while i < n {
        if (i & 3) == 0 {
            acc = (acc * 3 + i) & 255;
        } else {
            acc = (acc + i) & 255;
        }
        i = i + 1;
    }
    return acc;
}

fn main() -> u64 {
    return checksum(24);
}
"""

PURE_START_IR = """; loment-memory: dismemory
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
"""

FAULT_F01_IR = """; loment-memory: dismemory
define i64 @main() {
entry:
  %a = alloca [4 x i8]
  %p = getelementptr [4 x i8], ptr %a, i32 0, i32 4
  store i8 99, ptr %p
  ret i64 0
}
"""


@test
def test_q1_honest_prover_commits_through_heterogeneous_quorum():
    """Q1: 诚实盲算器过异构 3-of-3 基质商团（ZCR-CFG + hw_cap + dismemory）放行提交。"""
    prop = ES.run_honest_prover(PURE_START_IR, prover_id="speculative-x86", no_holding=True)
    gate = ES.EffectGate([
        ES.make_nrc_verifier(),
        ES.make_hw_cap_verifier(no_holding=True),
        ES.make_dismemory_verifier(),
    ], k=3)
    res = gate.evaluate_and_commit(PURE_START_IR, prop)
    assert res["ok"], res
    assert len(gate.committed) == 1 and gate.committed[0] == {"kind": "exit", "code": 0}
    assert len(res["commit_receipt"]["commit_seal"]) == 64
    print(f"      异构 3/3 商团放行提交 (seal={res['commit_receipt']['commit_seal'][:12]}…)")


@test
def test_q1_errata_cpu_blocked_zero_effects_leaked():
    """Q1: 硬件勘误 CPU 给出错误退出码 ⇒ 效果闸门拒收，0 副作用泄漏。"""
    ir = _compile(PURE_KERNEL_SRC)
    honest = ES.run_honest_prover(ir, prover_id="errata-cpu", no_holding=True)
    wrong_rc = (honest.rc + 1) & 0xFF
    bad_eff = [{"kind": "exit", "code": wrong_rc}]
    bad_prop = ES.SpeculativeProposal(
        prover_id="errata-cpu", rc=wrong_rc, proposed_effects=bad_eff,
        witness=honest.witness, effect_digest=ES.effect_digest(bad_eff),
    )
    gate = ES.EffectGate([ES.make_nrc_verifier(), ES.make_hw_cap_verifier(no_holding=True)], k=2)
    res = gate.evaluate_and_commit(ir, bad_prop)
    assert not res["ok"] and gate.committed == [], res
    print("      勘误 CPU 错报退出码被效果闸门拦下（0 副作用泄漏）")


@test
def test_q1_trojan_cpu_forged_effect_blocked():
    """Q1: 木马 CPU 企图在缓冲中走私额外 write('PWNED') 副作用 ⇒ 0 泄漏。"""
    ir = _compile(PURE_KERNEL_SRC)
    honest = ES.run_honest_prover(ir, prover_id="trojan-cpu", no_holding=True)
    smuggled = list(honest.proposed_effects) + [{"kind": "write", "fd": 1, "data": "PWNED"}]
    trojan_prop = ES.SpeculativeProposal(
        prover_id="trojan-cpu", rc=honest.rc, proposed_effects=smuggled,
        witness=honest.witness, effect_digest=ES.effect_digest(smuggled),
    )
    gate = ES.EffectGate([ES.make_nrc_verifier(), ES.make_hw_cap_verifier(no_holding=True)], k=2)
    res = gate.evaluate_and_commit(ir, trojan_prop)
    assert not res["ok"] and gate.committed == [], res
    print("      木马 CPU 走私额外 write 副作用被效果闸门拦下（0 泄漏）")


@test
def test_q1_fault_swallowing_cpu_blocked():
    """Q1: 吞掉 F01 越界并伪装成 exit(0) 的坏芯片 ⇒ 被独立 hw_cap 商团拦下，0 泄漏。"""
    # 恶意芯片假装 F01 没发生，自己重算了一份假装 exit(0) 的 NRC 证物！
    fake_nrc = nrc_verify.build_nrc(
        FAULT_F01_IR, tnt="", switches=[], terminal={"kind": "exit", "code": 0},
        source="prover:broken-silicon",
    )
    fake_eff = [{"kind": "exit", "code": 0}]
    fake_prop = ES.SpeculativeProposal(
        prover_id="broken-silicon", rc=0, proposed_effects=fake_eff,
        witness=fake_nrc, effect_digest=ES.effect_digest(fake_eff),
    )
    # 注意：纯控制流重建器看不出数据越界，但异构商团里的 hw_cap 一眼抓出 F01 链头分歧！
    gate = ES.EffectGate([ES.make_nrc_verifier(), ES.make_hw_cap_verifier()], k=2)
    res = gate.evaluate_and_commit(FAULT_F01_IR, fake_prop)
    assert not res["ok"] and gate.committed == [], res
    assert any(v["id"] == "hw-cap-independent" and v["verdict"] == "reject" for v in res["votes"])
    print("      吞掉 F01 伪装 exit(0) 的坏芯片被异构商团 hw_cap 当场击穿（0 泄漏）")


@test
def test_q1_truncated_trace_blocked_loudly():
    """Q1: AUX 缓冲截断（truncated=True）⇒ 效果闸门大声拒收，0 泄漏。"""
    ir = _compile(PURE_KERNEL_SRC)
    honest = ES.run_honest_prover(ir, prover_id="pt-overflow-cpu", no_holding=True)
    trunc_w = nrc_verify.build_nrc(
        ir, tnt=honest.witness["tnt"], switches=honest.witness["switches"],
        terminal=honest.witness["terminal"], truncated=True,
    )
    prop = ES.SpeculativeProposal(
        prover_id="pt-overflow-cpu", rc=honest.rc, proposed_effects=honest.proposed_effects,
        witness=trunc_w, effect_digest=honest.effect_digest,
    )
    gate = ES.EffectGate([ES.make_nrc_verifier(), ES.make_hw_cap_verifier(no_holding=True)], k=2)
    res = gate.evaluate_and_commit(ir, prop)
    assert not res["ok"] and gate.committed == [] and "截断" in res["reason"], res
    print("      AUX 截断证物被效果闸门大声拒收（0 泄漏）")


@test
def test_q1_buffer_tamper_after_digest_blocked():
    """Q1: 事后篡改 proposed_effects 缓冲内容 ⇒ effect_digest 立即拦截。"""
    ir = _compile(PURE_KERNEL_SRC)
    honest = ES.run_honest_prover(ir, prover_id="tamper-buf", no_holding=True)
    honest.proposed_effects.append({"kind": "write", "data": "injected"})
    gate = ES.EffectGate([ES.make_nrc_verifier()], k=1)
    res = gate.evaluate_and_commit(ir, honest)
    assert not res["ok"] and gate.committed == [], res
    print("      缓冲副作用事后篡改被 effect_digest 拦截")


@test
def test_q2_witness_entropy_zero_addr_zero_tag_zero_heap():
    """Q2: 实测 Dismemory × ¬H × ZCR 的最小证物熵（WBI 与香农下界，0 地址/标签/堆图比特）。"""
    ir = _compile(PURE_KERNEL_SRC)
    m = ES.measure_witness_entropy(ir)
    assert m["address_bits_emitted"] == 0
    assert m["tag_bits_emitted"] == 0
    assert m["heap_graph_bits_emitted"] == 0
    assert m["wbi"] < 0.25 and m["shannon_wbi_lower_bound"] <= m["wbi"] + 1e-9, m
    assert m["compression_ratio"] >= 8.0, m
    print(f"      Q2 实测 WBI={m['wbi']:.4f} bits/instr (香农下界={m['shannon_wbi_lower_bound']:.4f}), "
          f"addr=0/tag=0/heap=0, 压缩 {m['compression_ratio']}×")


@test
def test_q3_topology_synthesis_and_verilog_skeleton():
    """Q3: ¬H 无地址 IR 综合为物理分体 + 点对点导线拓扑，零全局地址总线、零运行期标签位。"""
    net = ES.synthesize_topology(PURE_START_IR)
    ok, errs = ES.verify_topology_isolation(net)
    assert ok, errs
    assert net["global_address_bus"] is False
    assert net["runtime_tag_bits_total"] == 0
    assert len(net["banks"]) >= 1 and len(net["wires"]) == 4, net
    vlog = ES.emit_verilog_skeleton(net)
    assert "module loment_topo_" in vlog and "global_address_bus=0" in vlog
    assert "reg [7:0] bank_0" in vlog and "cap_wire_0" in vlog
    print(f"      Q3 拓扑综合通过：{len(net['banks'])} 物理分体, {len(net['wires'])} 点对点导线, "
          f"0 标签位，已导出 Verilog-2001 骨架")


@test
def test_q3_topology_rejects_addr_algebra_and_h_holding():
    """Q3: ptrtoint 地址代数与 H 句柄入体在拓扑综合期直接拒收。"""
    ir_addr = """define i64 @main() {
entry:
  %a = alloca i64
  %x = ptrtoint ptr %a to i64
  ret i64 %x
}
"""
    ir_hold = """define i64 @main() {
entry:
  %box = call ptr @__loment_alloc(i32 8)
  %h = call ptr @__loment_alloc(i32 4)
  store ptr %h, ptr %box
  ret i64 0
}
"""
    n1 = ES.synthesize_topology(ir_addr)
    n2 = ES.synthesize_topology(ir_hold)
    assert not n1["ok"] and any(r["rule"] == "TOPO-NO-ADDR-ALGEBRA" for r in n1["refusals"])
    assert not n2["ok"] and any(r["rule"] == "TOPO-NOT-H-VIOLATION" for r in n2["refusals"])
    print("      Q3 综合期精准拒收 ptrtoint（地址总线）与 H 句柄入体（动态堆图）")


@test
def test_q3_topology_verifier_catches_cross_bank_wire_and_bypass():
    """Q3: 篡改网表注入跨体越权导线、全局总线或绕过 EffectGate 的外部引脚 ⇒ 隔离验证器全捕。"""
    base = ES.synthesize_topology(PURE_START_IR)

    def reseal(d: dict) -> dict:
        body = {k: v for k, v in d.items() if k != "seal"}
        d["seal"] = ES.sha256_hex(ES.canonical_bytes(body))
        return d

    # 1) 跨函数越权连线
    t1 = json.loads(json.dumps(base))
    t1["wires"][0]["owner"] = "intruder_fn"
    ok1, e1 = ES.verify_topology_isolation(reseal(t1))
    assert not ok1 and any("跨体越权" in x for x in e1), e1

    # 2) 偷加全局地址总线
    t2 = json.loads(json.dumps(base))
    t2["global_address_bus"] = True
    ok2, e2 = ES.verify_topology_isolation(reseal(t2))
    assert not ok2 and any("global_address_bus" in x for x in e2), e2

    # 3) 绕过 EffectGate 直连外部引脚
    t3 = json.loads(json.dumps(base))
    t3["effect_ports"].append({"site": "_start:entry#9", "owner": "_start",
                               "port": "raw_io", "gated": False})
    ok3, e3 = ES.verify_topology_isolation(reseal(t3))
    assert not ok3 and any("EffectGate" in x for x in e3), e3
    print("      跨体越权连线 / 全局总线注入 / EffectGate 旁路 3/3 被机械捕获")


@test
def test_q4_audition_grades_hw_cap_full_and_degrades_commodity_cpu():
    """Q4 基质试镜：hw_cap(¬H) 获 post_hardware_full；缺安全检查的商品硅片自动降级。"""
    def run_hw_cap(ir_text: str, no_holding: bool):
        return lvm_hw.run_ir(ir_text, no_holding=no_holding), []

    def run_hw_cap_h_only(ir_text: str, _no_holding: bool):
        return lvm_hw.run_ir(ir_text, no_holding=False), []

    def run_commodity_cpu(ir_text: str, _no_holding: bool):
        # 模拟不检查越界/悬垂/洗白的快硅片（合法算得对，故障全当 0 跑过）
        rc = lvm_hw.run_ir(ir_text, no_holding=False)
        return (rc if rc < 100 else 0), []

    c_full = ES.audition_substrate("lvm_hw_not_h", run_hw_cap)
    c_h = ES.audition_substrate("lvm_hw_h_mode", run_hw_cap_h_only)
    c_comm = ES.audition_substrate("commodity_x86_blind", run_commodity_cpu)

    assert c_full["tier"] == "post_hardware_full" and c_full["passed_probes"] == 7, c_full
    assert c_h["tier"] == "capability_honest" and c_h["passed_probes"] == 6, c_h
    assert c_comm["tier"] == "degraded_untrusted_prover", c_comm
    assert c_comm["permitted_role"] == "untrusted_accelerator_behind_effect_gate_only"
    print(f"      Q4 试镜分级: hw_cap(¬H)={c_full['tier']}(7/7), "
          f"hw_cap(H)={c_h['tier']}(6/7), 盲算芯片={c_comm['tier']}")


@test
def test_q4_audition_rejects_leaking_silicon():
    """Q4 基质试镜：在故障路径上泄漏外部副作用的硅片直接判 rejected。"""
    def run_leaking(ir_text: str, no_holding: bool):
        rc = lvm_hw.run_ir(ir_text, no_holding=no_holding)
        leaked = [{"kind": "write", "data": "speculative_leak"}] if rc == 101 else []
        return rc, leaked

    c = ES.audition_substrate("leaky_speculator", run_leaking)
    assert c["tier"] == "rejected" and c["permitted_role"] == "none", c
    print("      故障路径泄漏外部副作用的硅片被试镜直接判 rejected")


def main() -> int:
    return loment_suite.run(TESTS, "epistemic_substrate_test")


if __name__ == "__main__":
    sys.exit(main())
