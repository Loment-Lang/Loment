#!/usr/bin/env python3
"""运行收据（Run Receipt）：把一次运行的事件流折成可核对的哈希链。

口径（`docs/384`）：

* 收据是**观察面**，不是日志。一条事件 = `(序号, 站点, 操作[, 宽度])`，
  终局一条 = 退出码或 `F0k`。**地址 / 对象号 / 令牌值 / 体号 / 坐标一律不进** ——
  这正是 `docs/373` §3.5 的 O 与 `docs/377` 的路径纪律：收据能跨基质比较，
  是因为它只记 guest 语义。
* `hw_cap` 第二实现的判据是**逐事件同答**：两条事件流逐字节相同，
  而不是 `rc + stdout` 相同（那是产物级粗对拍，`docs/264`）。
* 本模块的 `verify` **不 import 解释器**：第三方只拿 `out.rct` + 产物就能核。
  `emit` / `replay` 是跑的那一侧，import 只发生在函数体内（与 `lvm_seal.verify`
  同一条纪律）。

两种落盘格式：

* **v1（`LRC\\x01` + 一份规范 JSON）**：自包含，一次性写。适合交换。
* **v2（`LRC\\x02` + 逐行 JSON）**：**流式**，一行一条事件，每条带当时的链头。
  进程写到一半崩掉时，前面的行仍然逐条可核 —— `verify` 因此能说
  "已证实到第 N 条"。CLI 默认写 v2。

链：`h0 = sha256("loment/receipt/1")`，`h_i = sha256(h_{i-1} ‖ "\\n" ‖ canonical(e_i))`。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys

MAGIC_V1 = b"LRC\x01"
MAGIC_V2 = b"LRC\x02"
SCHEMA = 1
SCHEMA_STREAM = 2
GENESIS = hashlib.sha256(b"loment/receipt/1").hexdigest()
SUBSTRATES = ("none", "sw_cap", "sw_tag", "dismemory", "hw_cap")
FAULT_CODES = ("F01", "F02", "F03", "F04", "F05", "F06")
#: 操作码的形状（不是白名单）：一个小写词，可以带点（`llvm.trap`）。
#: 判据靠**链**抓篡改；这里只抓"事件里混进了不是操作码的东西"。
OP_RE = re.compile(r"^[a-z][a-z0-9._]*$")


def canonical(obj) -> bytes:
    """规范 JSON：键排序、无空格、UTF-8。两个独立生产者都按这一份编码。"""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def step(head: str, event: dict) -> str:
    return sha256_hex(head.encode("ascii") + b"\n" + canonical(event))


def _site(site) -> str:
    if not site:
        return "?:?#0"
    fn, blk, idx = site
    return f"{fn}:{blk}#{idx}"


class Journal:
    """解释器侧的事件流。只被 `lvm.py` 通过鸭子类型调用，不反向 import。

    `sink(event, head)` 给流式落盘用：一有事件就交出去，**不攒到最后** ——
    进程崩在写第 N+1 条时，前 N 条已经在盘上且各自带链头。
    """

    def __init__(self, sink=None) -> None:
        self.events: list[dict] = []
        self.closed = False
        self.head = GENESIS
        self.sink = sink

    def _record(self, rec: dict) -> None:
        self.head = step(self.head, rec)
        self.events.append(rec)
        if self.sink is not None:
            self.sink(rec, self.head)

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
        self._record(rec)

    def fault(self, kind: int, site) -> None:
        self._record({"seq": len(self.events) + 1, "site": _site(site),
                      "fault": f"F{kind:02d}"})
        self.closed = True

    def trap(self, site) -> None:
        self._record({"seq": len(self.events) + 1, "site": _site(site),
                      "trap": True})
        self.closed = True

    def exit(self, code: int) -> None:
        self._record({"seq": len(self.events) + 1, "exit": int(code)})
        self.closed = True


def chain(events: list[dict]) -> str:
    head = GENESIS
    for e in events:
        head = step(head, e)
    return head


def header(program_text: str, substrate: str, step_cap: int,
           argv: list[str] | None = None) -> dict:
    if substrate not in SUBSTRATES:
        raise ValueError(f"没有这一档基质: {substrate!r}")
    return {
        "schema": SCHEMA_STREAM,
        "substrate": substrate,
        "argv": list(argv) if argv is not None else ["<ir>"],
        "program": {
            "sha256": sha256_hex(program_text.encode("utf-8")),
            "bytes": len(program_text.encode("utf-8")),
            "lines": program_text.count("\n") + 1,
        },
        "step_cap": int(step_cap),
    }


# ---------------------------------------------------------------- v1（一份 JSON）

def build(program_text: str, journal: Journal, substrate: str,
          step_cap: int, argv: list[str] | None = None) -> dict:
    h = header(program_text, substrate, step_cap, argv)
    body = dict(h)
    body["schema"] = SCHEMA
    body["count"] = len(journal.events)
    body["events"] = list(journal.events)
    body["head"] = chain(journal.events)
    body["sum"] = sha256_hex(canonical(body))
    return body


def dumps(receipt: dict) -> bytes:
    return MAGIC_V1 + canonical(receipt)


def loads(data: bytes) -> dict:
    if not data.startswith(MAGIC_V1):
        raise ValueError("不是 v1 运行收据（魔数不对）")
    return json.loads(data[len(MAGIC_V1):].decode("utf-8"))


# ---------------------------------------------------------------- v2（逐行流式）

def encode_stream(h: dict, events: list[dict], seal: bool = True) -> bytes:
    """把（头 + 事件）编成流式收据。事件会被补上各自的链头 `h`。"""
    out = bytearray(MAGIC_V2)
    out += canonical(h) + b"\n"
    head = GENESIS
    for e in events:
        head = step(head, e)
        line = dict(e)
        line["h"] = head
        out += canonical(line) + b"\n"
    if seal:
        out += canonical({"seal": {"count": len(events), "head": head,
                                   "sum": _seal_sum(h, len(events), head)}}) + b"\n"
    return bytes(out)


def _seal_sum(h: dict, count: int, head: str) -> str:
    return sha256_hex(canonical({"header": h, "count": count, "head": head}))


def read_stream(data: bytes) -> dict:
    """逐行读 v2 收据。**写到一半也能读**：返回已证实的前缀与断点。

    返回 `{header, events, seal, proven, complete, broken_at, why}`。
    """
    if not data.startswith(MAGIC_V2):
        raise ValueError("不是 v2 运行收据（魔数不对）")
    body = data[len(MAGIC_V2):]
    parts = body.split(b"\n")
    got: dict = {"header": None, "events": [], "seal": None, "proven": 0,
                 "complete": False, "broken_at": None, "why": "", "rest": []}
    if not parts or not parts[0].strip():
        got["why"] = "缺少头行"
        return got
    try:
        got["header"] = json.loads(parts[0])
    except json.JSONDecodeError:
        got["why"] = "头行不是 JSON"
        return got
    head = GENESIS
    for idx, raw in enumerate(parts[1:], start=1):
        if not raw.strip():
            continue                      # 末尾换行 / 空行
        try:
            rec = json.loads(raw)
        except json.JSONDecodeError:
            got["broken_at"] = got["proven"] + 1
            got["why"] = "这一行被截断（不是完整 JSON）"
            got["rest"] = parts[idx + 1:]
            return got
        if "seal" in rec:
            got["seal"] = rec["seal"]
            got["complete"] = True
            got["head"] = head
            return got
        if not rec:
            got["broken_at"] = got["proven"] + 1
            got["why"] = "空事件行"
            got["rest"] = parts[idx + 1:]
            return got
        if "h" not in rec:
            got["broken_at"] = got["proven"] + 1
            got["why"] = "事件行没有链头"
            got["rest"] = parts[idx + 1:]
            return got
        want = step(head, {k: v for k, v in rec.items() if k != "h"})
        if rec["h"] != want:
            got["broken_at"] = got["proven"] + 1
            got["why"] = "这一条的链头对不上（事件被改过，或中间少了一条）"
            got["rest"] = parts[idx + 1:]
            return got
        head = want
        got["events"].append({k: v for k, v in rec.items() if k != "h"})
        got["proven"] += 1
    got["broken_at"] = got["proven"] + 1
    got["why"] = "没有封印行（写到一半就断了）"
    return got


def _line_is_seal(raw: bytes) -> bool:
    try:
        rec = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return False
    return isinstance(rec, dict) and "seal" in rec


def _check_seal_anchor(prog_sha: str | None, seal_doc: dict | None,
                       reasons: list[str], checked: list[str]) -> None:
    """将动态运行收据锚定到静态封印（`docs/384` §7.1）：零 import `lvm_seal`。

    重算封印自身总哈希，并校验 `seal.artifact.sha256 == receipt.program.sha256`。
    """
    if seal_doc is None:
        return
    if not isinstance(seal_doc, dict):
        reasons.append("seal anchor is not a JSON object")
        return
    body = {k: v for k, v in seal_doc.items() if k != "sum"}
    want_sum = sha256_hex(json.dumps(body, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8"))
    if seal_doc.get("sum") != want_sum:
        reasons.append("seal anchor sum mismatch (seal tampered)")
        return
    art_sha = (seal_doc.get("artifact") or {}).get("sha256")
    if not isinstance(art_sha, str) or art_sha != prog_sha:
        reasons.append("receipt artifact does not match the seal anchor")
        return
    checked.append("seal_anchor")


def verify_stream(data: bytes, program_text: str | None = None,
                  seal_doc: dict | None = None) -> dict:
    """流式收据的判决。**不 import 解释器**。

    "写到一半"与"被改过"必须分开报：前者是 `partial`（能说已证实到第几条），
    后者是 `REFUSED`（链断在改过的那一条）。判据：断点之后还有没有封印行。
    """
    try:
        got = read_stream(data)
    except ValueError as e:
        return {"ok": False, "partial": False, "proven": 0,
                "reasons": [str(e)], "checked": []}
    reasons: list[str] = []
    checked: list[str] = []
    h = got["header"] or {}
    proven = got["proven"]
    partial = False

    if got["broken_at"] is not None:
        tail_seal = any(_line_is_seal(p) for p in (got.get("rest") or []))
        why = got["why"]
        partial = (("截断" in why) or ("没有封印行" in why)) and not tail_seal
        reasons.append(f"event {got['broken_at']}: {why}; "
                       f"proven up to event {proven}")
    if h.get("schema") != SCHEMA_STREAM:
        reasons.append(f"unknown schema: {h.get('schema')!r}")
    else:
        checked.append("schema")
    if h.get("substrate") not in SUBSTRATES:
        reasons.append(f"unknown substrate: {h.get('substrate')!r}")
    else:
        checked.append("substrate")

    prog = h.get("program") or {}
    if not isinstance(prog.get("sha256"), str) or len(prog.get("sha256", "")) != 64:
        reasons.append("program.sha256 missing")
    else:
        checked.append("program.sha256")
        if program_text is not None:
            if sha256_hex(program_text.encode("utf-8")) != prog["sha256"]:
                reasons.append("artifact does not match the receipt")
            else:
                checked.append("artifact")

    if got["complete"]:
        seal = got["seal"] or {}
        if seal.get("count") != proven:
            reasons.append(f"seal count {seal.get('count')!r} != {proven} events")
        else:
            checked.append("count")
        if seal.get("head") != got.get("head"):
            reasons.append("seal head does not match the event chain")
        else:
            checked.append("chain")
        if seal.get("sum") != _seal_sum(h, proven, got.get("head")):
            reasons.append("seal sum does not match the header + chain head")
        else:
            checked.append("seal")

    _check_seal_anchor(prog.get("sha256"), seal_doc, reasons, checked)
    _semantic(got["events"], reasons, checked)
    return {"ok": not reasons, "partial": partial, "proven": proven,
            "reasons": reasons, "checked": checked}


# ---------------------------------------------------------------- 语义面

def _semantic(events: list[dict], reasons: list[str], checked: list[str]) -> None:
    if not events:
        reasons.append("empty receipt")
        return
    for i, e in enumerate(events):
        if e.get("seq") != i + 1:
            reasons.append(f"event {i} has seq {e.get('seq')!r}, expected {i + 1}")
            return
    checked.append("seq")
    last = events[-1]
    if not (("exit" in last) or ("fault" in last) or ("trap" in last)):
        reasons.append("last event is not terminal (no exit/fault/trap)")
    else:
        checked.append("terminal")
    for i, e in enumerate(events[:-1]):
        if "exit" in e or "fault" in e or "trap" in e:
            reasons.append(f"event {i} is terminal but is not last")
            break
    for i, e in enumerate(events):
        if "fault" in e:
            if e["fault"] not in FAULT_CODES:
                reasons.append(f"event {i}: unknown fault code {e['fault']!r}")
            if not e.get("site"):
                reasons.append(f"event {i}: fault without a site")
            break
    for i, e in enumerate(events):
        if "op" in e and not OP_RE.match(e["op"]):
            reasons.append(f"event {i}: op is not an opcode: {e['op']!r}")
            break


def verify(receipt: dict, program_text: str | None = None,
           replay_events: list[dict] | None = None,
           seal_doc: dict | None = None) -> dict:
    """v1 收据的判决（保留：自包含、便于交换）。"""
    reasons: list[str] = []
    checked: list[str] = []

    if receipt.get("schema") != SCHEMA:
        reasons.append(f"unknown schema: {receipt.get('schema')!r}")
    else:
        checked.append("schema")
    if receipt.get("substrate") not in SUBSTRATES:
        reasons.append(f"unknown substrate: {receipt.get('substrate')!r}")
    else:
        checked.append("substrate")

    events = receipt.get("events")
    if not isinstance(events, list):
        return {"ok": False, "reasons": ["events is not a list"], "checked": checked}

    body = {k: v for k, v in receipt.items() if k != "sum"}
    if receipt.get("sum") != sha256_hex(canonical(body)):
        reasons.append("sum does not match the receipt body")
    else:
        checked.append("sum")
    if receipt.get("head") != chain(events):
        reasons.append("event chain head does not recompute")
    else:
        checked.append("chain")
    if receipt.get("count") != len(events):
        reasons.append(f"count {receipt.get('count')!r} != {len(events)} events")
    else:
        checked.append("count")

    prog = receipt.get("program") or {}
    if not isinstance(prog.get("sha256"), str) or len(prog.get("sha256", "")) != 64:
        reasons.append("program.sha256 missing")
    else:
        checked.append("program.sha256")
        if program_text is not None:
            if sha256_hex(program_text.encode("utf-8")) != prog["sha256"]:
                reasons.append("artifact does not match the receipt")
            else:
                checked.append("artifact")

    _check_seal_anchor(prog.get("sha256"), seal_doc, reasons, checked)
    _semantic(events, reasons, checked)

    if replay_events is not None:
        if canonical(replay_events) != canonical(events):
            n = min(len(replay_events), len(events))
            at = next((i for i in range(n)
                       if canonical(replay_events[i]) != canonical(events[i])), n)
            reasons.append(f"replay diverges at event {at + 1}"
                           f" (receipt {len(events)} events, replay "
                           f"{len(replay_events)} events)")
        else:
            checked.append("replay")

    return {"ok": not reasons, "reasons": reasons, "checked": checked}


def verify_any(data: bytes, program_text: str | None = None,
               seal_doc: dict | None = None) -> dict:
    """按魔数分派：v1 一份 JSON，v2 逐行流。"""
    if data.startswith(MAGIC_V2):
        return verify_stream(data, program_text, seal_doc=seal_doc)
    if data.startswith(MAGIC_V1):
        return verify(loads(data), program_text, seal_doc=seal_doc)
    return {"ok": False, "partial": False, "proven": 0,
            "reasons": ["not a run receipt (bad magic)"], "checked": []}


# ---------------------------------------------------------------- 跑的那一侧

def _lvm():
    import lvm  # noqa: PLC0415
    return lvm


def _lvm_hw():
    import lvm_hw  # noqa: PLC0415
    return lvm_hw


def _run_substrate(substrate: str) -> str:
    """`dismemory` 是 IR 里的 marker，解释器侧仍走 `none`（`docs/373` §2）。"""
    return "none" if substrate == "dismemory" else substrate


def _exec_for_receipt(ir_text: str, substrate: str, argv: list[str] | None,
                      journal: Journal) -> tuple[int, bytes, int]:
    import io  # noqa: PLC0415

    buf = io.BytesIO()
    if substrate == "hw_cap":
        hw = _lvm_hw()
        rc = hw.run_ir(ir_text, out=buf, argv=argv, journal=journal)
        step_cap = hw.DEFAULT_STEP_CAP
    else:
        lvm = _lvm()
        rc = lvm.run_ir(ir_text, buf, None, argv, "t0",
                        substrate=_run_substrate(substrate), journal=journal)
        step_cap = lvm.STEP_CAP
    if not journal.closed:
        journal.exit(rc)
    return rc, buf.getvalue(), step_cap


def emit(ir_text: str, substrate: str = "none",
         argv: list[str] | None = None) -> tuple[dict, int, bytes]:
    """跑一遍并收 v1 收据。返回 (receipt, rc, stdout)。"""
    journal = Journal()
    rc, out, step_cap = _exec_for_receipt(ir_text, substrate, argv, journal)
    return build(ir_text, journal, substrate, step_cap, argv), rc, out


def emit_stream(ir_text: str, out_path: str, substrate: str = "none",
                argv: list[str] | None = None,
                crash_after: int | None = None) -> int:
    """跑一遍并**逐条**写 v2 收据；`crash_after=N` 在写完第 N 条后硬退（demo 用）。"""
    step_cap = (_lvm_hw().DEFAULT_STEP_CAP if substrate == "hw_cap"
                else _lvm().STEP_CAP)
    h = header(ir_text, substrate, step_cap, argv)
    written = 0
    with open(out_path, "wb") as f:
        f.write(MAGIC_V2)
        f.write(canonical(h) + b"\n")
        f.flush()

        def sink(rec: dict, head: str) -> None:
            nonlocal written
            line = dict(rec)
            line["h"] = head
            f.write(canonical(line) + b"\n")
            f.flush()
            written += 1
            if crash_after is not None and written >= crash_after:
                f.flush()
                os._exit(7)               # 模拟"进程写到一半被杀"

        journal = Journal(sink=sink)
        rc, _out, _cap = _exec_for_receipt(ir_text, substrate, argv, journal)
        f.write(canonical({"seal": {"count": written, "head": journal.head,
                                    "sum": _seal_sum(h, written,
                                                     journal.head)}}) + b"\n")
    return rc


def replay(ir_text: str, receipt: dict,
           as_substrate: str | None = None) -> dict:
    """独立重跑一遍，逐事件比。**只拿收据与产物** —— 不读原来的 journal。

    `as_substrate` 允许跨基质重放（如拿 `dismemory` 收据在独立的 `hw_cap` 机器上重放，
    验证 `docs/360` 时间桥梁的逐事件同答）。
    """
    sub = as_substrate or receipt.get("substrate", "none")
    if sub not in SUBSTRATES:
        raise ValueError(f"没有这一档基质: {sub!r}")
    journal = Journal()
    rc, _out, _cap = _exec_for_receipt(
        ir_text, sub, list(receipt.get("argv") or ["<ir>"]), journal
    )
    return {"rc": rc, "events": journal.events,
            "verdict": verify(receipt, ir_text, journal.events)}


def replay_any(ir_text: str, data: bytes,
               as_substrate: str | None = None) -> dict:
    """按魔数分派重放：支持 v1 与 v2 流式收据，以及跨基质重放。"""
    if data.startswith(MAGIC_V2):
        verdict = verify_stream(data, ir_text)
        if not verdict["ok"]:
            return {"rc": None, "events": [], "verdict": verdict}
        got = read_stream(data)
        h = got["header"] or {}
        sub = as_substrate or h.get("substrate", "none")
        if sub not in SUBSTRATES:
            raise ValueError(f"没有这一档基质: {sub!r}")
        journal = Journal()
        rc, _out, _cap = _exec_for_receipt(
            ir_text, sub, list(h.get("argv") or ["<ir>"]), journal
        )
        events = got["events"]
        if canonical(journal.events) != canonical(events):
            n = min(len(journal.events), len(events))
            at = next((i for i in range(n)
                       if canonical(journal.events[i]) != canonical(events[i])), n)
            verdict = dict(verdict)
            verdict["ok"] = False
            verdict["reasons"] = list(verdict["reasons"]) + [
                f"replay diverges at event {at + 1}"
                f" (receipt {len(events)} events, replay {len(journal.events)} events)"
            ]
        else:
            verdict = dict(verdict)
            verdict["checked"] = list(verdict["checked"]) + ["replay"]
        return {"rc": rc, "events": journal.events, "verdict": verdict}
    return replay(ir_text, loads(data), as_substrate=as_substrate)


# ---------------------------------------------------------------- CLI

def _print_verdict(got: dict, count: int | None = None) -> int:
    if got.get("ok"):
        n = got.get("proven", count)
        print(f"[RCT] ok: {n} events, checked {', '.join(got['checked'])}")
        return 0
    if got.get("partial"):
        print(f"[RCT] partial: 已证实到第 {got.get('proven', 0)} 条；"
              f"其后未证实（写到一半断了 / 缺少封印行）")
    else:
        print("[RCT] REFUSED:", file=sys.stderr)
    for why in got.get("reasons", []):
        print(f"  - {why}", file=sys.stderr)
    if got.get("proven") and not got.get("ok"):
        print(f"[RCT] 已证实到第 {got['proven']} 条。", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    import argparse  # noqa: PLC0415
    from pathlib import Path  # noqa: PLC0415

    ap = argparse.ArgumentParser(
        prog="lvm_receipt", description="运行收据：事件流哈希链（docs/384）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    e = sub.add_parser("emit", help="跑一份 IR 并写出收据（默认 v2 流式）")
    e.add_argument("--ir", required=True)
    e.add_argument("--out", required=True)
    e.add_argument("--substrate", default="none", choices=SUBSTRATES)
    e.add_argument("--argv", default=None, help="逗号分隔的 guest 命令行")
    e.add_argument("--format", default="stream", choices=("stream", "blob"))
    e.add_argument("--crash-after", type=int, default=None, metavar="N",
                   help="写完第 N 条事件后硬退（演示『写到一半崩』，退出码 7）")

    v = sub.add_parser("verify", help="只核收据（不 import 解释器）")
    v.add_argument("receipt")
    v.add_argument("--ir", default=None, help="顺带核产物绑定")
    v.add_argument("--seal", default=None, help="顺带核静态封印锚定（lvm_seal 产物）")

    r = sub.add_parser("replay", help="第三方重放：只拿收据与产物，逐事件比")
    r.add_argument("receipt")
    r.add_argument("--ir", required=True)
    r.add_argument("--as-substrate", default=None, choices=SUBSTRATES,
                   help="跨基质重放（如用独立的 hw_cap 重放 dismemory/sw_cap 收据）")

    s = sub.add_parser("show", help="打印收据摘要")
    s.add_argument("receipt")

    a = ap.parse_args(argv)

    if a.cmd == "show":
        data = Path(a.receipt).read_bytes()
        if data.startswith(MAGIC_V2):
            got = read_stream(data)
            print(f"[RCT] v2 substrate={got['header'].get('substrate')} "
                  f"proven={got['proven']} complete={got['complete']}")
            print(f"      seal={got['seal']} why={got['why'] or '-'}")
            return 0
        rec = loads(data)
        print(f"[RCT] v1 schema={rec.get('schema')} substrate={rec.get('substrate')} "
              f"events={rec.get('count')} head={str(rec.get('head'))[:16]}…")
        return 0

    if a.cmd == "verify":
        data = Path(a.receipt).read_bytes()
        text = Path(a.ir).read_text(encoding="utf-8") if a.ir else None
        seal_doc = json.loads(Path(a.seal).read_text(encoding="utf-8")) if a.seal else None
        got = verify_any(data, text, seal_doc=seal_doc)
        return _print_verdict(got)

    if a.cmd == "replay":
        data = Path(a.receipt).read_bytes()
        text = Path(a.ir).read_text(encoding="utf-8")
        r2 = replay_any(text, data, as_substrate=a.as_substrate)
        if r2["verdict"]["ok"]:
            print(f"[RCT] replay ok: {len(r2['events'])} events identical "
                  f"(rc={r2['rc']})")
            return 0
        print("[RCT] REPLAY DIVERGED / REFUSED:", file=sys.stderr)
        for why in r2["verdict"]["reasons"]:
            print(f"  - {why}", file=sys.stderr)
        return 1

    text = Path(a.ir).read_text(encoding="utf-8")
    argv_ = a.argv.split(",") if a.argv else None
    if a.format == "blob":
        rec, rc, out = emit(text, a.substrate, argv_)
        Path(a.out).write_bytes(dumps(rec))
        print(f"[RCT] wrote {a.out}: {rec['count']} events, rc={rc}, "
              f"head={rec['head'][:16]}…")
        sys.stdout.buffer.write(bytes(out) if out else b"")
        sys.stdout.buffer.flush()
        return 0
    rc = emit_stream(text, a.out, a.substrate, argv_, a.crash_after)
    print(f"[RCT] wrote {a.out}: stream v2, rc={rc}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
