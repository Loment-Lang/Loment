#!/usr/bin/env python3
"""lvm_receipt_test.py — 运行收据（`docs/384`）。

判据（每条先红）：

* **A** 真跑一遍的收据能验证通过；头/外哈希都重算得出。
* **B** 同一份 IR 两次，收据**逐字节同**（确定性）。
* **C** 篡改任一事件（并把外哈希重算掉）—— **链**红；不重算外哈希时 **sum** 红。
* **D** 改 fault 码 —— 红（`F01 -> F02` 走链；`F99` 连码白名单都过不去）。
* **E** 删一条事件 —— 红（链 + 序号）。
* **F** 收据绑定产物：换一份 IR 去核 —— 红。
* **G** 第三方只拿 `out.rct` + 产物，在**另一个进程、空目录**里重放 —— 逐事件一致。
* **H** 验证器零 import：子进程挡住 `lvm` / `lomelf` / `lomentc`，`verify` 照样判。
* **I** 关掉 journal 时 rc / stdout 逐字节不变（记账不许改变被记账的东西）。
* **J** 没有终局的收据 —— 红。

用法: python tools/lvm_receipt_test.py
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
import lvm  # noqa: E402
import lvm_receipt  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
RECEIPT = TOOLS / "lvm_receipt.py"

FAULT_IR = """; loment-memory: dismemory
@x = global [4 x i8] zeroinitializer

define void @_start() {
entry:
  %a = add i64 1, 2
  %q = getelementptr [4 x i8], ptr @x, i64 0, i64 4
  %v = load i8, ptr %q
  ret void
}
"""

OK_IR = """define i32 @command_main(ptr %argv, i32 %argc) {
entry:
  ret i32 7
}
"""


def _emit(ir: str = FAULT_IR, substrate: str = "dismemory"):
    """跑一遍并收据；故障的诊断甩到 stderr 上，测试里吞掉。"""
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        return lvm_receipt.emit(ir, substrate, ["prog"])


def _resum(rec: dict) -> dict:
    """攻击者会做的事：改完事件后把外哈希重算一遍。"""
    body = {k: v for k, v in rec.items() if k != "sum"}
    rec["sum"] = lvm_receipt.sha256_hex(lvm_receipt.canonical(body))
    return rec


def _codes(reasons: list[str]) -> str:
    return " | ".join(reasons)


# ---------------------------------------------------------------- 判据

def test_a_emit_and_verify_roundtrip() -> None:
    """判 A：事件流有内容、终局是 F01、验证器重算得出头与外哈希。"""
    rec, rc, out = _emit()
    assert rc == 101, f"故障程序的退出码应为 101，得到 {rc}"
    assert rec["count"] >= 2, f"事件太少: {rec['count']}"
    assert rec["events"][-1].get("fault") == "F01", rec["events"][-1]
    got = lvm_receipt.verify(rec, FAULT_IR)
    assert got["ok"], _codes(got["reasons"])
    for name in ("chain", "sum", "terminal", "artifact"):
        assert name in got["checked"], (name, got["checked"])
    # 落盘再读回来，字节不变
    again = lvm_receipt.loads(lvm_receipt.dumps(rec))
    assert lvm_receipt.verify(again, FAULT_IR)["ok"]
    print(f"      {rec['count']} 条事件，终局 {rec['events'][-1]}，"
          f"头 {rec['head'][:12]}…")


def test_b_receipt_is_deterministic() -> None:
    """判 B：同一份 IR 两次，事件流与收据字节逐字节同。"""
    r1, _, o1 = _emit()
    r2, _, o2 = _emit()
    assert o1 == o2
    assert lvm_receipt.dumps(r1) == lvm_receipt.dumps(r2), "同一输入两次收据不同"
    print(f"      两次收据逐字节同（{len(lvm_receipt.dumps(r1))} 字节）")


def _first_op(rec: dict) -> int:
    """第一条**指令**事件的下标（终局事件没有 `op`）。"""
    return next(i for i, e in enumerate(rec["events"]) if "op" in e)


def test_c_any_tampered_event_is_red() -> None:
    """判 C：改一条事件的 op —— 重算外哈希也逃不过链；不重算则 sum 红。"""
    rec, _, _ = _emit()
    i = _first_op(rec)
    rec["events"][i]["op"] = "store" if rec["events"][i]["op"] != "store" else "load"
    got = lvm_receipt.verify(rec, FAULT_IR)
    assert not got["ok"] and any("sum" in r for r in got["reasons"]), got
    _resum(rec)
    got = lvm_receipt.verify(rec, FAULT_IR)
    assert not got["ok"] and any("chain" in r for r in got["reasons"]), got
    print("      不重算外哈希 -> sum 红；重算外哈希 -> 链红")


def test_d_tampered_fault_code_is_red() -> None:
    """判 D：把 F01 改成 F02（合法码）走链红；改成 F99 连语义白名单都红。"""
    rec, _, _ = _emit()
    last = rec["events"][-1]
    assert last.get("fault") == "F01"
    last["fault"] = "F02"
    got = lvm_receipt.verify(rec, FAULT_IR)
    assert not got["ok"], got
    _resum(rec)
    got = lvm_receipt.verify(rec, FAULT_IR)
    assert not got["ok"] and any("chain" in r for r in got["reasons"]), got

    rec2, _, _ = _emit()
    rec2["events"][-1]["fault"] = "F99"
    got = lvm_receipt.verify(rec2, FAULT_IR)
    assert not got["ok"] and any("F99" in r or "fault code" in r
                                 for r in got["reasons"]), got
    print("      F01->F02：链红；F99：语义白名单红")


def test_e_dropped_event_is_red() -> None:
    """判 E：删一条中间事件并把 count / 外哈希补齐 —— 链仍红。"""
    rec, _, _ = _emit()
    i = _first_op(rec)
    dropped = rec["events"].pop(i)
    rec["count"] = len(rec["events"])
    _resum(rec)
    got = lvm_receipt.verify(rec, FAULT_IR)
    assert not got["ok"] and any("chain" in r for r in got["reasons"]), got
    print(f"      删掉第 {i + 1} 条（{dropped['op']}）后仍红（链 + 序号）")


def test_f_receipt_is_bound_to_the_artifact() -> None:
    """判 F：拿另一份 IR 去核 —— 产物绑定红。"""
    rec, _, _ = _emit()
    got = lvm_receipt.verify(rec, OK_IR)
    assert not got["ok"] and any("artifact" in r for r in got["reasons"]), got
    print("      换一份产物 -> artifact 红")


def test_g_third_party_replay_is_event_identical() -> None:
    """判 G：另一个进程、空目录，只有 out.rct + 产物 —— 逐事件一致。"""
    rec, _, _ = _emit()
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        (d / "out.rct").write_bytes(lvm_receipt.dumps(rec))
        (d / "prog.ll").write_text(FAULT_IR, encoding="utf-8")
        r = subprocess.run(
            [sys.executable, str(RECEIPT), "replay", "out.rct", "--ir", "prog.ll"],
            cwd=str(d), capture_output=True, text=True)
        assert r.returncode == 0, (r.returncode, r.stdout, r.stderr)
        assert "replay ok" in r.stdout and "identical" in r.stdout, r.stdout
        # 空目录里只有这两份东西
        assert sorted(p.name for p in d.iterdir()) == ["out.rct", "prog.ll"]
    print("      空目录 + 新进程：逐事件一致")


def test_h_verifier_is_zero_import() -> None:
    """判 H：子进程挡住解释器与编译器，verify 照样给判决。"""
    rec, _, _ = _emit()
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        rct = d / "out.rct"
        rct.write_bytes(lvm_receipt.dumps(rec))
        script = f'''
import sys
class Block:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in {{"lvm", "lvm_hw", "lvm_seal", "lomelf", "lomentc", "lvm_t2", "lvm_t3", "lomlib"}}:
            raise ImportError("blocked: " + name)
        return None
sys.meta_path.insert(0, Block())
sys.path.insert(0, {str(TOOLS)!r})
import lvm_receipt
rec = lvm_receipt.loads(open({str(rct)!r}, "rb").read())
got = lvm_receipt.verify(rec)
print("OK" if got["ok"] else "RED")
'''
        r = subprocess.run([sys.executable, "-c", script], capture_output=True,
                           text=True)
        assert r.returncode == 0 and "OK" in r.stdout, (r.returncode, r.stdout,
                                                        r.stderr)
    print("      挡住 lvm/lomelf/lomentc：verify 仍 PASS")


def test_i_journal_off_changes_nothing() -> None:
    """判 I：开/关 journal，rc 与 stdout 逐字节同（关掉时没有代价）。"""
    for ir, sub in ((FAULT_IR, "dismemory"), (OK_IR, "none")):
        run_sub = lvm_receipt._run_substrate(sub)
        a_out = io.BytesIO()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            a = lvm.run_ir(ir, a_out, None, ["prog"], "t0", substrate=run_sub)
        b_out = io.BytesIO()
        j = lvm_receipt.Journal()
        with contextlib.redirect_stderr(err):
            b = lvm.run_ir(ir, b_out, None, ["prog"], "t0", substrate=run_sub,
                           journal=j)
        assert a == b and a_out.getvalue() == b_out.getvalue(), (a, b)
    print("      rc / stdout 开与关逐字节同")


def test_j_a_receipt_without_a_terminal_is_red() -> None:
    """判 J：把终局事件拿掉 —— 红（收据必须说清怎么结束的）。"""
    rec, _, _ = _emit()
    rec["events"] = [e for e in rec["events"] if "fault" not in e]
    rec["count"] = len(rec["events"])
    _resum(rec)
    got = lvm_receipt.verify(rec, FAULT_IR)
    assert not got["ok"] and any("terminal" in r for r in got["reasons"]), got
    print("      没有终局 -> terminal 红")


def _stream_parts(data: bytes) -> list[bytes]:
    """v2 收据切成行：`[0]` 是头，`[1..N]` 是事件，`[N+1]` 是封印，最后是空串。"""
    assert data.startswith(lvm_receipt.MAGIC_V2)
    return data[len(lvm_receipt.MAGIC_V2):].split(b"\n")


def _join_stream(parts: list[bytes]) -> bytes:
    return lvm_receipt.MAGIC_V2 + b"\n".join(parts)


def test_k_stream_receipt_roundtrip() -> None:
    """判 K：v2 流式收据 —— 逐行链头自洽，verify 认出全部事件。"""
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "out.rct"
        lvm_receipt.emit_stream(FAULT_IR, str(out), "dismemory")
        got = lvm_receipt.verify_any(out.read_bytes(), FAULT_IR)
        assert got["ok"], _codes(got["reasons"])
        assert got["proven"] == 3 and not got["partial"], got
        assert "seal" in got["checked"] and "chain" in got["checked"], got["checked"]
    print("      3 条事件逐行带链头；封印重算通过")


def test_l_stream_deleted_event_is_refused() -> None:
    """判 L（篡改一）：删一条事件 —— verify 红，并说清证实到第几条。"""
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "out.rct"
        lvm_receipt.emit_stream(FAULT_IR, str(out), "dismemory")
        parts = _stream_parts(out.read_bytes())
        assert len(parts) >= 5, parts
        del parts[2]                      # 删掉第 2 条事件
        got = lvm_receipt.verify_any(_join_stream(parts), FAULT_IR)
        assert not got["ok"] and not got["partial"], got
        assert got["proven"] == 1, got
        assert any("event 2" in r for r in got["reasons"]), got["reasons"]
    print("      删第 2 条 -> 红；已证实到第 1 条")


def test_m_stream_changed_verdict_is_refused() -> None:
    """判 M（篡改二）：改一条事件的结局（F01→F02）—— 链红，且定位到那一条。"""
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "out.rct"
        lvm_receipt.emit_stream(FAULT_IR, str(out), "dismemory")
        parts = _stream_parts(out.read_bytes())
        last = json.loads(parts[2]) if len(parts) == 4 else json.loads(parts[-3])
        assert last.get("fault") == "F01", last
        parts[-3] = lvm_receipt.canonical({**last, "fault": "F02"})
        got = lvm_receipt.verify_any(_join_stream(parts), FAULT_IR)
        assert not got["ok"], got
        assert got["proven"] == last["seq"] - 1, got
    print("      F01->F02 -> 红；已证实到终局前一条")


def test_n_crash_mid_write_names_the_last_proven_event() -> None:
    """判 N：写收据的进程在第 2 条后被硬杀 —— verify 仍能说"已证实到第 2 条"。"""
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        (d / "prog.ll").write_text(FAULT_IR, encoding="utf-8")
        r = subprocess.run(
            [sys.executable, str(RECEIPT), "emit", "--ir", "prog.ll",
             "--out", "out.rct", "--substrate", "dismemory", "--crash-after", "2"],
            cwd=str(d), capture_output=True, text=True)
        assert r.returncode == 7, (r.returncode, r.stdout, r.stderr)
        data = (d / "out.rct").read_bytes()
        got = lvm_receipt.verify_any(data, FAULT_IR)
        assert not got["ok"] and got["partial"], got
        assert got["proven"] == 2, got
        v = subprocess.run([sys.executable, str(RECEIPT), "verify", "out.rct"],
                           cwd=str(d), capture_output=True, text=True)
        assert v.returncode == 1, (v.returncode, v.stdout, v.stderr)
        assert "已证实到第 2 条" in v.stdout, v.stdout
    print("      进程硬杀后：partial，已证实到第 2 条")


def test_o_loment_receipt_verify_cli() -> None:
    """判 O：`loment receipt verify` 是真前门 —— 好收据 0，篡改收据 1。"""
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        (d / "prog.ll").write_text(FAULT_IR, encoding="utf-8")
        r = subprocess.run(
            [sys.executable, str(TOOLS / "loment.py"), "receipt", "emit",
             "--ir", "prog.ll", "--out", "out.rct", "--substrate", "dismemory"],
            cwd=str(d), capture_output=True, text=True)
        assert r.returncode == 0, (r.returncode, r.stdout, r.stderr)
        ok = subprocess.run(
            [sys.executable, str(TOOLS / "loment.py"), "receipt", "verify",
             "out.rct"], cwd=str(d), capture_output=True, text=True)
        assert ok.returncode == 0 and "[RCT] ok" in ok.stdout, (ok.returncode,
                                                               ok.stdout, ok.stderr)
        # 篡改：把第一条事件的 op 改掉
        data = (d / "out.rct").read_bytes()
        parts = _stream_parts(data)
        first = json.loads(parts[1])
        parts[1] = lvm_receipt.canonical({**first, "op": "store"})
        (d / "bad.rct").write_bytes(_join_stream(parts))
        bad = subprocess.run(
            [sys.executable, str(TOOLS / "loment.py"), "receipt", "verify",
             "bad.rct"], cwd=str(d), capture_output=True, text=True)
        assert bad.returncode == 1, (bad.returncode, bad.stdout, bad.stderr)
        assert "REFUSED" in bad.stderr, bad.stderr
    print("      loment receipt verify：好 0 / 篡改 1")


def test_p_hw_cap_emit_verify_and_stream() -> None:
    """判 P（`docs/384` S3）：`hw_cap` 第二实现可产出 v1 / v2 收据并独立核验与重放。"""
    rec, rc, _out = lvm_receipt.emit(FAULT_IR, "hw_cap", ["prog"])
    assert rc == 101 and rec["substrate"] == "hw_cap", (rc, rec)
    got = lvm_receipt.verify(rec, FAULT_IR)
    assert got["ok"], _codes(got["reasons"])

    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        out = d / "hw.rct"
        rc2 = lvm_receipt.emit_stream(FAULT_IR, str(out), "hw_cap", ["prog"])
        assert rc2 == 101, rc2
        data = out.read_bytes()
        g2 = lvm_receipt.verify_any(data, FAULT_IR)
        assert g2["ok"] and g2["proven"] == 3, g2
        r2 = lvm_receipt.replay_any(FAULT_IR, data)
        assert r2["verdict"]["ok"] and r2["rc"] == 101, r2
    print("      hw_cap：v1 与 v2 流式收据 emit / verify / replay 全绿")


def test_q_cross_substrate_replay_time_bridge() -> None:
    """判 Q（时间桥梁）：`dismemory` 收据由独立 `hw_cap` 逐事件重放，反之亦然（含 CLI）。"""
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        (d / "prog.ll").write_text(FAULT_IR, encoding="utf-8")
        # 1) dismemory 产出 v2 流式收据 -> 经 loment CLI 用 hw_cap 跨基质重放
        r1 = subprocess.run(
            [sys.executable, str(TOOLS / "loment.py"), "receipt", "emit",
             "--ir", "prog.ll", "--out", "dis.rct", "--substrate", "dismemory"],
            cwd=str(d), capture_output=True, text=True)
        assert r1.returncode == 0, (r1.returncode, r1.stdout, r1.stderr)
        rp1 = subprocess.run(
            [sys.executable, str(TOOLS / "loment.py"), "receipt", "replay",
             "dis.rct", "--ir", "prog.ll", "--as-substrate", "hw_cap"],
            cwd=str(d), capture_output=True, text=True)
        assert rp1.returncode == 0 and "replay ok" in rp1.stdout, (
            rp1.returncode, rp1.stdout, rp1.stderr)

        # 2) hw_cap 产出 v2 流式收据 -> 经 loment CLI 用 dismemory 反向重放
        r2 = subprocess.run(
            [sys.executable, str(TOOLS / "loment.py"), "receipt", "emit",
             "--ir", "prog.ll", "--out", "hw.rct", "--substrate", "hw_cap"],
            cwd=str(d), capture_output=True, text=True)
        assert r2.returncode == 0, (r2.returncode, r2.stdout, r2.stderr)
        rp2 = subprocess.run(
            [sys.executable, str(TOOLS / "loment.py"), "receipt", "replay",
             "hw.rct", "--ir", "prog.ll", "--as-substrate", "dismemory"],
            cwd=str(d), capture_output=True, text=True)
        assert rp2.returncode == 0 and "replay ok" in rp2.stdout, (
            rp2.returncode, rp2.stdout, rp2.stderr)
    print("      时间桥梁双向跨基质重放：dismemory <-> hw_cap 逐事件一致")


def test_r_seal_anchor_binds_receipt_to_static_seal() -> None:
    """判 R（`docs/384` §7.1）：静态封印锚定动态收据（零 import `lvm_seal`）。"""
    import lvm_seal  # noqa: PLC0415

    seal = lvm_seal.build_seal(FAULT_IR, "sw_cap")
    other_seal = lvm_seal.build_seal(OK_IR, "sw_cap")
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        (d / "prog.ll").write_text(FAULT_IR, encoding="utf-8")
        (d / "good.seal").write_text(json.dumps(seal), encoding="utf-8")
        (d / "other.seal").write_text(json.dumps(other_seal), encoding="utf-8")
        bad_seal = json.loads(json.dumps(seal))
        bad_seal["artifact"]["site_count"] += 1
        (d / "tampered.seal").write_text(json.dumps(bad_seal), encoding="utf-8")
        lvm_receipt.emit_stream(FAULT_IR, str(d / "out.rct"), "hw_cap")

        ok = subprocess.run(
            [sys.executable, str(TOOLS / "loment.py"), "receipt", "verify",
             "out.rct", "--ir", "prog.ll", "--seal", "good.seal"],
            cwd=str(d), capture_output=True, text=True)
        assert ok.returncode == 0 and "seal_anchor" in ok.stdout, (
            ok.returncode, ok.stdout, ok.stderr)

        for fname, needle in (("other.seal", "seal anchor"),
                              ("tampered.seal", "tampered")):
            bad = subprocess.run(
                [sys.executable, str(TOOLS / "loment.py"), "receipt", "verify",
                 "out.rct", "--ir", "prog.ll", "--seal", fname],
                cwd=str(d), capture_output=True, text=True)
            assert bad.returncode == 1 and needle in bad.stderr, (
                fname, bad.returncode, bad.stdout, bad.stderr)
    print("      静态封印锚定：匹配绿 / 错产物封印红 / 篡改封印红")


def test_s_cross_substrate_replay_catches_resealed_forgery() -> None:
    """判 S（`docs/384` §7.1 / §7.6）：重算了链与外哈希的伪造收据，单独 verify 过，
    但交给独立第二实现 `hw_cap` 跨基质重放必红。
    """
    rec, _, _ = _emit()
    # 攻击者把 F01 伪造成 F02，并完整重算链头与外哈希
    rec["events"][-1]["fault"] = "F02"
    rec["head"] = lvm_receipt.chain(rec["events"])
    _resum(rec)
    assert lvm_receipt.verify(rec, FAULT_IR)["ok"], "重封伪造本应对无密钥 verify 自洽"
    rp = lvm_receipt.replay(FAULT_IR, rec, as_substrate="hw_cap")
    assert not rp["verdict"]["ok"] and any("diverges" in r for r in rp["verdict"]["reasons"]), rp
    print("      重封伪造（F01->F02 + 重算链与 sum）：verify 自洽，独立 hw_cap 重放抓红")


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_")]


def main() -> int:
    return loment_suite.run(TESTS, "lvm_receipt_test")


if __name__ == "__main__":
    sys.exit(main())
