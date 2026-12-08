"""LNotary · 站点表的独立核对（`docs/363` / `docs/370` V3）。

站点表由 `tools/lms_sites.py` 从 IR 派生；这里只核它的**自洽**与**绑定的字节**，
不重新扫 IR（LNotary 的零工具链 import 是硬约束）。

V3 起多一条**对账**（`verify_fault_coverage`）：`checked` 站点的坏块出口
（`fault` / `abort` / `skip`）必须与产物自己声明的开关一致 ——
盘古开 ⇒ `fault`；否则拒绝器开 ⇒ `skip`；否则 `abort`。

schema 3 起多一条 **R4**（`docs/380`）：`proven` 站点可以引用规则 `R4`，
并带 `gc {tier, free, alloc_at}` —— 活那一半的账。`verify_gc_cross` 把
站点表数到的 L1 分配点（`gc_sites.l1`）与产物的 `gc_ladder.l1` 交叉：
两张账对不上就红。公证人不重算生命周期（零工具链 import，没有 IR）。
"""

from __future__ import annotations

import hashlib
import json

from .verify import Error

SCHEMA_MIN = 2
SCHEMA_MAX = 3
#: 向后兼容的别名：最新一代（`docs/385` 起接受范围是 `SCHEMA_MIN..SCHEMA_MAX`）。
SCHEMA = SCHEMA_MAX
OPS = frozenset({"load", "store", "atomicrmw"})
GRADES = frozenset({"proven", "checked", "unsafe"})
RULES = frozenset({"R1", "R2", "R3", "R4"})
FAULTS = frozenset({"F01", "F02", "F03"})
#: R4 的层（`docs/356` §6.2）：L1 定活 / L2 纪元。普查器今天只产出 L1。
GC_TIERS = frozenset({"L1", "L2"})
#: `checked` 的坏块实际做了什么（`docs/356` §5.2 / `docs/363`）：结构化 fault、
#: `__loment_abort`（SIGILL）、还是走拒绝器的 join（跳过那一条访存）。
EDGES = frozenset({"fault", "abort", "skip"})


def canonical_bytes(obj: object) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _err(out: list[Error], code: str, msg: str) -> None:
    out.append(Error(code, msg))


def verify_sites(table: object, ir_bytes: bytes | None = None) -> list[Error]:
    out: list[Error] = []
    if not isinstance(table, dict):
        _err(out, "LNT-SITES", f"站点表必须是对象，得到 {type(table).__name__}")
        return out
    schema = table.get("schema")
    if isinstance(schema, bool) or not isinstance(schema, int) \
            or not (SCHEMA_MIN <= schema <= SCHEMA_MAX):
        if schema == 1:
            _err(out, "LNT-SCHEMA",
                 "站点表 schema 1 拒收：它的 checked 站点只有 fault、没有 edge，"
                 "读不出坏块出口，V3 的 fault 对账无从做起（docs/363 §4 / docs/385）")
        else:
            _err(out, "LNT-SCHEMA",
                 f"站点表 schema 必须在 {SCHEMA_MIN}..{SCHEMA_MAX}，得到 {schema!r}")
        return out
    src = table.get("source")
    if not isinstance(src, dict):
        _err(out, "LNT-SITES", "站点表缺少 source {sha256, bytes}")
    else:
        if not isinstance(src.get("sha256"), str) or not isinstance(src.get("bytes"), int):
            _err(out, "LNT-SITES", "source 必须同时有 sha256（字符串）与 bytes（整数）")
        elif ir_bytes is not None:
            want = sha256_hex(ir_bytes)
            if src["sha256"] != want:
                _err(out, "LNT-SITES", f"source.sha256 是 {src['sha256']!r}，实际是 {want!r}")
            if src["bytes"] != len(ir_bytes):
                _err(out, "LNT-SITES",
                     f"source.bytes 是 {src['bytes']!r}，实际是 {len(ir_bytes)}")
    sites = table.get("sites")
    if not isinstance(sites, list):
        _err(out, "LNT-SITES", "站点表的 sites 必须是数组")
        return out
    seen: set[tuple[str, str, int]] = set()
    r4_alloc: dict[tuple[str, str, int], str] = {}
    proven = checked = unsafe = 0
    for s in sites:
        if (not isinstance(s, dict)
                or not isinstance(s.get("fn"), str)
                or not isinstance(s.get("blk"), str)
                or not isinstance(s.get("idx"), int)
                or isinstance(s.get("idx"), bool)):
            _err(out, "LNT-SITES", f"站点必须是 {{fn, blk, idx, op, ty, grade}}，得到 {s!r}")
            continue
        key = (s["fn"], s["blk"], s["idx"])
        if key in seen:
            _err(out, "LNT-SITES", f"站点 {key} 出现了两次")
        seen.add(key)
        # G2（`docs/385`）：schema 2 这一代没有 `gc` / R4。带了就是对自己的格式撒谎。
        if schema == SCHEMA_MIN and "gc" in s:
            _err(out, "LNT-SCHEMA",
                 f"{key} 自称 schema {SCHEMA_MIN}，却带了 schema {SCHEMA_MAX} 的 gc 块")
        if s.get("op") not in OPS:
            _err(out, "LNT-SITES", f"{key} 的 op 是 {s.get('op')!r}（只有 {sorted(OPS)}）")
        if s.get("grade") not in GRADES:
            _err(out, "LNT-SITES", f"{key} 的 grade 是 {s.get('grade')!r}（只有 {sorted(GRADES)}）")
        elif s["grade"] == "proven":
            proven += 1
            if s.get("rule") not in RULES:
                _err(out, "LNT-SITES",
                     f"{key} 是 proven，但 rule 不在 {sorted(RULES)}（得到 {s.get('rule')!r}）")
            if "edge" in s or "fault" in s:
                _err(out, "LNT-SITES", f"{key} 是 proven，不该有 edge/fault（没有检查边）")
            if s.get("rule") == "R4":
                if schema == SCHEMA_MIN:
                    _err(out, "LNT-SCHEMA",
                         f"{key} 自称 schema {SCHEMA_MIN}，却引用了 schema {SCHEMA_MAX} 才有的规则 R4")
                g = s.get("gc")
                if not isinstance(g, dict) or g.get("tier") not in GC_TIERS \
                        or g.get("free") is not False:
                    _err(out, "LNT-SITES",
                         f"{key} 是 proven + R4，但 gc 不是 "
                         f"{{tier: L1|L2, free: false}}（得到 {g!r}）")
                else:
                    at = g.get("alloc_at")
                    if (not isinstance(at, dict)
                            or not isinstance(at.get("fn"), str)
                            or not isinstance(at.get("blk"), str)
                            or not isinstance(at.get("idx"), int)
                            or isinstance(at.get("idx"), bool)):
                        _err(out, "LNT-SITES",
                             f"{key} 的 gc.alloc_at 不是 {{fn, blk, idx}}（得到 {at!r}）")
                    else:
                        akey = (at["fn"], at["blk"], at["idx"])
                        prev = r4_alloc.get(akey)
                        if prev is not None and prev != g["tier"]:
                            _err(out, "LNT-SITES",
                                 f"分配点 {akey} 被标成两层：{prev} 与 {g['tier']}")
                        elif prev is None:
                            r4_alloc[akey] = g["tier"]
            elif "gc" in s:
                _err(out, "LNT-SITES", f"{key} 不是 R4，不该带 gc 块")
        elif s["grade"] == "checked":
            checked += 1
            edge = s.get("edge")
            if edge not in EDGES:
                _err(out, "LNT-SITES",
                     f"{key} 是 checked，但没有合法的 edge（只有 {sorted(EDGES)}）")
            elif edge == "fault":
                if s.get("fault") not in FAULTS:
                    _err(out, "LNT-SITES",
                         f"{key} 的 edge 是 fault，但没有合法的 fault")
            elif "fault" in s:
                _err(out, "LNT-SITES",
                     f"{key} 的 edge 是 {edge!r}，不该同时声称 fault")
        else:
            unsafe += 1
            if "edge" in s or "fault" in s:
                _err(out, "LNT-SITES",
                     f"{key} 是 unsafe，不该有 edge/fault")
    counts = table.get("counts")
    if not isinstance(counts, dict):
        _err(out, "LNT-SITES", "站点表缺少 counts")
    else:
        want = {"sites": len(sites), "proven": proven,
                "checked": checked, "unsafe": unsafe}
        for k, v in want.items():
            if counts.get(k) != v:
                _err(out, "LNT-SITES", f"counts.{k} 是 {counts.get(k)!r}，应为 {v}")
    gs = table.get("gc_sites")
    # G2 尾巴 + G3（`docs/385`）：`gc_sites` 是 schema 3 的字段；schema 3 只要有 R4，
    # 就必须带它 —— 否则 `verify_gc_cross` 会静默空跑，两账交叉变成装饰。
    if schema == SCHEMA_MIN and gs is not None:
        _err(out, "LNT-SCHEMA",
             f"站点表自称 schema {SCHEMA_MIN}，却带了 schema {SCHEMA_MAX} 才有的 gc_sites")
    elif schema == SCHEMA_MAX and gs is None and r4_alloc:
        _err(out, "LNT-SCHEMA",
             f"站点表有 {len(r4_alloc)} 个 R4 分配点，却没有 gc_sites —— "
             "两账交叉没有可对的数")
    if gs is not None:
        if not isinstance(gs, dict) or any(
                not isinstance(v, int) or isinstance(v, bool) or v < 0
                for v in gs.values()):
            _err(out, "LNT-SITES", f"gc_sites 必须是非负整数映射，得到 {gs!r}")
        else:
            unknown = set(gs) - {"l1", "l2"}
            if unknown:
                _err(out, "LNT-SITES", f"gc_sites 有不认识的键 {sorted(unknown)}")
            for tier in ("L1", "L2"):
                claimed = sum(1 for t in r4_alloc.values() if t == tier)
                key = tier.lower()
                if claimed > gs.get(key, 0):
                    _err(out, "LNT-SITES",
                         f"R4 站点点名的 {tier} 分配点有 {claimed} 个，"
                         f"gc_sites.{key} 只有 {gs.get(key)}")
    bl = table.get("block_ladder")
    if schema == SCHEMA_MIN and bl is not None:
        _err(out, "LNT-SCHEMA",
             f"站点表自称 schema {SCHEMA_MIN}，却带了 schema {SCHEMA_MAX} 的 block_ladder")
    elif bl is not None:
        _verify_block_ladder(bl, gs, out)
    body = {k: v for k, v in table.items() if k != "seal"}
    want_seal = sha256_hex(canonical_bytes(body))
    if table.get("seal") != want_seal:
        _err(out, "LNT-SEAL", f"seal 是 {table.get('seal')!r}，重算是 {want_seal!r}")
    return out


_RUNGS = frozenset({"L1", "L2", "L3"})


def _is_site_coord(s: object) -> bool:
    if not isinstance(s, str) or ":" not in s or "#" not in s:
        return False
    fn_blk, idx_s = s.rsplit("#", 1)
    return bool(fn_blk) and ":" in fn_blk and idx_s.isdigit()


def _verify_block_ladder(bl: object, gs: object, out: list[Error]) -> None:
    """`docs/386` §3.4 `block_ladder` 自洽核对（不读 IR，零工具链 import）。"""
    if not isinstance(bl, list):
        _err(out, "LNT-SITES", f"block_ladder 必须是数组，得到 {type(bl).__name__}")
        return
    seen_allocs: set[str] = set()
    l1_single = 0
    l2_cnt = 0
    for row in bl:
        if not isinstance(row, dict):
            _err(out, "LNT-SITES", f"block_ladder 条目必须是对象，得到 {row!r}")
            continue
        alloc_site = row.get("alloc_site")
        rung = row.get("rung")
        free_site = row.get("free_site")
        if not _is_site_coord(alloc_site):
            _err(out, "LNT-SITES", f"block_ladder.alloc_site 非法: {alloc_site!r}")
            continue
        if alloc_site in seen_allocs:
            _err(out, "LNT-SITES", f"block_ladder 重复分配点: {alloc_site}")
        seen_allocs.add(alloc_site)
        if rung not in _RUNGS:
            _err(out, "LNT-SITES", f"block_ladder.{alloc_site}.rung 非法: {rung!r}")
            continue
        if rung == "L1":
            if free_site != "multi" and not _is_site_coord(free_site):
                _err(out, "LNT-SITES",
                     f"block_ladder.{alloc_site} 是 L1，free_site 须为站点坐标或 'multi'，得 {free_site!r}")
            elif free_site != "multi":
                l1_single += 1
        elif rung == "L2":
            if free_site is not None:
                _err(out, "LNT-SITES",
                     f"block_ladder.{alloc_site} 是 L2 块纪元，free_site 应为 null，得 {free_site!r}")
            else:
                l2_cnt += 1
        else:  # L3
            if free_site is not None:
                _err(out, "LNT-SITES",
                     f"block_ladder.{alloc_site} 是 L3，free_site 应为 null，得 {free_site!r}")
    if isinstance(gs, dict):
        if "l2" in gs and isinstance(gs["l2"], int) and l2_cnt != gs["l2"]:
            _err(out, "LNT-SITES",
                 f"block_ladder 的 L2 行数 ({l2_cnt}) 与 gc_sites.l2 ({gs['l2']}) 不一致")
        if "l1" in gs and isinstance(gs["l1"], int) and gs["l1"] > l1_single:
            _err(out, "LNT-SITES",
                 f"gc_sites.l1 ({gs['l1']}) 超过 block_ladder 的单点 L1 块数 ({l1_single})")


def _pangu_on(doc: dict) -> bool:
    for item in doc.get("switches") or []:
        if (isinstance(item, dict) and item.get("name") == "lms_pangu_true"
                and item.get("on") is True):
            return True
    return False


def expected_edge(doc: dict) -> str:
    """**产物自己的开关决定坏块该做什么**（`docs/363` §6.5 的 g1 出口）。

    与参考实现的 `_lms_fatal` / 拒绝器同一张表：盘古开 ⇒ fault；
    否则拒绝器开 ⇒ 跳过那一条访存；否则 `__loment_abort`（SIGILL）。
    """
    if _pangu_on(doc):
        return "fault"
    levels = doc.get("lms_levels") or {}
    if levels.get("lms_reject") is True:
        return "skip"
    return "abort"


def verify_fault_coverage(table: object, doc: dict) -> list[Error]:
    """站点表的 fault 账必须与产物自己的开关一致（`docs/370` V3 的第一半）。

    这是**两份账的对账**：表说"越界时 fault/skip/abort"，产物说"这些级开着"。
    任一边被改都会红。它不证明 IR 真的是这么编的（那是 `lms_sites` 的活），
    但能挡住"表与产物各说各的"——包括只改了 Potato 打印字段的那种篡改。
    """
    out: list[Error] = []
    if not isinstance(table, dict) or not isinstance(table.get("sites"), list):
        return out
    checked = [s for s in table["sites"]
               if isinstance(s, dict) and s.get("grade") == "checked"]
    if not checked:
        return out
    levels = doc.get("lms_levels")
    if not isinstance(levels, dict) or levels.get("lms_guard") is not True:
        _err(out, "LNT-FAULT",
             "站点表声称有 checked 站点，但产物的 lms_levels 没有把 lms_guard 打开")
        return out
    want = expected_edge(doc)
    for s in checked:
        key = f"{s.get('fn')}:{s.get('blk')}#{s.get('idx')}"
        if s.get("edge") != want:
            _err(out, "LNT-FAULT",
                 f"{key} 的坏块出口是 {s.get('edge')!r}，按产物开关应为 {want!r}")
    return out


def verify_gc_cross(table: object, doc: dict) -> list[Error]:
    """R4 的两账交叉（`docs/380` §4）：站点表的 `gc_sites.l1` 必须等于产物的
    `gc_ladder.l1`。

    普查器数 L1 分配点靠的是 IR 里的形状（`maybe_collect` 钩子 + 编译期插的
    `free`），编译器数的是 token 流上的同一条规则 —— **同一条决定的两个读数**。
    普查器少认/多认一层，这里就红；公证人不重算生命周期，只核两张账一致。
    只比 `gc_sites` 里**出现的**键：L2 还没落（普查器不产出），不比。
    """
    out: list[Error] = []
    if not isinstance(table, dict) or not isinstance(table.get("gc_sites"), dict):
        return out
    ladder = doc.get("gc_ladder") if isinstance(doc, dict) else None
    if not isinstance(ladder, dict):
        _err(out, "LNT-GC", "站点表带了 gc_sites，但产物没有 gc_ladder")
        return out
    for tier in sorted(table["gc_sites"]):
        got = table["gc_sites"][tier]
        want = ladder.get(tier)
        if got != want:
            _err(out, "LNT-GC",
                 f"站点表 gc_sites.{tier} 是 {got!r}，gc_ladder.{tier} 是 {want!r} "
                 f"—— 两张账对不上")
    return out
