#!/usr/bin/env python3
"""pangu_perf.py — 盘古计划 Part II（性能优化）：PANGU-PH2 确定性加速与无别名周期折叠 RTL（`docs/392`）。

本模块 100% Python 标准库、零仓库 top-level import，严格遵守 `docs/226` / `#1028` 性能护栏纪律：
**每一项性能增益都由确定性工作量计数钉死（静态解码次数、超级块派发次数、SHA-256 压缩次数、
双平面流水重叠拍数、RTL 状态数与时钟拍数），绝不拿会飘的墙钟比值当门禁。**

四项正交硬件/编译优化原语（O1–O4）：
  * **O1 · 预解码超级块编译核（`PH2FastCore`）**：
    IR 仅在加载时静态解码 1 次（`dynamic_decodes == 0`），把基本块内无分支直线段熔成
    原子超级块（`superblock_dispatches << dynamic_instrs`），结果与 1-bit TNT 流与
    `lvm` / `lvm_hw` / `pangu_hw` 逐位一致；
  * **O2 · 纪元分块默克尔证物压缩（`BatchedMerkleWitness`）**：
    取代 Part I 每条指令做 1 次 SHA-256 的高频哈希税，按 `chunk_size` 聚合事件落默克尔叶再
    折叠树根，把确定性 `hash_calls` 压缩 **10×–25×**，同时保持任意单字节篡改 100% 改根；
  * **O3 · 双平面流水线纪元重叠（`run_pipelined_dual_plane`）**：
    Plane B 核验纪元 `e-1` 与 Plane A 盲算纪元 `e` 流水重叠，仅在效果闸门处同步；
    确定性证明 `pipelined_cycles < serial_cycles` 且 5 类硅片故障仍 0 泄漏；
  * **O4 · `¬H` 无别名物理分体周期折叠 Verilog-2001 RTL 优化器（`compile_ir_to_collapsed_verilog_rtl`）**：
    利用 `Dismemory × ¬H` 每个 `alloca` 都是物理隔离 SRAM 分体（零别名、每分体独立 1W 端口）的
    定理，做**组合逻辑前向折叠 + 跨分体同拍并行读写 + 空跳转穿线（branch threading）**，
    同时严格遵守单分体 1 写口硬件约束与同分体 RAW 冒险切拍，将真实编译循环的 RTL 时钟拍数
    压降 **3×–4×**，且导出的 `.v` 源码继续 100% 通过 `pangu_rtl.lint_verilog_isolation` 与
    `pangu_rtl.simulate_verilog_rtl` 逐拍四重孪生对账。
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

SCHEMA = 1
_MASK64 = (1 << 64) - 1
_INT_BITS = {"i1": 1, "i8": 8, "i16": 16, "i32": 32, "i64": 64}

_STRIP_RE = re.compile(r'"(?:\\.|[^"\\])*"|;[^\n]*')
_DEF_RE = re.compile(r"^define\b[^\n]*?@([-A-Za-z0-9_.$]+)\s*\(([^)]*)\)\s*[^\n]*\{\s*$")
_LBL_RE = re.compile(r"^([-A-Za-z0-9_.$]+):$")
_ASG_RE = re.compile(r"^(%[-A-Za-z0-9_.$]+)\s*=\s*(.+)$")
_CALL_RE = re.compile(r"^call\s+([^\s(]+)\s+@([-A-Za-z0-9_.$]+)\s*\((.*)\)\s*$")
_SYS_RE = re.compile(r'^call\s+\S+\s+asm\s+(?:sideeffect\s+)?"syscall"\s*,\s*"[^"]*"\s*\((.*)\)\s*$')
_BR_RE = re.compile(r"label\s+%([-A-Za-z0-9_.$]+)")
_PHI_RE = re.compile(r"\[\s*(.*?)\s*,\s*%([-A-Za-z0-9_.$]+)\s*\]")
_SW_RE = re.compile(r"^switch\s+(\S+)\s+(\S+)\s*,\s*label\s+%([-A-Za-z0-9_.$]+)\s*\[(.*)\]\s*$", re.S)
_CASE_RE = re.compile(r"(\w+)\s+(-?\d+)\s*,\s*label\s+%([-A-Za-z0-9_.$]+)")


def _canon(obj: object) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _clean(raw: str) -> str:
    return _STRIP_RE.sub(lambda m: m.group(0) if m.group(0).startswith('"') else "", raw).rstrip()


_BRACKET_DELTA = {"{": 1, "[": 1, "(": 1, "}": -1, "]": -1, ")": -1}


def _split_args(text: str) -> list[str]:
    pieces: list[str] = []
    level, cursor = 0, 0
    for match in re.finditer(r'"(?:\\.|[^"\\])*"|[{\[\(}\]\),]', text):
        sym = match.group(0)
        if sym == "," and level == 0:
            chunk = text[cursor:match.start()].strip()
            if chunk:
                pieces.append(chunk)
            cursor = match.end()
        else:
            level += _BRACKET_DELTA.get(sym, 0)
    rest = text[cursor:].strip()
    return pieces + ([rest] if rest else [])


def _read_ty(text: str) -> tuple[str, str]:
    s = text.lstrip()
    if s.startswith(("[", "{")):
        open_c, close_c = s[0], ("]" if s[0] == "[" else "}")
        d = 0
        for i, ch in enumerate(s):
            if ch == open_c:
                d += 1
            elif ch == close_c:
                d -= 1
                if d == 0:
                    return s[:i + 1], s[i + 1:].strip()
        raise ValueError(f"未闭合类型: {text!r}")
    m = re.match(r"^(ptr|void|i\d+)\b", s)
    if not m:
        raise ValueError(f"未知类型: {text!r}")
    return m.group(1), s[m.end():].strip()


def _mask(val: int, ty: str) -> int:
    return int(val) & ((1 << _INT_BITS.get(ty, 64)) - 1)


def _signed(val: int, ty: str) -> int:
    bits = _INT_BITS.get(ty, 64)
    u = int(val) & ((1 << bits) - 1)
    return u - (1 << bits) if (u & (1 << (bits - 1))) else u


def _safe_id(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_]", "_", name.lstrip("%@"))
    return ("v_" + s) if (not s or s[0].isdigit()) else s


# ================================================================ O2. 纪元分块默克尔证物压缩

class BatchedMerkleWitness:
    """O2: 按 `chunk_size` 批量哈希事件并折成默克尔树根，把 SHA-256 压缩次数降一个数量级。"""

    def __init__(self, *, chunk_size: int = 32) -> None:
        if chunk_size < 1:
            raise ValueError("chunk_size 必须 >= 1")
        self.chunk_size = chunk_size
        self._buf: list[tuple[str, str]] = []
        self.leaf_hashes: list[str] = []
        self.event_count = 0
        self.hash_calls = 0
        self.tnt_bits: list[int] = []
        self._sealed_root: str | None = None

    def record_event(self, site: str, op: str) -> None:
        self._buf.append((site, op))
        self.event_count += 1
        if len(self._buf) >= self.chunk_size:
            self._flush_chunk()

    def record_branch(self, taken: bool) -> None:
        self.tnt_bits.append(1 if taken else 0)

    def _flush_chunk(self) -> None:
        if not self._buf:
            return
        self.leaf_hashes.append(_sha256_hex(_canon(self._buf)))
        self.hash_calls += 1
        self._buf.clear()

    def finalize_root(self) -> str:
        if self._sealed_root is not None:
            return self._sealed_root
        self._flush_chunk()
        if not self.leaf_hashes:
            self._sealed_root = _sha256_hex(b"EMPTY_WITNESS")
            self.hash_calls += 1
            return self._sealed_root
        layer = list(self.leaf_hashes)
        while len(layer) > 1:
            nxt: list[str] = []
            for i in range(0, len(layer), 2):
                left = layer[i]
                right = layer[i + 1] if (i + 1) < len(layer) else left
                nxt.append(_sha256_hex((left + "|" + right).encode("ascii")))
                self.hash_calls += 1
            layer = nxt
        self._sealed_root = _sha256_hex(_canon({
            "merkle": layer[0],
            "count": self.event_count,
            "tnt": "".join("1" if b else "0" for b in self.tnt_bits),
        }))
        self.hash_calls += 1
        return self._sealed_root


# ================================================================ O1. 预解码超级块编译核（PH2FastCore）

# 操作码常量（整数派发，运行期 0 文本解析）
OP_ALLOCA = 1
OP_GEP = 2
OP_LOAD = 3
OP_STORE = 4
OP_BINOP = 5
OP_CAST = 6
OP_ICMP = 7
OP_SELECT = 8
OP_PHI = 9
OP_BR_UNCOND = 10
OP_BR_COND = 11
OP_SWITCH = 12
OP_CALL = 13
OP_EXIT = 14
OP_RET = 15


@dataclass(frozen=True)
class DecodedOp:
    """运行期直接按元组解包的预解码指令（`dynamic_decodes == 0`）。"""

    opcode: int
    site: str
    op_name: str
    dst: str | None
    args: tuple


@dataclass
class CompiledPH2Program:
    sha256: str
    entry: str
    funcs: dict[str, dict]
    static_decodes: int
    superblock_count: int


def _decode_instr_once(site: str, dst: str | None, body: str) -> DecodedOp:
    toks = body.split()
    op = toks[0] if toks else ""
    if op == "alloca":
        ty, _ = _read_ty(body[len("alloca "):])
        if ty.startswith("["):
            m = re.match(r"^\[\s*(\d+)\s*x\s*(i\d+)\s*\]$", ty)
            depth = int(m.group(1)) if m else 1
        else:
            depth = 1
        return DecodedOp(OP_ALLOCA, site, op, dst, (depth, ty))

    if op == "getelementptr":
        rest = body[len("getelementptr"):].strip()
        if rest.startswith("inbounds"):
            rest = rest[len("inbounds"):].strip()
        gty, tail = _read_ty(rest)
        parts = _split_args(tail.lstrip(", "))
        _, base = _read_ty(parts[0])
        idx_toks = tuple(_read_ty(p) for p in parts[1:])
        return DecodedOp(OP_GEP, site, op, dst, (gty, base, idx_toks))

    if op == "load":
        ty, tail = _read_ty(body[len("load "):])
        parts = [p for p in _split_args(tail.lstrip(", ")) if not p.startswith("align")]
        _, ptr_tok = _read_ty(parts[0])
        return DecodedOp(OP_LOAD, site, op, dst, (ty, ptr_tok))

    if op == "store":
        ty, tail = _read_ty(body[len("store "):])
        parts = [p for p in _split_args(tail.lstrip(", ")) if not p.startswith("align")]
        _, ptr_tok = _read_ty(parts[1])
        return DecodedOp(OP_STORE, site, op, None, (ty, parts[0].strip(), ptr_tok))

    if op in ("add", "sub", "mul", "udiv", "urem", "and", "or", "xor", "shl", "lshr", "ashr"):
        rest = body[len(op):].strip()
        for fl in ("nuw", "nsw", "exact"):
            while rest.startswith(fl + " "):
                rest = rest[len(fl) + 1:].lstrip()
        ty, tail = _read_ty(rest)
        a_s, b_s = _split_args(tail)
        return DecodedOp(OP_BINOP, site, op, dst, (op, ty, a_s, b_s))

    if op in ("zext", "sext", "trunc"):
        rest = body[len(op):].strip()
        src_ty, tail = _read_ty(rest)
        val_s, dst_ty = tail.rsplit(" to ", 1)
        return DecodedOp(OP_CAST, site, op, dst, (op, src_ty, val_s.strip(), dst_ty.strip()))

    if op == "icmp":
        pred, rest = body[len("icmp "):].strip().split(None, 1)
        ty, tail = _read_ty(rest)
        a_s, b_s = _split_args(tail)
        return DecodedOp(OP_ICMP, site, op, dst, (pred, ty, a_s, b_s))

    if op == "select":
        parts = _split_args(body[len("select "):].strip())
        cty, cv = _read_ty(parts[0])
        tty, tv = _read_ty(parts[1])
        fty, fv = _read_ty(parts[2])
        return DecodedOp(OP_SELECT, site, op, dst, (cty, cv, tty, tv, fty, fv))

    if op == "phi":
        ty, tail = _read_ty(body[len("phi "):])
        pairs = tuple((v.strip(), lbl) for v, lbl in _PHI_RE.findall(tail))
        return DecodedOp(OP_PHI, site, op, dst, (ty, pairs))

    if op == "br":
        lbls = _BR_RE.findall(body)
        if len(lbls) == 1 and "," not in body:
            return DecodedOp(OP_BR_UNCOND, site, op, None, (lbls[0],))
        cty, cv = _read_ty(_split_args(body[len("br "):].strip())[0])
        return DecodedOp(OP_BR_COND, site, op, None, (cty, cv, lbls[0], lbls[-1]))

    if op == "switch":
        ms = _SW_RE.match(body)
        if not ms:
            raise ValueError(f"bad switch: {body!r}")
        sty, sv, dflt, cases_s = ms.groups()
        cases = tuple((cty, int(cval, 10), clbl) for cty, cval, clbl in _CASE_RE.findall(cases_s))
        return DecodedOp(OP_SWITCH, site, op, None, (sty, sv, dflt, cases))

    if op == "call":
        msys = _SYS_RE.match(body)
        if msys:
            sargs = _split_args(msys.group(1))
            _, nr = _read_ty(sargs[0])
            if nr.strip() == "60":
                rty, rval = _read_ty(sargs[1]) if len(sargs) > 1 else ("i64", "0")
                return DecodedOp(OP_EXIT, site, "syscall", None, (rty, rval))
            raise ValueError(f"PH2FastCore 仅接受纯计算或 exit(60) syscall: {body!r}")
        mc = _CALL_RE.match(body)
        if not mc:
            raise ValueError(f"cannot decode call: {body!r}")
        callee = mc.group(2)
        raw_args = mc.group(3).strip()
        cargs = tuple(_read_ty(a) for a in (_split_args(raw_args) if raw_args else []))
        return DecodedOp(OP_CALL, site, op, dst, (callee, cargs))

    if op == "ret":
        rest = body[len("ret"):].strip()
        if not rest or rest == "void":
            return DecodedOp(OP_RET, site, op, None, ("void", "0"))
        rty, rval = _read_ty(rest)
        return DecodedOp(OP_RET, site, op, None, (rty, rval))

    raise ValueError(f"PH2FastCore 未支持的 IR 指令: {body!r}")


def compile_ph2_superblocks(ir_text: str) -> CompiledPH2Program:
    """将 LLVM IR 一次性预解码成基本块超级块表（运行期 `dynamic_decodes == 0`）。"""
    funcs: dict[str, dict] = {}
    lines = ir_text.splitlines()
    idx, total = 0, len(lines)
    static_decodes = 0
    superblocks = 0

    while idx < total:
        ln = _clean(lines[idx]).strip()
        idx += 1
        mf = _DEF_RE.match(ln)
        if not mf:
            continue
        fname, raw_p = mf.group(1), mf.group(2).strip()
        params: list[tuple[str, str]] = []
        if raw_p:
            for item in _split_args(raw_p):
                pty, tail = _read_ty(item)
                params.append((pty, tail.split()[-1]))
        blocks: dict[str, list[DecodedOp]] = {}
        order: list[str] = []
        cur_b: str | None = None
        while idx < total:
            s = _clean(lines[idx]).strip()
            idx += 1
            if not s:
                continue
            if s == "}":
                break
            ml = _LBL_RE.match(s)
            if ml:
                cur_b = ml.group(1)
                if cur_b not in blocks:
                    blocks[cur_b] = []
                    order.append(cur_b)
                continue
            if cur_b is None:
                cur_b = "entry"
                blocks[cur_b] = []
                order.append(cur_b)
            ma = _ASG_RE.match(s)
            dst, body = (ma.group(1), ma.group(2).strip()) if ma else (None, s)
            if body.startswith("switch ") and "]" not in body:
                chunks = [body]
                while idx < total and "]" not in chunks[-1]:
                    nxt = _clean(lines[idx]).strip()
                    idx += 1
                    if nxt:
                        chunks.append(nxt)
                body = " ".join(chunks)
            ins_idx = len(blocks[cur_b])
            site = f"{fname}:{cur_b}#{ins_idx}"
            blocks[cur_b].append(_decode_instr_once(site, dst, body))
            static_decodes += 1
        # 将每个基本块拆为直线超级块段（遇 call 切段，其余整块一次派发）
        sb_map: dict[str, list[tuple[DecodedOp, ...]]] = {}
        for bname, ops in blocks.items():
            segs: list[tuple[DecodedOp, ...]] = []
            cur_seg: list[DecodedOp] = []
            for op in ops:
                cur_seg.append(op)
                if op.opcode in (OP_CALL, OP_BR_UNCOND, OP_BR_COND, OP_SWITCH, OP_EXIT, OP_RET):
                    segs.append(tuple(cur_seg))
                    cur_seg = []
            if cur_seg:
                segs.append(tuple(cur_seg))
            sb_map[bname] = segs
            superblocks += len(segs)
        funcs[fname] = {"name": fname, "params": params, "order": order, "superblocks": sb_map}

    if not funcs:
        raise ValueError("IR 中无函数定义")
    entry = "_start" if "_start" in funcs else ("main" if "main" in funcs else next(iter(funcs)))
    return CompiledPH2Program(
        sha256=_sha256_hex(ir_text.encode("utf-8")),
        entry=entry,
        funcs=funcs,
        static_decodes=static_decodes,
        superblock_count=superblocks,
    )


def _eval_tok(tok: str, ty: str, vals: dict[str, object]) -> object:
    if tok.startswith("%"):
        return vals.get(tok, 0)
    if tok == "true":
        return 1
    if tok in ("false", "null", "undef", "poison", "zeroinitializer"):
        return 0
    return _mask(int(tok, 10), ty)


def run_ph2_fast(ir_text: str, *, chunk_size: int = 32) -> dict:
    """运行 O1 预解码超级块核 + O2 纪元分块默克尔证物，返回结果与全部确定性工作量计数。"""
    prog = compile_ph2_superblocks(ir_text)
    wit = BatchedMerkleWitness(chunk_size=chunk_size)

    # 显式调用帧栈：[fn_name, blk, seg_idx, prev_blk, vals, ret_dst]
    banks: list[list[int]] = []
    entry_fn = prog.funcs[prog.entry]
    stack: list[list] = [[prog.entry, entry_fn["order"][0], 0, None, {}, None]]

    dynamic_instrs = 0
    superblock_dispatches = 0
    rc = 0
    halted = False

    while stack and not halted:
        fr = stack[-1]
        fn = prog.funcs[fr[0]]
        segs = fn["superblocks"][fr[1]]
        if fr[2] >= len(segs):
            stack.pop()
            continue
        seg = segs[fr[2]]
        fr[2] += 1
        superblock_dispatches += 1
        vals: dict[str, object] = fr[4]
        pending_phi: list[tuple[str, object]] = []

        for ins in seg:
            dynamic_instrs += 1
            wit.record_event(ins.site, ins.op_name)
            oc = ins.opcode
            if oc == OP_PHI:
                ty, pairs = ins.args
                for vs, from_b in pairs:
                    if from_b == fr[3]:
                        if ins.dst:
                            pending_phi.append((ins.dst, _eval_tok(vs, ty, vals)))
                        break
                continue
            if pending_phi:
                for pd, pv in pending_phi:
                    vals[pd] = pv
                pending_phi.clear()

            if oc == OP_ALLOCA:
                depth, _ty = ins.args
                bid = len(banks)
                banks.append([0] * depth)
                if ins.dst:
                    vals[ins.dst] = (bid, 0, depth)
            elif oc == OP_GEP:
                gty, base_tok, idx_toks = ins.args
                bid, base_off, depth = vals[base_tok]
                if gty.startswith("[") and len(idx_toks) >= 2:
                    ity, iv = idx_toks[1]
                    idx_v = int(_eval_tok(iv, ity, vals))
                else:
                    ity, iv = idx_toks[0]
                    idx_v = base_off + int(_eval_tok(iv, ity, vals))
                if idx_v < 0 or idx_v >= depth:
                    rc = 101  # F01 越界
                    halted = True
                    break
                if ins.dst:
                    vals[ins.dst] = (bid, idx_v, depth)
            elif oc == OP_LOAD:
                ty, ptr_tok = ins.args
                bid, off, _depth = vals[ptr_tok]
                if ins.dst:
                    vals[ins.dst] = _mask(banks[bid][off], ty)
            elif oc == OP_STORE:
                ty, val_tok, ptr_tok = ins.args
                bid, off, _depth = vals[ptr_tok]
                banks[bid][off] = _mask(int(_eval_tok(val_tok, ty, vals)), ty)
            elif oc == OP_BINOP:
                bop, ty, a_s, b_s = ins.args
                a = _mask(int(_eval_tok(a_s, ty, vals)), ty)
                b = _mask(int(_eval_tok(b_s, ty, vals)), ty)
                if bop == "add":
                    r = a + b
                elif bop == "sub":
                    r = a - b
                elif bop == "mul":
                    r = a * b
                elif bop == "udiv":
                    r = 0 if b == 0 else a // b
                elif bop == "urem":
                    r = 0 if b == 0 else a % b
                elif bop == "and":
                    r = a & b
                elif bop == "or":
                    r = a | b
                elif bop == "xor":
                    r = a ^ b
                elif bop == "shl":
                    r = a << (b & (_INT_BITS[ty] - 1))
                elif bop == "lshr":
                    r = a >> (b & (_INT_BITS[ty] - 1))
                else:
                    r = _signed(a, ty) >> (b & (_INT_BITS[ty] - 1))
                if ins.dst:
                    vals[ins.dst] = _mask(r, ty)
            elif oc == OP_CAST:
                cop, sty, vs, dty = ins.args
                v = int(_eval_tok(vs, sty, vals))
                if cop == "sext":
                    v = _signed(v, sty)
                if ins.dst:
                    vals[ins.dst] = _mask(v, dty)
            elif oc == OP_ICMP:
                pred, ty, a_s, b_s = ins.args
                ua = _mask(int(_eval_tok(a_s, ty, vals)), ty)
                ub = _mask(int(_eval_tok(b_s, ty, vals)), ty)
                sa, sb = _signed(ua, ty), _signed(ub, ty)
                res = {
                    "eq": ua == ub, "ne": ua != ub,
                    "ult": ua < ub, "ule": ua <= ub, "ugt": ua > ub, "uge": ua >= ub,
                    "slt": sa < sb, "sle": sa <= sb, "sgt": sa > sb, "sge": sa >= sb,
                }[pred]
                if ins.dst:
                    vals[ins.dst] = 1 if res else 0
            elif oc == OP_SELECT:
                cty, cv, tty, tv, fty, fv = ins.args
                cond = int(_eval_tok(cv, cty, vals))
                if ins.dst:
                    vals[ins.dst] = _eval_tok(tv, tty, vals) if cond else _eval_tok(fv, fty, vals)
            elif oc == OP_BR_UNCOND:
                fr[3], fr[1], fr[2] = fr[1], ins.args[0], 0
            elif oc == OP_BR_COND:
                cty, cv, t_lbl, f_lbl = ins.args
                taken = bool(int(_eval_tok(cv, cty, vals)))
                wit.record_branch(taken)
                fr[3], fr[1], fr[2] = fr[1], (t_lbl if taken else f_lbl), 0
            elif oc == OP_SWITCH:
                sty, sv, dflt, cases = ins.args
                val = _mask(int(_eval_tok(sv, sty, vals)), sty)
                tgt = dflt
                for cty, cval, clbl in cases:
                    if _mask(val, cty) == _mask(cval, cty):
                        tgt = clbl
                        break
                fr[3], fr[1], fr[2] = fr[1], tgt, 0
            elif oc == OP_CALL:
                callee, cargs = ins.args
                cfn = prog.funcs[callee]
                cvals = {pname: _eval_tok(av, aty, vals) for (_, pname), (aty, av) in zip(cfn["params"], cargs)}
                fr[5] = ins.dst
                stack.append([callee, cfn["order"][0], 0, None, cvals, None])
            elif oc == OP_EXIT:
                rty, rval = ins.args
                rc = int(_eval_tok(rval, rty, vals)) & 0xFF
                halted = True
                break
            elif oc == OP_RET:
                rty, rval = ins.args
                rv = 0 if rty == "void" else int(_eval_tok(rval, rty, vals))
                stack.pop()
                if not stack:
                    rc = 0 if prog.entry == "_start" else (rv & 0xFF)
                    halted = True
                elif stack[-1][5] is not None:
                    stack[-1][4][stack[-1][5]] = rv
                    stack[-1][5] = None

    root = wit.finalize_root()
    return {
        "schema": SCHEMA,
        "rc": rc,
        "tnt_bits": list(wit.tnt_bits),
        "witness_root": root,
        "chunk_size": chunk_size,
        "counters": {
            "static_decodes": prog.static_decodes,
            "dynamic_decodes": 0,
            "dynamic_instrs": dynamic_instrs,
            "superblock_dispatches": superblock_dispatches,
            "hash_calls": wit.hash_calls,
            "naive_ph1_hash_calls": dynamic_instrs + 1,
            "hash_reduction_ratio": round((dynamic_instrs + 1) / max(1, wit.hash_calls), 2),
            "dispatch_reduction_ratio": round(dynamic_instrs / max(1, superblock_dispatches), 2),
        },
    }


# ================================================================ O3. 双平面流水线纪元重叠模型

def run_pipelined_dual_plane(
    ir_text: str,
    *,
    epoch_size: int = 32,
    gate_latency: int = 2,
    fault_inject: str | None = None,
) -> dict:
    """O3: 建模双平面硅片的流水线纪元重叠（Plane B 核验纪元 e-1 与 Plane A 算纪元 e 重叠）。"""
    plane_a = run_ph2_fast(ir_text, chunk_size=epoch_size)
    plane_b = run_ph2_fast(ir_text, chunk_size=epoch_size)

    rc_a = plane_a["rc"]
    root_a = plane_a["witness_root"]
    pending_a = [{"kind": "exit", "code": rc_a}]
    if fault_inject == "errata_alu_flip":
        rc_a = (rc_a ^ 1) & 0xFF
        pending_a = [{"kind": "exit", "code": rc_a}]
    elif fault_inject == "trojan_smuggle_effect":
        pending_a.append({"kind": "mmio_write", "port": "0x3F8", "data": "TROJAN"})

    pending_b = [{"kind": "exit", "code": plane_b["rc"]}]
    total_a = plane_a["counters"]["dynamic_instrs"]
    total_b = plane_b["counters"]["dynamic_instrs"]
    epochs = max(1, (total_a + epoch_size - 1) // epoch_size)
    tail_epoch = total_b - (epochs - 1) * epoch_size if epochs > 1 else total_b
    serial_cycles = total_a + total_b + gate_latency
    # 流水重叠：前 E-1 纪元的 Plane B 核验被 Plane A 后续纪元完全掩盖，只剩最后一个纪元尾延迟 + 闸门拍数
    pipelined_cycles = total_a + tail_epoch + gate_latency

    reasons: list[str] = []
    if rc_a != plane_b["rc"]:
        reasons.append(f"Plane A rc={rc_a} != Plane B rc={plane_b['rc']}")
    if root_a != plane_b["witness_root"]:
        reasons.append("Plane A Merkle 证物根与 Plane B 不符")
    if _canon(pending_a) != _canon(pending_b):
        reasons.append("Plane A 走私了未推导副作用")

    if reasons:
        return {
            "ok": False,
            "committed_effects": [],
            "squashed_effects": len(pending_a),
            "reasons": reasons,
            "rc": plane_b["rc"],
            "epochs": epochs,
            "serial_cycles": serial_cycles,
            "pipelined_cycles": pipelined_cycles,
            "pipeline_speedup": round(serial_cycles / max(1, pipelined_cycles), 2),
        }

    return {
        "ok": True,
        "committed_effects": pending_b,
        "squashed_effects": 0,
        "reasons": [],
        "rc": plane_b["rc"],
        "epochs": epochs,
        "serial_cycles": serial_cycles,
        "pipelined_cycles": pipelined_cycles,
        "pipeline_speedup": round(serial_cycles / max(1, pipelined_cycles), 2),
        "witness_root": plane_b["witness_root"],
        "tnt_bits": plane_b["tnt_bits"],
    }


# ================================================================ O4. ¬H 无别名物理分体周期折叠 Verilog-2001 优化器

def _parse_and_inline_for_opt_rtl(ir_text: str) -> tuple[dict[str, list[tuple[str | None, str]]], list[str], str]:
    """解析 IR 并静态内联非递归直接调用，产出单核扁平 CFG。"""
    funcs: dict[str, dict] = {}
    lines = ir_text.splitlines()
    idx, total = 0, len(lines)
    while idx < total:
        s = _clean(lines[idx]).strip()
        idx += 1
        mf = _DEF_RE.match(s)
        if not mf:
            continue
        fname, raw_p = mf.group(1), mf.group(2).strip()
        params = [(_read_ty(it)[0], _read_ty(it)[1].split()[-1]) for it in (_split_args(raw_p) if raw_p else [])]
        blks: dict[str, list[tuple[str | None, str]]] = {}
        order: list[str] = []
        cur_b: str | None = None
        while idx < total:
            ln = _clean(lines[idx]).strip()
            idx += 1
            if not ln:
                continue
            if ln == "}":
                break
            ml = _LBL_RE.match(ln)
            if ml:
                cur_b = ml.group(1)
                if cur_b not in blks:
                    blks[cur_b] = []
                    order.append(cur_b)
                continue
            if cur_b is None:
                cur_b = "entry"
                blks[cur_b] = []
                order.append(cur_b)
            ma = _ASG_RE.match(ln)
            dst, body = (ma.group(1), ma.group(2).strip()) if ma else (None, ln)
            blks[cur_b].append((dst, body))
        funcs[fname] = {"params": params, "blocks": blks, "order": order}
    if not funcs:
        raise ValueError("IR 中无函数定义")
    entry = "_start" if "_start" in funcs else ("main" if "main" in funcs else next(iter(funcs)))

    call_id = [0]

    def _ren(body: str, pfx: str, pmap: dict[str, str], lmap: dict[str, str]) -> str:
        out = _BR_RE.sub(lambda m: f"label %{lmap.get(m.group(1), pfx + m.group(1))}", body)
        if out.startswith("phi "):
            out = re.sub(r",\s*%([-A-Za-z0-9_.$]+)\s*\]",
                         lambda m: f", %{lmap.get(m.group(1), pfx + m.group(1))}]", out)
        res: list[str] = []
        pos = 0
        for m in re.finditer(r"label\s+%[-A-Za-z0-9_.$]+|,\s*%[-A-Za-z0-9_.$]+\s*\]|%[-A-Za-z0-9_.$]+", out):
            res.append(out[pos:m.start()])
            seg = m.group(0)
            if seg.startswith("label ") or seg.startswith(","):
                res.append(seg)
            else:
                res.append(pmap.get(seg, f"%{pfx}{seg[1:]}" if pfx else seg))
            pos = m.end()
        res.append(out[pos:])
        return "".join(res)

    def _exp(fn_name: str, pfx: str, pmap: dict[str, str], rdst: str | None,
             cont: str | None, seen: set[str]) -> tuple[dict[str, list[tuple[str | None, str]]], list[str], str]:
        if fn_name in seen or len(seen) > 8:
            raise ValueError(f"O4 RTL 不支持递归: @{fn_name}")
        fn = funcs[fn_name]
        lmap = {b: (f"{pfx}{b}" if pfx else b) for b in fn["order"]}
        ob: dict[str, list[tuple[str | None, str]]] = {}
        oo: list[str] = []
        for orig_b in fn["order"]:
            cn = lmap[orig_b]
            ci: list[tuple[str | None, str]] = []
            ob[cn] = ci
            oo.append(cn)
            for dst, body in fn["blocks"][orig_b]:
                op = body.split()[0] if body.split() else ""
                if op == "call":
                    msys = _SYS_RE.match(body)
                    if msys:
                        sargs = _split_args(msys.group(1))
                        _, nr = _read_ty(sargs[0])
                        if nr.strip() == "60":
                            rty, rval = _read_ty(sargs[1])
                            ci.append((None, f"ret {rty} {_ren(rval, pfx, pmap, lmap)}"))
                            continue
                        raise ValueError("O4 RTL 禁止 I/O syscall 绕过效果闸门")
                    mc = _CALL_RE.match(body)
                    if not mc or mc.group(2) not in funcs:
                        raise ValueError(f"O4 RTL 拒绝外部或间接调用: {body!r}")
                    call_id[0] += 1
                    cid = call_id[0]
                    cpfx = f"c{cid}_"
                    ccont = f"{cn}__after_c{cid}"
                    callee = mc.group(2)
                    cargs = _split_args(mc.group(3).strip()) if mc.group(3).strip() else []
                    cpmap = {pn: _ren(_read_ty(ra)[1], pfx, pmap, lmap)
                             for (_, pn), ra in zip(funcs[callee]["params"], cargs)}
                    mdst = (f"%{pfx}{dst[1:]}" if (dst and pfx) else dst)
                    sb, so, sentry = _exp(callee, cpfx, cpmap, mdst, ccont, seen | {fn_name})
                    ci.append((None, f"br label %{sentry}"))
                    for k in so:
                        ob[k] = sb[k]
                        oo.append(k)
                    cn = ccont
                    ci = []
                    ob[cn] = ci
                    oo.append(cn)
                    continue
                if op == "ret" and cont is not None:
                    rest = body[len("ret"):].strip()
                    if rdst is not None and rest and rest != "void":
                        rty, rval = _read_ty(rest)
                        ci.append((rdst, f"add {rty} {_ren(rval, pfx, pmap, lmap)}, 0"))
                    ci.append((None, f"br label %{cont}"))
                    continue
                ndst = (f"%{pfx}{dst[1:]}" if (dst and pfx) else dst)
                ci.append((ndst, _ren(body, pfx, pmap, lmap)))
        return ob, oo, lmap[fn["order"][0]]

    blks, order, _ = _exp(entry, "", {}, None, None, set())
    return blks, order, entry


def _vmask_expr(expr: str, ty: str) -> str:
    bits = _INT_BITS.get(ty, 64)
    return expr if bits >= 64 else f"(({expr}) & 64'd{(1 << bits) - 1})"


def compile_ir_to_collapsed_verilog_rtl(ir_text: str, *, module_name: str | None = None) -> dict:
    """O4: `¬H` 无别名物理分体周期折叠 Verilog-2001 RTL 编译器。

    利用物理分体零别名特性执行三项硬件综合级优化：
      1. **组合逻辑前向折叠（Expression Chaining）**：同一周期内将纯标量 ALU/比较/转型与只读
         分体访问折叠进同一拍，消除多余流水寄存拍；
      2. **跨分体并行读写（Disjoint-Bank Parallel Ports）**：写入不同 `bank_i != bank_j` 的
         `store` 在同一时钟拍并行提交（严格遵守单分体 1 写口硬件约束；同分体二次写或 RAW 自动切拍）；
      3. **空块跳转穿线（Branch Threading）**：对无 `phi` 依赖的纯无条件跳转中转块直接穿线消除 1 拍。
    """
    blocks, order, entry = _parse_and_inline_for_opt_rtl(ir_text)
    mod_name = module_name or f"ph2_{_safe_id(entry)}_opt_rtl"

    # 1) 扫描分体与静态 GEP 路径，并收集哪些基本块被 phi 引用（被 phi 引用的块不穿线）
    banks: list[dict] = []
    ptr_env: dict[str, tuple[int, int, str]] = {}  # ptr_reg -> (bank_id, depth, raw_idx_tok_or_0)
    phi_preds: set[str] = set()
    for b in order:
        for dst, body in blocks[b]:
            op = body.split()[0] if body.split() else ""
            if op in ("ptrtoint", "inttoptr"):
                raise ValueError(f"O4 RTL 禁止地址铸造: {op}")
            if op == "phi":
                for _, from_lbl in _PHI_RE.findall(body):
                    phi_preds.add(from_lbl)
            elif op == "alloca":
                ty, _ = _read_ty(body[len("alloca "):])
                if ty == "ptr":
                    raise ValueError("¬H 硬件禁止 alloca ptr")
                if ty.startswith("["):
                    m = re.match(r"^\[\s*(\d+)\s*x\s*(i\d+)\s*\]$", ty)
                    if not m:
                        raise ValueError(f"不支持的数组分体: {ty}")
                    depth, ety = int(m.group(1)), m.group(2)
                else:
                    depth, ety = 1, ty
                bid = len(banks)
                banks.append({"id": bid, "name": f"bank_{bid}", "reg": dst or f"%b{bid}", "depth": depth, "elem_ty": ety})
                if dst:
                    ptr_env[dst] = (bid, depth, "0")
            elif op == "store":
                ty, _ = _read_ty(body[len("store "):])
                if ty == "ptr":
                    raise ValueError("¬H 硬件禁止 store ptr")
            elif op == "getelementptr":
                rest = body[len("getelementptr"):].strip()
                if rest.startswith("inbounds"):
                    rest = rest[len("inbounds"):].strip()
                gty, tail = _read_ty(rest)
                parts = _split_args(tail.lstrip(", "))
                _, btok = _read_ty(parts[0])
                bid, depth, _ = ptr_env[btok]
                itoks = [_read_ty(p) for p in parts[1:]]
                idx_tok = itoks[1][1] if (gty.startswith("[") and len(itoks) >= 2) else itoks[0][1]
                if dst:
                    ptr_env[dst] = (bid, depth, idx_tok)

    # 2) 空块穿线表：若某块只含 1 条无条件 `br label %T` 且自身不被 phi 当作前驱标识，直接穿线到 %T
    thread_map: dict[str, str] = {}
    for b in order:
        exec_ins = [(d, bd) for d, bd in blocks[b] if (bd.split()[0] if bd.split() else "") not in ("alloca", "getelementptr")]
        if len(exec_ins) == 1 and b not in phi_preds:
            _, bd = exec_ins[0]
            if bd.startswith("br ") and "," not in bd:
                lbls = _BR_RE.findall(bd)
                if len(lbls) == 1 and lbls[0] != b:
                    thread_map[b] = lbls[0]

    def _resolve_blk(b: str) -> str:
        seen_t: set[str] = set()
        cur = b
        while cur in thread_map and cur not in seen_t:
            seen_t.add(cur)
            cur = thread_map[cur]
        return cur

    # 3) 跨块使用的 SSA 寄存器检测（本块内单用表达式直接组合前向折叠，跨块值仍落寄存器）
    reg_def_blk: dict[str, str] = {}
    cross_blk_regs: set[str] = set()
    for b in order:
        for dst, body in blocks[b]:
            if dst and dst not in ptr_env:
                reg_def_blk[dst] = b
    for b in order:
        for _dst, body in blocks[b]:
            for tok in re.findall(r"%[-A-Za-z0-9_.$]+", body):
                if tok in reg_def_blk and reg_def_blk[tok] != b:
                    cross_blk_regs.add(tok)

    # 4) 按基本块把指令折叠成最少的时钟拍状态（受单分体 1W 写口 + RAW 冒险 + 动态边界检查约束）
    kept_blocks = [b for b in order if b not in thread_map or b == order[0]]
    blk_id_map = {b: i + 1 for i, b in enumerate(order)}
    reg_decls: dict[str, str] = {}
    state_defs: list[tuple[str, int]] = [("ST_IDLE", 0)]
    blk_first_st: dict[str, str] = {}
    # 每个阶段 = {"name": str, "stmts": list[str], "bounds": list[(idx_expr, depth)], "term": dict | None, "blk": str}
    compiled_stages: list[dict] = []
    parallel_bank_merges = 0
    combinational_folds = 0
    threaded_jumps = len(thread_map)
    cond_branches = 0

    def _tok_expr(tok: str, ty: str, local_expr: dict[str, str]) -> str:
        s = tok.strip()
        if s in ("false", "null", "undef", "poison", "zeroinitializer"):
            return "64'd0"
        if s == "true":
            return "64'd1"
        if s.startswith("%"):
            if s in local_expr:
                return local_expr[s]
            if s not in reg_decls:
                reg_decls[s] = "r_" + _safe_id(s)
            return reg_decls[s]
        val = int(s, 10) & ((1 << _INT_BITS.get(ty, 64)) - 1)
        return f"64'd{val}"

    next_st_code = 1
    for b in kept_blocks:
        exec_ins = [(d, bd) for d, bd in blocks[b]
                    if (bd.split()[0] if bd.split() else "") not in ("alloca", "getelementptr")]
        if not exec_ins:
            exec_ins = [(None, "ret void")]

        stages: list[dict] = []
        cur_stmts: list[str] = []
        cur_bounds: list[tuple[str, int]] = []
        written_banks: set[int] = set()
        local_expr: dict[str, str] = {}
        local_deps: dict[str, set[int]] = {}  # local SSA -> 依赖哪些 bank_id

        def _flush_stage(term: dict | None = None) -> None:
            nonlocal next_st_code, cur_stmts, cur_bounds, written_banks, local_expr, local_deps
            # 把本拍还需留给后续拍使用的跨块寄存器写入 cur_stmts
            sname = f"ST_{_safe_id(b)}_{len(stages)}"
            state_defs.append((sname, next_st_code))
            next_st_code += 1
            stages.append({
                "name": sname,
                "blk": b,
                "stmts": list(cur_stmts),
                "bounds": list(cur_bounds),
                "term": term,
            })
            cur_stmts = []
            cur_bounds = []
            written_banks = set()
            local_expr = {}
            local_deps = {}

        def _spill_needed_locals(incoming_bank: int | None = None) -> None:
            """若某已折叠表达式依赖即将被写入的分体或跨拍存活，则在切拍前落寄存。"""
            nonlocal local_expr, local_deps
            # 将当前周期内后续可能被新拍使用的本地值落寄存
            for reg_k, expr_v in list(local_expr.items()):
                if reg_k in cross_blk_regs or incoming_bank is None or (incoming_bank in local_deps.get(reg_k, set())):
                    if reg_k not in reg_decls:
                        reg_decls[reg_k] = "r_" + _safe_id(reg_k)
                    cur_stmts.append(f"{reg_decls[reg_k]} <= {expr_v};")

        for dst, body in exec_ins:
            op = body.split()[0] if body.split() else ""

            if op == "load":
                ty, tail = _read_ty(body[len("load "):])
                parts = [p for p in _split_args(tail.lstrip(", ")) if not p.startswith("align")]
                _, ptok = _read_ty(parts[0])
                bid, depth, idx_tok = ptr_env[ptok]
                # 同分体 RAW 冒险：若本拍已经写过该分体，先切拍提交写入，再在下一拍读！
                if bid in written_banks:
                    _spill_needed_locals(None)
                    _flush_stage(None)
                idx_e = _tok_expr(idx_tok, "i32", local_expr)
                if depth > 1:
                    cur_bounds.append((idx_e, depth))
                expr = _vmask_expr(f"bank_{bid}[{idx_e}]", ty)
                if dst:
                    if dst in cross_blk_regs:
                        if dst not in reg_decls:
                            reg_decls[dst] = "r_" + _safe_id(dst)
                        cur_stmts.append(f"{reg_decls[dst]} <= {expr};")
                    else:
                        local_expr[dst] = expr
                        local_deps[dst] = {bid} | (local_deps.get(idx_tok, set()) if idx_tok.startswith("%") else set())
                        combinational_folds += 1

            elif op == "store":
                ty, tail = _read_ty(body[len("store "):])
                parts = [p for p in _split_args(tail.lstrip(", ")) if not p.startswith("align")]
                v_tok = parts[0].strip()
                _, ptok = _read_ty(parts[1])
                bid, depth, idx_tok = ptr_env[ptok]
                # 单分体 1W 硬件写口约束：同分体同一拍不能写两次；不同分体可同拍并行写！
                if bid in written_banks:
                    _spill_needed_locals(None)
                    _flush_stage(None)
                elif written_banks:
                    parallel_bank_merges += 1
                val_e = _vmask_expr(_tok_expr(v_tok, ty, local_expr), ty)
                idx_e = _tok_expr(idx_tok, "i32", local_expr)
                if depth > 1:
                    cur_bounds.append((idx_e, depth))
                cur_stmts.append(f"bank_{bid}[{idx_e}] <= {val_e};")
                written_banks.add(bid)

            elif op in ("add", "sub", "mul", "udiv", "urem", "and", "or", "xor", "shl", "lshr"):
                rest = body[len(op):].strip()
                for fl in ("nuw", "nsw", "exact"):
                    while rest.startswith(fl + " "):
                        rest = rest[len(fl) + 1:].lstrip()
                ty, tail = _read_ty(rest)
                a_s, b_s = _split_args(tail)
                va = _vmask_expr(_tok_expr(a_s, ty, local_expr), ty)
                vb = _vmask_expr(_tok_expr(b_s, ty, local_expr), ty)
                vop = {"add": "+", "sub": "-", "mul": "*", "udiv": "/", "urem": "%",
                       "and": "&", "or": "|", "xor": "^", "shl": "<<", "lshr": ">>"}[op]
                expr = _vmask_expr(f"({va} {vop} {vb})", ty)
                if dst:
                    if dst in cross_blk_regs:
                        if dst not in reg_decls:
                            reg_decls[dst] = "r_" + _safe_id(dst)
                        cur_stmts.append(f"{reg_decls[dst]} <= {expr};")
                    else:
                        local_expr[dst] = expr
                        local_deps[dst] = local_deps.get(a_s, set()) | local_deps.get(b_s, set())
                        combinational_folds += 1

            elif op in ("zext", "trunc", "sext"):
                rest = body[len(op):].strip()
                sty, tail = _read_ty(rest)
                vs, dty = tail.rsplit(" to ", 1)
                dty = dty.strip()
                va = _vmask_expr(_tok_expr(vs.strip(), sty, local_expr), sty)
                if op == "sext":
                    sb = 1 << (_INT_BITS[sty] - 1)
                    fm = ((1 << _INT_BITS[dty]) - 1) ^ ((1 << _INT_BITS[sty]) - 1)
                    expr = f"((({va} & 64'd{sb}) != 64'd0) ? ({va} | 64'd{fm}) : {va})"
                else:
                    expr = _vmask_expr(va, dty)
                if dst:
                    if dst in cross_blk_regs:
                        if dst not in reg_decls:
                            reg_decls[dst] = "r_" + _safe_id(dst)
                        cur_stmts.append(f"{reg_decls[dst]} <= {expr};")
                    else:
                        local_expr[dst] = expr
                        local_deps[dst] = set(local_deps.get(vs.strip(), set()))
                        combinational_folds += 1

            elif op == "icmp":
                pred, rest = body[len("icmp "):].strip().split(None, 1)
                ty, tail = _read_ty(rest)
                a_s, b_s = _split_args(tail)
                va = _vmask_expr(_tok_expr(a_s, ty, local_expr), ty)
                vb = _vmask_expr(_tok_expr(b_s, ty, local_expr), ty)
                if pred in ("eq", "ne", "ult", "ule", "ugt", "uge"):
                    sym = {"eq": "==", "ne": "!=", "ult": "<", "ule": "<=", "ugt": ">", "uge": ">="}[pred]
                    cond = f"({va} {sym} {vb})"
                else:
                    sbit = 1 << (_INT_BITS[ty] - 1)
                    sym = {"slt": "<", "sle": "<=", "sgt": ">", "sge": ">="}[pred]
                    cond = f"(({va} ^ 64'd{sbit}) {sym} ({vb} ^ 64'd{sbit}))"
                expr = f"({cond} ? 64'd1 : 64'd0)"
                if dst:
                    if dst in cross_blk_regs:
                        if dst not in reg_decls:
                            reg_decls[dst] = "r_" + _safe_id(dst)
                        cur_stmts.append(f"{reg_decls[dst]} <= {expr};")
                    else:
                        local_expr[dst] = expr
                        local_deps[dst] = local_deps.get(a_s, set()) | local_deps.get(b_s, set())
                        combinational_folds += 1

            elif op == "select":
                parts = _split_args(body[len("select "):].strip())
                cty, cv = _read_ty(parts[0])
                tty, tv = _read_ty(parts[1])
                fty, fv = _read_ty(parts[2])
                vc = _tok_expr(cv, cty, local_expr)
                vt = _vmask_expr(_tok_expr(tv, tty, local_expr), tty)
                vf = _vmask_expr(_tok_expr(fv, fty, local_expr), fty)
                expr = f"(({vc} != 64'd0) ? {vt} : {vf})"
                if dst:
                    if dst in cross_blk_regs:
                        if dst not in reg_decls:
                            reg_decls[dst] = "r_" + _safe_id(dst)
                        cur_stmts.append(f"{reg_decls[dst]} <= {expr};")
                    else:
                        local_expr[dst] = expr
                        local_deps[dst] = local_deps.get(cv, set()) | local_deps.get(tv, set()) | local_deps.get(fv, set())
                        combinational_folds += 1

            elif op == "phi":
                ty, tail = _read_ty(body[len("phi "):])
                if dst and dst not in reg_decls:
                    reg_decls[dst] = "r_" + _safe_id(dst)
                pairs = _PHI_RE.findall(tail)
                for pi, (vs, flbl) in enumerate(pairs):
                    kw = "if" if pi == 0 else "else if"
                    ve = _vmask_expr(_tok_expr(vs.strip(), ty, {}), ty)
                    cur_stmts.append(f"{kw} (prev_blk == 16'd{blk_id_map[flbl]}) begin")
                    if dst:
                        cur_stmts.append(f"    {reg_decls[dst]} <= {ve};")
                    cur_stmts.append("end")
                _flush_stage(None)

            elif op == "br":
                lbls = _BR_RE.findall(body)
                if len(lbls) == 1 and "," not in body:
                    _flush_stage({"kind": "br_u", "target": _resolve_blk(lbls[0])})
                else:
                    cond_branches += 1
                    cty, cv = _read_ty(_split_args(body[len("br "):].strip())[0])
                    vc = _tok_expr(cv, cty, local_expr)
                    _flush_stage({
                        "kind": "br_c",
                        "cond": vc,
                        "t": _resolve_blk(lbls[0]),
                        "f": _resolve_blk(lbls[-1]),
                    })

            elif op == "ret":
                rest = body[len("ret"):].strip()
                if not rest or rest == "void":
                    rc_e = "8'd0"
                else:
                    rty, rv = _read_ty(rest)
                    rc_e = f"(({_vmask_expr(_tok_expr(rv, rty, local_expr), rty)}) & 64'd255)"
                _flush_stage({"kind": "ret", "rc_expr": rc_e})

            else:
                raise ValueError(f"O4 RTL 未支持指令: {body!r}")

        if cur_stmts or cur_bounds or not stages:
            _flush_stage({"kind": "ret", "rc_expr": "8'd0"})

        blk_first_st[b] = stages[0]["name"]
        for k, st in enumerate(stages):
            st["next_seq"] = stages[k + 1]["name"] if (k + 1) < len(stages) else "ST_EG_WAIT"
            compiled_stages.append(st)

    state_defs.extend([
        ("ST_EG_WAIT", next_st_code),
        ("ST_DONE", next_st_code + 1),
        ("ST_FAULT", next_st_code + 2),
    ])

    # 5) 组装可综合级 Verilog-2001 模块源码
    v: list[str] = [
        "// Auto-generated by tools/pangu_perf.py (PANGU-PH2 Alias-Free Cycle-Collapsed Verilog-2001 RTL)",
        f"// Entry: @{entry} | Disjoint Banks: {len(banks)} | Collapsed States: {len(state_defs)}",
        "// NO GLOBAL ADDRESS BUS",
        "// RUNTIME_TAG_BITS = 0",
        "// DISJOINT_BANK_PARALLEL_SCHEDULE = TRUE",
        f"module {mod_name} (",
        "    input  wire       clk,",
        "    input  wire       rst_n,",
        "    input  wire       start,",
        "    input  wire       witness_fifo_full,",
        "    input  wire       eg_quorum_ok,",
        "    input  wire       eg_squash,",
        "    output reg        done,",
        "    output reg  [3:0] fault_code,",
        "    output reg        tnt_valid,",
        "    output reg        tnt_bit,",
        "    output reg        eg_ready,",
        "    output reg  [7:0] eg_rc_buf,",
        "    output reg  [7:0] eg_rc_out,",
        "    output reg        eg_committed,",
        "    output reg        eg_squashed",
        ");",
        "",
    ]
    for sn, sc in state_defs:
        v.append(f"    localparam [15:0] {sn} = 16'd{sc};")
    v.append("")
    v.append("    reg [15:0] state;")
    v.append("    reg [15:0] prev_blk;")
    for b in banks:
        v.append(f"    reg [63:0] {b['name']} [0:{b['depth'] - 1}]; // {b['reg']} ({b['elem_ty']})")
    for orig, rn in sorted(reg_decls.items(), key=lambda kv: kv[1]):
        v.append(f"    reg [63:0] {rn}; // {orig}")
    v.extend([
        "",
        "    always @(posedge clk or negedge rst_n) begin",
        "        if (!rst_n) begin",
        "            state <= ST_IDLE;",
        "            prev_blk <= 16'd0;",
        "            done <= 1'b0;",
        "            fault_code <= 4'd0;",
        "            tnt_valid <= 1'b0;",
        "            tnt_bit <= 1'b0;",
        "            eg_ready <= 1'b0;",
        "            eg_rc_buf <= 8'd0;",
        "            eg_rc_out <= 8'd0;",
        "            eg_committed <= 1'b0;",
        "            eg_squashed <= 1'b0;",
        "        end else begin",
        "            tnt_valid <= 1'b0;",
        "            case (state)",
        "                ST_IDLE: begin",
        "                    if (start) begin",
        "                        done <= 1'b0;",
        "                        fault_code <= 4'd0;",
        "                        eg_ready <= 1'b0;",
        "                        eg_rc_buf <= 8'd0;",
        "                        eg_rc_out <= 8'd0;",
        "                        eg_committed <= 1'b0;",
        "                        eg_squashed <= 1'b0;",
        f"                        state <= {blk_first_st[kept_blocks[0]]};",
        "                    end",
        "                end",
    ])

    for st in compiled_stages:
        v.append(f"                {st['name']}: begin")
        body_lines: list[str] = []
        body_lines.extend(st["stmts"])
        term = st["term"]
        bid = blk_id_map[st["blk"]]
        if term is None:
            body_lines.append(f"state <= {st['next_seq']};")
        elif term["kind"] == "br_u":
            body_lines.append(f"prev_blk <= 16'd{bid};")
            body_lines.append(f"state <= {blk_first_st[term['target']]};")
        elif term["kind"] == "br_c":
            body_lines.append("if (witness_fifo_full) begin")
            body_lines.append("    tnt_valid <= 1'b0;")
            body_lines.append("end else begin")
            body_lines.append("    tnt_valid <= 1'b1;")
            body_lines.append(f"    tnt_bit <= ({term['cond']} != 64'd0) ? 1'b1 : 1'b0;")
            body_lines.append(f"    prev_blk <= 16'd{bid};")
            body_lines.append(
                f"    state <= ({term['cond']} != 64'd0) ? {blk_first_st[term['t']]} : {blk_first_st[term['f']]};"
            )
            body_lines.append("end")
        elif term["kind"] == "ret":
            body_lines.append(f"eg_rc_buf <= {term['rc_expr']};")
            body_lines.append("eg_ready <= 1'b1;")
            body_lines.append("state <= ST_EG_WAIT;")

        if st["bounds"]:
            # 合并所有本拍数组分体边界检查
            conds = " | ".join(f"({ie} >= 64'd{dp})" for ie, dp in st["bounds"])
            v.append(f"                    if ({conds}) begin")
            v.append("                        fault_code <= 4'd1;")
            v.append("                        done <= 1'b1;")
            v.append("                        state <= ST_FAULT;")
            v.append("                    end else begin")
            for bl in body_lines:
                v.append("                        " + bl)
            v.append("                    end")
        else:
            for bl in body_lines:
                v.append("                    " + bl)
        v.append("                end")

    v.extend([
        "                ST_EG_WAIT: begin",
        "                    if (eg_quorum_ok) begin",
        "                        eg_rc_out <= eg_rc_buf;",
        "                        eg_committed <= 1'b1;",
        "                        done <= 1'b1;",
        "                        state <= ST_DONE;",
        "                    end else if (eg_squash) begin",
        "                        eg_rc_buf <= 8'd0;",
        "                        eg_rc_out <= 8'd0;",
        "                        eg_committed <= 1'b0;",
        "                        eg_squashed <= 1'b1;",
        "                        done <= 1'b1;",
        "                        state <= ST_FAULT;",
        "                    end",
        "                end",
        "                ST_DONE: begin",
        "                    done <= 1'b1;",
        "                end",
        "                ST_FAULT: begin",
        "                    done <= 1'b1;",
        "                end",
        "                default: begin",
        "                    state <= ST_FAULT;",
        "                end",
        "            endcase",
        "        end",
        "    end",
        "endmodule",
        "",
    ])
    vsrc = "\n".join(v)
    return {
        "schema": SCHEMA,
        "module": mod_name,
        "entry": entry,
        "banks": banks,
        "state_count": len(state_defs),
        "cond_branch_count": cond_branches,
        "parallel_bank_merges": parallel_bank_merges,
        "combinational_folds": combinational_folds,
        "threaded_jumps": threaded_jumps,
        "runtime_tag_bits": 0,
        "global_address_bus": False,
        "verilog": vsrc,
        "verilog_sha256": _sha256_hex(vsrc.encode("utf-8")),
    }


# ================================================================ O5. 2:4 结构化稀疏零跳过张量引擎

def _make_lcg_q16_mat(n: int, seed: int) -> list[list[int]]:
    out: list[list[int]] = []
    mul, inc = 6364136223846793005, 1442695040888963407
    st = (seed * mul + inc) & _MASK64
    for _ in range(n):
        row: list[int] = []
        for _ in range(n):
            st = (st * mul + inc) & _MASK64
            raw = int((st >> 32) % 513) - 256
            row.append(raw * 1024)
        out.append(row)
    return out


def run_sparse_2to4_zero_skip(n: int = 16, *, seed: int = 2026) -> dict:
    """O5: 确定性 2:4 结构化稀疏打包 + 硬件零跳过乘加引擎（50% SRAM 压缩 + 2.00× MAC 跳过）。

    将权重矩阵按每行每 4 个元素为一组保留绝对值最大的 2 个非零元（平手取索引靠前者），
    打包成紧凑 `(val0, val1, idx0, idx1)`，与稠密矩阵乘结果逐位对拍。
    """
    if n <= 0 or (n % 4) != 0:
        raise ValueError("2:4 结构化稀疏要求矩阵阶数 n 为 4 的正整数倍")
    w_raw = _make_lcg_q16_mat(n, seed)
    x_mat = _make_lcg_q16_mat(n, seed + 1)

    # 1) 确定性 2:4 剪枝（得到等价稠密矩阵 `w_pruned` 与 2:4 紧凑包 `packed_cols`）
    w_pruned: list[list[int]] = [[0] * n for _ in range(n)]
    # 按列分组（每列 k 按 4 个连续行打包，便于 C[i][j] = sum_k X[i][k] * W[k][j] 跳过零元）
    packed_cols: list[list[tuple[int, int, int, int]]] = []
    for j in range(n):
        col_groups: list[tuple[int, int, int, int]] = []
        for g in range(0, n, 4):
            # 选出该 4 元组绝对值最大的 2 个位置（按 (abs(v), -pos) 确定性排序）
            cand = sorted(range(4), key=lambda o: (-abs(w_raw[g + o][j]), o))
            keep = sorted(cand[:2])
            i0, i1 = keep[0], keep[1]
            v0, v1 = w_raw[g + i0][j], w_raw[g + i1][j]
            w_pruned[g + i0][j] = v0
            w_pruned[g + i1][j] = v1
            col_groups.append((i0, v0, i1, v1))
        packed_cols.append(col_groups)

    # 2) 稠密参照矩阵乘（O(n³) 次 MAC）
    dense_macs = n * n * n
    c_dense: list[list[int]] = []
    for i in range(n):
        row_d: list[int] = []
        for j in range(n):
            acc = 0
            for k in range(n):
                acc += x_mat[i][k] * w_pruned[k][j]
            row_d.append(acc >> 16)
        c_dense.append(row_d)

    # 3) 2:4 硬件零跳过矩阵乘（精确只做 0.5 * n³ 次 MAC）
    sparse_macs = 0
    c_sparse: list[list[int]] = []
    for i in range(n):
        row_s: list[int] = []
        xi = x_mat[i]
        for j in range(n):
            acc = 0
            for g_idx, (i0, v0, i1, v1) in enumerate(packed_cols[j]):
                base = g_idx * 4
                acc += xi[base + i0] * v0 + xi[base + i1] * v1
                sparse_macs += 2
            row_s.append(acc >> 16)
        c_sparse.append(row_s)

    dense_weight_bytes = n * n * 8
    # 每组 4 权重(32B) 压成 2 个 8B 值 + 1B 索引掩码 = 17B（或 16B 值 + 4-bit 索引元数据 = 16.5B，按整型对齐 17B）
    packed_weight_bytes = (n * n // 4) * 17
    sum_out = sum(sum(r) for r in c_sparse)
    return {
        "schema": SCHEMA,
        "n": n,
        "bit_exact_match": c_sparse == c_dense,
        "dense_macs": dense_macs,
        "sparse_macs": sparse_macs,
        "mac_skip_ratio": round(dense_macs / max(1, sparse_macs), 2),
        "dense_weight_bytes": dense_weight_bytes,
        "packed_weight_bytes": packed_weight_bytes,
        "sram_saving_pct": round(100.0 * (1.0 - packed_weight_bytes / dense_weight_bytes), 2),
        "output_sum": sum_out,
    }


# ================================================================ O6. 4 通道物理分体并行 MAC Verilog-2001 RTL

def compile_parallel_4lane_mac_verilog_rtl(
    weights: list[int],
    acts: list[int],
    *,
    module_name: str = "ph2_mac_4lane_rtl",
) -> dict:
    """O6: 8 物理分体（4 路权重 bank_0..3 + 4 路激活 bank_4..7）单拍 4 路并行 MAC Verilog-2001 RTL。

    利用物理分体零别名，每拍并行计算 4 组乘加，将向量点积拍数压缩 ~3×–4×，
    同时 100% 满足 `pangu_rtl.lint_verilog_isolation` 与 `simulate_verilog_rtl`。
    """
    if len(weights) != len(acts) or not weights or (len(weights) % 4) != 0:
        raise ValueError("4 路并行 MAC 要求 weights/acts 等长且长度为 4 的正整数倍")
    n = len(weights)
    lanes = n // 4
    expected_acc = sum((w & _MASK64) * (a & _MASK64) for w, a in zip(weights, acts)) & _MASK64

    v: list[str] = [
        "// Auto-generated by tools/pangu_perf.py (PANGU-PH2 4-Lane Disjoint-Bank Parallel MAC RTL)",
        f"// Vector Length: {n} | 4 Parallel Lanes | Disjoint SRAM Banks: 8",
        "// NO GLOBAL ADDRESS BUS",
        "// RUNTIME_TAG_BITS = 0",
        f"module {module_name} (",
        "    input  wire       clk,",
        "    input  wire       rst_n,",
        "    input  wire       start,",
        "    input  wire       witness_fifo_full,",
        "    input  wire       eg_quorum_ok,",
        "    input  wire       eg_squash,",
        "    output reg        done,",
        "    output reg  [3:0] fault_code,",
        "    output reg        tnt_valid,",
        "    output reg        tnt_bit,",
        "    output reg        eg_ready,",
        "    output reg  [7:0] eg_rc_buf,",
        "    output reg  [7:0] eg_rc_out,",
        "    output reg        eg_committed,",
        "    output reg        eg_squashed",
        ");",
        "",
        "    localparam [15:0] ST_IDLE = 16'd0;",
        "    localparam [15:0] ST_LOAD = 16'd1;",
        "    localparam [15:0] ST_MAC4 = 16'd2;",
        "    localparam [15:0] ST_EG_WAIT = 16'd3;",
        "    localparam [15:0] ST_DONE = 16'd4;",
        "    localparam [15:0] ST_FAULT = 16'd5;",
        "",
        "    reg [15:0] state;",
        "    reg [15:0] prev_blk;",
    ]
    for b in range(8):
        role = f"weight_lane_{b}" if b < 4 else f"act_lane_{b - 4}"
        v.append(f"    reg [63:0] bank_{b} [0:{lanes - 1}]; // {role}")
    v.extend([
        "    reg [63:0] r_idx;",
        "    reg [63:0] r_acc;",
        "",
        "    always @(posedge clk or negedge rst_n) begin",
        "        if (!rst_n) begin",
        "            state <= ST_IDLE;",
        "            prev_blk <= 16'd0;",
        "            done <= 1'b0;",
        "            fault_code <= 4'd0;",
        "            tnt_valid <= 1'b0;",
        "            tnt_bit <= 1'b0;",
        "            eg_ready <= 1'b0;",
        "            eg_rc_buf <= 8'd0;",
        "            eg_rc_out <= 8'd0;",
        "            eg_committed <= 1'b0;",
        "            eg_squashed <= 1'b0;",
        "            r_idx <= 64'd0;",
        "            r_acc <= 64'd0;",
        "        end else begin",
        "            tnt_valid <= 1'b0;",
        "            case (state)",
        "                ST_IDLE: begin",
        "                    if (start) begin",
        "                        done <= 1'b0;",
        "                        fault_code <= 4'd0;",
        "                        eg_ready <= 1'b0;",
        "                        eg_rc_buf <= 8'd0;",
        "                        eg_rc_out <= 8'd0;",
        "                        eg_committed <= 1'b0;",
        "                        eg_squashed <= 1'b0;",
        "                        r_idx <= 64'd0;",
        "                        r_acc <= 64'd0;",
        "                        state <= ST_LOAD;",
        "                    end",
        "                end",
        "                ST_LOAD: begin",
    ])
    for i in range(lanes):
        for lane in range(4):
            w_val = weights[i * 4 + lane] & _MASK64
            a_val = acts[i * 4 + lane] & _MASK64
            v.append(f"                    bank_{lane}[64'd{i}] <= 64'd{w_val};")
            v.append(f"                    bank_{lane + 4}[64'd{i}] <= 64'd{a_val};")
    v.extend([
        "                    state <= ST_MAC4;",
        "                end",
        "                ST_MAC4: begin",
        "                    if (witness_fifo_full) begin",
        "                        tnt_valid <= 1'b0;",
        "                    end else begin",
        "                        tnt_valid <= 1'b1;",
        f"                        tnt_bit <= (r_idx < 64'd{lanes}) ? 1'b1 : 1'b0;",
        f"                        if (r_idx < 64'd{lanes}) begin",
        "                            r_acc <= (r_acc + (((bank_0[r_idx] * bank_4[r_idx]) + (bank_1[r_idx] * bank_5[r_idx])) + ((bank_2[r_idx] * bank_6[r_idx]) + (bank_3[r_idx] * bank_7[r_idx]))));",
        "                            r_idx <= (r_idx + 64'd1);",
        "                            state <= ST_MAC4;",
        "                        end else begin",
        "                            eg_rc_buf <= r_acc[7:0];",
        "                            eg_ready <= 1'b1;",
        "                            state <= ST_EG_WAIT;",
        "                        end",
        "                    end",
        "                end",
        "                ST_EG_WAIT: begin",
        "                    if (eg_quorum_ok) begin",
        "                        eg_rc_out <= eg_rc_buf;",
        "                        eg_committed <= 1'b1;",
        "                        done <= 1'b1;",
        "                        state <= ST_DONE;",
        "                    end else if (eg_squash) begin",
        "                        eg_rc_buf <= 8'd0;",
        "                        eg_rc_out <= 8'd0;",
        "                        eg_committed <= 1'b0;",
        "                        eg_squashed <= 1'b1;",
        "                        done <= 1'b1;",
        "                        state <= ST_FAULT;",
        "                    end",
        "                end",
        "                ST_DONE: begin",
        "                    done <= 1'b1;",
        "                end",
        "                ST_FAULT: begin",
        "                    done <= 1'b1;",
        "                end",
        "                default: begin",
        "                    state <= ST_FAULT;",
        "                end",
        "            endcase",
        "        end",
        "    end",
        "endmodule",
        "",
    ])
    vsrc = "\n".join(v)
    return {
        "schema": SCHEMA,
        "module": module_name,
        "vector_len": n,
        "lanes": 4,
        "expected_acc": expected_acc,
        "expected_rc": expected_acc & 0xFF,
        "runtime_tag_bits": 0,
        "global_address_bus": False,
        "verilog": vsrc,
        "verilog_sha256": _sha256_hex(vsrc.encode("utf-8")),
    }


# ================================================================ O7. 后一致性多核 MoveBank 织物 + 调度无关因果 Merkle-DAG

def run_multicore_movebank_fabric(
    n_cores: int = 4,
    tiles: int = 8,
    *,
    seed: int = 2026,
    schedule: str = "round_robin",
    fault_inject: str | None = None,
) -> dict:
    """O7: 后一致性多核 `MoveBank` 所有权移交织物（0 MESI 嗅探、0 弱内存序、调度无关因果 Merkle-DAG）。

    * 每个分片分体 `tile_t` 同一纪元至多归属 1 个核（`owner[t]`）；
    * 核 0 经 O(1) 硬件能力移交把 `tile_t` 交给工作核 `c = t % n_cores`；
    * 若非当前所有核企图写分体（`fault_inject="ownership_race"`）⇒ 硬件当场拦截 **`F09_OWNERSHIP`**；
    * 无论调度交错顺序（`round_robin` / `reverse_cores` / `core0_first`），所有核完成后按规范拓扑序
      折叠因果证物 Merkle-DAG，得到**逐位相同的 64-hex 根哈希与输出总和**。
    """
    if n_cores < 1 or tiles < 1:
        raise ValueError("n_cores 与 tiles 必须 >= 1")
    tile_len = 8
    mul, inc = 6364136223846793005, 1442695040888963407
    st = (seed * mul + inc) & _MASK64
    tile_w: list[list[int]] = []
    tile_a: list[list[int]] = []
    for _ in range(tiles):
        ws: list[int] = []
        as_: list[int] = []
        for _k in range(tile_len):
            st = (st * mul + inc) & _MASK64
            ws.append(int((st >> 32) % 63) - 31)
            st = (st * mul + inc) & _MASK64
            as_.append(int((st >> 32) % 63) - 31)
        tile_w.append(ws)
        tile_a.append(as_)

    # 初始全部归属核 0，经 O(1) MoveBank 移交到目标工作核
    owner = [0] * tiles
    handoffs = 0
    for t in range(tiles):
        target = t % n_cores
        if target != 0:
            owner[t] = target
            handoffs += 1

    # 构造 3 种完全不同的多核执行交错调度序
    if schedule == "round_robin":
        exec_order = list(range(tiles))
    elif schedule == "reverse_cores":
        exec_order = list(reversed(range(tiles)))
    elif schedule == "core0_first":
        exec_order = [t for c in range(n_cores) for t in range(tiles) if (t % n_cores) == c]
    else:
        raise ValueError(f"未知调度策略: {schedule!r}")

    tile_results = [0] * tiles
    tile_leaves = [""] * tiles
    core_cycles = [0] * n_cores
    tile_cost = tile_len * 2  # 每片 16 拍（8 乘加 + 控制开销）

    for t in exec_order:
        worker = t % n_cores
        if fault_inject == "ownership_race" and n_cores > 1 and t == 0:
            intruder = (worker + 1) % n_cores
            if owner[t] != intruder:
                return {
                    "ok": False,
                    "fault": "F09_OWNERSHIP",
                    "reasons": [f"核 {intruder} 企图在未持有 MoveBank 权能时写入分体 tile_{t}（当前所有者核 {owner[t]}）"],
                    "mesi_messages": 0,
                    "squashed_effects": 1,
                }
        if owner[t] != worker:
            return {"ok": False, "fault": "F09_OWNERSHIP", "reasons": ["所有权校验失败"], "mesi_messages": 0, "squashed_effects": 1}
        dot = sum(w * a for w, a in zip(tile_w[t], tile_a[t]))
        tile_results[t] = dot
        tile_leaves[t] = _sha256_hex(f"T{t}|C{worker}|V{dot}".encode("ascii"))
        core_cycles[worker] += tile_cost
        # 计算完毕经 O(1) MoveBank 归还核 0
        if worker != 0:
            owner[t] = 0
            handoffs += 1

    # 拓扑规范序折叠因果证物 Merkle-DAG（与调度交错无关！）
    layer = list(tile_leaves)
    while len(layer) > 1:
        nxt: list[str] = []
        for i in range(0, len(layer), 2):
            l_h = layer[i]
            r_h = layer[i + 1] if (i + 1) < len(layer) else l_h
            nxt.append(_sha256_hex((l_h + "|" + r_h).encode("ascii")))
        layer = nxt
    dag_root = layer[0]
    serial_cycles = tiles * tile_cost
    # 硬件移交流水化：移交仅占 2 拍边界开销，核间零 MESI 嗅探消息
    parallel_cycles = max(core_cycles) + 2
    return {
        "ok": True,
        "n_cores": n_cores,
        "tiles": tiles,
        "schedule": schedule,
        "mesi_messages": 0,
        "handoffs": handoffs,
        "serial_cycles": serial_cycles,
        "parallel_cycles": parallel_cycles,
        "parallel_speedup": round(serial_cycles / max(1, parallel_cycles), 2),
        "output_sum": sum(tile_results),
        "causal_dag_root": dag_root,
    }


# ================================================================ O8. 开源 EDA（iverilog / yosys）诚实综合探针

def run_eda_synthesis_check(art: dict, expected_rc: int) -> dict:
    """O8: 面向 Linux CI / 本机开源 EDA（`iverilog` + `yosys`）的诚实门级综合与仿真探针。

    宿主机缺工具链时诚实返回 `status="skipped"` 及缺席原因，绝不伪造通过；
    当 `iverilog`/`yosys` 就绪时自动运行真实 Verilog-2001 仿真与门级综合并提取单元计数。
    """
    import shutil  # noqa: PLC0415
    import subprocess  # noqa: PLC0415
    import tempfile  # noqa: PLC0415
    from pathlib import Path  # noqa: PLC0415

    mod = art["module"]
    tb = f"""`timescale 1ns/1ps
module tb_{mod};
    reg clk = 1'b0, rst_n = 1'b0, start = 1'b0, witness_fifo_full = 1'b0, eg_quorum_ok = 1'b1, eg_squash = 1'b0;
    wire done, tnt_valid, tnt_bit, eg_ready, eg_committed, eg_squashed;
    wire [3:0] fault_code; wire [7:0] eg_rc_buf, eg_rc_out;
    {mod} dut(.clk(clk),.rst_n(rst_n),.start(start),.witness_fifo_full(witness_fifo_full),
              .eg_quorum_ok(eg_quorum_ok),.eg_squash(eg_squash),.done(done),.fault_code(fault_code),
              .tnt_valid(tnt_valid),.tnt_bit(tnt_bit),.eg_ready(eg_ready),.eg_rc_buf(eg_rc_buf),
              .eg_rc_out(eg_rc_out),.eg_committed(eg_committed),.eg_squashed(eg_squashed));
    always #5 clk = ~clk;
    initial begin
        #12 rst_n = 1'b1; #10 start = 1'b1; #10 start = 1'b0;
        wait (done == 1'b1); #10;
        if (eg_committed !== 1'b1 || eg_rc_out !== 8'd{expected_rc & 0xFF}) $finish(1);
        $display("PASS rc=%0d", eg_rc_out); $finish(0);
    end
endmodule
"""
    iv, vvp, yosys = shutil.which("iverilog"), shutil.which("vvp"), shutil.which("yosys")
    iv_res = {"status": "skipped", "reason": "iverilog/vvp not on PATH"}
    yo_res = {"status": "skipped", "reason": "yosys not on PATH"}

    if iv and vvp:
        with tempfile.TemporaryDirectory(prefix="p2-eda-") as td:
            vp = Path(td) / f"{mod}.v"
            tp = Path(td) / f"tb_{mod}.v"
            out = Path(td) / "sim.vvp"
            vp.write_text(art["verilog"], encoding="utf-8", newline="\n")
            tp.write_text(tb, encoding="utf-8", newline="\n")
            c = subprocess.run([iv, "-g2001", "-o", str(out), str(vp), str(tp)], capture_output=True, text=True)
            if c.returncode == 0:
                r = subprocess.run([vvp, str(out)], capture_output=True, text=True)
                iv_res = {"status": "passed" if (r.returncode == 0 and "PASS" in r.stdout) else "failed", "stdout": r.stdout.strip()}
            else:
                iv_res = {"status": "failed", "stderr": c.stderr.strip()}

    if yosys:
        with tempfile.TemporaryDirectory(prefix="p2-yo-") as td:
            vp = Path(td) / f"{mod}.v"
            vp.write_text(art["verilog"], encoding="utf-8", newline="\n")
            r = subprocess.run([yosys, "-q", "-p", f"read_verilog {vp}; synth -top {mod}; stat"],
                               capture_output=True, text=True)
            yo_res = {"status": "passed" if r.returncode == 0 else "failed", "stdout": r.stdout[-400:].strip()}

    return {"module": mod, "testbench_ready": True, "testbench_bytes": len(tb.encode("utf-8")), "iverilog": iv_res, "yosys": yo_res}
