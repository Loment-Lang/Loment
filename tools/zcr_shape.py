#!/usr/bin/env python3
"""zcr_shape.py — 零插桩原生收据（ZCR）S0 静态形状检查器（`docs/388` §5 S0）。

不依赖 Intel PT、不改代码生成、零编译器 import（仅 Python 标准库）：
直接读取一份 IR 文本，静态判定该程序是否满足「控制流完全决定语义事件流」四条形状门禁：

  1. **无数据相关间接跳转/调用**：禁止 `call <ret> %reg(...)` 等经寄存器的间接调用
     （允许直接调用 `@fn` 与静态可枚举的 `switch` 比较树），违规点名到 `fn:blk#idx`；
  2. **零系统调用**：用户函数内不允许出现内联 `asm ... "syscall"`
     （仅允许内部固定故障存根 `@__loment_fault` 的 `exit(100+k)` 退出路径）；
  3. **单线程**：不允许调用或声明 `clone` / `pthread_create` / `thread_spawn` / `__loment_thread_*`；
  4. **显式故障块（反 `cmov` 折叠，回应 `docs/388` §7.3）**：
     - 每一对 `*lmsok` / `*lmsbad` 守卫分支，其坏块必须显式发射 `call void @__loment_fault(i32 K)`；
       若坏块是 `skip`（拒绝器跳过）或 `@__loment_abort`（无 kind 信号），拒收；
     - 禁止以 `select`（`cmov` 形态）为访存指令或指针提供守卫，防止把故障/边界选择折叠出控制流。

同时输出规范化的 `shape_seal`（绑到 IR 字节哈希与检查结果），供 ZCR S1（`tools/nrc_verify.py`）锚定。

用法:
  python tools/zcr_shape.py FILE.ll [--json] [--allow-exit-syscall]
  python tools/zcr_shape.py --corpus [DIR]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

SCHEMA = 1
INTERNAL_PREFIX = "__loment_"

_DEFINE_RE = re.compile(r"^define\b[^\n]*?@([-A-Za-z0-9_.$]+)\s*\(")
_DECLARE_RE = re.compile(r"^declare\b[^\n]*?@([-A-Za-z0-9_.$]+)\s*\(")
_LABEL_RE = re.compile(r"^([-A-Za-z0-9_.$]+):\s*$")
_ASSIGN_RE = re.compile(r"^(%[-A-Za-z0-9_.$]+)\s*=\s*(.*)$")
_CALL_ASM_RE = re.compile(r'^call\b[^"]*\basm\b[^"]*"([^"]+)"')
_INDIRECT_CALL_RE = re.compile(r"^call\b(?:(?!\basm\b).)*?\s(%[-A-Za-z0-9_.$]+)\s*\(")
_DIRECT_CALL_RE = re.compile(r"^call\b(?:(?!\basm\b).)*?@([-A-Za-z0-9_.$]+)\s*\(")
_BR_OK_BAD_RE = re.compile(r"^br\s+i1\b.*label\s+%([-A-Za-z0-9_.$]+)\s*,\s*label\s+%([-A-Za-z0-9_.$]+)")
_FAULT_CALL_RE = re.compile(r"call\s+void\s+@__loment_fault\(i32\s+(\d+)\)")
_SYSCALL_60_RE = re.compile(r"\(i64\s+60\s*,")

THREAD_SYMBOLS = frozenset({
    "clone",
    "pthread_create",
    "thread_spawn",
    "__loment_thread_spawn",
    "__loment_thread_join",
    "__loment_thread_entry",
})


def canonical_bytes(obj: object) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


_STR_OR_COMMENT_RE = re.compile(r'"(?:\\.|[^"\\])*"|(;[^\n]*)')


def _strip_comment(line: str) -> str:
    return _STR_OR_COMMENT_RE.sub(lambda m: "" if m.group(1) else m.group(0), line)


def _parse_ir_blocks(ir_text: str) -> tuple[list[dict], set[str]]:
    """零 import 轻量 IR 函数/基本块切分（尊重多行 switch 与引号内分号）。"""
    funcs: list[dict] = []
    declares: set[str] = set()
    lines = ir_text.splitlines()
    i = 0
    n = len(lines)
    while i < n:
        raw = _strip_comment(lines[i]).strip()
        i += 1
        if not raw:
            continue
        md = _DECLARE_RE.match(raw)
        if md:
            declares.add(md.group(1))
            continue
        mf = _DEFINE_RE.match(raw)
        if not mf:
            continue
        fname = mf.group(1)
        blocks: list[dict] = []
        cur: dict | None = None
        while i < n:
            s = _strip_comment(lines[i]).strip()
            i += 1
            if not s:
                continue
            if s == "}":
                break
            ml = _LABEL_RE.match(s)
            if ml:
                cur = {"label": ml.group(1), "instrs": []}
                blocks.append(cur)
                continue
            if cur is None:
                cur = {"label": "entry", "instrs": []}
                blocks.append(cur)
            if s.startswith("switch ") and "[" in s and "]" not in s:
                parts = [s]
                while i < n:
                    nxt = _strip_comment(lines[i]).strip()
                    i += 1
                    if nxt:
                        parts.append(nxt)
                    if "]" in nxt:
                        break
                s = " ".join(parts)
            cur["instrs"].append(s)
        funcs.append({"name": fname, "blocks": blocks})
    return funcs, declares


def _split_assign(ins: str) -> tuple[str | None, str]:
    m = _ASSIGN_RE.match(ins)
    if m:
        return m.group(1), m.group(2).strip()
    return None, ins


def _bad_edge(blocks_by_name: dict[str, dict], bad_label: str) -> tuple[str, str | None]:
    blk = blocks_by_name.get(bad_label)
    if blk is None:
        return "missing", None
    for ins in blk["instrs"]:
        _, body = _split_assign(ins)
        mf = _FAULT_CALL_RE.search(body)
        if mf:
            k = int(mf.group(1))
            return "fault", (f"F0{k}" if 1 <= k <= 9 else None)
        if "@__loment_abort" in body:
            return "abort", None
    return "skip", None


def check_ir(ir_text: str, *, allow_exit_syscall: bool = False) -> dict:
    """对一份 LLVM IR 文本做 ZCR S0 四项静态形状检查。

    返回结构化报告 dict：
      ok: bool
      reasons: list[{rule, site, detail}]
      summary: {functions, blocks, instrs, branches, switches, checked_guards,
                indirect_calls, syscalls, threads, select_guards}
      program: {sha256, bytes}
      shape_seal: sha256(canonical(report without shape_seal))
    """
    raw = ir_text.encode("utf-8")
    funcs, declares = _parse_ir_blocks(ir_text)
    reasons: list[dict] = []

    n_blocks = 0
    n_instrs = 0
    n_branches = 0
    n_switches = 0
    n_checked = 0
    n_indirect = 0
    n_syscalls = 0
    n_threads = 0
    n_select_guards = 0

    # 检查外部线程符号声明（规则 3）
    for sym in sorted(declares):
        if sym in THREAD_SYMBOLS or "pthread" in sym:
            n_threads += 1
            reasons.append({
                "rule": "ZCR-THREAD",
                "site": f"declare:@{sym}",
                "detail": f"声明了线程符号 @{sym}（ZCR 仅接受单线程形状）",
            })

    for fn in funcs:
        fname = fn["name"]
        is_internal_fault = fname == "__loment_fault"
        blocks_by_name = {b["label"]: b for b in fn["blocks"]}
        # 记录本函数内的 select 结果，用于检查是否被直接用于访存/指针守卫（反 cmov 折叠）
        select_defs: dict[str, str] = {}
        # 记录 checked (lmsok -> lmsbad) 对
        ok_to_bad: dict[str, str] = {}

        for blk in fn["blocks"]:
            n_blocks += 1
            blabel = blk["label"]
            for idx, ins in enumerate(blk["instrs"]):
                n_instrs += 1
                site = f"{fname}:{blabel}#{idx}"
                dst, body = _split_assign(ins)
                op = body.split()[0] if body.split() else ""

                # 规则 1：禁止数据相关间接调用/跳转
                if op == "indirectbr":
                    n_indirect += 1
                    reasons.append({
                        "rule": "ZCR-INDIRECT",
                        "site": site,
                        "detail": "存在 indirectbr 间接跳转（目标不可由静态控制流表确定）",
                    })
                elif op == "call":
                    ma = _CALL_ASM_RE.match(body)
                    if ma:
                        asm_name = ma.group(1)
                        if "syscall" in asm_name:
                            # 内部固定故障存根 @__loment_fault 允许 exit(100+k)
                            if is_internal_fault and _SYSCALL_60_RE.search(body):
                                pass
                            elif allow_exit_syscall and _SYSCALL_60_RE.search(body):
                                pass
                            else:
                                n_syscalls += 1
                                reasons.append({
                                    "rule": "ZCR-SYSCALL",
                                    "site": site,
                                    "detail": "存在内联 syscall（外部输入/副作用不受纯控制流决定）",
                                })
                    elif _INDIRECT_CALL_RE.match(body):
                        n_indirect += 1
                        reg = _INDIRECT_CALL_RE.match(body).group(1)
                        reasons.append({
                            "rule": "ZCR-INDIRECT",
                            "site": site,
                            "detail": f"数据相关间接调用 {reg}(...)（目标需由静态 switch 树枚举）",
                        })
                    else:
                        mc = _DIRECT_CALL_RE.match(body)
                        if mc:
                            callee = mc.group(1)
                            if callee in THREAD_SYMBOLS or "pthread" in callee:
                                n_threads += 1
                                reasons.append({
                                    "rule": "ZCR-THREAD",
                                    "site": site,
                                    "detail": f"调用了线程入口 @{callee}（ZCR 仅接受单线程形状）",
                                })
                elif op == "br":
                    if body.startswith("br i1 "):
                        n_branches += 1
                        mb = _BR_OK_BAD_RE.match(body)
                        if mb and "lmsok" in mb.group(1) and "lmsbad" in mb.group(2):
                            ok_to_bad[mb.group(1)] = mb.group(2)
                elif op == "switch":
                    n_switches += 1
                elif op == "select":
                    if dst is not None:
                        select_defs[dst] = site
                    # 指针型 select（cmov 折叠守卫指针）直接拒收
                    if body.startswith("select ") and " ptr " in body:
                        n_select_guards += 1
                        reasons.append({
                            "rule": "ZCR-CMOV-GUARD",
                            "site": site,
                            "detail": "select 产生 ptr（疑似 cmov 折叠访存守卫，控制流观测不到分支结果）",
                        })
                elif op in ("load", "store", "getelementptr", "atomicrmw"):
                    for sreg, ssite in select_defs.items():
                        if re.search(rf"(?<![-\w.$]){re.escape(sreg)}(?![-\w.$])", body):
                            n_select_guards += 1
                            reasons.append({
                                "rule": "ZCR-CMOV-GUARD",
                                "site": site,
                                "detail": f"访存/寻址操作依赖 {ssite} 的 select 值 {sreg}（疑似 cmov 化守卫）",
                            })
                            break

        # 规则 4：checked 站点的坏块必须显式发射 call @__loment_fault
        for ok_lbl, bad_lbl in sorted(ok_to_bad.items()):
            ok_blk = blocks_by_name.get(ok_lbl)
            if ok_blk is None:
                continue
            checked_idx = None
            for idx, ins in enumerate(ok_blk["instrs"]):
                _, body = _split_assign(ins)
                if body.startswith(("load ", "store ", "atomicrmw ")):
                    checked_idx = idx
                    break
            if checked_idx is None:
                continue
            n_checked += 1
            site = f"{fname}:{ok_lbl}#{checked_idx}"
            edge, kind = _bad_edge(blocks_by_name, bad_lbl)
            if edge != "fault" or kind is None:
                reasons.append({
                    "rule": "ZCR-GUARD-EDGE",
                    "site": site,
                    "detail": (f"checked 站点坏块 %{bad_lbl} 出口为 {edge!r}，"
                               "必须显式发射 call void @__loment_fault(i32 K)（请开 lms_pangu_true）"),
                })

    report = {
        "schema": SCHEMA,
        "ok": len(reasons) == 0,
        "program": {"sha256": sha256_hex(raw), "bytes": len(raw)},
        "allow_exit_syscall": bool(allow_exit_syscall),
        "summary": {
            "functions": len(funcs),
            "blocks": n_blocks,
            "instrs": n_instrs,
            "branches": n_branches,
            "switches": n_switches,
            "checked_guards": n_checked,
            "indirect_calls": n_indirect,
            "syscalls": n_syscalls,
            "threads": n_threads,
            "select_guards": n_select_guards,
        },
        "reasons": reasons,
    }
    report["shape_seal"] = sha256_hex(canonical_bytes(report))
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="zcr_shape", description="ZCR S0 静态形状检查器 (docs/388)")
    ap.add_argument("ir", nargs="?", help="输入 LLVM IR (.ll)")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--allow-exit-syscall", action="store_true",
                    help="放行仅用于进程退出的 syscall(60)")
    a = ap.parse_args(argv)
    if not a.ir:
        ap.error("需要提供 IR 文件路径")
    text = Path(a.ir).read_text(encoding="utf-8")
    rep = check_ir(text, allow_exit_syscall=a.allow_exit_syscall)
    if a.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        s = rep["summary"]
        if rep["ok"]:
            print(f"[ZCR-SHAPE] PASS: {s['functions']} fn, {s['instrs']} instrs, "
                  f"{s['branches']} br, {s['checked_guards']} checked guards "
                  f"(seal {rep['shape_seal'][:16]}…)")
        else:
            print(f"[ZCR-SHAPE] REJECT ({len(rep['reasons'])} issue(s)):")
            for r in rep["reasons"]:
                print(f"  - [{r['rule']}] {r['site']}: {r['detail']}")
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
