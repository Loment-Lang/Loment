#!/usr/bin/env python3
"""nrc_verify.py — 零插桩原生收据（ZCR）S1 极简控制流收据编解码与零 import 重建器（`docs/388`）。

硬约束（同 `tools/lvm_receipt.py` / `tools/lvm_seal.py`）：
  * **100% Python 标准库，零 import 仓库内任何模块**（不 import `lomentc` / `lomelf` /
    `lvm` / `lvm_hw` / `lvm_receipt` / `zcr_shape`）。
  * 收据（`.nrc` v1）**不存事件列表、不存任何数据值、不存地址/令牌/体号**；
    它只存：
      - `program {sha256, bytes}`（绑死产物）
      - `tnt`：紧凑条件分支位流（每条条件 `br i1` 仅 1 比特：`1`=taken / `0`=not-taken）
      - `switches`：仅在 `switch` 执行时记分支索引（`0`=default，`1..k`=case）
      - `terminal`：终局标签（`exit` / `fault` / `trap`）
      - `truncated`：硬件 AUX 截断标志（模拟 `PERF_AUX_FLAG_TRUNCATED` —— 一旦为真**必须大声拒收**，
        永不静默降级为采样）
      - `checkpoints`：每 N 条事件一个语义检查点 `{seq, site, head}`
      - `event_count` / `head` / `sum`
  * 验证器仅沿静态 IR 基本块图 + TNT 位流走一遍（**不执行任何算术、不建任何内存状态**），
    即可逐条重建与 `lvm_receipt.py`（`docs/384` §2）**逐字节相同**的指令事件流与哈希链，
    并给出实测的 **证物熵（Witness Bits per Instruction, WBI）**。

用法:
  python tools/nrc_verify.py verify RECEIPT.nrc --ir FILE.ll [--json]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

MAGIC_NRC = b"NRC\x01"
SCHEMA = 1
GENESIS = hashlib.sha256(b"loment/receipt/1").hexdigest()
FAULT_CODES = frozenset({"F01", "F02", "F03", "F04", "F05", "F06"})

_DEFINE_RE = re.compile(r"^define\b[^\n]*?@([-A-Za-z0-9_.$]+)\s*\(")
_LABEL_RE = re.compile(r"^([-A-Za-z0-9_.$]+):\s*$")
_ASSIGN_RE = re.compile(r"^(%[-A-Za-z0-9_.$]+)\s*=\s*(.*)$")
_CALL_ASM_RE = re.compile(r'^call\b[^"]*\basm\b[^"]*"([^"]+)"')
_DIRECT_CALL_RE = re.compile(r"^call\b(?:(?!\basm\b).)*?@([-A-Za-z0-9_.$]+)\s*\((.*)\)\s*$", re.S)
_BR_LABELS_RE = re.compile(r"label\s+%([-A-Za-z0-9_.$]+)")
_SWITCH_RE = re.compile(
    r"^switch\s+i\d+\s+[^,]+,\s*label\s+%([-A-Za-z0-9_.$]+)\s*\[(.*)\]\s*$", re.S
)
_CASE_RE = re.compile(r"i\d+\s+-?\d+\s*,\s*label\s+%([-A-Za-z0-9_.$]+)")
_FAULT_ARG_RE = re.compile(r"i32\s+(\d+)")
_SYSCALL_60_RE = re.compile(r"\(i64\s+60\s*,")

#: 与 lvm_hw / dismemory 相同的模型原生堆原语：调用点记 1 条 call 事件，不进其函数体。
_MODEL_NATIVE_CALLS = frozenset({"__loment_alloc", "__loment_free"})


def canonical(obj: object) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def step(head: str, event: dict) -> str:
    return sha256_hex(head.encode("ascii") + b"\n" + canonical(event))


_STR_OR_COMMENT_RE = re.compile(r'"(?:\\.|[^"\\])*"|(;[^\n]*)')


def _strip_comment(line: str) -> str:
    return _STR_OR_COMMENT_RE.sub(lambda m: "" if m.group(1) else m.group(0), line)


def _parse_cfg(ir_text: str) -> dict[str, dict]:
    """零 import 极简静态 CFG 解析器：只抽函数、基本块与指令文本，不做任何求值。"""
    funcs: dict[str, dict] = {}
    lines = ir_text.splitlines()
    i = 0
    n = len(lines)
    while i < n:
        raw = _strip_comment(lines[i]).strip()
        i += 1
        if not raw:
            continue
        mf = _DEFINE_RE.match(raw)
        if not mf:
            continue
        fname = mf.group(1)
        blocks: dict[str, list[str]] = {}
        order: list[str] = []
        cur_lbl: str | None = None
        while i < n:
            s = _strip_comment(lines[i]).strip()
            i += 1
            if not s:
                continue
            if s == "}":
                break
            ml = _LABEL_RE.match(s)
            if ml:
                cur_lbl = ml.group(1)
                blocks[cur_lbl] = []
                order.append(cur_lbl)
                continue
            if cur_lbl is None:
                cur_lbl = "entry"
                blocks[cur_lbl] = []
                order.append(cur_lbl)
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
            blocks[cur_lbl].append(s)
        funcs[fname] = {"name": fname, "order": order, "blocks": blocks}
    return funcs


def _entry_name(funcs: dict[str, dict]) -> str:
    for cand in ("_start", "main", "command_main"):
        if cand in funcs:
            return cand
    if funcs:
        return next(iter(funcs))
    raise ValueError("IR 中没有可执行的 define 函数")


def _make_event(seq: int, site: str, body: str) -> dict:
    """与 tools/lvm_receipt.py::Journal.event 逐字段同形。"""
    toks = body.split()
    op = toks[0] if toks else "?"
    rec: dict = {"seq": seq, "site": site, "op": op}
    if op in ("load", "store") and len(toks) > 1:
        rec["ty"] = toks[1].rstrip(",")
    return rec


def reconstruct_events(ir_text: str, *, tnt: str, switches: list[int],
                       terminal: dict, step_cap: int = 10_000_000,
                       entry: str | None = None) -> tuple[list[dict], str, dict]:
    """仅用静态 IR CFG + TNT 分支位流 + 终局标签，零求值重建完整指令事件流。

    返回 `(events, head, stats)`。若位流耗尽、多余、目标非法或越步数上限，抛 ValueError。
    """
    if not isinstance(tnt, str) or any(ch not in "01" for ch in tnt):
        raise ValueError("tnt 必须只含 '0'/'1' 比特字符")
    if not isinstance(switches, list) or any(
            not isinstance(x, int) or isinstance(x, bool) or x < 0 for x in switches):
        raise ValueError("switches 必须是非负整数数组")
    if not isinstance(terminal, dict):
        raise ValueError("terminal 必须是对象")

    term_kind = terminal.get("kind")
    term_site = terminal.get("site")
    term_code = terminal.get("code")
    if term_kind == "fault":
        if term_code not in FAULT_CODES or not isinstance(term_site, str):
            raise ValueError(f"非法的 fault terminal: {terminal!r}")
    elif term_kind == "trap":
        if not isinstance(term_site, str):
            raise ValueError(f"非法的 trap terminal: {terminal!r}")
    elif term_kind == "exit":
        if not isinstance(term_code, int) or isinstance(term_code, bool):
            raise ValueError(f"非法的 exit terminal: {terminal!r}")
    else:
        raise ValueError(f"未知的 terminal.kind: {term_kind!r}")

    funcs = _parse_cfg(ir_text)
    ename = entry or _entry_name(funcs)
    if ename not in funcs:
        raise ValueError(f"入口函数 {ename!r} 不存在")

    events: list[dict] = []
    head = GENESIS
    tnt_i = 0
    sw_i = 0

    def emit(ev: dict) -> None:
        nonlocal head
        head = step(head, ev)
        events.append(ev)

    # 显式静态调用栈: [(fn_name, blk_label, next_idx)]
    stack: list[tuple[str, str, int]] = [(ename, funcs[ename]["order"][0], 0)]
    steps = 0
    fault_arg_stack: list[int | None] = [None]
    terminated = False

    while stack and not terminated:
        fn_name, blk_lbl, idx = stack.pop()
        fn = funcs[fn_name]
        instrs = fn["blocks"].get(blk_lbl)
        if instrs is None:
            raise ValueError(f"{fn_name}: 基本块 {blk_lbl!r} 不存在")
        if idx >= len(instrs):
            fault_arg_stack.pop()
            continue

        ins = instrs[idx]
        steps += 1
        if steps > step_cap:
            raise ValueError(f"重建越过 step_cap={step_cap}")

        _, body = _split_assign(ins)
        site = f"{fn_name}:{blk_lbl}#{idx}"
        emit(_make_event(len(events) + 1, site, body))

        # 若动态故障恰好发生在本条指令上（如 F01/F02/F03/F04/F05/F06）
        if term_kind == "fault" and site == term_site and tnt_i == len(tnt) and sw_i == len(switches):
            emit({"seq": len(events) + 1, "site": site, "fault": term_code})
            terminated = True
            break

        toks = body.split()
        op = toks[0] if toks else ""

        if op == "call":
            ma = _CALL_ASM_RE.match(body)
            if ma:
                if "syscall" in ma.group(1) and _SYSCALL_60_RE.search(body):
                    # exit(60) 终局（如 @__loment_fault 或 _start 的退出）
                    if term_kind != "exit":
                        raise ValueError(f"控制流走到 exit syscall ({site})，但 terminal={term_kind!r}")
                    expected_k = fault_arg_stack[-1]
                    if expected_k is not None and term_code != 100 + expected_k:
                        raise ValueError(
                            f"@__loment_fault({expected_k}) 应退出 {100 + expected_k}，收据报 {term_code}")
                    emit({"seq": len(events) + 1, "exit": term_code})
                    terminated = True
                    break
                raise ValueError(f"ZCR 重建遇到不支持的内联汇编/系统调用: {site}: {body!r}")

            mc = _DIRECT_CALL_RE.match(body)
            if not mc:
                raise ValueError(f"ZCR 重建遇到间接或不可解析的 call: {site}: {body!r}")
            callee, raw_args = mc.group(1), mc.group(2).strip()
            if callee == "llvm.trap":
                if term_kind != "trap" or term_site != site:
                    raise ValueError(f"控制流走到 llvm.trap ({site})，与 terminal={terminal!r} 不符")
                emit({"seq": len(events) + 1, "site": site, "trap": True})
                terminated = True
                break
            if callee in _MODEL_NATIVE_CALLS:
                stack.append((fn_name, blk_lbl, idx + 1))
                continue
            cfn = funcs.get(callee)
            if cfn is None:
                raise ValueError(f"ZCR 重建遇到未定义函数 @{callee} ({site})")
            # 压回返回点，再进入被调函数
            stack.append((fn_name, blk_lbl, idx + 1))
            stack.append((callee, cfn["order"][0], 0))
            if callee == "__loment_fault":
                mf = _FAULT_ARG_RE.search(raw_args)
                fault_arg_stack.append(int(mf.group(1)) if mf else None)
            else:
                fault_arg_stack.append(None)
            continue

        if op == "br":
            labels = _BR_LABELS_RE.findall(body)
            if not labels:
                raise ValueError(f"不可解析的 br: {site}: {body!r}")
            if len(labels) == 1 and "," not in body:
                stack.append((fn_name, labels[0], 0))
                continue
            if tnt_i >= len(tnt):
                raise ValueError(f"TNT 位流在 {site} 提前耗尽（已有 {len(tnt)} 位）")
            bit = tnt[tnt_i]
            tnt_i += 1
            target = labels[0] if bit == "1" else labels[-1]
            stack.append((fn_name, target, 0))
            continue

        if op == "switch":
            ms = _SWITCH_RE.match(body)
            if not ms:
                raise ValueError(f"不可解析的 switch: {site}: {body!r}")
            default_lbl, cases_s = ms.groups()
            case_lbls = _CASE_RE.findall(cases_s)
            if sw_i >= len(switches):
                raise ValueError(f"switch 分支流在 {site} 提前耗尽")
            choice = switches[sw_i]
            sw_i += 1
            if choice == 0:
                target = default_lbl
            elif 1 <= choice <= len(case_lbls):
                target = case_lbls[choice - 1]
            else:
                raise ValueError(f"switch 索引 {choice} 越界（共 {len(case_lbls)} 个 case）")
            stack.append((fn_name, target, 0))
            continue

        if op == "ret":
            fault_arg_stack.pop()
            if not stack:
                if term_kind != "exit":
                    raise ValueError(f"入口函数正常返回 ({site})，但 terminal={term_kind!r}")
                emit({"seq": len(events) + 1, "exit": term_code})
                terminated = True
                break
            continue

        if op == "unreachable":
            raise ValueError(f"控制流走到 unreachable: {site}")

        # 顺序指令：继续本块下一条
        stack.append((fn_name, blk_lbl, idx + 1))

    if not terminated:
        raise ValueError("控制流未到达声明的终局事件")
    if tnt_i != len(tnt):
        raise ValueError(f"TNT 位流残留 {len(tnt) - tnt_i} 位未消费（共 {len(tnt)} 位）")
    if sw_i != len(switches):
        raise ValueError(f"switch 分支流残留 {len(switches) - sw_i} 条未消费")

    # 计算证物熵指标：仅计控制流位（TNT 比特 + switch 索引对数比特 + 终局标签固定比特）
    instr_events = max(1, len(events) - 1)
    sw_bits = sum(max(1, c.bit_length()) for c in switches)
    witness_bits = len(tnt) + sw_bits
    stats = {
        "instruction_events": instr_events,
        "total_events": len(events),
        "tnt_bits": len(tnt),
        "switch_entries": len(switches),
        "witness_bits": witness_bits,
        "witness_bits_per_instruction": round(witness_bits / instr_events, 6),
    }
    return events, head, stats


def _split_assign(ins: str) -> tuple[str | None, str]:
    m = _ASSIGN_RE.match(ins)
    if m:
        return m.group(1), m.group(2).strip()
    return None, ins


def build_nrc(ir_text: str, *, tnt: str, switches: list[int], terminal: dict,
              step_cap: int = 10_000_000, checkpoint_every: int = 64,
              shape_seal: str | None = None, truncated: bool = False,
              source: str = "zcr_tnt_v1", entry: str | None = None) -> dict:
    """由控制流位流构造一份 `.nrc` v1 封印收据（仅存位流 + 检查点 + 封印，不存事件列表）。"""
    if checkpoint_every < 1:
        raise ValueError("checkpoint_every 必须 >= 1")
    events, head, stats = reconstruct_events(
        ir_text, tnt=tnt, switches=switches, terminal=terminal,
        step_cap=step_cap, entry=entry,
    )
    checkpoints: list[dict] = []
    cur = GENESIS
    for ev in events:
        cur = step(cur, ev)
        if ev["seq"] % checkpoint_every == 0 or ev["seq"] == len(events):
            checkpoints.append({
                "seq": ev["seq"],
                "site": ev.get("site", "<terminal>"),
                "head": cur,
            })
    raw = ir_text.encode("utf-8")
    doc: dict = {
        "schema": SCHEMA,
        "source": source,
        "program": {"sha256": sha256_hex(raw), "bytes": len(raw)},
        "entry": entry or _entry_name(_parse_cfg(ir_text)),
        "step_cap": int(step_cap),
        "truncated": bool(truncated),
        "tnt": tnt,
        "switches": list(switches),
        "terminal": dict(terminal),
        "checkpoint_every": int(checkpoint_every),
        "checkpoints": checkpoints,
        "event_count": len(events),
        "head": head,
        "metrics": stats,
    }
    if shape_seal is not None:
        doc["shape_seal"] = shape_seal
    doc["sum"] = sha256_hex(canonical(doc))
    return doc


def encode_nrc(doc: dict) -> bytes:
    return MAGIC_NRC + canonical(doc) + b"\n"


def decode_nrc(blob: bytes) -> dict:
    if not blob.startswith(MAGIC_NRC):
        raise ValueError("魔数不是 NRC\\x01")
    return json.loads(blob[len(MAGIC_NRC):].decode("utf-8"))


def verify_nrc(doc: dict, ir_text: str, *, shape_seal: str | None = None) -> dict:
    """零 import 验证一份 `.nrc` 收据并按需重建完整指令事件流。

    返回 `{ok, reasons, checked, events, head, metrics}`。
    任何 AUX 截断 (`truncated=True`)、封印篡改、产物替换、位流篡改、检查点漂移一律大声拒绝。
    """
    reasons: list[str] = []
    checked: list[str] = []

    if not isinstance(doc, dict):
        return {"ok": False, "reasons": ["收据不是 JSON 对象"], "checked": [],
                "events": [], "head": None, "metrics": None}

    if doc.get("schema") != SCHEMA:
        reasons.append(f"不支持的 NRC schema: {doc.get('schema')!r}")
    else:
        checked.append("schema")

    # S1 D_overflow_is_loud：AUX 截断绝不允许静默降级成采样！
    if doc.get("truncated") is not False:
        reasons.append("AUX 缓冲截断（truncated=true / PERF_AUX_FLAG_TRUNCATED）："
                       "丢失的控制流包不可重建，拒绝降级为采样")
    else:
        checked.append("no_truncation")

    # 外封印校验
    got_sum = doc.get("sum")
    body = {k: v for k, v in doc.items() if k != "sum"}
    want_sum = sha256_hex(canonical(body))
    if got_sum != want_sum:
        reasons.append(f"sum 封印不匹配: 声明 {str(got_sum)[:16]}…，重算 {want_sum[:16]}…")
    else:
        checked.append("seal")

    # 产物绑定校验
    raw = ir_text.encode("utf-8")
    prog = doc.get("program") or {}
    if prog.get("sha256") != sha256_hex(raw) or prog.get("bytes") != len(raw):
        reasons.append("program.sha256 / bytes 与目标产物不匹配（换了二进制/IR）")
    else:
        checked.append("program")

    if shape_seal is not None:
        if doc.get("shape_seal") != shape_seal:
            reasons.append("shape_seal 与 S0 静态形状封印不匹配")
        else:
            checked.append("shape_seal")

    if reasons:
        return {"ok": False, "reasons": reasons, "checked": checked,
                "events": [], "head": None, "metrics": None}

    # 重建事件流并逐检查点核对哈希链
    try:
        events, head, stats = reconstruct_events(
            ir_text,
            tnt=doc.get("tnt", ""),
            switches=doc.get("switches", []),
            terminal=doc.get("terminal", {}),
            step_cap=int(doc.get("step_cap", 10_000_000)),
            entry=doc.get("entry"),
        )
    except ValueError as e:
        reasons.append(f"控制流重建失败: {e}")
        return {"ok": False, "reasons": reasons, "checked": checked,
                "events": [], "head": None, "metrics": None}

    checked.append("reconstruct")

    if doc.get("event_count") != len(events):
        reasons.append(f"event_count 不匹配: 声明 {doc.get('event_count')}，重建 {len(events)}")
    else:
        checked.append("event_count")

    if doc.get("head") != head:
        reasons.append(f"链头不匹配: 声明 {str(doc.get('head'))[:16]}…，重建 {head[:16]}…")
    else:
        checked.append("chain_head")

    # 核对每个检查点
    cp_every = doc.get("checkpoint_every")
    cps = doc.get("checkpoints")
    if not isinstance(cp_every, int) or cp_every < 1 or not isinstance(cps, list):
        reasons.append("checkpoints 结构非法")
    else:
        want_cps: list[dict] = []
        cur = GENESIS
        for ev in events:
            cur = step(cur, ev)
            if ev["seq"] % cp_every == 0 or ev["seq"] == len(events):
                want_cps.append({
                    "seq": ev["seq"],
                    "site": ev.get("site", "<terminal>"),
                    "head": cur,
                })
        if cps != want_cps:
            reasons.append("检查点哈希链与重建事件流不一致")
        else:
            checked.append("checkpoints")

    return {
        "ok": len(reasons) == 0,
        "reasons": reasons,
        "checked": checked,
        "events": events,
        "head": head,
        "metrics": stats,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="nrc_verify", description="ZCR S1 零 import 控制流收据验证器")
    sub = ap.add_subparsers(dest="cmd", required=True)
    pv = sub.add_parser("verify", help="验证 .nrc 并重建事件流")
    pv.add_argument("nrc", help=".nrc 收据文件")
    pv.add_argument("--ir", required=True, help="目标 IR 文件")
    pv.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "verify":
        doc = decode_nrc(Path(a.nrc).read_bytes())
        ir_text = Path(a.ir).read_text(encoding="utf-8")
        res = verify_nrc(doc, ir_text)
        if a.json:
            out = {k: v for k, v in res.items() if k != "events"}
            print(json.dumps(out, ensure_ascii=False, indent=2, sort_keys=True))
        elif res["ok"]:
            m = res["metrics"]
            print(f"[NRC] OK: {m['total_events']} events reconstructed from {m['tnt_bits']} TNT bits "
                  f"(WBI={m['witness_bits_per_instruction']:.4f} bits/instr)")
        else:
            print("[NRC] REFUSED:")
            for r in res["reasons"]:
                print(f"  - {r}")
        return 0 if res["ok"] else 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
