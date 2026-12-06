#!/usr/bin/env python3
"""lms_sites.py — LMS 站点普查（`docs/363` / `docs/370` V4）。

把一份 IR 里的访存站点逐条点名。站点 ID 与 LVM 的 fault 报站点**同一套坐标**：

    (函数名, 块标签, 块内指令序号)   →   `fn:blk#idx`

等级三种：

* `proven`：证明落在站点上（`rule`）。今天落三条：
  * **R1**：常量下标 + 常量长度，字节偏移 + 宽度 ≤ 对象大小；
  * **R2**：规范循环 —— 真后继块里有 `icmp ult 槽, N`、GEP 用同一个槽、
    块末尾 `+1` 写回同一个槽并跳回条件块，且数组长度 == N；
  * **R3**：支配分支 —— GEP 在条件块的**唯一**真后继里，条件 `icmp ult 槽, N`、
    GEP 用同一个槽，且数组长度 == N；
* `checked`：同函数里有 g1 形状的检查（`br i1 …, label %*lmsok, label %*lmsbad`），
  且这条访存在 `*lmsok` 块里。**坏块做了什么要读出来**（`edge`）：
  * `fault`：`call @__loment_fault(i32 K)`（盘古档；`fault` 记 `F0K`）；
  * `abort`：`call @__loment_abort()`（SIGILL）；
  * `skip`：跳回 join —— 拒绝器让这一条访存不发生；
* `unsafe`：其余。

⚠ schema 2 起 `checked` 不再假定 `F01`：同一份 g1 形状在默认档是 `skip`、
关掉拒绝器才是 `abort`。

schema 3 起 `proven` 多一条 **R4**（`docs/380`）：界那一半沿用 R1 的形状
（常量 GEP 偏移 + 经槽位链可解的常量尺寸），活那一半从 IR **读**出来 ——
`__loment_alloc` 的紧前一条是 `@__loment_maybe_collect`（自动档钩子），
且这个块在用户函数里被 `__loment_free` 释放（alpha 档下用户 `free` 被 E464 拒，
所以那就是编译器插的 L1 free）。站点在 free **之前**才标 R4，并带
`gc {tier, free, alloc_at}`；表尾的 `gc_sites {l1}` 是数到的 L1 分配点个数，
与 Potato 的 `gc_ladder.l1` 交叉（公证人判，见 `docs/380` §4）。

用法: python tools/lms_sites.py IN.ll [--out PATH]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lomelf  # noqa: E402

SCHEMA = 3
INTERNAL = "__loment_"
_BR_OK_BAD = re.compile(r"br i1 .*label %([-\w.$]+), label %([-\w.$]+)")
_BR_COND = re.compile(r"br i1 (%[-\w.$]+), label %([-\w.$]+), label %([-\w.$]+)")
_BR_ONE = re.compile(r"br label %([-\w.$]+)")
_ICMP_ULT = re.compile(r"icmp ult i32 (%[-\w.$]+), (\d+)$")
_ALLOC_CALL = re.compile(r"call ptr @__loment_alloc\(i32 (.+)\)")
_FREE_CALL = re.compile(r"call void @__loment_free\(ptr (%[-\w.$]+)\)")
#: 自动档的"分配前回收"钩子（`docs/210` §2.4）—— 有它才是 gc_auto/gc_auto_alpha 的产物。
_MAYBE_COLLECT = "@__loment_maybe_collect"
#: 块纪元的 IR 证据（`docs/210` §2.3）：循环体首把 bump 前沿存进一个 SSA 值，
#: 体尾把同一个值写回 `@__loment_off`。**这一对就是"把前沿退回体首"** ——
#: 不用读懂循环结构，只认这两个形状；`lomentc._l2_ok` 判的是"能不能回退"，
#: 这里读的是"编译器回退了没有"，同一条决定的两个读数（`docs/385` §3）。
_FRONTIER = "@__loment_off"


def canonical_bytes(obj: object) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _checked_blocks(fn) -> dict[str, str]:
    """`lmsok 块 -> lmsbad 块`。坏块才是"越界时发生什么"的答案。"""
    out: dict[str, str] = {}
    for blk in fn.blocks:
        for ins in blk.instrs:
            m = _BR_OK_BAD.search(ins.text)
            if m and "lmsok" in m.group(1) and "lmsbad" in m.group(2):
                out[m.group(1)] = m.group(2)
    return out


def _checked_sites(fn) -> dict[tuple[str, int], str]:
    ok = _checked_blocks(fn)
    out: dict[tuple[str, int], str] = {}
    for blk in fn.blocks:
        if blk.label not in ok:
            continue
        for idx, ins in enumerate(blk.instrs):
            if ins.text.startswith(("load ", "store ", "atomicrmw ")):
                out[(blk.label, idx)] = ok[blk.label]
                break
    return out


def _edge_of(fn, bad: str) -> tuple[str, str | None]:
    """坏块实际的出口：`fault(kind)` / `abort` / 跳回 join（`skip`）。

    ⚠ 这是**读出来的**，不是按档位猜的：同一份 g1 形状，盘古档发 fault、
    默认档走拒绝器的 join、只关拒绝器时是 `__loment_abort`（132）。
    """
    for blk in fn.blocks:
        if blk.label != bad:
            continue
        for ins in blk.instrs:
            m = re.search(r"call void @__loment_fault\(i32 (\d+)\)", ins.text)
            if m:
                k = int(m.group(1))
                return "fault", (f"F0{k}" if 1 <= k <= 9 else None)
            if "@__loment_abort" in ins.text:
                return "abort", None
        return "skip", None
    return "missing", None


def _const_int(s: str) -> int | None:
    s = s.strip()
    if s.startswith("-"):
        return -int(s[1:]) if s[1:].isdigit() else None
    return int(s) if s.isdigit() else None


def _ptr_name(op: str) -> str | None:
    s = op.strip()
    if s.startswith("ptr "):
        s = s[4:].strip()
    return s if s.startswith("%") else None


def _gep_parts(text: str) -> tuple[str, str | None, list[object]] | None:
    body = text[len("getelementptr"):].strip()
    if body.startswith("inbounds"):
        body = body[len("inbounds"):].strip()
    ty, i = lomelf.parse_type(body)
    ops = lomelf.split_top(body[i:].lstrip(", ").strip())
    if not ops:
        return None
    base = _ptr_name(ops[0])
    vals: list[object] = []
    for op in ops[1:]:
        _t, j = lomelf.parse_type(op)
        s = op[j:].strip()
        v = _const_int(s)
        vals.append(v if v is not None else s)
    return ty, base, vals


def _gep_info(text: str, offsets: dict[str, tuple[str, int]],
               heap: dict[str, str] | None = None) -> tuple[str, int] | None:
    parts = _gep_parts(text)
    if parts is None:
        return None
    ty, base, vals = parts
    if base is None or not vals:
        return None
    if base not in offsets and heap is not None:
        base = heap.get(base, base)
    if base not in offsets:
        return None
    if any(not isinstance(v, int) for v in vals):
        return None
    root, boff = offsets[base]
    idxs = [int(v) for v in vals]
    if ty.startswith("["):
        n, elem = lomelf.array_parts(ty)
        esz = lomelf.size_of(elem)
        if len(idxs) >= 2:
            return root, boff + idxs[0] * n * esz + idxs[1] * esz
        return root, boff + idxs[0] * esz
    if ty.startswith("%"):
        if len(idxs) >= 2:
            off, _fty = lomelf.field_offset(ty, idxs[1])
            return root, boff + off
        return None
    return root, boff + idxs[0] * lomelf.size_of(ty)


def _access_ptr(text: str, op: str) -> str | None:
    if op == "load":
        rest = text[len("load "):].lstrip()
        _t, j = lomelf.parse_type(rest)
        return rest[j:].lstrip(", ").strip()
    if op == "store":
        rest = text[len("store "):].lstrip()
        _t, j = lomelf.parse_type(rest)
        for part in reversed(lomelf.split_top(rest[j:].lstrip(", ").strip())):
            if part.strip().startswith("ptr "):
                return part.strip()
    return None


def _facts(fn):
    """`loads`、`cmp`、`brs`、`preds` —— 一次扫，后面按块查。"""
    loads: dict[str, str] = {}
    cmp: dict[str, tuple[str, int]] = {}
    brs: dict[str, tuple[str, str, str]] = {}
    preds: dict[str, list[str]] = {b.label: [] for b in fn.blocks}
    for blk in fn.blocks:
        for ins in blk.instrs:
            t = ins.text
            if t.startswith("load ") and ins.dest:
                p = _access_ptr(t, "load")
                name = _ptr_name(p) if p else None
                if name is not None:
                    loads[ins.dest] = name
            if ins.dest:
                m = _ICMP_ULT.match(t)
                if m:
                    cmp[ins.dest] = (m.group(1), int(m.group(2)))
            m = _BR_COND.match(t)
            if m:
                brs[blk.label] = (m.group(1), m.group(2), m.group(3))
                preds[m.group(2)].append(blk.label)
                preds[m.group(3)].append(blk.label)
                continue
            m = _BR_ONE.match(t)
            if m:
                preds[m.group(1)].append(blk.label)
    return loads, cmp, brs, preds


def _origin(v: object, loads: dict[str, str]) -> tuple[str, str]:
    s = str(v)
    if s in loads:
        return "slot", loads[s]
    return "ssa", s


def _store_before(blk, slot: str, upto: int) -> bool:
    for ins in blk.instrs[:upto]:
        if ins.text.startswith("store ") and f"ptr {slot}" in ins.text:
            return True
    return False


def _has_incr(blk, slot: str, loads: dict[str, str]) -> bool:
    for ins in blk.instrs:
        if ins.text.startswith("add i32 ") and ins.text.endswith(", 1"):
            lhs = lomelf.split_top(ins.text[len("add i32 "):])[0].strip()
            if loads.get(lhs) == slot:
                return True
    return False


def _dyn_gep_rule(blk, idx: int, ty: str, base: str | None, vals: list[object],
                  loads, cmp, brs, preds) -> str | None:
    """R2 / R3：GEP 的动态下标有支配它的 `icmp ult`。"""
    if not ty.startswith("[") or base is None:
        return None
    dyn = [v for v in vals if not isinstance(v, int)]
    if len(dyn) != 1:
        return None
    n, _elem = lomelf.array_parts(ty)
    mypred = preds.get(blk.label, [])
    if len(mypred) != 1:
        return None
    p = mypred[0]
    br = brs.get(p)
    if br is None or br[1] != blk.label:
        return None
    cname = br[0]
    if cname not in cmp:
        return None
    lhs, k = cmp[cname]
    if k != n:
        return None
    if _origin(dyn[0], loads) != _origin(lhs, loads):
        return None
    kind, name = _origin(dyn[0], loads)
    if kind == "slot" and _store_before(blk, name, idx):
        return None
    # R2：块末尾跳回条件块，且同一个槽 +1 写回。
    term = blk.instrs[-1].text if blk.instrs else ""
    if term == f"br label %{p}" and kind == "slot" and _has_incr(blk, name, loads):
        return "R2"
    return "R3"


def _heap_facts(fn, loads: dict[str, str]):
    """堆侧的事实（`docs/380` / `docs/385` / `docs/386` §3.4）：一次 `__loment_alloc`
    记一个分配点，槽位链（`store ptr` / `load ptr`）把站点与 `__loment_free` 都绑回它。

    返回 `(allocs, freed, const_slot, ptr_root, free_sites)`：

    * `allocs[dest] = {"size", "at": (块, 序号), "ord": (块序, 序号), "hook",
      "tier": None|"L2", "rollback": (块序, 序号)}` —— `tier == "L2"` 表示这一处
      分配落在**块纪元**里（体首存前沿、体尾写回的那一对之间）
    * `freed[dest] = (块序, 块, 序号)` —— 仅当该分配在用户函数内有**唯一**
      `__loment_free` 释放点时登记（多释放点不冒充单点 L1）
    * `free_sites[dest] = [(块序, 块, 序号), ...]` —— 全部释放点列表，供 `block_ladder`
      识别 `"multi"`（`docs/386` §3.4）
    * `const_slot[slot] = 常量` —— 尺寸经槽位链解常数用
    * `ptr_root[name] = 分配点` —— 站点/GEP 的基名（槽加载结果或槽名）到分配点
    """
    allocs: dict[str, dict] = {}
    slot_of: dict[str, str | None] = {}
    const_slot: dict[str, int] = {}
    free_sites: dict[str, list[tuple[int, str, int]]] = {}
    saves: dict[str, tuple[int, int]] = {}
    epochs: list[tuple[tuple[int, int], tuple[int, int]]] = []
    for blk_ord, blk in enumerate(fn.blocks):
        for idx, ins in enumerate(blk.instrs):
            t = ins.text
            # 前沿回退的一对（`docs/210` §2.3）：必须先于通用 `store` 分支认，
            # 否则 `store i32 %t12, ptr @__loment_off` 会被当成普通写 int 槽。
            if ins.dest and t.endswith(f"load i32, ptr {_FRONTIER}"):
                saves[ins.dest] = (blk_ord, idx)
                continue
            if (t.startswith("store i32 ") and t.endswith(f", ptr {_FRONTIER}")):
                val = t[len("store i32 "):-len(f", ptr {_FRONTIER}")].strip()
                start = saves.pop(val, None)
                if start is not None:
                    epochs.append((start, (blk_ord, idx)))
                continue
            if t.startswith("store ") and not ins.dest:
                ty, j = lomelf.parse_type(t[len("store "):])
                parts = lomelf.split_top(t[len("store ") + j:].lstrip(", ").strip())
                if len(parts) != 2:
                    continue
                val, where = parts[0].strip(), parts[1].strip()
                pname = _ptr_name(where)
                if pname is None:
                    continue
                if ty == "ptr":
                    vname = _ptr_name(val)
                    if vname is not None and vname in loads:
                        src_slot = loads[vname]
                        vname = slot_of.get(src_slot, vname)
                    slot_of[pname] = vname
                else:
                    v = _const_int(val)
                    if v is not None:
                        const_slot[pname] = v
                continue
            m = _ALLOC_CALL.search(t)
            if m and ins.dest:
                hook = idx > 0 and _MAYBE_COLLECT in blk.instrs[idx - 1].text
                allocs[ins.dest] = {"size": m.group(1),
                                    "at": (blk.label, idx),
                                    "ord": (blk_ord, idx),
                                    "hook": hook, "tier": None, "rollback": None}
                continue
            m = _FREE_CALL.search(t)
            if m:
                arg = m.group(1)
                d = arg if arg in allocs else None
                if d is None:
                    slot = loads.get(arg)
                    if slot is not None:
                        cand = slot_of.get(slot)
                        if cand is not None and cand in allocs:
                            d = cand
                if d is not None:
                    free_sites.setdefault(d, []).append((blk_ord, blk.label, idx))
    # 落在某一对"存前沿 / 写回前沿"之间的分配 ⇒ 块纪元（`docs/210` §2.3）。
    # 嵌套纪元的区间天然包含内层，取**最先**命中的那一对就够（层只有一个）。
    for info in allocs.values():
        for start, end in epochs:
            if start < info["ord"] < end:
                info["tier"] = "L2"
                info["rollback"] = end
                break
    freed: dict[str, tuple[int, str, int]] = {}
    for d, flist in free_sites.items():
        if len(flist) == 1:
            freed[d] = flist[0]
    ptr_root: dict[str, str] = {}
    for dest, name in loads.items():
        d = slot_of.get(name)
        if d is not None:
            ptr_root[dest] = d
            ptr_root[name] = d
    return allocs, freed, const_slot, ptr_root, free_sites


def _size_of(expr: str | None, loads: dict[str, str],
             const_slot: dict[str, int]) -> int | None:
    """分配尺寸经**一级**槽位链解成常量；解不出就是 None（不猜）。"""
    if expr is None:
        return None
    s = expr.strip()
    if s.startswith("%"):
        slot = loads.get(s)
        if slot is None or slot not in const_slot:
            return None
        return const_slot[slot]
    return _const_int(s)


def _build_block_ladder_for_fn(fn_name: str, allocs: dict[str, dict],
                               free_sites: dict[str, list[tuple[int, str, int]]]) -> list[dict]:
    """`docs/386` §3.4：把分配点展开成逐块一行的 `{alloc_site, rung, free_site}`。

    多 free 点统一记 `"multi"`（不假装能收成一个值）；块纪元 L2 记 `free_site: None`；
    未在函数内释放的非纪元堆块记 `rung: "L3", free_site: None`。
    """
    rows: list[dict] = []
    ordered = sorted(allocs.items(), key=lambda kv: kv[1]["ord"])
    for d, info in ordered:
        alloc_site = f"{fn_name}:{info['at'][0]}#{info['at'][1]}"
        flist = free_sites.get(d) or []
        if info["tier"] == "L2":
            rung, fsite = "L2", None
        elif len(flist) == 1:
            rung, fsite = "L1", f"{fn_name}:{flist[0][1]}#{flist[0][2]}"
        elif len(flist) > 1:
            rung, fsite = "L1", "multi"
        else:
            rung, fsite = "L3", None
        rows.append({"alloc_site": alloc_site, "rung": rung, "free_site": fsite})
    return rows


def extract_block_ladder(ir_text: str) -> list[dict]:
    """仅从 IR 单源算出 `docs/386` §3.4 的 `block_ladder`（不读源码、不跑程序）。"""
    _globals, funcs, _externs = lomelf.parse_ll(ir_text)
    rows: list[dict] = []
    for fn in funcs:
        if fn.name.startswith(INTERNAL):
            continue
        loads, _cmp, _brs, _preds = _facts(fn)
        allocs, _freed, _cs, _pr, free_sites = _heap_facts(fn, loads)
        rows.extend(_build_block_ladder_for_fn(fn.name, allocs, free_sites))
    return rows


def census(ir_text: str, *, include_block_ladder: bool = False) -> dict:
    _globals, funcs, _externs = lomelf.parse_ll(ir_text)
    gc_alpha = _MAYBE_COLLECT in ir_text
    sites: list[dict] = []
    block_ladder: list[dict] = []
    l1_allocs = 0
    l2_allocs = 0
    for fn in funcs:
        if fn.name.startswith(INTERNAL):
            continue
        checked_map = _checked_sites(fn)
        loads, cmp, brs, preds = _facts(fn)
        allocs, freed, const_slot, ptr_root, free_sites = _heap_facts(fn, loads)
        if include_block_ladder:
            block_ladder.extend(_build_block_ladder_for_fn(fn.name, allocs, free_sites))
        sizes: dict[str, int] = {}
        offsets: dict[str, tuple[str, int]] = {}
        gep_rule: dict[str, str] = {}
        for d, info in allocs.items():
            offsets[d] = (d, 0)
            sz = _size_of(info["size"], loads, const_slot)
            if sz is not None:
                sizes[d] = sz
        l1_allocs += sum(1 for d, info in allocs.items()
                         if info["tier"] != "L2" and d in freed and info["hook"])
        l2_allocs += sum(1 for info in allocs.values() if info["tier"] == "L2")
        for blk_ord, blk in enumerate(fn.blocks):
            for idx, ins in enumerate(blk.instrs):
                text = ins.text
                if text.startswith("alloca ") and ins.dest:
                    ty, _ = lomelf.parse_type(text[len("alloca "):])
                    sizes[ins.dest] = lomelf.size_of(ty)
                    offsets[ins.dest] = (ins.dest, 0)
                    continue
                if text.startswith("getelementptr") and ins.dest:
                    info = _gep_info(text, offsets, ptr_root)
                    if info is not None:
                        offsets[ins.dest] = info
                    else:
                        parts = _gep_parts(text)
                        if parts is not None:
                            ty, base, vals = parts
                            rule = _dyn_gep_rule(blk, idx, ty, base, vals,
                                                 loads, cmp, brs, preds)
                            if rule is not None:
                                gep_rule[ins.dest] = rule
                    continue
                op = ty = None
                if text.startswith("load "):
                    op = "load"
                    ty, _ = lomelf.parse_type(text[len("load "):])
                elif text.startswith("store "):
                    op = "store"
                    ty, _ = lomelf.parse_type(text[len("store "):])
                elif text.startswith("atomicrmw "):
                    op = "atomicrmw"
                if op is None:
                    continue
                proven_rule = None
                ptr_text = _access_ptr(text, op)
                if ptr_text is not None:
                    pname = _ptr_name(ptr_text)
                    if pname in gep_rule:
                        proven_rule = gep_rule[pname]
                if proven_rule is None and ptr_text is not None and ty is not None:
                    pname = _ptr_name(ptr_text)
                    if pname is not None:
                        rname = pname if pname in offsets else ptr_root.get(pname)
                        if rname is not None and rname in offsets:
                            root, off = offsets[rname]
                            width = lomelf.size_of(ty)
                            if root in sizes and off + width <= sizes[root]:
                                proven_rule = "R1"
                # 堆根：界证只是半张证明 —— 活那半由 R4 补上（`docs/380` / `docs/385`）。
                # 分到堆上的站点，两档各有各的账：
                #   * L2（块纪元，`docs/210` §2.3）—— 分配在"存前沿 / 写回前沿"之间，
                #     访问也必须落在同一对之间；出体就没人还它，不标 R4。
                #   * L1（定活）—— 有钩子、被 `__loment_free` 释放、访问在 free 之前。
                gc_blk = None
                if proven_rule is not None and ptr_text is not None:
                    pname = _ptr_name(ptr_text)
                    if pname is not None:
                        rname = pname if pname in offsets else ptr_root.get(pname)
                        if rname in offsets:
                            root = offsets[rname][0]
                            if root in allocs:
                                proven_rule = None
                                info = allocs[root]
                                here = (blk_ord, idx)
                                if (info["tier"] == "L2"
                                        and info["ord"] < here < info["rollback"]):
                                    proven_rule = "R4"
                                    gc_blk = {
                                        "tier": "L2",
                                        "free": False,
                                        "alloc_at": {"fn": fn.name,
                                                     "blk": info["at"][0],
                                                     "idx": info["at"][1]},
                                    }
                                else:
                                    fr = freed.get(root)
                                    if (fr is not None and info["hook"]
                                            and (blk_ord < fr[0]
                                                 or (blk_ord == fr[0] and idx < fr[2]))):
                                        proven_rule = "R4"
                                        gc_blk = {
                                            "tier": "L1",
                                            "free": False,
                                            "alloc_at": {"fn": fn.name,
                                                         "blk": info["at"][0],
                                                         "idx": info["at"][1]},
                                        }
                bad = checked_map.get((blk.label, idx))
                edge = kind = None
                if bad is not None:
                    edge, kind = _edge_of(fn, bad)
                site = {
                    "fn": fn.name, "blk": blk.label, "idx": idx,
                    "op": op, "ty": ty,
                    "grade": ("proven" if proven_rule
                              else "checked" if bad is not None else "unsafe"),
                }
                if proven_rule:
                    site["rule"] = proven_rule
                    if gc_blk is not None:
                        site["gc"] = gc_blk
                elif bad is not None:
                    site["edge"] = edge
                    if kind is not None:
                        site["fault"] = kind
                sites.append(site)
    raw = ir_text.encode("utf-8")
    body = {
        "schema": SCHEMA,
        "source": {"sha256": sha256_hex(raw), "bytes": len(raw)},
        "sites": sites,
        "counts": {
            "sites": len(sites),
            "proven": sum(1 for s in sites if s["grade"] == "proven"),
            "checked": sum(1 for s in sites if s["grade"] == "checked"),
            "unsafe": sum(1 for s in sites if s["grade"] == "unsafe"),
        },
    }
    if gc_alpha:
        body["gc_sites"] = {"l1": l1_allocs, "l2": l2_allocs}
    if include_block_ladder:
        body["block_ladder"] = block_ladder
    body["seal"] = sha256_hex(canonical_bytes(body))
    return body


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("ir")
    ap.add_argument("--out", default=None)
    ap.add_argument("--block-ladder", action="store_true",
                    help="附带 docs/386 §3.4 的逐块 block_ladder（alloc_site/rung/free_site）")
    a = ap.parse_args(argv)
    try:
        text = Path(a.ir).read_text(encoding="utf-8")
    except OSError as e:
        print(f"[ERR] 读不了：{e}", file=sys.stderr)
        return 2
    table = census(text, include_block_ladder=a.block_ladder)
    out = json.dumps(table, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if a.out:
        Path(a.out).write_text(out, encoding="utf-8")
        c = table["counts"]
        print(f"[LMS] sites -> {a.out} ({c['sites']} site(s), "
              f"{c['proven']} proven, {c['checked']} checked, {c['unsafe']} unsafe)")
    else:
        print(out, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
