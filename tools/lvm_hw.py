#!/usr/bin/env python3
"""`hw_cap` 的第二实现：本世代模拟下一代硬件（`docs/360` §3.3，`docs/384` S2/S3）。

它**不 import** `tools/lvm.py` 的运行期（`SwCap` / `Mem` / `Dismem` / `Executor`
一个都不用），也不 import `lomelf` / `lomentc` / `lvm_receipt` / `lvm_seal`：
IR 解析、类型系统、能力路径对象表与指令求值全部独立写在本文件里，只用 Python 标准库。
于是"同一份字节码、两个实现、逐事件同答"里的"两个实现"是真的两条推理路径。

这一档的指针**不是地址**（`docs/373` / `docs/377` / `docs/384` §5.2 的纪律）：

* guest 值里的指针是 `Handle(slot, gen, path, leaf)` —— 不透明的类型化路径句柄，
  没有字节偏移、没有基址、不可相加；
* 槽表 `Slot.cells` 是按路径键控的稀疏格（没有连续字节数组），指针格带能力标签：
  把句柄当整数读出或把整数当指针用都是 **F04**；
* `ptrtoint` / `inttoptr` / 句柄算术 / 字节重解释（宽元素上用 `i8` GEP 或非 `u8`
  字节串）⇒ **F04**；句柄排序 / 句柄相减 / 非 `ptr` 句柄比较 / 非根 `brk` ⇒ **F05**；
* 空指针 ⇒ **F03**；代不符（帧返回退休或 `__loment_free` 退休）⇒ **F02**；
  GEP 下标越界在**派生时** ⇒ **F01**；超 4 GiB 或槽表用尽 ⇒ **F06**；
* 事件里不带 slot / gen / 路径 / 偏移 —— 与 `sw_cap` / `dismemory` 同一份 O（`docs/384` §2）。

S3 覆盖的完整形状：全局常量与字符串、多函数调用与帧退休、GEP 类型化路径（数组/结构/切片）、
聚合值（`insertvalue` / `extractvalue` / 聚合 `load`/`store` / 聚合参数与返回）、
`__loment_alloc` / `__loment_free` 堆对象、`brk` 与标准系统调用（`write` / `read` /
`openat` / `close` / `exit` / `uname` / 虚拟钟 `time`/`clock_gettime`）、`phi` / `switch` /
算术位运算与转型、`command_main` 入口。
"""
from __future__ import annotations

import io
import os
import re
import sys

#: 与 `lvm.py` 同一组故障码（guest 语义，不是工具错误），但不从那里 import。
F01, F02, F03, F04, F05, F06 = 1, 2, 3, 4, 5, 6
_FAULT_NAMES = {
    F01: "F01",
    F02: "F02",
    F03: "F03",
    F04: "F04",
    F05: "F05",
    F06: "F06",
}

_SCALAR_BITS = {"i1": 1, "i8": 8, "i16": 16, "i32": 32, "i64": 64}
_SCALAR_BYTES = {"i1": 1, "i8": 1, "i16": 2, "i32": 4, "i64": 8, "ptr": 8}

MAX_DEPTH = 256
MAX_SLOTS = 1 << 20
DEFAULT_STEP_CAP = 5_000_000
HEAP_SPAN_SIZE = 0x3C0000
ENOSYS = -38

_LINKAGE_WORDS = frozenset({
    "internal", "private", "external", "linkonce", "linkonce_odr", "weak",
    "weak_odr", "common", "appending", "extern_weak", "available_externally",
    "dso_local", "dso_preemptable", "unnamed_addr", "local_unnamed_addr",
    "noundef", "signext", "zeroext", "fastcc", "ccc",
})

_BINARY_OPS = frozenset({
    "add", "sub", "mul", "udiv", "sdiv", "urem", "srem",
    "and", "or", "xor", "shl", "lshr", "ashr",
})

_CAST_OPS = frozenset({
    "trunc", "zext", "sext", "ptrtoint", "inttoptr", "bitcast",
})

_ICMP_PREDS = frozenset({
    "eq", "ne", "ult", "ule", "ugt", "uge", "slt", "sle", "sgt", "sge",
})

_CALL_ASM_RE = re.compile(
    r'^call\s+\S+\s+asm\s+(?:sideeffect\s+)?"([^"]+)"\s*,\s*"([^"]*)"\s*\((.*)\)\s*$',
    re.S,
)
_GLOBAL_RE = re.compile(r"^@([-A-Za-z0-9_.$]+)\s*=\s*(.+)$")
_DECLARE_RE = re.compile(r"^declare\b[^\n]*?@([-A-Za-z0-9_.$]+)\s*\(")
_LABEL_RE = re.compile(r"^([-A-Za-z0-9_.$]+):$")
_SWITCH_RE = re.compile(
    r"^switch\s+(\S+)\s+(\S+)\s*,\s*label\s+%([-A-Za-z0-9_.$]+)\s*\[(.*)\]\s*$",
    re.S,
)
_CASE_RE = re.compile(r"(\w+)\s+(-?\d+)\s*,\s*label\s+%([-A-Za-z0-9_.$]+)")
_PHI_PAIR_RE = re.compile(r"\[\s*(.*?)\s*,\s*%([-A-Za-z0-9_.$]+)\s*\]")
_ATOMIC_RE = re.compile(
    r"^atomicrmw\s+(\w+)\s+ptr\s+(\S+)\s*,\s*(\w+)\s+(\S+)(?:\s+\w+)*$"
)


# ---------------------------------------------------------------- 独立类型与语法切分

def _strip_comment(raw: str) -> str:
    """去掉 `;` 之后的行注释，但不破坏双引号字符串里的 `;`。"""
    in_str = False
    esc = False
    for i, ch in enumerate(raw):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == ";":
            return raw[:i].rstrip()
    return raw.rstrip()


def _split_top(text: str) -> list[str]:
    """按顶层逗号切分，尊重 `{}` / `[]` / `()` / `""` 嵌套。"""
    out: list[str] = []
    cur: list[str] = []
    depth = 0
    in_str = False
    esc = False
    for ch in text:
        if in_str:
            cur.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
            cur.append(ch)
        elif ch in "([{":
            depth += 1
            cur.append(ch)
        elif ch in ")]}":
            depth -= 1
            cur.append(ch)
        elif ch == "," and depth == 0:
            out.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    tail = "".join(cur).strip()
    if tail or out:
        out.append(tail)
    return out


def _parse_type(text: str) -> tuple[str, int]:
    """解析前缀的一个 LLVM 类型词，返回 `(规范类型串, 消费后的下标)`。"""
    n = len(text)
    i = 0
    while i < n and text[i].isspace():
        i += 1
    if i >= n:
        raise ValueError(f"缺少类型: {text!r}")
    ch = text[i]
    if ch in "[{":
        open_c, close_c = ch, ("]" if ch == "[" else "}")
        depth = 0
        j = i
        while j < n:
            if text[j] == open_c:
                depth += 1
            elif text[j] == close_c:
                depth -= 1
                if depth == 0:
                    return text[i:j + 1].strip(), j + 1
            j += 1
        raise ValueError(f"类型括号未闭合: {text!r}")
    j = i
    while j < n and not text[j].isspace() and text[j] not in ",)]}":
        j += 1
    return text[i:j], j


def _is_agg(ty: str) -> bool:
    return ty.startswith("[") or ty.startswith("{")


def _array_parts(ty: str) -> tuple[int, str]:
    inner = ty[1:-1].strip()
    cnt_s, elem = inner.split("x", 1)
    return int(cnt_s.strip()), elem.strip()


def _struct_fields(ty: str) -> list[str]:
    inner = ty[1:-1].strip()
    if not inner:
        return []
    return [f.strip() for f in _split_top(inner) if f.strip()]


def _align_of(ty: str) -> int:
    if ty in _SCALAR_BYTES:
        return _SCALAR_BYTES[ty]
    if ty.startswith("["):
        _n, elem = _array_parts(ty)
        return _align_of(elem)
    if ty.startswith("{"):
        fs = _struct_fields(ty)
        return max((_align_of(f) for f in fs), default=1)
    return 8


def _size_of(ty: str) -> int:
    """只用于槽容量与叶宽，不用于计算任何字节地址。"""
    if ty in _SCALAR_BYTES:
        return _SCALAR_BYTES[ty]
    if ty == "void":
        return 0
    if ty.startswith("["):
        n, elem = _array_parts(ty)
        return n * _size_of(elem)
    if ty.startswith("{"):
        fs = _struct_fields(ty)
        off = 0
        max_a = 1
        for f in fs:
            a = _align_of(f)
            max_a = max(max_a, a)
            rem = off % a
            if rem:
                off += a - rem
            off += _size_of(f)
        rem = off % max_a
        if rem:
            off += max_a - rem
        return off
    raise ValueError(f"未知类型大小: {ty!r}")


def _mask(v: int, ty: str) -> int:
    bits = _SCALAR_BITS.get(ty, 64)
    return int(v) & ((1 << bits) - 1)


def _signed(v: int, ty: str) -> int:
    bits = _SCALAR_BITS.get(ty, 64)
    m = int(v) & ((1 << bits) - 1)
    sign = 1 << (bits - 1)
    return m - (1 << bits) if (m & sign) else m


def _unescape_llvm_bytes(s: str) -> bytes:
    out = bytearray()
    i = 0
    n = len(s)
    while i < n:
        if s[i] == "\\" and i + 2 < n and all(c in "0123456789abcdefABCDEF" for c in s[i + 1:i + 3]):
            out.append(int(s[i + 1:i + 3], 16))
            i += 3
        elif s[i] == "\\" and i + 1 < n and s[i + 1] == "\\":
            out.append(0x5C)
            i += 2
        else:
            out.append(ord(s[i]) & 0xFF)
            i += 1
    return bytes(out)


# ---------------------------------------------------------------- 能力句柄与聚合值

class Handle:
    """guest 侧的指针：**不透明**的 `(slot, gen, path, leaf)`。

    没有基址、没有字节偏移、不能相加或排序。`path` 是类型化结构步骤序列：
    `("E", index, count, width)`（数组元素）或 `("F", index, width)`（结构字段）。
    """

    __slots__ = ("slot", "gen", "path", "leaf")

    def __init__(self, slot: int, gen: int, path: tuple = (),
                 leaf: int = 0) -> None:
        self.slot = slot
        self.gen = gen
        self.path = path
        self.leaf = leaf

    def __repr__(self) -> str:                     # 只给诊断/测试看
        return f"Handle(slot={self.slot}, gen={self.gen}, depth={len(self.path)})"


class Agg:
    """结构化聚合值（数组/结构体）：按字段/元素持值，不把句柄拍扁成字节。"""

    __slots__ = ("ty", "items")

    def __init__(self, ty: str, items: tuple) -> None:
        self.ty = ty
        self.items = items


def _zero_val(ty: str):
    if ty == "ptr":
        return None
    if ty.startswith("["):
        n, elem = _array_parts(ty)
        z = _zero_val(elem)
        return Agg(ty, tuple(z for _ in range(n)))
    if ty.startswith("{"):
        return Agg(ty, tuple(_zero_val(f) for f in _struct_fields(ty)))
    return 0


class HwFault(Exception):
    def __init__(self, kind: int, site) -> None:
        super().__init__(_FAULT_NAMES.get(kind, f"F{kind:02d}"))
        self.kind = kind
        self.site = site


class _HwExit(Exception):
    def __init__(self, code: int) -> None:
        super().__init__(f"exit({code})")
        self.code = code & 0xFF


class _HwTrap(Exception):
    def __init__(self, site) -> None:
        super().__init__("llvm.trap")
        self.site = site


class Slot:
    """槽表里的一颗体：稀疏路径格映射 + 单调代号（没有平坦 bytearray）。"""

    __slots__ = ("gen", "alive", "size", "kind", "cells")

    def __init__(self, size: int, kind: str = "alloca") -> None:
        self.gen = 1
        self.alive = True
        self.size = size
        self.kind = kind
        self.cells: dict[tuple, object] = {}


class Machine:
    """`hw_cap` 能力路径抽象机：槽表 + 路径句柄 + 标签格 + 虚拟系统调用 + 事件流。"""

    def __init__(self, journal=None, out=None, argv: list[str] | None = None,
                 step_cap: int = DEFAULT_STEP_CAP,
                 no_holding: bool | str = False) -> None:
        self.slots: list[Slot | None] = []
        self.journal = journal
        self.out = out
        self.argv = list(argv) if argv is not None else ["<ir>"]
        self.step_cap = int(step_cap)
        self.no_holding = no_holding
        self.site = ("?", "?", 0)
        self.executed = 0
        self.vfds: dict[int, list] = {}
        self.next_vfd = 3
        self.heap_root: Handle = self.alloc(HEAP_SPAN_SIZE, kind="heapspan")

    # ------------------------------------------------------------ 事件钩子（可由降级测试覆写）
    def _record_event(self, site, body: str) -> None:
        if self.journal is not None:
            self.journal.event(site, body)

    def _record_branch(self, taken: bool) -> None:
        if self.journal is not None and hasattr(self.journal, "branch"):
            self.journal.branch(bool(taken))

    def _record_switch(self, choice_idx: int) -> None:
        if self.journal is not None and hasattr(self.journal, "switch_taken"):
            self.journal.switch_taken(int(choice_idx))

    def _record_fault(self, kind: int, site) -> None:
        if self.journal is not None:
            self.journal.fault(kind, site)

    def _record_trap(self, site) -> None:
        if self.journal is not None:
            self.journal.trap(site)

    def _record_exit(self, code: int) -> None:
        if self.journal is not None:
            self.journal.exit(code)

    # ------------------------------------------------------------ 对象表与能力检查
    def alloc(self, size: int, kind: str = "heap") -> Handle:
        sz = max(0, int(size))
        if sz > 0xFFFFFFFF or len(self.slots) >= MAX_SLOTS:
            raise HwFault(F06, self.site)
        self.slots.append(Slot(sz, kind))
        return Handle(len(self.slots) - 1, 1, (), sz)

    def _live(self, h, width: int, need: int = 0) -> Slot:
        if not isinstance(h, Handle):
            if h is None or h == 0:
                raise HwFault(F03, self.site)
            raise HwFault(F04, self.site)          # 整数冒充指针
        if h.slot < 0 or h.slot >= len(self.slots) or self.slots[h.slot] is None:
            raise HwFault(F02, self.site)
        slot = self.slots[h.slot]
        if not slot.alive or slot.gen != h.gen:
            raise HwFault(F02, self.site)          # 已退休（代不符）
        if need + width > h.leaf:
            raise HwFault(F01, self.site)          # 越出当前叶/体
        return slot

    def retire(self, h) -> None:
        """退休 = 代加一 + 标记死亡 + 清空内容；旧句柄及其派生子句柄从此一律 F02。"""
        if not isinstance(h, Handle):
            return
        if 0 <= h.slot < len(self.slots) and self.slots[h.slot] is not None:
            slot = self.slots[h.slot]
            if slot.alive and slot.gen == h.gen:
                slot.gen += 1
                slot.alive = False
                slot.cells.clear()

    # ------------------------------------------------------------ 路径派生（深度 4，无字节偏移）
    def gep(self, h, delta: int, ty: str, rest: list[int]) -> Handle:
        slot = self._live(h, 0)
        path = h.path
        width = _size_of(ty)
        scalar = not _is_agg(ty)
        if delta == 0 and scalar and not (path and path[-1][-1] == width):
            if path:
                # 已经落在更宽/不同宽元素上再用标量 GEP 去指 = 字节重解释（F04）。
                raise HwFault(F04, self.site)
            cnt = (slot.size // width) if width > 0 else 0
            if cnt <= 0:
                raise HwFault(F01, self.site)
            path = (("E", 0, cnt, width),)
        elif delta != 0:
            if path and path[-1][0] == "E" and path[-1][3] == width:
                _k, idx, cnt, w = path[-1]
                nidx = idx + delta
                if nidx < 0 or nidx >= cnt:
                    raise HwFault(F01, self.site)
                path = path[:-1] + (("E", nidx, cnt, w),)
            elif path:
                raise HwFault(F04, self.site)
            else:
                cnt = (slot.size // width) if width > 0 else 0
                if delta < 0 or delta >= cnt:
                    raise HwFault(F01, self.site)
                path = (("E", delta, cnt, width),)
        cur, leaf = ty, width
        for idx in rest:
            if cur.startswith("["):
                n, elem = _array_parts(cur)
                w = _size_of(elem)
                if idx < 0 or idx >= n:
                    raise HwFault(F01, self.site)
                path = path + (("E", idx, n, w),)
                cur, leaf = elem, w
            elif cur.startswith("{"):
                fs = _struct_fields(cur)
                if idx < 0 or idx >= len(fs):
                    raise HwFault(F01, self.site)
                fty = fs[idx]
                w = _size_of(fty)
                path = path + (("F", idx, w),)
                cur, leaf = fty, w
            else:
                raise ValueError(f"GEP 不支持从标量继续下钻: {cur!r}")
        return Handle(h.slot, h.gen, path, leaf)

    # ------------------------------------------------------------ 标签格读/写（含聚合逐叶）
    def _load_at(self, slot: Slot, path: tuple, ty: str):
        if ty.startswith("["):
            n, elem = _array_parts(ty)
            w = _size_of(elem)
            return Agg(ty, tuple(
                self._load_at(slot, path + (("E", i, n, w),), elem)
                for i in range(n)
            ))
        if ty.startswith("{"):
            fs = _struct_fields(ty)
            return Agg(ty, tuple(
                self._load_at(slot, path + (("F", i, _size_of(f)),), f)
                for i, f in enumerate(fs)
            ))
        if ty == "ptr":
            return slot.cells.get(path, None)
        val = slot.cells.get(path, 0)
        if isinstance(val, Handle):
            raise HwFault(F04, self.site)          # 能力格不可当整数读（防指针洗白）
        return _mask(val, ty)

    def _store_at(self, slot: Slot, path: tuple, ty: str, value) -> None:
        if ty.startswith("["):
            n, elem = _array_parts(ty)
            w = _size_of(elem)
            items = value.items if isinstance(value, Agg) else (_zero_val(elem),) * n
            for i in range(n):
                self._store_at(slot, path + (("E", i, n, w),), elem, items[i])
            return
        if ty.startswith("{"):
            fs = _struct_fields(ty)
            items = value.items if isinstance(value, Agg) else tuple(_zero_val(f) for f in fs)
            for i, f in enumerate(fs):
                self._store_at(slot, path + (("F", i, _size_of(f)),), f, items[i])
            return
        if ty == "ptr":
            if value is None:
                slot.cells.pop(path, None)
            else:
                if self.no_holding and isinstance(value, Handle):
                    # ¬H（docs/386 猜想 OL）：禁止将能力句柄写入体中（InBody 违例 ⇒ F04）。
                    # no_holding="strict" 连词法 ptr 槽也禁；no_holding=True 仅允许
                    # 单个局部词法槽（8 字节顶层 alloca），禁止写入堆体/全局体/结构体字段/数组槽。
                    if self.no_holding == "strict" or (
                        slot.kind != "alloca" or path != () or slot.size != 8
                    ):
                        raise HwFault(F04, self.site)
                slot.cells[path] = value
            return
        v = _mask(_scalar(value, self.site), ty)
        if v:
            slot.cells[path] = v
        else:
            slot.cells.pop(path, None)

    def load(self, ty: str, h):
        if _is_agg(ty):
            slot = self._live(h, 0)
            return self._load_at(slot, h.path, ty)
        width = _size_of(ty)
        slot = self._live(h, width)
        return self._load_at(slot, h.path, ty)

    def store(self, ty: str, h, value) -> None:
        if _is_agg(ty):
            slot = self._live(h, 0)
            self._store_at(slot, h.path, ty, value)
            return
        width = _size_of(ty)
        slot = self._live(h, width)
        self._store_at(slot, h.path, ty, value)

    # ------------------------------------------------------------ 字节串（只沿 u8 数组轴）
    def _run_axis(self, h, n: int) -> tuple[Slot, tuple, int, int]:
        slot = self._live(h, 0)
        path = h.path
        if path and path[-1][0] == "E" and path[-1][3] == 1:
            _k, start, cnt, _w = path[-1]
            if n < 0 or start + n > cnt:
                raise HwFault(F01, self.site)
            return slot, path[:-1], start, cnt
        if not path:
            if n < 0 or n > slot.size:
                raise HwFault(F01, self.site)
            return slot, (), 0, slot.size
        raise HwFault(F04, self.site)              # 非 u8 元素上不允许字节串访问

    def get_run(self, h, n: int) -> bytes:
        slot, base, start, cnt = self._run_axis(h, n)
        out = bytearray(n)
        for k in range(n):
            v = slot.cells.get(base + (("E", start + k, cnt, 1),), 0)
            if isinstance(v, Handle):
                raise HwFault(F04, self.site)
            out[k] = int(v) & 0xFF
        return bytes(out)

    def put_run(self, h, data: bytes) -> None:
        slot, base, start, cnt = self._run_axis(h, len(data))
        for k, byte in enumerate(data):
            key = base + (("E", start + k, cnt, 1),)
            if byte:
                slot.cells[key] = byte
            else:
                slot.cells.pop(key, None)

    def cstr(self, h, limit: int = 4096) -> bytes:
        slot = self._live(h, 0)
        path = h.path
        if path:
            if not (path[-1][0] == "E" and path[-1][3] == 1):
                raise HwFault(F04, self.site)
            base, start, cnt = path[:-1], path[-1][1], path[-1][2]
        else:
            base, start, cnt = (), 0, slot.size
        out = bytearray()
        i = start
        while i < cnt and len(out) < limit:
            v = slot.cells.get(base + (("E", i, cnt, 1),), 0)
            if isinstance(v, Handle):
                raise HwFault(F04, self.site)
            c = int(v) & 0xFF
            if c == 0:
                break
            out.append(c)
            i += 1
        return bytes(out)

    # ------------------------------------------------------------ 能力算术/比较/转型检查
    def _check_arith_handle(self, op: str, a, b) -> None:
        ha, hb = isinstance(a, Handle), isinstance(b, Handle)
        if ha or hb:
            if op == "sub" and ha and hb:
                raise HwFault(F05, self.site)      # 句柄差 = 地址序
            raise HwFault(F04, self.site)          # 句柄不是数

    def _check_ptr_cast(self, op: str, val):
        raise HwFault(F04, self.site)              # ptrtoint / inttoptr 均禁止

    def _check_icmp_handle(self, pred: str, ty: str, a, b) -> int | None:
        ha, hb = isinstance(a, Handle), isinstance(b, Handle)
        if not (ha or hb):
            return None
        if ty == "ptr" and pred in ("eq", "ne"):
            same = (
                ha and hb
                and a.slot == b.slot
                and a.gen == b.gen
                and a.path == b.path
            )
            return 1 if (same == (pred == "eq")) else 0
        raise HwFault(F05, self.site)              # 句柄无全序，也不可按整数比

    # ------------------------------------------------------------ 系统调用
    def syscall(self, nr: int, args: list) -> object:
        if nr == 0:                                # read(fd, buf, count)
            fd = _scalar(args[0], self.site)
            cnt = _scalar(args[2], self.site)
            v = self.vfds.get(fd)
            if v is None:
                raise ValueError(f"read: 未知虚拟 fd {fd}")
            data = v[0][v[1]:v[1] + cnt]
            v[1] += len(data)
            self.put_run(args[1], data)
            return len(data)
        if nr == 1:                                # write(fd, buf, count)
            fd = _scalar(args[0], self.site)
            n = _scalar(args[2], self.site)
            data = self.get_run(args[1], n)
            if fd in (1, 2) and self.out is not None:
                self.out.write(data)
                self.out.flush()
            return n
        if nr == 3:                                # close(fd)
            fd = _scalar(args[0], self.site)
            if self.vfds.pop(fd, None) is None:
                raise ValueError(f"close: 未知虚拟 fd {fd}")
            return 0
        if nr == 12:                               # brk(want) —— 只认堆体根
            want = args[0] if args else 0
            if want is None or (not isinstance(want, Handle) and int(want) == 0):
                return self.heap_root
            if not isinstance(want, Handle):
                raise HwFault(F05, self.site)
            self._live(want, 0)
            if want.slot != self.heap_root.slot or want.path:
                raise HwFault(F05, self.site)
            return want
        if nr == 39:                               # getpid
            return os.getpid()
        if nr == 60:                               # exit(code)
            code = _scalar(args[0], self.site) if args else 0
            raise _HwExit(code & 0xFF)
        if nr == 63:                               # uname(buf)
            fields = [b"Linux", b"loment", b"0.1.5", b"#1 LVM T0", b"x86_64", b"(none)"]
            blob = b"".join(f[:64].ljust(65, b"\0") for f in fields)
            self.put_run(args[0], blob)
            return 0
        if nr == 201:                              # time(NULL) —— 确定性虚拟钟
            return self.executed // 1000
        if nr == 228:                              # clock_gettime(id, timespec*)
            ns = self.executed * 1_000_000
            blob = (
                (ns // 1_000_000_000).to_bytes(8, "little", signed=True)
                + (ns % 1_000_000_000).to_bytes(8, "little", signed=True)
            )
            self.put_run(args[1], blob)
            return 0
        if nr == 257:                              # openat(dirfd, path, flags)
            path = self.cstr(args[1])
            if path != b"/proc/self/cmdline":
                raise ValueError(f"openat: 只认识 /proc/self/cmdline，得到 {path!r}")
            fd = self.next_vfd
            self.next_vfd += 1
            raw = b"\x00".join(a.encode("utf-8") for a in self.argv) + b"\x00"
            self.vfds[fd] = [raw, 0]
            return fd
        return ENOSYS


# ---------------------------------------------------------------- 值与算术

def _scalar(v, site) -> int:
    if isinstance(v, Handle):
        raise HwFault(F04, site)                   # 句柄不是数：不许当整数用
    if v is None:
        return 0
    return int(v)


def _arith(op: str, ty: str, a: int, b: int) -> int:
    a_u, b_u = _mask(a, ty), _mask(b, ty)
    if op == "add":
        return _mask(a_u + b_u, ty)
    if op == "sub":
        return _mask(a_u - b_u, ty)
    if op == "mul":
        return _mask(a_u * b_u, ty)
    if op == "and":
        return _mask(a_u & b_u, ty)
    if op == "or":
        return _mask(a_u | b_u, ty)
    if op == "xor":
        return _mask(a_u ^ b_u, ty)
    if op == "shl":
        bits = _SCALAR_BITS.get(ty, 64)
        sh = _signed(b, ty)
        if sh < 0 or sh >= bits:
            raise ValueError(f"非法位移量: {sh}")
        return _mask(a_u << sh, ty)
    if op == "lshr":
        bits = _SCALAR_BITS.get(ty, 64)
        sh = _signed(b, ty)
        if sh < 0 or sh >= bits:
            raise ValueError(f"非法位移量: {sh}")
        return _mask(a_u >> sh, ty)
    if op == "ashr":
        bits = _SCALAR_BITS.get(ty, 64)
        sh = _signed(b, ty)
        if sh < 0 or sh >= bits:
            raise ValueError(f"非法位移量: {sh}")
        return _mask(_signed(a, ty) >> sh, ty)
    if op in ("udiv", "urem"):
        if b_u == 0:
            raise ValueError("除以零")
        return _mask(a_u // b_u if op == "udiv" else a_u % b_u, ty)
    if op in ("sdiv", "srem"):
        sa, sb = _signed(a, ty), _signed(b, ty)
        if sb == 0:
            raise ValueError("除以零")
        q = abs(sa) // abs(sb)
        if (sa < 0) != (sb < 0):
            q = -q
        return _mask(q if op == "sdiv" else (sa - sb * q), ty)
    raise ValueError(f"未知算术指令: {op!r}")


# ---------------------------------------------------------------- 独立 IR 解析

def _parse_define_header(line: str) -> tuple[str, str, list[tuple[str, str]]]:
    """解析 `define [attrs] <ret_ty> @<name>(<params>) [attrs] {`。"""
    at = line.find("@")
    if at < 0:
        raise ValueError(f"define 缺少函数名: {line!r}")
    left = line[len("define"):at].strip()
    while left:
        tok = left.split(None, 1)[0]
        if tok in _LINKAGE_WORDS:
            left = left[len(tok):].strip()
        else:
            break
    ret_ty, _ = _parse_type(left)
    rest = line[at + 1:]
    lp = rest.find("(")
    if lp < 0:
        raise ValueError(f"define 缺少参数表: {line!r}")
    name = rest[:lp].strip()
    # 找匹配的 `)`
    depth = 0
    rp = -1
    for i in range(lp, len(rest)):
        if rest[i] == "(":
            depth += 1
        elif rest[i] == ")":
            depth -= 1
            if depth == 0:
                rp = i
                break
    if rp < 0:
        raise ValueError(f"define 参数表未闭合: {line!r}")
    raw_params = rest[lp + 1:rp].strip()
    params: list[tuple[str, str]] = []
    if raw_params:
        for item in _split_top(raw_params):
            if not item:
                continue
            pty, pos = _parse_type(item)
            tail = item[pos:].strip().split()
            pname = next((t for t in reversed(tail) if t.startswith("%")), None)
            if pname is None:
                raise ValueError(f"形参缺少名称: {item!r}")
            params.append((pty, pname))
    return name, ret_ty, params


def _parse_global_decl(line: str) -> tuple[str, str, str]:
    """解析 `@name = [attrs] (global|constant) <ty> <init>[, align N]`。"""
    m = _GLOBAL_RE.match(line)
    if not m:
        raise ValueError(f"解析不了全局: {line!r}")
    name, rhs = m.group(1), m.group(2)
    m2 = re.search(r"\b(?:global|constant)\s+", rhs)
    if not m2:
        raise ValueError(f"全局缺少 global/constant: {line!r}")
    after = rhs[m2.end():].strip()
    ty, pos = _parse_type(after)
    init = after[pos:].strip()
    # 去掉顶层末尾 `, align N`
    parts = _split_top(init)
    if len(parts) > 1 and parts[-1].startswith("align "):
        init = ", ".join(parts[:-1]).strip()
    return name, ty, init


def parse_module(text: str) -> tuple[list[tuple[str, str, str]], dict[str, dict], set[str]]:
    """独立解析 LLVM IR 子集：返回 `(globals, funcs, externs)`。**不 import lomelf。**"""
    globals_: list[tuple[str, str, str]] = []
    funcs: dict[str, dict] = {}
    externs: set[str] = set()
    cur: dict | None = None
    blk: dict | None = None
    pending_switch: list[str] | None = None

    for raw in text.splitlines():
        line = _strip_comment(raw).strip()
        if not line:
            continue
        if pending_switch is not None:
            pending_switch.append(line)
            if "]" in line:
                blk["instrs"].append(" ".join(pending_switch))
                pending_switch = None
            continue
        if cur is None:
            if line.startswith("define "):
                name, ret_ty, params = _parse_define_header(line)
                cur = {
                    "name": name,
                    "ret_ty": ret_ty,
                    "params": params,
                    "blocks": {},
                    "order": [],
                }
                funcs[name] = cur
                blk = None
                continue
            md = _DECLARE_RE.match(line)
            if md:
                externs.add(md.group(1))
                continue
            if line.startswith("@") and "=" in line:
                globals_.append(_parse_global_decl(line))
                continue
            continue
        if line == "}":
            cur = None
            blk = None
            continue
        ml = _LABEL_RE.match(line)
        if ml and not line.startswith("%"):
            label = ml.group(1)
            blk = {"label": label, "instrs": []}
            cur["blocks"][label] = blk
            cur["order"].append(label)
            continue
        if blk is None:
            # LLVM 允许函数首块省略 `entry:` 标签（如 `@__loment_abort`）。
            blk = {"label": "entry", "instrs": []}
            cur["blocks"]["entry"] = blk
            cur["order"].append("entry")
        if line.startswith("switch ") and "[" in line and "]" not in line:
            pending_switch = [line]
            continue
        blk["instrs"].append(line)
    return globals_, funcs, externs


def parse(text: str) -> dict[str, dict]:
    """保留 S2 接口：只返回函数字典。"""
    _, funcs, _ = parse_module(text)
    return funcs


def _split_assign(ins: str) -> tuple[str | None, str]:
    eq = ins.find("=")
    if eq > 0:
        lhs = ins[:eq].strip()
        if lhs.startswith("%") and " " not in lhs and '"' not in lhs:
            return lhs, ins[eq + 1:].strip()
    return None, ins


def _strip_align(parts: list[str]) -> list[str]:
    if len(parts) > 1 and parts[-1].startswith("align "):
        return parts[:-1]
    return parts


def _eval_val(ty: str, tok: str, vals: dict, globals_map: dict, site):
    tok = tok.strip()
    if tok.startswith("%"):
        if tok not in vals:
            raise ValueError(f"未定义的值: {tok}")
        return vals[tok]
    if tok == "null":
        return None
    if tok in ("undef", "zeroinitializer"):
        return _zero_val(ty)
    if tok == "true":
        return 1
    if tok == "false":
        return 0
    if tok.startswith("@"):
        name = tok[1:]
        if name in globals_map:
            return globals_map[name]
        raise ValueError(f"未定义的全局: {tok}")
    sign = 1
    body = tok
    if body.startswith("-"):
        sign, body = -1, body[1:]
    if body.isdigit():
        return sign * int(body)
    raise ValueError(f"读不懂的操作数: {tok!r} (ty={ty!r})")


def _typed_operand(text: str, vals: dict, globals_map: dict, site):
    ty, pos = _parse_type(text.strip())
    tok = text.strip()[pos:].strip()
    return _eval_val(ty, tok, vals, globals_map, site)


def _init_global_value(m: Machine, slot: Slot, path: tuple, ty: str,
                       init: str, globals_map: dict) -> None:
    init = init.strip()
    if not init or init in ("zeroinitializer", "undef"):
        return
    if init.startswith('c"') and init.endswith('"'):
        raw = _unescape_llvm_bytes(init[2:-1])
        n = len(raw)
        if ty.startswith("["):
            n, _elem = _array_parts(ty)
        for i, b in enumerate(raw[:n]):
            if b:
                slot.cells[path + (("E", i, n, 1),)] = b
        return
    if ty.startswith("[") and init.startswith("[") and init.endswith("]"):
        n, elem = _array_parts(ty)
        w = _size_of(elem)
        parts = _split_top(init[1:-1].strip())
        for i, item in enumerate(parts[:n]):
            ety, pos = _parse_type(item)
            _init_global_value(m, slot, path + (("E", i, n, w),),
                               ety, item[pos:].strip(), globals_map)
        return
    if ty.startswith("{") and init.startswith("{") and init.endswith("}"):
        fs = _struct_fields(ty)
        parts = _split_top(init[1:-1].strip())
        for i, (fty, item) in enumerate(zip(fs, parts)):
            _t, pos = _parse_type(item)
            _init_global_value(m, slot, path + (("F", i, _size_of(fty)),),
                               fty, item[pos:].strip(), globals_map)
        return
    if ty == "ptr":
        v = _eval_val("ptr", init, {}, globals_map, m.site)
        if v is not None:
            slot.cells[path] = v
        return
    v = _mask(_eval_val(ty, init, {}, globals_map, m.site), ty)
    if v:
        slot.cells[path] = v


# ---------------------------------------------------------------- 执行

def _exec_fn(m: Machine, funcs: dict[str, dict], globals_map: dict[str, Handle],
             externs: set[str], fn: dict, arg_vals: list, depth: int):
    if depth > MAX_DEPTH:
        raise ValueError(f"栈溢出（调用深度上限 {MAX_DEPTH}）")
    vals: dict = {}
    for k, (_pty, pname) in enumerate(fn["params"]):
        vals[pname] = arg_vals[k] if k < len(arg_vals) else 0
    frame_objs: list[Handle] = []
    label = fn["order"][0] if fn["order"] else "entry"
    prev: str | None = None
    steps = 0
    try:
        while True:
            blk = fn["blocks"].get(label)
            if blk is None:
                raise ValueError(f"{fn['name']}: 没有块 {label}")
            pending_phi: list[tuple[str, object]] = []
            jumped: str | None = None
            for idx, ins in enumerate(blk["instrs"]):
                m.site = (fn["name"], blk["label"], idx)
                m.executed += 1
                steps += 1
                if steps > m.step_cap:
                    raise ValueError(f"步数上限 {m.step_cap}: {fn['name']}:{blk['label']}#{idx}")
                dst, body = _split_assign(ins)
                m._record_event(m.site, body)
                op = body.split()[0] if body.split() else ""

                if op == "phi":
                    ty, pos = _parse_type(body[len("phi "):])
                    pairs = _PHI_PAIR_RE.findall(body[len("phi ") + pos:])
                    found = False
                    for val_s, from_lbl in pairs:
                        if from_lbl == prev:
                            v = _eval_val(ty, val_s, vals, globals_map, m.site)
                            if dst is not None:
                                pending_phi.append((dst, v))
                            found = True
                            break
                    if not found:
                        raise ValueError(f"phi 没有来自 {prev!r} 的入边: {body!r}")
                    continue

                if pending_phi:
                    for pd, pv in pending_phi:
                        vals[pd] = pv
                    pending_phi = []

                if op == "alloca":
                    ty, _ = _parse_type(body[len("alloca "):])
                    h = m.alloc(max(1, _size_of(ty)), kind="alloca")
                    frame_objs.append(h)
                    if dst is not None:
                        vals[dst] = h
                    continue

                if op == "getelementptr":
                    rest = body[len("getelementptr"):].strip()
                    if rest.startswith("inbounds"):
                        rest = rest[len("inbounds"):].strip()
                    ty, pos = _parse_type(rest)
                    parts = _split_top(rest[pos:].lstrip(", "))
                    base = _typed_operand(parts[0], vals, globals_map, m.site)
                    idxs = [
                        _scalar(_typed_operand(p, vals, globals_map, m.site), m.site)
                        for p in parts[1:]
                    ]
                    res = m.gep(base, idxs[0], ty, idxs[1:])
                    if dst is not None:
                        vals[dst] = res
                    continue

                if op == "load":
                    ty, pos = _parse_type(body[len("load "):])
                    parts = _strip_align(_split_top(body[len("load ") + pos:].lstrip(", ")))
                    ptr = _typed_operand(parts[0], vals, globals_map, m.site)
                    res = m.load(ty, ptr)
                    if dst is not None:
                        vals[dst] = res
                    continue

                if op == "store":
                    ty, pos = _parse_type(body[len("store "):])
                    parts = _strip_align(_split_top(body[len("store ") + pos:].lstrip(", ")))
                    val = _eval_val(ty, parts[0], vals, globals_map, m.site)
                    ptr = _typed_operand(parts[1], vals, globals_map, m.site)
                    m.store(ty, ptr, val)
                    continue

                if op == "insertvalue":
                    agg_ty, pos = _parse_type(body[len("insertvalue "):])
                    parts = _split_top(body[len("insertvalue ") + pos:].lstrip(", "))
                    agg = _eval_val(agg_ty, parts[0], vals, globals_map, m.site)
                    val = _typed_operand(parts[1], vals, globals_map, m.site)
                    fidx = int(parts[2].strip())
                    if not isinstance(agg, Agg):
                        agg = _zero_val(agg_ty)
                    items = list(agg.items)
                    items[fidx] = val
                    if dst is not None:
                        vals[dst] = Agg(agg_ty, tuple(items))
                    continue

                if op == "extractvalue":
                    agg_ty, pos = _parse_type(body[len("extractvalue "):])
                    parts = _split_top(body[len("extractvalue ") + pos:].lstrip(", "))
                    agg = _eval_val(agg_ty, parts[0], vals, globals_map, m.site)
                    fidx = int(parts[1].strip())
                    if not isinstance(agg, Agg):
                        agg = _zero_val(agg_ty)
                    if dst is not None:
                        vals[dst] = agg.items[fidx]
                    continue

                if op in _BINARY_OPS:
                    rest = body[len(op):].strip()
                    while rest.startswith(("nuw ", "nsw ", "exact ")):
                        rest = rest.split(" ", 1)[1].strip()
                    ty, pos = _parse_type(rest)
                    a_s, b_s = _split_top(rest[pos:].strip())
                    a = _eval_val(ty, a_s, vals, globals_map, m.site)
                    b = _eval_val(ty, b_s, vals, globals_map, m.site)
                    m._check_arith_handle(op, a, b)
                    if dst is not None:
                        vals[dst] = _arith(op, ty, _scalar(a, m.site), _scalar(b, m.site))
                    continue

                if op in _CAST_OPS:
                    rest = body[len(op):].strip()
                    fty, pos = _parse_type(rest)
                    after = rest[pos:].strip()
                    val_s, tty = after.rsplit(" to ", 1)
                    tty = tty.strip()
                    v = _eval_val(fty, val_s.strip(), vals, globals_map, m.site)
                    if op in ("ptrtoint", "inttoptr"):
                        res = m._check_ptr_cast(op, v)
                    elif op == "bitcast":
                        if fty == "ptr" and tty == "ptr":
                            res = v
                        else:
                            res = _mask(_scalar(v, m.site), tty)
                    elif op == "trunc":
                        res = _mask(_scalar(v, m.site), tty)
                    elif op == "zext":
                        res = _mask(_scalar(v, m.site), fty)
                    else:  # sext
                        res = _mask(_signed(_scalar(v, m.site), fty), tty)
                    if dst is not None:
                        vals[dst] = res
                    continue

                if op == "icmp":
                    rest = body[len("icmp "):].strip()
                    pred, rest = rest.split(None, 1)
                    if pred not in _ICMP_PREDS:
                        raise ValueError(f"没有这个 icmp: {pred!r}")
                    ty, pos = _parse_type(rest)
                    a_s, b_s = _split_top(rest[pos:].strip())
                    a = _eval_val(ty, a_s, vals, globals_map, m.site)
                    b = _eval_val(ty, b_s, vals, globals_map, m.site)
                    hres = m._check_icmp_handle(pred, ty, a, b)
                    if hres is not None:
                        res = hres
                    else:
                        ai, bi = _scalar(a, m.site), _scalar(b, m.site)
                        if pred == "eq":
                            res = int(_mask(ai, ty) == _mask(bi, ty))
                        elif pred == "ne":
                            res = int(_mask(ai, ty) != _mask(bi, ty))
                        elif pred == "ult":
                            res = int(_mask(ai, ty) < _mask(bi, ty))
                        elif pred == "ule":
                            res = int(_mask(ai, ty) <= _mask(bi, ty))
                        elif pred == "ugt":
                            res = int(_mask(ai, ty) > _mask(bi, ty))
                        elif pred == "uge":
                            res = int(_mask(ai, ty) >= _mask(bi, ty))
                        elif pred == "slt":
                            res = int(_signed(ai, ty) < _signed(bi, ty))
                        elif pred == "sle":
                            res = int(_signed(ai, ty) <= _signed(bi, ty))
                        elif pred == "sgt":
                            res = int(_signed(ai, ty) > _signed(bi, ty))
                        else:  # sge
                            res = int(_signed(ai, ty) >= _signed(bi, ty))
                    if dst is not None:
                        vals[dst] = res
                    continue

                if op == "select":
                    parts = _split_top(body[len("select "):].strip())
                    cond = _scalar(_typed_operand(parts[0], vals, globals_map, m.site), m.site)
                    va = _typed_operand(parts[1], vals, globals_map, m.site)
                    vb = _typed_operand(parts[2], vals, globals_map, m.site)
                    if dst is not None:
                        vals[dst] = va if cond else vb
                    continue

                if op == "atomicrmw":
                    ma = _ATOMIC_RE.match(body)
                    if not ma or ma.group(1) != "add":
                        raise ValueError(f"atomicrmw 只实现 add: {body!r}")
                    ptr = _eval_val("ptr", ma.group(2), vals, globals_map, m.site)
                    ty, rhs_s = ma.group(3), ma.group(4)
                    rhs = _scalar(_eval_val(ty, rhs_s, vals, globals_map, m.site), m.site)
                    old = _scalar(m.load(ty, ptr), m.site)
                    m.store(ty, ptr, _mask(old + rhs, ty))
                    if dst is not None:
                        vals[dst] = old
                    continue

                if op == "call":
                    ma = _CALL_ASM_RE.match(body)
                    if ma:
                        asm_name, _spec, argtext = ma.groups()
                        if asm_name != "syscall":
                            raise ValueError(f"不支持的内联 asm: {asm_name!r}")
                        sargs = [
                            _typed_operand(s, vals, globals_map, m.site)
                            for s in _split_top(argtext) if s
                        ]
                        nr = _scalar(sargs[0], m.site)
                        res = m.syscall(nr, sargs[1:])
                        if dst is not None:
                            vals[dst] = res
                        continue
                    call_rest = body[len("call "):].strip()
                    if call_rest.startswith("void"):
                        call_rest = call_rest[4:].strip()
                    else:
                        _rty, pos = _parse_type(call_rest)
                        call_rest = call_rest[pos:].strip()
                    mc = re.match(r"^@([-A-Za-z0-9_.$]+)\s*\((.*)\)\s*$", call_rest, re.S)
                    if not mc:
                        raise ValueError(f"解析不了调用: {body!r}")
                    callee, raw_args = mc.group(1), mc.group(2).strip()
                    cargs = [
                        _typed_operand(s, vals, globals_map, m.site)
                        for s in (_split_top(raw_args) if raw_args else []) if s
                    ]
                    if callee == "llvm.trap":
                        raise _HwTrap(m.site)
                    if callee == "__loment_alloc":
                        sz = _scalar(cargs[0], m.site)
                        res = m.alloc(max(1, sz), kind="heap")
                        if dst is not None:
                            vals[dst] = res
                        continue
                    if callee == "__loment_free":
                        m.retire(cargs[0])
                        if dst is not None:
                            vals[dst] = 0
                        continue
                    if callee in externs and callee not in funcs:
                        raise ValueError(f"不支持 extern 调用: {callee}")
                    cfn = funcs.get(callee)
                    if cfn is None:
                        raise ValueError(f"没有这个函数: {callee}")
                    if len(cargs) != len(cfn["params"]):
                        raise ValueError("实参个数与形参不符")
                    res = _exec_fn(m, funcs, globals_map, externs, cfn, cargs, depth + 1)
                    if dst is not None:
                        vals[dst] = res
                    continue

                if op == "br":
                    labels = re.findall(r"label\s+%([-A-Za-z0-9_.$]+)", body)
                    if not labels:
                        raise ValueError(f"读不懂的 br: {body!r}")
                    if len(labels) == 1 and "," not in body:
                        jumped = labels[0]
                        break
                    cond_s = _split_top(body[len("br "):].strip())[0]
                    cond = _typed_operand(cond_s, vals, globals_map, m.site)
                    if isinstance(cond, Handle):
                        raise HwFault(F05, m.site)
                    taken = bool(_scalar(cond, m.site))
                    m._record_branch(taken)
                    jumped = labels[0] if taken else labels[-1]
                    break

                if op == "switch":
                    ms = _SWITCH_RE.match(body)
                    if not ms:
                        raise ValueError(f"读不懂的 switch: {body!r}")
                    sty, sval_s, default_lbl, cases_s = ms.groups()
                    sv = _scalar(_eval_val(sty, sval_s, vals, globals_map, m.site), m.site)
                    jumped = default_lbl
                    sw_choice = 0
                    for cidx, (cty, cval_s, clbl) in enumerate(_CASE_RE.findall(cases_s), start=1):
                        if _mask(sv, cty) == _mask(int(cval_s), cty):
                            jumped = clbl
                            sw_choice = cidx
                            break
                    m._record_switch(sw_choice)
                    break

                if op == "ret":
                    rest = body[len("ret"):].strip()
                    if not rest or rest == "void":
                        return 0
                    return _typed_operand(rest, vals, globals_map, m.site)

                if op == "unreachable":
                    raise ValueError("执行到 unreachable")

                raise ValueError(f"这一档还没实现: {ins!r}")

            if jumped is None:
                return 0
            prev = blk["label"]
            label = jumped
    finally:
        # 帧返回 = 本帧的 `alloca` 槽全部退休（代加一）；跨函数逃逸句柄从此 F02。
        for h in frame_objs:
            m.retire(h)


def _build_argv_handles(m: Machine, argv: list[str]) -> tuple[Handle, int]:
    """为 `command_main(ptr %argv, i32 %argc)` 合成类型化 argv 数组。"""
    argc = len(argv)
    arr = m.alloc(max(8, argc * 8), kind="argv")
    for i, item in enumerate(argv):
        raw = item.encode("utf-8") + b"\x00"
        sh = m.alloc(len(raw), kind="argv_str")
        m.put_run(sh, raw)
        elem_h = m.gep(arr, 0, f"[{max(1, argc)} x ptr]", [i])
        m.store("ptr", elem_h, sh)
    return arr, argc


def run_ir(text: str, out=None, argv: list[str] | None = None,
           journal=None, step_cap: int = DEFAULT_STEP_CAP,
           machine: Machine | None = None,
           no_holding: bool | str = False) -> int:
    """跑完 → 退出码（0..255 / 100+kind / 132）。事件走 `journal`（鸭子类型）。"""
    globals_, funcs, externs = parse_module(text)
    if "_start" in funcs:
        entry_kind, entry_fn = "_start", funcs["_start"]
    elif "command_main" in funcs:
        entry_kind, entry_fn = "command_main", funcs["command_main"]
    elif "main" in funcs:
        entry_kind, entry_fn = "main", funcs["main"]
    else:
        raise ValueError("没有 `_start`")

    m = machine if machine is not None else Machine(
        journal=journal, out=out, argv=argv, step_cap=step_cap,
        no_holding=no_holding,
    )
    if machine is not None:
        if journal is not None:
            m.journal = journal
        if out is not None:
            m.out = out
        if argv is not None:
            m.argv = list(argv)

    globals_map: dict[str, Handle] = {}
    for gname, gty, _ginit in globals_:
        globals_map[gname] = m.alloc(max(1, _size_of(gty)), kind="global")
    for gname, gty, ginit in globals_:
        gh = globals_map[gname]
        _init_global_value(m, m.slots[gh.slot], (), gty, ginit, globals_map)

    try:
        if entry_kind == "_start":
            _exec_fn(m, funcs, globals_map, externs, entry_fn, [], 0)
            return 0
        if entry_kind == "main":
            rc = _exec_fn(m, funcs, globals_map, externs, entry_fn, [], 0)
            return _scalar(rc, m.site) & 0xFF
        argv_h, argc = _build_argv_handles(m, m.argv)
        rc = _exec_fn(m, funcs, globals_map, externs, entry_fn, [argv_h, argc], 0)
        return _scalar(rc, m.site) & 0xFF
    except _HwExit as e:
        m._record_exit(e.code)
        return e.code
    except _HwTrap as e:
        m._record_trap(e.site)
        return 132
    except HwFault as e:
        site = e.site or m.site
        m._record_fault(e.kind, site)
        return 100 + e.kind


def main(argv: list[str] | None = None) -> int:
    import argparse  # noqa: PLC0415
    from pathlib import Path  # noqa: PLC0415

    ap = argparse.ArgumentParser(prog="lvm_hw",
                                 description="hw_cap 第二实现（docs/360 §3.3 / docs/384 S3）")
    ap.add_argument("ir", help="IR 文件")
    ap.add_argument("--events", action="store_true", help="打印事件流")
    a = ap.parse_args(argv)
    text = Path(a.ir).read_text(encoding="utf-8")
    events: list = []
    buf = io.BytesIO()
    rc = run_ir(text, out=buf, journal=_Collector(events) if a.events else None)
    if buf.getvalue():
        sys.stdout.buffer.write(buf.getvalue())
        sys.stdout.buffer.flush()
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

    def trap(self, site) -> None:
        self.sink.append({"seq": len(self.sink) + 1,
                          "site": f"{site[0]}:{site[1]}#{site[2]}",
                          "trap": True})

    def exit(self, code: int) -> None:
        self.sink.append({"seq": len(self.sink) + 1, "exit": int(code)})


if __name__ == "__main__":
    sys.exit(main())
