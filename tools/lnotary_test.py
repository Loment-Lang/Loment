#!/usr/bin/env python3
"""lnotary_test.py — LNotary 独立验证器的判据（`docs/358` §4.2 / `docs/370`）。

LNotary（Loment Notary，产物公证人）是**产物侧**的审计器：只读 Potato 与旁挂，
不 import 编译器、不 import `loment.lspe`、不 import `potato`。
它不产出证据，只核对产物里已经写下的账。

`lnotary_true` 是一个**用户开关**（`set choose` 定义）：编译器把它记进
`switches`，所以 LNotary 不需要改自举编译器或种子。

每条判据都先红：在 `loment/lnotary/verify.py` 不存在时，本文件整体失败。
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOMENTC = ROOT / "tools" / "lomentc.py"
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "loment"))

import loment_suite  # noqa: E402


def _compile(src_text: str, name: str, tmp: Path) -> dict:
    src = tmp / f"{name}.lomt"
    src.write_text(src_text, encoding="utf-8")
    out = tmp / f"{name}.potato.json"
    r = subprocess.run(
        [sys.executable, str(LOMENTC), str(src), "--emit-potato", str(out)],
        cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8",
    )
    if r.returncode != 0:
        raise AssertionError(r.stdout + r.stderr)
    return json.loads(out.read_text(encoding="utf-8"))


class LNotaryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = Path(tempfile.mkdtemp(prefix="lnotary-"))
        cls.plain = _compile(
            "module plain\nchoose lvm\n\n"
            "fn _start() {\n    syscall4(60, 0, 0, 0);\n}\n",
            "plain", cls.tmp,
        )
        cls.claimed = _compile(
            "module claimed\nchoose lvm\n"
            "set choose lnotary_true {\n}\n"
            "choose lnotary_true\n\n"
            "fn _start() {\n    syscall4(60, 0, 0, 0);\n}\n",
            "claimed", cls.tmp,
        )

    def _verify(self, doc: dict):
        from lnotary import verify

        return verify.verify_potato(doc)

    # A · 真实产物被接受
    def test_accepts_a_real_v23_potato(self) -> None:
        v = self._verify(self.plain)
        self.assertTrue(v.ok, v.errors)
        self.assertGreaterEqual(v.version, 20)

    # A' · 没有 `choose lvm`（旧拼写 `choose vm`）就不启用（用户 2026-11-21）
    def test_refuses_a_no_vm_artifact(self) -> None:
        from lnotary import lawspace

        novm = _compile(
            "module novm\n\nfn main() -> i32 {\n    return 0;\n}\n",
            "novm", self.tmp,
        )
        v = self._verify(novm)
        self.assertFalse(v.ok)
        self.assertTrue(any(e.code == "LNT-VM" for e in v.errors), v.errors)
        with self.assertRaises(ValueError):
            lawspace.derive_lawspace(
                novm, (self.tmp / "novm.potato.json").read_bytes())

    # B · `lnotary_true` 是用户开关，且进产物
    def test_low_true_is_recorded_as_a_user_switch(self) -> None:
        names = {s.get("name") for s in self.claimed.get("switches", [])}
        self.assertIn("lnotary_true", names)
        v = self._verify(self.claimed)
        self.assertTrue(v.ok, v.errors)
        self.assertIn("lnotary_true", v.claimed_switches)

    # C · 索引与字段打架
    def test_rejects_systems_cost_disagreement(self) -> None:
        doc = json.loads(json.dumps(self.plain))
        doc["systems"]["lms"]["cost"]["levels"] = 3
        v = self._verify(doc)
        self.assertFalse(v.ok)
        self.assertTrue(any(e.code.startswith("LNT-SYS") for e in v.errors), v.errors)

    # D · 回收台账的自洽
    def test_rejects_gc_ladder_sum_mismatch(self) -> None:
        doc = json.loads(json.dumps(self.plain))
        doc["gc_ladder"]["total_sites"] = int(doc["gc_ladder"]["total_sites"]) + 1
        v = self._verify(doc)
        self.assertFalse(v.ok)
        self.assertTrue(any(e.code.startswith("LNT-GC") for e in v.errors), v.errors)

    # E · no_runtime 与有状态的级不能同时成立
    def test_rejects_stateful_level_under_no_runtime(self) -> None:
        doc = json.loads(json.dumps(self.plain))
        self.assertEqual(doc.get("runtime"), "no_runtime")
        doc["lms_budgets"]["lms_manage"] = "state"
        v = self._verify(doc)
        self.assertFalse(v.ok)
        self.assertTrue(any(e.code.startswith("LNT-RT") for e in v.errors), v.errors)

    # F · 少一个系统
    def test_rejects_missing_system(self) -> None:
        doc = json.loads(json.dumps(self.plain))
        del doc["systems"]["lspe"]
        v = self._verify(doc)
        self.assertFalse(v.ok)
        self.assertTrue(any(e.code.startswith("LNT-SYS") for e in v.errors), v.errors)

    # G · 零 import：公证人不能把被公证的一侧拉进来
    def test_verifier_imports_nothing_from_the_toolchain(self) -> None:
        code = (
            "import sys\n"
            f"sys.path.insert(0, {str(ROOT / 'loment')!r})\n"
            "import lnotary.verify\n"
            "bad = [m for m in ('lomentc', 'potato', 'potato_from', 'lspe')\n"
            "       if m in sys.modules]\n"
            "print(','.join(bad))\n"
        )
        r = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT),
                           capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "", f"公证人把工具链拉进来了: {r.stdout.strip()}")

    # H · 版本不认识就拒
    def test_rejects_unknown_potato_version(self) -> None:
        doc = json.loads(json.dumps(self.plain))
        doc["potato"] = "v999"
        v = self._verify(doc)
        self.assertFalse(v.ok)
        self.assertTrue(any(e.code == "LNT-VER" for e in v.errors), v.errors)

    # ---- V1 · 法域旁挂与封印（docs/370 §6） --------------------------------

    def _bytes(self, name: str) -> bytes:
        return (self.tmp / f"{name}.potato.json").read_bytes()

    def _derive(self, doc: dict, name: str) -> dict:
        from lnotary import lawspace

        return lawspace.derive_lawspace(doc, self._bytes(name))

    # I · 派生是确定的
    def test_lawspace_seal_is_deterministic(self) -> None:
        a = self._derive(self.plain, "plain")
        b = self._derive(self.plain, "plain")
        self.assertEqual(a, b)
        self.assertEqual(a["seal"], b["seal"])

    # J · 自产旁挂被接受
    def test_lawspace_accepts_its_own_artifact(self) -> None:
        from lnotary import lawspace

        side = self._derive(self.plain, "plain")
        self.assertEqual(lawspace.verify_lawspace(
            self.plain, side, self._bytes("plain")), [])

    # K · 改一条规律
    def test_tampered_law_is_rejected(self) -> None:
        from lnotary import lawspace

        side = self._derive(self.plain, "plain")
        side["laws"][0]["declared"] = "runtime"
        errs = lawspace.verify_lawspace(self.plain, side, self._bytes("plain"))
        self.assertTrue(any(e.code == "LNT-LAW" for e in errs), errs)

    # L · 改封印
    def test_tampered_seal_is_rejected(self) -> None:
        from lnotary import lawspace

        side = self._derive(self.plain, "plain")
        side["seal"] = "0" * 64
        errs = lawspace.verify_lawspace(self.plain, side, self._bytes("plain"))
        self.assertTrue(any(e.code == "LNT-SEAL" for e in errs), errs)

    # M · 旁挂绑的是产物字节
    def test_artifact_bytes_bind_the_seal(self) -> None:
        from lnotary import lawspace

        side = self._derive(self.plain, "plain")
        errs = lawspace.verify_lawspace(self.plain, side, b"not the artifact")
        self.assertTrue(any(e.code == "LNT-ART" for e in errs), errs)

    # N · 维度表与产物打架
    def test_dims_mismatch_is_rejected(self) -> None:
        from lnotary import lawspace

        side = self._derive(self.plain, "plain")
        side["dims"]["runtime"] = "runtime"
        errs = lawspace.verify_lawspace(self.plain, side, self._bytes("plain"))
        self.assertTrue(any(e.code == "LNT-DIMS" for e in errs), errs)

    # O · 声明了公证就必须给旁挂
    def test_claimed_artifact_requires_a_seal(self) -> None:
        r = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "loment.py"),
             "lnotary", "verify", str(self.tmp / "claimed.potato.json")],
            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("LNT-CLAIM", r.stderr)

    # P · CLI 的 seal -> verify 往返
    def test_cli_seal_and_verify_round_trip(self) -> None:
        out = self.tmp / "plain.lawspace.json"
        r = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "loment.py"),
             "lnotary", "seal", str(self.tmp / "plain.potato.json"),
             "--out", str(out)],
            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r2 = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "loment.py"),
             "lnotary", "verify", str(self.tmp / "plain.potato.json"),
             "--seal", str(out)],
            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        self.assertIn("lawspace", r2.stdout)


    # ---- V2 · 站点表（docs/363） ------------------------------------------

    _SITES_SRC = (
        "module s\nchoose lvm\nchoose runtime\n\n"
        "fn _start() {\n"
        "    let p: ptr = alloc(4);\n"
        "    let x: u32 = load8(p, 4);\n"
        "    syscall4(60, 0, 0, 0);\n"
        "}\n")

    def _table_for(self, text: str, name: str) -> tuple[dict, dict]:
        src = self.tmp / f"{name}.lomt"
        src.write_text(text, encoding="utf-8")
        r = subprocess.run([sys.executable, str(ROOT / "tools" / "lomentc.py"),
                            str(src), "--print", "llvm"],
                           cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        ir = self.tmp / f"{name}.ll"
        ir.write_text(r.stdout, encoding="utf-8")
        out = self.tmp / f"{name}.sites.json"
        r = subprocess.run([sys.executable, str(ROOT / "tools" / "lms_sites.py"),
                            str(ir), "--out", str(out)],
                           cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(out.read_text(encoding="utf-8")), _compile(text, f"{name}_doc", self.tmp)

    def _site_table(self) -> dict:
        return self._table_for(self._SITES_SRC, "sites")[0]

    @staticmethod
    def _reseal(table: dict) -> None:
        """改完字段重算封印 —— 让反例红在**它该红的那条规则**上，而不是红在封印。"""
        from lnotary import sites

        body = {k: v for k, v in table.items() if k != "seal"}
        table["seal"] = sites.sha256_hex(sites.canonical_bytes(body))

    # Q · 真站点表被接受
    def test_site_table_is_accepted(self) -> None:
        from lnotary import sites

        table = self._site_table()
        self.assertEqual(sites.verify_sites(table), [])
        self.assertGreaterEqual(table["counts"]["sites"], 1)

    # R · 改等级
    def test_tampered_site_grade_is_rejected(self) -> None:
        from lnotary import sites

        table = self._site_table()
        table["sites"][0]["grade"] = "bogus"
        errs = sites.verify_sites(table)
        self.assertTrue(any(e.code == "LNT-SITES" for e in errs), errs)

    # S · 旁挂绑站点表
    def test_lawspace_binds_site_table(self) -> None:
        from lnotary import lawspace

        table, doc = self._table_for(self._SITES_SRC, "sites")
        side = lawspace.derive_lawspace(doc, self._bytes("sites_doc"), table)
        self.assertIn("sites", side)
        self.assertEqual(lawspace.verify_lawspace(
            doc, side, self._bytes("sites_doc"), table), [])

    # T · 换一张站点表
    def test_lawspace_rejects_a_different_site_table(self) -> None:
        from lnotary import lawspace

        table, doc = self._table_for(self._SITES_SRC, "sites")
        side = lawspace.derive_lawspace(doc, self._bytes("sites_doc"), table)
        other = json.loads(json.dumps(table))
        other["seal"] = "0" * 64
        errs = lawspace.verify_lawspace(doc, side, self._bytes("sites_doc"), other)
        self.assertTrue(any(e.code == "LNT-LS" for e in errs), errs)

    # U · 站点表自己的封印
    def test_site_table_seal_tamper_is_rejected(self) -> None:
        from lnotary import sites

        table = self._site_table()
        table["seal"] = "0" * 64
        errs = sites.verify_sites(table)
        self.assertTrue(any(e.code == "LNT-SEAL" for e in errs), errs)

    # ---- V3 · fault 账（docs/370 §6） --------------------------------------

    _G1 = ("module {name}\nchoose lvm\nchoose runtime\n{switches}\n"
           "fn _start() {{\n"
           "    let p: ptr = alloc(4);\n"
           "    let x: u32 = load8(p, 4);\n"
           "    syscall4(60, 0, 0, 0);\n"
           "}}\n")

    def _g1(self, name: str, switches: str = "") -> tuple[dict, dict]:
        return self._table_for(self._G1.format(name=name, switches=switches), name)

    @staticmethod
    def _checked_site(table: dict) -> dict:
        for s in table["sites"]:
            if s["grade"] == "checked":
                return s
        raise AssertionError(f"没有 checked 站点：{table['sites']}")

    # AH · 坏块的出口是**读出来的**：默认 skip / 关拒绝器 abort / 盘古 fault
    def test_site_edges_are_read_from_the_ir(self) -> None:
        skip_t, _ = self._g1("e_skip")
        abort_t, _ = self._g1("e_abort", "choose close lms_reject")
        fault_t, _ = self._g1("e_fault",
                              "set choose lms_pangu_true {\n}\nchoose lms_pangu_true")
        s = self._checked_site(skip_t)
        self.assertEqual(s.get("edge"), "skip", s)
        self.assertNotIn("fault", s)
        s = self._checked_site(abort_t)
        self.assertEqual(s.get("edge"), "abort", s)
        self.assertNotIn("fault", s)
        s = self._checked_site(fault_t)
        self.assertEqual(s.get("edge"), "fault", s)
        self.assertEqual(s.get("fault"), "F01", s)

    # AI · fault 账与产物开关一致；改一边就红
    def test_fault_coverage_matches_the_artifact(self) -> None:
        from lnotary import sites

        for name, sw in (("c_skip", ""),
                         ("c_abort", "choose close lms_reject"),
                         ("c_fault",
                          "set choose lms_pangu_true {\n}\nchoose lms_pangu_true")):
            table, doc = self._g1(name, sw)
            self.assertEqual(sites.verify_fault_coverage(table, doc), [], name)
            tampered = json.loads(json.dumps(table))
            site = self._checked_site(tampered)
            site["edge"] = "abort" if site["edge"] != "abort" else "skip"
            errs = sites.verify_fault_coverage(tampered, doc)
            self.assertTrue(any(e.code == "LNT-FAULT" for e in errs), (name, errs))

    # AJ · 说有 checked 站点，产物却把 guard 关了 ⇒ 红
    def test_checked_sites_require_guard(self) -> None:
        from lnotary import sites

        table, doc = self._g1("c_guard")
        doc["lms_levels"]["lms_guard"] = False
        errs = sites.verify_fault_coverage(table, doc)
        self.assertTrue(any(e.code == "LNT-FAULT" for e in errs), errs)

    # ---- AK · 原生验证器（`loment/tools/lomlnotary.lomt`）------------------
    #
    # **这是 LNotary 的第二个实现**：同一批 JSON，Python 侧与 Loment 侧各自给判决。
    # 它是"只信产物"的那一半 —— 公证人本身也是一件 Loment 产物。
    # **由种子构建**（seed → stage1 → IR → lomelf），不是由参考实现构建：
    # 最初一版里 `fn` / `guard` 被当成变量名，自举侧拒收；改名后两边都过得去。
    # 比的是**接受/拒绝逐条一致**；文案与错误条数留在 Python 侧
    # （与 `lompotato` 的孪生同一条纪律）。

    def _native_exe(self) -> Path:
        import loment_dist
        import lomelf

        twin = ROOT / "loment" / "tools" / "lomlnotary.lomt"
        stage1 = loment_dist.build_stage1()
        ir = loment_dist.emit_ir(stage1, str(twin), ".").read_text(encoding="utf-8")
        exe = self.tmp / ("lomlnotary.exe" if sys.platform == "win32" else "lomlnotary")
        exe.write_bytes((lomelf.compile_pe(ir) if sys.platform == "win32"
                         else lomelf.compile_ll(ir))[0])
        exe.chmod(0o755)
        return exe

    @staticmethod
    def _py_ok(doc: dict, table: dict | None) -> bool:
        from lnotary import sites, verify

        if not verify.verify_potato(doc).ok:
            return False
        if table is not None:
            if sites.verify_sites(table):
                return False
            if sites.verify_fault_coverage(table, doc):
                return False
        return True

    def test_native_verifier_matches_python(self) -> None:
        exe = self._native_exe()
        table, doc = self._table_for(self._SITES_SRC, "native")

        def clone(x):
            return json.loads(json.dumps(x))

        cases: list[tuple[str, dict, dict | None]] = [
            ("valid", clone(doc), clone(table)),
            ("valid-nosites", clone(doc), None),
        ]
        d = clone(doc)
        d["potato"] = "v999"
        cases.append(("version", d, clone(table)))
        d = clone(doc)
        d.pop("lvm", None)
        d.pop("vm", None)
        cases.append(("no-lvm", d, clone(table)))
        d = clone(doc)
        d["lms_levels"]["lms_guard"] = False
        d["systems"]["lms"]["cost"]["levels"] = 6
        cases.append(("guard-off", d, clone(table)))
        d = clone(doc)
        d["systems"]["gc"]["cost"]["sites"] += 1
        cases.append(("cost", d, clone(table)))
        d = clone(doc)
        d["gc_ladder"]["total_sites"] += 1
        cases.append(("ladder", d, clone(table)))
        d = clone(doc)
        d["lms_budgets"]["lms_guard"] = "bogus"
        cases.append(("budget", d, clone(table)))
        d = clone(doc)
        d["switches"] = [{"name": "lms_pangu_true", "on": True},
                         {"name": "lms_pangu_true", "on": True}]
        cases.append(("switch-dup", d, clone(table)))
        t = clone(table)
        checked = next(s for s in t["sites"] if s["grade"] == "checked")
        checked["edge"] = "abort"
        cases.append(("edge", clone(doc), t))
        t = clone(table)
        t["schema"] = 1
        cases.append(("schema", clone(doc), t))
        t = clone(table)
        # `docs/385`：接受范围是 {2,3}。降代必须**重算封印** —— 否则拒的理由是
        # `LNT-SEAL` 而不是格式，这一格就测不到范围（原生不重算封印，会分叉）。
        t["schema"] = 2
        from lnotary import sites as _sites
        t["seal"] = _sites.sha256_hex(
            _sites.canonical_bytes({k: v for k, v in t.items() if k != "seal"}))
        cases.append(("schema-old", clone(doc), t))
        t = clone(table)
        t["schema"] = 4
        cases.append(("schema-future", clone(doc), t))
        t = clone(table)
        t["counts"]["sites"] += 1
        cases.append(("counts", clone(doc), t))

        for name, d, t in cases:
            pp = self.tmp / f"n-{name}.potato.json"
            pp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
            args = [str(exe), str(pp)]
            if t is not None:
                tp = self.tmp / f"n-{name}.sites.json"
                tp.write_text(json.dumps(t, ensure_ascii=False), encoding="utf-8")
                args += ["--sites", str(tp)]
            r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8")
            native_ok = r.returncode == 0
            self.assertEqual(
                native_ok, self._py_ok(d, t),
                f"{name}: Python={self._py_ok(d, t)} 原生={native_ok} "
                f"rc={r.returncode} out={r.stdout!r} err={r.stderr!r}")


    # ---- V5 · 同产物派生链（docs/370 §6） ----------------------------------

    _SEAL = "a" * 64
    _GEN = {"mode": "same_artifact", "max_depth": 4,
            "max_children": 8, "max_total": 32}

    # V · 根的和绑（封印，初始授权）
    def test_root_universe_binds_seal_and_grant(self) -> None:
        from lnotary import derive

        u = derive.root_universe(self._SEAL, ["file_read"], {"heap": 100})
        self.assertEqual(u["depth"], 0)
        self.assertEqual(u["sum"], derive.root_sum(
            self._SEAL, ["file_read"], {"heap": 100}))
        bad = json.loads(json.dumps(u))
        bad["caps"] = ["file_read", "net"]
        errs = derive.verify_forest(self._SEAL, self._GEN, [bad])
        self.assertTrue(any(e.code == "LNT-SUM" for e in errs), errs)

    # W · 子 caps ⊆ 父
    def test_cap_escalation_is_rejected(self) -> None:
        from lnotary import derive

        root = derive.root_universe(self._SEAL, ["read"], {"heap": 10})
        with self.assertRaises(ValueError):
            derive.derive_universe(root, ["read", "write"], {"heap": 10}, self._GEN)
        child = derive.derive_universe(root, ["read"], {"heap": 5}, self._GEN)
        self.assertEqual(derive.verify_forest(
            self._SEAL, self._GEN, [root, child]), [])
        bad = json.loads(json.dumps(child))
        bad["caps"] = ["read", "write"]
        errs = derive.verify_forest(self._SEAL, self._GEN, [root, bad])
        self.assertTrue(any(e.code == "LNT-CAP" for e in errs), errs)

    # X · 子预算 ≤ 父（且不许新增资源）
    def test_budget_escalation_is_rejected(self) -> None:
        from lnotary import derive

        root = derive.root_universe(self._SEAL, ["read"], {"heap": 10})
        with self.assertRaises(ValueError):
            derive.derive_universe(root, ["read"], {"heap": 11}, self._GEN)
        with self.assertRaises(ValueError):
            derive.derive_universe(root, ["read"], {"steps": 1}, self._GEN)
        child = derive.derive_universe(root, ["read"], {"heap": 5}, self._GEN)
        bad = json.loads(json.dumps(child))
        bad["budget"] = {"heap": 11}
        errs = derive.verify_forest(self._SEAL, self._GEN, [root, bad])
        self.assertTrue(any(e.code == "LNT-BUD" for e in errs), errs)

    # Y · 深度 / 子数 / 总数
    def test_depth_and_tree_limits(self) -> None:
        from lnotary import derive

        g = {"mode": "same_artifact", "max_depth": 1,
             "max_children": 1, "max_total": 2}
        root = derive.root_universe(self._SEAL, ["read"], {"heap": 10})
        c1 = derive.derive_universe(root, ["read"], {"heap": 9}, g)
        with self.assertRaises(ValueError):
            derive.derive_universe(c1, ["read"], {"heap": 8}, g)
        c2 = derive.derive_universe(root, ["read"], {"heap": 8}, g)
        errs = derive.verify_forest(self._SEAL, g, [root, c1, c2])
        self.assertTrue(any(e.code == "LNT-TREE" for e in errs), errs)

    # Z · 子的 sum 与环
    def test_child_sum_and_cycle_are_rejected(self) -> None:
        from lnotary import derive

        root = derive.root_universe(self._SEAL, ["read"], {"heap": 10})
        child = derive.derive_universe(root, ["read"], {"heap": 5}, self._GEN)
        bad = json.loads(json.dumps(child))
        bad["sum"] = "0" * 64
        errs = derive.verify_forest(self._SEAL, self._GEN, [root, bad])
        self.assertTrue(any(e.code == "LNT-SUM" for e in errs), errs)
        a = {"schema": 1, "id": "a", "parent": "b", "seal": self._SEAL,
             "caps": ["read"], "budget": {"heap": 1}, "depth": 1,
             "sum": "1" * 64}
        b = {"schema": 1, "id": "b", "parent": "a", "seal": self._SEAL,
             "caps": ["read"], "budget": {"heap": 1}, "depth": 1,
             "sum": "2" * 64}
        errs = derive.verify_forest(self._SEAL, self._GEN, [root, a, b])
        self.assertTrue(any(e.code == "LNT-CYCLE" for e in errs), errs)

    # AA · 旁挂的 genesis
    def test_lawspace_genesis_defaults_and_mode(self) -> None:
        from lnotary import lawspace

        side = lawspace.derive_lawspace(self.plain, self._bytes("plain"))
        self.assertEqual(side["genesis"]["mode"], "same_artifact")
        self.assertEqual(lawspace.verify_lawspace(
            self.plain, side, self._bytes("plain")), [])
        bad = json.loads(json.dumps(side))
        bad["genesis"]["mode"] = "open_world"
        errs = lawspace.verify_lawspace(self.plain, bad, self._bytes("plain"))
        self.assertTrue(any(e.code == "LNT-GEN" for e in errs), errs)

    # AB · CLI：seal -> derive 根 -> derive 子 -> verify --universes
    def test_cli_derive_round_trip(self) -> None:
        import json as _json

        law = self.tmp / "plain.lawspace.json"
        root = self.tmp / "root.universe.json"
        child = self.tmp / "child.universe.json"
        forest = self.tmp / "forest.json"
        lum = str(ROOT / "tools" / "loment.py")

        def run(*args):
            return subprocess.run([sys.executable, lum, *args], cwd=str(ROOT),
                                  capture_output=True, text=True, encoding="utf-8")

        r = run("lnotary", "seal", str(self.tmp / "plain.potato.json"), "--out", str(law))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = run("lnotary", "derive", str(law), "--caps", "read", "--heap", "100",
                "--out", str(root))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = run("lnotary", "derive", str(law), "--parent", str(root),
                "--caps", "read", "--heap", "50", "--out", str(child))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        forest.write_text(_json.dumps([
            _json.loads(root.read_text(encoding="utf-8")),
            _json.loads(child.read_text(encoding="utf-8")),
        ]), encoding="utf-8")
        r = run("lnotary", "verify", str(self.tmp / "plain.potato.json"),
                "--seal", str(law), "--universes", str(forest))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    # ---- V4 · proven 站点与规则引用（docs/370 §6） -------------------------

    def _r1_table(self) -> dict:
        src = self.tmp / "r1.lomt"
        src.write_text(
            "module r1\nchoose lvm\n\n"
            "fn _start() {\n"
            "    let a: [u32; 4] = [1, 2, 3, 4];\n"
            "    let x: u32 = a[0];\n"
            "    let y: u32 = a[3];\n"
            "    syscall4(60, 0, 0, 0);\n"
            "}\n", encoding="utf-8")
        r = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "lomentc.py"),
             str(src), "--print", "llvm"],
            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        ir = self.tmp / "r1.ll"
        ir.write_text(r.stdout, encoding="utf-8")
        out = self.tmp / "r1.sites.json"
        r = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "lms_sites.py"),
             str(ir), "--out", str(out)],
            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(out.read_text(encoding="utf-8"))

    # AC · R1：常量下标 + 常量长度 ⇒ proven
    def test_r1_proven_sites(self) -> None:
        from lnotary import sites

        table = self._r1_table()
        proven = [s for s in table["sites"] if s["grade"] == "proven"]
        self.assertTrue(proven)
        self.assertTrue(all(s.get("rule") == "R1" for s in proven))
        self.assertEqual(sites.verify_sites(table), [])

    # AD · proven 必须引用规则表里的规则
    def test_proven_rule_must_be_known(self) -> None:
        from lnotary import sites

        table = self._r1_table()
        table["sites"][0]["rule"] = "R9"
        errs = sites.verify_sites(table)
        self.assertTrue(any(e.code == "LNT-SITES" for e in errs), errs)

    # AE · proven 少了 rule 也红
    def test_proven_without_rule_is_rejected(self) -> None:
        from lnotary import sites

        table = self._r1_table()
        table["sites"][0].pop("rule", None)
        errs = sites.verify_sites(table)
        self.assertTrue(any(e.code == "LNT-SITES" for e in errs), errs)


    def _r23_table(self) -> dict:
        src = self.tmp / "r23.lomt"
        src.write_text(
            "module r23\nchoose lvm\n\n"
            "fn _start() {\n"
            "    let a: [u32; 4] = [1, 2, 3, 4];\n"
            "    let s: u32 = 0;\n"
            "    for i in 0..4 {\n"
            "        s = s + a[i];\n"
            "    }\n"
            "    let j: u32 = 2;\n"
            "    if j < 4 {\n"
            "        s = s + a[j];\n"
            "    }\n"
            "    syscall4(60, 0, 0, 0);\n"
            "}\n", encoding="utf-8")
        r = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "lomentc.py"),
             str(src), "--print", "llvm"],
            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        ir = self.tmp / "r23.ll"
        ir.write_text(r.stdout, encoding="utf-8")
        out = self.tmp / "r23.sites.json"
        r = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "lms_sites.py"),
             str(ir), "--out", str(out)],
            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(out.read_text(encoding="utf-8"))

    # AF · R2：规范循环（`for i in 0..N { a[i] }`）
    def test_r2_canonical_loop(self) -> None:
        from lnotary import sites

        table = self._r23_table()
        rules = {s.get("rule") for s in table["sites"]}
        self.assertIn("R2", rules, table["sites"])
        self.assertEqual(sites.verify_sites(table), [])

    # AG · R3：支配分支（`if j < N { a[j] }`）
    def test_r3_dominating_branch(self) -> None:
        from lnotary import sites

        table = self._r23_table()
        rules = {s.get("rule") for s in table["sites"]}
        self.assertIn("R3", rules, table["sites"])
        self.assertEqual(sites.verify_sites(table), [])


    # ---- R4 · 生命周期证明（docs/380） --------------------------------------

    _R4_SRC = ("module r4\nchoose lvm\nchoose runtime\nchoose gc_auto_alpha\n\n"
               "fn _start() -> u32 {\n"
               "    let n: u32 = 4;\n"
               "    let p: ptr = alloc(n);\n"
               "    store8(p, 0, 7);\n"
               "    let v: u32 = load8(p, 0);\n"
               "    return v;\n"
               "}\n")

    # AL · 正例：alpha 的 L1 形状 ⇒ proven + rule R4 + gc 账；两侧都收
    def test_r4_lifetime_proof_is_emitted_and_accepted(self) -> None:
        from lnotary import sites

        table, doc = self._table_for(self._R4_SRC, "r4")
        r4 = [s for s in table["sites"] if s.get("rule") == "R4"]
        self.assertTrue(r4, table["sites"])
        for s in r4:
            self.assertEqual(s["grade"], "proven", s)
            g = s["gc"]
            self.assertEqual(g["tier"], "L1", s)
            self.assertIs(g["free"], False, s)
            self.assertEqual(g["alloc_at"]["fn"], "_start", s)
        self.assertEqual(table.get("gc_sites"), {"l1": 1, "l2": 0}, table)
        self.assertEqual(sites.verify_sites(table), [])
        self.assertEqual(sites.verify_gc_cross(table, doc), [])

    # AM · 反例·改层：同 alloc_at 的站点被标成两层 ⇒ LNT-SITES
    def test_r4_tier_disagreement_is_rejected(self) -> None:
        from lnotary import sites

        table, _ = self._table_for(self._R4_SRC, "r4")
        r4 = [s for s in table["sites"] if s.get("rule") == "R4"]
        self.assertGreaterEqual(len(r4), 2, table["sites"])
        r4[0]["gc"]["tier"] = "L2"
        errs = sites.verify_sites(table)
        self.assertTrue(any(e.code == "LNT-SITES" for e in errs), errs)

    # AN · 反例·跨 free：free 在访问之前 ⇒ 普查器不标 R4
    def test_r4_is_not_claimed_across_the_free(self) -> None:
        from lnotary import sites

        ir = self.tmp / "cross.ll"
        ir.write_text(
            "define i32 @_start() {\n"
            "entry:\n"
            "  %n = alloca i32\n"
            "  %p = alloca ptr\n"
            "  store i32 4, ptr %n\n"
            "  %s = load i32, ptr %n\n"
            "  call void @__loment_maybe_collect(i32 %s)\n"
            "  %a = call ptr @__loment_alloc(i32 %s)\n"
            "  store ptr %a, ptr %p\n"
            "  %f = load ptr, ptr %p\n"
            "  call void @__loment_free(ptr %f)\n"
            "  %u = load ptr, ptr %p\n"
            "  %g = getelementptr i8, ptr %u, i32 0\n"
            "  %v = load i8, ptr %g\n"
            "  ret i32 0\n"
            "}\n", encoding="utf-8")
        out = self.tmp / "cross.sites.json"
        r = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "lms_sites.py"),
             str(ir), "--out", str(out)],
            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        table = json.loads(out.read_text(encoding="utf-8"))
        site = next(s for s in table["sites"]
                    if s["op"] == "load" and s["ty"] == "i8")
        self.assertNotEqual(site.get("rule"), "R4", site)
        self.assertEqual(sites.verify_sites(table), [])

    # AO · 反例·两账对不上：改 gc_ladder.l1（和不变）⇒ LNT-GC
    def test_r4_ladder_cross_mismatch_is_rejected(self) -> None:
        from lnotary import sites

        table, doc = self._table_for(self._R4_SRC, "r4")
        self.assertEqual(sites.verify_gc_cross(table, doc), [])
        doc["gc_ladder"]["l1"] = 0
        doc["gc_ladder"]["l3"] = 1
        errs = sites.verify_gc_cross(table, doc)
        self.assertTrue(any(e.code == "LNT-GC" for e in errs), errs)

    # ---- R4/L2 · 块纪元（docs/385） -----------------------------------------

    #: 循环体内分配、体内用、体内不外逃 —— `lomentc._l2_ok` 的四条边界全满足，
    #: 编译器于是自己开纪元：体首存前沿、体尾写回（`docs/210` §2.3）。
    _L2_SRC = ("module r4l2\nchoose lvm\nchoose runtime\nchoose gc_auto_alpha\n\n"
               "fn _start() -> u32 {\n"
               "    let n: u32 = 16;\n"
               "    let s: u32 = 0;\n"
               "    let i: u32 = 0;\n"
               "    while i < 4 {\n"
               "        let p: ptr = alloc(n);\n"
               "        store8(p, 0, 3);\n"
               "        s = s + load8(p, 0);\n"
               "        i = i + 1;\n"
               "    }\n"
               "    return s;\n"
               "}\n")

    #: 同一份源、只多一句 `keep = p`（逃逸）⇒ 纪元整格取消，编译器不写回前沿。
    _L2_ESCAPE_SRC = _L2_SRC.replace(
        "        store8(p, 0, 3);\n",
        "        store8(p, 0, 3);\n        keep = p;\n").replace(
        "fn _start() -> u32 {", "fn _start(keep: ptr) -> u32 {")

    # AP · 正例：L2 纪元的站点 ⇒ proven + rule R4 + gc.tier L2；两账对得上
    def test_l2_epoch_sites_are_r4(self) -> None:
        from lnotary import sites

        table, doc = self._table_for(self._L2_SRC, "r4l2")
        r4 = [s for s in table["sites"] if s.get("rule") == "R4"]
        self.assertTrue(r4, table["sites"])
        for s in r4:
            self.assertEqual(s["grade"], "proven", s)
            self.assertEqual(s["gc"]["tier"], "L2", s)
            self.assertIs(s["gc"]["free"], False, s)
            self.assertEqual(s["gc"]["alloc_at"]["fn"], "_start", s)
        self.assertEqual(table.get("gc_sites"), {"l1": 0, "l2": 1}, table)
        self.assertEqual(sites.verify_sites(table), [])
        self.assertEqual(sites.verify_gc_cross(table, doc), [])

    # AQ · 反例·少报：站点仍标 L2，但表尾 `gc_sites.l2` 抹成 0 ⇒ LNT-SITES
    # （只查 L1 的那一版对这条**不红** —— 它专门钉"L2 的计数也得对账"）
    def test_l2_claim_exceeding_gc_sites_is_rejected(self) -> None:
        from lnotary import sites

        table, _ = self._table_for(self._L2_SRC, "r4l2")
        r4 = [s for s in table["sites"] if s.get("rule") == "R4"]
        self.assertTrue(r4, table["sites"])
        for s in r4:
            self.assertEqual(s["gc"]["tier"], "L2", s)
        table["gc_sites"]["l2"] = 0
        self._reseal(table)
        errs = sites.verify_sites(table)
        self.assertTrue(any(e.code == "LNT-SITES" for e in errs), errs)

    # AR · 反例·两账对不上：只改 gc_ladder.l2（gc_sites.l2 不动）⇒ LNT-GC
    def test_l2_ladder_cross_mismatch_is_rejected(self) -> None:
        from lnotary import sites

        table, doc = self._table_for(self._L2_SRC, "r4l2")
        self.assertEqual(table["gc_sites"].get("l2"), 1, table)
        self.assertEqual(sites.verify_gc_cross(table, doc), [])
        doc["gc_ladder"]["l2"] = 0
        errs = sites.verify_gc_cross(table, doc)
        self.assertTrue(any(e.code == "LNT-GC" for e in errs), errs)

    # AS · 旧产物：schema 3 的老表没有 gc_sites.l2 —— 照收，不迁移
    def test_l1_only_table_is_still_accepted(self) -> None:
        from lnotary import sites

        table, doc = self._table_for(self._R4_SRC, "r4")
        table["gc_sites"].pop("l2", None)   # 这就是本次改动之前那一版的形状
        self._reseal(table)
        self.assertEqual(sites.verify_sites(table), [])
        self.assertEqual(sites.verify_gc_cross(table, doc), [])

    # AT · 反例·逃逸：`keep = p` 让整格取消 ⇒ 普查器不冒认 L2
    def test_escaped_alloc_is_not_an_epoch(self) -> None:
        from lnotary import sites

        table, doc = self._table_for(self._L2_ESCAPE_SRC, "r4l2esc")
        self.assertEqual(table.get("gc_sites"), {"l1": 0, "l2": 0}, table)
        self.assertEqual([s for s in table["sites"] if s.get("rule") == "R4"], [])
        self.assertEqual(doc["gc_ladder"]["l2"], 0, doc["gc_ladder"])
        self.assertEqual(sites.verify_gc_cross(table, doc), [])

    # ---- 385 · schema 接受范围（docs/385） -----------------------------------
    #
    # 三个实现（Python 公证人 / 原生公证人 / 信任内核）曾经各认一个范围：
    # main 上 `== 2`、#2153 合入后 `== 3`、内核 `(1,2,3)`。同一张表在公证人
    # 与商团那里判决相反。下面的 SR1–SR6 钉住"范围"本身，SR4/SR5 兼作
    # NotaryCTF 的两只作弊编译器（造假版本号 / 删掉交叉用的尾字段）。
    # 封印重算用上面那条就地版 `_reseal`，反例才会红在该红的那条规则上。

    # SR1 · schema 2（V3 第一半的形状）仍被接受
    def test_schema_two_is_still_accepted(self) -> None:
        from lnotary import sites

        table = json.loads(json.dumps(self._site_table()))
        table["schema"] = 2
        self._reseal(table)
        self.assertEqual(sites.verify_sites(table), [])

    # SR2 · schema 3 被接受（回归钉；#2153 之前它是红的）
    def test_schema_three_is_accepted(self) -> None:
        from lnotary import sites

        table = self._site_table()
        self.assertEqual(table["schema"], 3)
        self.assertEqual(sites.verify_sites(table), [])

    # SR3 · schema 1 拒，且理由点名 edge（不是"版本不对"了事）
    def test_schema_one_is_rejected_with_a_reason(self) -> None:
        from lnotary import sites

        table = json.loads(json.dumps(self._site_table()))
        table["schema"] = 1
        self._reseal(table)
        errs = sites.verify_sites(table)
        self.assertTrue(any(e.code == "LNT-SCHEMA" for e in errs), errs)
        msg = " ".join(e.message for e in errs if e.code == "LNT-SCHEMA")
        self.assertIn("edge", msg)
        self.assertIn("fault", msg)

    # SR4 · NotaryCTF #1「generation liar」：自称 schema 2，却带 schema 3 的 gc 块。
    # 以前两个公证人都放行 —— 它们只看站点自身形状，不看字段属于哪一代格式。
    def test_notaryctf_generation_liar_is_caught(self) -> None:
        from lnotary import sites

        table, _ = self._table_for(self._R4_SRC, "liar")
        self.assertTrue(any(s.get("gc") for s in table["sites"]), table["sites"])
        table["schema"] = 2
        table.pop("gc_sites", None)          # 只留 gc：把"老格式"演到底
        self._reseal(table)
        errs = sites.verify_sites(table)
        self.assertTrue(any(e.code == "LNT-SCHEMA" for e in errs), errs)

    # SR5 · NotaryCTF #2「account dropper」：schema 3 有 R4，却删掉 gc_sites，
    # 让两账交叉静默空跑。以前 verify_gc_cross 见不到 gc_sites 就直接返回 []。
    def test_notaryctf_account_dropper_is_caught(self) -> None:
        from lnotary import sites

        table, doc = self._table_for(self._R4_SRC, "drop")
        table.pop("gc_sites", None)
        self._reseal(table)
        # 原来为什么漏：交叉对它是空跑（下面这一行就是旧行为的证据）
        self.assertEqual(sites.verify_gc_cross(table, doc), [])
        errs = sites.verify_sites(table)
        self.assertTrue(any(e.code == "LNT-SCHEMA" for e in errs), errs)

    # SR6 · 原生公证人与 Python 对同一批 5 张表判决逐条一致
    def test_native_schema_range_matches_python(self) -> None:
        exe = self._native_exe()
        table3, doc = self._table_for(self._R4_SRC, "parity")
        table2, doc2 = self._table_for(self._SITES_SRC, "parity2")
        two = json.loads(json.dumps(table2))
        two["schema"] = 2
        self._reseal(two)
        old = json.loads(json.dumps(table2))
        old["schema"] = 1
        self._reseal(old)
        future = json.loads(json.dumps(table2))
        future["schema"] = 4
        self._reseal(future)
        liar = json.loads(json.dumps(table3))
        liar["schema"] = 2
        liar.pop("gc_sites", None)
        self._reseal(liar)
        batch = [("schema-2", two, doc2),
                 ("schema-3", table3, doc),
                 ("schema-1", old, doc2),
                 ("schema-4", future, doc2),
                 ("schema-2-with-gc", liar, doc)]
        for name, t, d in batch:
            pp = self.tmp / f"sr6-{name}.potato.json"
            pp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
            tp = self.tmp / f"sr6-{name}.sites.json"
            tp.write_text(json.dumps(t, ensure_ascii=False), encoding="utf-8")
            r = subprocess.run([str(exe), str(pp), "--sites", str(tp)],
                               capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(r.returncode == 0, self._py_ok(d, t),
                             f"{name}: rc={r.returncode} out={r.stdout!r} err={r.stderr!r}")

#: `loment_tools_test::test_every_criterion_is_registered` 要看见它们；
#: `unittest` 的 loader 不经过 `TESTS`，所以两条路各留一份名字。
TESTS = [(n, getattr(LNotaryTest, n)) for n in dir(LNotaryTest)
         if n.startswith("test_")]


def main() -> int:
    return loment_suite.run_unittest(LNotaryTest, "lnotary_test")


if __name__ == "__main__":
    sys.exit(main())
