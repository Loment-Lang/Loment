#!/usr/bin/env python3
"""运行收据（Run Receipt）：把一次运行的事件流折成可核对的哈希链。

口径（`docs/383`）：

* 收据是**观察面**，不是日志。一条事件 = `(序号, 站点, 操作[, 宽度])`，
  终局一条 = 退出码或 `F0k`。**地址 / 对象号 / 令牌值 / 体号 / 坐标一律不进** ——
  这正是 `docs/373` §3.5 的 O 与 `docs/377` 的路径纪律：收据能跨基质比较，
  是因为它只记 guest 语义。
* `hw_cap` 第二实现的判据是**逐事件同答**：两条事件流逐字节相同，
  而不是 `rc + stdout` 相同（那是产物级粗对拍，`docs/264`）。
* 本模块的 `verify` **不 import 解释器**：第三方只拿 `out.rct` + 产物就能核。
  `emit` / `replay` 是跑的那一侧，import 只发生在函数体内（与 `lvm_seal.verify`
  同一条纪律）。

收据形状：

    LRC\\x01 + canonical JSON
    {
      "schema": 1,
      "substrate": "none" | "sw_cap" | "sw_tag" | "dismemory",
      "program": {"sha256": ..., "bytes": ..., "lines": ...},
      "step_cap": ..., "count": N,
      "events": [ {...}, ... ],
      "head": "<64 hex>",          # 事件链的头
      "sum":  "<64 hex>"           # 除 sum 外全部字段的规范序列化哈希
    }

链：`h0 = sha256("loment/receipt/1")`，`h_i = sha256(h_{i-1} || "\\n" || canonical(e_i))`。
"""
from __future__ import annotations

import hashlib
import json
import re
import sys

MAGIC = b"LRC\x01"
SCHEMA = 1
GENESIS = hashlib.sha256(b"loment/receipt/1").hexdigest()
SUBSTRATES = ("none", "sw_cap", "sw_tag", "dismemory")
FAULT_CODES = ("F01", "F02", "F03", "F04", "F05", "F06")
#: 操作码的形状（不是白名单）：一个小写词，可以带点（`llvm.trap`）。
#: 判据靠**链**抓篡改；这里只抓"事件里混进了不是操作码的东西"。
OP_RE = re.compile(r"^[a-z][a-z0-9._]*$")


def canonical(obj) -> bytes:
    """规范 JSON：键排序、无空格、UTF-8。收据的两个独立生产者都按这一份编码。"""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _site(site) -> str:
    if not site:
        return "?:?#0"
    fn, blk, idx = site
    return f"{fn}:{blk}#{idx}"


class Journal:
    """解释器侧的事件流。只被 `lvm.py` 通过鸭子类型调用，不反向 import。"""

    def __init__(self) -> None:
        self.events: list[dict] = []
        self.closed = False

    def event(self, site, text: str) -> None:
        if self.closed:
            return
        op = text.split()[0] if text and text.split() else "?"
        rec = {"seq": len(self.events) + 1, "site": _site(site), "op": op}
        if op in ("load", "store"):
            # 宽度是 load/store 的语义的一半；只取类型词，不取指针值。
            toks = text.split()
            if len(toks) > 1:
                rec["ty"] = toks[1].rstrip(",")
        self.events.append(rec)

    def fault(self, kind: int, site) -> None:
        self.events.append({"seq": len(self.events) + 1, "site": _site(site),
                            "fault": f"F{kind:02d}"})
        self.closed = True

    def trap(self, site) -> None:
        self.events.append({"seq": len(self.events) + 1, "site": _site(site),
                            "trap": True})
        self.closed = True

    def exit(self, code: int) -> None:
        self.events.append({"seq": len(self.events) + 1, "exit": int(code)})
        self.closed = True


def chain(events: list[dict]) -> str:
    head = GENESIS
    for e in events:
        head = sha256_hex(head.encode("ascii") + b"\n" + canonical(e))
    return head


def build(program_text: str, journal: Journal, substrate: str,
          step_cap: int, argv: list[str] | None = None) -> dict:
    if substrate not in SUBSTRATES:
        raise ValueError(f"没有这一档基质: {substrate!r}")
    body = {
        "schema": SCHEMA,
        "substrate": substrate,
        "argv": list(argv) if argv is not None else ["<ir>"],
        "program": {
            "sha256": sha256_hex(program_text.encode("utf-8")),
            "bytes": len(program_text.encode("utf-8")),
            "lines": program_text.count("\n") + 1,
        },
        "step_cap": int(step_cap),
        "count": len(journal.events),
        "events": list(journal.events),
        "head": chain(journal.events),
    }
    body["sum"] = sha256_hex(canonical(body))
    return body


def dumps(receipt: dict) -> bytes:
    return MAGIC + canonical(receipt)


def loads(data: bytes) -> dict:
    if not data.startswith(MAGIC):
        raise ValueError("不是运行收据（魔数不对）")
    return json.loads(data[len(MAGIC):].decode("utf-8"))


def _bad(reasons: list[str], msg: str) -> None:
    reasons.append(msg)


def verify(receipt: dict, program_text: str | None = None,
           replay_events: list[dict] | None = None) -> dict:
    """只读收据的判决。不 import 解释器 —— 这是第三方那一侧。

    它重算五件事：外哈希、事件链、序号与终局、产物绑定、可选的逐事件重放。
    它**不**主张"重封过的收据也能抓" —— 那是封印/公证人的事（见 `docs/383` §7）。
    """
    reasons: list[str] = []
    checked: list[str] = []

    if receipt.get("schema") != SCHEMA:
        _bad(reasons, f"unknown schema: {receipt.get('schema')!r}")
    else:
        checked.append("schema")

    if receipt.get("substrate") not in SUBSTRATES:
        _bad(reasons, f"unknown substrate: {receipt.get('substrate')!r}")
    else:
        checked.append("substrate")

    events = receipt.get("events")
    if not isinstance(events, list):
        _bad(reasons, "events is not a list")
        return {"ok": False, "reasons": reasons, "checked": checked}

    # 1. 外哈希：除 sum 外全部字段。
    body = {k: v for k, v in receipt.items() if k != "sum"}
    if receipt.get("sum") != sha256_hex(canonical(body)):
        _bad(reasons, "sum does not match the receipt body")
    else:
        checked.append("sum")

    # 2. 事件链。
    if receipt.get("head") != chain(events):
        _bad(reasons, "event chain head does not recompute")
    else:
        checked.append("chain")

    # 3. 序号、终局、故障码、站点形状。
    if receipt.get("count") != len(events):
        _bad(reasons, f"count {receipt.get('count')!r} != {len(events)} events")
    else:
        checked.append("count")
    for i, e in enumerate(events):
        if e.get("seq") != i + 1:
            _bad(reasons, f"event {i} has seq {e.get('seq')!r}, expected {i + 1}")
            break
    else:
        checked.append("seq")
    if not events:
        _bad(reasons, "empty receipt")
    else:
        last = events[-1]
        terminal = ("exit" in last) or ("fault" in last) or ("trap" in last)
        if not terminal:
            _bad(reasons, "last event is not terminal (no exit/fault/trap)")
        else:
            checked.append("terminal")
        for i, e in enumerate(events[:-1]):
            if "exit" in e or "fault" in e or "trap" in e:
                _bad(reasons, f"event {i} is terminal but is not last")
                break
    for i, e in enumerate(events):
        if "fault" in e:
            if e["fault"] not in FAULT_CODES:
                _bad(reasons, f"event {i}: unknown fault code {e['fault']!r}")
            if not e.get("site"):
                _bad(reasons, f"event {i}: fault without a site")
            break
    for i, e in enumerate(events):
        if "op" in e and not OP_RE.match(e["op"]):
            _bad(reasons, f"event {i}: op is not an opcode: {e['op']!r}")
            break

    # 4. 产物绑定。
    prog = receipt.get("program") or {}
    if not isinstance(prog.get("sha256"), str) or len(prog.get("sha256", "")) != 64:
        _bad(reasons, "program.sha256 missing")
    else:
        checked.append("program.sha256")
        if program_text is not None:
            if sha256_hex(program_text.encode("utf-8")) != prog["sha256"]:
                _bad(reasons, "artifact does not match the receipt")
            else:
                checked.append("artifact")
        if program_text is not None and prog.get("bytes") != len(
                program_text.encode("utf-8")):
            _bad(reasons, "program.bytes does not match the artifact")

    # 5. 逐事件重放（可选）：第三方重新跑一遍，比事件流，不比 stdout。
    if replay_events is not None:
        if canonical(replay_events) != canonical(events):
            n = min(len(replay_events), len(events))
            at = next((i for i in range(n)
                       if canonical(replay_events[i]) != canonical(events[i])), n)
            _bad(reasons, f"replay diverges at event {at + 1}"
                          f" (receipt {len(events)} events, replay "
                          f"{len(replay_events)} events)")
        else:
            checked.append("replay")

    return {"ok": not reasons, "reasons": reasons, "checked": checked}


# ---------------------------------------------------------------- 跑的那一侧

def _lvm():
    import lvm  # noqa: PLC0415
    return lvm


def _run_substrate(substrate: str) -> str:
    """收据的档名比解释器的 `--substrate` 多一格：`dismemory` 是 IR 里的 marker，
    解释器侧仍走 `none`（`docs/373` §2：那一档由 `; loment-memory: dismemory` 触发）。"""
    return "none" if substrate == "dismemory" else substrate


def emit(ir_text: str, substrate: str = "none",
         argv: list[str] | None = None) -> tuple[dict, int, bytes]:
    """跑一遍并收事件。返回 (receipt, rc, stdout)。"""
    import io  # noqa: PLC0415

    lvm = _lvm()
    journal = Journal()
    buf = io.BytesIO()
    rc = lvm.run_ir(ir_text, buf, None, argv, "t0",
                    substrate=_run_substrate(substrate), journal=journal)
    if not journal.closed:
        # `run_ir` 正常返回（`_start` 的 ret）没有终局事件 —— 补 0。
        journal.exit(0)
    return build(ir_text, journal, substrate, lvm.STEP_CAP, argv), rc, buf.getvalue()


def replay(ir_text: str, receipt: dict) -> dict:
    """独立重跑一遍，逐事件比。**只拿收据与产物** —— 不读原来的 journal。"""
    import io  # noqa: PLC0415

    lvm = _lvm()
    journal = Journal()
    rc = lvm.run_ir(ir_text, io.BytesIO(), None, list(receipt.get("argv") or ["<ir>"]),
                    "t0", substrate=_run_substrate(receipt.get("substrate", "none")),
                    journal=journal)
    if not journal.closed:
        journal.exit(0)
    return {"rc": rc, "events": journal.events,
            "verdict": verify(receipt, ir_text, journal.events)}


# ---------------------------------------------------------------- CLI

def main(argv: list[str] | None = None) -> int:
    import argparse  # noqa: PLC0415
    from pathlib import Path  # noqa: PLC0415

    ap = argparse.ArgumentParser(
        prog="lvm_receipt", description="运行收据：事件流哈希链（docs/383）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    e = sub.add_parser("emit", help="跑一份 IR 并写出收据")
    e.add_argument("--ir", required=True)
    e.add_argument("--out", required=True)
    e.add_argument("--substrate", default="none", choices=SUBSTRATES)
    e.add_argument("--argv", default=None, help="逗号分隔的 guest 命令行")

    v = sub.add_parser("verify", help="只核收据（不 import 解释器）")
    v.add_argument("receipt")
    v.add_argument("--ir", default=None, help="顺带核产物绑定")

    r = sub.add_parser("replay", help="第三方重放：只拿收据与产物，逐事件比")
    r.add_argument("receipt")
    r.add_argument("--ir", required=True)

    s = sub.add_parser("show", help="打印收据摘要")
    s.add_argument("receipt")

    a = ap.parse_args(argv)

    if a.cmd == "show":
        rec = loads(Path(a.receipt).read_bytes())
        print(f"[RCT] schema={rec.get('schema')} substrate={rec.get('substrate')} "
              f"events={rec.get('count')} head={str(rec.get('head'))[:16]}… "
              f"sum={str(rec.get('sum'))[:16]}…")
        last = (rec.get("events") or [{}])[-1]
        print(f"      terminal={last}")
        return 0

    if a.cmd == "verify":
        rec = loads(Path(a.receipt).read_bytes())
        text = Path(a.ir).read_text(encoding="utf-8") if a.ir else None
        got = verify(rec, text)
        if got["ok"]:
            print(f"[RCT] ok: {rec.get('count')} events, checked "
                  f"{', '.join(got['checked'])}")
            return 0
        print("[RCT] REFUSED:", file=sys.stderr)
        for why in got["reasons"]:
            print(f"  - {why}", file=sys.stderr)
        return 1

    if a.cmd == "replay":
        rec = loads(Path(a.receipt).read_bytes())
        text = Path(a.ir).read_text(encoding="utf-8")
        got = replay(text, rec)
        v = got["verdict"]
        if v["ok"]:
            print(f"[RCT] replay ok: {len(got['events'])} events identical "
                  f"(rc={got['rc']})")
            return 0
        print("[RCT] REPLAY DIVERGED / REFUSED:", file=sys.stderr)
        for why in v["reasons"]:
            print(f"  - {why}", file=sys.stderr)
        return 1

    text = Path(a.ir).read_text(encoding="utf-8")
    argv_ = a.argv.split(",") if a.argv else None
    rec, rc, out = emit(text, a.substrate, argv_)
    Path(a.out).write_bytes(dumps(rec))
    print(f"[RCT] wrote {a.out}: {rec['count']} events, rc={rc}, "
          f"head={rec['head'][:16]}…")
    inp = bytes(out) if out else b""
    sys.stdout.buffer.write(inp)
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
