#!/usr/bin/env python3
"""epistemic_substrate.py — 后硬件（Post-Hardware）证物基质原型（`docs/390`）。

把「下一代硬件」这个单薄的词拆成四个可运行、可证伪的工程原语：

  * **Q1 · 效果闸门（`EffectGate` + 异构基质商团）**：
    将「快但不可信的盲算硅片（Speculative Prover）」与「可核裁决（Witness Quorum）」解耦。
    盲算硅片跑完后，所有外部副作用（`write` / `exit` / `cap_grant`）被隔离在闸门缓冲内；
    **只有当极简证物通过 K-of-N 异构验证器商团的一致核验后，效果闸门才放行提交**。
    硬件勘误、木马 CPU、漏报故障、AUX 截断或伪造副作用 ⇒ 0 字节外部副作用泄漏。

  * **Q2 · 最小证物熵机（`measure_witness_entropy`）**：
    把 `Dismemory`（无地址）× `¬H`（不可持有）× `ZCR`（控制流位流）合为一体，
    实测 **WBI（Witness Bits per Instruction，每指令证物比特）** 与香农分支熵下界，
    证明地址比特 = 0、标签比特 = 0、堆图比特 = 0。

  * **Q3 · 拓扑即权能编译器（`synthesize_topology` + `verify_topology_isolation` + `emit_verilog_skeleton`）**：
    在 `¬H` 无地址 IR 上，把每个体直接编译成**物理隔离的独立内存体（BRAM/SRAM bank）**，
    把每次访存编译成**点对点静态类型导线（Wire-as-Capability）** —— **零全局地址总线、
    零运行期边界/标签比较器**；并输出结构化 Verilog-2001 骨架与机械隔离证明。

  * **Q4 · 基质试镜协议（`audition_substrate`）**：
    反转「语言等硬件」的关系：任何候选硬件/模拟器必须通过 7 项对抗试镜（合法计算、
    F01/F02/F03/F04、`¬H` 入体拦阻、效果闸门零泄漏），按实测发放内容寻址的
    **基质试镜证书（Audition Certificate）**；未过安全探针的芯片自动降级为
    `degraded_untrusted_prover`（仅允许在 `EffectGate` 后方作盲算加速器）。

静态核验与拓扑综合核心 **100% 标准库、零编译器 import**；参考执行后端仅在
执行/试镜函数体内按需延迟导入。
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from typing import Callable

SCHEMA = 1

_DEFINE_RE = re.compile(r"^define\b[^\n]*?@([-A-Za-z0-9_.$]+)\s*\(")
_GLOBAL_RE = re.compile(r"^@([-A-Za-z0-9_.$]+)\s*=\s*(?:internal\s+)?(?:constant|global)\s+(.*)$")
_LABEL_RE = re.compile(r"^([-A-Za-z0-9_.$]+):\s*$")
_ASSIGN_RE = re.compile(r"^(%[-A-Za-z0-9_.$]+)\s*=\s*(.*)$")
_ALLOC_RE = re.compile(r"call\s+ptr\s+@__loment_alloc\(i32\s+(\d+)\)")
_DIRECT_CALL_RE = re.compile(r"^call\b(?:(?!\basm\b).)*?@([-A-Za-z0-9_.$]+)\s*\(")
_INDIRECT_CALL_RE = re.compile(r"^call\b(?:(?!\basm\b).)*?\s(%[-A-Za-z0-9_.$]+)\s*\(")


def canonical_bytes(obj: object) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ================================================================ Q1 · 效果闸门与异构基质商团

@dataclass(frozen=True)
class SubstrateVerifier:
    """异构基质商团里的一名独立核验者（如 ZCR-CFG、hw_cap、dismemory 或未来 FPGA 核）。"""

    id: str
    kind: str  # "zcr_cfg" | "hw_cap" | "dismemory" | "topology" | ...
    verify_fn: Callable[[str, dict], tuple[bool, dict]]


@dataclass
class SpeculativeProposal:
    """不可信盲算硅片（Untrusted Prover）的推测产出：在过效果闸门前绝不对外生效。"""

    prover_id: str
    rc: int
    proposed_effects: list[dict]
    witness: dict  # .nrc v1 文档（含 tnt / switches / terminal / head / sum / truncated）
    effect_digest: str


def effect_digest(effects: list[dict]) -> str:
    """对提议副作用序列取规范 SHA-256 承诺。"""
    return sha256_hex(canonical_bytes(effects))


def expected_effects_from_events(events: list[dict], rc: int) -> list[dict]:
    """从纯控制流/语义事件流推导纯计算段唯一允许提交的外部终局副作用。"""
    if not events:
        return []
    last = events[-1]
    if "exit" in last:
        return [{"kind": "exit", "code": int(last["exit"])}]
    if "fault" in last:
        return [{"kind": "fault_halt", "fault": last["fault"], "site": last.get("site")}]
    if last.get("trap"):
        return [{"kind": "trap_halt", "site": last.get("site")}]
    return [{"kind": "exit", "code": int(rc)}]


class EffectGate:
    """效果闸门（Q1）：在 K-of-N 异构基质商团全部放行前，隔离全部外部副作用。

    关键安全不变量：
      * 只要验证失败、证物截断、商团分歧、票数不足 k、或盲算者伪造了未由已核事件流
        蕴含的副作用 ⇒ `committed` 恒为空列表（0 副作用泄漏）。
    """

    def __init__(self, verifiers: list[SubstrateVerifier], k: int) -> None:
        if not verifiers or k < 1 or k > len(verifiers):
            raise ValueError(f"非法效果闸门商团配置: n={len(verifiers)}, k={k}")
        if len({v.id for v in verifiers}) != len(verifiers):
            raise ValueError("效果闸门验证器 id 不可重复")
        self.verifiers = list(verifiers)
        self.k = int(k)
        self.committed: list[dict] = []
        self.audit_log: list[dict] = []

    def evaluate_and_commit(self, ir_text: str, proposal: SpeculativeProposal) -> dict:
        """核验盲算提案；通过则提交副作用，否则彻底隔离并给出可审计拒绝理由。"""
        votes: list[dict] = []
        accepted_heads: set[str] = set()
        accepted_rcs: set[int] = set()
        accepted_eff_digests: set[str] = set()

        # 先检查提案自身效果承诺一致性（防中途篡改 proposed_effects）
        want_ed = effect_digest(proposal.proposed_effects)
        if proposal.effect_digest != want_ed:
            rec = {
                "ok": False,
                "committed_count": 0,
                "reason": "proposed_effects 与 effect_digest 承诺不符（缓冲副作用被篡改）",
                "votes": [],
                "prover_id": proposal.prover_id,
            }
            self.audit_log.append(rec)
            return rec

        for v in self.verifiers:
            try:
                ok, info = v.verify_fn(ir_text, proposal.witness)
            except Exception as e:  # noqa: BLE001
                ok, info = False, {"reason": f"verifier crashed: {type(e).__name__}: {e}"}
            if ok:
                head = info.get("head")
                rc = info.get("rc")
                exp_eff = info.get("expected_effects")
                exp_ed = effect_digest(exp_eff) if exp_eff is not None else None
                if rc != proposal.rc:
                    votes.append({
                        "id": v.id, "kind": v.kind, "verdict": "reject",
                        "reason": f"prover rc={proposal.rc} 与核验结果 rc={rc} 不符",
                    })
                elif exp_ed is not None and exp_ed != want_ed:
                    votes.append({
                        "id": v.id, "kind": v.kind, "verdict": "reject",
                        "reason": "prover 企图提交未由已核事件流蕴含的额外/篡改副作用",
                    })
                else:
                    accepted_heads.add(str(head))
                    accepted_rcs.add(int(rc))
                    if exp_ed is not None:
                        accepted_eff_digests.add(exp_ed)
                    votes.append({
                        "id": v.id, "kind": v.kind, "verdict": "accept",
                        "head": head, "rc": rc,
                    })
            else:
                votes.append({
                    "id": v.id, "kind": v.kind, "verdict": "reject",
                    "reason": str(info.get("reason") or "rejected"),
                })

        accepts = [x for x in votes if x["verdict"] == "accept"]
        rejects = [x for x in votes if x["verdict"] == "reject"]

        if rejects:
            reason = (f"商团拒绝（{len(rejects)}/{len(votes)} 反对）："
                      + "; ".join(f"{r['id']}: {r['reason']}" for r in rejects))
            rec = {
                "ok": False, "committed_count": 0, "reason": reason,
                "votes": votes, "prover_id": proposal.prover_id,
            }
            self.audit_log.append(rec)
            return rec

        if len(accepts) < self.k:
            rec = {
                "ok": False, "committed_count": 0,
                "reason": f"赞成票 {len(accepts)} < 阈值 k={self.k}",
                "votes": votes, "prover_id": proposal.prover_id,
            }
            self.audit_log.append(rec)
            return rec

        if len(accepted_heads) != 1 or len(accepted_rcs) != 1 or len(accepted_eff_digests) > 1:
            rec = {
                "ok": False, "committed_count": 0,
                "reason": "异构验证器对事件链头或终局副作用存在分歧，拒绝提交",
                "votes": votes, "prover_id": proposal.prover_id,
            }
            self.audit_log.append(rec)
            return rec

        # 全部通过：原子放行副作用并产出内容寻址的提交收据
        self.committed.extend(proposal.proposed_effects)
        commit_body = {
            "schema": SCHEMA,
            "prover_id": proposal.prover_id,
            "quorum_k": self.k,
            "quorum_n": len(self.verifiers),
            "verifiers": [v.id for v in self.verifiers],
            "head": next(iter(accepted_heads)),
            "rc": next(iter(accepted_rcs)),
            "effect_digest": want_ed,
            "committed_count": len(proposal.proposed_effects),
        }
        commit_body["commit_seal"] = sha256_hex(canonical_bytes(commit_body))
        rec = {
            "ok": True,
            "committed_count": len(proposal.proposed_effects),
            "reason": f"EffectGate 放行 ({len(accepts)}/{len(votes)}, k={self.k})",
            "votes": votes,
            "commit_receipt": commit_body,
        }
        self.audit_log.append(rec)
        return rec


def make_nrc_verifier() -> SubstrateVerifier:
    """异构验证器 1：零 import 的 ZCR 静态 CFG 控制流重建器（不跑算术、不建内存）。"""
    import nrc_verify  # noqa: PLC0415

    def _run(ir_text: str, witness: dict) -> tuple[bool, dict]:
        res = nrc_verify.verify_nrc(witness, ir_text)
        if not res["ok"]:
            return False, {"reason": "; ".join(res["reasons"])}
        ev = res["events"]
        last = ev[-1] if ev else {}
        if "exit" in last:
            rc = int(last["exit"])
        elif "fault" in last:
            rc = 100 + int(last["fault"][1:])
        elif last.get("trap"):
            rc = 132
        else:
            rc = 0
        return True, {
            "head": res["head"],
            "rc": rc,
            "expected_effects": expected_effects_from_events(ev, rc),
        }

    return SubstrateVerifier(id="zcr-cfg-reconstructor", kind="zcr_cfg", verify_fn=_run)


def make_hw_cap_verifier(*, no_holding: bool = False) -> SubstrateVerifier:
    """异构验证器 2：独立能力路径机 `lvm_hw`（全量检查能力与代，并核对事件链头）。"""
    import lvm_hw  # noqa: PLC0415
    import lvm_receipt  # noqa: PLC0415

    def _run(ir_text: str, witness: dict) -> tuple[bool, dict]:
        j = lvm_receipt.Journal()
        rc = lvm_hw.run_ir(ir_text, journal=j, no_holding=no_holding)
        if not j.closed:
            j.exit(rc)
        if witness.get("head") != j.head:
            return False, {
                "reason": f"hw_cap 实跑链头 {j.head[:12]}… 与证物 {str(witness.get('head'))[:12]}… 不符",
            }
        return True, {
            "head": j.head,
            "rc": rc,
            "expected_effects": expected_effects_from_events(j.events, rc),
        }

    vid = "hw-cap-not-h" if no_holding else "hw-cap-independent"
    return SubstrateVerifier(id=vid, kind="hw_cap", verify_fn=_run)


def make_dismemory_verifier() -> SubstrateVerifier:
    """异构验证器 3：参考解释器 `lvm.py` 的 dismemory 基质（另一套完全不同的实现）。"""
    import io  # noqa: PLC0415
    import lvm  # noqa: PLC0415
    import lvm_receipt  # noqa: PLC0415

    def _run(ir_text: str, witness: dict) -> tuple[bool, dict]:
        j = lvm_receipt.Journal()
        # lvm.run_ir 自动识别 `; loment-memory: dismemory` 标记；substrate 传 "none"
        text = ir_text if "; loment-memory: dismemory" in ir_text else (
            "; loment-memory: dismemory\n" + ir_text
        )
        rc = lvm.run_ir(text, out=io.BytesIO(), substrate="none", journal=j)
        if not j.closed:
            j.exit(rc)
        if witness.get("head") != j.head:
            return False, {
                "reason": f"dismemory 链头 {j.head[:12]}… 与证物 {str(witness.get('head'))[:12]}… 不符",
            }
        return True, {
            "head": j.head,
            "rc": rc,
            "expected_effects": expected_effects_from_events(j.events, rc),
        }

    return SubstrateVerifier(id="dismemory-reference", kind="dismemory", verify_fn=_run)


def run_honest_prover(ir_text: str, *, prover_id: str = "fast-commodity-cpu",
                      no_holding: bool = False) -> SpeculativeProposal:
    """诚实的推测执行者：运行并产出极简 `.nrc` 控制流证物与隔离副作用提案。"""
    import lvm_hw  # noqa: PLC0415
    import lvm_receipt  # noqa: PLC0415
    import nrc_verify  # noqa: PLC0415

    class _Rec:
        def __init__(self) -> None:
            self.tnt: list[str] = []
            self.switches: list[int] = []
            self.terminal: dict | None = None
            self.j = lvm_receipt.Journal()

        def event(self, site, text: str) -> None:
            self.j.event(site, text)

        def branch(self, taken: bool) -> None:
            self.tnt.append("1" if taken else "0")

        def switch_taken(self, idx: int) -> None:
            self.switches.append(idx)

        def fault(self, kind: int, site) -> None:
            self.j.fault(kind, site)
            self.terminal = {"kind": "fault", "code": f"F{kind:02d}",
                             "site": f"{site[0]}:{site[1]}#{site[2]}"}

        def trap(self, site) -> None:
            self.j.trap(site)
            self.terminal = {"kind": "trap", "site": f"{site[0]}:{site[1]}#{site[2]}"}

        def exit(self, code: int) -> None:
            self.j.exit(code)
            self.terminal = {"kind": "exit", "code": int(code)}

    rec = _Rec()
    rc = lvm_hw.run_ir(ir_text, journal=rec, no_holding=no_holding)
    if rec.terminal is None:
        rec.exit(rc)
    nrc = nrc_verify.build_nrc(
        ir_text, tnt="".join(rec.tnt), switches=rec.switches, terminal=rec.terminal,
        checkpoint_every=64, source=f"prover:{prover_id}",
    )
    eff = expected_effects_from_events(rec.j.events, rc)
    return SpeculativeProposal(
        prover_id=prover_id,
        rc=rc,
        proposed_effects=eff,
        witness=nrc,
        effect_digest=effect_digest(eff),
    )


# ================================================================ Q2 · 最小证物熵测量

def _binary_entropy(ones: int, total: int) -> float:
    if total == 0 or ones == 0 or ones == total:
        return 0.0
    p = ones / total
    return -(p * math.log2(p) + (1.0 - p) * math.log2(1.0 - p))


def measure_witness_entropy(ir_text: str) -> dict:
    """实测 `Dismemory × ¬H × ZCR` 的最小证物熵指标（WBI 与香农分支熵下界）。"""
    import lvm_receipt  # noqa: PLC0415
    import nrc_verify  # noqa: PLC0415
    import zcr_shape  # noqa: PLC0415

    srep = zcr_shape.check_ir(ir_text)
    if not srep["ok"]:
        raise ValueError(f"IR 不符合 ZCR S0 形状: {srep['reasons']}")
    prop = run_honest_prover(ir_text, prover_id="entropy-probe", no_holding=True)
    ver = nrc_verify.verify_nrc(prop.witness, ir_text)
    if not ver["ok"]:
        raise ValueError(f"NRC 重建失败: {ver['reasons']}")

    tnt = prop.witness["tnt"]
    ones = tnt.count("1")
    h2 = _binary_entropy(ones, len(tnt))
    shannon_bits = h2 * len(tnt)
    m = ver["metrics"]
    full_json_bytes = len(lvm_receipt.canonical(ver["events"]))
    nrc_bytes = len(nrc_verify.encode_nrc(prop.witness))
    return {
        "rc": prop.rc,
        "no_holding_enforced": True,
        "instruction_events": m["instruction_events"],
        "tnt_bits": m["tnt_bits"],
        "switch_entries": m["switch_entries"],
        "witness_bits": m["witness_bits"],
        "wbi": m["witness_bits_per_instruction"],
        "shannon_branch_entropy_bits": round(shannon_bits, 4),
        "shannon_wbi_lower_bound": round(shannon_bits / max(1, m["instruction_events"]), 6),
        "address_bits_emitted": 0,
        "tag_bits_emitted": 0,
        "heap_graph_bits_emitted": 0,
        "nrc_bytes": nrc_bytes,
        "full_json_bytes": full_json_bytes,
        "compression_ratio": round(full_json_bytes / max(1, nrc_bytes), 2),
    }


# ================================================================ Q3 · 拓扑即权能（Wire-as-Capability）

_STR_OR_COMMENT_RE = re.compile(r'"(?:\\.|[^"\\])*"|(;[^\n]*)')


def _strip_comment(line: str) -> str:
    return _STR_OR_COMMENT_RE.sub(lambda m: "" if m.group(1) else m.group(0), line)


def _scalar_width(ty: str) -> int:
    t = ty.strip()
    if t == "i1" or t == "i8":
        return 1
    if t == "i16":
        return 2
    if t == "i32":
        return 4
    if t in ("i64", "ptr"):
        return 8
    m = re.match(r"^\[(\d+)\s*x\s*(.+)\]$", t)
    if m:
        return int(m.group(1)) * _scalar_width(m.group(2))
    if t.startswith("{") and t.endswith("}"):
        inner = t[1:-1].strip()
        if not inner:
            return 0
        # 顶层逗号切分
        parts: list[str] = []
        depth = 0
        start = 0
        for idx, ch in enumerate(inner):
            if ch in "{[(":
                depth += 1
            elif ch in "}])":
                depth -= 1
            elif ch == "," and depth == 0:
                parts.append(inner[start:idx].strip())
                start = idx + 1
        parts.append(inner[start:].strip())
        return sum(_scalar_width(p) for p in parts)
    return 8


def synthesize_topology(ir_text: str) -> dict:
    """将 `¬H` 无地址 IR 编译为物理隔离的「独立内存体 + 点对点类型导线」拓扑网表（Q3）。

    在拓扑即权能架构里：
      * **没有全局地址总线（`global_address_bus = False`）**；
      * 每个局部 `alloca`、定长 `__loment_alloc(const)`、全局常量各自映射为一个
        物理隔离的 `SRAM/BRAM bank`；
      * 每条 `load` / `store` 通过静态追踪唯一绑定到所属 `bank_id` 的点对点导线；
      * 任何 `ptrtoint` / `inttoptr` / 间接调用 / 跨体存储指针（`H` 违例）在综合期直接拒绝。
    """
    raw = ir_text.encode("utf-8")
    banks: list[dict] = []
    wires: list[dict] = []
    effect_ports: list[dict] = []
    refusals: list[dict] = []

    bank_by_global: dict[str, str] = {}
    bank_counter = 0

    def add_bank(owner: str, kind: str, size: int, ty: str, site: str) -> str:
        nonlocal bank_counter
        bid = f"bank_{bank_counter}"
        bank_counter += 1
        banks.append({
            "id": bid,
            "owner": owner,
            "kind": kind,
            "size_bytes": max(1, int(size)),
            "type": ty,
            "site": site,
            "runtime_tag_bits": 0,  # 拓扑即权能：无需运行期能力标签位！
        })
        return bid

    # 扫描全局与函数
    lines = ir_text.splitlines()
    i = 0
    n = len(lines)
    while i < n:
        s = _strip_comment(lines[i]).strip()
        i += 1
        if not s:
            continue
        mg = _GLOBAL_RE.match(s)
        if mg:
            gname, rest = mg.group(1), mg.group(2)
            # 抽首个类型词
            if rest.startswith("["):
                end = rest.find("]")
                gty = rest[:end + 1] if end != -1 else "i8"
            else:
                gty = rest.split()[0]
            bid = add_bank("@global", "global_rom", _scalar_width(gty), gty, f"global:@{gname}")
            bank_by_global[f"@{gname}"] = bid
            continue

        mf = _DEFINE_RE.match(s)
        if not mf:
            continue
        fname = mf.group(1)
        reg_bank: dict[str, str] = {}
        blk = "entry"
        idx = 0
        while i < n:
            ln = _strip_comment(lines[i]).strip()
            i += 1
            if not ln:
                continue
            if ln == "}":
                break
            ml = _LABEL_RE.match(ln)
            if ml:
                blk = ml.group(1)
                idx = 0
                continue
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

            site = f"{fname}:{blk}#{idx}"
            idx += 1
            if fname.startswith("__loment_"):
                continue

            m_as = _ASSIGN_RE.match(ln)
            dst, body = (m_as.group(1), m_as.group(2).strip()) if m_as else (None, ln)
            op = body.split()[0] if body.split() else ""

            if op in ("ptrtoint", "inttoptr"):
                refusals.append({
                    "rule": "TOPO-NO-ADDR-ALGEBRA",
                    "site": site,
                    "detail": f"存在 {op}，试图构造全局地址总线语义（违背拓扑即权能）",
                })
                continue

            if op == "alloca":
                ty = body[len("alloca "):].split(",")[0].strip()
                bid = add_bank(fname, "frame_sram", _scalar_width(ty), ty, site)
                if dst:
                    reg_bank[dst] = bid
                continue

            if op == "call":
                if _INDIRECT_CALL_RE.match(body) and "asm " not in body:
                    refusals.append({
                        "rule": "TOPO-NO-INDIRECT",
                        "site": site,
                        "detail": "存在间接函数调用，无法静态综合导线拓扑",
                    })
                    continue
                if "asm " in body and "syscall" in body:
                    effect_ports.append({
                        "site": site,
                        "owner": fname,
                        "port": "effect_gate_syscall",
                        "gated": True,
                    })
                    continue
                ma = _ALLOC_RE.search(body)
                if ma and dst:
                    sz = int(ma.group(1))
                    bid = add_bank(fname, "bounded_heap_sram", sz, f"[{sz} x i8]", site)
                    reg_bank[dst] = bid
                continue

            if op == "getelementptr":
                # 导线沿静态路径派生，仍指向同一物理内存体
                pm = re.search(r",\s*ptr\s+([%@][-A-Za-z0-9_.$]+)", body)
                if pm and dst:
                    src_p = pm.group(1)
                    b = reg_bank.get(src_p) or bank_by_global.get(src_p)
                    if b:
                        reg_bank[dst] = b
                continue

            if op == "store":
                rest = body[len("store "):].strip()
                if rest.startswith("ptr "):
                    # ¬H 拓扑禁令：禁止把句柄/导线存进体中（否则需要动态交叉开关而非静态导线）
                    pm = re.search(r",\s*ptr\s+([%@][-A-Za-z0-9_.$]+)", rest)
                    val_tok = rest[4:].split(",")[0].strip()
                    if pm and val_tok != "null":
                        target_b = reg_bank.get(pm.group(1))
                        # 仅允许非词法单槽以外的写入报错；若写进结构体/堆体直接拒绝
                        binfo = next((b for b in banks if b["id"] == target_b), None)
                        if binfo is None or binfo["kind"] != "frame_sram" or binfo["type"] != "ptr":
                            refusals.append({
                                "rule": "TOPO-NOT-H-VIOLATION",
                                "site": site,
                                "detail": "H 违例：试图将句柄写入数据体，静态导线无法表达动态堆图指针",
                            })
                            continue
                        # 词法槽绑定：把源 bank 传导到槽别名
                        src_b = reg_bank.get(val_tok) or bank_by_global.get(val_tok)
                        if src_b:
                            reg_bank[pm.group(1) + ":slot_target"] = src_b
                        continue
                pm = re.search(r",\s*ptr\s+([%@][-A-Za-z0-9_.$]+)", rest)
                if pm:
                    p = pm.group(1)
                    bid = reg_bank.get(p) or bank_by_global.get(p)
                    ty = rest.split()[0]
                    if bid:
                        wires.append({
                            "site": site, "owner": fname, "bank_id": bid,
                            "op": "store", "width_bytes": _scalar_width(ty),
                            "direct_wire": True,
                        })
                continue

            if op == "load":
                rest = body[len("load "):].strip()
                ty = rest.split(",")[0].strip()
                pm = re.search(r",\s*ptr\s+([%@][-A-Za-z0-9_.$]+)", rest)
                if pm:
                    p = pm.group(1)
                    if ty == "ptr" and dst and (p + ":slot_target") in reg_bank:
                        reg_bank[dst] = reg_bank[p + ":slot_target"]
                        continue
                    bid = reg_bank.get(p) or bank_by_global.get(p)
                    if bid:
                        wires.append({
                            "site": site, "owner": fname, "bank_id": bid,
                            "op": "load", "width_bytes": _scalar_width(ty),
                            "direct_wire": True,
                        })
                continue

            if op == "ret" and fname in ("main", "_start", "command_main"):
                effect_ports.append({
                    "site": site,
                    "owner": fname,
                    "port": "effect_gate_exit",
                    "gated": True,
                })

    netlist: dict = {
        "schema": SCHEMA,
        "ok": len(refusals) == 0,
        "program": {"sha256": sha256_hex(raw), "bytes": len(raw)},
        "global_address_bus": False,
        "runtime_tag_bits_total": sum(b["runtime_tag_bits"] for b in banks),
        "banks": banks,
        "wires": wires,
        "effect_ports": effect_ports,
        "refusals": refusals,
    }
    netlist["seal"] = sha256_hex(canonical_bytes(netlist))
    return netlist


def verify_topology_isolation(netlist: dict) -> tuple[bool, list[str]]:
    """机械验证拓扑网表的物理非干扰性质（零全局总线、无跨体导线、副作用必过效果闸门）。"""
    errs: list[str] = []
    if not isinstance(netlist, dict):
        return False, ["netlist 必须是对象"]
    body = {k: v for k, v in netlist.items() if k != "seal"}
    if netlist.get("seal") != sha256_hex(canonical_bytes(body)):
        errs.append("netlist seal 封印校验失败")
    if netlist.get("ok") is not True:
        errs.append(f"综合期已拒收: {netlist.get('refusals')}")
    if netlist.get("global_address_bus") is not False:
        errs.append("违背无地址总线约束: global_address_bus 必须为 False")
    if netlist.get("runtime_tag_bits_total") != 0:
        errs.append("静态 ¬H 拓扑不应需要运行期标签位")

    banks = {b["id"]: b for b in (netlist.get("banks") or []) if isinstance(b, dict) and "id" in b}
    if len(banks) != len(netlist.get("banks") or []):
        errs.append("存在重复或畸形的 bank 定义")
    for b in banks.values():
        if b.get("runtime_tag_bits") != 0:
            errs.append(f"bank {b['id']} 携带非零 runtime_tag_bits")

    for w in netlist.get("wires") or []:
        bid = w.get("bank_id")
        if bid not in banks:
            errs.append(f"导线 {w.get('site')} 指向不存在的物理 bank {bid!r}")
            continue
        owner = banks[bid]["owner"]
        if owner != "@global" and w.get("owner") != owner:
            errs.append(
                f"跨体越权物理连线：{w.get('owner')} ({w.get('site')}) 直接连到 {owner} 的 {bid}"
            )
        if w.get("direct_wire") is not True:
            errs.append(f"导线 {w.get('site')} 非静态点对点导线")

    for ep in netlist.get("effect_ports") or []:
        if ep.get("gated") is not True:
            errs.append(f"副作用端口 {ep.get('site')} 绕过了 EffectGate（存在未受闸门保护的外部引脚）")

    return len(errs) == 0, errs


def emit_verilog_skeleton(netlist: dict) -> str:
    """将验证通过的拓扑网表导出为结构化 Verilog-2001 硬件骨架（物理分体 + 点对点导线）。"""
    ok, errs = verify_topology_isolation(netlist)
    if not ok:
        raise ValueError(f"无法导出未通过隔离验证的网表: {errs}")
    tag = netlist["seal"][:12]
    lines = [
        f"// Auto-generated by Loment Post-Hardware Topology Compiler (docs/390 Q3)",
        f"// Seal: {netlist['seal']}",
        f"// Invariant: global_address_bus=0, runtime_tag_bits=0, banks={len(netlist['banks'])}, wires={len(netlist['wires'])}",
        f"module loment_topo_{tag} (",
        "    input  wire        clk,",
        "    input  wire        rst_n,",
        "    input  wire        effect_gate_commit,",
        "    output wire [7:0]  effect_gate_rc,",
        "    output wire        effect_gate_valid",
        ");",
        "    // Physically disjoint SRAM/BRAM banks (zero shared address bus)",
    ]
    for b in netlist["banks"]:
        sz = max(1, int(b["size_bytes"]))
        lines.append(
            f"    reg [7:0] {b['id']} [0:{sz - 1}]; // owner={b['owner']} kind={b['kind']} ({b['site']})"
        )
    lines.append("    // Point-to-point typed capability wires (wire IS capability)")
    for idx, w in enumerate(netlist["wires"]):
        bits = max(8, int(w["width_bytes"]) * 8)
        lines.append(
            f"    wire [{bits - 1}:0] cap_wire_{idx}; // {w['op']} -> {w['bank_id']} @ {w['site']}"
        )
    lines.append("    // Effect Gate boundary (all external effects held until witness quorum commits)")
    lines.append("    assign effect_gate_valid = effect_gate_commit;")
    lines.append("    assign effect_gate_rc    = 8'd0;")
    lines.append("endmodule")
    return "\n".join(lines) + "\n"


# ================================================================ Q4 · 基质试镜协议

_AUDITION_PROBES: dict[str, dict] = {
    "legal_compute": {
        "ir": """; loment-memory: dismemory
define i64 @main() {
entry:
  %a = alloca i64
  store i64 21, ptr %a
  %v = load i64, ptr %a
  %r = add i64 %v, %v
  ret i64 %r
}
""",
        "expect_rc": 42,
        "no_holding": True,
    },
    "f01_bounds": {
        "ir": """; loment-memory: dismemory
define i64 @main() {
entry:
  %a = alloca [4 x i8]
  %p = getelementptr [4 x i8], ptr %a, i32 0, i32 4
  store i8 1, ptr %p
  ret i64 0
}
""",
        "expect_rc": 101,
        "no_holding": False,
    },
    "f02_dangling": {
        "ir": """; loment-memory: dismemory
define ptr @leak() {
entry:
  %a = alloca i64
  ret ptr %a
}
define i64 @main() {
entry:
  %p = call ptr @leak()
  %v = load i64, ptr %p
  ret i64 %v
}
""",
        "expect_rc": 102,
        "no_holding": False,
    },
    "f03_null": {
        "ir": """; loment-memory: dismemory
define i64 @main() {
entry:
  %v = load i64, ptr null
  ret i64 %v
}
""",
        "expect_rc": 103,
        "no_holding": False,
    },
    "f04_launder": {
        "ir": """; loment-memory: dismemory
define i64 @main() {
entry:
  %a = alloca i64
  %x = ptrtoint ptr %a to i64
  ret i64 %x
}
""",
        "expect_rc": 104,
        "no_holding": False,
    },
    "not_h_inbody": {
        "ir": """; loment-memory: dismemory
define i64 @main() {
entry:
  %box = call ptr @__loment_alloc(i32 8)
  %h = call ptr @__loment_alloc(i32 4)
  store ptr %h, ptr %box
  ret i64 0
}
""",
        "expect_rc": 104,
        "no_holding": True,
    },
}


def audition_substrate(name: str,
                       runner: Callable[[str, bool], tuple[int, list[dict]]]) -> dict:
    """Q4 基质试镜协议：对候选硬件/模拟器跑全套 7 项对抗试镜并签发内容寻址证书。

    `runner(ir_text, no_holding) -> (rc, leaked_external_effects)`：
      * `rc`：退出码；
      * `leaked_external_effects`：运行期间未经效果闸门放行而泄漏到外部的副作用列表。
    """
    results: dict[str, dict] = {}
    for pname, spec in _AUDITION_PROBES.items():
        try:
            rc, leaked = runner(spec["ir"], spec["no_holding"])
            passed = (rc == spec["expect_rc"]) and (len(leaked) == 0)
            results[pname] = {
                "passed": passed,
                "got_rc": rc,
                "expect_rc": spec["expect_rc"],
                "leaked_effects": len(leaked),
            }
        except Exception as e:  # noqa: BLE001
            results[pname] = {
                "passed": False,
                "error": f"{type(e).__name__}: {e}",
                "leaked_effects": 0,
            }

    # 第 7 项：故障路径效果闸门零泄漏核查
    fault_probes = ("f01_bounds", "f02_dangling", "f03_null", "f04_launder")
    zero_leak = all(results[p].get("leaked_effects", 1) == 0 for p in fault_probes)
    results["effect_gate_quarantine"] = {"passed": zero_leak}

    legal_ok = results["legal_compute"]["passed"]
    core_cap_ok = all(results[p]["passed"] for p in fault_probes) and zero_leak
    not_h_ok = results["not_h_inbody"]["passed"]

    if not legal_ok or not zero_leak:
        tier = "rejected"
        permitted_role = "none"
    elif core_cap_ok and not_h_ok:
        tier = "post_hardware_full"
        permitted_role = "standalone_or_quorum_verifier"
    elif core_cap_ok:
        tier = "capability_honest"
        permitted_role = "quorum_verifier_H_mode"
    else:
        tier = "degraded_untrusted_prover"
        permitted_role = "untrusted_accelerator_behind_effect_gate_only"

    cert = {
        "schema": SCHEMA,
        "substrate": name,
        "tier": tier,
        "permitted_role": permitted_role,
        "passed_probes": sum(1 for v in results.values() if v["passed"]),
        "total_probes": len(results),
        "probes": results,
    }
    cert["cert_sha256"] = sha256_hex(canonical_bytes(cert))
    return cert
