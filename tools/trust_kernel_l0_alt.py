#!/usr/bin/env python3
"""trust_kernel_l0_alt.py — 独立零 import L0 + Core 推导内核（`docs/381` R4/R5 L0 商团补齐）。

设计目标：
  * 解决 `docs/381` §11 遗留缺口："C 内核只覆盖 core 档，L0 推导的商团仍是 n=1"。
  * **100% Python 标准库，零 import 仓库内任何模块**（严禁 import `trust_kernel`、
    `trust_quorum`、`lomentc`、`lnotary`、`lomelf`、`lvm`）。
  * 采用与 `tools/trust_kernel.py` 完全不同的面向对象显式校验引擎结构，独立实现全部
    13 条规则（含 `PROV.l0` 文件与闭包校验、`SAFE.l0_safe` Potato/Lawspace/站点表/R4/G4/
    `block_ladder` 校验、以及 `REFINE` 代际单调下降），可与 `python-kernel` 组成
    **真实 `k=2` L0 商团**（在 `core` 上与 `c-kernel` 组成 `n=3, k=2` 商团）。

用法:
  python tools/trust_kernel_l0_alt.py verify --artifact A --derivation D [--conclusion C]
  python tools/trust_kernel_l0_alt.py rules
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

FORMAT_VER = 1
RULE_LIST = (
    "AX-K", "AX-S", "PARSE", "TV-L1", "TV-L2", "LINK",
    "SAFE", "CAP", "SEM", "COMPOSE", "PROV", "REPRO", "REFINE",
)

OPCODE_BY_NAME = {"PUSH": 1, "ADD": 2, "MUL": 3, "PRINT": 4, "HALT": 5}
NAME_BY_OPCODE = {v: k for k, v in OPCODE_BY_NAME.items()}
HAS_ARG = {"PUSH": True, "ADD": False, "MUL": False, "PRINT": False, "HALT": False}
STACK_CAP = 64

LMS_BOOL_KEYS = frozenset({
    "lms_check", "lms_manage", "lms_guard", "lms_reject",
    "lms_crash", "lms_restart", "lms_seed",
})
BUDGET_ENUM = frozenset({"none", "instructions", "state", "outside"})
POTATO_DIMS = ("mode", "gc", "runtime", "port", "vm", "lms", "lifetime", "fp", "lvm")
LAW_IDS = frozenset({"no_runtime", "lms_full", "lifetime_auto"})
SITE_OP_ENUM = frozenset({"load", "store", "atomicrmw"})
SITE_GRADE_ENUM = frozenset({"proven", "checked", "unsafe"})
SITE_RULE_ENUM = frozenset({"R1", "R2", "R3", "R4"})
SITE_EDGE_ENUM = frozenset({"fault", "abort", "skip"})
SITE_FAULT_ENUM = frozenset({"F01", "F02", "F03"})
GC_TIER_ENUM = frozenset({"L1", "L2"})
BLOCK_RUNG_ENUM = frozenset({"L1", "L2", "L3"})


def canon_json(val: object) -> bytes:
    return json.dumps(val, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def digest_hex(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


RULES_SHA256 = digest_hex(canon_json({"format": FORMAT_VER, "rules": list(RULE_LIST)}))


class AltReject(Exception):
    pass


def _is_sha64(v: object) -> bool:
    return isinstance(v, str) and len(v) == 64 and all(c in "0123456789abcdef" for c in v)


def _is_nonneg_int(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


class AltKernelEngine:
    """独立实现的 13 条规则检验引擎（核心栈机 + L0 provenance + L0_safe 完整覆核）。"""

    def __init__(self, artifact: bytes, derivation: dict, conclusion: dict | None) -> None:
        self.artifact = artifact
        self.artifact_sha = digest_hex(artifact)
        self.derivation = derivation
        self.conclusion = conclusion
        self.node_map: dict[str, dict] = {}
        self.jmap: dict[str, dict] = {}

    # ------------------------------------------------------------ 玩具语言与字节码独立实现
    @staticmethod
    def parse_source(src: str) -> list[dict]:
        ins: list[dict] = []
        for lno, raw in enumerate(src.splitlines(), 1):
            body = raw.split("#", 1)[0].strip()
            if not body:
                continue
            toks = body.split()
            op = toks[0].upper()
            if op not in OPCODE_BY_NAME:
                raise AltReject(f"PARSE line {lno}: invalid opcode {toks[0]!r}")
            if HAS_ARG[op]:
                if len(toks) != 2:
                    raise AltReject(f"PARSE line {lno}: {op} requires 1 operand")
                try:
                    arg = int(toks[1], 10)
                except ValueError:
                    raise AltReject(f"PARSE line {lno}: bad integer {toks[1]!r}") from None
                if not (0 <= arg <= 255):
                    raise AltReject(f"PARSE line {lno}: operand out of 0..255")
            else:
                if len(toks) != 1:
                    raise AltReject(f"PARSE line {lno}: {op} expects 0 operands")
                arg = 0
            ins.append({"op": op, "arg": arg})
        if not ins or ins[-1]["op"] != "HALT":
            raise AltReject("PARSE: program must be non-empty and end with HALT")
        return ins

    @staticmethod
    def decode_bytecode(raw: bytes) -> list[dict]:
        if len(raw) == 0 or (len(raw) & 1):
            raise AltReject("unit bytecode must have positive even length")
        out: list[dict] = []
        for idx in range(0, len(raw), 2):
            code, arg = raw[idx], raw[idx + 1]
            op = NAME_BY_OPCODE.get(code)
            if op is None:
                raise AltReject(f"unknown byte opcode {code}")
            if not HAS_ARG[op] and arg != 0:
                raise AltReject(f"{op} has non-zero arg byte {arg}")
            out.append({"op": op, "arg": arg})
        if out[-1]["op"] != "HALT":
            raise AltReject("decoded unit lacks trailing HALT")
        return out

    @classmethod
    def unpack_container(cls, raw: bytes) -> list[list[dict]]:
        try:
            doc = json.loads(raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError) as e:
            raise AltReject(f"artifact JSON error: {e}") from None
        if not isinstance(doc, dict) or doc.get("format") != "toy/1":
            raise AltReject("container format is not toy/1")
        units = doc.get("units")
        if not isinstance(units, list) or not units:
            raise AltReject("container has empty units")
        decoded: list[list[dict]] = []
        for i, entry in enumerate(units):
            if not isinstance(entry, dict) or not isinstance(entry.get("hex"), str):
                raise AltReject(f"malformed unit {i}")
            try:
                u_bytes = bytes.fromhex(entry["hex"])
            except ValueError:
                raise AltReject(f"unit {i} hex invalid") from None
            if entry.get("sha256") != digest_hex(u_bytes):
                raise AltReject(f"unit {i} digest mismatch")
            decoded.append(cls.decode_bytecode(u_bytes))
        return decoded

    @staticmethod
    def analyze_stack_peak(unit: list[dict]) -> int:
        sp = 0
        high = 0
        for ins in unit:
            op = ins["op"]
            if op == "PUSH":
                sp += 1
            elif op in ("ADD", "MUL"):
                if sp < 2:
                    raise AltReject(f"stack underflow at {op}")
                sp -= 1
            elif op == "PRINT":
                if sp < 1:
                    raise AltReject("stack underflow at PRINT")
                sp -= 1
            elif op == "HALT":
                if sp != 0:
                    raise AltReject("non-empty stack at HALT")
            if sp > high:
                high = sp
            if high > STACK_CAP:
                raise AltReject("stack depth exceeded cap")
        return high

    @staticmethod
    def exec_unit(unit: list[dict]) -> list[int]:
        st: list[int] = []
        printed: list[int] = []
        for ins in unit:
            op = ins["op"]
            if op == "PUSH":
                st.append(ins["arg"])
            elif op == "ADD":
                if len(st) < 2:
                    raise AltReject("runtime underflow ADD")
                r, l = st.pop(), st.pop()
                st.append(l + r)
            elif op == "MUL":
                if len(st) < 2:
                    raise AltReject("runtime underflow MUL")
                r, l = st.pop(), st.pop()
                st.append(l * r)
            elif op == "PRINT":
                if not st:
                    raise AltReject("runtime underflow PRINT")
                printed.append(st.pop())
            elif op == "HALT":
                break
        return printed

    @staticmethod
    def unit_caps(units: list[list[dict]]) -> list[str]:
        need = set()
        for u in units:
            for ins in u:
                if ins["op"] == "PRINT":
                    need.add("print")
        return sorted(need)

    # ------------------------------------------------------------ 图遍历辅助
    def _find_ancestor_kind(self, node: dict, kind: str) -> list[dict]:
        visited: set[str] = set()
        found: list[dict] = []
        work = list(node.get("premises", []))
        while work:
            nid = work.pop()
            if nid in visited:
                continue
            visited.add(nid)
            n = self.node_map[nid]
            j = n["judgment"]
            if j.get("kind") == kind:
                found.append(j)
            work.extend(n.get("premises", []))
        return found

    def _find_linked(self, node: dict) -> dict:
        hits = self._find_ancestor_kind(node, "Linked")
        if not hits:
            raise AltReject("missing Linked ancestor")
        return hits[0]

    # ------------------------------------------------------------ L0 文件与安全核查
    @staticmethod
    def _confined_path(root: str, rel: object) -> Path:
        if not isinstance(rel, str) or not rel:
            raise AltReject("L0: empty relative path")
        rp = Path(rel)
        if rp.is_absolute() or ".." in rp.parts:
            raise AltReject(f"L0: illegal relative path {rel!r}")
        base = Path(root).resolve()
        full = (base / rp).resolve()
        try:
            full.relative_to(base)
        except ValueError:
            raise AltReject(f"L0: path escapes root {rel!r}") from None
        return full

    @classmethod
    def _read_bytes(cls, root: str, rel: object) -> tuple[bytes, str, int]:
        p = cls._confined_path(root, rel)
        try:
            raw = p.read_bytes()
        except OSError as e:
            raise AltReject(f"L0: read error {p}: {e}") from None
        return raw, digest_hex(raw), len(raw)

    def _verify_l0_prov(self, rec: object) -> None:
        if not isinstance(rec, dict):
            raise AltReject("L0: provenance block must be object")
        root = rec.get("root", ".")
        prov_raw, prov_sha, _ = self._read_bytes(
            root, rec.get("provenance", "loment/build/genesis/provenance.json")
        )
        if rec.get("provenance_sha256") != prov_sha:
            raise AltReject("L0: provenance digest mismatch")
        try:
            prov = json.loads(prov_raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError) as e:
            raise AltReject(f"L0: provenance JSON invalid: {e}") from None
        if prov.get("format") != 2:
            raise AltReject("L0: provenance format != 2")
        gen = prov.get("genesis") or {}
        if rec.get("genesis_sha256") != gen.get("sha256") or rec.get("genesis_size") != gen.get("size"):
            raise AltReject("L0: genesis field mismatch")
        gname = gen.get("name")
        if not isinstance(gname, str) or not gname:
            raise AltReject("L0: missing genesis name")
        _, gsha, gsz = self._read_bytes(root, f"loment/build/genesis/{gname}")
        if gsha != gen.get("sha256") or gsz != gen.get("size"):
            raise AltReject("L0: genesis file content mismatch")
        inputs = prov.get("inputs") or {}
        for k in ("seed", "mirror"):
            entry = inputs.get(k) or {}
            if rec.get(f"{k}_sha256") != entry.get("sha256") or rec.get(f"{k}_size") != entry.get("size"):
                raise AltReject(f"L0: {k} metadata mismatch")
            _, fsha, fsz = self._read_bytes(root, entry.get("path", ""))
            if fsha != entry.get("sha256") or fsz != entry.get("size"):
                raise AltReject(f"L0: {k} file content mismatch")
        mir = prov.get("mirror_ir") or {}
        if not _is_sha64(mir.get("sha256")) or not _is_nonneg_int(mir.get("size")):
            raise AltReject("L0: invalid mirror_ir entry")
        if rec.get("mirror_ir_sha256") != mir.get("sha256") or rec.get("mirror_ir_size") != mir.get("size"):
            raise AltReject("L0: mirror_ir mismatch")
        for ck in ("source_closure", "genesis_source_closure"):
            cl = prov.get(ck) or {}
            if rec.get(f"{ck}_sha256") != cl.get("sha256"):
                raise AltReject(f"L0: {ck} sha256 mismatch")
            flist = cl.get("files")
            if not isinstance(flist, list) or not flist:
                raise AltReject(f"L0: {ck} missing files")
            for item in flist:
                if not isinstance(item, dict):
                    raise AltReject(f"L0: bad entry in {ck}")
                _, fsha, fsz = self._read_bytes(root, item.get("path", ""))
                if fsha != item.get("sha256") or fsz != item.get("size"):
                    raise AltReject(f"L0: closure file tampered: {item.get('path')!r}")

    def _verify_l0_safe(self, rec: object) -> None:
        if not isinstance(rec, dict):
            raise AltReject("L0Safe: record must be object")
        root = rec.get("root", ".")
        pot_raw, pot_sha, pot_sz = self._read_bytes(root, rec.get("potato", ""))
        if rec.get("potato_sha256") != pot_sha:
            raise AltReject("L0Safe: potato sha256 mismatch")
        pot = json.loads(pot_raw.decode("utf-8"))

        sites_doc = None
        if rec.get("sites"):
            s_raw, s_sha, _ = self._read_bytes(root, rec["sites"])
            if rec.get("sites_sha256") != s_sha:
                raise AltReject("L0Safe: sites sha256 mismatch")
            sites_doc = json.loads(s_raw.decode("utf-8"))

        law_raw, law_sha, _ = self._read_bytes(root, rec.get("lawspace", ""))
        if rec.get("lawspace_sha256") != law_sha:
            raise AltReject("L0Safe: lawspace sha256 mismatch")
        law_doc = json.loads(law_raw.decode("utf-8"))

        self._check_potato_doc(pot)
        self._check_lawspace_doc(pot, law_doc, pot_sha, pot_sz, sites_doc)
        if sites_doc is not None:
            self._check_sites_doc(sites_doc)
            self._check_fault_and_gc_cross(pot, sites_doc)

    @staticmethod
    def _check_potato_doc(doc: dict) -> None:
        ver = doc.get("potato")
        if not isinstance(ver, str) or not ver.startswith("v") or not ver[1:].isdigit():
            raise AltReject("L0Safe: invalid potato version")
        vn = int(ver[1:])
        if vn < 20:
            raise AltReject("L0Safe: potato < v20")
        if not (doc.get("lvm") == "lvm" or doc.get("vm") in ("vm", "lvm")):
            raise AltReject("L0Safe: artifact lacks lvm/vm declaration")
        ladder = doc.get("gc_ladder")
        if not isinstance(ladder, dict):
            raise AltReject("L0Safe: missing gc_ladder")
        rungs = ("l0", "l0_5", "l1", "l2", "l3") if vn >= 19 else ("l0", "l1", "l2", "l3")
        total = 0
        for k in rungs:
            v = ladder.get(k)
            if not _is_nonneg_int(v):
                raise AltReject(f"L0Safe: invalid gc_ladder.{k}")
            total += v
        if total != ladder.get("total_sites"):
            raise AltReject("L0Safe: gc_ladder sum broken")
        lv = doc.get("lms_levels")
        if not isinstance(lv, dict) or set(lv) != LMS_BOOL_KEYS or any(
                not isinstance(lv[k], bool) for k in LMS_BOOL_KEYS):
            raise AltReject("L0Safe: lms_levels invalid")
        bud = doc.get("lms_budgets")
        if not isinstance(bud, dict) or any(v not in BUDGET_ENUM for v in bud.values()):
            raise AltReject("L0Safe: lms_budgets invalid")
        if doc.get("runtime") == "no_runtime" and "state" in bud.values():
            raise AltReject("L0Safe: no_runtime with stateful lms_budget")
        lspe = doc.get("lspe")
        if not isinstance(lspe, dict) or not isinstance(lspe.get("state"), str) or \
                not _is_nonneg_int(lspe.get("sites")):
            raise AltReject("L0Safe: lspe malformed")
        sw = doc.get("switches")
        if not isinstance(sw, list) or any(
                not isinstance(x, dict) or not isinstance(x.get("name"), str)
                or not isinstance(x.get("on"), bool) for x in sw):
            raise AltReject("L0Safe: switches malformed")

    @staticmethod
    def _check_lawspace_doc(pot: dict, side: dict, pot_sha: str, pot_sz: int,
                            sites_doc: dict | None) -> None:
        if side.get("schema") != 1:
            raise AltReject("L0Safe: lawspace schema != 1")
        if side.get("potato") != pot.get("potato"):
            raise AltReject("L0Safe: lawspace potato version mismatch")
        art = side.get("artifact") or {}
        if art.get("sha256") != pot_sha or art.get("bytes") != pot_sz:
            raise AltReject("L0Safe: lawspace artifact mismatch")
        dims = {k: pot[k] for k in POTATO_DIMS if isinstance(pot.get(k), str)}
        if isinstance(pot.get("lspe"), dict) and isinstance(pot["lspe"].get("state"), str):
            dims["lspe"] = pot["lspe"]["state"]
        if side.get("dims") != dims or side.get("dims_hash") != digest_hex(canon_json(dims)):
            raise AltReject("L0Safe: lawspace dims mismatch")
        laws = side.get("laws")
        if not isinstance(laws, list):
            raise AltReject("L0Safe: lawspace laws not list")
        seen: set[str] = set()
        for lw in laws:
            if not isinstance(lw, dict) or lw.get("id") not in LAW_IDS or lw["id"] in seen:
                raise AltReject("L0Safe: invalid or duplicate law")
            seen.add(lw["id"])
            if lw.get("declared") != lw["id"] or lw.get("checked") is not True:
                raise AltReject("L0Safe: law unchecked or mismatched")
        gen = side.get("genesis")
        if not isinstance(gen, dict) or gen.get("mode") != "same_artifact":
            raise AltReject("L0Safe: bad genesis block")
        for gk in ("max_depth", "max_children", "max_total"):
            if not _is_nonneg_int(gen.get(gk)):
                raise AltReject(f"L0Safe: bad genesis.{gk}")
        srec = side.get("sites")
        if sites_doc is not None:
            if not isinstance(srec, dict) or srec.get("sha256") != sites_doc.get("seal") \
                    or srec.get("count") != (sites_doc.get("counts") or {}).get("sites"):
                raise AltReject("L0Safe: lawspace sites binding mismatch")
        elif srec is not None:
            raise AltReject("L0Safe: lawspace expects sites")
        body = {k: v for k, v in side.items() if k != "seal"}
        if side.get("seal") != digest_hex(canon_json(body)):
            raise AltReject("L0Safe: lawspace seal invalid")

    @staticmethod
    def _check_sites_doc(table: dict) -> None:
        sch = table.get("schema")
        if sch not in (2, 3):
            raise AltReject("L0Safe: site schema must be 2 or 3")
        slist = table.get("sites")
        if not isinstance(slist, list):
            raise AltReject("L0Safe: sites not list")
        seen: set[tuple[str, str, int]] = set()
        r4_map: dict[tuple[str, str, int], str] = {}
        c_p = c_c = c_u = 0
        for s in slist:
            if not isinstance(s, dict) or not isinstance(s.get("fn"), str) \
                    or not isinstance(s.get("blk"), str) or not _is_nonneg_int(s.get("idx")):
                raise AltReject("L0Safe: malformed site entry")
            key = (s["fn"], s["blk"], s["idx"])
            if key in seen:
                raise AltReject("L0Safe: duplicate site")
            seen.add(key)
            if s.get("op") not in SITE_OP_ENUM or s.get("grade") not in SITE_GRADE_ENUM:
                raise AltReject("L0Safe: invalid site op/grade")
            g = s["grade"]
            if g == "proven":
                c_p += 1
                rule = s.get("rule")
                if rule not in SITE_RULE_ENUM:
                    raise AltReject("L0Safe: proven site lacks valid rule")
                if sch == 2 and (rule == "R4" or "gc" in s):
                    raise AltReject("L0Safe: schema 2 cannot carry R4/gc")
                if "edge" in s or "fault" in s:
                    raise AltReject("L0Safe: proven site carries edge/fault")
                if rule == "R4":
                    gc = s.get("gc")
                    if not isinstance(gc, dict) or gc.get("tier") not in GC_TIER_ENUM \
                            or gc.get("free") is not False:
                        raise AltReject("L0Safe: R4 gc block malformed")
                    at = gc.get("alloc_at")
                    if not isinstance(at, dict) or not isinstance(at.get("fn"), str) \
                            or not isinstance(at.get("blk"), str) or not _is_nonneg_int(at.get("idx")):
                        raise AltReject("L0Safe: R4 alloc_at malformed")
                    ak = (at["fn"], at["blk"], at["idx"])
                    if ak in r4_map and r4_map[ak] != gc["tier"]:
                        raise AltReject("L0Safe: conflicting R4 alloc tiers")
                    r4_map[ak] = gc["tier"]
                elif "gc" in s:
                    raise AltReject("L0Safe: non-R4 carries gc")
            elif g == "checked":
                c_c += 1
                edge = s.get("edge")
                if edge not in SITE_EDGE_ENUM:
                    raise AltReject("L0Safe: checked lacks valid edge")
                if edge == "fault":
                    if s.get("fault") not in SITE_FAULT_ENUM:
                        raise AltReject("L0Safe: fault edge lacks valid fault")
                elif "fault" in s:
                    raise AltReject("L0Safe: non-fault edge carries fault")
            else:
                c_u += 1
                if "edge" in s or "fault" in s:
                    raise AltReject("L0Safe: unsafe carries edge/fault")
        cnt = table.get("counts")
        want_cnt = {"sites": len(slist), "proven": c_p, "checked": c_c, "unsafe": c_u}
        if not isinstance(cnt, dict) or any(cnt.get(k) != v for k, v in want_cnt.items()):
            raise AltReject("L0Safe: counts mismatch")
        gs = table.get("gc_sites")
        if sch == 2 and gs is not None:
            raise AltReject("L0Safe: schema 2 carries gc_sites")
        if sch == 3 and gs is None and r4_map:
            raise AltReject("L0Safe: schema 3 R4 lacks gc_sites")
        if gs is not None:
            if not isinstance(gs, dict) or any(not _is_nonneg_int(v) for v in gs.values()):
                raise AltReject("L0Safe: bad gc_sites values")
            if set(gs) - {"l1", "l2"}:
                raise AltReject("L0Safe: unknown gc_sites key")
            for tier in ("L1", "L2"):
                claimed = sum(1 for t in r4_map.values() if t == tier)
                if claimed > gs.get(tier.lower(), 0):
                    raise AltReject(f"L0Safe: R4 {tier} exceeds gc_sites")
        bl = table.get("block_ladder")
        if sch == 2 and bl is not None:
            raise AltReject("L0Safe: schema 2 carries block_ladder")
        if bl is not None:
            if not isinstance(bl, list):
                raise AltReject("L0Safe: block_ladder not list")
            seen_a: set[str] = set()
            for row in bl:
                if not isinstance(row, dict) or not isinstance(row.get("alloc_site"), str) \
                        or row.get("rung") not in BLOCK_RUNG_ENUM:
                    raise AltReject("L0Safe: malformed block_ladder row")
                if row["alloc_site"] in seen_a:
                    raise AltReject("L0Safe: duplicate block_ladder alloc_site")
                seen_a.add(row["alloc_site"])
        body = {k: v for k, v in table.items() if k != "seal"}
        if table.get("seal") != digest_hex(canon_json(body)):
            raise AltReject("L0Safe: sites seal invalid")

    @staticmethod
    def _check_fault_and_gc_cross(pot: dict, table: dict) -> None:
        checked = [s for s in table.get("sites", []) if s.get("grade") == "checked"]
        if checked:
            lv = pot.get("lms_levels") or {}
            if lv.get("lms_guard") is not True:
                raise AltReject("L0Safe: checked sites without lms_guard")
            pangu = any(x.get("name") == "lms_pangu_true" and x.get("on") is True
                        for x in (pot.get("switches") or []))
            want = "fault" if pangu else ("skip" if lv.get("lms_reject") is True else "abort")
            for s in checked:
                if s.get("edge") != want:
                    raise AltReject("L0Safe: fault edge disagrees with switches")
        gs = table.get("gc_sites")
        if isinstance(gs, dict):
            ladder = pot.get("gc_ladder") or {}
            for k, v in gs.items():
                if v != ladder.get(k):
                    raise AltReject(f"L0Safe: gc_sites.{k} disagrees with gc_ladder.{k}")

    # ------------------------------------------------------------ 规则求值主入口
    def run(self) -> dict:
        d = self.derivation
        if not isinstance(d, dict) or d.get("format") != FORMAT_VER:
            raise AltReject("derivation format invalid")
        if (d.get("kernel") or {}).get("rules_sha256") != RULES_SHA256:
            raise AltReject("rule table hash mismatch")
        nodes = d.get("nodes")
        if not isinstance(nodes, list) or not nodes:
            raise AltReject("empty derivation nodes")
        for node in nodes:
            if not isinstance(node, dict) or not isinstance(node.get("id"), str):
                raise AltReject("malformed derivation node")
            nid = node["id"]
            if nid in self.node_map:
                raise AltReject(f"duplicate node id {nid!r}")
            rule = node.get("rule")
            if rule not in RULE_LIST:
                raise AltReject(f"unknown rule {rule!r}")
            pre = []
            for pid in node.get("premises", []):
                if pid not in self.jmap:
                    raise AltReject(f"missing/out-of-order premise {pid!r}")
                pre.append(self.jmap[pid])
            self.node_map[nid] = node
            self.jmap[nid] = self._apply(rule, node, pre)

        root_id = d.get("root")
        if root_id not in self.jmap:
            raise AltReject("missing root judgment")
        root_j = self.jmap[root_id]
        if self.conclusion is not None and canon_json(self.conclusion) != canon_json(root_j):
            raise AltReject("conclusion mismatch")
        if root_j.get("artifact_sha256") != self.artifact_sha:
            raise AltReject("root artifact_sha256 mismatch")
        return root_j

    def _apply(self, rule: str, node: dict, pre: list[dict]) -> dict:
        j = node.get("judgment")
        if not isinstance(j, dict):
            raise AltReject(f"{rule}: judgment not object")
        if rule == "AX-K":
            if j.get("kind") != "Kernel" or j.get("rules_sha256") != RULES_SHA256:
                raise AltReject("AX-K invalid")
            return j
        if rule == "AX-S":
            if len(pre) != 1 or pre[0].get("kind") != "Kernel":
                raise AltReject("AX-S premise")
            if j.get("kind") != "Compiler" or not _is_sha64(j.get("seed_sha256")):
                raise AltReject("AX-S invalid")
            return j
        if rule == "PARSE":
            if len(pre) != 1 or pre[0].get("kind") != "Compiler" or j.get("kind") != "Source":
                raise AltReject("PARSE header")
            src = bytes.fromhex(j.get("source_hex", ""))
            if digest_hex(src) != j.get("source_sha256"):
                raise AltReject("PARSE source hash")
            ast = self.parse_source(src.decode("utf-8"))
            if canon_json(ast) != canon_json(j.get("ast")):
                raise AltReject("PARSE AST mismatch")
            return j
        if rule == "TV-L1":
            if len(pre) != 1 or pre[0].get("kind") != "Source" or j.get("kind") != "IR":
                raise AltReject("TV-L1 header")
            ast = pre[0]["ast"]
            if j.get("ast_sha256") != digest_hex(canon_json(ast)) or canon_json(j.get("ir")) != canon_json(ast):
                raise AltReject("TV-L1 translation mismatch")
            mp = j.get("map")
            if not isinstance(mp, list) or len(mp) != len(ast):
                raise AltReject("TV-L1 map len")
            for idx, entry in enumerate(mp):
                if not isinstance(entry, dict) or entry.get("index") != idx \
                        or entry.get("op") != ast[idx]["op"] or entry.get("arg") != ast[idx]["arg"] \
                        or entry.get("offset") != 2 * idx:
                    raise AltReject(f"TV-L1 map[{idx}] mismatch")
            return j
        if rule == "TV-L2":
            if len(pre) != 1 or pre[0].get("kind") != "IR" or j.get("kind") != "Unit":
                raise AltReject("TV-L2 header")
            ir = pre[0]["ir"]
            if j.get("ir_sha256") != digest_hex(canon_json(ir)):
                raise AltReject("TV-L2 ir hash")
            raw = bytes.fromhex(j.get("bytes_hex", ""))
            if canon_json(self.decode_bytecode(raw)) != canon_json(ir) or j.get("unit_sha256") != digest_hex(raw):
                raise AltReject("TV-L2 bytecode mismatch")
            return j
        if rule == "LINK":
            if not pre or any(p.get("kind") != "Unit" for p in pre) or j.get("kind") != "Linked":
                raise AltReject("LINK header")
            raw = bytes.fromhex(j.get("container_hex", ""))
            if digest_hex(raw) != j.get("container_sha256"):
                raise AltReject("LINK hash")
            units = self.unpack_container(raw)
            want = [p["unit_sha256"] for p in pre]
            if j.get("units") != want or len(units) != len(want):
                raise AltReject("LINK units mismatch")
            return j
        if rule == "SAFE":
            if len(pre) != 1 or pre[0].get("kind") != "Linked" or j.get("kind") != "Safe" or j.get("ok") is not True:
                raise AltReject("SAFE header")
            units = self.unpack_container(bytes.fromhex(pre[0]["container_hex"]))
            if j.get("max_depth") != [self.analyze_stack_peak(u) for u in units]:
                raise AltReject("SAFE peak mismatch")
            if j.get("l0_safe") is not None:
                self._verify_l0_safe(j["l0_safe"])
            return j
        if rule == "CAP":
            if len(pre) != 1 or pre[0].get("kind") != "Safe" or j.get("kind") != "Caps":
                raise AltReject("CAP header")
            linked = self._find_linked(node)
            req = self.unit_caps(self.unpack_container(bytes.fromhex(linked["container_hex"])))
            allowed = j.get("allowed")
            if j.get("required") != req or not isinstance(allowed, list) \
                    or any(not isinstance(x, str) for x in allowed) or not (set(req) <= set(allowed)):
                raise AltReject("CAP check failed")
            return j
        if rule == "SEM":
            if len(pre) != 1 or pre[0].get("kind") != "Caps" or j.get("kind") != "Sem":
                raise AltReject("SEM header")
            linked = self._find_linked(node)
            units = self.unpack_container(bytes.fromhex(linked["container_hex"]))
            out: list[int] = []
            for u in units:
                out.extend(self.exec_unit(u))
            if j.get("output") != out or j.get("exit") != 0:
                raise AltReject("SEM output mismatch")
            return j
        if rule == "COMPOSE":
            if len(pre) != 1 or pre[0].get("kind") != "Sem" or j.get("kind") != "Program":
                raise AltReject("COMPOSE header")
            linked = self._find_linked(node)
            units = self.unpack_container(bytes.fromhex(linked["container_hex"]))
            if j.get("output") != pre[0]["output"] or j.get("caps") != self.unit_caps(units) \
                    or j.get("units") != len(units):
                raise AltReject("COMPOSE mismatch")
            return j
        if rule == "PROV":
            if len(pre) != 1 or pre[0].get("kind") != "Program" or j.get("kind") != "Prov":
                raise AltReject("PROV header")
            srcs = sorted(x["source_sha256"] for x in self._find_ancestor_kind(node, "Source"))
            comps = self._find_ancestor_kind(node, "Compiler")
            if len(comps) != 1 or j.get("source_sha256") != srcs \
                    or j.get("seed_sha256") != comps[0]["seed_sha256"] \
                    or not _is_sha64(j.get("recipe_sha256")) \
                    or j.get("artifact_sha256") != self.artifact_sha:
                raise AltReject("PROV fields mismatch")
            if j.get("l0") is not None:
                self._verify_l0_prov(j["l0"])
            return j
        if rule == "REPRO":
            if len(pre) != 1 or pre[0].get("kind") != "Prov" or j.get("kind") != "Repro":
                raise AltReject("REPRO header")
            if j.get("artifact_sha256") != self.artifact_sha or j.get("twice") != self.artifact_sha:
                raise AltReject("REPRO mismatch")
            return j
        if rule == "REFINE":
            if len(pre) != 1 or pre[0].get("kind") != "Repro" or j.get("kind") != "Refines":
                raise AltReject("REFINE header")
            if j.get("artifact_sha256") != self.artifact_sha or not _is_sha64(j.get("from_artifact_sha256")):
                raise AltReject("REFINE hashes")
            old_raw = bytes.fromhex(j.get("from_container_hex", ""))
            if digest_hex(old_raw) != j["from_artifact_sha256"]:
                raise AltReject("REFINE predecessor digest")
            linked = self._find_linked(node)
            d_to = [{"unit": u, "index": i, "op": ins["op"]}
                    for u, unit in enumerate(self.unpack_container(bytes.fromhex(linked["container_hex"])))
                    for i, ins in enumerate(unit) if ins["op"] == "PRINT"]
            d_from = [{"unit": u, "index": i, "op": ins["op"]}
                      for u, unit in enumerate(self.unpack_container(old_raw))
                      for i, ins in enumerate(unit) if ins["op"] == "PRINT"]
            if j.get("to_deviations") != d_to or j.get("from_deviations") != d_from:
                raise AltReject("REFINE deviations mismatch")
            to_keys = {(x["unit"], x["index"]) for x in d_to}
            from_keys = {(x["unit"], x["index"]) for x in d_from}
            added = [x for x in d_to if (x["unit"], x["index"]) not in from_keys]
            removed = [x for x in d_from if (x["unit"], x["index"]) not in to_keys]
            delta = j.get("delta")
            if not isinstance(delta, dict) or delta.get("added") != added or delta.get("removed") != removed:
                raise AltReject("REFINE delta mismatch")
            if added:
                raise AltReject("REFINE adds deviations")
            return j
        raise AltReject(f"unhandled rule {rule}")


def verify(artifact: bytes, derivation: dict, conclusion: dict | None = None) -> tuple[bool, list[str]]:
    try:
        AltKernelEngine(artifact, derivation, conclusion).run()
        return True, []
    except (AltReject, KeyError, TypeError, ValueError, AttributeError, UnicodeError, json.JSONDecodeError) as e:
        return False, [str(e)]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="trust_kernel_l0_alt")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("rules")
    pv = sub.add_parser("verify")
    pv.add_argument("--artifact", required=True)
    pv.add_argument("--derivation", required=True)
    pv.add_argument("--conclusion")
    a = ap.parse_args(argv)
    if a.cmd == "rules":
        print(RULES_SHA256)
        return 0
    art = Path(a.artifact).read_bytes()
    der = json.loads(Path(a.derivation).read_text(encoding="utf-8"))
    con = json.loads(Path(a.conclusion).read_text(encoding="utf-8")) if a.conclusion else None
    ok, why = verify(art, der, con)
    if ok:
        print("ACCEPT")
        return 0
    print(f"REJECT: {why[0]}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
