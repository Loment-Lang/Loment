#!/usr/bin/env python3
"""`hw_cap` 的第二实现：本世代模拟下一代硬件（`docs/360` §3.3，`docs/384` S2）。

它**不 import** `tools/lvm.py` 的运行期（`SwCap` / `Mem` / `Executor` 一个都不用），
也不 import `lomelf` 的解析器：IR 只按本文件里的最小子集自己读。于是
"同一份字节码、两个实现、逐事件同答"里的"两个实现"是真的两条推理路径。

这一档的指针**不是地址**（`docs/373` / `docs/377` 的纪律）：

* guest 值里的指针是 `Handle(slot, gen)` —— 一个不可加的值，没有 `base + offset`；
* `ptrtoint` / `inttoptr` / 句柄参与 `add`/`sub` ⇒ **F04**；句柄比较 ⇒ **F05**；
* 空指针 ⇒ **F03**；代不符（已退休）⇒ **F02**；越出对象 ⇒ **F01**；
* 事件里不带 slot / gen / 偏移 —— 与 `sw_cap` 那侧完全同一份 O（`docs/384` §2）。

今天的最小闭环只认这些指令：`alloca` / `load` / `store` / `add` / `sub` /
`icmp` / `br` / `ret`，单函数 `_start`、i64 与指针两种值。**不主张**它是完整的
LVM；边界写在 `docs/384` §6 的 S2 一栏。
"""
from __future__ import annotations

import re
import sys

#: 与 `lvm.py` 同一组故障码（guest 语义，不是工具错误），但不从那里 import。
F01, F02, F03, F04, F05 = 1, 2, 3, 4, 5
_FAULT_NAMES = {F01: "F01", F02: "F02", F03: "F03", F04: "F04", F05: "F05"}

_TY_SIZE = {"i1": 1, "i8": 1, "i16": 2, "i32": 4, "i64": 8, "ptr": 8}


class Handle:
    """guest 侧的指针：**不透明**的 (slot, gen)。没有偏移、没有基址、不能相加。"""

    __slots__ = ("slot", "gen")

    def __init__(self, slot: int, gen: int) -> None:
        self.slot = slot
        self.gen = gen

    def __repr__(self) -> str:                     # 只给诊断/测试看
        return f"Handle(slot={self.slot}, gen={self.gen})"


class HwFault(Exception):
    def __init__(self, kind: int, site) -> None:
        super().__init__(_FAULT_NAMES.get(kind, f"F{kind:02d}"))
        self.kind = kind
        self.site = site


class Slot:
    __slots__ = ("gen", "size", "bytes")

    def __init__(self, size: int) -> None:
        self.gen = 1
        self.size = size
        self.bytes = bytearray(size)


class Machine:
    """最小 `hw_cap` 机器：对象表 + 不透明句柄 + 事件流。"""

    def __init__(self, journal=None) -> None:
        self.slots: list[Slot | None] = []
        self.journal = journal
        self.site = ("?", "?", 0)
        self.executed = 0

    # ------------------------------------------------------------ 对象表
    def alloc(self, size: int) -> Handle:
        self.slots.append(Slot(size))
        return Handle(len(self.slots) - 1, 1)

    def _live(self, h: Handle, width: int, need: int = 0) -> Slot:
        if not isinstance(h, Handle):
            if h is None or h == 0:
                raise HwFault(F03, self.site)
            raise HwFault(F04, self.site)        # 一个整数冒充指针
        if h.slot >= len(self.slots) or self.slots[h.slot] is None:
            raise HwFault(F02, self.site)
        slot = self.slots[h.slot]
        if slot.gen != h.gen:
            raise HwFault(F02, self.site)        # 已退休（代不符）
        if need + width > slot.size:
            raise HwFault(F01, self.site)        # 这一档没有"隔壁"
        return slot

    def load(self, ty: str, h) -> int:
        width = _TY_SIZE.get(ty, 8)
        slot = self._live(h, width)
        return int.from_bytes(slot.bytes[0:width], "little", signed=False)

    def store(self, ty: str, h, value: int) -> None:
        width = _TY_SIZE.get(ty, 8)
        slot = self._live(h, width)
        slot.bytes[0:width] = int(value).to_bytes(width, "little", signed=False)

    def retire(self, h: Handle) -> None:
        """退休 = 代加一；旧句柄从此 F02（序号不复用）。"""
        if isinstance(h, Handle) and h.slot < len(self.slots) and self.slots[h.slot]:
            self.slots[h.slot].gen += 1


# ---------------------------------------------------------------- 值
def _scalar(v, site) -> int:
    if isinstance(v, Handle):
        raise HwFault(F04, site)                 # 句柄不是数：不许 ptrtoint
    return int(v)


# ---------------------------------------------------------------- 解析
def _clean(line: str) -> str:
    return line.split(";", 1)[0].rstrip()


def parse(text: str) -> dict:
    """最小 IR 解析：一个 `_start`、若干块、每块若干指令。**不是通用 LLVM 前端。**"""
    funcs: dict = {}
    cur = None
    blk = None
    for raw in text.splitlines():
        line = _clean(raw).strip()
        if not line:
            continue
        if line.startswith("define "):
            name = line.split("@", 1)[1].split("(", 1)[0]
            cur = {"name": name, "blocks": {}}
            funcs[name] = cur
            blk = None
            continue
        if line == "}":
            cur = None
            blk = None
            continue
        if cur is None:
            continue                              # 全局 / 声明：这一档用不到
        if line.endswith(":") and not line.startswith("%"):
            label = line[:-1].strip()
            blk = {"label": label, "instrs": []}
            cur["blocks"][label] = blk
            continue
        if blk is None:
            raise ValueError(f"指令不在块里: {line!r}")
        blk["instrs"].append(line)
    return funcs


def _split_assign(ins: str) -> tuple[str | None, str]:
    if "=" in ins and ins.split("=", 1)[0].strip().startswith("%"):
        dst, rest = ins.split("=", 1)
        return dst.strip(), rest.strip()
    return None, ins


def _operand(tok: str, vals: dict, site):
    tok = tok.strip()
    if tok.startswith("%"):
        if tok not in vals:
            raise ValueError(f"未定义的值: {tok}")
        return vals[tok]
    if tok == "null":
        return None
    if tok.startswith("@"):
        return "GLOBAL"                          # 全局在这一档不参与最小闭环
    sign = 1
    if tok.startswith("-"):
        sign, tok = -1, tok[1:]
    if tok.isdigit():
        return sign * int(tok)
    raise ValueError(f"读不懂的操作数: {tok!r}")


def _ty_of(text: str, prefix: str) -> str:
    """`load i64, ptr %p` 里取第一个类型词。"""
    rest = text[len(prefix):].strip()
    return rest.split(",", 1)[0].strip().split()[0]


def _ptr_of(text: str, prefix: str) -> str:
    """取 `ptr %p` 里的 `%p`。"""
    rest = text[len(prefix):].strip()
    idx = rest.rfind("ptr ")
    if idx < 0:
        raise ValueError(f"没有 ptr 操作数: {text!r}")
    return rest[idx + 4:].split(",")[0].strip()


# ---------------------------------------------------------------- 执行
def run_ir(text: str, journal=None) -> int:
    """跑完 → 退出码（0 / 100+kind）。事件走 `journal`（鸭子类型，与 `lvm.py` 同一份）。"""
    funcs = parse(text)
    if "_start" not in funcs:
        raise ValueError("没有 `_start`")
    m = Machine(journal)
    fn = funcs["_start"]
    label = "entry" if "entry" in fn["blocks"] else next(iter(fn["blocks"]))
    vals: dict = {}
    try:
        while True:
            blk = fn["blocks"][label]
            jumped = None
            for idx, ins in enumerate(blk["instrs"]):
                m.site = (fn["name"], blk["label"], idx)
                m.executed += 1
                dst, body = _split_assign(ins)
                if journal is not None:
                    journal.event(m.site, body)
                op = body.split()[0] if body.split() else ""
                if op == "alloca":
                    vals[dst] = m.alloc(_TY_SIZE.get(body.split()[1], 8))
                    continue
                if op == "load":
                    ty = _ty_of(body, "load")
                    ptr = _operand(_ptr_of(body, "load"), vals, m.site)
                    vals[dst] = m.load(ty, ptr)
                    continue
                if op == "store":
                    parts = body[len("store "):].split(",", 1)
                    ty = parts[0].split()[0]
                    val = _operand(" ".join(parts[0].split()[1:]), vals, m.site)
                    ptr = _operand(_ptr_of(body, "store"), vals, m.site)
                    m.store(ty, ptr, _scalar(val, m.site))
                    continue
                if op in ("add", "sub"):
                    rest = body[len(op) + 1:].strip()
                    ty, args = rest.split(" ", 1)
                    a_s, b_s = [x.strip() for x in args.split(",", 1)]
                    a = _scalar(_operand(a_s, vals, m.site), m.site)
                    b = _scalar(_operand(b_s, vals, m.site), m.site)
                    vals[dst] = (a + b) if op == "add" else (a - b)
                    continue
                if op == "icmp":
                    rest = body[len("icmp "):].strip()
                    cond, rest = rest.split(" ", 1)
                    _ty, args = rest.split(" ", 1)
                    a_s, b_s = [x.strip() for x in args.split(",", 1)]
                    a = _operand(a_s, vals, m.site)
                    b = _operand(b_s, vals, m.site)
                    if isinstance(a, Handle) or isinstance(b, Handle):
                        raise HwFault(F05, m.site)   # 句柄没有序
                    a, b = int(a), int(b)
                    if cond == "eq":
                        vals[dst] = int(a == b)
                    elif cond == "ne":
                        vals[dst] = int(a != b)
                    elif cond == "slt":
                        vals[dst] = int(a < b)
                    elif cond == "ult":
                        vals[dst] = int(a & 0xFFFFFFFFFFFFFFFF
                                        < b & 0xFFFFFFFFFFFFFFFF)
                    else:
                        raise ValueError(f"没有这个 icmp: {cond!r}")
                    continue
                if op == "br":
                    labels = re.findall(r"label\s+%([A-Za-z0-9_.$]+)", body)
                    if not labels:
                        raise ValueError(f"读不懂的 br: {body!r}")
                    if len(labels) == 1 and "," not in body:
                        jumped = labels[0]
                        break
                    cond = _operand(body[len("br "):].split(",", 1)[0].split()[-1],
                                    vals, m.site)
                    if isinstance(cond, Handle):
                        raise HwFault(F05, m.site)
                    jumped = labels[0] if _scalar(cond, m.site) else labels[-1]
                    break
                if op == "ret":
                    return 0
                raise ValueError(f"这一档还没实现: {ins!r}")
            if jumped is None:
                return 0
            label = jumped
    except HwFault as e:
        site = e.site or m.site
        if journal is not None:
            journal.fault(e.kind, site)
        return 100 + e.kind


def main(argv: list[str] | None = None) -> int:
    import argparse  # noqa: PLC0415
    from pathlib import Path  # noqa: PLC0415

    ap = argparse.ArgumentParser(prog="lvm_hw",
                                 description="hw_cap 第二实现（docs/360 §3.3）")
    ap.add_argument("ir", help="IR 文件")
    ap.add_argument("--events", action="store_true", help="打印事件流")
    a = ap.parse_args(argv)
    text = Path(a.ir).read_text(encoding="utf-8")
    events: list = []
    rc = run_ir(text, journal=_Collector(events) if a.events else None)
    if a.events:
        for e in events:
            print(e)
    print(f"[HW] rc={rc}")
    return 0


class _Collector:
    def __init__(self, sink: list) -> None:
        self.sink = sink

    def event(self, site, text: str) -> None:
        op = text.split()[0] if text.split() else "?"
        rec = {"seq": len(self.sink) + 1,
               "site": f"{site[0]}:{site[1]}#{site[2]}", "op": op}
        if op in ("load", "store"):
            toks = text.split()
            if len(toks) > 1:
                rec["ty"] = toks[1].rstrip(",")
        self.sink.append(rec)

    def fault(self, kind: int, site) -> None:
        self.sink.append({"seq": len(self.sink) + 1,
                          "site": f"{site[0]}:{site[1]}#{site[2]}",
                          "fault": _FAULT_NAMES[kind]})

    def exit(self, code: int) -> None:
        self.sink.append({"seq": len(self.sink) + 1, "exit": int(code)})


if __name__ == "__main__":
    sys.exit(main())
