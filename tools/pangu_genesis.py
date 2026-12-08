#!/usr/bin/env python3
"""pangu_genesis.py — 盘古计划 W3 编译期创世授权衰减（`docs/357` §4.3 G1/G3/G4）
与候选第四规律 `race_free` 静态审计（`docs/357` §5.1 R1–R3）。

100% Python 标准库，零 import 编译器/LSPE/LNotary。

核心能力：
  1. **静态创世衰减核查（`check_genesis_plan`）**：
     * **G1 子集性（P5）**：每个子执行体的 `caps ⊆ parent.caps` 且 `budget ≤ parent.budget`；
       越权必拒，并明确点名父缺哪一项能力或哪一项资源超额以及源位置；
     * **G3 递归衰减**：传递闭包检查 `grandchild ⊆ child ⊆ parent`，同时强制
       `max_depth` / `max_children` / `max_total` 与无环约束；
     * **G4 法域可审计摘要（P7）**：把整棵派生树（含孙级）的规范权能摘要折成确定性
       `children_caps_digest` + 同产物派生森林（与 `loment/lnotary/derive.py` 逐字段同形），
       可嵌入父 `lawspace` 供第三方只读复核。
  2. **源码静态注解抽取（`parse_genesis_specs`）**：
     支持从 Loment 源码注释/声明块读取声明式 `genesis` capset/budget 规格，不改写 `lom/*.lom`
     或编译器默认产物字节（严守 `docs/357` P8）。
  3. **`race_free` 候选第四规律静态审计（`audit_race_free`，`docs/357` §5.1）**：
     扫描 IR 中的 `thread_spawn` / `clone` / `pthread_create`、经 `ptrtoint` 逃逸的可变指针
     以及原子（`atomicrmw`）与非原子访存，输出 `Law(id="race_free", verdict=proved|checked|floored, exclusions=...)`。

用法:
  python tools/pangu_genesis.py check-plan PLAN.json --seal HEX64
  python tools/pangu_genesis.py race-audit FILE.ll [--json]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

SCHEMA = 1
DERIVE_SCHEMA = 1
_ROOT_TAG = "lnotary-root/1"

_DEFINE_RE = re.compile(r"^define\b[^\n]*?@([-A-Za-z0-9_.$]+)\s*\(")
_DECLARE_RE = re.compile(r"^declare\b[^\n]*?@([-A-Za-z0-9_.$]+)\s*\(")
_LABEL_RE = re.compile(r"^([-A-Za-z0-9_.$]+):\s*$")
_ASSIGN_RE = re.compile(r"^(%[-A-Za-z0-9_.$]+)\s*=\s*(.*)$")
_SPAWN_RE = re.compile(
    r"^\s*//\s*@genesis\s+([A-Za-z_][\w.-]*)\s*->\s*([A-Za-z_][\w.-]*)\s+"
    r"caps\{([^}]*)\}\s+budget\{([^}]*)\}\s*$"
)
_ROOT_RE = re.compile(
    r"^\s*//\s*@genesis-root\s+([A-Za-z_][\w.-]*)\s+"
    r"caps\{([^}]*)\}\s+budget\{([^}]*)\}\s*$"
)

THREAD_CALLS = frozenset({
    "thread_spawn",
    "pthread_create",
    "clone",
    "__loment_thread_spawn",
})


def canonical_bytes(obj: object) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _norm_caps(caps: list[str]) -> list[str]:
    return sorted(set(caps))


def _norm_budget(budget: dict[str, int]) -> dict[str, int]:
    return {k: int(budget[k]) for k in sorted(budget)}


def _root_sum(seal: str, caps: list[str], budget: dict[str, int]) -> str:
    grant = {"caps": _norm_caps(caps), "budget": _norm_budget(budget)}
    return sha256_hex(
        _ROOT_TAG.encode("ascii") + b"\0"
        + seal.encode("ascii") + b"\0"
        + canonical_bytes(grant)
    )


def _child_sum(parent_sum: str, caps: list[str], budget: dict[str, int]) -> str:
    delta = {"caps": _norm_caps(caps), "budget": _norm_budget(budget)}
    return sha256_hex(parent_sum.encode("ascii") + b"\0" + canonical_bytes(delta))


def _parse_cap_list(raw: str) -> list[str]:
    items = [x.strip() for x in raw.split(",") if x.strip()]
    return items


def _parse_budget_map(raw: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for pair in raw.split(","):
        p = pair.strip()
        if not p:
            continue
        if ":" not in p:
            raise ValueError(f"非法 budget 项 {p!r}（应为 key: int）")
        k, v = p.split(":", 1)
        out[k.strip()] = int(v.strip().replace("_", ""), 10)
    return out


def parse_genesis_specs(source_text: str) -> dict:
    """从源码的声明式 `// @genesis-root` / `// @genesis` 注解中解析静态创世计划。"""
    nodes: list[dict] = []
    for lineno, line in enumerate(source_text.splitlines(), 1):
        mr = _ROOT_RE.match(line)
        if mr:
            uid, caps_s, bud_s = mr.groups()
            nodes.append({
                "id": uid,
                "parent": None,
                "caps": _parse_cap_list(caps_s),
                "budget": _parse_budget_map(bud_s),
                "site": f"line:{lineno}",
            })
            continue
        ms = _SPAWN_RE.match(line)
        if ms:
            parent_id, child_id, caps_s, bud_s = ms.groups()
            nodes.append({
                "id": child_id,
                "parent": parent_id,
                "caps": _parse_cap_list(caps_s),
                "budget": _parse_budget_map(bud_s),
                "site": f"line:{lineno}",
            })
    return {"nodes": nodes}


def check_genesis_plan(plan: dict, *, seal: str,
                       genesis_limits: dict | None = None) -> dict:
    """W3 静态创世授权衰减核查（G1 / G3 / G4）。

    `plan`: `{"nodes": [{"id", "parent", "caps": [...], "budget": {...}, "site"?: str}]}`
    `seal`: 64 位十六进制产物/法域封印
    `genesis_limits`: `{"mode": "same_artifact", "max_depth", "max_children", "max_total"}`

    返回:
      ok: bool
      diagnostics: list[{rule, node, site, message}]
      forest: list[dict]      # 与 loment/lnotary/derive.py 逐字段同形的派生森林
      lawspace_summary: dict  # G4：可嵌入父 lawspace 的确定性子/孙 capset 摘要
    """
    limits = dict(genesis_limits or {
        "mode": "same_artifact",
        "max_depth": 4,
        "max_children": 8,
        "max_total": 32,
    })
    diags: list[dict] = []

    def err(rule: str, node: str, site: str, msg: str) -> None:
        diags.append({"rule": rule, "node": node, "site": site, "message": msg})

    if not isinstance(seal, str) or len(seal) != 64 or any(c not in "0123456789abcdef" for c in seal):
        err("G4-SEAL", "<seal>", "seal", "seal 必须是 64 位小写十六进制 sha256")
    if limits.get("mode") != "same_artifact":
        err("G3-MODE", "<genesis>", "limits", f"mode 必须是 same_artifact，得 {limits.get('mode')!r}")

    raw_nodes = plan.get("nodes") if isinstance(plan, dict) else None
    if not isinstance(raw_nodes, list) or not raw_nodes:
        err("G1-EMPTY", "<plan>", "plan", "创世计划缺少 nodes 列表")
        return {"ok": False, "diagnostics": diags, "forest": [], "lawspace_summary": None}

    by_id: dict[str, dict] = {}
    for item in raw_nodes:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            err("G1-NODE", "<unknown>", "plan", f"节点格式非法: {item!r}")
            continue
        uid = item["id"]
        site = str(item.get("site") or uid)
        if uid in by_id:
            err("G3-DUP", uid, site, f"节点 {uid!r} 重复定义")
            continue
        caps = item.get("caps")
        budget = item.get("budget")
        if not isinstance(caps, list) or any(not isinstance(c, str) or not c for c in caps):
            err("G1-CAPS", uid, site, f"{uid}: caps 必须是非空字符串数组")
            continue
        if len(set(caps)) != len(caps):
            err("G1-DUPCAP", uid, site, f"{uid}: caps 中存在重复能力声明")
            continue
        if not isinstance(budget, dict) or any(
                not isinstance(k, str) or not isinstance(v, int) or isinstance(v, bool) or v < 0
                for k, v in budget.items()):
            err("G1-BUDGET", uid, site, f"{uid}: budget 必须是非负整数映射")
            continue
        by_id[uid] = {
            "id": uid,
            "parent": item.get("parent"),
            "caps": _norm_caps(caps),
            "budget": _norm_budget(budget),
            "site": site,
        }

    roots = [u for u in by_id.values() if u["parent"] is None]
    if len(roots) != 1:
        err("G3-ROOT", "<plan>", "plan", f"创世树必须恰好有 1 个根，得到 {len(roots)} 个")
        return {"ok": False, "diagnostics": diags, "forest": [], "lawspace_summary": None}

    if len(by_id) > int(limits.get("max_total", 0)):
        err("G3-TOTAL", "<plan>", "limits",
            f"节点总数 {len(by_id)} > max_total {limits.get('max_total')}")

    # 拓扑排序 + 环检测 + 深度/子数/G1/G3 传递衰减核查
    children_map: dict[str, list[str]] = {uid: [] for uid in by_id}
    for uid, node in by_id.items():
        pid = node["parent"]
        if pid is None:
            continue
        if not isinstance(pid, str) or pid not in by_id:
            err("G3-PARENT", uid, node["site"], f"{uid}: 父节点 {pid!r} 不存在")
            continue
        children_map[pid].append(uid)

    for pid, kids in children_map.items():
        if len(kids) > int(limits.get("max_children", 0)):
            err("G3-CHILDREN", pid, by_id[pid]["site"],
                f"{pid}: 直接子数 {len(kids)} > max_children {limits.get('max_children')}")

    # 检测环：每个节点沿 parent 必须能走到根
    depths: dict[str, int] = {}
    root_id = roots[0]["id"]
    for uid in by_id:
        seen: list[str] = []
        cur: str | None = uid
        while cur is not None and cur in by_id:
            if cur in seen:
                err("G3-CYCLE", uid, by_id[uid]["site"], f"创世派生图存在环: {' -> '.join(seen + [cur])}")
                break
            seen.append(cur)
            cur = by_id[cur]["parent"]
        else:
            depths[uid] = len(seen) - 1

    if diags:
        return {"ok": False, "diagnostics": diags, "forest": [], "lawspace_summary": None}

    # 按深度升序逐层核 G1（直接父子衰减）与 G3（对根与所有祖先的传递闭包衰减）
    order = sorted(by_id.keys(), key=lambda u: (depths[u], u))
    max_depth = int(limits.get("max_depth", 0))
    forest: list[dict] = []
    sums: dict[str, str] = {}

    for uid in order:
        node = by_id[uid]
        d = depths[uid]
        if d > max_depth:
            err("G3-DEPTH", uid, node["site"], f"{uid}: 派生深度 {d} > max_depth {max_depth}")
        pid = node["parent"]
        if pid is None:
            s = _root_sum(seal, node["caps"], node["budget"])
            sums[uid] = s
        else:
            parent = by_id[pid]
            missing = sorted(set(node["caps"]) - set(parent["caps"]))
            if missing:
                err("G1-CAP-ESCALATION", uid, node["site"],
                    f"{uid} 越权申请能力 {missing}，父节点 {pid!r} 缺少该能力（违背 G1 子集性）")
            # G3 显式核对根祖先传递闭包
            root_missing = sorted(set(node["caps"]) - set(by_id[root_id]["caps"]))
            if root_missing and not missing:
                err("G3-TRANSITIVE-CAP", uid, node["site"],
                    f"{uid} 能力 {root_missing} 不属于根节点 {root_id!r}（违背 G3 传递衰减）")
            for rk, rv in node["budget"].items():
                if rk not in parent["budget"]:
                    err("G1-BUDGET-ESCALATION", uid, node["site"],
                        f"{uid} 申请资源 {rk!r}，但父节点 {pid!r} 未授予该资源")
                elif rv > parent["budget"][rk]:
                    err("G1-BUDGET-ESCALATION", uid, node["site"],
                        f"{uid} 预算 {rk}={rv} 超过父节点 {pid!r} 的 {parent['budget'][rk]}")
            s = _child_sum(sums[pid], node["caps"], node["budget"])
            sums[uid] = s
        forest.append({
            "schema": DERIVE_SCHEMA,
            "id": uid,
            "parent": pid,
            "seal": seal,
            "caps": node["caps"],
            "budget": node["budget"],
            "depth": d,
            "sum": s,
        })

    if diags:
        return {"ok": False, "diagnostics": diags, "forest": [], "lawspace_summary": None}

    # G4：可审计的确定性子/孙 capset 摘要（供嵌入父 lawspace）
    descendants = [
        {
            "id": u["id"],
            "parent": u["parent"],
            "depth": u["depth"],
            "caps": u["caps"],
            "budget": u["budget"],
            "sum": u["sum"],
        }
        for u in forest if u["parent"] is not None
    ]
    summary_body = {
        "schema": SCHEMA,
        "seal": seal,
        "root": root_id,
        "max_depth_used": max(depths.values()) if depths else 0,
        "descendant_count": len(descendants),
        "descendants": descendants,
    }
    summary_body["children_caps_digest"] = sha256_hex(canonical_bytes(summary_body))
    return {
        "ok": True,
        "diagnostics": [],
        "forest": forest,
        "lawspace_summary": summary_body,
    }


_STR_OR_COMMENT_RE = re.compile(r'"(?:\\.|[^"\\])*"|(;[^\n]*)')


def _strip_comment(line: str) -> str:
    return _STR_OR_COMMENT_RE.sub(lambda m: "" if m.group(1) else m.group(0), line)


def audit_race_free(ir_text: str) -> dict:
    """`docs/357` §5.1 候选第四规律 `race_free` 静态审计（R1 / R2 / R3）。

    * 无线程派生 ⇒ `verdict = "proved"`, `exclusions = []`
    * 有线程派生：统计经 `ptrtoint` 转入线程的共享指针（R2 词法可数）、原子访存（`atomicrmw`）
      与非原子访存。若存在非原子访存与线程共享指针逃逸 ⇒ `verdict = "floored"` 并列
      出 `race_unsafe` 站点；若全部共享访存均为原子操作且无裸 `ptrtoint` 逃逸 ⇒ `checked`。
    """
    spawn_sites: list[str] = []
    ptr_escape_sites: list[str] = []
    atomic_sites: list[str] = []
    non_atomic_mem_sites: list[str] = []

    fn = None
    blk = None
    idx = 0
    for raw in ir_text.splitlines():
        s = _strip_comment(raw).strip()
        if not s:
            continue
        md = _DECLARE_RE.match(s)
        if md:
            continue
        mf = _DEFINE_RE.match(s)
        if mf:
            fn = mf.group(1)
            blk = "entry"
            idx = 0
            continue
        if s == "}":
            fn = None
            continue
        if fn is None:
            continue
        ml = _LABEL_RE.match(s)
        if ml:
            blk = ml.group(1)
            idx = 0
            continue
        site = f"{fn}:{blk}#{idx}"
        idx += 1
        if fn.startswith("__loment_"):
            continue
        _, body = (_ASSIGN_RE.match(s).groups() if _ASSIGN_RE.match(s) else (None, s))
        body = body.strip()
        op = body.split()[0] if body.split() else ""
        if op == "call":
            if any(f"@{sym}(" in body for sym in THREAD_CALLS):
                spawn_sites.append(site)
            elif 'asm ' in body and '"syscall"' in body and "(i64 56," in body:
                spawn_sites.append(site)
        elif op == "ptrtoint":
            ptr_escape_sites.append(site)
        elif op == "atomicrmw":
            atomic_sites.append(site)
        elif op in ("load", "store"):
            non_atomic_mem_sites.append(site)

    if not spawn_sites:
        verdict = "proved"
        exclusions: list[str] = []
    elif not ptr_escape_sites and not non_atomic_mem_sites:
        verdict = "checked"
        exclusions = []
    else:
        verdict = "floored"
        exclusions = sorted(set(spawn_sites + ptr_escape_sites))

    law = {
        "id": "race_free",
        "verdict": verdict,
        "thread_spawns": spawn_sites,
        "ptr_escapes": ptr_escape_sites,
        "atomic_sites": len(atomic_sites),
        "non_atomic_mem_sites": len(non_atomic_mem_sites),
        "exclusions": exclusions,
    }
    law["seal"] = sha256_hex(canonical_bytes(law))
    return law


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="pangu_genesis", description="盘古 W3 创世衰减与 race_free 审计")
    sub = ap.add_subparsers(dest="cmd", required=True)
    pc = sub.add_parser("check-plan")
    pc.add_argument("plan")
    pc.add_argument("--seal", required=True)
    pr = sub.add_parser("race-audit")
    pr.add_argument("ir")
    pr.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "check-plan":
        plan = json.loads(Path(a.plan).read_text(encoding="utf-8"))
        res = check_genesis_plan(plan, seal=a.seal)
        print(json.dumps(res, ensure_ascii=False, indent=2, sort_keys=True))
        return 0 if res["ok"] else 1
    if a.cmd == "race-audit":
        law = audit_race_free(Path(a.ir).read_text(encoding="utf-8"))
        if a.json:
            print(json.dumps(law, ensure_ascii=False, indent=2, sort_keys=True))
        else:
            print(f"[RACE-AUDIT] race_free={law['verdict']} "
                  f"(spawns={len(law['thread_spawns'])}, escapes={len(law['ptr_escapes'])}, "
                  f"atomics={law['atomic_sites']})")
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
