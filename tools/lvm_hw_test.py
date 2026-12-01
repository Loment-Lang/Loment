#!/usr/bin/env python3
"""lvm_hw_test.py — `hw_cap` 第二实现的最小闭环（`docs/360` §3.3，`docs/384` S2）。

判据（每条先红）：

* **A** 最小字节码能跑：8 条事件、rc=0（与 `sw_cap` 同一份事件流见
  `lvm_twin_test::test_hw_cap_matches_reference_event_by_event`）。
* **B** 空指针 ⇒ `F03`，站点与 `sw_cap` 同。
* **C** 句柄不是数：`add`/`sub` 接过句柄 ⇒ `F04`；`icmp` 比两个句柄 ⇒ `F05`。
* **D** 退休（代加一）后的句柄 ⇒ `F02`；序号不复用。
* **E** 这一档**不 import** 解释器：子进程挡住 `lvm`/`lomelf` 后照样能跑。
* **F** 事件里没有地址代数：只有 `seq/site/op/ty/fault/exit` 六个键，
  没有 slot / gen / 偏移 / 坐标。

用法: python tools/lvm_hw_test.py
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import loment_suite  # noqa: E402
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


def _events(ir: str):
    j = lvm_receipt.Journal()
    rc = lvm_hw.run_ir(ir, journal=j)
    if not j.closed:
        j.exit(0)
    return rc, j.events


# ---------------------------------------------------------------- 判据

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
    """判 E：子进程挡住 `lvm`/`lomelf`/`lvm_receipt` 的**运行期**后仍能跑。

    `lvm_hw` 只 import 标准库；事件流靠鸭子类型（`journal.event/fault/exit`），
    所以这里连 `lvm_receipt` 都挡住，用一个只记账的收集器。
    """
    script = f'''
import sys
class Block:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in {{"lvm", "lomelf", "lomentc", "lvm_receipt",
                                   "lvm_t2", "lvm_t3", "lvm_seal"}}:
            raise ImportError("blocked: " + name)
        return None
sys.meta_path.insert(0, Block())
sys.path.insert(0, {str(TOOLS)!r})
import lvm_hw
class J:
    def __init__(self): self.n = 0
    def event(self, site, text): self.n += 1
    def fault(self, kind, site): self.n += 1
    def exit(self, code): self.n += 1
j = J()
rc = lvm_hw.run_ir({PROBE!r}, journal=j)
print("OK" if rc == 0 and j.n == 7 else f"BAD rc={{rc}} n={{j.n}}")
'''
    r = subprocess.run([sys.executable, "-c", script], capture_output=True,
                       text=True)
    assert r.returncode == 0 and "OK" in r.stdout, (r.returncode, r.stdout,
                                                    r.stderr)
    print("      挡住 lvm/lomelf/lvm_receipt：照样跑出 7 条指令事件")


def test_f_events_carry_no_addresses() -> None:
    """判 F：事件只有语义键 —— 没有 slot / gen / 偏移 / 坐标。"""
    _rc, ev = _events(PROBE)
    allowed = {"seq", "site", "op", "ty", "fault", "exit"}
    for e in ev:
        extra = set(e) - allowed
        assert not extra, f"事件里混进了非语义字段: {extra} -> {e}"
    blob = json.dumps(ev, ensure_ascii=False).lower()
    for word in ("handle", "slot", "0x", "offset"):
        assert word not in blob, f"事件流里出现了 {word!r}: {blob}"
    print("      事件键只有 seq/site/op/ty/fault/exit")


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_")]


def main() -> int:
    return loment_suite.run(TESTS, "lvm_hw_test")


if __name__ == "__main__":
    sys.exit(main())
