#!/usr/bin/env python3
"""pangu_genesis_test.py — 盘古 W3 创世授权衰减（`docs/357` §4.3 G1/G3/G4）、
候选第四规律 `race_free`（§5.1）与 L0 `k=2` 独立多内核商团（`docs/381` R4 补齐）判据。

判据（10 条）：
  1. `test_g1_subset_escalation_is_rejected_with_missing_cap` — 子 capset ⊄ 父 ⇒ 拒且点名父缺哪一项能力（P5）
  2. `test_g3_transitive_grandchild_and_budget_limits` — 孙 ⊆ 子 ⊆ 父、预算超额、深度越界、派生环均拒
  3. `test_g4_lawspace_summary_and_lnotary_derive_agreement` — 合法三代派生树产出的森林通过 `lnotary.derive.verify_forest`，且 G4 摘要确定性可重算（P7）
  4. `test_parse_genesis_specs_from_loment_source` — 从源码声明式 `@genesis-root`/`@genesis` 注解解析并校验衰减
  5. `test_race_free_audit_single_atomic_and_shared_ptr` — `race_free` 审计区分无线程(`proved`)、纯原子(`checked`)与 `thread_spawn`+`ptrtoint`(`floored`)
  6. `test_alt_l0_kernel_is_zero_import` — 子进程拦截 `trust_kernel` 及全仓模块后 `trust_kernel_l0_alt` 照常验绿
  7. `test_alt_l0_kernel_agrees_on_core_and_refine` — `alt-l0-kernel` 与 `python-kernel` 在 core/REFINE 正反例上逐条同判
  8. `test_l0_quorum_k2_accepts_real_l0_safe_and_provenance` — `[python-kernel, alt-l0-kernel]` 在真实 L0 `l0_safe` 推导上达成 `k=2` 商团接受
  9. `test_l0_quorum_k2_rejects_tampered_l0_safe_bundle` — 篡改 L0 `l0_safe`（如 R4 少报或 gc_ladder 篡改）被 `k=2` L0 商团双双拒收
  10. `test_l0_quorum_blocks_saboteur_kernel` — `n=3, k=2` L0 商团下，一个永远接受的作弊内核无法放行坏 L0 推导

用法: python tools/pangu_genesis_test.py
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "loment"))
import lms_sites  # noqa: E402
import loment_suite  # noqa: E402
import lomentc  # noqa: E402
import pangu_genesis as PG  # noqa: E402
import trust_demo_compiler as C  # noqa: E402
import trust_kernel as K  # noqa: E402
import trust_kernel_l0_alt as ALT  # noqa: E402
import trust_quorum as Q  # noqa: E402
from lnotary import derive as LD  # noqa: E402
from lnotary import lawspace as LL  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
SEAL = hashlib.sha256(b"pangu-w3-seal").hexdigest()
TESTS: list = []


def test(fn):
    TESTS.append(fn)
    return fn


def _real_l0_safe_bundle(td: Path) -> dict:
    src = """module l0_quorum_fixture
choose gc_auto_alpha
choose runtime
choose lvm
choose lms_full
set choose lms_pangu_true {}
choose lms_pangu_true

fn main() -> u64 {
    let n: u32 = 8;
    let p: ptr = alloc(n);
    store8(p, 0, 5);
    let v: u32 = load8(p, 0);
    return v as u64;
}
"""
    f = td / "m.lomt"
    f.write_text(src, encoding="utf-8", newline="\n")
    mod = lomentc.load(f)
    deps = lomentc.resolve_deps(mod, ROOT, td, entry=f)
    assert not lomentc.check(mod, deps=deps)
    ir = lomentc.emit_llvm(mod, ROOT, deps)
    pot_str = lomentc.emit_potato(mod, ROOT)
    pot_doc = json.loads(pot_str)
    sites_doc = lms_sites.census(ir, include_block_ladder=True)

    pot_p = td / "potato.json"
    sites_p = td / "sites.json"
    law_p = td / "lawspace.json"
    pot_p.write_text(pot_str, encoding="utf-8", newline="\n")
    sites_p.write_text(json.dumps(sites_doc, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
                       encoding="utf-8", newline="\n")
    law_doc = LL.derive_lawspace(pot_doc, pot_p.read_bytes(), sites=sites_doc)
    law_p.write_text(json.dumps(law_doc, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
                     encoding="utf-8", newline="\n")
    return {"root": str(td), "potato": "potato.json",
            "sites": "sites.json", "lawspace": "lawspace.json"}


@test
def test_g1_subset_escalation_is_rejected_with_missing_cap():
    """G1 (P5): 子 capset 含父没有的权限 ⇒ 拒，并点名缺失的权限名。"""
    plan = {
        "nodes": [
            {"id": "root", "parent": None, "caps": ["file_read", "domain:blk"],
             "budget": {"heap": 8192, "steps": 1_000_000}, "site": "app.lomt:1"},
            {"id": "worker", "parent": "root", "caps": ["file_read", "net_connect"],
             "budget": {"heap": 4096, "steps": 500_000}, "site": "app.lomt:12"},
        ]
    }
    res = PG.check_genesis_plan(plan, seal=SEAL)
    assert not res["ok"], "越权子 capset 居然放行"
    hits = [d for d in res["diagnostics"] if d["rule"] == "G1-CAP-ESCALATION"]
    assert hits and "net_connect" in hits[0]["message"] and hits[0]["site"] == "app.lomt:12", res
    print(f"      G1 越权精准拦截: {hits[0]['message']}")


@test
def test_g3_transitive_grandchild_and_budget_limits():
    """G3: 孙越权、预算超父、深度超限、派生图成环四类全拒。"""
    # 1) 孙申请祖父有但父未授予的能力 ⇒ G1/G3 拦截
    p_grand = {
        "nodes": [
            {"id": "root", "parent": None, "caps": ["a", "b"], "budget": {"heap": 100, "steps": 1000}},
            {"id": "child", "parent": "root", "caps": ["a"], "budget": {"heap": 60, "steps": 500}},
            {"id": "grand", "parent": "child", "caps": ["a", "b"], "budget": {"heap": 30, "steps": 200}},
        ]
    }
    r1 = PG.check_genesis_plan(p_grand, seal=SEAL)
    assert not r1["ok"] and any("['b']" in d["message"] for d in r1["diagnostics"]), r1

    # 2) 预算超父
    p_bud = {
        "nodes": [
            {"id": "root", "parent": None, "caps": ["a"], "budget": {"heap": 100}},
            {"id": "child", "parent": "root", "caps": ["a"], "budget": {"heap": 101}},
        ]
    }
    r2 = PG.check_genesis_plan(p_bud, seal=SEAL)
    assert not r2["ok"] and any(d["rule"] == "G1-BUDGET-ESCALATION" for d in r2["diagnostics"])

    # 3) 超 max_depth
    p_dep = {
        "nodes": [
            {"id": "root", "parent": None, "caps": ["a"], "budget": {"heap": 100}},
            {"id": "c1", "parent": "root", "caps": ["a"], "budget": {"heap": 50}},
            {"id": "c2", "parent": "c1", "caps": ["a"], "budget": {"heap": 20}},
        ]
    }
    r3 = PG.check_genesis_plan(
        p_dep, seal=SEAL,
        genesis_limits={"mode": "same_artifact", "max_depth": 1, "max_children": 4, "max_total": 8},
    )
    assert not r3["ok"] and any(d["rule"] == "G3-DEPTH" for d in r3["diagnostics"])

    # 4) 成环
    p_cyc = {
        "nodes": [
            {"id": "root", "parent": None, "caps": ["a"], "budget": {"heap": 100}},
            {"id": "x", "parent": "y", "caps": ["a"], "budget": {"heap": 50}},
            {"id": "y", "parent": "x", "caps": ["a"], "budget": {"heap": 50}},
        ]
    }
    r4 = PG.check_genesis_plan(p_cyc, seal=SEAL)
    assert not r4["ok"] and any(d["rule"] == "G3-CYCLE" for d in r4["diagnostics"])
    print("      G3 孙越权 / 预算超父 / 深度越界 / 环图 4/4 全拒")


@test
def test_g4_lawspace_summary_and_lnotary_derive_agreement():
    """G4 (P7): 合法三代派生森林通过 LNotary verify_forest，且摘要逐字节确定。"""
    limits = {"mode": "same_artifact", "max_depth": 3, "max_children": 4, "max_total": 8}
    plan = {
        "nodes": [
            {"id": "root", "parent": None, "caps": ["file_read", "net_connect", "domain:blk"],
             "budget": {"heap": 8192, "steps": 1_000_000}},
            {"id": "worker", "parent": "root", "caps": ["file_read", "domain:blk"],
             "budget": {"heap": 4096, "steps": 500_000}},
            {"id": "leaf", "parent": "worker", "caps": ["file_read"],
             "budget": {"heap": 1024, "steps": 100_000}},
        ]
    }
    r1 = PG.check_genesis_plan(plan, seal=SEAL, genesis_limits=limits)
    r2 = PG.check_genesis_plan(plan, seal=SEAL, genesis_limits=limits)
    assert r1["ok"], r1["diagnostics"]
    assert r1["lawspace_summary"] == r2["lawspace_summary"]
    assert r1["lawspace_summary"]["descendant_count"] == 2
    assert any(d["id"] == "leaf" and d["caps"] == ["file_read"]
               for d in r1["lawspace_summary"]["descendants"])
    # 交给独立的 loment/lnotary/derive.py 逐条复核整棵森林！
    errs = LD.verify_forest(SEAL, limits, r1["forest"])
    assert errs == [], errs
    print(f"      G4 三代派生树通过 LNotary verify_forest "
          f"(digest={r1['lawspace_summary']['children_caps_digest'][:12]}…)")


@test
def test_parse_genesis_specs_from_loment_source():
    """从 Loment 源码声明式 @genesis 注解解析并校验衰减。"""
    src = """module genesis_demo
// @genesis-root root caps{file_read, domain:blk} budget{heap: 4096, steps: 100_000}
// @genesis root -> parser caps{file_read} budget{heap: 1024, steps: 20_000}
fn main() -> u64 { return 0; }
"""
    plan = PG.parse_genesis_specs(src)
    res = PG.check_genesis_plan(plan, seal=SEAL)
    assert res["ok"] and len(res["forest"]) == 2, res
    print("      源码 @genesis 注解解析 + 静态衰减检验通过")


@test
def test_race_free_audit_single_atomic_and_shared_ptr():
    """docs/357 §5.1 race_free 第四规律静态审计：单线程 proved / 纯原子 checked / 共享 ptr floored。"""
    ir_single = """define i64 @main() {
entry:
  %a = alloca i64
  store i64 1, ptr %a
  %v = load i64, ptr %a
  ret i64 %v
}
"""
    ir_atomic = """declare i64 @thread_spawn(ptr, i64, i64, ptr)
define i64 @main() {
entry:
  %a = alloca i64
  %old = atomicrmw add ptr %a, i64 1 seq_cst
  %t = call i64 @thread_spawn(ptr @main, i64 0, i64 0, ptr %a)
  ret i64 %old
}
"""
    ir_race = """declare i64 @thread_spawn(ptr, i64, i64, ptr)
define i64 @main() {
entry:
  %a = alloca i64
  store i64 1, ptr %a
  %raw = ptrtoint ptr %a to i64
  %t = call i64 @thread_spawn(ptr @main, i64 0, i64 %raw, ptr %a)
  ret i64 0
}
"""
    l1 = PG.audit_race_free(ir_single)
    l2 = PG.audit_race_free(ir_atomic)
    l3 = PG.audit_race_free(ir_race)
    assert l1["verdict"] == "proved" and l1["exclusions"] == [], l1
    assert l2["verdict"] == "checked" and l2["atomic_sites"] == 1, l2
    assert l3["verdict"] == "floored" and len(l3["exclusions"]) == 2, l3
    print("      race_free 审计: 单线程=proved, 纯原子=checked, 共享指针逃逸=floored(点名2站)")


@test
def test_alt_l0_kernel_is_zero_import():
    """独立 L0 内核对 trust_kernel 及全仓模块零 import。"""
    assert ALT.RULES_SHA256 == K.RULES_SHA256
    art, d, c = C.build_program(["PUSH 2\nPUSH 3\nMUL\nPRINT\nHALT\n"])
    with tempfile.TemporaryDirectory(prefix="alt-k0-") as td:
        ap = Path(td) / "a.bin"
        dp = Path(td) / "d.json"
        cp = Path(td) / "c.json"
        ap.write_bytes(art)
        dp.write_text(json.dumps(d), encoding="utf-8")
        cp.write_text(json.dumps(c), encoding="utf-8")
        script = f"""
import sys
BLOCKED = {{'trust_kernel', 'trust_quorum', 'trust_demo_compiler', 'lomentc', 'lomelf', 'lvm', 'loment'}}
class Blocker:
    def find_spec(self, fullname, path, target=None):
        if fullname.split('.')[0] in BLOCKED:
            raise ImportError(f'blocked: {{fullname}}')
        return None
sys.meta_path.insert(0, Blocker())
sys.path.insert(0, {str(TOOLS)!r})
import trust_kernel_l0_alt as ALT
import json
from pathlib import Path
ok, why = ALT.verify(
    Path({str(ap)!r}).read_bytes(),
    json.loads(Path({str(dp)!r}).read_text(encoding='utf-8')),
    json.loads(Path({str(cp)!r}).read_text(encoding='utf-8')),
)
assert ok, why
print('ALT_ZERO_IMPORT_OK')
"""
        r = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
        assert r.returncode == 0 and "ALT_ZERO_IMPORT_OK" in r.stdout, r.stderr + r.stdout
    print("      trust_kernel_l0_alt 子进程封锁全仓模块后独立验绿")


@test
def test_alt_l0_kernel_agrees_on_core_and_refine():
    """alt-l0-kernel 与 python-kernel 在 core 与 REFINE 正反例上逐条一致。"""
    art1, d1, c1 = C.build_program(["PUSH 1\nPRINT\nPUSH 2\nPRINT\nHALT\n"])
    _old, art2, d2, c2 = C.build_refinement(
        ["PUSH 1\nPRINT\nPUSH 2\nPRINT\nHALT\n"],
        ["PUSH 1\nPRINT\nHALT\n"],
    )
    bad_art = bytearray(art1)
    bad_art[len(bad_art) // 2] ^= 1
    bad_ref = json.loads(json.dumps(d2))
    bad_ref["nodes"][-1]["judgment"]["delta"]["removed"] = []
    batch = [
        ("core_ok", art1, d1, c1, True),
        ("core_bad_art", bytes(bad_art), d1, c1, False),
        ("refine_ok", art2, d2, c2, True),
        ("refine_bad_delta", art2, bad_ref, c2, False),
    ]
    for name, a, d, c, expect in batch:
        ok1, _ = K.verify(a, d, c)
        ok2, _ = ALT.verify(a, d, c)
        assert ok1 == expect and ok2 == expect, (name, ok1, ok2, expect)
    print("      alt-l0-kernel 与 python-kernel 在 4 组 core/REFINE 案例上判决一致")


@test
def test_l0_quorum_k2_accepts_real_l0_safe_and_provenance():
    """R4 L0 补齐：真实 L0_safe 推导由 [python-kernel, alt-l0-kernel] 达成 k=2 商团接受！"""
    pk = Q.python_kernel()
    ak = Q.alt_l0_kernel()
    with tempfile.TemporaryDirectory(prefix="l0-quorum-ok-") as td:
        bundle = _real_l0_safe_bundle(Path(td))
        art, d, c = C.build_program(["PUSH 4\nPUSH 5\nADD\nPRINT\nHALT\n"], l0_safe=bundle)
        assert Q.profile(d) == Q.L0
        ok, det = Q.quorum_verify(art, d, c, [pk, ak], 2)
        assert ok, det
        assert det["covering"] == ["python-kernel", "alt-l0-kernel"]
        print(f"      L0 真实推导达成 k=2 商团接受 ({det['reason']})")


@test
def test_l0_quorum_k2_rejects_tampered_l0_safe_bundle():
    """篡改 L0_safe 的 gc_sites（少报 R4）被 k=2 L0 商团双双拒绝。"""
    pk = Q.python_kernel()
    ak = Q.alt_l0_kernel()
    with tempfile.TemporaryDirectory(prefix="l0-quorum-bad-") as td:
        root = Path(td)
        bundle = _real_l0_safe_bundle(root)
        sites = json.loads((root / "sites.json").read_text(encoding="utf-8"))
        sites["gc_sites"]["l1"] = 0
        body = {k: v for k, v in sites.items() if k != "seal"}
        sites["seal"] = ALT.digest_hex(ALT.canon_json(body))
        (root / "sites.json").write_text(
            json.dumps(sites, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
            encoding="utf-8", newline="\n",
        )
        law = json.loads((root / "lawspace.json").read_text(encoding="utf-8"))
        law["sites"] = {"sha256": sites["seal"], "count": sites["counts"]["sites"]}
        lbody = {k: v for k, v in law.items() if k != "seal"}
        law["seal"] = ALT.digest_hex(ALT.canon_json(lbody))
        (root / "lawspace.json").write_text(
            json.dumps(law, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
            encoding="utf-8", newline="\n",
        )
        art, d, c = C.build_program(["PUSH 4\nPUSH 5\nADD\nPRINT\nHALT\n"], l0_safe=bundle)
        ok, det = Q.quorum_verify(art, d, c, [pk, ak], 2)
        assert not ok, det
        assert all(v["verdict"] == Q.REJECT for v in det["votes"]), det
        print("      篡改 L0_safe gc_sites 被两颗独立 L0 内核双双拒收")


@test
def test_l0_quorum_blocks_saboteur_kernel():
    """n=3, k=2 L0 商团下，一颗永远接受的叛徒内核挡不住两颗诚实 L0 内核拒收坏推导。"""
    pk = Q.python_kernel()
    ak = Q.alt_l0_kernel()
    sab = Q.Kernel(
        id="l0-saboteur", lang="evil", covers=frozenset({Q.CORE, Q.L0}),
        impl_sha256=hashlib.sha256(b"l0-saboteur").hexdigest(),
        rules_sha256=K.RULES_SHA256,
        runner=lambda a, d, c: (Q.ACCEPT, ""),
    )
    with tempfile.TemporaryDirectory(prefix="l0-quorum-sab-") as td:
        bundle = _real_l0_safe_bundle(Path(td))
        art, d, c = C.build_program(["PUSH 4\nPUSH 5\nADD\nPRINT\nHALT\n"], l0_safe=bundle)
        bad = bytearray(art)
        bad[len(bad) // 2] ^= 1
        ok, det = Q.quorum_verify(bytes(bad), d, c, [pk, ak, sab], 2)
        assert not ok and "disagree" in det["reason"], det
        print(f"      n=3, k=2 L0 商团成功挡住叛徒内核 ({det['reason']})")


def main() -> int:
    return loment_suite.run(TESTS, "pangu_genesis_test")


if __name__ == "__main__":
    sys.exit(main())
