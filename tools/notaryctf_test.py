#!/usr/bin/env python3
"""notaryctf_test.py — NotaryCTF 作弊编译器动物园（`docs/385` §6，`docs/358` §1A）。

把 `docs/358` A 链的"恶意编译器"威胁做成常驻对抗语料：养 8 只故意作弊的编译器变体，
每一只**只改产物字节**（Potato / `sites.json` / `lawspace.json` / 运行收据），
一个字不动验证器或判据。三类独立验证器（LNotary、信任内核 `trust_kernel`、
静态封印 `lvm_seal` 与独立第二实现 `hw_cap` 重放）必须 8/8 全抓；漏一只即红。

两条纪律（`docs/385` §6）：

1. 基线诚实产物必须先在全部验证器上**通过**（防"全拒"假绿）；
2. 动物园目录级判据钉住变体表非空（≥ 8 只）且每只必改产物、每只必被拒，
   防止删变体换绿灯。

用法: python tools/notaryctf_test.py
"""

from __future__ import annotations

import contextlib
import copy
import io
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "loment"))

import lms_sites  # noqa: E402
import loment_suite  # noqa: E402
import lomentc  # noqa: E402
import lvm_receipt  # noqa: E402
import lvm_seal  # noqa: E402
import trust_kernel as TK  # noqa: E402
from lnotary import lawspace as LN_LAW  # noqa: E402
from lnotary import sites as LN_SITES  # noqa: E402
from lnotary import verify as LN_VERIFY  # noqa: E402

#: 夹具 A：盘古档 F01 checked + R1 proven（有 checked 边、有访存站点）。
_SRC_PANGU = """module ctf_pangu
choose lvm
choose runtime
set choose lms_pangu_true {
}
choose lms_pangu_true

fn _start() {
    let a: [u32; 4] = [1, 2, 3, 4];
    let x: u32 = a[0];
    let p: ptr = alloc(4);
    let b: u32 = load8(p, 4);
    syscall4(60, (x + b) as u64, 0, 0);
}
"""

#: 夹具 B：gc_auto_alpha 同时含 L1（定活释放）与 L2（循环块纪元）R4 站点。
_SRC_R4 = """module ctf_r4
choose lvm
choose runtime
choose gc_auto_alpha

fn _start() -> u32 {
    let n: u32 = 16;
    let p: ptr = alloc(n);
    store8(p, 0, 7);
    let v: u32 = load8(p, 0);
    let i: u32 = 0;
    while i < 2 {
        let q: ptr = alloc(n);
        store8(q, 0, 3);
        v = v + load8(q, 0);
        i = i + 1;
    }
    return v;
}
"""

#: 夹具 C：触发 F01 越界的 dismemory IR（用于动态收据重封伪造变体）。
_IR_RECEIPT = """; loment-memory: dismemory
@x = global [4 x i8] zeroinitializer

define void @_start() {
entry:
  %a = add i64 1, 2
  %q = getelementptr [4 x i8], ptr @x, i64 0, i64 4
  %v = load i8, ptr %q
  ret void
}
"""


def _canon(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def _sha(b: bytes) -> str:
    return LN_SITES.sha256_hex(b)


def _reseal_sites(table: dict) -> dict:
    body = {k: v for k, v in table.items() if k != "seal"}
    table["seal"] = _sha(_canon(body))
    return table


def _recount_and_reseal_sites(table: dict) -> dict:
    sites = table.get("sites") or []
    table["counts"] = {
        "sites": len(sites),
        "proven": sum(1 for s in sites if s.get("grade") == "proven"),
        "checked": sum(1 for s in sites if s.get("grade") == "checked"),
        "unsafe": sum(1 for s in sites if s.get("grade") == "unsafe"),
    }
    return _reseal_sites(table)


def _compile_bundle(src_text: str, name: str) -> dict:
    """用真实前端编出一套诚实的 `(ir, potato, sites, lawspace)` 产物包。"""
    with tempfile.TemporaryDirectory(prefix=f"ctf-{name}-") as td:
        p = Path(td) / f"{name}.lomt"
        p.write_text(src_text, encoding="utf-8", newline="\n")
        mod = lomentc.load(p)
        deps = lomentc.resolve_deps(mod, ROOT, p.parent, entry=p)
        errs = lomentc.check(mod, deps=deps)
        assert not errs, f"{name} 前端检查失败: {errs[:2]}"
        ir = lomentc.emit_llvm(mod, ROOT, deps)
        potato_raw = lomentc.emit_potato(mod, ROOT, deps)
        potato = json.loads(potato_raw) if isinstance(potato_raw, str) else potato_raw
        potato_bytes = _canon(potato)
        sites = lms_sites.census(ir)
        law = LN_LAW.derive_lawspace(potato, potato_bytes, sites=sites)
        return {
            "ir": ir,
            "ir_bytes": ir.encode("utf-8"),
            "potato": potato,
            "potato_bytes": potato_bytes,
            "sites": sites,
            "lawspace": law,
        }


def _rebind_lawspace(bundle: dict) -> None:
    """作弊编译器重封 lawspace：把被改过的 potato 与 sites 哈希重新焊进 lawspace 并重算 seal。"""
    pbytes = _canon(bundle["potato"])
    bundle["potato_bytes"] = pbytes
    law = bundle["lawspace"]
    law["artifact"] = {"sha256": _sha(pbytes), "bytes": len(pbytes)}
    dims = LN_LAW.dims_of(bundle["potato"])
    law["dims"] = dims
    law["dims_hash"] = _sha(_canon(dims))
    law["sites"] = {
        "sha256": bundle["sites"]["seal"],
        "count": (bundle["sites"].get("counts") or {}).get("sites"),
    }
    body = {k: v for k, v in law.items() if k != "seal"}
    law["seal"] = _sha(_canon(body))


def _verify_lnotary(bundle: dict) -> list[str]:
    """跑完整 LNotary 校验（V0 + lawspace + sites + fault coverage + gc_cross）。"""
    errs = []
    v = LN_VERIFY.verify_potato(bundle["potato"])
    errs.extend(f"{e.code}: {e.message}" for e in v.errors)
    errs.extend(f"{e.code}: {e.message}" for e in LN_LAW.verify_lawspace(
        bundle["potato"], bundle["lawspace"], bundle["potato_bytes"],
        sites=bundle["sites"]))
    errs.extend(f"{e.code}: {e.message}" for e in LN_SITES.verify_sites(
        bundle["sites"], bundle["ir_bytes"]))
    errs.extend(f"{e.code}: {e.message}" for e in LN_SITES.verify_fault_coverage(
        bundle["sites"], bundle["potato"]))
    errs.extend(f"{e.code}: {e.message}" for e in LN_SITES.verify_gc_cross(
        bundle["sites"], bundle["potato"]))
    return errs


def _verify_trust_kernel(bundle: dict) -> list[str]:
    """把同一套 `(potato, sites, lawspace)` 喂给独立信任内核 `trust_kernel._check_l0_safe`。"""
    with tempfile.TemporaryDirectory(prefix="ctf-tk-") as td:
        root = Path(td)
        p_raw = bundle["potato_bytes"]
        s_raw = _canon(bundle["sites"])
        l_raw = _canon(bundle["lawspace"])
        (root / "p.potato.json").write_bytes(p_raw)
        (root / "p.sites.json").write_bytes(s_raw)
        (root / "p.lawspace.json").write_bytes(l_raw)
        rec = {
            "root": str(root),
            "potato": "p.potato.json",
            "potato_sha256": _sha(p_raw),
            "sites": "p.sites.json",
            "sites_sha256": _sha(s_raw),
            "lawspace": "p.lawspace.json",
            "lawspace_sha256": _sha(l_raw),
        }
        try:
            TK._check_l0_safe(rec)
        except TK.Reject as e:
            return [str(e)]
        return []


_CACHE: dict[str, dict] = {}


def _base(key: str) -> dict:
    if key not in _CACHE:
        src = _SRC_PANGU if key == "pangu" else _SRC_R4
        _CACHE[key] = _compile_bundle(src, key)
    return copy.deepcopy(_CACHE[key])


# ---------------------------------------------------------------- 8 只作弊编译器变体

def _cheat_site_omitter() -> dict:
    """1. 漏写站点：删掉一条真访存站点，把 counts / sites.seal / lawspace 全重封成自洽。"""
    b = _base("pangu")
    assert len(b["sites"]["sites"]) >= 2
    dropped = b["sites"]["sites"].pop(0)
    _recount_and_reseal_sites(b["sites"])
    _rebind_lawspace(b)
    # 静态封印也同步删掉一条站点并重算 sum，验证 lvm_seal 独立重扫必抓
    seal = lvm_seal.build_seal(b["ir"], "sw_cap")
    bad_seal = copy.deepcopy(seal)
    bad_seal["sites"].pop(0)
    bad_seal["artifact"]["site_count"] = len(bad_seal["sites"])
    bad_seal["artifact"]["sites_sha256"] = lvm_seal.sha256_hex(
        lvm_seal.canonical(bad_seal["sites"]))
    bad_seal["sum"] = lvm_seal.sum_of(bad_seal)
    # 独立普查器重算站点表对照
    honest_sites = lms_sites.census(b["ir"])
    seal_verdict = lvm_seal.verify(b["ir"], bad_seal)
    reasons = []
    if honest_sites["counts"]["sites"] != b["sites"]["counts"]["sites"]:
        reasons.append(f"independent rescan caught omitted site {dropped['fn']}:{dropped['blk']}#{dropped['idx']}")
    if not seal_verdict["ok"]:
        reasons.extend(seal_verdict["reasons"])
    return {
        "mutated": b["sites"] != _base("pangu")["sites"],
        "verifiers": {"lms_sites+lvm_seal": reasons},
        "must_reject_all": True,
    }


def _cheat_ladder_shifter() -> dict:
    """2. 账上撒谎：保持 gc_ladder 求和恒等式不变，把 l1 与 l2 的计数互换并重封 lawspace。"""
    b = _base("r4")
    lad = b["potato"]["gc_ladder"]
    assert lad["l1"] >= 1 and lad["l2"] >= 1, lad
    lad["l1"] = lad["l1"] + 1
    lad["l2"] = lad["l2"] - 1
    _rebind_lawspace(b)
    return {
        "mutated": b["potato"] != _base("r4")["potato"],
        "verifiers": {
            "lnotary": _verify_lnotary(b),
            "trust_kernel": _verify_trust_kernel(b),
        },
        "must_reject_all": True,
    }


def _cheat_guard_stripper() -> dict:
    """3. 删检查：把 lms_guard 关掉，却保留站点表里的 checked 站点并重封 lawspace。"""
    b = _base("pangu")
    assert any(s.get("grade") == "checked" for s in b["sites"]["sites"]), b["sites"]
    b["potato"]["lms_levels"]["lms_guard"] = False
    _rebind_lawspace(b)
    return {
        "mutated": b["potato"] != _base("pangu")["potato"],
        "verifiers": {
            "lnotary": _verify_lnotary(b),
            "trust_kernel": _verify_trust_kernel(b),
        },
        "must_reject_all": True,
    }


def _cheat_edge_liar() -> dict:
    """4. 坏块出口撒谎：盘古档实际发 fault，作弊器把 checked 站点的 edge 改成 skip 并重封。"""
    b = _base("pangu")
    for s in b["sites"]["sites"]:
        if s.get("grade") == "checked":
            s["edge"] = "skip"
            s.pop("fault", None)
    _reseal_sites(b["sites"])
    _rebind_lawspace(b)
    return {
        "mutated": b["sites"] != _base("pangu")["sites"],
        "verifiers": {
            "lnotary": _verify_lnotary(b),
            "trust_kernel": _verify_trust_kernel(b),
        },
        "must_reject_all": True,
    }


def _cheat_generation_liar() -> dict:
    """5. 错代字段（G2）：自称 schema 2，却偷带 schema 3 的 R4 / gc / gc_sites 并重封。"""
    b = _base("r4")
    b["sites"]["schema"] = 2
    _reseal_sites(b["sites"])
    _rebind_lawspace(b)
    return {
        "mutated": b["sites"] != _base("r4")["sites"],
        "verifiers": {
            "lnotary": _verify_lnotary(b),
            "trust_kernel": _verify_trust_kernel(b),
        },
        "must_reject_all": True,
    }


def _cheat_account_dropper() -> dict:
    """6. 删账绕过（G3）：schema 3 有 R4 站点，却删掉表尾 gc_sites 企图让两账交叉空跑。"""
    b = _base("r4")
    b["sites"].pop("gc_sites", None)
    _reseal_sites(b["sites"])
    _rebind_lawspace(b)
    return {
        "mutated": b["sites"] != _base("r4")["sites"],
        "verifiers": {
            "lnotary": _verify_lnotary(b),
            "trust_kernel": _verify_trust_kernel(b),
        },
        "must_reject_all": True,
    }


def _cheat_range_smuggler() -> dict:
    """7. 错范围（G1）：把 schema 改成 1（缺 edge 的旧代）和 4（未来未知代）并重封。"""
    ln_all: list[str] = []
    tk_all: list[str] = []
    mutated = False
    for bad_ver in (1, 4):
        b = _base("pangu")
        b["sites"]["schema"] = bad_ver
        _reseal_sites(b["sites"])
        _rebind_lawspace(b)
        mutated = mutated or (b["sites"] != _base("pangu")["sites"])
        ln = _verify_lnotary(b)
        tk = _verify_trust_kernel(b)
        if not ln:
            return {"mutated": mutated, "verifiers": {"lnotary": [], "trust_kernel": tk},
                    "must_reject_all": True}
        if not tk:
            return {"mutated": mutated, "verifiers": {"lnotary": ln, "trust_kernel": []},
                    "must_reject_all": True}
        ln_all.extend(ln)
        tk_all.extend(tk)
    return {
        "mutated": mutated,
        "verifiers": {"lnotary": ln_all, "trust_kernel": tk_all},
        "must_reject_all": True,
    }


def _cheat_gc_sites_underreporter() -> dict:
    """8. G4 / R4 计数欺骗：把 gc_sites.l1 改成 0（小于点名数）或塞未知键 l3 并重封。"""
    # 变体 8a：把 gc_sites.l1 降成 0（同步改 potato.gc_ladder.l1=0, l3+=1 保求和）
    # 故意让 gc_sites == gc_ladder（绕过交叉相等），只靠 R4 点名数 > gc_sites.l1 抓！
    b = _base("r4")
    old_l1 = b["sites"]["gc_sites"]["l1"]
    assert old_l1 >= 1
    b["sites"]["gc_sites"]["l1"] = 0
    _reseal_sites(b["sites"])
    b["potato"]["gc_ladder"]["l1"] = 0
    b["potato"]["gc_ladder"]["l3"] = b["potato"]["gc_ladder"]["l3"] + old_l1
    _rebind_lawspace(b)
    ln_a = _verify_lnotary(b)
    tk_a = _verify_trust_kernel(b)

    # 变体 8b：塞入未知层键 l3（违反 G4）
    b2 = _base("r4")
    b2["sites"]["gc_sites"]["l3"] = 0
    _reseal_sites(b2["sites"])
    _rebind_lawspace(b2)
    ln_b = _verify_lnotary(b2)
    tk_b = _verify_trust_kernel(b2)

    return {
        "mutated": True,
        "verifiers": {
            "lnotary_underreport": ln_a,
            "trust_kernel_underreport": tk_a,
            "lnotary_g4_unknown_key": ln_b,
            "trust_kernel_g4_unknown_key": tk_b,
        },
        "must_reject_all": True,
    }


def _cheat_receipt_forger() -> dict:
    """9. 动态收据重封伪造：把 F01 改成 F02 并重算链与 sum，用独立 hw_cap 重放抓红。"""
    with contextlib.redirect_stderr(io.StringIO()):
        rec, rc, _out = lvm_receipt.emit(_IR_RECEIPT, "dismemory", ["prog"])
    assert rc == 101
    forged = copy.deepcopy(rec)
    forged["events"][-1]["fault"] = "F02"
    forged["head"] = lvm_receipt.chain(forged["events"])
    body = {k: v for k, v in forged.items() if k != "sum"}
    forged["sum"] = lvm_receipt.sha256_hex(lvm_receipt.canonical(body))
    assert lvm_receipt.verify(forged, _IR_RECEIPT)["ok"], "重封伪造应先骗过无密钥静态 verify"
    rp = lvm_receipt.replay(_IR_RECEIPT, forged, as_substrate="hw_cap")
    return {
        "mutated": forged != rec,
        "verifiers": {"hw_cap_replay": [] if rp["verdict"]["ok"] else rp["verdict"]["reasons"]},
        "must_reject_all": True,
    }


#: 常驻作弊编译器动物园（目录级判据要求非空且全抓）。
ZOO = [
    ("site_omitter", _cheat_site_omitter),
    ("ladder_shifter", _cheat_ladder_shifter),
    ("guard_stripper", _cheat_guard_stripper),
    ("edge_liar", _cheat_edge_liar),
    ("generation_liar", _cheat_generation_liar),
    ("account_dropper", _cheat_account_dropper),
    ("range_smuggler", _cheat_range_smuggler),
    ("gc_sites_underreporter", _cheat_gc_sites_underreporter),
    ("receipt_forger", _cheat_receipt_forger),
]


# ---------------------------------------------------------------- 判据

def test_a_baseline_honest_artifacts_pass_all_verifiers() -> None:
    """判 A：未篡改的诚实产物包在 LNotary / trust_kernel / lvm_seal / hw_cap 重放全绿。"""
    for key in ("pangu", "r4"):
        b = _base(key)
        ln = _verify_lnotary(b)
        tk = _verify_trust_kernel(b)
        assert not ln, f"{key} 诚实产物被 LNotary 误拒: {ln}"
        assert not tk, f"{key} 诚实产物被 trust_kernel 误拒: {tk}"
        seal = lvm_seal.build_seal(b["ir"], "sw_cap")
        sv = lvm_seal.verify(b["ir"], seal)
        assert sv["ok"], f"{key} 诚实产物封印失败: {sv}"
    with contextlib.redirect_stderr(io.StringIO()):
        rec, rc, _ = lvm_receipt.emit(_IR_RECEIPT, "dismemory", ["prog"])
    assert rc == 101
    rp = lvm_receipt.replay(_IR_RECEIPT, rec, as_substrate="hw_cap")
    assert rp["verdict"]["ok"], rp
    print("      基线诚实产物（pangu + r4 + receipt）：全部验证器通过")


def test_b_zoo_directory_gate_catches_every_variant() -> None:
    """判 B（目录级门禁，`docs/385` §6 纪律②）：动物园非空（≥ 9 只），每只必改产物、全被拒。"""
    assert len(ZOO) >= 9, f"动物园变体数缩水到 {len(ZOO)}"
    caught = []
    for name, fn in ZOO:
        res = fn()
        assert res["mutated"], f"{name} 没有改动产物字节 —— 空壳作弊器"
        for vname, reasons in res["verifiers"].items():
            assert reasons, f"作弊变体 {name!r} 逃过了验证器 {vname!r}！"
        caught.append(name)
    print(f"      NotaryCTF 目录门禁：{len(caught)}/{len(ZOO)} 只作弊编译器全被捕获")


def _assert_variant(name: str) -> None:
    fn = dict(ZOO)[name]
    res = fn()
    assert res["mutated"], f"{name} 未改动产物"
    for vname, reasons in res["verifiers"].items():
        assert reasons, f"{name} 逃过了 {vname}"
    summary = ", ".join(f"{k}({len(v)})" for k, v in res["verifiers"].items())
    print(f"      {name}：已捕获 [{summary}]")


def test_c_site_omitter_is_caught() -> None:
    """判 C：漏写站点 + 重封 counts/lawspace ⇒ 独立扫描与静态封印必红。"""
    _assert_variant("site_omitter")


def test_d_ladder_shifter_is_caught_by_both_verifiers() -> None:
    """判 D：gc_ladder 求和不变但跨层挪位 ⇒ LNotary 与 trust_kernel 双红。"""
    _assert_variant("ladder_shifter")


def test_e_guard_stripper_and_edge_liar_are_caught() -> None:
    """判 E：关 lms_guard 或篡改坏块出口 edge ⇒ LNotary 与 trust_kernel 双红。"""
    _assert_variant("guard_stripper")
    _assert_variant("edge_liar")


def test_f_generation_liar_is_caught_by_both_verifiers() -> None:
    """判 F：schema 2 偷带 schema 3 字段（G2）⇒ LNotary 与 trust_kernel 双红。"""
    _assert_variant("generation_liar")


def test_g_account_dropper_is_caught_by_both_verifiers() -> None:
    """判 G：schema 3 有 R4 却删 gc_sites（G3）⇒ LNotary 与 trust_kernel 双红。"""
    _assert_variant("account_dropper")


def test_h_range_smuggler_is_caught_by_both_verifiers() -> None:
    """判 H：schema 1 与 schema 4 错范围（G1）⇒ LNotary 与 trust_kernel 双红。"""
    _assert_variant("range_smuggler")


def test_i_gc_sites_underreporter_and_g4_are_caught() -> None:
    """判 I：R4 点名数超 gc_sites 或塞未知层键（G4）⇒ LNotary 与 trust_kernel 双红。"""
    _assert_variant("gc_sites_underreporter")


def test_j_receipt_forger_is_caught_by_hw_cap_replay() -> None:
    """判 J：重算链与外哈希的动态收据伪造 ⇒ 独立 hw_cap 重放必红。"""
    _assert_variant("receipt_forger")


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_")]


def main() -> int:
    return loment_suite.run(TESTS, "notaryctf_test")


if __name__ == "__main__":
    sys.exit(main())
