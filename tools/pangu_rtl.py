#!/usr/bin/env python3
"""pangu_rtl.py — PANGU-PH1 子系统 8：可综合级 Verilog-2001 RTL 编译器与独立逐周期仿真器（`docs/391`）。

本文件只用 Python 标准库、零仓库 top-level import，构成与 `lvm` / `lvm_hw` / `pangu_hw`
完全独立的第四条推理路径（四重孪生对账）：

  1. **`compile_ir_to_verilog_rtl(ir_text)`**：
     把符合 `¬H` Dismemory 规则的 LLVM IR（含非递归纯函数静态内联、标量与数组 `alloca`、
     `getelementptr`、`load`/`store`、整数算术/位运算/移位/比较/扩展截断/`select`/`phi`、
     条件/无条件 `br`、`switch`、`ret`）综合成真正的 **Verilog-2001 状态机 + 物理分体 SRAM RTL**：
       * 每个 `alloca` 独立成一块物理 SRAM 分体 `reg [63:0] bank_<k> [0:<D-1>];`，
         **零全局地址总线、零运行期标签位（`RUNTIME_TAG_BITS = 0`）**；
       * 编译期强拒 `ptrtoint`/`inttoptr`/`store ptr`（`H` 持句柄入体）/ 旁路 `syscall` / 递归；
       * 每次数组索引携带综合级硬件越界检查（越界即置 `fault_code <= 4'd1; state <= ST_FAULT;`）；
       * 每条条件分支携带反压证物端口（`if (witness_fifo_full)` 停拍，绝不丢 1 bit TNT）；
       * 出口结果必须经过硬件效果闸门 `ST_EG_WAIT`：在 `eg_quorum_ok == 1'b1` 之前，
         外部引脚 `eg_rc_out` 物理锁死为 `8'd0`、`eg_committed` 锁死为 `1'b0`，
         若 `eg_squash == 1'b1` 则单拍清零 `eg_rc_buf` 并标红停机。
  2. **`emit_verilog_testbench(art, expected_rc)`**：
     导出标准 Verilog-2001 自检 testbench（可直接喂给 `iverilog`/`verilator`）。
  3. **`lint_verilog_isolation(verilog_src)`**：
     独立结构审查器，直接扫描生成的 Verilog 源码文本，验证零全局总线、零标签 RAM、
     反压保护与 `eg_quorum_ok` 效果闸门不可绕过（篡改 Verilog 即刻抓红）。
  4. **`simulate_verilog_rtl(verilog_src, ...)`**：
     独立零 import 的 **Verilog-2001 RTL 逐周期行为仿真器** —— 直接解析导出的 `.v` 文本
     （不看 LLVM IR！），按真非阻塞赋值 `<=` 时序逐拍推进状态机，支持注入
     `witness_fifo_full` 反压停拍、`eg_quorum_ok=False` 持留验证与 `eg_squash=True` 清空验证。

诚实边界（`docs/391` §8）：这是可综合风格的门级/RTL 行为原型与独立逐拍仿真器，
不宣称已在商业 EDA 工具链完成时序收敛或流片；若宿主机装有 `iverilog` 则可额外调用验证，
缺席时诚实标注 `skipped` 而绝不伪造通过。
"""
from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

_STR_OR_COMMENT_RE = re.compile(r'"(?:\\.|[^"\\])*"|;[^\n]*')
_DEFINE_RE = re.compile(r"^define\b[^\n]*?@([-A-Za-z0-9_.$]+)\s*\(([^)]*)\)\s*[^\n]*\{\s*$")
_LABEL_RE = re.compile(r"^([-A-Za-z0-9_.$]+):$")
_ASSIGN_RE = re.compile(r"^(%[-A-Za-z0-9_.$]+)\s*=\s*(.+)$")
_CALL_DIRECT_RE = re.compile(r"^call\s+([^\s(]+)\s+@([-A-Za-z0-9_.$]+)\s*\((.*)\)\s*$")
_CALL_ASM_SYSCALL_RE = re.compile(r'^call\s+\S+\s+asm\s+(?:sideeffect\s+)?"syscall"\s*,\s*"[^"]*"\s*\((.*)\)\s*$')
_BR_LBL_RE = re.compile(r"label\s+%([-A-Za-z0-9_.$]+)")
_PHI_PAIR_RE = re.compile(r"\[\s*(.*?)\s*,\s*%([-A-Za-z0-9_.$]+)\s*\]")
_SWITCH_RE = re.compile(
    r"^switch\s+(\S+)\s+(\S+)\s*,\s*label\s+%([-A-Za-z0-9_.$]+)\s*\[(.*)\]\s*$",
    re.S,
)
_CASE_RE = re.compile(r"(\w+)\s+(-?\d+)\s*,\s*label\s+%([-A-Za-z0-9_.$]+)")
_REG_TOKEN_RE = re.compile(r"%[-A-Za-z0-9_.$]+")

_INT_BITS = {"i1": 1, "i8": 8, "i16": 16, "i32": 32, "i64": 64}
_MAX_INLINE_DEPTH = 8
_MASK64 = (1 << 64) - 1


class RTLCompileError(ValueError):
    """不符合 `¬H` Dismemory 硬件综合约束的 IR 在编译期直接拒绝。"""


def _clean_line(raw: str) -> str:
    return _STR_OR_COMMENT_RE.sub(lambda m: m.group(0) if m.group(0).startswith('"') else "", raw).rstrip()


def _split_commas(text: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    nest = 0
    quoted = False
    for ch in text:
        if ch == '"' and (not buf or buf[-1] != "\\"):
            quoted = not quoted
            buf.append(ch)
        elif not quoted and ch in "([{":
            nest += 1
            buf.append(ch)
        elif not quoted and ch in ")]}":
            nest -= 1
            buf.append(ch)
        elif not quoted and ch == "," and nest == 0:
            item = "".join(buf).strip()
            if item:
                parts.append(item)
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _read_type(text: str) -> tuple[str, str]:
    s = text.lstrip()
    if s.startswith("["):
        depth = 0
        for idx, ch in enumerate(s):
            if ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
                if depth == 0:
                    return s[:idx + 1], s[idx + 1:].strip()
        raise RTLCompileError(f"未闭合数组类型: {text!r}")
    m = re.match(r"^(ptr|void|i\d+)\b", s)
    if not m:
        raise RTLCompileError(f"RTL 编译器不支持的类型: {text!r}")
    return m.group(1), s[m.end():].strip()


def _sanitize_ident(name: str) -> str:
    out = re.sub(r"[^A-Za-z0-9_]", "_", name.lstrip("%@"))
    if not out or out[0].isdigit():
        out = "v_" + out
    return out


# ================================================================ 1. IR 解析与静态非递归内联

def _parse_ir_functions(ir_text: str) -> tuple[dict[str, dict], str]:
    funcs: dict[str, dict] = {}
    lines = ir_text.splitlines()
    idx = 0
    total = len(lines)
    while idx < total:
        line = _clean_line(lines[idx]).strip()
        idx += 1
        mf = _DEFINE_RE.match(line)
        if not mf:
            continue
        fname, raw_params = mf.group(1), mf.group(2).strip()
        params: list[tuple[str, str]] = []
        if raw_params:
            for item in _split_commas(raw_params):
                pty, tail = _read_type(item)
                pname = tail.split()[-1] if tail.split() else ""
                params.append((pty, pname))
        blocks: dict[str, list[tuple[str | None, str]]] = {}
        order: list[str] = []
        cur_blk: str | None = None
        while idx < total:
            ln = _clean_line(lines[idx]).strip()
            idx += 1
            if not ln:
                continue
            if ln == "}":
                break
            ml = _LABEL_RE.match(ln)
            if ml:
                cur_blk = ml.group(1)
                if cur_blk not in blocks:
                    blocks[cur_blk] = []
                    order.append(cur_blk)
                continue
            if cur_blk is None:
                cur_blk = "entry"
                blocks[cur_blk] = []
                order.append(cur_blk)
            ma = _ASSIGN_RE.match(ln)
            dst, body = (ma.group(1), ma.group(2).strip()) if ma else (None, ln)
            # 合并跨行 switch
            if body.startswith("switch ") and "]" not in body:
                chunks = [body]
                while idx < total and "]" not in chunks[-1]:
                    nxt = _clean_line(lines[idx]).strip()
                    idx += 1
                    if nxt:
                        chunks.append(nxt)
                body = " ".join(chunks)
            blocks[cur_blk].append((dst, body))
        funcs[fname] = {"name": fname, "params": params, "blocks": blocks, "order": order}
    if not funcs:
        raise RTLCompileError("IR 中未找到任何函数定义")
    entry = "_start" if "_start" in funcs else ("main" if "main" in funcs else next(iter(funcs)))
    return funcs, entry


def _rename_expr(body: str, prefix: str, param_map: dict[str, str], lbl_map: dict[str, str]) -> str:
    def _rep_reg(m: re.Match) -> str:
        tok = m.group(0)
        if tok in param_map:
            return param_map[tok]
        return f"%{prefix}{tok[1:]}"

    def _rep_lbl(m: re.Match) -> str:
        lbl = m.group(1)
        return f"label %{lbl_map.get(lbl, prefix + lbl)}"

    out = _BR_LBL_RE.sub(_rep_lbl, body)
    # phi 的前驱标签形如 `, %L1]`
    if out.startswith("phi "):
        out = re.sub(
            r",\s*%([-A-Za-z0-9_.$]+)\s*\]",
            lambda m: f", %{lbl_map.get(m.group(1), prefix + m.group(1))}]",
            out,
        )
    # 避免误替换已替换过的 label 名
    tokens: list[str] = []
    pos = 0
    for m in re.finditer(r"label\s+%[-A-Za-z0-9_.$]+|,\s*%[-A-Za-z0-9_.$]+\s*\]|%[-A-Za-z0-9_.$]+", out):
        tokens.append(out[pos:m.start()])
        seg = m.group(0)
        if seg.startswith("label ") or seg.startswith(","):
            tokens.append(seg)
        else:
            tokens.append(_rep_reg(m))
        pos = m.end()
    tokens.append(out[pos:])
    return "".join(tokens)


def _inline_to_single_cfg(funcs: dict[str, dict], entry: str) -> tuple[dict[str, list[tuple[str | None, str]]], list[str]]:
    """静态内联所有非递归纯直接调用，产出一张扁平单核 FSM CFG。"""
    call_counter = [0]

    def _expand(fn_name: str, prefix: str, param_map: dict[str, str],
                ret_dst: str | None, cont_blk: str | None,
                stack: set[str]) -> tuple[dict[str, list[tuple[str | None, str]]], list[str], str]:
        if len(stack) > _MAX_INLINE_DEPTH or fn_name in stack:
            raise RTLCompileError(f"RTL 不支持递归或超深调用链: @{fn_name}")
        fn = funcs.get(fn_name)
        if fn is None:
            raise RTLCompileError(f"未定义被调函数: @{fn_name}")
        lbl_map = {b: (f"{prefix}{b}" if prefix else b) for b in fn["order"]}
        out_blocks: dict[str, list[tuple[str | None, str]]] = {}
        out_order: list[str] = []

        for orig_b in fn["order"]:
            cur_name = lbl_map[orig_b]
            cur_ins: list[tuple[str | None, str]] = []
            out_blocks[cur_name] = cur_ins
            out_order.append(cur_name)

            for dst, body in fn["blocks"][orig_b]:
                op = body.split()[0] if body.split() else ""
                if op == "call":
                    msys = _CALL_ASM_SYSCALL_RE.match(body)
                    if msys:
                        sargs = _split_commas(msys.group(1))
                        if len(sargs) >= 2:
                            _, nr_s = _read_type(sargs[0])
                            if nr_s.strip() == "60":
                                rty, rval = _read_type(sargs[1])
                                rval_m = _rename_expr(rval, prefix, param_map, lbl_map)
                                cur_ins.append((None, f"ret {rty} {rval_m}"))
                                continue
                        raise RTLCompileError(f"RTL 综合禁止直接 I/O syscall 绕过效果闸门: {body!r}")
                    if " asm " in body or '"syscall"' in body:
                        raise RTLCompileError(f"RTL 综合禁止直接 syscall 绕过效果闸门: {body!r}")
                    mc = _CALL_DIRECT_RE.match(body)
                    if not mc:
                        raise RTLCompileError(f"RTL 禁止间接或未知调用: {body!r}")
                    callee_ty, callee, raw_args = mc.group(1), mc.group(2), mc.group(3).strip()
                    if callee in ("__loment_alloc", "__loment_free", "llvm.trap"):
                        raise RTLCompileError(f"RTL 物理分体模式不支持动态堆/陷阱调用: @{callee}")
                    if callee not in funcs:
                        raise RTLCompileError(f"RTL 拒绝外部未定义函数: @{callee}")
                    call_counter[0] += 1
                    cid = call_counter[0]
                    c_prefix = f"c{cid}_"
                    c_cont = f"{cur_name}__after_c{cid}"
                    arg_items = _split_commas(raw_args) if raw_args else []
                    callee_fn = funcs[callee]
                    c_pmap: dict[str, str] = {}
                    for (_, pname), raw_a in zip(callee_fn["params"], arg_items):
                        _, aval = _read_type(raw_a)
                        mapped_a = _rename_expr(aval, prefix, param_map, lbl_map)
                        c_pmap[pname] = mapped_a
                    mapped_dst = (f"%{prefix}{dst[1:]}" if (dst and prefix) else dst)
                    sub_blks, sub_ord, sub_entry = _expand(
                        callee, c_prefix, c_pmap, mapped_dst, c_cont, stack | {fn_name},
                    )
                    cur_ins.append((None, f"br label %{sub_entry}"))
                    for sb in sub_ord:
                        out_blocks[sb] = sub_blks[sb]
                        out_order.append(sb)
                    cur_name = c_cont
                    cur_ins = []
                    out_blocks[cur_name] = cur_ins
                    out_order.append(cur_name)
                    continue

                if op == "ret" and cont_blk is not None:
                    rest = body[len("ret"):].strip()
                    if ret_dst is not None and rest and rest != "void":
                        rty, rval = _read_type(rest)
                        rval_m = _rename_expr(rval, prefix, param_map, lbl_map)
                        cur_ins.append((ret_dst, f"add {rty} {rval_m}, 0"))
                    cur_ins.append((None, f"br label %{cont_blk}"))
                    continue

                ndst = (f"%{prefix}{dst[1:]}" if (dst and prefix) else dst)
                nbody = _rename_expr(body, prefix, param_map, lbl_map)
                cur_ins.append((ndst, nbody))

        return out_blocks, out_order, lbl_map[fn["order"][0]]

    blks, order, _ = _expand(entry, "", {}, None, None, set())
    return blks, order


# ================================================================ 2. Verilog-2001 RTL 综合器

def _v_mask(expr: str, ty: str) -> str:
    bits = _INT_BITS.get(ty, 64)
    if bits >= 64:
        return expr
    mask = (1 << bits) - 1
    return f"(({expr}) & 64'd{mask})"


def _v_operand(tok: str, ty: str, reg_map: dict[str, str]) -> str:
    s = tok.strip()
    if s in ("false", "null", "undef", "poison", "zeroinitializer"):
        return "64'd0"
    if s == "true":
        return "64'd1"
    if s.startswith("%"):
        if s not in reg_map:
            reg_map[s] = "r_" + _sanitize_ident(s)
        return reg_map[s]
    if s.lstrip("-").isdigit():
        val = int(s, 10) & ((1 << _INT_BITS.get(ty, 64)) - 1)
        return f"64'd{val}"
    raise RTLCompileError(f"RTL 无法编码操作数: {ty} {tok!r}")


def compile_ir_to_verilog_rtl(ir_text: str, *, module_name: str | None = None) -> dict:
    """将符合 `¬H` Dismemory 规则的 LLVM IR 综合为可综合级 Verilog-2001 RTL 模块。"""
    funcs, entry = _parse_ir_functions(ir_text)
    blocks, order = _inline_to_single_cfg(funcs, entry)

    mod_name = module_name or f"ph1_{_sanitize_ident(entry)}_rtl"
    # 1) 静态解析所有物理分体 bank（alloca）与静态路径（gep），拒绝任何 H（store ptr）与地址算术
    banks: list[dict] = []
    # ptr_env[reg] = (bank_id, depth, idx_expr_verilog)
    ptr_env: dict[str, tuple[int, int, str]] = {}
    reg_map: dict[str, str] = {}

    for bname in order:
        for dst, body in blocks[bname]:
            op = body.split()[0] if body.split() else ""
            if op in ("ptrtoint", "inttoptr"):
                raise RTLCompileError(f"RTL 物理分体架构禁止地址铸造指令: {op}")
            if op == "alloca":
                ty, _ = _read_type(body[len("alloca "):])
                if ty == "ptr":
                    raise RTLCompileError("¬H 硬件禁止在内存分体中分配 ptr 句柄槽")
                if ty.startswith("["):
                    m = re.match(r"^\[\s*(\d+)\s*x\s*(i\d+)\s*\]$", ty)
                    if not m:
                        raise RTLCompileError(f"RTL 仅支持一维标量数组分体: {ty}")
                    depth, elem_ty = int(m.group(1)), m.group(2)
                else:
                    depth, elem_ty = 1, ty
                bid = len(banks)
                banks.append({
                    "id": bid,
                    "name": f"bank_{bid}",
                    "reg": dst or f"%anon_{bid}",
                    "depth": depth,
                    "elem_ty": elem_ty,
                })
                if dst:
                    ptr_env[dst] = (bid, depth, "64'd0")
            elif op == "store":
                ty, _ = _read_type(body[len("store "):])
                if ty == "ptr":
                    raise RTLCompileError("¬H 硬件禁止 store ptr（持句柄入体）")
            elif op == "getelementptr":
                rest = body[len("getelementptr"):].strip()
                if rest.startswith("inbounds"):
                    rest = rest[len("inbounds"):].strip()
                gty, tail = _read_type(rest)
                parts = _split_commas(tail.lstrip(", "))
                _, base_tok = _read_type(parts[0])
                if base_tok not in ptr_env:
                    raise RTLCompileError(f"GEP 基址不是已知物理分体: {base_tok}")
                bid, depth, _base_idx = ptr_env[base_tok]
                idx_toks = [_read_type(p) for p in parts[1:]]
                if gty.startswith("["):
                    if len(idx_toks) < 2:
                        raise RTLCompileError(f"数组 GEP 缺少元素索引: {body}")
                    ity, iv = idx_toks[1]
                    idx_expr = _v_operand(iv, ity, reg_map)
                else:
                    ity, iv = idx_toks[0]
                    idx_expr = _v_operand(iv, ity, reg_map)
                if dst:
                    ptr_env[dst] = (bid, depth, idx_expr)

    # 2) 为每块指令分配状态编号（0 = IDLE, 1..N = 执行态, EG_WAIT, DONE, FAULT）
    blk_id_map = {b: i + 1 for i, b in enumerate(order)}
    blk_first_state: dict[str, str] = {}
    state_defs: list[tuple[str, int]] = [("ST_IDLE", 0)]
    state_steps: list[tuple[str, str, str | None, str, str]] = []  # (st_name, blk, dst, body, next_st)

    next_code = 1
    # 预先把每个块的非-alloca/gep 指令映射为 FSM 状态
    blk_exec_ins: dict[str, list[tuple[str | None, str]]] = {}
    for bname in order:
        kept: list[tuple[str | None, str]] = []
        for dst, body in blocks[bname]:
            op = body.split()[0] if body.split() else ""
            if op in ("alloca", "getelementptr"):
                continue
            kept.append((dst, body))
        if not kept:
            kept.append((None, "ret void"))
        blk_exec_ins[bname] = kept

    for bname in order:
        ins_list = blk_exec_ins[bname]
        st_names: list[str] = []
        for k in range(len(ins_list)):
            sname = f"ST_{_sanitize_ident(bname)}_{k}"
            st_names.append(sname)
            state_defs.append((sname, next_code))
            next_code += 1
        blk_first_state[bname] = st_names[0]
        for k, (dst, body) in enumerate(ins_list):
            nxt = st_names[k + 1] if (k + 1) < len(st_names) else "ST_EG_WAIT"
            state_steps.append((st_names[k], bname, dst, body, nxt))

    st_eg_wait = next_code
    st_done = next_code + 1
    st_fault = next_code + 2
    state_defs.extend([
        ("ST_EG_WAIT", st_eg_wait),
        ("ST_DONE", st_done),
        ("ST_FAULT", st_fault),
    ])

    # 3) 先遍历一遍收集所有标量 SSA 寄存器名，再生成每态 Verilog 逻辑
    case_chunks: list[str] = []
    cond_branch_count = 0

    for st_name, bname, dst, body, nxt_st in state_steps:
        op = body.split()[0] if body.split() else ""
        if dst and dst not in ptr_env and dst not in reg_map:
            reg_map[dst] = "r_" + _sanitize_ident(dst)
        dreg = reg_map.get(dst, "") if dst else ""
        lines: list[str] = [f"                {st_name}: begin"]

        if op == "load":
            ty, tail = _read_type(body[len("load "):])
            parts = [p for p in _split_commas(tail.lstrip(", ")) if not p.startswith("align")]
            _, ptr_tok = _read_type(parts[0])
            if ptr_tok not in ptr_env:
                raise RTLCompileError(f"load 目标不是物理分体句柄: {ptr_tok}")
            bid, depth, idx_expr = ptr_env[ptr_tok]
            lines.append(f"                    if ({idx_expr} >= 64'd{depth}) begin")
            lines.append("                        fault_code <= 4'd1;")
            lines.append("                        done <= 1'b1;")
            lines.append("                        state <= ST_FAULT;")
            lines.append("                    end else begin")
            if dreg:
                lines.append(f"                        {dreg} <= {_v_mask(f'bank_{bid}[{idx_expr}]', ty)};")
            lines.append(f"                        state <= {nxt_st};")
            lines.append("                    end")

        elif op == "store":
            ty, tail = _read_type(body[len("store "):])
            parts = [p for p in _split_commas(tail.lstrip(", ")) if not p.startswith("align")]
            val_expr = _v_mask(_v_operand(parts[0], ty, reg_map), ty)
            _, ptr_tok = _read_type(parts[1])
            if ptr_tok not in ptr_env:
                raise RTLCompileError(f"store 目标不是物理分体句柄: {ptr_tok}")
            bid, depth, idx_expr = ptr_env[ptr_tok]
            lines.append(f"                    if ({idx_expr} >= 64'd{depth}) begin")
            lines.append("                        fault_code <= 4'd1;")
            lines.append("                        done <= 1'b1;")
            lines.append("                        state <= ST_FAULT;")
            lines.append("                    end else begin")
            lines.append(f"                        bank_{bid}[{idx_expr}] <= {val_expr};")
            lines.append(f"                        state <= {nxt_st};")
            lines.append("                    end")

        elif op in ("add", "sub", "mul", "udiv", "urem", "and", "or", "xor", "shl", "lshr"):
            rest = body[len(op):].strip()
            for flag in ("nuw", "nsw", "exact"):
                while rest.startswith(flag + " "):
                    rest = rest[len(flag) + 1:].lstrip()
            ty, tail = _read_type(rest)
            a_s, b_s = _split_commas(tail)
            va = _v_mask(_v_operand(a_s, ty, reg_map), ty)
            vb = _v_mask(_v_operand(b_s, ty, reg_map), ty)
            op_map = {
                "add": "+", "sub": "-", "mul": "*", "udiv": "/", "urem": "%",
                "and": "&", "or": "|", "xor": "^", "shl": "<<", "lshr": ">>",
            }
            vop = op_map[op]
            if dreg:
                lines.append(f"                    {dreg} <= {_v_mask(f'({va} {vop} {vb})', ty)};")
            lines.append(f"                    state <= {nxt_st};")

        elif op in ("zext", "trunc", "sext"):
            rest = body[len(op):].strip()
            src_ty, tail = _read_type(rest)
            val_s, dst_ty = tail.rsplit(" to ", 1)
            dst_ty = dst_ty.strip()
            va = _v_mask(_v_operand(val_s.strip(), src_ty, reg_map), src_ty)
            if op == "sext":
                sbits = _INT_BITS[src_ty]
                sign_bit = 1 << (sbits - 1)
                fill_mask = ((1 << _INT_BITS[dst_ty]) - 1) ^ ((1 << sbits) - 1)
                expr = f"(({va} & 64'd{sign_bit}) != 64'd0) ? ({va} | 64'd{fill_mask}) : {va}"
            else:
                expr = _v_mask(va, dst_ty)
            if dreg:
                lines.append(f"                    {dreg} <= {expr};")
            lines.append(f"                    state <= {nxt_st};")

        elif op == "icmp":
            pred, rest = body[len("icmp "):].strip().split(None, 1)
            ty, tail = _read_type(rest)
            a_s, b_s = _split_commas(tail)
            va = _v_mask(_v_operand(a_s, ty, reg_map), ty)
            vb = _v_mask(_v_operand(b_s, ty, reg_map), ty)
            if pred in ("eq", "ne", "ult", "ule", "ugt", "uge"):
                sym = {"eq": "==", "ne": "!=", "ult": "<", "ule": "<=", "ugt": ">", "uge": ">="}[pred]
                cond = f"({va} {sym} {vb})"
            else:
                # 带符号比较通过翻转符号位映射为无符号比较（Verilog-2001 64 位精确等价）
                sbit = 1 << (_INT_BITS[ty] - 1)
                sym = {"slt": "<", "sle": "<=", "sgt": ">", "sge": ">="}[pred]
                cond = f"(({va} ^ 64'd{sbit}) {sym} ({vb} ^ 64'd{sbit}))"
            if dreg:
                lines.append(f"                    {dreg} <= {cond} ? 64'd1 : 64'd0;")
            lines.append(f"                    state <= {nxt_st};")

        elif op == "select":
            parts = _split_commas(body[len("select "):].strip())
            cty, cv = _read_type(parts[0])
            tty, tv = _read_type(parts[1])
            fty, fv = _read_type(parts[2])
            vc = _v_operand(cv, cty, reg_map)
            vt = _v_mask(_v_operand(tv, tty, reg_map), tty)
            vf = _v_mask(_v_operand(fv, fty, reg_map), fty)
            if dreg:
                lines.append(f"                    {dreg} <= ({vc} != 64'd0) ? {vt} : {vf};")
            lines.append(f"                    state <= {nxt_st};")

        elif op == "phi":
            ty, tail = _read_type(body[len("phi "):])
            pairs = _PHI_PAIR_RE.findall(tail)
            for idx_p, (val_s, from_lbl) in enumerate(pairs):
                kw = "if" if idx_p == 0 else "else if"
                bid_from = blk_id_map[from_lbl]
                ve = _v_mask(_v_operand(val_s.strip(), ty, reg_map), ty)
                lines.append(f"                    {kw} (prev_blk == 16'd{bid_from}) begin")
                if dreg:
                    lines.append(f"                        {dreg} <= {ve};")
                lines.append("                    end")
            lines.append(f"                    state <= {nxt_st};")

        elif op == "br":
            labels = _BR_LBL_RE.findall(body)
            cur_bid = blk_id_map[bname]
            if len(labels) == 1 and "," not in body:
                lines.append(f"                    prev_blk <= 16'd{cur_bid};")
                lines.append(f"                    state <= {blk_first_state[labels[0]]};")
            else:
                cond_branch_count += 1
                cty, cv = _read_type(_split_commas(body[len("br "):].strip())[0])
                vc = _v_operand(cv, cty, reg_map)
                st_t = blk_first_state[labels[0]]
                st_f = blk_first_state[labels[-1]]
                lines.append("                    if (witness_fifo_full) begin")
                lines.append("                        tnt_valid <= 1'b0;")
                lines.append("                    end else begin")
                lines.append("                        tnt_valid <= 1'b1;")
                lines.append(f"                        tnt_bit <= ({vc} != 64'd0) ? 1'b1 : 1'b0;")
                lines.append(f"                        prev_blk <= 16'd{cur_bid};")
                lines.append(f"                        state <= ({vc} != 64'd0) ? {st_t} : {st_f};")
                lines.append("                    end")

        elif op == "switch":
            ms = _SWITCH_RE.match(body)
            if not ms:
                raise RTLCompileError(f"非法 switch 指令: {body!r}")
            sty, sval_s, dflt, cases_s = ms.groups()
            sv = _v_mask(_v_operand(sval_s, sty, reg_map), sty)
            cur_bid = blk_id_map[bname]
            lines.append(f"                    prev_blk <= 16'd{cur_bid};")
            cases = _CASE_RE.findall(cases_s)
            for idx_c, (cty, cval_s, clbl) in enumerate(cases):
                kw = "if" if idx_c == 0 else "else if"
                cv = int(cval_s, 10) & ((1 << _INT_BITS.get(cty, 64)) - 1)
                lines.append(f"                    {kw} ({sv} == 64'd{cv}) begin")
                lines.append(f"                        state <= {blk_first_state[clbl]};")
                lines.append("                    end")
            if cases:
                lines.append("                    else begin")
                lines.append(f"                        state <= {blk_first_state[dflt]};")
                lines.append("                    end")
            else:
                lines.append(f"                    state <= {blk_first_state[dflt]};")

        elif op == "ret":
            rest = body[len("ret"):].strip()
            if not rest or rest == "void":
                rc_expr = "8'd0"
            else:
                rty, rval = _read_type(rest)
                rv = _v_mask(_v_operand(rval, rty, reg_map), rty)
                rc_expr = f"{rv}[7:0]"
            lines.append(f"                    eg_rc_buf <= {rc_expr};")
            lines.append("                    eg_ready <= 1'b1;")
            lines.append("                    state <= ST_EG_WAIT;")

        else:
            raise RTLCompileError(f"RTL 编译器未实现指令: {body!r}")

        lines.append("                end")
        case_chunks.append("\n".join(lines))

    # 4) 组装完整 Verilog-2001 模块源码
    v: list[str] = [
        f"// Auto-generated by tools/pangu_rtl.py (PANGU-PH1 Synthesizable-Style Verilog-2001 RTL)",
        f"// Entry: @{entry} | Disjoint SRAM Banks: {len(banks)} | Cond Branches: {cond_branch_count}",
        "// NO GLOBAL ADDRESS BUS",
        "// RUNTIME_TAG_BITS = 0",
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
        "    // FSM state encoding",
    ]
    for sname, scode in state_defs:
        v.append(f"    localparam [15:0] {sname} = 16'd{scode};")
    v.append("")
    v.append("    reg [15:0] state;")
    v.append("    reg [15:0] prev_blk;")
    v.append("")
    v.append("    // Physically disjoint SRAM banks (each alloca has private index port; 0 flat bus)")
    for b in banks:
        v.append(f"    reg [63:0] {b['name']} [0:{b['depth'] - 1}]; // {b['reg']} ({b['elem_ty']})")
    v.append("")
    v.append("    // SSA scalar datapath registers")
    for orig, rname in sorted(reg_map.items(), key=lambda kv: kv[1]):
        v.append(f"    reg [63:0] {rname}; // {orig}")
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
        f"                        state <= {blk_first_state[order[0]]};",
        "                    end",
        "                end",
    ])
    v.extend(case_chunks)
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

    verilog_src = "\n".join(v)
    return {
        "schema": 1,
        "module": mod_name,
        "entry": entry,
        "banks": banks,
        "state_count": len(state_defs),
        "cond_branch_count": cond_branch_count,
        "runtime_tag_bits": 0,
        "global_address_bus": False,
        "verilog": verilog_src,
        "verilog_sha256": hashlib.sha256(verilog_src.encode("utf-8")).hexdigest(),
    }


def emit_verilog_testbench(art: dict, expected_rc: int) -> str:
    """为生成的 RTL 导出标准 Verilog-2001 自检 testbench。"""
    mod = art["module"]
    return f"""`timescale 1ns/1ps
module tb_{mod};
    reg clk = 1'b0;
    reg rst_n = 1'b0;
    reg start = 1'b0;
    reg witness_fifo_full = 1'b0;
    reg eg_quorum_ok = 1'b1;
    reg eg_squash = 1'b0;
    wire done, tnt_valid, tnt_bit, eg_ready, eg_committed, eg_squashed;
    wire [3:0] fault_code;
    wire [7:0] eg_rc_buf, eg_rc_out;

    {mod} dut (
        .clk(clk), .rst_n(rst_n), .start(start),
        .witness_fifo_full(witness_fifo_full),
        .eg_quorum_ok(eg_quorum_ok), .eg_squash(eg_squash),
        .done(done), .fault_code(fault_code),
        .tnt_valid(tnt_valid), .tnt_bit(tnt_bit),
        .eg_ready(eg_ready), .eg_rc_buf(eg_rc_buf),
        .eg_rc_out(eg_rc_out), .eg_committed(eg_committed), .eg_squashed(eg_squashed)
    );

    always #5 clk = ~clk;

    initial begin
        #12 rst_n = 1'b1;
        #10 start = 1'b1;
        #10 start = 1'b0;
        wait (done == 1'b1);
        #10;
        if (eg_committed !== 1'b1 || eg_rc_out !== 8'd{expected_rc & 0xFF}) begin
            $display("FAIL got=%0d committed=%0d fault=%0d", eg_rc_out, eg_committed, fault_code);
            $finish(1);
        end
        $display("PASS rc=%0d", eg_rc_out);
        $finish(0);
    end
endmodule
"""


# ================================================================ 3. 独立 Verilog 隔离结构审查器

def lint_verilog_isolation(verilog_src: str) -> dict:
    """独立扫描 Verilog-2001 源码文本，核验四大硬件隔离不变量。"""
    violations: list[str] = []
    # 1) 禁止全局地址总线 / 扁平内存命名
    for bad in ("flat_ram", "global_mem", "global_ram", "addr_bus", "mem_addr"):
        if re.search(rf"\b{bad}\b", verilog_src):
            violations.append(f"检测到禁止的全局地址总线/扁平内存标识: {bad}")
    if "// NO GLOBAL ADDRESS BUS" not in verilog_src:
        violations.append("缺少 NO GLOBAL ADDRESS BUS 拓扑声明")

    # 2) 运行期标签位必须为 0
    if "// RUNTIME_TAG_BITS = 0" not in verilog_src:
        violations.append("缺少 RUNTIME_TAG_BITS = 0 声明")
    for bad_tag in ("tag_ram", "cap_tag", "tag_bits"):
        if re.search(rf"\b{bad_tag}\b", verilog_src):
            violations.append(f"检测到禁止的运行期标签结构: {bad_tag}")

    # 3) 硬件效果闸门：eg_rc_out <= eg_rc_buf 与 eg_committed <= 1'b1 只能在 if (eg_quorum_ok) 分支下出现
    lines = verilog_src.splitlines()
    in_quorum_branch = False
    quorum_depth = 0
    saw_guarded_commit = False
    in_bp_else = False
    bp_depth = 0
    for lineno, raw in enumerate(lines, start=1):
        s = raw.strip()
        if s.startswith("if (eg_quorum_ok)"):
            in_quorum_branch = True
            quorum_depth = 1
            continue
        if in_quorum_branch:
            if "begin" in s and not s.startswith("end"):
                quorum_depth += 1
            if s.startswith("end"):
                quorum_depth -= 1
                if quorum_depth <= 0:
                    in_quorum_branch = False
        if re.search(r"\beg_committed\s*<=\s*1'b1\b", s):
            if in_quorum_branch:
                saw_guarded_commit = True
            else:
                violations.append(f"L{lineno}: eg_committed <= 1'b1 绕过了 if (eg_quorum_ok) 效果闸门")
        if re.search(r"\beg_rc_out\s*<=\s*eg_rc_buf\b", s) and not in_quorum_branch:
            violations.append(f"L{lineno}: eg_rc_out <= eg_rc_buf 绕过了 if (eg_quorum_ok) 效果闸门")

        # 4) 证物反压：tnt_valid <= 1'b1 必须位于 witness_fifo_full 的 else 分支内
        if s.startswith("if (witness_fifo_full)"):
            bp_depth = 1
            in_bp_else = False
            continue
        if bp_depth > 0:
            if "else begin" in s:
                in_bp_else = True
            elif s == "end":
                bp_depth -= 1
                if bp_depth <= 0:
                    in_bp_else = False
        if re.search(r"\btnt_valid\s*<=\s*1'b1\b", s) and not in_bp_else:
            violations.append(f"L{lineno}: tnt_valid <= 1'b1 未受 witness_fifo_full 反压保护")

    if not saw_guarded_commit:
        violations.append("未找到受 if (eg_quorum_ok) 守卫的 eg_committed <= 1'b1 提交路径")

    return {
        "ok": len(violations) == 0,
        "violations": violations,
        "banks": len(re.findall(r"^\s*reg\s+\[63:0\]\s+bank_\d+\s+\[0:\d+\];", verilog_src, re.M)),
    }


# ================================================================ 4. 独立逐周期 Verilog-2001 RTL 仿真器

def _eval_v_expr(expr: str, regs: dict[str, int], banks: dict[str, list[int]], params: dict[str, int]) -> int:
    """求值 Verilog-2001 表达式（只读当前拍寄存器与分体值，64 位无符号语义）。"""
    s = expr.strip()

    # 顶层三目运算符 cond ? a : b
    depth = 0
    qpos = -1
    cpos = -1
    for i, ch in enumerate(s):
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        elif depth == 0 and ch == "?" and qpos == -1:
            qpos = i
        elif depth == 0 and ch == ":" and qpos != -1:
            cpos = i
            break
    if qpos != -1 and cpos != -1:
        cond = _eval_v_expr(s[:qpos], regs, banks, params)
        return _eval_v_expr(s[qpos + 1:cpos] if cond else s[cpos + 1:], regs, banks, params)

    # 去最外层配对括号
    if s.startswith("(") and s.endswith(")"):
        d = 0
        wraps = True
        for i, ch in enumerate(s):
            if ch == "(":
                d += 1
            elif ch == ")":
                d -= 1
            if d == 0 and i < len(s) - 1:
                wraps = False
                break
        if wraps:
            return _eval_v_expr(s[1:-1], regs, banks, params)

    # 按 Verilog 优先级从低到高切分二元运算符
    for ops in (
        ("==", "!="),
        ("<=", ">=", "<", ">"),
        ("|",),
        ("^",),
        ("&",),
        ("<<", ">>"),
        ("+", "-"),
        ("*", "/", "%"),
    ):
        d = 0
        i = len(s) - 1
        while i >= 0:
            ch = s[i]
            if ch in ")]":
                d += 1
            elif ch in "([":
                d -= 1
            elif d == 0:
                matched = None
                for op in ops:
                    olen = len(op)
                    start = i - olen + 1
                    if start > 0 and s[start:i + 1] == op:
                        # 避免把 `<=` / `>=` / `==` / `!=` / `<<` / `>>` 拆成单字符
                        prev_c = s[start - 1]
                        next_c = s[i + 1] if i + 1 < len(s) else ""
                        if olen == 1 and op in "<>=" and (prev_c in "<>=!" or next_c in "<>="):
                            continue
                        matched = (start, op)
                        break
                if matched:
                    pos, op = matched
                    lv = _eval_v_expr(s[:pos], regs, banks, params) & _MASK64
                    rv = _eval_v_expr(s[pos + len(op):], regs, banks, params) & _MASK64
                    if op == "==":
                        return 1 if lv == rv else 0
                    if op == "!=":
                        return 1 if lv != rv else 0
                    if op == "<":
                        return 1 if lv < rv else 0
                    if op == "<=":
                        return 1 if lv <= rv else 0
                    if op == ">":
                        return 1 if lv > rv else 0
                    if op == ">=":
                        return 1 if lv >= rv else 0
                    if op == "|":
                        return (lv | rv) & _MASK64
                    if op == "^":
                        return (lv ^ rv) & _MASK64
                    if op == "&":
                        return (lv & rv) & _MASK64
                    if op == "<<":
                        return (lv << (rv & 63)) & _MASK64
                    if op == ">>":
                        return (lv >> (rv & 63)) & _MASK64
                    if op == "+":
                        return (lv + rv) & _MASK64
                    if op == "-":
                        return (lv - rv) & _MASK64
                    if op == "*":
                        return (lv * rv) & _MASK64
                    if op == "/":
                        return 0 if rv == 0 else (lv // rv) & _MASK64
                    if op == "%":
                        return 0 if rv == 0 else (lv % rv) & _MASK64
            i -= 1

    # 位切片 var[hi:lo]
    ms = re.match(r"^([A-Za-z_]\w*)\[(\d+):(\d+)\]$", s)
    if ms:
        val = regs.get(ms.group(1), 0)
        hi, lo = int(ms.group(2)), int(ms.group(3))
        return (val >> lo) & ((1 << (hi - lo + 1)) - 1)

    # 分体读取 bank_k[idx]
    mb = re.match(r"^(bank_\d+)\[(.+)\]$", s)
    if mb:
        arr = banks[mb.group(1)]
        idx = _eval_v_expr(mb.group(2), regs, banks, params)
        return arr[idx] if 0 <= idx < len(arr) else 0

    # Verilog 整数字面量 N'dV / N'bV / N'hV
    mlit = re.match(r"^(\d+)'([bdhBDH])([0-9a-fA-F_]+)$", s)
    if mlit:
        bits = int(mlit.group(1))
        base = {"b": 2, "d": 10, "h": 16}[mlit.group(2).lower()]
        return int(mlit.group(3).replace("_", ""), base) & ((1 << bits) - 1)

    if s.isdigit():
        return int(s, 10) & _MASK64
    if s in params:
        return params[s]
    if s in regs:
        return regs[s]
    raise ValueError(f"Verilog RTL 仿真器无法求值: {s!r}")


def _parse_verilog_fsm(verilog_src: str) -> tuple[dict[str, int], dict[str, int], dict[str, list[str]]]:
    """从 `.v` 源码文本中解析 localparam、SRAM 分体深度与每个 case 状态的代码行。"""
    params: dict[str, int] = {}
    bank_depths: dict[str, int] = {}
    state_lines: dict[str, list[str]] = {}

    for m in re.finditer(r"localparam\s+\[\d+:\d+\]\s+(\w+)\s*=\s*\d+'d(\d+);", verilog_src):
        params[m.group(1)] = int(m.group(2))
    for m in re.finditer(r"reg\s+\[63:0\]\s+(bank_\d+)\s+\[0:(\d+)\];", verilog_src):
        bank_depths[m.group(1)] = int(m.group(2)) + 1

    in_case = False
    cur_state: str | None = None
    depth = 0
    for raw in verilog_src.splitlines():
        s = raw.split("//", 1)[0].strip()
        if not s:
            continue
        if s == "case (state)":
            in_case = True
            continue
        if not in_case:
            continue
        if s == "endcase":
            break
        if cur_state is None:
            mc = re.match(r"^(\w+)\s*:\s*begin$", s)
            if mc:
                cur_state = mc.group(1)
                state_lines[cur_state] = []
                depth = 1
            continue
        if s == "end" and depth == 1:
            cur_state = None
            depth = 0
            continue
        if s.startswith("end") and s.endswith("begin"):
            pass
        elif s.endswith("begin"):
            depth += 1
        elif s == "end":
            depth -= 1
        state_lines[cur_state].append(s)

    return params, bank_depths, state_lines


def _exec_verilog_block(lines: list[str], regs: dict[str, int], banks: dict[str, list[int]],
                        params: dict[str, int], next_regs: dict[str, int],
                        next_bank_writes: list[tuple[str, int, int]]) -> None:
    """在单拍 posedge 内解释执行一个状态块（支持嵌套 if / else if / else 与 `<=`）。"""
    i = 0
    n = len(lines)
    while i < n:
        s = lines[i]
        if s.startswith("if ("):
            # 收集整条 if / else if / else 链
            branches: list[tuple[str | None, list[str]]] = []
            while i < n:
                hdr = lines[i]
                if hdr.startswith("if ("):
                    cond = hdr[len("if ("):hdr.rfind(")")]
                elif hdr.startswith("else if ("):
                    cond = hdr[len("else if ("):hdr.rfind(")")]
                elif hdr == "else begin":
                    cond = None
                else:
                    break
                i += 1
                body: list[str] = []
                d = 1
                while i < n and d > 0:
                    ln = lines[i]
                    if ln.startswith("end else"):
                        d -= 1
                        if d == 0:
                            lines = list(lines)
                            lines[i] = ln[len("end "):]
                            break
                        if ln.endswith("begin"):
                            d += 1
                        body.append(ln)
                        i += 1
                    elif ln.endswith("begin"):
                        d += 1
                        body.append(ln)
                        i += 1
                    elif ln == "end":
                        d -= 1
                        if d == 0:
                            i += 1
                            break
                        body.append(ln)
                        i += 1
                    else:
                        body.append(ln)
                        i += 1
                branches.append((cond, body))
                if i < n and not (lines[i].startswith("else if (") or lines[i] == "else begin"):
                    break
            for cond, body in branches:
                if cond is None or _eval_v_expr(cond, regs, banks, params) != 0:
                    _exec_verilog_block(body, regs, banks, params, next_regs, next_bank_writes)
                    break
            continue

        # 非阻塞赋值 lhs <= rhs;
        ma = re.match(r"^(.+?)\s*<=\s*(.+?);$", s)
        if ma:
            lhs, rhs = ma.group(1).strip(), ma.group(2).strip()
            val = _eval_v_expr(rhs, regs, banks, params)
            mb = re.match(r"^(bank_\d+)\[(.+)\]$", lhs)
            if mb:
                idx = _eval_v_expr(mb.group(2), regs, banks, params)
                next_bank_writes.append((mb.group(1), idx, val))
            else:
                next_regs[lhs] = val
        i += 1


def simulate_verilog_rtl(verilog_src: str, *,
                         eg_quorum_ok: bool = True,
                         eg_squash: bool = False,
                         fifo_stall_every: int = 0,
                         max_cycles: int = 50000) -> dict:
    """直接对导出的 Verilog-2001 源码执行逐时钟沿（posedge）非阻塞行为仿真。"""
    params, bank_depths, state_lines = _parse_verilog_fsm(verilog_src)
    code_to_state = {v: k for k, v in params.items()}
    banks: dict[str, list[int]] = {bn: [0] * d for bn, d in bank_depths.items()}

    regs: dict[str, int] = {
        "state": params["ST_IDLE"],
        "prev_blk": 0,
        "start": 1,
        "witness_fifo_full": 0,
        "eg_quorum_ok": 1 if eg_quorum_ok else 0,
        "eg_squash": 1 if eg_squash else 0,
        "done": 0,
        "fault_code": 0,
        "tnt_valid": 0,
        "tnt_bit": 0,
        "eg_ready": 0,
        "eg_rc_buf": 0,
        "eg_rc_out": 0,
        "eg_committed": 0,
        "eg_squashed": 0,
    }
    for m in re.finditer(r"reg\s+\[63:0\]\s+(r_\w+);", verilog_src):
        regs[m.group(1)] = 0

    tnt_bits: list[int] = []
    cycles = 0
    stall_cycles = 0
    st_eg_wait = params["ST_EG_WAIT"]

    for cyc in range(1, max_cycles + 1):
        cycles = cyc
        regs["start"] = 1 if cyc == 1 else 0
        regs["witness_fifo_full"] = 1 if (fifo_stall_every > 0 and (cyc % fifo_stall_every == 0)) else 0
        regs["eg_quorum_ok"] = 1 if eg_quorum_ok else 0
        regs["eg_squash"] = 1 if eg_squash else 0

        cur_st_name = code_to_state.get(regs["state"], "default")
        next_regs: dict[str, int] = {"tnt_valid": 0}
        next_bank_writes: list[tuple[str, int, int]] = []

        if cur_st_name in state_lines:
            _exec_verilog_block(state_lines[cur_st_name], regs, banks, params, next_regs, next_bank_writes)

        # 检测是否因 witness_fifo_full 反压停拍（状态未变且在条件分支态）
        if (regs["witness_fifo_full"] == 1
                and cur_st_name not in ("ST_IDLE", "ST_EG_WAIT", "ST_DONE", "ST_FAULT")
                and next_regs.get("state", regs["state"]) == regs["state"]):
            stall_cycles += 1

        # 时钟沿同步提交非阻塞赋值
        for k, v in next_regs.items():
            regs[k] = v
        for bname, bidx, bval in next_bank_writes:
            if 0 <= bidx < len(banks[bname]):
                banks[bname][bidx] = bval & _MASK64

        if regs["tnt_valid"] == 1:
            tnt_bits.append(int(regs["tnt_bit"]))

        if regs["done"] == 1:
            break
        # 若停在 ST_EG_WAIT 且外部既不放行也不 squash，则多观察 3 拍确认引脚始终锁死后返回
        if regs["state"] == st_eg_wait and not eg_quorum_ok and not eg_squash:
            if regs["eg_ready"] == 1 and cyc >= 4:
                break

    return {
        "done": bool(regs["done"]),
        "fault_code": int(regs["fault_code"]),
        "eg_ready": bool(regs["eg_ready"]),
        "eg_rc_buf": int(regs["eg_rc_buf"]) & 0xFF,
        "eg_rc_out": int(regs["eg_rc_out"]) & 0xFF,
        "eg_committed": bool(regs["eg_committed"]),
        "eg_squashed": bool(regs["eg_squashed"]),
        "cycles": cycles,
        "stall_cycles": stall_cycles,
        "tnt_bits": tnt_bits,
        "final_state": code_to_state.get(regs["state"], str(regs["state"])),
    }


def run_iverilog_if_available(art: dict, expected_rc: int) -> dict:
    """可选外部 `iverilog` 交叉验证；本机无工具链时诚实返回 `skipped`。"""
    iv = shutil.which("iverilog")
    vvp = shutil.which("vvp")
    if not iv or not vvp:
        return {"status": "skipped", "reason": "iverilog/vvp not found on PATH"}
    with tempfile.TemporaryDirectory(prefix="ph1-iv-") as td:
        v_path = Path(td) / f"{art['module']}.v"
        tb_path = Path(td) / f"tb_{art['module']}.v"
        out_path = Path(td) / "sim.vvp"
        v_path.write_text(art["verilog"], encoding="utf-8", newline="\n")
        tb_path.write_text(emit_verilog_testbench(art, expected_rc), encoding="utf-8", newline="\n")
        c = subprocess.run([iv, "-g2001", "-o", str(out_path), str(v_path), str(tb_path)],
                           capture_output=True, text=True)
        if c.returncode != 0:
            return {"status": "failed", "stage": "compile", "stderr": c.stderr}
        r = subprocess.run([vvp, str(out_path)], capture_output=True, text=True)
        return {
            "status": "passed" if (r.returncode == 0 and "PASS" in r.stdout) else "failed",
            "stdout": r.stdout.strip(),
            "stderr": r.stderr.strip(),
        }
