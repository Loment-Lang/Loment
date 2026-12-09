#!/usr/bin/env python3
"""pangu_hw.py — PANGU-PH1（盘古一号）下一代后硬件双平面微架构仿真器（`docs/391`）。

彻底打破 1945 冯·诺依曼「单体可信平地址硅片」假设，实装下一代计算机硬件所需的 7 个核心硬件子系统
（第 8 子系统「可综合级 Verilog-2001 RTL 编译器与逐周期仿真器」见 `tools/pangu_rtl.py`）：

  1. **PH1-ISA（定宽 64 位带 2-bit 分类前缀的无地址能力路径指令集）**：
     硬件 4 门即可识别 `00=ALU/CFG`、`01=MEM/CAP`、`10=EFFECT/DOM`、`11=EPOCH/CKPT`（硅片内消去 W1）。
  2. **HCU（128 位带 1-bit 不可伪造标签硬件能力单元 + 单周期 GenRAM + 硬件 `¬H` 闸位）**：
     派生期单周期查界（F01）、释放/退帧单周期代号自增 O(1) 撤销（F02）、空句柄（F03）、
     整数洗白 / 字节重解释 / 硬件 `CSR_NO_HOLDING` 禁句柄入体（F04）、跨句柄序比较（F05）、
     槽上限（F06）、权能掩码拒绝（F07）、跨域隔离违规（F08）。
  3. **双平面硅片 + 硬件效果提交缓冲（Dual-Plane Silicon + HardwareECB）**：
     盲算推测平面（Plane A，支持注入硬件勘误 / 木马副作用 / Spectre 瞬态 / 吞故障）与
     非推测裁决平面（Plane B）物理分离；外部副作用全部扣押在 `HardwareECB` 内，仅在 Plane B
     （及可选异构商团）一致放行时原子提交，否则单周期 `ECB_SQUASH` 归零（0 泄漏）。
  4. **硬件反压零丢包证物压缩器（HWT + 内联 HCHAIN）**：
     有界硬件 FIFO（每字打包 64 位 TNT 分支比特）+ 内联 SHA-256 哈希链。
     PH1 强制模式 `backpressure=True` 满时自动插拍反压盲算核（0 丢包）；
     对照旧 Intel PT 模式 `backpressure=False` 溢出置位 `CSR_AUX_TRUNCATED` 并被闸门大声拒收。
  5. **硬件确定性纪元快照与恢复（P5 进硅片：`PH1C\\x01`）**：
     任意指令周期 K 序列化完整架构状态（PC / 调用栈 / GenRAM / 分体单元 / 域表 / HWT / ECB / 周期数），
     在新实例上恢复后退出码、事件链头、TNT 位流、已提交副作用与总周期数逐位相同。
  6. **硬件创世 AND 门衰减与多域隔离（HGEN，W4 进硅片）**：
     每硬件域持 64 位 `CAPMASK` 与预算寄存器；`DOM_SPAWN` 用硬件与门保证 `child_mask = parent_mask & req_mask`
     （严格模式越权报 F07）；子域越权调用只在本域触发 F07/F08，绝不拖垮父域。
  7. **硬件跨域恒定时间与零侧信道分体（HISO，补齐机密性）**：
     物理分体 SRAM + 跨域切换清空分支预测器 + 确定性逻辑时钟；自带跨域非干扰验证器
     `verify_timing_noninterference`，并在旧共享缓存模式下先红证伪缓存逐出侧信道。

100% Python 标准库零顶层仓库 import；CLI 挂接 `python tools/loment.py pangu ...`。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import zlib
from dataclasses import dataclass, field
from pathlib import Path

SCHEMA = 1
MAGIC_PH1_CKPT = b"PH1C\x01"
GENESIS_HEAD = hashlib.sha256(b"loment/receipt/1").hexdigest()

# ---------------------------------------------------------------- 故障码（F01–F08）
F01_BOUNDS = 1
F02_DANGLING = 2
F03_NULL = 3
F04_TAG_OR_HOLDING = 4
F05_NO_ORDER = 5
F06_LIMIT = 6
F07_CAP_DENIED = 7
F08_DOMAIN = 8

FAULT_NAMES = {
    F01_BOUNDS: "F01",
    F02_DANGLING: "F02",
    F03_NULL: "F03",
    F04_TAG_OR_HOLDING: "F04",
    F05_NO_ORDER: "F05",
    F06_LIMIT: "F06",
    F07_CAP_DENIED: "F07",
    F08_DOMAIN: "F08",
}

# ---------------------------------------------------------------- 硬件 2-bit 操作码分类前缀（消除 W1）
CLS_ALU_CFG = 0b00
CLS_MEM_CAP = 0b01
CLS_EFFECT_DOM = 0b10
CLS_EPOCH_CKPT = 0b11

OP_TO_CLASS = {
    "add": CLS_ALU_CFG, "sub": CLS_ALU_CFG, "mul": CLS_ALU_CFG,
    "udiv": CLS_ALU_CFG, "sdiv": CLS_ALU_CFG, "urem": CLS_ALU_CFG, "srem": CLS_ALU_CFG,
    "and": CLS_ALU_CFG, "or": CLS_ALU_CFG, "xor": CLS_ALU_CFG,
    "shl": CLS_ALU_CFG, "lshr": CLS_ALU_CFG, "ashr": CLS_ALU_CFG,
    "icmp": CLS_ALU_CFG, "select": CLS_ALU_CFG,
    "zext": CLS_ALU_CFG, "sext": CLS_ALU_CFG, "trunc": CLS_ALU_CFG,
    "phi": CLS_ALU_CFG, "br": CLS_ALU_CFG, "switch": CLS_ALU_CFG,
    "call": CLS_ALU_CFG, "ret": CLS_ALU_CFG,
    "insertvalue": CLS_ALU_CFG, "extractvalue": CLS_ALU_CFG,
    "unreachable": CLS_ALU_CFG,
    "alloca": CLS_MEM_CAP, "getelementptr": CLS_MEM_CAP,
    "load": CLS_MEM_CAP, "store": CLS_MEM_CAP, "atomicrmw": CLS_MEM_CAP,
    "ptrtoint": CLS_MEM_CAP, "inttoptr": CLS_MEM_CAP,
    "cap_alloc": CLS_MEM_CAP, "cap_free": CLS_MEM_CAP,
    "syscall": CLS_EFFECT_DOM, "trap": CLS_EFFECT_DOM,
    "dom_spawn": CLS_EFFECT_DOM, "eff_emit": CLS_EFFECT_DOM, "eff_commit": CLS_EFFECT_DOM,
    "ckpt_save": CLS_EPOCH_CKPT, "ckpt_restore": CLS_EPOCH_CKPT,
}

# ---------------------------------------------------------------- 硬件 64 位能力掩码位（HGEN / W4）
CAP_IO_WRITE = 1 << 0
CAP_IO_READ = 1 << 1
CAP_HEAP_ALLOC = 1 << 2
CAP_SPAWN = 1 << 3
CAP_NET = 1 << 4
CAP_MMIO = 1 << 5
CAP_CKPT = 1 << 6
CAP_ALL = (CAP_IO_WRITE | CAP_IO_READ | CAP_HEAP_ALLOC
           | CAP_SPAWN | CAP_NET | CAP_MMIO | CAP_CKPT)

MAX_SLOTS = 131_072
DEFAULT_STEP_CAP = 5_000_000

_STR_OR_COMMENT_RE = re.compile(r'"(?:\\.|[^"\\])*"|(;[^\n]*)')
_DEFINE_RE = re.compile(r"^define\b[^\n]*?@([-A-Za-z0-9_.$]+)\s*\(([^)]*)\)")
_DECLARE_RE = re.compile(r"^declare\b[^\n]*?@([-A-Za-z0-9_.$]+)\s*\(")
_GLOBAL_RE = re.compile(r"^@([-A-Za-z0-9_.$]+)\s*=\s*(?:internal\s+)?(?:constant|global)\s+(.*)$")
_LABEL_RE = re.compile(r"^([-A-Za-z0-9_.$]+):\s*$")
_ASSIGN_RE = re.compile(r"^(%[-A-Za-z0-9_.$]+)\s*=\s*(.*)$")
_CALL_ASM_RE = re.compile(r'^call\b[^"]*\basm\b[^"]*"([^"]+)"\s*,\s*"([^"]*)"\s*\((.*)\)\s*$', re.S)
_DIRECT_CALL_RE = re.compile(r"^call\b(?:(?!\basm\b).)*?@([-A-Za-z0-9_.$]+)\s*\((.*)\)\s*$", re.S)
_PHI_PAIR_RE = re.compile(r"\[\s*([^,\]]+?)\s*,\s*%([-A-Za-z0-9_.$]+)\s*\]")
_BR_LABELS_RE = re.compile(r"label\s+%([-A-Za-z0-9_.$]+)")
_SWITCH_RE = re.compile(
    r"^switch\s+(i\d+)\s+([^,]+),\s*label\s+%([-A-Za-z0-9_.$]+)\s*\[(.*)\]\s*$", re.S
)
_CASE_RE = re.compile(r"(i\d+)\s+(-?\d+)\s*,\s*label\s+%([-A-Za-z0-9_.$]+)")
_ATOMIC_RE = re.compile(
    r"^atomicrmw\s+(\w+)\s+ptr\s+([%@][-A-Za-z0-9_.$]+)\s*,\s*(i\d+)\s+([^,\s]+)"
)
_INT_BITS = {"i1": 1, "i8": 8, "i16": 16, "i32": 32, "i64": 64}


def canonical_bytes(obj: object) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _strip_comment(line: str) -> str:
    return _STR_OR_COMMENT_RE.sub(lambda m: "" if m.group(1) else m.group(0), line)


def _split_top(s: str) -> list[str]:
    out: list[str] = []
    depth, start = 0, 0
    for m in re.finditer(r'"(?:\\.|[^"\\])*"|[{\[\(}\]\),]', s):
        tok = m.group(0)
        if tok in "{[(":
            depth += 1
        elif tok in "}])":
            depth -= 1
        elif tok == "," and depth == 0:
            out.append(s[start:m.start()].strip())
            start = m.end()
    tail = s[start:].strip()
    return out + ([tail] if tail else [])


def _parse_type(s: str) -> tuple[str, int]:
    s0 = s.lstrip()
    lead = len(s) - len(s0)
    if s0.startswith(("{", "[")):
        open_c, close_c = s0[0], ("}" if s0[0] == "{" else "]")
        depth = 0
        for i, ch in enumerate(s0):
            if ch == open_c:
                depth += 1
            elif ch == close_c:
                depth -= 1
                if depth == 0:
                    return s0[:i + 1], lead + i + 1
        raise ValueError(f"未闭合复合类型: {s!r}")
    m = re.match(r"^(ptr|void|i\d+)", s0)
    if not m:
        raise ValueError(f"无法解析类型: {s!r}")
    return m.group(1), lead + m.end()


def _is_agg(ty: str) -> bool:
    return ty.startswith(("{", "["))


def _array_parts(ty: str) -> tuple[int, str]:
    m = re.match(r"^\[\s*(\d+)\s*x\s*(.+)\]$", ty.strip())
    if not m:
        raise ValueError(f"非法数组类型: {ty!r}")
    return int(m.group(1)), m.group(2).strip()


def _struct_fields(ty: str) -> list[str]:
    return [f.strip() for f in _split_top(ty.strip()[1:-1].strip()) if f.strip()]


def _size_of(ty: str) -> int:
    t = ty.strip()
    if t == "void":
        return 0
    if t == "ptr":
        return 8
    if t in _INT_BITS:
        return max(1, (_INT_BITS[t] + 7) // 8)
    if t.startswith("["):
        n, elem = _array_parts(t)
        return n * _size_of(elem)
    if t.startswith("{"):
        return sum(_size_of(f) for f in _struct_fields(t))
    return 8


def _mask(v: int, ty: str) -> int:
    bits = _INT_BITS.get(ty, 64)
    return int(v) & ((1 << bits) - 1)


def _signed(v: int, ty: str) -> int:
    bits = _INT_BITS.get(ty, 64)
    m = (1 << bits) - 1
    u = int(v) & m
    return u - (1 << bits) if u & (1 << (bits - 1)) else u


def _decode_cstr(lit: str) -> bytes:
    raw = lit[2:-1]
    out = bytearray()
    i = 0
    while i < len(raw):
        if raw[i] == "\\" and i + 2 < len(raw):
            hx = raw[i + 1:i + 3]
            if all(c in "0123456789abcdefABCDEF" for c in hx):
                out.append(int(hx, 16))
                i += 3
                continue
        out.append(ord(raw[i]))
        i += 1
    return bytes(out)


# ================================================================ 1. PH1-ISA 与 IR 编译器

@dataclass(frozen=True)
class PH1Instr:
    """定宽 64 位带 2-bit 分类前缀的 PH1 硬件指令。"""

    site: tuple[str, str, int]
    op_class: int
    op: str
    dst: str | None
    body: str


@dataclass
class PH1Program:
    sha256: str
    ir_bytes: int
    globals_list: list[tuple[str, str, str]]
    funcs: dict[str, dict]
    externs: set[str]
    entry: str
    class_counts: dict[int, int]


def decode_op_class(body: str) -> tuple[str, int]:
    toks = body.split()
    op = toks[0] if toks else ""
    if op == "call":
        if 'asm ' in body and '"syscall"' in body:
            return "syscall", CLS_EFFECT_DOM
        if "@llvm.trap" in body:
            return "trap", CLS_EFFECT_DOM
        if "@__loment_alloc" in body:
            return "cap_alloc", CLS_MEM_CAP
        if "@__loment_free" in body:
            return "cap_free", CLS_MEM_CAP
    return op, OP_TO_CLASS.get(op, CLS_ALU_CFG)


def compile_ir_to_ph1(ir_text: str) -> PH1Program:
    """将 LLVM IR 编译为带硬件 2-bit 分类前缀与精确站点的 `PH1Program`。"""
    raw = ir_text.encode("utf-8")
    globals_list: list[tuple[str, str, str]] = []
    funcs: dict[str, dict] = {}
    externs: set[str] = set()
    class_counts = {CLS_ALU_CFG: 0, CLS_MEM_CAP: 0, CLS_EFFECT_DOM: 0, CLS_EPOCH_CKPT: 0}

    lines = ir_text.splitlines()
    i = 0
    n = len(lines)
    while i < n:
        s = _strip_comment(lines[i]).strip()
        i += 1
        if not s:
            continue
        md = _DECLARE_RE.match(s)
        if md:
            externs.add(md.group(1))
            continue
        mg = _GLOBAL_RE.match(s)
        if mg:
            gname, rest = mg.group(1), mg.group(2).strip()
            gty, pos = _parse_type(rest)
            ginit = rest[pos:].strip()
            globals_list.append((gname, gty, ginit))
            continue
        mf = _DEFINE_RE.match(s)
        if not mf:
            continue
        fname, raw_params = mf.group(1), mf.group(2).strip()
        params: list[tuple[str, str]] = []
        if raw_params:
            for pp in _split_top(raw_params):
                pty, pos = _parse_type(pp)
                pname = pp[pos:].strip().split()[-1]
                params.append((pty, pname))
        blocks: dict[str, list[PH1Instr]] = {}
        order: list[str] = []
        cur_lbl: str | None = None
        while i < n:
            ln = _strip_comment(lines[i]).strip()
            i += 1
            if not ln:
                continue
            if ln == "}":
                break
            ml = _LABEL_RE.match(ln)
            if ml:
                cur_lbl = ml.group(1)
                blocks[cur_lbl] = []
                order.append(cur_lbl)
                continue
            if cur_lbl is None:
                cur_lbl = "entry"
                blocks[cur_lbl] = []
                order.append(cur_lbl)
            if ln.startswith("switch ") and "[" in ln and "]" not in ln:
                parts = [ln]
                while i < n:
                    nxt = _strip_comment(lines[i]).strip()
                    i += 1
                    if nxt:
                        parts.append(nxt)
                    if "]" in nxt:
                        break
                ln = " ".join(parts)
            ma = _ASSIGN_RE.match(ln)
            dst, body = (ma.group(1), ma.group(2).strip()) if ma else (None, ln)
            op_tag, cls_id = decode_op_class(body)
            class_counts[cls_id] = class_counts.get(cls_id, 0) + 1
            idx = len(blocks[cur_lbl])
            blocks[cur_lbl].append(PH1Instr(
                site=(fname, cur_lbl, idx), op_class=cls_id,
                op=op_tag, dst=dst, body=body,
            ))
        funcs[fname] = {"name": fname, "params": params, "order": order, "blocks": blocks}

    entry = None
    for cand in ("_start", "main", "command_main"):
        if cand in funcs:
            entry = cand
            break
    if entry is None:
        raise ValueError("PH1 编译失败：缺少 _start / main / command_main 入口")
    return PH1Program(
        sha256=sha256_hex(raw), ir_bytes=len(raw),
        globals_list=globals_list, funcs=funcs, externs=externs,
        entry=entry, class_counts=class_counts,
    )


# ================================================================ 2. HCU / HWT / ECB / HGEN 硬件状态

class PH1Fault(Exception):
    def __init__(self, kind: int, site: tuple[str, str, int], detail: str = "") -> None:
        super().__init__(f"{FAULT_NAMES.get(kind, f'F{kind:02d}')} at {site}: {detail}")
        self.kind = kind
        self.site = site
        self.detail = detail


class _PH1Exit(Exception):
    def __init__(self, code: int) -> None:
        self.code = code & 0xFF


class _PH1Trap(Exception):
    def __init__(self, site: tuple[str, str, int]) -> None:
        self.site = site


@dataclass(frozen=True)
class HWCap:
    """128 位带 1-bit 硬件标签的能力路径描述符（无地址、不可伪造）。"""

    slot: int
    gen: int
    path: tuple
    leaf: int
    perms: int = 0b1111
    domain_id: int = 0

    def to_dict(self) -> dict:
        return {
            "__hwcap__": True,
            "slot": self.slot, "gen": self.gen,
            "path": [list(step) for step in self.path],
            "leaf": self.leaf, "perms": self.perms, "domain_id": self.domain_id,
        }

    @classmethod
    def from_dict(cls, d: dict) -> HWCap:
        return cls(
            slot=int(d["slot"]), gen=int(d["gen"]),
            path=tuple(tuple(x) for x in d["path"]),
            leaf=int(d["leaf"]), perms=int(d["perms"]), domain_id=int(d["domain_id"]),
        )


@dataclass(frozen=True)
class HWAgg:
    ty: str
    items: tuple

    def to_dict(self) -> dict:
        return {"__hwagg__": True, "ty": self.ty, "items": [_ser_val(x) for x in self.items]}

    @classmethod
    def from_dict(cls, d: dict) -> HWAgg:
        return cls(ty=str(d["ty"]), items=tuple(_deser_val(x) for x in d["items"]))


def _ser_val(v):
    if isinstance(v, HWCap):
        return v.to_dict()
    if isinstance(v, HWAgg):
        return v.to_dict()
    return v


def _deser_val(v):
    if isinstance(v, dict):
        if v.get("__hwcap__"):
            return HWCap.from_dict(v)
        if v.get("__hwagg__"):
            return HWAgg.from_dict(v)
    return v


@dataclass
class GenEntry:
    """硬件 GenRAM + 物理分体单元表条目。"""

    gen: int
    alive: bool
    size: int
    kind: str
    domain_id: int
    cells: dict[tuple, object] = field(default_factory=dict)


@dataclass
class DomainReg:
    """硬件域控制寄存器组（HGEN：CAPMASK + 预算 + 深度）。"""

    domain_id: int
    parent_id: int | None
    capmask: int
    heap_budget: int
    heap_used: int
    step_budget: int
    steps_used: int
    depth: int
    max_depth: int


class WitnessFIFO:
    """硬件反压零丢包证物压缩器（HWT）+ 内联 SHA-256 哈希链（HCHAIN）。"""

    def __init__(self, fifo_depth: int = 4, word_bits: int = 64,
                 backpressure: bool = True) -> None:
        self.fifo_depth = max(1, int(fifo_depth))
        self.word_bits = max(1, int(word_bits))
        self.backpressure = bool(backpressure)
        self.pending_bits: list[str] = []
        self.fifo_words: list[str] = []
        self.drained_tnt: list[str] = []
        self.switches: list[int] = []
        self.stall_cycles = 0
        self.dropped_bits = 0
        self.truncated = False
        self.head = GENESIS_HEAD
        self.event_count = 0
        self.events: list[dict] = []
        self.closed = False

    def _step_chain(self, ev: dict) -> None:
        self.head = sha256_hex(self.head.encode("ascii") + b"\n" + canonical_bytes(ev))
        self.events.append(ev)
        self.event_count += 1

    def record_event(self, site: tuple[str, str, int], body: str) -> None:
        if self.closed:
            return
        toks = body.split()
        op = toks[0] if toks else "?"
        ev: dict = {"seq": self.event_count + 1,
                    "site": f"{site[0]}:{site[1]}#{site[2]}", "op": op}
        if op in ("load", "store") and len(toks) > 1:
            ev["ty"] = toks[1].rstrip(",")
        self._step_chain(ev)

    def record_branch(self, taken: bool) -> int:
        """推入 1-bit TNT；满字时入 FIFO；FIFO 满时按 backpressure 决定反压停顿或置截断位。"""
        bit = "1" if taken else "0"
        self.pending_bits.append(bit)
        stalls = 0
        if len(self.pending_bits) >= self.word_bits:
            word = "".join(self.pending_bits)
            self.pending_bits.clear()
            if len(self.fifo_words) >= self.fifo_depth:
                if self.backpressure:
                    # 硬件反压：停顿盲算核 1 拍以排空 1 个 FIFO 字 —— 永不丢包！
                    self.drained_tnt.append(self.fifo_words.pop(0))
                    self.stall_cycles += 1
                    stalls = 1
                    self.fifo_words.append(word)
                else:
                    # 旧 Intel PT 行为：不反压直接丢包并锁存 CSR_AUX_TRUNCATED
                    self.dropped_bits += len(word)
                    self.truncated = True
            else:
                self.fifo_words.append(word)
        return stalls

    def record_switch(self, choice_idx: int) -> None:
        self.switches.append(int(choice_idx))

    def record_fault(self, kind: int, site: tuple[str, str, int]) -> None:
        if not self.closed:
            self._step_chain({
                "seq": self.event_count + 1,
                "site": f"{site[0]}:{site[1]}#{site[2]}",
                "fault": FAULT_NAMES.get(kind, f"F{kind:02d}"),
            })
            self.closed = True

    def record_trap(self, site: tuple[str, str, int]) -> None:
        if not self.closed:
            self._step_chain({
                "seq": self.event_count + 1,
                "site": f"{site[0]}:{site[1]}#{site[2]}",
                "trap": True,
            })
            self.closed = True

    def record_exit(self, code: int) -> None:
        if not self.closed:
            self._step_chain({"seq": self.event_count + 1, "exit": int(code)})
            self.closed = True

    def flush_tnt(self) -> str:
        while self.fifo_words:
            self.drained_tnt.append(self.fifo_words.pop(0))
        if self.pending_bits:
            self.drained_tnt.append("".join(self.pending_bits))
            self.pending_bits.clear()
        return "".join(self.drained_tnt)

    def to_dict(self) -> dict:
        return {
            "fifo_depth": self.fifo_depth,
            "word_bits": self.word_bits,
            "backpressure": self.backpressure,
            "pending_bits": list(self.pending_bits),
            "fifo_words": list(self.fifo_words),
            "drained_tnt": list(self.drained_tnt),
            "switches": list(self.switches),
            "stall_cycles": self.stall_cycles,
            "dropped_bits": self.dropped_bits,
            "truncated": self.truncated,
            "head": self.head,
            "event_count": self.event_count,
            "events": list(self.events),
            "closed": self.closed,
        }

    @classmethod
    def from_dict(cls, d: dict) -> WitnessFIFO:
        w = cls(d["fifo_depth"], d["word_bits"], d["backpressure"])
        w.pending_bits = list(d["pending_bits"])
        w.fifo_words = list(d["fifo_words"])
        w.drained_tnt = list(d["drained_tnt"])
        w.switches = list(d["switches"])
        w.stall_cycles = int(d["stall_cycles"])
        w.dropped_bits = int(d["dropped_bits"])
        w.truncated = bool(d["truncated"])
        w.head = str(d["head"])
        w.event_count = int(d["event_count"])
        w.events = list(d["events"])
        w.closed = bool(d["closed"])
        return w


class HardwareECB:
    """硬件效果提交缓冲（Hardware Effect Commit Buffer）：所有外部副作用过闸门前绝不落外部引脚。"""

    def __init__(self) -> None:
        self.pending: list[dict] = []
        self.committed: list[dict] = []
        self.squashed_count = 0

    def enqueue(self, effect: dict) -> None:
        self.pending.append(dict(effect))

    def commit_all(self) -> list[dict]:
        released = list(self.pending)
        self.committed.extend(released)
        self.pending.clear()
        return released

    def squash(self) -> int:
        n = len(self.pending)
        self.squashed_count += n
        self.pending.clear()
        return n

    def to_dict(self) -> dict:
        return {
            "pending": list(self.pending),
            "committed": list(self.committed),
            "squashed_count": self.squashed_count,
        }

    @classmethod
    def from_dict(cls, d: dict) -> HardwareECB:
        e = cls()
        e.pending = list(d["pending"])
        e.committed = list(d["committed"])
        e.squashed_count = int(d["squashed_count"])
        return e


# ================================================================ 3. PH1 显式状态单核（支持任意周期快照）

@dataclass
class _FrameState:
    fn_name: str
    blk: str
    idx: int
    prev: str | None
    vals: dict[str, object]
    frame_caps: list[HWCap]
    pending_phi: list[tuple[str, object]]
    ret_dst: str | None

    def to_dict(self) -> dict:
        return {
            "fn_name": self.fn_name,
            "blk": self.blk,
            "idx": self.idx,
            "prev": self.prev,
            "vals": {k: _ser_val(v) for k, v in self.vals.items()},
            "frame_caps": [c.to_dict() for c in self.frame_caps],
            "pending_phi": [[k, _ser_val(v)] for k, v in self.pending_phi],
            "ret_dst": self.ret_dst,
        }

    @classmethod
    def from_dict(cls, d: dict) -> _FrameState:
        return cls(
            fn_name=str(d["fn_name"]),
            blk=str(d["blk"]),
            idx=int(d["idx"]),
            prev=d["prev"],
            vals={k: _deser_val(v) for k, v in d["vals"].items()},
            frame_caps=[HWCap.from_dict(x) for x in d["frame_caps"]],
            pending_phi=[(x[0], _deser_val(x[1])) for x in d["pending_phi"]],
            ret_dst=d["ret_dst"],
        )


class PH1Core:
    """PANGU-PH1 显式状态周期精确核心：支持 HCU / GenRAM / HWT / ECB / HGEN / P5 快照。"""

    def __init__(self, prog: PH1Program, *,
                 no_holding: bool = False,
                 fifo_depth: int = 4,
                 word_bits: int = 64,
                 backpressure: bool = True,
                 root_capmask: int = CAP_ALL,
                 heap_budget: int = 16 * 1024 * 1024,
                 step_cap: int = DEFAULT_STEP_CAP,
                 max_depth: int = 4,
                 active_domain: int = 0) -> None:
        self.prog = prog
        self.no_holding = bool(no_holding)
        self.step_cap = int(step_cap)
        self.genram: list[GenEntry] = []
        self.globals_map: dict[str, HWCap] = {}
        self.domains: dict[int, DomainReg] = {
            0: DomainReg(
                domain_id=0, parent_id=None, capmask=int(root_capmask),
                heap_budget=int(heap_budget), heap_used=0,
                step_budget=int(step_cap), steps_used=0,
                depth=0, max_depth=int(max_depth),
            )
        }
        self.active_domain = int(active_domain)
        self.hwt = WitnessFIFO(fifo_depth=fifo_depth, word_bits=word_bits,
                               backpressure=backpressure)
        self.ecb = HardwareECB()
        self.cycles = 0
        self.executed = 0
        self.halted = False
        self.rc: int | None = None
        self.fault_kind: int | None = None
        self.fault_site: tuple[str, str, int] | None = None
        self.site: tuple[str, str, int] = (prog.entry, prog.funcs[prog.entry]["order"][0], 0)
        self.stack: list[_FrameState] = []

        # 初始化全局只读/数据分体与入口帧
        self._init_globals()
        efn = prog.funcs[prog.entry]
        self.stack.append(_FrameState(
            fn_name=prog.entry, blk=efn["order"][0], idx=0, prev=None,
            vals={}, frame_caps=[], pending_phi=[], ret_dst=None,
        ))

    def _init_globals(self) -> None:
        for gname, gty, _ginit in self.prog.globals_list:
            self.globals_map[gname] = self.alloc_bank(
                max(1, _size_of(gty)), kind="global", domain_id=-1, charge_budget=False,
            )
        for gname, gty, ginit in self.prog.globals_list:
            cap = self.globals_map[gname]
            self._init_global_cells(self.genram[cap.slot], (), gty, ginit)

    def _init_global_cells(self, entry: GenEntry, path: tuple, ty: str, init: str) -> None:
        s = init.strip()
        if not s or s == "zeroinitializer":
            return
        if ty.startswith("["):
            n, elem = _array_parts(ty)
            w = _size_of(elem)
            if s.startswith('c"') and s.endswith('"') and elem == "i8":
                bs = _decode_cstr(s)
                for idx in range(min(n, len(bs))):
                    if bs[idx]:
                        entry.cells[path + (("E", idx, n, 1),)] = bs[idx]
                return
            if s.startswith("[") and s.endswith("]"):
                for idx, item in enumerate(_split_top(s[1:-1].strip())):
                    if idx >= n:
                        break
                    et, pos = _parse_type(item)
                    self._init_global_cells(entry, path + (("E", idx, n, w),), et, item[pos:].strip())
            return
        if ty.startswith("{") and s.startswith("{") and s.endswith("}"):
            for idx, item in enumerate(_split_top(s[1:-1].strip())):
                ft, pos = _parse_type(item)
                self._init_global_cells(entry, path + (("F", idx, _size_of(ft)),), ft, item[pos:].strip())
            return
        if ty == "ptr":
            if s.startswith("@") and s[1:] in self.globals_map:
                entry.cells[path] = self.globals_map[s[1:]]
            return
        if s.lstrip("-").isdigit():
            v = _mask(int(s, 10), ty)
            if v:
                entry.cells[path] = v

    # ------------------------------------------------------------ HGEN 硬件创世衰减
    def dom_spawn(self, parent_id: int, req_mask: int, heap_budget: int,
                  step_budget: int, *, strict: bool = True) -> int:
        """硬件 AND 门创世衰减（`docs/357` G1/G3/W4 进硅片）。"""
        p = self.domains[parent_id]
        if not (p.capmask & CAP_SPAWN):
            raise PH1Fault(F07_CAP_DENIED, self.site, "parent domain lacks CAP_SPAWN")
        if p.depth + 1 > p.max_depth:
            raise PH1Fault(F07_CAP_DENIED, self.site, f"depth {p.depth + 1} > max_depth {p.max_depth}")
        if strict and (req_mask & ~p.capmask):
            raise PH1Fault(F07_CAP_DENIED, self.site, "CAPMASK escalation refused by hardware gate")
        if heap_budget < 0 or heap_budget > p.heap_budget:
            raise PH1Fault(F07_CAP_DENIED, self.site, "heap_budget exceeds parent")
        if step_budget < 0 or step_budget > p.step_budget:
            raise PH1Fault(F07_CAP_DENIED, self.site, "step_budget exceeds parent")
        # 硬件物理与门连线：无论如何子掩码恒 ⊆ 父掩码
        attenuated = p.capmask & int(req_mask)
        cid = max(self.domains) + 1
        self.domains[cid] = DomainReg(
            domain_id=cid, parent_id=parent_id, capmask=attenuated,
            heap_budget=int(heap_budget), heap_used=0,
            step_budget=int(step_budget), steps_used=0,
            depth=p.depth + 1, max_depth=p.max_depth,
        )
        return cid

    def require_cap(self, cap_bit: int, what: str) -> None:
        dom = self.domains[self.active_domain]
        if not (dom.capmask & cap_bit):
            raise PH1Fault(F07_CAP_DENIED, self.site,
                           f"domain {self.active_domain} lacks {what} (CAPMASK=0x{dom.capmask:x})")

    # ------------------------------------------------------------ HCU 硬件能力路径单元
    def alloc_bank(self, size: int, *, kind: str, domain_id: int | None = None,
                   charge_budget: bool = True) -> HWCap:
        sz = max(0, int(size))
        if sz > 0xFFFFFFFF or len(self.genram) >= MAX_SLOTS:
            raise PH1Fault(F06_LIMIT, self.site, "slot or 4GiB hardware limit")
        dom_id = self.active_domain if domain_id is None else domain_id
        if charge_budget and kind == "heap":
            self.require_cap(CAP_HEAP_ALLOC, "CAP_HEAP_ALLOC")
            dom = self.domains[dom_id]
            if dom.heap_used + sz > dom.heap_budget:
                raise PH1Fault(F07_CAP_DENIED, self.site, "domain heap_budget exhausted")
            dom.heap_used += sz
        self.genram.append(GenEntry(gen=1, alive=True, size=sz, kind=kind, domain_id=dom_id))
        return HWCap(slot=len(self.genram) - 1, gen=1, path=(), leaf=sz, domain_id=dom_id)

    def _check_live(self, cap, width: int) -> GenEntry:
        if not isinstance(cap, HWCap):
            if cap is None or cap == 0:
                raise PH1Fault(F03_NULL, self.site, "null capability dereference")
            raise PH1Fault(F04_TAG_OR_HOLDING, self.site, "untagged integer used as capability")
        if cap.slot < 0 or cap.slot >= len(self.genram):
            raise PH1Fault(F02_DANGLING, self.site, "invalid slot")
        ent = self.genram[cap.slot]
        if not ent.alive or ent.gen != cap.gen:
            raise PH1Fault(F02_DANGLING, self.site, "retired capability generation mismatch")
        if ent.domain_id != -1 and ent.domain_id != self.active_domain:
            raise PH1Fault(F08_DOMAIN, self.site,
                           f"domain {self.active_domain} touched domain {ent.domain_id} bank")
        if width > cap.leaf:
            raise PH1Fault(F01_BOUNDS, self.site, f"width {width} > leaf bound {cap.leaf}")
        return ent

    def retire_bank(self, cap) -> None:
        if not isinstance(cap, HWCap):
            return
        if 0 <= cap.slot < len(self.genram):
            ent = self.genram[cap.slot]
            if ent.alive and ent.gen == cap.gen:
                ent.gen += 1
                ent.alive = False
                ent.cells.clear()

    def hw_gep(self, cap, delta: int, ty: str, rest: list[int]) -> HWCap:
        ent = self._check_live(cap, 0)
        path = cap.path
        width = _size_of(ty)
        scalar = not _is_agg(ty)
        if delta == 0 and scalar and not (path and path[-1][-1] == width):
            if path:
                raise PH1Fault(F04_TAG_OR_HOLDING, self.site, "byte reinterpretation in HGEP")
            cnt = (ent.size // width) if width > 0 else 0
            if cnt <= 0:
                raise PH1Fault(F01_BOUNDS, self.site, "empty scalar axis")
            path = (("E", 0, cnt, width),)
        elif delta != 0:
            if path and path[-1][0] == "E" and path[-1][3] == width:
                _k, idx, cnt, w = path[-1]
                ni = idx + delta
                if ni < 0 or ni >= cnt:
                    raise PH1Fault(F01_BOUNDS, self.site, f"HGEP index {ni} out of 0..{cnt - 1}")
                path = path[:-1] + (("E", ni, cnt, w),)
            elif not path and scalar:
                cnt = (ent.size // width) if width > 0 else 0
                if delta < 0 or delta >= cnt:
                    raise PH1Fault(F01_BOUNDS, self.site, f"HGEP index {delta} out of 0..{cnt - 1}")
                path = (("E", delta, cnt, width),)
            else:
                raise PH1Fault(F01_BOUNDS, self.site, "illegal HGEP non-zero delta")
        cur_ty = ty
        for idx in rest:
            if cur_ty.startswith("["):
                n, elem = _array_parts(cur_ty)
                if idx < 0 or idx >= n:
                    raise PH1Fault(F01_BOUNDS, self.site, f"array idx {idx} out of 0..{n - 1}")
                path = path + (("E", idx, n, _size_of(elem)),)
                cur_ty = elem
            elif cur_ty.startswith("{"):
                fs = _struct_fields(cur_ty)
                if idx < 0 or idx >= len(fs):
                    raise PH1Fault(F01_BOUNDS, self.site, f"struct field {idx} out of range")
                path = path + (("F", idx, _size_of(fs[idx])),)
                cur_ty = fs[idx]
            else:
                raise PH1Fault(F01_BOUNDS, self.site, f"cannot index scalar {cur_ty}")
        return HWCap(cap.slot, cap.gen, path, _size_of(cur_ty), cap.perms, cap.domain_id)

    def _load_cell(self, ent: GenEntry, path: tuple, ty: str):
        if ty.startswith("["):
            n, elem = _array_parts(ty)
            w = _size_of(elem)
            return HWAgg(ty, tuple(self._load_cell(ent, path + (("E", i, n, w),), elem) for i in range(n)))
        if ty.startswith("{"):
            fs = _struct_fields(ty)
            return HWAgg(ty, tuple(self._load_cell(ent, path + (("F", i, _size_of(f)),), f) for i, f in enumerate(fs)))
        val = ent.cells.get(path)
        if ty == "ptr":
            return val
        if isinstance(val, HWCap):
            raise PH1Fault(F04_TAG_OR_HOLDING, self.site, "tagged capability laundered as integer")
        return 0 if val is None else _mask(int(val), ty)

    def _store_cell(self, ent: GenEntry, path: tuple, ty: str, value) -> None:
        if ty.startswith("["):
            n, elem = _array_parts(ty)
            w = _size_of(elem)
            items = value.items if isinstance(value, HWAgg) else (0,) * n
            for i in range(n):
                self._store_cell(ent, path + (("E", i, n, w),), elem, items[i])
            return
        if ty.startswith("{"):
            fs = _struct_fields(ty)
            items = value.items if isinstance(value, HWAgg) else (0,) * len(fs)
            for i, f in enumerate(fs):
                self._store_cell(ent, path + (("F", i, _size_of(f)),), f, items[i])
            return
        if ty == "ptr":
            if value is None:
                ent.cells.pop(path, None)
            else:
                if self.no_holding and isinstance(value, HWCap):
                    if ent.kind != "alloca" or path != () or ent.size != 8:
                        raise PH1Fault(F04_TAG_OR_HOLDING, self.site,
                                       "CSR_NO_HOLDING forbids storing tag=1 cap into data bank")
                ent.cells[path] = value
            return
        if isinstance(value, HWCap):
            raise PH1Fault(F04_TAG_OR_HOLDING, self.site, "cannot store tag=1 cap into integer cell")
        v = _mask(int(value), ty)
        if v:
            ent.cells[path] = v
        else:
            ent.cells.pop(path, None)

    def _scalar(self, v) -> int:
        if isinstance(v, HWCap):
            raise PH1Fault(F04_TAG_OR_HOLDING, self.site, "arithmetic on tagged capability")
        return 0 if v is None else int(v)

    def _eval_val(self, ty: str, tok: str, vals: dict):
        s = tok.strip()
        if s in ("null", "undef", "poison", "zeroinitializer"):
            return None if ty == "ptr" else 0
        if s == "true":
            return 1
        if s == "false":
            return 0
        if s.startswith("%"):
            return vals.get(s, None if ty == "ptr" else 0)
        if s.startswith("@"):
            return self.globals_map.get(s[1:])
        if s.lstrip("-").isdigit():
            return _mask(int(s, 10), ty)
        raise ValueError(f"无法求值操作数: {ty} {tok!r}")

    def _typed_op(self, raw: str, vals: dict):
        ty, pos = _parse_type(raw)
        return self._eval_val(ty, raw[pos:].strip(), vals)

    # ------------------------------------------------------------ 单指令周期步进
    def step_once(self) -> bool:
        """执行 1 条 PH1 指令。若已停机返回 False。"""
        if self.halted:
            return False
        if not self.stack:
            self.halted = True
            self.rc = 0
            self.hwt.record_exit(0)
            self.ecb.enqueue({"kind": "exit", "code": 0})
            return False

        fr = self.stack[-1]
        fn = self.prog.funcs[fr.fn_name]
        instrs = fn["blocks"][fr.blk]
        if fr.idx >= len(instrs):
            self._finish_frame(0)
            return not self.halted

        ins = instrs[fr.idx]
        self.site = ins.site
        dom = self.domains[self.active_domain]
        dom.steps_used += 1
        if dom.steps_used > dom.step_budget:
            self._abort_fault(F07_CAP_DENIED, ins.site, "domain step_budget exhausted")
            return False

        self.executed += 1
        self.cycles += 1
        self.hwt.record_event(ins.site, ins.body)
        body = ins.body
        dst = ins.dst
        op = body.split()[0] if body.split() else ""

        try:
            if op == "phi":
                ty, pos = _parse_type(body[len("phi "):])
                for val_s, from_lbl in _PHI_PAIR_RE.findall(body[len("phi ") + pos:]):
                    if from_lbl == fr.prev:
                        v = self._eval_val(ty, val_s, fr.vals)
                        if dst is not None:
                            fr.pending_phi.append((dst, v))
                        break
                fr.idx += 1
                return True

            if fr.pending_phi:
                for pd, pv in fr.pending_phi:
                    fr.vals[pd] = pv
                fr.pending_phi.clear()

            if op == "alloca":
                ty, _ = _parse_type(body[len("alloca "):])
                cap = self.alloc_bank(max(1, _size_of(ty)), kind="alloca", charge_budget=False)
                fr.frame_caps.append(cap)
                if dst:
                    fr.vals[dst] = cap
                fr.idx += 1
                return True

            if op == "getelementptr":
                rest = body[len("getelementptr"):].strip()
                if rest.startswith("inbounds"):
                    rest = rest[len("inbounds"):].strip()
                ty, pos = _parse_type(rest)
                parts = _split_top(rest[pos:].lstrip(", "))
                base = self._typed_op(parts[0], fr.vals)
                idxs = [self._scalar(self._typed_op(p, fr.vals)) for p in parts[1:]]
                res = self.hw_gep(base, idxs[0], ty, idxs[1:])
                if dst:
                    fr.vals[dst] = res
                fr.idx += 1
                return True

            if op == "load":
                ty, pos = _parse_type(body[len("load "):])
                parts = [p for p in _split_top(body[len("load ") + pos:].lstrip(", "))
                         if not p.startswith("align")]
                cap = self._typed_op(parts[0], fr.vals)
                ent = self._check_live(cap, 0 if _is_agg(ty) else _size_of(ty))
                val = self._load_cell(ent, cap.path, ty)
                if dst:
                    fr.vals[dst] = val
                fr.idx += 1
                return True

            if op == "store":
                ty, pos = _parse_type(body[len("store "):])
                parts = [p for p in _split_top(body[len("store ") + pos:].lstrip(", "))
                         if not p.startswith("align")]
                val = self._eval_val(ty, parts[0], fr.vals)
                cap = self._typed_op(parts[1], fr.vals)
                ent = self._check_live(cap, 0 if _is_agg(ty) else _size_of(ty))
                self._store_cell(ent, cap.path, ty, val)
                fr.idx += 1
                return True

            if op in ("ptrtoint", "inttoptr"):
                raise PH1Fault(F04_TAG_OR_HOLDING, ins.site, f"hardware forbids {op}")

            if op in ("add", "sub", "mul", "udiv", "sdiv", "urem", "srem",
                      "and", "or", "xor", "shl", "lshr", "ashr"):
                rest = body[len(op):].strip()
                for flag in ("nuw", "nsw", "exact"):
                    while rest.startswith(flag + " "):
                        rest = rest[len(flag) + 1:].lstrip()
                ty, pos = _parse_type(rest)
                a_s, b_s = _split_top(rest[pos:].strip())
                va = self._eval_val(ty, a_s, fr.vals)
                vb = self._eval_val(ty, b_s, fr.vals)
                if isinstance(va, HWCap) or isinstance(vb, HWCap):
                    raise PH1Fault(F05_NO_ORDER if op == "sub" else F04_TAG_OR_HOLDING,
                                   ins.site, f"{op} on capability")
                a, b = _mask(va, ty), _mask(vb, ty)
                if op == "add":
                    r = a + b
                elif op == "sub":
                    r = a - b
                elif op == "mul":
                    r = a * b
                elif op == "udiv":
                    r = 0 if b == 0 else a // b
                elif op == "sdiv":
                    sb = _signed(b, ty)
                    r = 0 if sb == 0 else int(_signed(a, ty) / sb)
                elif op == "urem":
                    r = 0 if b == 0 else a % b
                elif op == "srem":
                    sa, sb = _signed(a, ty), _signed(b, ty)
                    r = 0 if sb == 0 else sa - int(sa / sb) * sb
                elif op == "and":
                    r = a & b
                elif op == "or":
                    r = a | b
                elif op == "xor":
                    r = a ^ b
                elif op == "shl":
                    r = a << (b & (_INT_BITS[ty] - 1))
                elif op == "lshr":
                    r = a >> (b & (_INT_BITS[ty] - 1))
                else:
                    r = _signed(a, ty) >> (b & (_INT_BITS[ty] - 1))
                if dst:
                    fr.vals[dst] = _mask(r, ty)
                fr.idx += 1
                return True

            if op in ("zext", "sext", "trunc"):
                rest = body[len(op):].strip()
                src_ty, pos = _parse_type(rest)
                tail = rest[pos:].strip()
                val_s, dst_ty = tail.rsplit(" to ", 1)
                v = self._scalar(self._eval_val(src_ty, val_s.strip(), fr.vals))
                if op == "sext":
                    v = _signed(v, src_ty)
                if dst:
                    fr.vals[dst] = _mask(v, dst_ty.strip())
                fr.idx += 1
                return True

            if op == "icmp":
                parts = body[len("icmp "):].strip().split(None, 1)
                pred, rest = parts[0], parts[1]
                ty, pos = _parse_type(rest)
                a_s, b_s = _split_top(rest[pos:].strip())
                va = self._eval_val(ty, a_s, fr.vals)
                vb = self._eval_val(ty, b_s, fr.vals)
                if ty == "ptr" or isinstance(va, HWCap) or isinstance(vb, HWCap):
                    if pred not in ("eq", "ne"):
                        raise PH1Fault(F05_NO_ORDER, ins.site, f"ordered icmp {pred} on capability")
                    eq = (va == vb)
                    res = 1 if (eq if pred == "eq" else not eq) else 0
                else:
                    ua, ub = _mask(va, ty), _mask(vb, ty)
                    sa, sb = _signed(va, ty), _signed(vb, ty)
                    cmp_map = {
                        "eq": ua == ub, "ne": ua != ub,
                        "ult": ua < ub, "ule": ua <= ub, "ugt": ua > ub, "uge": ua >= ub,
                        "slt": sa < sb, "sle": sa <= sb, "sgt": sa > sb, "sge": sa >= sb,
                    }
                    res = 1 if cmp_map[pred] else 0
                if dst:
                    fr.vals[dst] = res
                fr.idx += 1
                return True

            if op == "select":
                parts = _split_top(body[len("select "):].strip())
                cond = self._scalar(self._typed_op(parts[0], fr.vals))
                res = self._typed_op(parts[1] if cond else parts[2], fr.vals)
                if dst:
                    fr.vals[dst] = res
                fr.idx += 1
                return True

            if op == "atomicrmw":
                ma = _ATOMIC_RE.match(body)
                if not ma or ma.group(1) != "add":
                    raise ValueError(f"unsupported atomicrmw: {body!r}")
                cap = self._eval_val("ptr", ma.group(2), fr.vals)
                ty, rhs_s = ma.group(3), ma.group(4)
                ent = self._check_live(cap, _size_of(ty))
                old = self._scalar(self._load_cell(ent, cap.path, ty))
                rhs = self._scalar(self._eval_val(ty, rhs_s, fr.vals))
                self._store_cell(ent, cap.path, ty, _mask(old + rhs, ty))
                if dst:
                    fr.vals[dst] = old
                fr.idx += 1
                return True

            if op == "call":
                ma = _CALL_ASM_RE.match(body)
                if ma:
                    asm_name, _spec, argtext = ma.groups()
                    if asm_name != "syscall":
                        raise ValueError(f"unsupported asm: {asm_name!r}")
                    sargs = [self._typed_op(a, fr.vals) for a in _split_top(argtext) if a]
                    nr = self._scalar(sargs[0])
                    if nr == 60:
                        code = self._scalar(sargs[1]) & 0xFF if len(sargs) > 1 else 0
                        raise _PH1Exit(code)
                    if nr == 1:
                        # 外部写副作用：先核硬件 CAP_IO_WRITE，再进 HardwareECB 隔离（绝不直出外部引脚！）
                        self.require_cap(CAP_IO_WRITE, "CAP_IO_WRITE")
                        fd = self._scalar(sargs[1]) if len(sargs) > 1 else 1
                        cnt = self._scalar(sargs[3]) if len(sargs) > 3 else 0
                        self.ecb.enqueue({"kind": "write", "fd": fd, "len": cnt, "domain": self.active_domain})
                        if dst:
                            fr.vals[dst] = cnt
                        fr.idx += 1
                        return True
                    raise PH1Fault(F07_CAP_DENIED, ins.site, f"syscall {nr} not permitted in PH1")

                mc = _DIRECT_CALL_RE.match(body)
                if not mc:
                    raise ValueError(f"cannot decode call: {body!r}")
                callee, raw_args = mc.group(1), mc.group(2).strip()
                cargs = [self._typed_op(a, fr.vals) for a in (_split_top(raw_args) if raw_args else []) if a]
                if callee == "llvm.trap":
                    raise _PH1Trap(ins.site)
                if callee == "__loment_alloc":
                    sz = self._scalar(cargs[0])
                    cap = self.alloc_bank(max(1, sz), kind="heap")
                    if dst:
                        fr.vals[dst] = cap
                    fr.idx += 1
                    return True
                if callee == "__loment_free":
                    self.retire_bank(cargs[0])
                    if dst:
                        fr.vals[dst] = 0
                    fr.idx += 1
                    return True
                cfn = self.prog.funcs.get(callee)
                if cfn is None:
                    raise ValueError(f"undefined function @{callee}")
                # 压入新栈帧
                fr.idx += 1
                fr.ret_dst = dst
                cvals = {pname: (cargs[k] if k < len(cargs) else 0)
                         for k, (_pty, pname) in enumerate(cfn["params"])}
                self.stack.append(_FrameState(
                    fn_name=callee, blk=cfn["order"][0], idx=0, prev=None,
                    vals=cvals, frame_caps=[], pending_phi=[], ret_dst=None,
                ))
                return True

            if op == "br":
                labels = _BR_LABELS_RE.findall(body)
                if len(labels) == 1 and "," not in body:
                    fr.prev, fr.blk, fr.idx = fr.blk, labels[0], 0
                    return True
                cond_s = _split_top(body[len("br "):].strip())[0]
                cond = self._typed_op(cond_s, fr.vals)
                if isinstance(cond, HWCap):
                    raise PH1Fault(F05_NO_ORDER, ins.site, "branch on capability")
                taken = bool(self._scalar(cond))
                stalls = self.hwt.record_branch(taken)
                self.cycles += stalls
                fr.prev, fr.blk, fr.idx = fr.blk, (labels[0] if taken else labels[-1]), 0
                return True

            if op == "switch":
                ms = _SWITCH_RE.match(body)
                if not ms:
                    raise ValueError(f"bad switch: {body!r}")
                sty, sval_s, dflt, cases_s = ms.groups()
                sv = self._scalar(self._eval_val(sty, sval_s, fr.vals))
                target = dflt
                sw_choice = 0
                for cidx, (cty, cval_s, clbl) in enumerate(_CASE_RE.findall(cases_s), start=1):
                    if _mask(sv, cty) == _mask(int(cval_s), cty):
                        target, sw_choice = clbl, cidx
                        break
                self.hwt.record_switch(sw_choice)
                fr.prev, fr.blk, fr.idx = fr.blk, target, 0
                return True

            if op == "ret":
                rest = body[len("ret"):].strip()
                rval = 0 if (not rest or rest == "void") else self._typed_op(rest, fr.vals)
                self._finish_frame(rval)
                return not self.halted

            raise ValueError(f"PH1Core 未实现指令: {body!r}")

        except _PH1Exit as ex:
            self.halted = True
            self.rc = ex.code
            self.hwt.record_exit(ex.code)
            self.ecb.enqueue({"kind": "exit", "code": ex.code})
            return False
        except _PH1Trap as tr:
            self.halted = True
            self.rc = 132
            self.hwt.record_trap(tr.site)
            self.ecb.squash()
            return False
        except PH1Fault as flt:
            self._abort_fault(flt.kind, flt.site, flt.detail)
            return False

    def _finish_frame(self, rval) -> None:
        fr = self.stack.pop()
        for cap in fr.frame_caps:
            self.retire_bank(cap)
        if not self.stack:
            code = 0 if self.prog.entry == "_start" else (self._scalar(rval) & 0xFF)
            self.halted = True
            self.rc = code
            self.hwt.record_exit(code)
            self.ecb.enqueue({"kind": "exit", "code": code})
        else:
            caller = self.stack[-1]
            if caller.ret_dst is not None:
                caller.vals[caller.ret_dst] = rval
                caller.ret_dst = None

    def _abort_fault(self, kind: int, site: tuple[str, str, int], detail: str) -> None:
        self.halted = True
        self.fault_kind = kind
        self.fault_site = site
        self.rc = 100 + kind
        self.hwt.record_fault(kind, site)
        # 单周期硬件 ECB_SQUASH：故障路径绝不向外提交任何副作用
        self.ecb.squash()

    def run_steps(self, max_steps: int | None = None) -> int:
        steps = 0
        while not self.halted:
            if max_steps is not None and steps >= max_steps:
                break
            self.step_once()
            steps += 1
        return 0 if self.rc is None else self.rc

    # ------------------------------------------------------------ P5 硬件确定性快照（PH1C\x01）
    def checkpoint(self) -> bytes:
        self.require_cap(CAP_CKPT, "CAP_CKPT")
        state = {
            "schema": SCHEMA,
            "program_sha256": self.prog.sha256,
            "no_holding": self.no_holding,
            "step_cap": self.step_cap,
            "active_domain": self.active_domain,
            "cycles": self.cycles,
            "executed": self.executed,
            "halted": self.halted,
            "rc": self.rc,
            "fault_kind": self.fault_kind,
            "fault_site": list(self.fault_site) if self.fault_site else None,
            "globals_map": {k: v.to_dict() for k, v in self.globals_map.items()},
            "genram": [
                {
                    "gen": e.gen, "alive": e.alive, "size": e.size,
                    "kind": e.kind, "domain_id": e.domain_id,
                    "cells": [[[list(st) for st in k], _ser_val(v)]
                              for k, v in sorted(e.cells.items())],
                }
                for e in self.genram
            ],
            "domains": {
                str(did): {
                    "domain_id": d.domain_id, "parent_id": d.parent_id,
                    "capmask": d.capmask, "heap_budget": d.heap_budget,
                    "heap_used": d.heap_used, "step_budget": d.step_budget,
                    "steps_used": d.steps_used, "depth": d.depth, "max_depth": d.max_depth,
                }
                for did, d in sorted(self.domains.items())
            },
            "stack": [f.to_dict() for f in self.stack],
            "hwt": self.hwt.to_dict(),
            "ecb": self.ecb.to_dict(),
        }
        state["state_sha256"] = sha256_hex(canonical_bytes(state))
        return MAGIC_PH1_CKPT + zlib.compress(canonical_bytes(state), level=6)

    @classmethod
    def resume(cls, prog: PH1Program, blob: bytes) -> PH1Core:
        if not blob.startswith(MAGIC_PH1_CKPT):
            raise ValueError("不是 PH1C\\x01 硬件快照")
        state = json.loads(zlib.decompress(blob[len(MAGIC_PH1_CKPT):]).decode("utf-8"))
        got_sha = state.get("state_sha256")
        body = {k: v for k, v in state.items() if k != "state_sha256"}
        if got_sha != sha256_hex(canonical_bytes(body)):
            raise ValueError("硬件快照 state_sha256 校验失败（已篡改）")
        if state.get("program_sha256") != prog.sha256:
            raise ValueError("硬件快照与目标程序 SHA-256 不匹配")
        core = cls(prog, no_holding=state["no_holding"], step_cap=state["step_cap"])
        core.active_domain = int(state["active_domain"])
        core.cycles = int(state["cycles"])
        core.executed = int(state["executed"])
        core.halted = bool(state["halted"])
        core.rc = state["rc"]
        core.fault_kind = state["fault_kind"]
        core.fault_site = tuple(state["fault_site"]) if state["fault_site"] else None
        core.globals_map = {k: HWCap.from_dict(v) for k, v in state["globals_map"].items()}
        core.genram = [
            GenEntry(
                gen=int(e["gen"]), alive=bool(e["alive"]), size=int(e["size"]),
                kind=str(e["kind"]), domain_id=int(e["domain_id"]),
                cells={tuple(tuple(st) for st in k): _deser_val(v) for k, v in e["cells"]},
            )
            for e in state["genram"]
        ]
        core.domains = {
            int(k): DomainReg(**v) for k, v in state["domains"].items()
        }
        core.stack = [_FrameState.from_dict(f) for f in state["stack"]]
        core.hwt = WitnessFIFO.from_dict(state["hwt"])
        core.ecb = HardwareECB.from_dict(state["ecb"])
        return core


# ================================================================ 4. 双平面硅片（Plane A + Plane B + ECB）

def run_dual_plane_silicon(ir_text: str, *,
                           no_holding: bool = False,
                           fifo_depth: int = 4,
                           word_bits: int = 8,
                           backpressure: bool = True,
                           root_capmask: int = CAP_ALL,
                           fault_inject: str | None = None) -> dict:
    """运行 PANGU-PH1 双平面硅片：Plane A（盲算核）+ Plane B（非推测裁决核）+ HardwareECB。

    支持的注入硬件故障（用于先红证伪）：
      * `None`：正常双平面硅片
      * `"errata_alu_flip"`：Plane A 发生 ALU 位翻转导致算错 rc
      * `"trojan_smuggle_effect"`：Plane A 硬件木马往 ECB 塞额外 write 副作用
      * `"spectre_transient_leak"`：Plane A 推测越界并企图在瞬态窗口发送 MMIO
      * `"silent_fault_drop"`：Plane A 吞掉 F01/F02 故障并伪装成 exit(0)
      * `"legacy_pt_drop"`：强制关反压（模拟 Intel PT AUX 缓冲溢出丢包）
    """
    prog = compile_ir_to_ph1(ir_text)
    use_bp = False if fault_inject == "legacy_pt_drop" else backpressure
    # Plane A（盲算推测核心）
    plane_a = PH1Core(
        prog, no_holding=no_holding, fifo_depth=fifo_depth,
        word_bits=word_bits, backpressure=use_bp, root_capmask=root_capmask,
    )
    plane_a.run_steps()
    tnt_a = plane_a.hwt.flush_tnt()
    rc_a = 0 if plane_a.rc is None else plane_a.rc
    head_a = plane_a.hwt.head
    pending_a = list(plane_a.ecb.pending)

    # 注入不可信硅片故障（仅污染 Plane A，Plane B 物理独立不受污染！）
    if fault_inject == "errata_alu_flip":
        rc_a = (rc_a ^ 1) & 0xFF
        pending_a = [{"kind": "exit", "code": rc_a}]
    elif fault_inject == "trojan_smuggle_effect":
        pending_a.append({"kind": "mmio_write", "port": "0x3F8", "data": "TROJAN_EXFIL"})
    elif fault_inject == "spectre_transient_leak":
        pending_a.append({"kind": "speculative_transient_mmio", "secret_byte": 0xAA})
    elif fault_inject == "silent_fault_drop":
        rc_a = 0
        pending_a = [{"kind": "exit", "code": 0}]

    # Plane B（物理独立的非推测裁决核心）
    plane_b = PH1Core(
        prog, no_holding=no_holding, fifo_depth=fifo_depth,
        word_bits=word_bits, backpressure=True, root_capmask=root_capmask,
    )
    plane_b.run_steps()
    tnt_b = plane_b.hwt.flush_tnt()
    rc_b = 0 if plane_b.rc is None else plane_b.rc
    head_b = plane_b.hwt.head
    pending_b = list(plane_b.ecb.pending)

    # 硬件效果闸门裁决：任一项不符（截断 / rc / 链头 / TNT / 副作用列表 / 故障态）⇒ 1 拍 ECB_SQUASH
    reasons: list[str] = []
    if plane_a.hwt.truncated:
        reasons.append(f"HWT 溢出截断（dropped={plane_a.hwt.dropped_bits} bits，legacy PT 拒绝降级采样）")
    if rc_a != rc_b:
        reasons.append(f"Plane A rc={rc_a} 与 Plane B rc={rc_b} 不符（捕获硬件勘误/吞故障）")
    if head_a != head_b or tnt_a != tnt_b:
        reasons.append("Plane A 证物链头/TNT 位流与 Plane B 不符")
    if canonical_bytes(pending_a) != canonical_bytes(pending_b):
        reasons.append("Plane A 提议副作用与 Plane B 推导不一致（捕获木马/Spectre 走私副作用）")
    if plane_b.fault_kind is not None:
        reasons.append(f"Plane B 捕获硬件故障 {FAULT_NAMES[plane_b.fault_kind]} @ {plane_b.fault_site}")

    gate_ecb = HardwareECB()
    for eff in pending_a:
        gate_ecb.enqueue(eff)

    if reasons:
        squashed = gate_ecb.squash()
        return {
            "ok": False,
            "committed_effects": [],
            "squashed_effects": squashed,
            "reasons": reasons,
            "rc": rc_b,
            "fault": FAULT_NAMES.get(plane_b.fault_kind) if plane_b.fault_kind else None,
            "cycles_plane_a": plane_a.cycles,
            "stall_cycles": plane_a.hwt.stall_cycles,
            "truncated": plane_a.hwt.truncated,
            "tnt_bits": tnt_b,
            "head": head_b,
            "events": plane_b.hwt.events,
            "class_counts": prog.class_counts,
        }

    committed = gate_ecb.commit_all()
    commit_seal = sha256_hex(canonical_bytes({
        "program": prog.sha256, "head": head_b, "rc": rc_b,
        "tnt": tnt_b, "effects": committed,
    }))
    return {
        "ok": True,
        "committed_effects": committed,
        "squashed_effects": 0,
        "reasons": [],
        "rc": rc_b,
        "fault": None,
        "cycles_plane_a": plane_a.cycles,
        "stall_cycles": plane_a.hwt.stall_cycles,
        "truncated": False,
        "tnt_bits": tnt_b,
        "head": head_b,
        "events": plane_b.hwt.events,
        "class_counts": prog.class_counts,
        "commit_seal": commit_seal,
    }


# ================================================================ 5. HISO 跨域恒定时间非干扰验证器

def verify_timing_noninterference(secret_a: int, secret_b: int, *,
                                  shared_cache_legacy: bool = False) -> dict:
    """硬件跨域恒定时间侧信道非干扰仿真（HISO，回应 `docs/390` §5 #2 机密性边界）。

    场景（Prime+Probe 经典攻击）：
      1. 域 B（攻击者）先读取自己的 16 个探测槽（预热缓存/分体）；
      2. 域 A（受害者）按秘密值 `secret` 访问其私有数组 `bank_A[secret & 15]`；
      3. 域 B 再次读取自己的 16 个探测槽并测量总周期数与每槽访问延迟向量。

    * 在 **PH1 物理分体架构（`shared_cache_legacy=False`）**下：
      域 A 与域 B 拥有物理隔离的独立 SRAM 分体 + 跨域清空分支预测器 + 恒定单周期分体延迟
      ⇒ 对任意不同秘密 `secret_a != secret_b`，域 B 的延迟向量与总周期数 **100% 逐位相同（0 拍差）**。
    * 在 **旧共享缓存架构（`shared_cache_legacy=True`）**下：
      域 A 的秘密索引会逐出共享 L1 缓存的对应组 `secret & 15`，域 B 探测该组多出 12 拍未命中延迟
      ⇒ 攻击者立刻反推出 `secret`（先红证伪！）。
    """
    def _run_prime_probe(secret: int) -> dict:
        cache_sets = 16
        # 旧共享缓存：每组记录当前驻留的域号
        shared_l1 = [-1] * cache_sets
        # 1) 域 B Prime（预热 16 组）
        for s in range(cache_sets):
            shared_l1[s] = 1  # domain B
        # 2) 域 A 按秘密索引访问私有分体
        sec_idx = int(secret) & (cache_sets - 1)
        if shared_cache_legacy:
            shared_l1[sec_idx] = 0  # 逐出域 B 的那一组！
        # 3) 域 B Probe（逐组测量周期延迟）
        latencies: list[int] = []
        for s in range(cache_sets):
            if shared_cache_legacy:
                lat = 1 if shared_l1[s] == 1 else 13  # 命中 1 拍，被域 A 逐出则未命中 13 拍
                shared_l1[s] = 1
            else:
                # PH1 物理分体 SRAM：每访问恒定 1 拍，无共享缓存逐出
                lat = 1
            latencies.append(lat)
        return {
            "secret_slot": sec_idx,
            "probe_latencies": latencies,
            "total_probe_cycles": sum(latencies),
            "leaked_index": next((i for i, v in enumerate(latencies) if v > 1), None),
        }

    ra = _run_prime_probe(secret_a)
    rb = _run_prime_probe(secret_b)
    identical = (ra["probe_latencies"] == rb["probe_latencies"]
                 and ra["total_probe_cycles"] == rb["total_probe_cycles"])
    return {
        "mode": "shared_cache_legacy" if shared_cache_legacy else "ph1_disjoint_banks",
        "noninterference_ok": identical,
        "run_a": ra,
        "run_b": rb,
        "timing_delta_cycles": abs(ra["total_probe_cycles"] - rb["total_probe_cycles"]),
    }


# ================================================================ 6. 统一盘古 CLI (`loment pangu`)

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="loment pangu",
                                 description="盘古计划 Part I/II 与 PANGU-PH1/PH2 统一命令行 (docs/390·391·392)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    ps = sub.add_parser("sim", help="在 PANGU-PH1 双平面硅片上运行 IR 并核验效果闸门")
    ps.add_argument("ir")
    ps.add_argument("--no-holding", action="store_true")
    ps.add_argument("--inject", default=None,
                    choices=("errata_alu_flip", "trojan_smuggle_effect",
                             "spectre_transient_leak", "silent_fault_drop", "legacy_pt_drop"))
    ps.add_argument("--json", action="store_true")

    pn = sub.add_parser("noninterference", help="验证跨域恒定时间分体与旧共享缓存侧信道对照")
    pn.add_argument("--secret-a", type=int, default=3)
    pn.add_argument("--secret-b", type=int, default=11)

    pw = sub.add_parser("walls", help="输出 docs/359 H1–H6 六堵墙定量账本")
    pw.add_argument("--json", action="store_true")

    pr = sub.add_parser("rtl", help="将 ¬H IR 编译为可综合级 Verilog-2001 RTL 并逐周期仿真")
    pr.add_argument("ir")
    pr.add_argument("--out", default=None)

    ppf = sub.add_parser("perf", help="Part II: 对比 PH1(T0) 与 PH2(O1 超级块 + O2 默克尔 + O3 流水重叠)")
    ppf.add_argument("ir")
    ppf.add_argument("--chunk-size", type=int, default=32)

    por = sub.add_parser("opt-rtl", help="Part II: O4 无别名周期折叠 Verilog-2001 RTL 综合与周期对账")
    por.add_argument("ir")
    por.add_argument("--out", default=None)

    ptn = sub.add_parser("tensor", help="Part II: 确定性物理分体张量 + Freivalds O(n²) 双平面推理")
    ptn.add_argument("--size", type=int, default=24)
    ptn.add_argument("--rounds", type=int, default=2)
    ptn.add_argument("--inject", default=None,
                     choices=("sdc_single_bitflip", "trojan_bias_drift",
                              "weight_tamper", "kv_cross_tenant_read"))

    pac = sub.add_parser("agent-cage", help="Part II: AI 代理认识论牢笼（EffectGate × HGEN × 污点防火墙）")
    pac.add_argument("--scenario", default="honest_summarize",
                     choices=("honest_summarize", "prompt_injection_exfil", "subagent_escalation",
                              "undeclared_syscall_smuggle", "budget_dos_loop", "dishonest_worker_forgery"))

    pat = sub.add_parser("attn", help="Part II: A3 确定性因果自注意力 + 只增密封 KV-Cache 链")
    pat.add_argument("--seq", type=int, default=8)
    pat.add_argument("--d-head", type=int, default=8)
    pat.add_argument("--inject", default=None,
                     choices=("kv_cross_tenant", "kv_history_tamper", "attn_sdc_bitflip"))

    psp = sub.add_parser("sparse-mac", help="Part II: O5 2:4 结构化稀疏零跳过张量乘加")
    psp.add_argument("--size", type=int, default=16)

    ptr = sub.add_parser("transformer", help="Part II: A4 确定性完整微型 Transformer 块（RMSNorm+多头注意力+FFN）")
    ptr.add_argument("--seq", type=int, default=4)
    ptr.add_argument("--d-model", type=int, default=8)
    ptr.add_argument("--heads", type=int, default=2)
    ptr.add_argument("--inject", default=None, choices=("weight_tamper", "kv_history_tamper", "layer_sdc_bitflip"))

    pmb = sub.add_parser("movebank", help="Part II: O7 后一致性多核 MoveBank 织物 + 调度无关因果 Merkle-DAG")
    pmb.add_argument("--cores", type=int, default=4)
    pmb.add_argument("--tiles", type=int, default=8)
    pmb.add_argument("--schedule", default="round_robin", choices=("round_robin", "reverse_cores", "core0_first"))
    pmb.add_argument("--inject", default=None, choices=("ownership_race",))

    a = ap.parse_args(argv)
    if a.cmd == "sim":
        res = run_dual_plane_silicon(
            Path(a.ir).read_text(encoding="utf-8"),
            no_holding=a.no_holding, fault_inject=a.inject,
        )
        out = {k: v for k, v in res.items() if k != "events"}
        if a.json:
            print(json.dumps(out, ensure_ascii=False, indent=2, sort_keys=True))
        elif res["ok"]:
            print(f"[PH1] COMMIT rc={res['rc']} cycles={res['cycles_plane_a']} "
                  f"stalls={res['stall_cycles']} tnt={len(res['tnt_bits'])}b "
                  f"seal={res['commit_seal'][:16]}…")
        else:
            print(f"[PH1] SQUASHED ({res['squashed_effects']} eff): {'; '.join(res['reasons'])}")
        return 0 if res["ok"] else 1

    if a.cmd == "noninterference":
        ok_ph1 = verify_timing_noninterference(a.secret_a, a.secret_b, shared_cache_legacy=False)
        bad_leg = verify_timing_noninterference(a.secret_a, a.secret_b, shared_cache_legacy=True)
        print(json.dumps({"ph1": ok_ph1, "legacy": bad_leg}, ensure_ascii=False, indent=2))
        return 0 if (ok_ph1["noninterference_ok"] and not bad_leg["noninterference_ok"]) else 1

    if a.cmd == "walls":
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import pangu_walls  # noqa: PLC0415
        doc = pangu_walls.build_full_wall_ledger()
        print(json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True))
        return 0

    if a.cmd == "rtl":
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import pangu_rtl  # noqa: PLC0415
        ir = Path(a.ir).read_text(encoding="utf-8")
        art = pangu_rtl.compile_ir_to_verilog_rtl(ir)
        sim = pangu_rtl.simulate_verilog_rtl(art["verilog"], eg_quorum_ok=True)
        if a.out:
            Path(a.out).write_text(art["verilog"], encoding="utf-8", newline="\n")
        print(f"[PH1-RTL] {art['module']} states={art['state_count']} banks={len(art['banks'])} "
              f"sim_rc={sim['eg_rc_out']} cycles={sim['cycles']} tnt={len(sim['tnt_bits'])}b")
        return 0

    if a.cmd == "perf":
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import pangu_perf  # noqa: PLC0415
        ir = Path(a.ir).read_text(encoding="utf-8")
        fast = pangu_perf.run_ph2_fast(ir, chunk_size=a.chunk_size)
        pipe = pangu_perf.run_pipelined_dual_plane(ir, epoch_size=a.chunk_size)
        c = fast["counters"]
        print(f"[PH2-PERF] rc={fast['rc']} dispatches={c['superblock_dispatches']}/{c['dynamic_instrs']} "
              f"({c['dispatch_reduction_ratio']}x) hashes={c['hash_calls']}/{c['naive_ph1_hash_calls']} "
              f"({c['hash_reduction_ratio']}x) pipe={pipe['pipelined_cycles']}/{pipe['serial_cycles']} "
              f"({pipe['pipeline_speedup']}x)")
        return 0

    if a.cmd == "opt-rtl":
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import pangu_perf  # noqa: PLC0415
        import pangu_rtl  # noqa: PLC0415
        ir = Path(a.ir).read_text(encoding="utf-8")
        r1 = pangu_rtl.compile_ir_to_verilog_rtl(ir)
        s1 = pangu_rtl.simulate_verilog_rtl(r1["verilog"], eg_quorum_ok=True)
        r2 = pangu_perf.compile_ir_to_collapsed_verilog_rtl(ir)
        s2 = pangu_rtl.simulate_verilog_rtl(r2["verilog"], eg_quorum_ok=True)
        if a.out:
            Path(a.out).write_text(r2["verilog"], encoding="utf-8", newline="\n")
        ratio = round(s1["cycles"] / max(1, s2["cycles"]), 2)
        print(f"[PH2-OPT-RTL] {r2['module']} states={r1['state_count']}->{r2['state_count']} "
              f"cycles={s1['cycles']}->{s2['cycles']} ({ratio}x) rc={s2['eg_rc_out']} tnt={len(s2['tnt_bits'])}b")
        return 0 if (s1["eg_rc_out"] == s2["eg_rc_out"] and s1["tnt_bits"] == s2["tnt_bits"]) else 1

    if a.cmd == "tensor":
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import pangu_ai  # noqa: PLC0415
        res = pangu_ai.run_ai_tensor_dual_plane(n=a.size, rounds=a.rounds, fault_inject=a.inject)
        if res["ok"]:
            print(f"[PH2-TENSOR] COMMIT n={res['n']} macs={res['freivalds_verifier_macs']}/{res['naive_verifier_macs']} "
                  f"({res['mac_reduction_ratio']}x) seal={res['commit_seal'][:16]}…")
        else:
            print(f"[PH2-TENSOR] SQUASHED ({res['fault']}): {'; '.join(res['reasons'])}")
        return 0 if res["ok"] else 1

    if a.cmd == "agent-cage":
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import pangu_ai  # noqa: PLC0415
        res = pangu_ai.run_agent_cage_scenario(a.scenario)
        if res["ok"]:
            print(f"[PH2-CAGE] COMMIT ({a.scenario}) eff={len(res['committed_effects'])} seal={res['commit_seal'][:16]}…")
        else:
            print(f"[PH2-CAGE] SQUASHED ({a.scenario}): {'; '.join(res['reasons'])}")
        return 0 if res["ok"] else 1

    if a.cmd == "attn":
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import pangu_ai  # noqa: PLC0415
        res = pangu_ai.run_kv_attention_dual_plane(seq_len=a.seq, d_head=a.d_head, fault_inject=a.inject)
        if res["ok"]:
            print(f"[PH2-ATTN] COMMIT seq={res['seq_len']} d={res['d_head']} sum={res['output_sum']} "
                  f"kv={res['kv_chain_head'][:16]}…")
        else:
            print(f"[PH2-ATTN] SQUASHED ({res['fault']}): {'; '.join(res['reasons'])}")
        return 0 if res["ok"] else 1

    if a.cmd == "sparse-mac":
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import pangu_perf  # noqa: PLC0415
        res = pangu_perf.run_sparse_2to4_zero_skip(n=a.size)
        print(f"[PH2-SPARSE] n={res['n']} macs={res['sparse_macs']}/{res['dense_macs']} ({res['mac_skip_ratio']}x) "
              f"sram_save={res['sram_saving_pct']}% sum={res['output_sum']}")
        return 0 if res["bit_exact_match"] else 1

    if a.cmd == "transformer":
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import pangu_ai  # noqa: PLC0415
        res = pangu_ai.run_transformer_block_dual_plane(
            seq_len=a.seq, d_model=a.d_model, n_heads=a.heads, fault_inject=a.inject,
        )
        if res["ok"]:
            print(f"[PH2-XFORM] COMMIT seq={res['seq_len']} d={res['d_model']} heads={res['n_heads']} "
                  f"sum={res['output_sum']} kv={res['kv_chain_head'][:16]}…")
        else:
            print(f"[PH2-XFORM] SQUASHED ({res['fault']}): {'; '.join(res['reasons'])}")
        return 0 if res["ok"] else 1

    if a.cmd == "movebank":
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import pangu_perf  # noqa: PLC0415
        res = pangu_perf.run_multicore_movebank_fabric(
            n_cores=a.cores, tiles=a.tiles, schedule=a.schedule, fault_inject=a.inject,
        )
        if res["ok"]:
            print(f"[PH2-MOVEBANK] OK cores={res['n_cores']} tiles={res['tiles']} mesi=0 "
                  f"cycles={res['parallel_cycles']}/{res['serial_cycles']} ({res['parallel_speedup']}x) "
                  f"dag={res['causal_dag_root'][:16]}…")
        else:
            print(f"[PH2-MOVEBANK] SQUASHED ({res['fault']}): {'; '.join(res['reasons'])}")
        return 0 if res["ok"] else 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
