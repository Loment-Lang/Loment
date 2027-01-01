#!/usr/bin/env python3
# loment_elf_test.py — 原生 ELF 后端: 不吃 clang 也能产出可执行文件 (docs/167)
#
# 判据: 同一份 `.ll`, 两条路各产一个 ELF, **行为逐值一致** ——
#   (a) 参考路: clang --target=x86_64-unknown-linux-gnu -nostdlib -static -fno-pie -fuse-ld=lld
#   (b) 原生路: tools/lomelf.py (纯 Python, 不调 clang)
#   比 stdout 的**字节**与**退出码**。
#
# 语料只放**会终止**的 `_start` 程序。`loment/examples/native_entry.lomt` 是 `while true`
# 的裸机入口 (M32 验证集), 按设计不终止, 不进这个判据 —— 它属于"能不能编出来", 不属于
# "跑出来一样"。
#
# **例子集里每一份都要有去处** (docs/205 R6): `CORPUS` 里的是真跑的, `NOT_RUN` 里的是
# 跑不了的 —— 后者每一条都带一个**当场能核**的理由 (下面 `test_not_run_reasons_hold`
# 会真的去链一次、真的编一次), 不是一句注释。"漏掉一个"因此不是一种可能。
#
# 已知边界 (与 lomelf.py 头注同源, 逐条记账):
#   * 调用约定是我们自己的 (实参走栈), **不是 System V** —— 原生产物 v0 不给 C 调;
#   * 结构体动态下标 GEP / 浮点 v0 不支持 (会报 [ERR] 而不是静默错编);
#     间接调用 `call %reg` 从 `docs/348` 起支持（两只链接器同形状，见 `_MIRROR_SHAPE_IR`）;
#   * 自举侧的镜像是 loment/tools/lomelf.lomt —— 自举那几条用例钉它与参考逐字节相同,
#     其中一条专门钉 FFI (`--link` 外部目标文件, docs/173)。
#
# 运行: python tools/loment_elf_test.py   (无 clang/WSL 时 SKIP, 退出码 0)

from __future__ import annotations

import os
import re
import struct

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import loment_suite  # noqa: E402
import lomentc           # noqa: E402
import lomelf            # noqa: E402
import loment_ffi_test as ffitest   # noqa: E402  (共用 FFI 那份 C 夹具与 Loment 源码)

#: WSL 侧临时路径前缀 —— **每个进程一份**。WSL 的 `/tmp` 是所有 `wsl -e` 调用
#: 共用的, 固定文件名在**并发跑门禁**时会让两个进程互相跑对方的二进制 ——
#: 那是**错结果**, 不是慢。见 `ci.py` 的 `-j`。
_T = f"/tmp/loment-{os.getpid()}-"

ROOT = Path(__file__).resolve().parent.parent

#: 真跑的一批: 有 `_start`、会终止、原生后端支持 —— 两条路各编一个, 比 stdout 与退出码。
CORPUS = [
    "loment/examples/user_hello.lomt",
    # 命令单元（`docs/223`）：`_start` 由**工具链生成**（读 `/proc/self/cmdline`、调
    # `command_main`），所以它们有入口、跑得起来。两种写法各一份 —— clang 与原生链接器
    # 编出来的 stdout 与退出码都比。
    "loment/examples/cmd_hello.lomt",
    "loment/examples/register_hello.lomt",
    "loment/examples/bootprobe.lomt",
    "loment/examples/selfcheck.lomt",
    "loment/examples/all_loment.lomt",
    "loment/examples/tour.lomt",
    "loment/examples/native_match_full.lomt",
    "loment/examples/switch.lomt",
    "loment/examples/lumtui_demo.lomt",
]

#: 跑不了的一批, 键 = 文件名主干, 值 = (类别, 理由)。**类别决定判据怎么核这条理由** ——
#: `test_not_run_reasons_hold` 会对每一类**真做一遍**那件事, 断言它失败得跟你说的一样。
#: 所以这三段文字不是笔记, 是每次门禁都重新成立一次的事实。
_NO_ENTRY = (
    "no-entry",
    "没有 `_start` —— 它给别的判据当**库**用（入口由 C 驱动 / QEMU / 逐字节 IR 对照提供），"
    "不是能自己跑起来的程序",
)
_IR_GAP = (
    "ir-gap",
    "IR 后端缺口: `inb` 还没实现（M20 只在 Rust 那条路上）—— 挡住它的是**后端**, 不是入口",
)
_NONTERM = (
    "nonterm",
    "有 `_start` 但**设计上不终止**（`while true` 的裸机入口, M32 验证集）: 跑它只能等到超时, "
    "而超时不是一条判据",
)

NOT_RUN: dict[str, tuple[str, str]] = {
    # 22 份: 定义函数、由调用方给入口（p7 的 C 驱动 / p9 的交叉编译 / p8 的 IR 对照）。
    **{n: _NO_ENTRY for n in (
        "ahci", "allocator", "bytes", "demo", "fuc_node", "mathutil", "native",
        "native_agg", "native_bits", "native_brk", "native_cap", "native_chain",
        "native_concat", "native_gen", "native_gen_sig", "native_mem", "native_mut",
        "native_res", "native_slice", "native_str", "native_trait", "toolchain")},
    "native_raii": _IR_GAP,
    "native_entry": _NONTERM,
}

#: 自举镜像 (`loment/tools/lomelf.lomt`) **还链不了**的那几份 —— 键是 CORPUS 里的主干名,
#: 值 = (现象, 为什么)。镜像语料 = CORPUS 减去这张表。
#:
#: 这不是"放宽判据": `test_lomelf_selfhost_matches_reference` 会拿这条表**反向核**一遍 ——
#: 表里每一份都必须**仍然链不过**。哪天它链过了, 判据红, 逼你把它挪回语料。
#: 表只许变短。
#:
#: **2026-10-16 起是空的**。原先那两份是同一件事的两张脸, 成因各在 `lomelf.lomt` 的一处:
#:   * `tour` —— `one_global` 用 u32 的 `pow256` 做除法, 元素宽度 ≥ 5 时 `256^b` 回绕成 0,
#:     `v / 0` 当场 SIGILL; 而且它根本不认聚合初值。`@__loment_caps` 正是那个形状,
#:     所以**凡是用能力域的程序都链不出来**（issue #102）。
#:   * `native_match_full` —— `do_switch` 的 case 表跨行时 `q` 停在换行上, `next_label`
#:     找不到 `label` 退回 `(0,0)`, 于是 `q` 被赋成 **0**: 从头重来, 每绕一圈发一条回填,
#:     32768 圈后报"回填表满了"。**空 case 表也复现**, 所以那不是容量问题, 是死循环
#:     （issue #2 / #10 —— 原先把这条记成"属容量, 不属缺陷", 是错的）。
#: 两个形状各有一条点名判据: `test_mirror_links_the_shapes_that_used_to_take_it_down`。
MIRROR_GAP: dict[str, tuple[str, str]] = {}

TESTS: list[tuple[str, object]] = []


def test(fn):
    TESTS.append((fn.__name__, fn))
    return fn


def _clang() -> str | None:
    p = shutil.which("clang")
    if p:
        return p
    fallback = r"C:\Program Files\LLVM\bin\clang.exe"
    return fallback if Path(fallback).exists() else None


def _wsl() -> bool:
    """能不能跑 Linux ELF：**Linux 上原生跑**，Windows 上经 WSL（`#371`）。

    `CONTRIBUTING.md` 门禁那节写的是 "on Linux they run natively"，而这里原先只问
    `shutil.which("wsl")` —— Linux 上没有那个二进制（它不是 apt 包，CI 镜像也没装垫片），
    于是这一族判据在 runner 上**一条都不跑**，而门禁照样报满。
    """
    if sys.platform.startswith("linux"):
        return True
    if not shutil.which("wsl"):
        return False
    try:
        return subprocess.run(["wsl", "-e", "true"], capture_output=True,
                              text=True, timeout=60, shell=False).returncode == 0
    except Exception:  # noqa: BLE001
        return False


def _sh(script: str, timeout: float, text: bool = False):
    """把一段 POSIX sh 交给**能跑它的那个 shell**：Linux 直接 `bash -lc`，Windows 经 WSL。

    原先调用点都写死 `["wsl", "-e", "bash", "-lc", …]` —— 只把 `_wsl()` 放宽到 Linux
    是不够的：路径对了，shell 却找不到（`#371`）。`text` 跟着调用点走：比对字符串的那几处
    要 `True`，`write_bytes(...)` 与 `.decode()` 的那几处要 `False`。
    """
    argv = (["bash", "-lc", script] if sys.platform.startswith("linux")
            else ["wsl", "-e", "bash", "-lc", script])
    return subprocess.run(argv, capture_output=True, timeout=timeout, shell=False,
                          text=text)


def _wsl_path(p: Path) -> str:
    """`_sh` 那一侧看得懂的路径：Linux 上就是本机路径，Windows 上是 WSL 的 `/mnt/<盘>/…`。"""
    s = str(p.resolve()).replace("\\", "/")
    if sys.platform.startswith("linux"):
        return s
    return "/mnt/" + s[0].lower() + s[2:]


def _ref_ir(src: Path, td: Path) -> Path:
    """参考实现发射 IR (与 clang 路、原生路喂同一份字节)。"""
    mod = lomentc.load(src)
    deps = lomentc.resolve_deps(mod, ROOT, src.parent, entry=src)
    errs = lomentc.check(mod, deps=deps)
    assert not errs, f"{src.name} 自己检查不过: {errs[:2]}"
    ll = td / (src.stem + ".ll")
    with ll.open("w", encoding="utf-8", newline="\n") as f:
        f.write(lomentc.emit_llvm(mod, ROOT, deps))
    return ll


def _link_clang(clang: str, ll: Path, out: Path) -> None:
    r = subprocess.run(
        [clang, "--target=x86_64-unknown-linux-gnu", "-nostdlib", "-ffreestanding",
         "-static", "-fno-pie", "-fuse-ld=lld", "-Wl,-e,_start", str(ll), "-o", str(out)],
        capture_output=True, text=True, shell=False)
    assert r.returncode == 0, f"clang 链接失败: {r.stderr[-300:]}"


def _run_bin(elf: Path, name: str, td: Path, timeout: int = 20) -> tuple[int, bytes]:
    """在 WSL 里跑 ELF, 返回 (退出码, stdout 字节)。

    stdout 落文件、退出码单独 echo —— 不能把两者混在一个流里再切尾巴 (那会把程序自己的
    输出当成退出码, 判据会假绿)。
    """
    binn = f"{_T}lomelf_{name}.bin"
    outp = td / f"{name}.out"
    script = (f"rm -f {binn} && cp {_wsl_path(elf)} {binn} && chmod +x {binn} && "
              f"timeout {timeout} {binn} > {_wsl_path(outp)} 2>/dev/null; echo -n $?")
    r = _sh(script, timeout + 120)
    out = outp.read_bytes() if outp.exists() else b""
    try:
        rc = int(r.stdout.decode().strip())
    except ValueError:
        rc = -1
    return rc, out


# ---------------------------------------------------------------- 自举镜像 (只建一次)

_MIRROR: Path | None = None
_MIRROR_TD: tempfile.TemporaryDirectory | None = None


def _mirror() -> Path:
    """`loment/tools/lomelf.lomt` 的产物 —— **能替用户干活的那份**链接器。

    种子 ->(clang 一次)-> stage1 ->(自举, 无 Python 无 clang)-> 镜像。clang 只在第一步
    出现, 那一步的终点是 docs/167 §5 记的 genesis。

    整条链**只跑一次**并在本进程内缓存: 三段自举编译每次一分多钟, 三条判据各建一遍是纯浪费。
    """
    global _MIRROR, _MIRROR_TD
    if _MIRROR is not None:
        return _MIRROR
    clang = _clang()
    assert clang, "缺 clang"
    seed = ROOT / "loment" / "build" / "selfhost_driver.ll"
    assert seed.exists(), "缺自举种子 (loment/build/selfhost_driver.ll)"
    _MIRROR_TD = tempfile.TemporaryDirectory()      # 活到进程结束 (缓存产物在它里面)
    td = Path(_MIRROR_TD.name)
    s1 = td / "stage1"
    r = subprocess.run(
        [clang, "--target=x86_64-unknown-linux-gnu", "-nostdlib", "-ffreestanding",
         "-static", "-fuse-ld=lld", "-o", str(s1), str(seed)],
        capture_output=True, text=True, shell=False)
    assert r.returncode == 0, r.stderr[-300:]
    binn = f"{_T}lomelf_mir_s1.bin"
    script = (f"cp {_wsl_path(s1)} {binn} && chmod +x {binn} && "
              f"cd {_wsl_path(ROOT)} && {binn} loment/tools/lomelf.lomt")
    rr = _sh(script, 900)
    assert rr.returncode == 0, f"stage1 编译镜像失败: {rr.stderr[-300:]}"
    mir_ll = td / "lomelf.ll"
    mir_ll.write_bytes(rr.stdout)
    assert len(rr.stdout) > 100000, f"镜像 IR 太小 ({len(rr.stdout)}B)"
    mir = td / "lomelf.bin"
    r2 = subprocess.run(
        [clang, "--target=x86_64-unknown-linux-gnu", "-nostdlib", "-ffreestanding",
         "-static", "-fno-pie", "-fuse-ld=lld", "-Wl,-e,_start", str(mir_ll), "-o", str(mir)],
        capture_output=True, text=True, shell=False)
    assert r2.returncode == 0, f"镜像链接失败: {r2.stderr[-300:]}"
    _MIRROR = mir
    return mir


@test
def test_free_really_reclaims():
    """`free` **真的归还**（`docs/175` §3.4 的 `gc_manual`）—— 判据是**一对**程序。

    **Why**：在这一版之前 `free` 是**占位** —— `alloc` 是纯 bump（只涨不落），写 `free`
    编得过、检查得过，跑起来**什么都不发生**（`SKILL.md` 的内建表自己就写着"占位"）。
    于是"**总量超过 arena 但峰值很小**"的程序会耗尽 —— 而语言**早就允诺**了 `free`。
    这正是本仓反复认过的那种形状：**允诺却不兑现**（`docs/188` 的"宁拒勿猜"、
    `docs/175` §3.4 点名的就是它）。

    **How to apply**：两只程序**逐字同源**，只差 `free(p);` 那一行 ——
      * 带 `free`   → 跑完，退出码 = `2000 × 7 % 256 = 176`；
      * 不带 `free` → **必须崩**（arena 耗尽 → abort）。这一半是**证伪**：
        它保证上面那一半不是"反正都跑得通"。少了它，这条判据对"什么都没改"也是绿的。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    body = ("module gcfree\nchoose runtime\n\nfn _start() {\n"
            "    let i: u32 = 0;\n"
            "    let sum: u32 = 0;\n"
            "    while i < 2000 {\n"
            "        let p: ptr = alloc(64);\n"
            "        store8(p, 0, 7);\n"
            "        let v: u32 = load8(p, 0);\n"
            "        sum = sum + v;\n"
            "        %s"
            "        i = i + 1;\n"
            "    }\n"
            "    syscall4(60, (sum %% 256) as u64, 0, 0);\n}\n")
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        got = []
        for tag, extra in (("free", "free(p);\n        "), ("nofree", "")):
            src = td / f"{tag}.lomt"
            src.write_text(body % extra, encoding="utf-8", newline="\n")
            ll = _ref_ir(src, td)
            blob, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
            nat = td / f"{tag}.native"
            nat.write_bytes(blob)
            got.append(_run_bin(nat, tag, td, timeout=20)[0])
    # 2000 次 × 64 B ≈ 144 KB **总量**，而**峰值**只有一个块 —— 64 KiB 的 arena 装得下
    # 的只有峰值，所以"跑得通"这件事只能是回收换来的。
    assert got[0] == 176, (
        f"带 `free` 的那只没跑通：退出码 {got[0]}（期望 176 = 2000×7%256）。"
        "要么分配器没归还，要么回收把已分配的内存还回去了 —— 两种都要查")
    assert got[1] != 176, (
        f"**不带 `free` 的那只也跑通了**（退出码 {got[1]}）—— 那说明这条判据测不出回收："
        "arena 没被耗尽，说明它比 64 KiB 大，或者 `free` 那一半根本不是回收在起作用")
    print(f"      带 free 跑通 (rc={got[0]})；不带 free 耗尽 (rc={got[1]}) —— 回收是真的")


@test
def test_gc_l2_epoch_bounds_the_heap():
    """L2 **真的发生**：同一份程序，`gc_manual` 耗尽 / `gc_auto_alpha` 跑通（`docs/210` §5）。

    **Why**：`docs/210` §4.4 说 L2 是"唯一**不扫描**的批量回收"，而它买的是栈纪律 ——
    循环体末尾把前沿退回去，**整段一次性不存在**。这件事只有跑起来才看得见：
    静态判据（`lomentc_test::test_l2_block_epoch_rule`）只能钉"编译器决定了开纪元"。

    **How to apply**：两只程序**逐字同源**，只差 `choose` 那一行 —— 循环体里每次分配
    **动态尺寸**的一块（所以 L0 不接：它只提字面量），累计 40000 × 64 B ≈ 2.56 MB，
    而 arena 只有 64 KiB。
      * 不带（默认 `gc_manual`）→ **必然耗尽**（实测 rc = 132，abort）—— 这一半是**证伪**：
        它保证上面那一半不是"反正都跑得通"；
      * `gc_auto_alpha` → **跑完**（rc = 7 = 循环真的转满了 40000 圈）。

    **峰值只有一个块**，所以"跑得通"这件事只能是回退换来的。这条也是**端到端**的：
    IR 过的是**自举镜像链接器**（`lomelf.compile_ll`），即包内那一只，不是 clang。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    body = ("module gcl2\n%s\nfn _start() {\n"
            "    let n: u32 = 64;\n"
            "    let i: u32 = 0;\n"
            "    let s: u32 = 0;\n"
            "    while i < 40000 {\n"
            "        let p: ptr = alloc(n);\n"
            "        store8(p, 0, 1);\n"
            "        s = s + load8(p, 0);\n"
            "        i = i + 1;\n"
            "    }\n"
            "    if s == 40000 {\n        syscall4(60, 7, 0, 0);\n    }\n"
            "    syscall4(60, 3, 0, 0);\n}\n")
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        got = []
        for tag, ch in (("alpha", "choose gc_auto_alpha\nchoose runtime"),
                        ("manual", "choose gc_manual\nchoose runtime")):
            src = td / f"{tag}.lomt"
            src.write_text(body % ch, encoding="utf-8", newline="\n")
            ll = _ref_ir(src, td)
            blob, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
            nat = td / f"{tag}.native"
            nat.write_bytes(blob)
            got.append(_run_bin(nat, tag, td, timeout=30)[0])
    assert got[0] == 7, (
        f"`gc_auto_alpha` 那一只没跑完：退出码 {got[0]}（期望 7）。"
        "要么前沿没回退（纪元那条 store 没发或发错地方），要么回退把还活着的内存也退了")
    assert got[1] != 7, (
        f"**默认档那一只也跑通了**（退出码 {got[1]}）—— 那这条判据测不出 L2："
        "arena 没被耗尽，说明它比 64 KiB 大得多，或者那些分配根本没落到 arena 上")
    print(f"      alpha 跑通 (rc={got[0]})；manual 耗尽 (rc={got[1]}) —— 块纪元是真的")


#: 深链探针（`#1444`）：10 个节点，**从链尾往链头建** —— 于是每条边都指向**低地址**，
#: 而链头（根）是**最高地址**的那一块。传播每一趟按地址顺序扫：先在中间标上新的一块，
#: 再扫到链头，链头指向的那块**已经是标记状态**。`markp` 对已标记块回 0 ——
#: 若这一趟的累加器被这个 0 **覆盖**，外层"还有新标记吗"就读成否，不动点提前停，
#: 剩下的链被清扫掉（use-after-free，不是泄漏）。
#:
#: 链头放在 `ptr` 局部里（根表只登记 `ptr`/`str`/切片槽）—— 不然它根本不算活根，
#: 判据就测不到传播，只测到"没根的东西当然会被收"。
_GCDEEP_SRC = """module gcdeep
choose %s
choose runtime

fn w64(p: ptr, off: u32, v: u64) {
    let i: u32 = 0;
    while i < 8 {
        store8(p, off + i, ((v >> (i * 8)) & 255) as u8);
        i = i + 1;
    }
}

fn r64(p: ptr, off: u32) -> u64 {
    let v: u64 = 0;
    let i: u32 = 0;
    while i < 8 {
        let b: u64 = load8(p, off + i) as u64;
        v = v + (b << (i * 8));
        i = i + 1;
    }
    return v;
}

fn push(head: ptr, v: u32) -> ptr {
    let p: ptr = alloc(16);
    store8(p, 0, (v & 255) as u8);
    w64(p, 8, head as u64);
    return p;
}

fn walk(head: ptr) -> u32 {
    let acc: u32 = 0;
    let cur: u64 = head as u64;
    let rounds: u32 = 0;
    while cur != 0 && rounds < 64 {
        let p: ptr = cur as ptr;
        acc = acc + (load8(p, 0) as u32);
        cur = r64(p, 8);
        rounds = rounds + 1;
    }
    return acc;
}

fn _start() {
    let head: ptr = alloc(16);
    store8(head, 0, (1 & 255) as u8);
    w64(head, 8, 0);
    let i: u32 = 0;
    while i < 9 {
        head = push(head, i + 2);
        i = i + 1;
    }
    let n: u32 = 32;
    let j: u32 = 0;
    while j < 4000 {
        let t: ptr = alloc(n);
        store8(t, 0, 0);
        j = j + 1;
    }
    let sum: u32 = walk(head);
    if sum == 55 {
        syscall4(60, 55, 0, 0);
    }
    syscall4(60, 3, 0, 0);
}
"""


@test
def test_gc_marks_a_deep_backward_chain():
    """`gc_auto` / `gc_auto_alpha` 下，**反向地址的深链**整条都要活下来（`#1444`）。

    **Why**：传播的不动点累加器曾经写成 `phi [... , %wr]` —— `markp` 对**已标记**的块
    返回 0，于是同一趟里"先标上新块、再扫到指向已标记块的链头"会把累加器清零，
    外层循环以为没有新标记就停了。剩下的链被 `__loment_sweep` 收回，
    后续分配把那些块重写 —— **可达对象被释放**。

    **How to apply**：10 个节点从尾往头建（`push` 每次把新节点插在头前），
    值 1..10；链头存在 `ptr` 局部里，所以它是根。用**动态尺寸**的 `alloc(n)` 冲掉
    128 KB（4000 × 32 B）触发多次回收 —— 字面量尺寸会被 L0 提走，压根不落到堆上。
    走完整条链的和必须是 55；少一个节点、或半路读到被重写的块，退出码就是 3。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        got = []
        for tier in ("gc_auto", "gc_auto_alpha"):
            src = td / f"{tier}.lomt"
            src.write_text(_GCDEEP_SRC % tier, encoding="utf-8", newline="\n")
            ll = _ref_ir(src, td)
            blob, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
            nat = td / f"{tier}.native"
            nat.write_bytes(blob)
            got.append(_run_bin(nat, tier, td, timeout=30)[0])
    assert got[0] == 55, (
        f"`gc_auto` 下深链被扫断了：退出码 {got[0]}（期望 55 = 1+…+10）。"
        "要么传播的不动点提前停（累加器被 `markp` 的 0 抹掉），要么清扫把可达块收了")
    assert got[1] == 55, (
        f"`gc_auto_alpha` 下深链被扫断了：退出码 {got[1]}（期望 55）。"
        "两档共用 `__loment_propagate`，只修一档这里就会红")
    print(f"      两个档位都走完 10 个节点（rc={got[0]}/{got[1]}）—— 传播的不动点是完整的")


#: 块内精确（`docs/210` §2.9）**动态那一半为什么不在这个文件里**：
#: 掩码今天只有**写**那一半（编在块头那个字里；`free` 只看它的**符号**）。而收集器的判据是
#: **值** —— "这个数看起来像不像地址"；编译器证得出"不是指针"的值本来就不会长得像地址
#: ⇒ **有没有掩码，扫描选中同一批字**。所以"掩码少一位 ⇒ 活指针被当垃圾"这条**今天造不出
#: 可红的判据**：要让那一格可证伪，得先有一个**读**掩码的消费者（搬移/压缩那一类）。
#: 这一格现在靠**静态真值表**（`lomentc_test::test_slot_table_rule`）与**逐字节孪生**
#: （`loment_p8_test::m92`）证伪。
#: **它需要的那个形状，判据已经在了**：`test_gc_alpha_keeps_an_object_behind_a_young_written_edge`
#: —— "目标只经由另一个块里按字节写的引用可达"。那条一度立不住（`__loment_sweep` 清标记清宽了
#: 4 个位图字节 ⇒ 垃圾块后面 256 字节内的活块被顺手收掉，#312），2026-10-14 修好之后才钉得住。


#: `--debug` 那一对（`docs/210` §7 的"**L0 与 L2 都没有在 `debug` 档下核过**"）。
#: 两层的形状各取一个**已经在别处立住**的：L0 那份把唯一一个 `alloc` 提到栈上
#: （产物里连分配器都不剩），L2 那份靠前沿回退跑完 40000 圈。`--debug` 只该**多加元数据**。
_DEBUG_L0_SRC = """module dbgl0
choose gc_auto_alpha
choose runtime

fn _start() {
    let a: ptr = alloc(16);
    store8(a, 0, 5);
    syscall4(60, load8(a, 0) as u64, 0, 0);
}
"""

_DEBUG_L2_SRC = """module dbgl2
choose gc_auto_alpha
choose runtime

fn _start() {
    let n: u32 = 64;
    let i: u32 = 0;
    let s: u32 = 0;
    while i < 40000 {
        let p: ptr = alloc(n);
        store8(p, 0, 1);
        s = s + load8(p, 0);
        i = i + 1;
    }
    if s == 40000 {
        syscall4(60, 7, 0, 0);
    }
    syscall4(60, 3, 0, 0);
}
"""


@test
def test_debug_flag_adds_metadata_and_nothing_else():
    """`--debug` **只加元数据** —— 机器码一个字节不变，另落调试节（`docs/384` §2）。

    **Why**：`docs/210` §7 那句"L0 与 L2 都没有在 `debug` 档下核过"底下压着一个**真 bug**：
    `lomelf` 把 `#dbg_declare` 当成**不支持的指令**直接拒 —— 于是 `--debug` 的 IR
    **链不出来**。修好之后本判据原来断言"**整份产物**逐字节相同"；从 `docs/384` 起那条
    断言**不再正确**：`--debug` 的产物必须**带行表**（否则安装包编出来的程序无源可指）。
    真正的护栏因此收窄成两条：机器码节一个字节都不许变（元数据漏进 `.text` 才是该红的错），
    调试节只许出现在 debug 档。

    **How to apply**：四个断言缺一条就是"顺手报个绿"：
      * `--debug` 的 IR 与不带的那一份**必须不同**（否则这条判据什么也没测到）；
      * `#dbg_declare` 那一行**必须在**（元数据真的发了，不是"两边都没发"）；
      * `.text` / `.data` 两档**逐字节相同** —— 这条覆盖"元数据被当成指令"的错法；
      * `.debug_line` **只在** debug 档出现（两档都有 = 没开 `--debug` 也发了调试信息）。
    """
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        for tag, src, want_rc in (("l0", _DEBUG_L0_SRC, 5), ("l2", _DEBUG_L2_SRC, 7)):
            ll = {}
            for dbg in (False, True):
                f = td / f"{tag}{int(dbg)}.lomt"
                f.write_text(src, encoding="utf-8", newline="\n")
                mod = lomentc.load(f)
                deps = lomentc.resolve_deps(mod, ROOT, f.parent, entry=f)
                assert not lomentc.check(mod, deps=deps), f"{tag}: 自己检查不过"
                ll[dbg] = lomentc.emit_llvm(mod, ROOT, deps, debug=dbg)
            assert ll[True] != ll[False], f"{tag}: `--debug` 没往 IR 里加任何东西 —— 这条判据在空转"
            assert "#dbg_declare" in ll[True], f"{tag}: `--debug` 的 IR 里没有 `#dbg_declare`"
            assert "#dbg_declare" not in ll[False], f"{tag}: 不带 `--debug` 也发了调试记录"
            nat = {}
            for dbg in (False, True):
                nat[dbg], _ = lomelf.compile_ll(ll[dbg])
            secs = {d: {s["name"]: s for s in _elf_sections(nat[d])} for d in (False, True)}
            for nm in (".text", ".data"):
                a, b = secs[False][nm], secs[True][nm]
                assert (nat[False][a["off"]:a["off"] + a["size"]]
                        == nat[True][b["off"]:b["off"] + b["size"]]), (
                    f"{tag}: `--debug` 改了 {nm}（{a['size']}B vs {b['size']}B）—— "
                    "元数据没被忽略，漏进机器码了")
            assert ".debug_line" not in secs[False], f"{tag}: 不带 `--debug` 也落了行表"
            assert ".debug_line" in secs[True], f"{tag}: `--debug` 没落行表（安装包编出来将无源可指）"
            print(f"      {tag}: `--debug` 的 IR 多 {len(ll[True]) - len(ll[False])}B 元数据，"
                  f".text/.data 逐字节同，另加 {len(secs[True]) - len(secs[False])} 个节")
            if not (_clang() and _wsl()):
                continue
            got = []
            for dbg in (False, True):
                elf = td / f"{tag}{int(dbg)}.native"
                elf.write_bytes(nat[dbg])
                got.append(_run_bin(elf, f"{tag}{int(dbg)}", td, timeout=30)[0])
            assert got == [want_rc, want_rc], (
                f"{tag}: debug 档下跑起来不一样 ({got}) —— 期望两只都是 {want_rc}"
                "（L0 那份是「提干净了、分配器都不剩」，L2 那份是「前沿真回退了」）")
            print(f"      {tag}: 两个档位都跑出 rc={want_rc}")


@test
def test_debug_ir_links_the_same_through_the_mirror():
    """**镜像链接器**对 `--debug` 的同一条判据（`docs/210` §7）。

    **Why**：参考实现与自举镜像**各有一套**解析器，而"元数据被忽略"这件事要**两边都成** ——
    只修参考侧的话，用户手上那份（包内那只，`loment/tools/lomelf.lomt`）照样链不出来。
    这条判据喂给镜像的正是 `--debug` 的那一份 IR，产物必须与参考**逐字节相同**。

    **How to apply**：语料取 L2 那一份 —— 它的 IR 同时含 `#dbg_declare`、带 `, !dbg !N`
    附着的 `icmp`/`store`，以及收集器整段运行期，是"元数据混进指令流"最容易出错的形状。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    mir = _mirror()
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        src = td / "dbgl2.lomt"
        src.write_text(_DEBUG_L2_SRC, encoding="utf-8", newline="\n")
        mod = lomentc.load(src)
        deps = lomentc.resolve_deps(mod, ROOT, td, entry=src)
        ll_text = lomentc.emit_llvm(mod, ROOT, deps, debug=True)
        assert "#dbg_declare" in ll_text, "语料没进 debug 档，这条判据在空转"
        want, _ = lomelf.compile_ll(ll_text)
        llrepo = ROOT / "loment" / "build" / "_mirror_dbg.ll"
        elfrepo = ROOT / "loment" / "build" / "_mirror_dbg.elf"
        llrepo.parent.mkdir(parents=True, exist_ok=True)
        try:
            llrepo.write_text(ll_text, encoding="utf-8", newline="\n")
            rc, err = _mirror_run(mir, "loment/build/_mirror_dbg.ll", "loment/build/_mirror_dbg.elf")
            assert rc == 0, f"镜像拒了 `--debug` 的 IR (退出 {rc}): {err[-300:]}"
            nat = elfrepo.read_bytes()
        finally:
            elfrepo.unlink(missing_ok=True)
            llrepo.unlink(missing_ok=True)
        assert nat == want, f"镜像的 `--debug` 产物与参考不同 ({len(nat)}B vs {len(want)}B)"
        print(f"      `--debug` 的 IR: 镜像与参考都出 {len(nat)}B，逐字节同")


#: 只测一件事的 IR：`%j = phi [.., %i]` 与 `%i = phi [.., %i2]` 是**同一前驱上的一对**，
#: `%j` 因此每次回边取 `%i` 的**旧值**。转 3 圈后 `%j` 必须是 2。
_PHI_PAIR_IR = '''define i32 @_start() {
entry:
  br label %loop
loop:
  %i = phi i32 [ 0, %entry ], [ %i2, %body ]
  %j = phi i32 [ 100, %entry ], [ %i, %body ]
  %d = icmp uge i32 %i, 3
  br i1 %d, label %out, label %body
body:
  %i2 = add i32 %i, 1
  br label %loop
out:
  %c = zext i32 %j to i64
  %r = call i64 asm sideeffect "syscall", "={ax},{ax},{di},{si},{dx},~{cx},~{r11},~{memory}"(i64 60, i64 %c, i64 0, i64 0)
  ret i32 0
}
'''


def _objdump() -> str | None:
    """`llvm-objdump` 的落点。判据读行表要它；没有就 SKIP，不假绿。"""
    hit = shutil.which("llvm-objdump")
    if hit:
        return hit
    fallback = Path(r"C:\Program Files\LLVM\bin\llvm-objdump.exe")
    return str(fallback) if fallback.exists() else None


@test
def test_debug_ir_carries_a_line_table_through_lomelf():
    """P0-3：`--debug` 的 IR 经 `lomelf` 出来，`.debug_line`/`.debug_info` 在，地址能映回 `.lomt:行`。

    **Why**：这一格在此之前是**零调试节** —— ELF 侧只剩 `.text/.data/.bss`，PE 侧只剩
    `.text/.idata/.data`（`tools/lomelf.py:8948` 把 `.debug` 列进"丢也无害"）。于是安装包
    （包内 `loment-lomelf.exe`，默认走它、不需要 clang）编出来的程序**无源可指**：F5 只能
    反汇编。判据不依赖 clang：行表由 IR 自己发、链接器自己落。

    **How to apply**：三个断言缺一条就是假绿 ——
      * IR 真的进了 debug 档（有 `!DILocation` 与逐指令 `, !dbg !`），否则判据在空转；
      * 产物的节表里 `.debug_line` 与 `.debug_info` **都在**（`objdump -h` 看得见，不是只写了字节）；
      * `objdump -d -l` 能把**至少两行**不同的源行映回 `dwarfprobe.lomt:行` —— 只落一行说明
        行表退化成"函数首行"，那不算逐指令行表。
    """
    od = _objdump()
    if od is None:
        print("      SKIP: 无 llvm-objdump")
        return
    src = ("module dwarfprobe\nchoose runtime\n\n"
           "fn bump(x: u32) -> u32 {\n"
           "    let y: u32 = x + 1;\n"
           "    return y;\n"
           "}\n\n"
           "fn _start() -> u32 {\n"
           "    let a: u32 = 7;\n"
           "    let b: u32 = bump(a);\n"
           "    return b;\n"
           "}\n")
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        f = td / "dwarfprobe.lomt"
        f.write_text(src, encoding="utf-8", newline="\n")
        mod = lomentc.load(f)
        deps = lomentc.resolve_deps(mod, ROOT, td, entry=f)
        assert not lomentc.check(mod, deps=deps), "语料自己检查不过"
        ll = lomentc.emit_llvm(mod, ROOT, deps, debug=True)
        assert "!DILocation" in ll and ", !dbg !" in ll, "IR 没进 debug 档 —— 判据空转"
        elf, _ = lomelf.compile_ll(ll)
        p = td / "dwarfprobe.elf"
        p.write_bytes(elf)
        secs = {s["name"]: s for s in _elf_sections(elf)}
        assert ".debug_line" in secs, f"没有 .debug_line（今天只有 {sorted(secs)}）"
        assert ".debug_info" in secs, f"没有 .debug_info（今天只有 {sorted(secs)}）"
        dis = subprocess.run([od, "-d", "-l", str(p)],
                             capture_output=True, text=True).stdout
        hits = sorted({int(m) for m in re.findall(r"dwarfprobe\.lomt:(\d+)", dis)})
        assert len(hits) >= 2, f"行表只映回 {hits} 行 —— 不是逐指令的行表"
        print(f"      行表落回 {hits}，节 {sorted(n for n in secs if n.startswith('.debug'))}")


@test
def test_mirror_phi_is_simultaneous():
    """镜像的 **phi 是同时赋值的**（LLVM 语义），不是"按声明顺序读一个写一个"。

    **Why**：同一前驱上的多个 phi 必须**一起**生效。最典型的形状是链表遍历里的那一对
    —— `%cur = phi [.., %nxt]` 与 `%prev = phi [.., %cur]`。一趟顺序写时，先写 `%cur`
    再读 `%cur` 给 `%prev`，`%prev` 拿到的就成了 `%nxt`。

    实测（2026-09-25）：这一条把 `__loment_free` 的空闲链表插入变成**每次都插在头部**
    —— 链表恒为 1 个节点，`free` 过的块再也取不回来；`gc_auto` 的收集器因此回收不掉，
    arena 一路涨到 OOM。**两个实现都错**（`tools/lomelf.py` 与 `loment/tools/lomelf.lomt`），
    而 `loment_p8_test` 一直绿 —— 它比的是**文本**，phi 的语义不在文本里。

    **How to apply**：这份 IR 只测这一件事（3 圈后 `%j` 该得 **2**；顺序写会得 **3**）。
    两半都要：
      * **跑出来的值**：参考实现编出来的产物得 2；
      * **两边的字节**：同一份 IR 过自举镜像，与参考逐字节相同 —— 少了这半，
        `loment/tools/lomelf.lomt` 退回一趟写也照样绿（那正是它当时的状态）。
    """
    if not _wsl():
        print("      SKIP: 无 WSL")
        return
    want_elf, _info = lomelf.compile_ll(_PHI_PAIR_IR)
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        nat = td / "phipair.native"
        nat.write_bytes(want_elf)
        rc, _out = _run_bin(nat, "phipair", td, timeout=20)
    assert rc == 2, (
        f"phi 不是同时赋值：`%j` 得 {rc}（期望 2；顺序写会得 3）。"
        "查 `_emit_phis_then` / `emit_phis` 是不是走了一趟（因果链见 docstring）")
    if not _clang():
        print("      参考侧: phi 同时赋值 (得 2)；自举侧: 无 clang, 跳过字节比对")
        return
    mir = _mirror()
    llrepo = ROOT / "loment" / "build" / "_phipair.ll"
    elfrepo = ROOT / "loment" / "build" / "_phipair.elf"
    try:
        llrepo.write_text(_PHI_PAIR_IR, encoding="utf-8", newline="\n")
        rcm, err = _mirror_run(mir, "loment/build/_phipair.ll", "loment/build/_phipair.elf")
        assert rcm == 0, f"镜像退出 {rcm}: {err[-200:]}"
        natm = elfrepo.read_bytes()
    finally:
        elfrepo.unlink(missing_ok=True)
        llrepo.unlink(missing_ok=True)
    assert natm == want_elf, (
        f"phi 的两份实现不同 ({len(natm)}B vs {len(want_elf)}B) —— "
        "自举侧多半还是有 phi 就一趟写")
    print("      phi 同时赋值: 参考得 2, 自举侧逐字节相同")


#: `#1060`：一个 1 MiB 的 `zeroinitializer` 全局**不许**被物化进镜像的固定暂存。
#: 自举链接器原来对"全零"也走 `emit_init`，把类型大小的零字节真的写进数据缓冲 ——
#: 1 MiB 之后（`jrt`/java 分配器就是这个形状）表被整片冲掉，症状是几条街以外的
#: "undefined label: @msg"。这份 IR 先写一句 `ok` 再退出 0：修好得 0 + `ok`，
#: 没修则在链接期报一句不相干的未定义标签。
_BIG_ZERO_IR = """\
@big = internal global [1048576 x i8] zeroinitializer
@msg = internal constant [3 x i8] c"ok\\0A\\00"

define internal void @_start() {
entry:
  %p = getelementptr [3 x i8], ptr @msg, i32 0, i32 0
  %pi = ptrtoint ptr %p to i64
  %w = call i64 asm sideeffect "syscall", "={ax},{ax},{di},{si},{dx},~{cx},~{r11},~{memory}"(i64 1, i64 1, i64 %pi, i64 3)
  %x = call i64 asm sideeffect "syscall", "={ax},{ax},{di},{si},{dx},~{cx},~{r11},~{memory}"(i64 60, i64 0, i64 0, i64 0)
  ret void
}
"""


@test
def test_mirror_keeps_a_mebibyte_zero_global_out_of_its_tables():
    """A 1 MiB zero global stays in bss; it must not overwrite the mirror's tables."""
    if not _wsl():
        print("      SKIP: 无 WSL")
        return
    mir = _mirror()
    llrepo = ROOT / "loment" / "build" / "_bigzero.ll"
    elfrepo = ROOT / "loment" / "build" / "_bigzero.elf"
    try:
        llrepo.write_text(_BIG_ZERO_IR, encoding="utf-8", newline="\n")
        rcm, err = _mirror_run(mir, "loment/build/_bigzero.ll", "loment/build/_bigzero.elf")
        assert rcm == 0, f"镜像退出 {rcm}: {err[-300:]}"
        with tempfile.TemporaryDirectory() as tds:
            rc, out = _run_bin(elfrepo, "bigzero", Path(tds))
    finally:
        elfrepo.unlink(missing_ok=True)
        llrepo.unlink(missing_ok=True)
    assert rc == 0 and out == b"ok\n", f"rc={rc} out={out!r}"
    print("      1 MiB 零全局进 bss，后面的字符串标签照常解析")


#: `#313`：GEP 的下标是**符号扩展**的（LLVM LangRef）。`@g[6] - 4` 该落在 `@g[2]`；
#: 零扩展让它落到 `@g[6] + 4294967292` —— 4 GiB 之外，读它就是 SIGSEGV（139，零输出）。
#: 程序把 42 写在 `@g[2]`，再从那个负偏移读回来当退出码：**修好得 42，没修得 139**。
_NEG_GEP_IR = """\
@g = internal global [8 x i8] zeroinitializer

define i32 @_start() {
entry:
  %g2 = getelementptr [8 x i8], ptr @g, i32 0, i32 2
  store i8 42, ptr %g2
  %p = getelementptr [8 x i8], ptr @g, i32 0, i32 6
  %q = getelementptr i8, ptr %p, i32 -4
  %v = load i8, ptr %q
  %z = zext i8 %v to i32
  %c = zext i32 %z to i64
  %r = call i64 asm sideeffect "syscall", "={ax},{ax},{di},{si},{dx},~{cx},~{r11},~{memory}"(i64 60, i64 %c, i64 0, i64 0)
  ret i32 0
}
"""


@test
def test_a_negative_gep_index_is_sign_extended():
    """负的 `i32` 下标**不许被零扩展**（`#313`）—— 两半都要，缺哪一半都会漏一种错法。

    **Why**：`Emitter.get` 的契约是"零扩展到 64 位，符号语义在用到的地方显式 `sext`"
    （它自己的 docstring 就这么写）—— 而 GEP 的下标**恰好就是要符号的那一处**，那里却
    调了 `get`。`-4` 于是变成 `+4294967292`：地址跑到 4 GiB 之外，撞了就是 SIGSEGV。
    结构体那条路不受影响（`field_offset` + `alu_ri`，那条本来就符号扩展），所以这是
    **同一个函数里两条路打架**，不是设计如此。

    **How to apply**：
      * **行为那一半**（参考实现）：编出来跑，退出码该是 **42**；没修是 **139**。
      * **孪生那一半**（`loment/tools/lomelf.lomt`）：同一份 IR 过自举镜像，与参考
        **逐字节相同**。少了这一半，只修 Python 那一侧也照样绿 —— 而两份实现打架正是
        这个仓最不该出现的东西（比**文本**的那类判据抓不到它）。
    """
    if not _wsl():
        print("      SKIP: 无 WSL")
        return
    want_elf, _info = lomelf.compile_ll(_NEG_GEP_IR)
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        nat = td / "neggep.native"
        nat.write_bytes(want_elf)
        rc, _out = _run_bin(nat, "neggep", td, timeout=20)
    assert rc == 42, (
        f"负数 GEP 下标没被符号扩展：退出码 {rc}（期望 42；139 = SIGSEGV，即地址跑到 4 GiB 外）。"
        "查 `tools/lomelf.py` 的 `_gep` 是不是还在用 `self.get` 而不是 `self.get_signed`")
    if not _clang():
        print("      参考侧: 负下标符号扩展 (得 42)；自举侧: 无 clang, 跳过字节比对")
        return
    mir = _mirror()
    llrepo = ROOT / "loment" / "build" / "_neggep.ll"
    elfrepo = ROOT / "loment" / "build" / "_neggep.elf"
    try:
        llrepo.write_text(_NEG_GEP_IR, encoding="utf-8", newline="\n")
        rcm, err = _mirror_run(mir, "loment/build/_neggep.ll", "loment/build/_neggep.elf")
        assert rcm == 0, f"镜像退出 {rcm}: {err[-200:]}"
        natm = elfrepo.read_bytes()
    finally:
        elfrepo.unlink(missing_ok=True)
        llrepo.unlink(missing_ok=True)
    assert natm == want_elf, (
        f"两份实现不同 ({len(natm)}B vs {len(want_elf)}B) —— 自举侧多半还在零扩展那个负下标")
    print("      负 GEP 下标: 参考得 42, 自举侧逐字节相同")


@test
def test_gc_manual_free_list_recycles():
    """`gc_manual` 的**空闲链表真的被复用**（不只是前沿回退）—— 判据是**一对**程序。

    **Why**：`test_free_really_reclaims` 测的是**前沿回退**（LIFO：分配—释放—再分配，
    被释放的那块正好顶着前沿）。那条在**空闲链表**整条坏掉时照样绿 —— 链表只在
    "放掉的块**不是**栈顶"时才起作用。

    **How to apply**：循环里同时握两个块 —— `cur` 是新分配的（**它就是栈顶**），
    `prev` 是上一圈那个；`free(prev)` 时 `cur` 还活着，于是**回退永远不触发**
    （回退要求被释放的块顶着前沿），回收只能来自链表复用。
      * 带 `free`   → 跑完，退出码 7（`s == 12000`：每圈读**活着**的 `cur`，都是 3）；
      * 不带 `free` → **必须崩**（rc = 132，arena 耗尽）。这一半是**证伪**：
        它保证"跑通"不是"反正都跑得通"。

    **读的是 `cur`，不是 `free` 之后的 `prev`**（2026-10-19，#789）：`free` 现在会把
    载荷擦成 0，复用出来的块**按契约**不再带回上一任的字节。原先那句
    `s + load8(prev, 0)` 是一条 use-after-free 观察 —— 它测的是"被释放的内存还留着
    旧值"，与"链表复用"无关，而且在擦除落地后必然读到 0。复用与否由**跑不跑得完**
    判定（链表坏了 → arena 耗尽 → 132）。

    实测（2026-09-25）：这条在 phi 修好之前是 **rc = 132** —— 那时的链表恒为 1 个节点。
    """
    if not _wsl():
        print("      SKIP: 无 WSL")
        return
    # ⚠ 这份夹具**故意**读一块刚 `free` 掉的块（它测的是空闲链表的**复用**：值在复用
    # 之前还在）。E029 从默认档 `lms_full` 起就开着，所以这里显式降到「只要管理器」
    # 那一档 —— 关掉的是那条检查，不是这条判据要测的分配器行为（`docs/270` §6）。
    body = ("module gclist\nchoose gc_manual\nchoose lms_manage_only_admin\n"
            "choose runtime\n\nfn _start() {\n"
            "    let prev: ptr = alloc(64);\n"
            "    store8(prev, 0, 3);\n"
            "    let i: u32 = 0;\n"
            "    let s: u32 = 0;\n"
            "    while i < 4000 {\n"
            "        let cur: ptr = alloc(64);\n"
            "        store8(cur, 0, 3);\n"
            "        s = s + load8(prev, 0);\n"
            "        %s"
            "        prev = cur;\n"
            "        i = i + 1;\n"
            "    }\n"
            "    if s == 12000 {\n        syscall4(60, 7, 0, 0);\n    }\n"
            "    syscall4(60, 3, 0, 0);\n}\n")
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        got = []
        for tag, extra in (("free", "free(prev);\n        "), ("nofree", "")):
            src = td / f"{tag}.lomt"
            src.write_text(body % extra, encoding="utf-8", newline="\n")
            ll = _ref_ir(src, td)
            blob, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
            nat = td / f"{tag}.native"
            nat.write_bytes(blob)
            got.append(_run_bin(nat, f"list_{tag}", td, timeout=30)[0])
    assert got[0] == 7, (
        f"带 `free` 的那只没跑通：退出码 {got[0]}（期望 7）。"
        "峰值只有两块、总量 4000×72 B ≈ 288 KB —— 跑不通就说明链表没复用"
        "（回退在这儿帮不上忙：被释放的块从来不是栈顶）")
    assert got[1] != 7, (
        f"**不带 `free` 的那只也跑通了**（退出码 {got[1]}）—— 那这条判据测不出链表复用："
        "arena 没被耗尽，说明它比 288 KB 大得多")
    print(f"      带 free 跑通 (rc={got[0]})；不带 free 耗尽 (rc={got[1]}) —— 链表复用是真的")


@test
def test_gc_auto_collects_while_manual_exhausts():
    """`choose gc_auto` 的收集器**真的回收**（`docs/210` §2.1）—— 判据是**一对**程序。

    **Why**：静态判据能钉住"收集器发了、挂点挂了"，却对"收集器是个空函数"照样绿。
    这一条是那一半：跑起来看。

    **How to apply**：两只程序**逐字同源**，只差 `choose` 那一行。循环里每圈漏掉一块
    64 字节、只留 `a` 一块活到末尾（末尾 `load8(a, 0) == 5` 就是"活块没被误回收"的
    守门）。总量 20000×72 B ≈ 1.4 MB，而 arena 只有 64 KiB：
      * `gc_auto` → **跑完**（rc = 7）；
      * `gc_manual` → **必然耗尽**（rc = 132，abort）。这一半是**证伪**：arena 没被
        撑爆就说明它比 1.4 MB 大得多，那这条判据什么也没测。

    **端到端**：IR 过的是**包内镜像链接器**（`lomelf.compile_ll`）。

    ⚠ **这条判据的边界**（别当成"收集器万能"）：触发按**分配量**（32 KiB）记，
    而 arena 是 64 KiB —— 所以**活集超过约 32 KB 的程序今天照样会耗尽**。
    这是明写的限制（`docs/210` §7），不是本判据能证的东西。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    body = ("module gcauto\n%s\nchoose runtime\n\nfn _start() {\n"
            "    let a: ptr = alloc(8);\n"
            "    store8(a, 0, 5);\n"
            "    let i: u32 = 0;\n"
            "    while i < 20000 {\n"
            "        let t: ptr = alloc(64);\n"
            "        store8(t, 0, 1);\n"
            "        i = i + 1;\n"
            "    }\n"
            "    if load8(a, 0) == 5 {\n        syscall4(60, 7, 0, 0);\n    }\n"
            "    syscall4(60, 3, 0, 0);\n}\n")
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        got = []
        for tag, ch in (("auto", "choose gc_auto"), ("manual", "choose gc_manual")):
            src = td / f"{tag}.lomt"
            src.write_text(body % ch, encoding="utf-8", newline="\n")
            ll = _ref_ir(src, td)
            blob, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
            nat = td / f"{tag}.native"
            nat.write_bytes(blob)
            got.append(_run_bin(nat, f"auto_{tag}", td, timeout=60)[0])
    assert got[0] == 7, (
        f"`gc_auto` 那一只没跑完：退出码 {got[0]}（期望 7）。要么收集器没被调用，"
        "要么它没真的回收（标记/清扫/前沿回退任一处坏了），要么它把活块也收了")
    assert got[1] != 7, (
        f"**`gc_manual` 那一只也跑通了**（退出码 {got[1]}）—— 那这条判据测不出回收："
        "arena 没被耗尽，说明它比 1.4 MB 大得多")
    print(f"      auto 跑通 (rc={got[0]}，1.4 MB 请求过 64 KiB arena)；"
          f"manual 耗尽 (rc={got[1]}) —— 自动回收是真的")


#: `#1465` 的语料：两个 `alloc` 挤在**同一个表达式**里。`tag` 往第一块写哨兵 7，第二个
#: `alloc` 的钩子若正好在两者之间收，第一块没有被任何具名槽引用（它只在 `%tN` 里）——
#: 修之前它在 12000 轮里丢 11 次（退出码就是次数），修之后一次都不丢。
_SPILL_SRC = ("module gcspill\n%s\nchoose runtime\n\n"
              "fn tag(a: ptr) -> ptr {\n"
              "    store8(a, 0, 7);\n"
              "    return a;\n"
              "}\n\n"
              "fn check(a: ptr, b: ptr) -> u32 {\n"
              "    store8(b, 0, 9);\n"
              "    return load8(a, 0) as u32;\n"
              "}\n\n"
              "fn _start() {\n"
              "    let i: u32 = 0;\n"
              "    let bad: u32 = 0;\n"
              "    let sz: u32 = 16;\n"
              "    while i < 12000 {\n"
              "        let r: u32 = check(tag(alloc(sz)), alloc(sz));\n"
              "        if r != 7 {\n            bad = bad + 1;\n        }\n"
              "        i = i + 1;\n"
              "    }\n"
              "    syscall4(60, bad as u64, 0, 0);\n"
              "}\n")


@test
def test_a_temporary_allocation_survives_a_collection():
    """只活在 SSA 临时值里的分配结果**活得过收集**（`#1465`）—— 退出码 0。

    **Why**：根表登记的是**具名槽**的地址；表达式里的临时值不是根。`f(tag(alloc(sz)),
    alloc(sz))` 的第一块因此活不过第二次分配里的那次收集 —— 被清扫、载荷被 `free`
    擦成 0（`#789`），读回来是 0 而不是哨兵 7。修法给每个分配站点一个 spill 槽。

    **配对的另一半**：同一份源换 `gc_manual` **必然耗尽**（退出码 132）—— 它证明这次
    跑的分配量真的超过了 64 KiB arena，所以 `gc_auto` 那只跑完就意味着收集确实发生了。

    **红过的证据**：修之前 `gc_auto` 那只退出码是 **11**（12000 轮、约 11 次收集落在
    两次分配之间）；把第一块换成具名局部（`let a: ptr = tag(alloc(sz))`）就回到 0。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        got = []
        for tag, ch in (("auto", "choose gc_auto"), ("alpha", "choose gc_auto_alpha"),
                        ("manual", "choose gc_manual")):
            src = td / f"{tag}.lomt"
            src.write_text(_SPILL_SRC % ch, encoding="utf-8", newline="\n")
            ll = _ref_ir(src, td)
            blob, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
            nat = td / f"{tag}.native"
            nat.write_bytes(blob)
            got.append(_run_bin(nat, f"spill_{tag}", td, timeout=60)[0])
    assert got[0] == 0, (
        f"`gc_auto` 那只丢了 {got[0]} 次哨兵 —— 分配结果没进根表，收集器把它当垃圾收了")
    assert got[1] == 0, f"`gc_auto_alpha` 那只丢了 {got[1]} 次哨兵（根表是两档共用的）"
    assert got[2] != 0, (
        f"**`gc_manual` 那只也跑通了**（退出码 {got[2]}）—— 那这条判据测不出收集："
        "12000 轮 × 2 次 32 字节 ≈ 768 KB，arena 只有 64 KiB，必然耗尽")
    print(f"      auto/alpha 哨兵一次没丢 (rc=0)；manual 耗尽 (rc={got[2]})")


#: `#367` 的语料：**一次 `alloc` 都不写**，只靠 `str_concat` 分配。6000 次拼接 × 16 字节
#: （8 的请求取整成 16）≈ 94 KB，**远远**过 64 KiB arena。
#:
#: **后缀为什么是 4 字节、而不是当年那个 40**：这一格原先是 40 字节，用来**绕开**时钟的
#: 缺陷 —— 触发按**请求字节**计，而堆按**块字节**消耗（请求 + 8 字节头、再向上取整到 8）；
#: 4 字节后缀那个比值是 2，于是计数器攒到 32768 的那一刻 arena 也正好满，`gc_auto` 会
#: **先耗尽后收集**，判据变成在测那个比值而不是在测触发。**时钟修好之后**（它算的就是分配器
#: 真正吃掉的那两行 `(sz + 15) & -8`）那个绕开不再需要，于是回到 4 字节 —— 这一版才
#: **钉得住**这个修复：把时钟改回只数载荷，`gc_auto` 那一只立刻变 132。
#: （`gc_auto_alpha` 两种后缀都一样过 —— 它另有一条**空间触发**，不靠这个计数器。）
_CONCAT_ONLY_SRC = (
    "module concatonly\n%s\nchoose runtime\n\n"
    "fn _start() {\n"
    "    let s: str = \"abcd\";\n"
    "    let i: u64 = 0;\n"
    "    while i < 6000 {\n"
    "        let t: str = str_concat(s, \"efgh\");\n"
    "        i = i + 1;\n"
    "    }\n"
    "    syscall4(60, 7, 0, 0);\n"
    "}\n")


@test
def test_a_concat_only_program_still_collects():
    """只靠 `str_concat` 分配的程序也**必须**触发收集（`#367`）—— 两档各一只，退出码 7。

    **Why**：触发原先只发在 `alloc` 的**调用点**上（`lomentc.py` 的 `builtin()` 那一支、
    `codegen.lomt` 的 `alloc` 分支），而 `str_concat` 走的是**同一个** `alloc_ir` /
    `emit_alloc_seq`，却**不经过**那两处 —— 于是它分配的字节**不计入**那个计数器。
    两档都中，而且 alpha 也救不了：它的自适应阈值与**空间触发**都住在
    `__loment_maybe_collect` 里，而那个函数**一次都不会被调用**。

    改法：把触发挪进共用的分配发射里（`alloc_ir` / `emit_alloc_seq`）—— 于是**每一次**
    分配都计数。对只含 `alloc` 的程序，发出的字节**完全不变**（顺序与实参同值）。

    **How to apply**：这只语料里**一个 `alloc` 都没有**，这正是它的证伪力所在。
    静态那一半钉"调用点存在"（修前 `call void @__loment_maybe_collect` 出现 **0** 次
    —— 函数定义在，没人调）；动态那一半钉"跑得完"（修前 rc=132 耗尽，修后 rc=7）。
    两半都要，因为"定义在"这件事会让人误以为它被调了。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        got = {}
        calls = {}
        for tier in ("gc_auto", "gc_auto_alpha"):
            src = td / f"{tier}.lomt"
            src.write_text(_CONCAT_ONLY_SRC % f"choose {tier}", encoding="utf-8", newline="\n")
            ll = _ref_ir(src, td)
            text = ll.read_text(encoding="utf-8")
            calls[tier] = text.count("call void @__loment_maybe_collect")
            blob, _info = lomelf.compile_ll(text)
            nat = td / f"{tier}.native"
            nat.write_bytes(blob)
            got[tier] = _run_bin(nat, f"concat_{tier}", td, timeout=60)[0]
    nocall = [k for k, v in calls.items() if v == 0]
    assert not nocall, (
        f"这些档位里 `__loment_maybe_collect` **一次都没被调用**（{nocall}）—— 触发只发在 "
        "`alloc` 调用点上，而这只语料里没有 `alloc`，于是收集永远不会发生")
    bad = [f"{k}={v}" for k, v in got.items() if v != 7]
    assert not bad, (
        f"只拼字符串的程序没跑完（{', '.join(bad)}；期望都是 7，132 = arena 耗尽）。"
        "成因：`str_concat` 的分配不计入触发计数")
    print(f"      gc_auto 触发调用 {calls['gc_auto']} 次 / gc_auto_alpha {calls['gc_auto_alpha']} 次，"
          "两档都跑完（无 `alloc` 的语料）")


@test
def test_collection_keeps_blocks_that_were_already_free():
    """**回收必须留住"回收之前就已经空闲"的块**（`FujoJTOP/loment#366`）—— 判据是**三只**。

    **Why**：`test_gc_auto_collects_while_manual_exhausts` 只测"垃圾能被收回来"。回收那一趟在
    收垃圾之前会**把空闲链表清空**（`__loment_collect` 与 `__loment_minor` 原先各一句
    `store i32 0, ptr @__loment_freehead`），指望清扫把每一块**重新挂回去**。而清扫走的是
    `__loment_free`，它有一条守卫：**只在块头 `next` 是负数（借出态）时才链接**（`#164`）——
    已经空闲的块头里存的正是链表后继，守卫直接返回。于是"清空 + 重挂"只重挂了这一趟
    **新死**的块，**上一趟之前就空闲的块从此谁都找不着**：既不在链表上、也不在前沿里。
    （落地时那两行是**直接删掉**的 —— 既然守卫本身已经挡住了双重插入，重置就只剩下丢块这一件事。
    另一条判据 `test_a_collection_keeps_the_free_list` 直接量那件事，本条量的是它的**后果**。）

    **How to apply**：循环里只握一块活块（`p`），每圈分配一块新的、再把**上一块** `free` 掉 ——
    被 `free` 的那一块在回收发生时**没有任何根指着它**（槽 `p` 已经改指新块），所以它正是
    "已经空闲、应当留在链上"的那一类。每圈 8008 字节，跑 300 圈 = 2.4 MB，而 arena 只有 64 KiB：
      * `gc_auto` **+ `free`** → **跑完**（rc = 7）：链表在回收之后仍在，分配一直命中它；
      * `gc_manual` + `free` → **跑完**（rc = 7）：这一只钉住"程序本身是能跑的" —— 少了它，
        第一只红了会分不清是"回收吃掉了链表"还是"这份程序本来就装不下"；
      * `gc_manual` + **不 `free`** → **必须崩**（rc = 132）：这一半是**证伪** —— 它证明 arena
        确实装不下 2.4 MB，所以上面两只的 7 不是"反正都跑得通"。

    实测（2026-10-15）：修之前第一只是 **rc = 132**（约八次回收就把 64 KiB 丢光）。
    """
    if not _wsl():
        print("      SKIP: 无 WSL")
        return
    body = ("module freesurvive\n%s\nchoose runtime\n\nfn _start() {\n"
            "    let p: ptr = alloc(8000);\n"
            "    store8(p, 0, 9);\n"
            "    let i: u32 = 0;\n"
            "    while i < 300 {\n"
            "        let q: ptr = alloc(8000);\n"
            "        store8(q, 0, 9);\n"
            "        %s"
            "        p = q;\n"
            "        i = i + 1;\n"
            "    }\n"
            "    if load8(p, 0) == 9 {\n        syscall4(60, 7, 0, 0);\n    }\n"
            "    syscall4(60, 3, 0, 0);\n}\n")
    cases = (("auto", "choose gc_auto", "free(p);\n        "),
             ("manual", "choose gc_manual", "free(p);\n        "),
             ("manual_nofree", "choose gc_manual", ""))
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        got = []
        for tag, tier, extra in cases:
            src = td / f"{tag}.lomt"
            src.write_text(body % (tier, extra), encoding="utf-8", newline="\n")
            ll = _ref_ir(src, td)
            blob, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
            nat = td / f"{tag}.native"
            nat.write_bytes(blob)
            got.append(_run_bin(nat, f"freesurvive_{tag}", td, timeout=60)[0])
    assert got[0] == 7, (
        f"`gc_auto` 那一只没跑完：退出码 {got[0]}（期望 7）。回收把**已经空闲的块**丢了 ——"
        "列表在进清扫之前被清空，而清扫只有'重新挂'那一半才补得回来")
    assert got[1] == 7, (
        f"`gc_manual` 那一只没跑完：退出码 {got[1]}（期望 7）—— 这一只不收集，它的失败"
        "说明这份程序本身就装不下，下面那条对 `gc_auto` 的判断不成立")
    assert got[2] != 7, (
        f"**不 `free` 的那一只也跑通了**（退出码 {got[2]}）—— 那这条判据测不出什么："
        "arena 装得下 2.4 MB，前两只的 7 是'反正都跑得通'")
    print(f"      auto 跑通 (rc={got[0]})；manual 跑通 (rc={got[1]})；"
          f"manual 不 free 耗尽 (rc={got[2]}) —— 回收没吃掉空闲链表")


@test
def test_every_alloc_site_arms_the_collector():
    """**`str_concat` 的分配点也要问一句"该收了没有"**（`FujoJTOP/loment#367`）—— 判据是**一对**。

    **Why**：触发（`@__loment_maybe_collect`）原先只挂在 `alloc` 这个**内建**的发射点上，
    而 `str_concat` 走的是同一个分配函数、却不经过那个点 —— 于是一份**只拼字符串**、自己
    从不 `alloc` 的程序，`@__loment_gcbytes` 永远是 0，**收集器一次都不会被叫醒**，arena 撑爆。
    要钉的就是"每个分配点都得问"。

    **How to apply**：每圈 `str_concat(a, a)` 拼出一条 32 字节的新串、结果覆盖旧值（旧串立刻成
    垃圾），活集恒为 32 字节。跑 10000 圈 = 320 KB 请求，arena 64 KiB：
      * `gc_auto` → **跑完**（rc = 7）；
      * `gc_manual` → **必须崩**（rc = 132）：这一半是**证伪**，证明 320 KB 确实装不下。

    端到端：IR 过的是**包内镜像链接器**（`lomelf.compile_ll`）。实测（2026-10-15）：
    修之前 `gc_auto` 那只也是 **rc = 132** —— 一份 `alloc` 一次都不调的程序，
    收集器从头到尾没被叫醒过。
    """
    if not _wsl():
        print("      SKIP: 无 WSL")
        return
    body = ("module concatgc\n%s\nchoose runtime\n\nfn _start() {\n"
            "    let a: str = \"0123456789abcdef\";\n"
            "    let s: str = str_concat(a, a);\n"
            "    let i: u32 = 0;\n"
            "    while i < 10000 {\n"
            "        s = str_concat(a, a);\n"
            "        i = i + 1;\n"
            "    }\n"
            "    if str_len(s) == 32 {\n        syscall4(60, 7, 0, 0);\n    }\n"
            "    syscall4(60, 3, 0, 0);\n}\n")
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        got = []
        for tag, tier in (("auto", "choose gc_auto"), ("manual", "choose gc_manual")):
            src = td / f"{tag}.lomt"
            src.write_text(body % tier, encoding="utf-8", newline="\n")
            ll = _ref_ir(src, td)
            blob, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
            nat = td / f"{tag}.native"
            nat.write_bytes(blob)
            got.append(_run_bin(nat, f"concatgc_{tag}", td, timeout=60)[0])
    assert got[0] == 7, (
        f"`gc_auto` 那一只没跑完：退出码 {got[0]}（期望 7）。这份程序一次 `alloc` 都不调，"
        "只有 `str_concat` 在分配 —— 它的分配点没问'该收了没有'，收集器就不会跑")
    assert got[1] != 7, (
        f"**`gc_manual` 那一只也跑通了**（退出码 {got[1]}）—— 那这条判据测不出回收："
        "arena 没被耗尽，说明它比 320 KB 大得多")
    print(f"      auto 跑通 (rc={got[0]}，320 KB 请求过 64 KiB arena)；"
          f"manual 耗尽 (rc={got[1]}) —— 拼接也在触发")


@test
def test_a_recycled_block_does_not_derail_the_walks():
    """**复用一块空闲块之后，块头的"记录尺寸"必须仍是它的实际跨度**（`FujoJTOP/loment#368`）。

    **Why**：`__loment_alloc` 的 `take` 原先在 `taken:` 里**无条件**把块头的 size 写成
    `%need`。真拆了的时候那是对的（余下那截在 `cur + need` 处另立了一块），**不拆**的时候
    就是错的：块的跨度仍是 `%bsz`，记录尺寸却小了 `%bsz - %need`（< 16 字节，所以没拆）。
    于是**每一趟按 size 往前走的遍历**（首次适配、清扫、传播、收集器清标记那两趟）都从
    `cur + need` 继续 —— 那不是下一块，是**块的内部**。载荷里那些字多半是 0 ⇒ `i += 0`
    ⇒ **死循环**（实测：2 分钟不返回；`perf` 的样本全落在收集器清标记那一趟的小循环里）。
    那几十个字节也从此谁都找不到（既不在链上、也不在前沿里）。

    **How to apply**：语料取自 `#368` —— 每圈拼一条 8 字节的串（分配后立刻 `free`），再分配
    一块 16 字节的；被 `free` 的那一块随后会被**复用**，而 `24 - 16 = 8 < 16` 正好走**不拆**
    那条路。跑 4097 圈，两次回收之后遍历就会失步。
      * `gc_auto` → **跑完**（rc = 7）；修之前它**在第二次回收上不返回**（rc = 124，被 timeout
        杀掉 —— 所以这里的超时是判据的一部分，不是保险丝）；
      * `gc_manual` → **必须崩**（rc = 132）：这一半是**证伪** —— 它证明这份程序确实有约
        98 KB 的请求要过 64 KiB 的 arena，跑通不是"反正都跑得通"。

    端到端：IR 过的是**包内镜像链接器**（`lomelf.compile_ll`）。
    """
    if not _wsl():
        print("      SKIP: 无 WSL")
        return
    body = ("module reuseextent\n%s\nchoose runtime\n\nconst SZ: u32 = 16;\n\n"
            "fn _start() {\n"
            "    let s: str = \"abcd\";\n"
            "    let esc: ptr = alloc(SZ);\n"
            "    store8(esc, 0, 1);\n"
            "    let i: u64 = 0;\n"
            "    while i < 4097 {\n"
            "        let t: str = str_concat(s, \"efgh\");\n"
            "        free(str_ptr(t));\n"
            "        let q: ptr = alloc(SZ);\n"
            "        store8(q, 0, 2);\n"
            "        esc = q;\n"
            "        i = i + 1;\n"
            "    }\n"
            "    syscall4(60, 7, 0, 0);\n}\n")
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        got = []
        for tag, tier in (("auto", "choose gc_auto"), ("manual", "choose gc_manual")):
            src = td / f"{tag}.lomt"
            src.write_text(body % tier, encoding="utf-8", newline="\n")
            ll = _ref_ir(src, td)
            blob, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
            nat = td / f"{tag}.native"
            nat.write_bytes(blob)
            got.append(_run_bin(nat, f"reuseextent_{tag}", td, timeout=30)[0])
    assert got[0] == 7, (
        f"`gc_auto` 那一只没跑完：退出码 {got[0]}（期望 7）。124 = 被 timeout 杀掉，也就是"
        "**在第二次回收上不返回** —— 有一块被复用之后记录尺寸与实际跨度对不上，"
        "收集器清标记那一趟掉进块内部、读到 size=0 就原地打转")
    assert got[1] != 7, (
        f"**`gc_manual` 那一只也跑通了**（退出码 {got[1]}）—— 那这条判据测不出什么："
        "arena 装得下这约 98 KB 请求，上面那只的 7 不是回收换来的")
    print(f"      auto 跑通 (rc={got[0]})；manual 耗尽 (rc={got[1]}) —— 复用没有让遍历失步")


@test
def test_a_promoted_buffer_is_scanned():
    """**L0 提升到栈上的那块缓冲，里面的字也要被根扫看到**（`FujoJTOP/loment#362`）。

    **Why**：`choose gc_auto_alpha` 的 L0 把 `let NAME: ptr = alloc(<字面量>)` 提到栈上，
    于是那个局部槽里存的是**栈**地址。根扫是这么判的：`rdo = 槽里的值 − @__loment_heap`，
    `ult 65536` 才当堆内地址 —— 栈地址减出来是个巨大的无符号数，**直接跳过**。
    而 `__loment_propagate` 只在堆里走。两者合起来：**那块缓冲的内容从来没人扫**。

    而 L0 的规则**并不禁止**缓冲里装堆指针：`_ptr_only_uses` 会把"只解引用"的用户函数
    （这里就是 `wr64`）吸收进安全集，于是它能把任意 u64 写进缓冲 —— 那正是容器会做的事。
    只被缓冲里那 8 个字节指着的对象，于是被当垃圾收掉，块还被复用，程序读回的是别人的字节。

    **How to apply**：语料取自 `#362`。`hold` 是 L0 候选（`alloc(8)` 字面量、只经由 `wr64`
    解引用）；目标 `t` 唯一的引用就是写进 `hold` 的那 8 个字节；末尾那个 `alloc(32)`
    （块长 40 B，全程序只有目标用这个尺寸）是**探测块** —— 对象真被收了，它就一定落在
    目标那块上、把载荷盖成 200。三只同源程序：
      * `alpha` + 写进去 → **跑完**（rc = 7）；修之前是 **rc = 3**（读回 200）；
      * `alpha` + **不写** → **必须不是 7**：这一半是**证伪** —— 没有那 8 个字节，对象本就
        该被收，探测块就该盖掉它。少了这一半，"跑完"可能只是探测块什么也没盖到；
      * `auto` + 写进去 → **跑完**（rc = 7）：那一档没有 L0，堆块照常被扫，
        是 issue 里那一对里的另一半。

    端到端：IR 过的是**包内镜像链接器**（`lomelf.compile_ll`）。
    """
    if not _wsl():
        print("      SKIP: 无 WSL")
        return
    body = ("module l0hole\n%s\nchoose runtime\n\n"
            "fn junk() -> u64 {\n"
            "    let p: u64 = alloc(16) as u64;\n"
            "    store8(p as ptr, 0, 200);\n"
            "    return p;\n}\n\n"
            "fn wr64(p: ptr, o: u32, v: u64) -> u32 {\n"
            "    store8(p, o, (v & 255) as u8);\n"
            "    store8(p, o + 1, ((v >> 8) & 255) as u8);\n"
            "    store8(p, o + 2, ((v >> 16) & 255) as u8);\n"
            "    store8(p, o + 3, ((v >> 24) & 255) as u8);\n"
            "    store8(p, o + 4, ((v >> 32) & 255) as u8);\n"
            "    store8(p, o + 5, ((v >> 40) & 255) as u8);\n"
            "    store8(p, o + 6, ((v >> 48) & 255) as u8);\n"
            "    store8(p, o + 7, ((v >> 56) & 255) as u8);\n"
            "    return 0;\n}\n\n"
            "fn _start() {\n"
            "    let hold: ptr = alloc(8);\n"
            "    let t: u64 = alloc(32) as u64;\n"
            "    store8(t as ptr, 0, 7);\n"
            "%s"
            "    let i: u32 = 0;\n"
            "    while i < 4000 { let _a: u64 = junk(); i = i + 1; }\n"
            "    let probe: u64 = alloc(32) as u64;\n"
            "    store8(probe as ptr, 0, 200);\n"
            "    if load8(t as ptr, 0) == 7 { syscall4(60, 7, 0, 0); }\n"
            "    syscall4(60, 3, 0, 0);\n}\n")
    cases = (("alpha", "choose gc_auto_alpha", "    wr64(hold, 0, t);\n"),
             ("alpha_nowrite", "choose gc_auto_alpha", ""),
             ("auto", "choose gc_auto", "    wr64(hold, 0, t);\n"))
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        got = []
        for tag, tier, extra in cases:
            src = td / f"{tag}.lomt"
            src.write_text(body % (tier, extra), encoding="utf-8", newline="\n")
            ll = _ref_ir(src, td)
            blob, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
            nat = td / f"{tag}.native"
            nat.write_bytes(blob)
            got.append(_run_bin(nat, f"l0hole_{tag}", td, timeout=30)[0])
    assert got[0] == 7, (
        f"`gc_auto_alpha` 那一只读到 {got[0]}（期望 7）—— 目标被收了。提升后的缓冲是一块"
        "**栈**内存，它的槽里存的是栈地址，根扫按'减堆基址、小于 arena'判，于是整块缓冲"
        "从来没人扫；只被它指着的对象就成了垃圾")
    assert got[1] != 7, (
        f"**不写那 8 个字节的那一只也跑通了**（退出码 {got[1]}）—— 那这条判据测不出什么："
        "没有那 8 个字节，对象本来就该被收，探测块就该盖掉它")
    assert got[2] == 7, (
        f"`gc_auto` 那一只读到 {got[2]}（期望 7）—— 那一档没有 L0，堆块照常被扫，"
        "不该在这里出问题（issue 里的另一半正是它）")
    print(f"      alpha 跑通 (rc={got[0]})；alpha 不写就不保 (rc={got[1]})；"
          f"auto 跑通 (rc={got[2]}) —— 提升缓冲的字在根扫里")


@test
def test_a_promoted_buffer_larger_than_the_root_table_runs():
    """**一块 8 KiB 的 L0 缓冲不该把根表撑爆**（`#1655`）。

    **Why**：`#362` 的修法给提升缓冲的**每个 8 字节字**登记一格根表。根表是 1024 格，
    于是一块 `alloc(8192)`（1024 个字）自己就填满 —— 运行时那条 `rootn > 1024` 走
    `__loment_abort`，退出码 132、stderr 一个字都没有；`alloc(16384)` 更差：表外照写，
    SIGSEGV 139。而且每进一次函数都要写"字数"条根 —— 热路径上是 O(缓冲大小) 的开销
    （8192 字节 ≈ 每次调用 1 024 条 store）。

    修法把栈区整块登记成一条 `(起点, 字数)`（`@__loment_regions` / `@__loment_regionl`），
    扫描留在**收集**那一趟：同样的字都要扫，但不再占根表格、也不在每次调用上重付。

    **How to apply**：`keep = alloc(8192)` 是 L0 候选（只经由 `store8` / `wr64` 解引用）；
    目标 `t` 唯一的引用是 `wr64` 写进它的第一个 8 字节。4000 次 `junk()` 逼出回收，
    随后探测块（40 B，全程序只有 `t` 用这个尺寸）会盖掉真被收掉的目标。

      * `alpha` + 写进去 → **跑完**（rc = 7）：旧口径下这一只直接 rc = 132；
      * `alpha` + **不写** → **必须不是 7**：没有那个字，对象本来就该被收（证伪）；
      * `auto` + 写进去 → **跑完**（rc = 7）：同一份源在堆那一档的对照。
    """
    if not _wsl():
        print("      SKIP: 无 WSL")
        return
    body = ("module bigbuf\n%s\nchoose runtime\n\n"
            "fn junk() -> u64 {\n"
            "    let p: u64 = alloc(16) as u64;\n"
            "    store8(p as ptr, 0, 200);\n"
            "    return p;\n}\n\n"
            "fn wr64(p: ptr, o: u32, v: u64) -> u32 {\n"
            "    store8(p, o, (v & 255) as u8);\n"
            "    store8(p, o + 1, ((v >> 8) & 255) as u8);\n"
            "    store8(p, o + 2, ((v >> 16) & 255) as u8);\n"
            "    store8(p, o + 3, ((v >> 24) & 255) as u8);\n"
            "    store8(p, o + 4, ((v >> 32) & 255) as u8);\n"
            "    store8(p, o + 5, ((v >> 40) & 255) as u8);\n"
            "    store8(p, o + 6, ((v >> 48) & 255) as u8);\n"
            "    store8(p, o + 7, ((v >> 56) & 255) as u8);\n"
            "    return 0;\n}\n\n"
            "fn _start() {\n"
            "    let keep: ptr = alloc(8192);\n"
            "    let t: u64 = alloc(32) as u64;\n"
            "    store8(t as ptr, 0, 7);\n"
            "%s"
            "    let i: u32 = 0;\n"
            "    while i < 4000 { let _a: u64 = junk(); i = i + 1; }\n"
            "    let probe: u64 = alloc(32) as u64;\n"
            "    store8(probe as ptr, 0, 200);\n"
            "    if load8(t as ptr, 0) == 7 { syscall4(60, 7, 0, 0); }\n"
            "    syscall4(60, 3, 0, 0);\n}\n")
    cases = (("alpha_big", "choose gc_auto_alpha", "    wr64(keep, 0, t);\n"),
             ("alpha_big_nowrite", "choose gc_auto_alpha", ""),
             ("auto_big", "choose gc_auto", "    wr64(keep, 0, t);\n"))
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        got = []
        for tag, tier, extra in cases:
            src = td / f"{tag}.lomt"
            src.write_text(body % (tier, extra), encoding="utf-8", newline="\n")
            ll = _ref_ir(src, td)
            blob, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
            nat = td / f"{tag}.native"
            nat.write_bytes(blob)
            got.append(_run_bin(nat, f"bigbuf_{tag}", td, timeout=60)[0])
    assert got[0] == 7, (
        f"`gc_auto_alpha` 那一只没跑完：退出码 {got[0]}（期望 7）。132 = 根表被一块 8 KiB"
        " 的缓冲填满（1024 个字 × 每字一格）；139 = 表外照写。栈区该整块登记一条")
    assert got[1] != 7, (
        f"**不写那 8 个字节的那一只也跑通了**（退出码 {got[1]}）—— 那这条判据测不出什么："
        "没有那个字，对象本来就该被收，探测块就该盖掉它")
    assert got[2] == 7, (
        f"`gc_auto` 那一只读到 {got[2]}（期望 7）—— 那一档没有 L0，8192 字节在堆里、"
        "整块按一个根扫，不该在这里出问题")
    print(f"      alpha 8 KiB 跑通 (rc={got[0]})；不写就不保 (rc={got[1]})；"
          f"auto 跑通 (rc={got[2]}) —— 栈区一条，不再按字吃根表")


@test
def test_l0_static_promotion_bounds_the_heap():
    """**L0（静态提升）真的发生**（`docs/210` §2.2）—— 判据是**一对**程序。

    **Why**：L0 的静态那一半（`lomentc_test::test_l0_rule_pair`）钉的是"编译器决定提走哪几个
    站点"（那对程序上 16 个站点 → 11 个）；这一条钉**整条链**：提走之后程序**跑得对**，
    而且 arena 真的**没被碰**。`docs/210` §5 末尾点名的就是这一对 —— 静态形式更强
    （产物里连 `@__loment_alloc` 都不剩），但"整条链跑得通"是另一件事，值得单独有。

    **How to apply**：一对**逐字同源**、只差 `choose` 一行的程序 —— 分配写在**辅助函数**
    `bump()` 里、循环在**调用方**，于是 L2（按循环体开纪元）接不到（循环体里没有 `alloc`）；
    尺寸是**字面量** `alloc(64)` ⇒ 落 L0 那一格。4000 次调用 × 64 B ≈ 256 KB 过 64 KiB arena：
    `gc_auto_alpha` **跑完**（rc=7）/ `gc_manual` **耗尽**（rc=132）。

    退出码还兼判**正确性**：`s` 累加 4000 次 `load8` 读回来的 5，必须正好 20000 ——
    提升到栈上的那块缓冲被**反复复用**，写进去的字节必须每次读得回来。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    body = ("module gcl0\n%s\nchoose runtime\n\n"
            "fn bump() -> u32 {\n"
            "    let p: ptr = alloc(64);\n"
            "    store8(p, 0, 5);\n"
            "    return load8(p, 0);\n"
            "}\n\n"
            "fn _start() {\n"
            "    let s: u32 = 0;\n"
            "    let i: u32 = 0;\n"
            "    while i < 4000 {\n"
            "        s = s + bump();\n"
            "        i = i + 1;\n"
            "    }\n"
            "    if s == 20000 {\n        syscall4(60, 7, 0, 0);\n    }\n"
            "    syscall4(60, 3, 0, 0);\n}\n")
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        got = []
        for tag, ch in (("manual", "choose gc_manual"), ("alpha", "choose gc_auto_alpha")):
            src = td / f"gcl0_{tag}.lomt"
            src.write_text(body % ch, encoding="utf-8", newline="\n")
            ll = _ref_ir(src, td)
            blob, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
            nat = td / f"gcl0_{tag}.native"
            nat.write_bytes(blob)
            got.append(_run_bin(nat, f"gcl0_{tag}", td, timeout=60)[0])
    assert got[1] == 7, (
        f"`gc_auto_alpha` 那一只没跑完：退出码 {got[1]}（期望 7）。要么提升没发生（256 KB 请求"
        "过不了 64 KiB arena），要么提升上去的那块缓冲被写坏了（退出码 3 表示累加和不等于 20000）")
    assert got[0] != 7, (
        f"**`gc_manual` 那一只也跑通了**（退出码 {got[0]}）—— 那这条判据测不出提升："
        "256 KB 的请求本该把 64 KiB 的 arena 耗尽")
    print(f"      manual 耗尽 (rc={got[0]})；alpha 跑通 (rc={got[1]}) "
          "—— 字面量尺寸的分配提到栈上，arena 一个字节没碰")


@test
def test_l2_if_branch_epoch_bounds_the_heap():
    """**L2 也认 `if` 的两支**（`docs/210` §2.3 / §7）—— 判据是**一对**程序。

    **Why**：L2 原先只认 `while`/`for` 的体（`docs/210` §7 把"`if` 的体还是块、也能开纪元"
    列在"没做"里）。这一格把它补上：`if` 的每一支与循环体是**同一个形状的块**，规则也还是
    那一条（`_l2_ok`），"体"换成那一支的 token 跨度。

    **How to apply**：一对**逐字同源**、只差 `choose` 一行的程序。形状是**故意挑的** ——
    要让 L0、L1、以及**调用方的循环纪元**都接不到，只有 `if` 那一支自己能救：

      * `alloc(n)` 的尺寸是**变量**（`let n: u32 = 64;`）—— L0 只认字面量，接不到；
      * 分配写在**辅助函数** `step()` 里、循环在**调用方** —— 调用方的循环体里没有 `alloc`，
        循环那一格（按**循环体**开纪元）也接不到；
      * 分配在**分支里**（不在函数体顶层）—— L1 要求"声明必须在函数体顶层（不在任何 `{` 里）"，
        所以 L1 也接不到（`docs/210` §2.5 那条边界）。

    40000 次调用 × 64 B ≈ 2.56 MB 过 64 KiB arena：`gc_auto_alpha` **跑完**（rc=7，
    而且 `t == 40000` 顺带判了每次读回来的值没被写坏）/ `gc_manual` **耗尽**（rc=132）。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    body = ("module gcif\n%s\nchoose runtime\n\n"
            "fn step(x: u32) -> u32 {\n"
            "    let n: u32 = 64;\n"
            "    let s: u32 = 0;\n"
            "    if x > 0 {\n"
            "        let p: ptr = alloc(n);\n"
            "        store8(p, 0, 1);\n"
            "        s = s + load8(p, 0);\n"
            "    }\n"
            "    return s;\n"
            "}\n\n"
            "fn _start() {\n"
            "    let t: u32 = 0;\n"
            "    let i: u32 = 0;\n"
            "    while i < 40000 {\n"
            "        t = t + step(1);\n"
            "        i = i + 1;\n"
            "    }\n"
            "    if t == 40000 {\n        syscall4(60, 7, 0, 0);\n    }\n"
            "    syscall4(60, 3, 0, 0);\n}\n")
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        got = []
        for tag, ch in (("manual", "choose gc_manual"), ("alpha", "choose gc_auto_alpha")):
            src = td / f"gcif_{tag}.lomt"
            src.write_text(body % ch, encoding="utf-8", newline="\n")
            ll = _ref_ir(src, td)
            blob, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
            nat = td / f"gcif_{tag}.native"
            nat.write_bytes(blob)
            got.append(_run_bin(nat, f"gcif_{tag}", td, timeout=60)[0])
    assert got[1] == 7, (
        f"`gc_auto_alpha` 那一只没跑完：退出码 {got[1]}（期望 7）。`if` 支那一格纪元要么没开，"
        "要么开在不该开的地方（退出码 3 表示累加和对不上，说明块被提前收回或写坏了）")
    assert got[0] != 7, (
        f"**`gc_manual` 那一只也跑通了**（退出码 {got[0]}）—— 那这条判据测不出 `if` 支的纪元："
        "2.56 MB 的请求本该把 64 KiB 的 arena 耗尽")
    print(f"      manual 耗尽 (rc={got[0]})；alpha 跑通 (rc={got[1]}) "
          "—— `if` 那一支的纪元把每次分配都在支末尾还掉了")


@test
def test_free_refuses_a_double_free():
    """`free` 挡住**双重释放**（#164 / `docs/210` §2.8）—— 两次 `alloc` 不许拿到同一段内存。

    **Why**：块头的 `+4` 以前只有"空闲链下一跳"一个用途，于是 `free` 分不清"第一次"与
    "第二次"。第二次释放把同一块**同时**放在 bump 前沿与空闲链表上 ⇒ 随后两次 `alloc`
    拿到同一段 ⇒ **两段活内存互相写**。它的错法不是崩溃而是**静默串味**，所以必须在
    "程序跑起来"这一层钉住，光看 IR 看不出来。

    **How to apply**：`a` 后面还分配了 `b`，所以 `a` **不是尾块** —— 走挂链那一支（尾块那条
    路由"落在已分配区间内"那条检查挡，是另一条路，另有用例覆盖）。第二次 `free(a)` 之后再
    要两块、分别写不同字节：**没修好时它们会指向同一段**，后写的盖掉先写的 ⇒ 退出码 3。
    借出标记（`next == -1`）正是让"已经释放过"这件事在第二次 `free` 时看得见的东西。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    # **第二次 `free` 走一个别名变量**：检查器现在**静态**就拒"同一个变量再 free"
    # （那一层比运行期更强）。这一条测的是**运行期**的守卫 —— 别名让静态分析认不出
    # 两处是同一块，守卫必须自己挡住。别名在 `free` **之前**取，那一行本身是合法读。
    src_text = (
        # 故意双重释放 —— 同上：关掉第 1 级，让 `free` 自己那道运行期检查说话。
        "module freedbl\nchoose runtime\nchoose lms_manage_only_admin\n\n"
        "fn _start() {\n"
        "    let n: u32 = 16;\n"
        "    let a: ptr = alloc(n);\n"
        "    let a2: ptr = a;\n"
        "    let b: ptr = alloc(n);\n"
        "    store8(b, 0, 1);\n"
        "    free(a);\n"
        "    free(a2);\n"
        "    let c: ptr = alloc(n);\n"
        "    let d: ptr = alloc(n);\n"
        "    store8(c, 0, 11);\n"
        "    store8(d, 0, 22);\n"
        "    if load8(d, 0) == 22 {\n"
        "        if load8(c, 0) == 11 {\n"
        "            syscall4(60, 7, 0, 0);\n"
        "        }\n"
        "    }\n"
        "    syscall4(60, 3, 0, 0);\n"
        "}\n"
    )
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        src = td / "freedbl.lomt"
        src.write_text(src_text, encoding="utf-8", newline="\n")
        ll = _ref_ir(src, td)
        blob, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
        nat = td / "freedbl.native"
        nat.write_bytes(blob)
        rc, _out = _run_bin(nat, "freedbl", td)
    assert rc == 7, (
        f"双重释放之后分配出来的两块**串味了**：退出码 {rc}（期望 7）。"
        "第二次 `free(a)` 不该被接受 —— 它一接受，`a` 就同时躺在空闲链表和 bump 前沿上，"
        "`c` 与 `d` 会指向同一段内存")
    print("      双重释放之后 c/d 各写各的（rc=7）—— 第二次 free 被挡在门外")


@test
def test_free_refuses_a_pointer_it_does_not_own():
    """`free` 挡住**非自有指针**（#164 / `docs/210` §2.8）—— 越界的那个不许挂进空闲链。

    **Why**：`free` 是从指针直接算块偏移的（`sub`/`trunc` 都会回绕），以前既没验范围也没验
    对齐。一个 `ptr_add(p, 60000)` 那种指针会被当成块首，把**队外的一块偏移**挂进空闲链表
    —— 下一次 `alloc` 顺着链表走就会拿到一个 arena 之外的"块"。这是**输入侧**的洞：
    `free` 是普通内建函数，程序随时能把派生指针交给它。

    **How to apply**：抛一个远在 arena 之外的派生指针进去，然后照常做一轮
    `alloc`→写→读。判据有两条腿：**不许崩**（旧的会把垃圾挂链，随后 `alloc` 走进野块），
    而且**正常的一次分配仍然对**（惰性返回不等于把分配器弄停）。末尾空转的 `free(bad)`
    如果被接受，`b` 的写入会被挂在链上的野块带偏，退出码就不是 7。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    src_text = (
        "module freebad\nchoose runtime\n\n"
        "fn _start() {\n"
        "    let n: u32 = 32;\n"
        "    let a: ptr = alloc(n);\n"
        "    let bad: ptr = ptr_add(a, 60000);\n"
        "    free(bad);\n"
        "    free(a);\n"
        "    let b: ptr = alloc(n);\n"
        "    store8(b, 0, 4);\n"
        "    if load8(b, 0) == 4 {\n"
        "        syscall4(60, 7, 0, 0);\n"
        "    }\n"
        "    syscall4(60, 3, 0, 0);\n"
        "}\n"
    )
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        src = td / "freebad.lomt"
        src.write_text(src_text, encoding="utf-8", newline="\n")
        ll = _ref_ir(src, td)
        blob, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
        nat = td / "freebad.native"
        nat.write_bytes(blob)
        rc, _out = _run_bin(nat, "freebad", td)
    assert rc == 7, (
        f"非自有指针被 `free` 接受了：退出码 {rc}（期望 7）。"
        "越界的指针一旦挂进空闲链表，随后的分配就会踩到 arena 之外")
    print("      越界指针被惰性丢掉，正常的那次分配照旧（rc=7）")


@test
def test_free_still_reuses_the_block_it_just_freed():
    """借出标记**不许把复用弄坏**（#164 / `docs/210` §2.8）—— 这是一条**回归**判据。

    **Why**：为了让 `free` 认出双重释放，`alloc` 开始在块头写 `next = -1`；而 `free` 的前沿
    回退靠的是"这一块正好顶到前沿"。两件事撞在一起时最容易出的错，是把**正常**那一次释放
    也挡掉 —— 那时内存只会一路涨（LIFO 不涨内存的性质没了），而且不会有任何报错。

    **How to apply**：LIFO 一轮 —— `alloc`→`free`→`alloc`，两次拿到的地址必须**相等**
    （前沿回退生效），而且写进去的字节读得回来。`a as u64` 是拿来比地址的（`ptrtoint`）。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    src_text = (
        "module freereuse\nchoose runtime\n\n"
        "fn _start() {\n"
        "    let n: u32 = 64;\n"
        "    let a: ptr = alloc(n);\n"
        "    let au: u64 = a as u64;\n"
        "    store8(a, 0, 5);\n"
        "    free(a);\n"
        "    let b: ptr = alloc(n);\n"
        "    let bu: u64 = b as u64;\n"
        "    store8(b, 0, 9);\n"
        "    if bu == au {\n"
        "        if load8(b, 0) == 9 {\n"
        "            syscall4(60, 7, 0, 0);\n"
        "        }\n"
        "    }\n"
        "    syscall4(60, 3, 0, 0);\n"
        "}\n"
    )
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        src = td / "freereuse.lomt"
        src.write_text(src_text, encoding="utf-8", newline="\n")
        ll = _ref_ir(src, td)
        blob, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
        nat = td / "freereuse.native"
        nat.write_bytes(blob)
        rc, _out = _run_bin(nat, "freereuse", td)
    assert rc == 7, (
        f"释放之后没复用回同一地址：退出码 {rc}（期望 7）。这正是「把正常释放也挡掉」的签名 —— "
        "内存会一路涨，而且没有任何报错")
    print("      LIFO 复用照旧：释放后要回来的还是同一块（rc=7）")


@test
def test_free_scrubs_the_payload_before_reuse():
    """复用出来的块**不许带着上一任的字节**（#789）—— 两条释放路径各跑一遍。

    **Why**：`free` 只把块挂回链表，`alloc` 把它原样交出去；arena 的 `zeroinitializer`
    只覆盖**第一次**分配。于是"分配 `cap`、填了 `n`、把 `cap` 发出去"的程序会静默泄露
    上一任的数据（Heartbleed / CWE-200/457）。这不是越界，光看 IR 与静态检查都看不出来
    —— 必须在**真跑起来的分配器**上钉住。

    **How to apply**：两条路径各一份探针，写进去的字节都是 `SEC`：
      * **前沿回退**：`alloc(64)` → 写 → `free`（块顶着前沿）→ `alloc(64)`；
      * **空闲链表**：`alloc(64)` → 写 → `alloc(32)` 当护栏 → `free`（块不是尾块，只能挂链）
        → `alloc(64)` 复用 → 再写 → `free` → 再 `alloc(64)`。
    修好之后新块读到的是 `0,0,0`（退出码 7）；没修时读到 `83,69,67`（退出码 3）。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    probes = {
        "rewind": (
            "module reuse_rewind\nchoose runtime\n\n"
            "fn _start() {\n"
            "    let a: ptr = alloc(64);\n"
            "    store8(a, 0, 83 as u8);\n"
            "    store8(a, 1, 69 as u8);\n"
            "    store8(a, 2, 67 as u8);\n"
            "    free(a);\n"
            "    let b: ptr = alloc(64);\n"
            "    if load8(b, 0) == 0 && load8(b, 1) == 0 && load8(b, 2) == 0 {\n"
            "        syscall4(60, 7, 0, 0);\n"
            "    }\n"
            "    syscall4(60, 3, 0, 0);\n"
            "}\n"
        ),
        "freelist": (
            "module reuse_list\nchoose runtime\n\n"
            "fn _start() {\n"
            "    let a: ptr = alloc(64);\n"
            "    store8(a, 0, 83 as u8);\n"
            "    store8(a, 1, 69 as u8);\n"
            "    store8(a, 2, 67 as u8);\n"
            "    let guard: ptr = alloc(32);\n"
            "    store8(guard, 0, 1 as u8);\n"
            "    free(a);\n"
            "    let b: ptr = alloc(64);\n"
            "    if load8(b, 0) != 0 || load8(b, 1) != 0 || load8(b, 2) != 0 {\n"
            "        syscall4(60, 3, 0, 0);\n"
            "    }\n"
            "    store8(b, 0, 7 as u8);\n"
            "    free(b);\n"
            "    let c: ptr = alloc(64);\n"
            "    if load8(c, 0) == 0 && load8(c, 1) == 0 && load8(c, 2) == 0 {\n"
            "        syscall4(60, 7, 0, 0);\n"
            "    }\n"
            "    syscall4(60, 3, 0, 0);\n"
            "}\n"
        ),
    }
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        got = {}
        for tag, text in probes.items():
            src = td / f"{tag}.lomt"
            src.write_text(text, encoding="utf-8", newline="\n")
            ll = _ref_ir(src, td)
            blob, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
            nat = td / f"{tag}.native"
            nat.write_bytes(blob)
            got[tag] = _run_bin(nat, tag, td)[0]
    for tag, rc in got.items():
        assert rc == 7, (
            f"{tag} 那只复用了上一任的字节：退出码 {rc}（期望 7）。"
            "`free` 必须把载荷擦掉 —— 否则下一个 `alloc` 拿到的是上一任的 `SEC`，"
            "分配 `cap`、只填 `n`、发送 `cap` 的调用方会静默泄露（#789）")
    print("      两条释放路径（前沿回退 / 空闲链表）复用后都是零（rc=7）")


@test
def test_gc_heap_example_runs_under_the_collecting_tiers():
    """**真拿 `alloc` 写堆的程序**（`loment/examples/gc_heap`，`docs/210` §7）—— 三个档位各跑一遍。

    **Why**：§7 那两条（"证明面在真实代码里有多宽""收集器在真实工作量下什么样"）在**现有语料上
    问不出答案**：仓里自己的 Loment 代码一共只有 23 个 `alloc` 站点，而 `loment/lib` +
    `loment/selfhost` 那 28 份真代码里**一个都没有**（它们走 `sys_alloc`/`brk`）。这一条把那个
    前提落成一份**真在堆上建结构**的程序：一张**单向链表**（节点 16 B，下一个节点的地址用
    `as u64` 存进块里、`as ptr` 取回 —— 正是 §4.2 那句"指针进得了堆块"的形状），一个**长命**
    节点 + 每圈一个**短命**节点，6000 圈 × 16 B = 96 KB 的请求过 64 KiB arena。

    **判据**：`gc_manual` **耗尽**（rc=132 —— 没人还它）；`gc_auto` 与 `gc_auto_alpha` **跑完**
    （rc=7）。而那个 7 是**读回来的**：`walk(keep)` 只该看见一个节点、值是 7 ⇒ 长命的那个**没被
    误收**（短命的那些被收了才对）。少了这一句，一个"把什么都收掉"的收集器也能过。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    src_path = ROOT / "loment" / "examples" / "gc_heap" / "main.lomt"
    assert src_path.exists(), f"缺那份真在堆上建结构的例子: {src_path}"
    base = src_path.read_text(encoding="utf-8")
    assert "choose gc_auto_alpha" in base, "例子里那一行档位没了 —— 这条判据要拿它换档"
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        got = {}
        for tag, ch in (("manual", "choose gc_manual"), ("auto", "choose gc_auto"),
                        ("alpha", "choose gc_auto_alpha")):
            src = td / f"gcheap_{tag}.lomt"
            src.write_text(base.replace("choose gc_auto_alpha", ch, 1),
                           encoding="utf-8", newline="\n")
            ll = _ref_ir(src, td)
            blob, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
            nat = td / f"gcheap_{tag}.native"
            nat.write_bytes(blob)
            got[tag] = _run_bin(nat, f"gcheap_{tag}", td, timeout=180)[0]
    assert got["manual"] != 7, (
        f"**`gc_manual` 那一只也跑通了**（退出码 {got['manual']}）—— 那这份工作量压不出收集器："
        "96 KB 的请求本该把 64 KiB 的 arena 耗尽")
    for tag in ("auto", "alpha"):
        assert got[tag] == 7, (
            f"`gc_{tag}` 那一只没跑完：退出码 {got[tag]}（期望 7）。3 表示长命的那个节点被误收了 "
            f"（`walk(keep)` 读回来的不是 7），132 表示耗尽")
    print(f"      gc_heap: manual 耗尽 (rc={got['manual']})；auto rc={got['auto']}；"
          f"alpha rc={got['alpha']}（7 是 `walk` 读回来的 —— 长命的没被误收）")


@test
def test_gc_alpha_adaptive_bounds_a_large_live_set():
    """`gc_auto_alpha` 的**自适应**收集器收得下更大的活集（`docs/210` §2.4 的"策略池"）。

    **Why**：`gc_auto` 那条明写的上限是"**活集 ≳ 32 KB 会耗尽**"—— 它按**固定** 32 KiB 的
    分配量触发，于是"活集 + 至多 32 KiB 垃圾 ≤ 64 KiB"，活集一过 32 KB 就装不下。alpha
    的自适应触发多一条**空间触发**（前沿快满就收），把这一条抬到"活集接近整个 arena"。

    **How to apply**：一对逐字同源、只差 `choose` 一行的程序 —— 活集 **44 KB**（`a`+`b`，
    尺寸是变量所以不是 L0、末尾还在用所以活到最后），随后循环里每圈漏一块**收得掉的垃圾**
    （`chew` 里 `p` 是 L3：`let q: ptr = p` 外逃，出了 `chew` 就没人指得到）。总量
    400×136 ≈ 53 KB 请求过 64 KiB arena。

    ⚠ **2026-10-19 改判**：LMS 第 3 级入口 A（`docs/253` §5.3，"`alloc` 分配不出时先收一次
    再试"）默认开着，会把 `gc_auto` 那一只也救活 —— 那就测不出两档触发策略的差别了。
    所以夹具**显式关掉保障器**（`choose close lms_guard`），比较的才是收集器本身：
    守卫开着时"救援"属于第 3 级，它的行为由 `loment_lms_test` 管；这里只钉触发机制。
    关掉之后负控重新成立 —— `gc_auto` **必须耗尽**（rc=132），`gc_auto_alpha` 必须跑完。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    # ⚠ **第 3 级关掉**：入口 A（用尽时先收一次再试）会让 `gc_auto` 那一只也活下来，
    # 于是这条判据测不出"固定触发 vs 自适应"的差别 —— 它要量的是**收集器的触发策略**，
    # 不是保障器的救援。两只都关，比较才公平（`docs/270` §6）。
    body = ("module gcadapt\n%s\nchoose close lms_guard\nchoose runtime\n\n"
            "fn chew(n: u32) -> u32 {\n"
            "    let p: ptr = alloc(n);\n"
            "    let q: ptr = p;\n"
            "    store8(q, 0, 1);\n"
            "    return load8(q, 0);\n"
            "}\n\n"
            "fn _start() {\n"
            "    let sz: u32 = 22000;\n"
            "    let a: ptr = alloc(sz);\n"
            "    store8(a, 0, 5);\n"
            "    let b: ptr = alloc(sz);\n"
            "    store8(b, 0, 6);\n"
            "    let s: u32 = 0;\n"
            "    let i: u32 = 0;\n"
            "    while i < 400 {\n"
            "        s = s + chew(128);\n"
            "        i = i + 1;\n"
            "    }\n"
            "    if load8(a, 0) == 5 {\n        syscall4(60, 7, 0, 0);\n    }\n"
            "    syscall4(60, 3, 0, 0);\n}\n")
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        got = {}
        irs = {}
        for tag, ch in (("auto", "choose gc_auto"), ("alpha", "choose gc_auto_alpha")):
            src = td / f"{tag}.lomt"
            src.write_text(body % ch, encoding="utf-8", newline="\n")
            ll = _ref_ir(src, td)
            irs[tag] = ll.read_text(encoding="utf-8")
            blob, _info = lomelf.compile_ll(irs[tag])
            nat = td / f"{tag}.native"
            nat.write_bytes(blob)
            got[tag] = _run_bin(nat, f"adapt_{tag}", td, timeout=60)[0]
    assert got["alpha"] == 7, (
        f"`gc_auto_alpha` 那一只没跑完：退出码 {got['alpha']}（期望 7）。自适应收集器"
        "要么没生效，要么空间触发 / 活集量法 / 阈值任一处坏了")
    assert got["auto"] != 7, (
        f"**`gc_auto` 那一只也跑通了**（退出码 {got['auto']}）—— 保障器已经关掉，固定 32 KiB"
        " 触发本该在活集 44 KB 时装不下 64 KiB arena（期望耗尽，rc=132）")
    assert "@__loment_thresh" in irs["alpha"], (
        "alpha 的产物里没有自适应阈值 `@__loment_thresh` —— 自适应触发没有编进去")
    assert "@__loment_thresh" not in irs["auto"], (
        "gc_auto 的产物里出现了 `@__loment_thresh` —— 两档的触发策略混了")
    print(f"      gc_auto 耗尽 (rc={got['auto']}，活集 44 KB)；gc_auto_alpha 跑通 "
          f"(rc={got['alpha']}) —— 自适应触发收得下更大的活集")


@test
def test_gc_alpha_minor_keeps_a_young_block_reachable_from_an_old_one():
    """分代那一档的**写屏障是承重的**（`docs/210` §2.7）—— 老块里存着指向年轻块的指针。

    **Why**：小回收**不扫老年代**（那是它省下来的工），而老块里可能存着**指向年轻代的真
    指针** —— `p as u64`（`ptrtoint`）+ `store64` 就写得出来（`docs/210` §4.2 那条
    「根表是一个可审计的产物」正是想说清这件事）。没有写屏障把那张卡标脏，小回收就会把
    **还活着的**年轻块当垃圾扫掉。它扫得悄无声息：**释放不改有效载荷**，所以要判"它还是
    不是活的"，不能只看那几个字节，要看它**有没有被复用**。

    **How to apply**：三段 churn，每一段都在排除一个"会让目标块不年轻"的机关 ——

      * 目标块**尺寸独一无二**（20000 B，垃圾是 3000）—— 空闲链表接不住它，于是它
        **只能从前沿分配**，而前沿 ≥ `oldtop` ⇒ 它是**真年轻代**。（实测：尺寸撞上垃圾
        尺寸时，`alloc` 会从空闲链表给一个**低地址**的块，那一出生就算"老" —— 判据空转。）
      * 目标块在**第一轮之后**分配 —— 那时 `oldtop` 已经立起来（`big` 已经算老的了）；
      * 之后**换一个尺寸**继续 churn —— 空闲链表接不住新尺寸，年轻代才**真的长起来**，
        小回收才有得扫。（实测：同尺寸会被链表复用、年轻代不长，判据同样空转。）

    末尾读回老块里那个指针指向的字节：必须还是当初写进去的标签。
    **把 `__loment_minor` 里那趟脏卡扫描拆掉，这一条立刻红**（实测 `rc=110`：块被回收、
    字节被后一轮垃圾改写）—— 这就是它证伪得了的理由。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    src_text = ("module gcminor\nchoose gc_auto_alpha\nchoose runtime\n\n"
                "fn w64(p: ptr, off: u32, v: u64) {\n"
                "    let i: u32 = 0;\n"
                "    while i < 8 {\n"
                "        store8(p, off + i, ((v >> (i * 8)) & 255) as u8);\n"
                "        i = i + 1;\n"
                "    }\n"
                "}\n\n"
                "fn r64(p: ptr, off: u32) -> u64 {\n"
                "    let v: u64 = 0;\n"
                "    let i: u32 = 0;\n"
                "    while i < 8 {\n"
                "        let b: u64 = load8(p, off + i) as u64;\n"
                "        v = v + (b << (i * 8));\n"
                "        i = i + 1;\n"
                "    }\n"
                "    return v;\n"
                "}\n\n"
                "fn stash_at(big: ptr, off: u32, sz: u32, tag: u32) {\n"
                "    let g: ptr = alloc(sz);\n"
                "    store8(g, 0, (tag & 255) as u8);\n"
                "    w64(g, 8, g as u64);\n"
                "    w64(big, off, g as u64);\n"
                "}\n\n"
                "fn _start() {\n"
                "    let bs: u32 = 2000;\n"
                "    let big: ptr = alloc(bs);\n"
                "    store8(big, 0, 1);\n"
                "    let a: u32 = 0;\n"
                "    while a < 20 {\n"
                "        stash_at(big, 128, 3000, a + 10);\n"
                "        a = a + 1;\n"
                "    }\n"
                "    stash_at(big, 8, 20000, 201);\n"
                "    let b: u32 = 0;\n"
                "    while b < 40 {\n"
                "        stash_at(big, 192, 3000, b + 80);\n"
                "        b = b + 1;\n"
                "    }\n"
                "    let back: ptr = r64(big, 8) as ptr;\n"
                "    if load8(back, 0) == (201 & 255) {\n        syscall4(60, 7, 0, 0);\n    }\n"
                "    syscall4(60, 3, 0, 0);\n}\n")
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        src = td / "gcminor.lomt"
        src.write_text(src_text, encoding="utf-8", newline="\n")
        ll = _ref_ir(src, td)
        blob, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
        nat = td / "gcminor.native"
        nat.write_bytes(blob)
        rc = _run_bin(nat, "gcminor", td, timeout=60)[0]
    assert rc == 7, (
        f"老块里那个指针指向的年轻块**没了**：退出码 {rc}（期望 7）。分代那一档的写屏障 / "
        "脏卡扫描 / 晋升（`oldtop` 推进）/ 年轻代传播，四处任一处坏了都会走到这儿")


#: 判据（一）与（二）共用的语料骨架 —— **只差 `choose` 一行**。
#:
#: 形状：一块**垃圾**（200）在前，一块**活的**（7）紧跟在它 256 字节之内，之后是长 churn。
#: 活块由**局部 `ptr`** 持有（就是根表里的那一格），所以"它该不该活"没有歧义。
#:
#: **两处刻意的写法**（都是为了不让判据落到别的东西上）：
#:   * 尺寸走 `const` **名字**（`alloc(NODE)`）而不是字面量 —— `alloc(<数字字面量>)` 是
#:     **L0（静态提升）的候选形状**，一旦被提走，这块就不在堆上，本判据测的就不是清扫了；
#:   * 再补一句 `t as u64` —— L0 的资格要求名字"只被 `load8`/`store8` 当首参透过"，
#:     一次 `as` 就把它取消掉。两道锁是故意的：这一条的靶子是**清扫**。
_SWEEP_PRECISION_SRC = (
    "module sweepprec\n%s\nchoose runtime\n\n"
    "const NODE: u32 = 16;\n\n"
    "fn bigjunk() -> u64 {\n"
    "    let p: u64 = alloc(64) as u64;\n"
    "    store8(p as ptr, 0, 200);\n"
    "    return p;\n"
    "}\n\n"
    "fn junk() -> u64 {\n"
    "    let p: u64 = alloc(NODE) as u64;\n"
    "    store8(p as ptr, 0, 200);\n"
    "    return p;\n"
    "}\n\n"
    "fn _start() {\n"
    "    let _g: u64 = bigjunk();\n"
    "    let t: ptr = alloc(NODE);\n"
    "    store8(t, 0, 7);\n"
    "    let _esc: u64 = t as u64;\n"
    "    let i: u32 = 0;\n"
    "    while i < 40000 {\n"
    "        let _j: u64 = junk();\n"
    "        i = i + 1;\n"
    "    }\n"
    "    if load8(t, 0) == 7 {\n        syscall4(60, 7, 0, 0);\n    }\n"
    "    syscall4(60, 3, 0, 0);\n}\n")


@test
def test_sweep_keeps_a_live_block_next_to_garbage():
    """清扫**只清自己那一格**（`docs/210` §2.4）—— 判据是**一对**程序，两档各一只。

    **Why**：`@__loment_mark` 是**每 8 字节堆一位**的位图，而释放那一格曾经写
    `store i32 0, ptr %smp` —— 那是**越界清**：`%smp` 指向的是一格**字节**，`store i32`
    一次抹掉 **4 格 = 256 字节堆里的全部块**。被顺带抹掉的块可能**是活的**，而清扫
    **在同一条路径上继续往前走**，于是它走到那些块时看到的位已经是 0 ⇒ **当垃圾收掉**。
    这不是分代那一档特有的：`gc_auto` 与 `gc_auto_alpha` 共用这一个 `__loment_sweep`，
    两档都中（实测：两档各退 3）。

    **How to apply**：垃圾块 64 B（`bigjunk`）先落在偏移 8，活块 16 B 紧跟其后 ——
    两者都在同一个 256 字节窗口里。之后 40000 次 churn 逼出收集，再用**同尺寸**的垃圾
    把活块那块**复用**掉（`junk` 请求 16 B ⇒ 接得住活块那 24 B 的空闲块）—— 于是
    "它还活着吗"可以从**有效载荷**读出来（7 = 活着，200 = 被复用）。判据不猜"释放有没有
    改数据"：它只看复用（`test_gc_alpha_minor_...` 那条注释里点过这个坑）。

    **证伪**：把 `kill:` 里那行加回 `store i32 0, ptr %smp`，两档各退 3（实测）。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        got = {}
        for tier in ("gc_auto", "gc_auto_alpha"):
            src = td / f"{tier}.lomt"
            src.write_text(_SWEEP_PRECISION_SRC % f"choose {tier}",
                           encoding="utf-8", newline="\n")
            ll = _ref_ir(src, td)
            blob, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
            nat = td / f"{tier}.native"
            nat.write_bytes(blob)
            got[tier] = _run_bin(nat, f"sweepprec_{tier}", td, timeout=60)[0]
    bad = [f"{k}={v}" for k, v in got.items() if v != 7]
    assert not bad, (
        f"活块被清扫带走了（{', '.join(bad)}；期望都是 7）。成因：清扫清标记时清**宽了** —— "
        "位图上一格字节管 8 个块，`store i32` 一次管 32 个（256 字节堆）；要紧的是清扫"
        "**同一趟**就会走到那些被误清的块，把它们交回分配器")
    print(f"      gc_auto={got['gc_auto']} gc_auto_alpha={got['gc_auto_alpha']}"
          " —— 两档都没把垃圾后面的活块一起收掉")


#: 判据（二）的语料 = **issue #312 那段原样**（`docs/210` §2.9 收的洞）。
#:
#: 目标块的**唯一**引用是"另一个块里按字节写着的那 8 个字节"，而持有者是个真的**堆块**
#: （尺寸走 `const NODE` ⇒ 不走 L0），写那 8 个字节时**两者都还年轻** ⇒ 没有卡被标脏。
#: 于是目标块靠的是**标记的延续**（上一轮标上、下一轮没人清它）活着 —— 这正是清扫
#: 越界清标记时会死掉的东西。
_STORED_POINTER_SRC = (
    "module holdedge\nchoose gc_auto_alpha\nchoose runtime\n\n"
    "const NODE: u32 = 16;\n\n"
    "fn mk() -> u64 {\n"
    "    let p: ptr = alloc(NODE);\n"
    "    store8(p, 0, 7);\n"
    "    return p as u64;\n"
    "}\n\n"
    "fn junk() -> u64 {\n"
    "    let p: ptr = alloc(NODE);\n"
    "    store8(p, 0, 200);\n"
    "    return p as u64;\n"
    "}\n\n"
    "fn _start() {\n"
    "    let tgt: u64 = mk();\n"
    "    let hold: ptr = alloc(NODE);\n"
    "    store8(hold, 0, 1);\n"
    "    store8(hold, 8, (tgt & 255) as u8);\n"
    "    store8(hold, 9, ((tgt >> 8) & 255) as u8);\n"
    "    store8(hold, 10, ((tgt >> 16) & 255) as u8);\n"
    "    store8(hold, 11, ((tgt >> 24) & 255) as u8);\n"
    "    store8(hold, 12, ((tgt >> 32) & 255) as u8);\n"
    "    store8(hold, 13, ((tgt >> 40) & 255) as u8);\n"
    "    store8(hold, 14, ((tgt >> 48) & 255) as u8);\n"
    "    store8(hold, 15, ((tgt >> 56) & 255) as u8);\n"
    "    let i: u32 = 0;\n"
    "    while i < 40000 {\n"
    "        let _j: u64 = junk();\n"
    "        i = i + 1;\n"
    "    }\n"
    "    let t: ptr = tgt as ptr;\n"
    "    if load8(t, 0) == 7 {\n        syscall4(60, 7, 0, 0);\n    }\n"
    "    syscall4(60, 3, 0, 0);\n}\n")


@test
def test_gc_alpha_keeps_an_object_behind_a_young_written_edge():
    """**写时双方都还年轻的那条边**，靠标记延续活着（`docs/210` §2.7）—— issue #312。

    **Why**：老→年轻的边靠**写屏障**记卡，可这条边**写的时候两边都还年轻** —— 那一刻没有
    卡被标脏。它还能活，靠的是**标记的延续**：小回收只清**年轻代**的标记，旧块的位一旦
    标上就一直留着，直到下一次全量。所以"清标记"这件事只要清**宽了**，这条边就断。

    这一条与 `test_gc_alpha_minor_keeps_...old_one` 是**两回事**：那条测**脏卡**（写的时候
    持有者已经老了 ⇒ 卡被标脏 ⇒ 小回收扫卡把它找回来）；这条测**没有任何卡**的那一半。
    两半都在，§2.7 那句话才成立。

    **How to apply**：issue #312 的那段原样 —— 目标块只经由"另一个堆块里按字节写的 8 个
    字节"可达（不是根：它在 `u64` 里）。40000 次 churn 逼出收集，末尾读回那个字节。

    **证伪**：`kill:` 里那行 `store i32 0, ptr %smp` 一加回来，这一条退 3（实测）。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        src = td / "holdedge.lomt"
        src.write_text(_STORED_POINTER_SRC, encoding="utf-8", newline="\n")
        ll = _ref_ir(src, td)
        blob, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
        nat = td / "holdedge.native"
        nat.write_bytes(blob)
        rc = _run_bin(nat, "holdedge", td, timeout=60)[0]
    assert rc == 7, (
        f"只有「另一个块里按字节写着」的那条引用指着它，而它没了：退出码 {rc}（期望 7）。"
        "多半是清扫（或清年轻代标记那一趟）**清宽了**：位图一格字节管 8 个块，"
        "清一格 = 顺手把邻居的位也清了")


@test
def test_l1_definite_lifetime_bounds_the_heap():
    """**L1（定活）真的发生**（`docs/210` §2.5）—— 判据是**一对**程序。

    **Why**：静态判据（`lomentc_test::test_l1_definite_lifetime_rule`）钉的是"编译器决定了
    要还哪些"；这一条钉"还了之后内存真的不涨"。

    **How to apply**：两只程序**逐字同源**，只差 `choose` 那一行。形状是**故意挑的** ——
    要让 L0 与 L2 都接不到，只有 L1 能救：

      * `alloc(n)` 的尺寸是**变量**（`let n: u32 = 64;`）—— L0 只认字面量，接不到；
      * 分配写在**辅助函数**里、循环在**调用方** —— 调用方的循环体里只有一次调用、没有
        `alloc`，所以 L2 那一格（按**循环体**开纪元）也接不到；
      * `p` 只被 `store8`/`load8` 透过、从不外逃 —— L1 的资格。

    4000 次调用、每次 64 B 请求（≈288 KB）过 64 KiB arena：
      * `gc_auto_alpha` → **跑完**（rc = 7）：每次调用在返回前把它那块还掉了，峰值是一块；
      * `gc_manual` → **耗尽**（rc = 132）。这一半是**证伪**：arena 没被撑爆就说明它比
        288 KB 大得多，那这条判据什么也没测。

    **端到端**：IR 过的是**包内镜像链接器**（`lomelf.compile_ll`）。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    body = ("module gcl1\n%s\nchoose runtime\n\n"
            "fn work() -> u32 {\n"
            "    let n: u32 = 64;\n"
            "    let p: ptr = alloc(n);\n"
            "    store8(p, 0, 1);\n"
            "    return load8(p, 0);\n"
            "}\n\n"
            "fn _start() {\n"
            "    let i: u32 = 0;\n"
            "    let s: u32 = 0;\n"
            "    while i < 4000 {\n"
            "        s = s + work();\n"
            "        i = i + 1;\n"
            "    }\n"
            "    if s == 4000 {\n        syscall4(60, 7, 0, 0);\n    }\n"
            "    syscall4(60, 3, 0, 0);\n}\n")
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        got = []
        for tag, ch in (("alpha", "choose gc_auto_alpha"), ("manual", "choose gc_manual")):
            src = td / f"{tag}.lomt"
            src.write_text(body % ch, encoding="utf-8", newline="\n")
            ll = _ref_ir(src, td)
            blob, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
            nat = td / f"{tag}.native"
            nat.write_bytes(blob)
            got.append(_run_bin(nat, f"l1_{tag}", td, timeout=60)[0])
    assert got[0] == 7, (
        f"`gc_auto_alpha` 那一只没跑完：退出码 {got[0]}（期望 7）。"
        "要么 L1 没插 `free`，要么插的位置不对（那一格该由静态判据先抓住）")
    assert got[1] != 7, (
        f"**`gc_manual` 那一只也跑通了**（退出码 {got[1]}）—— 那这条判据测不出 L1："
        "arena 没被耗尽，说明它比 288 KB 大得多")
    print(f"      alpha 跑通 (rc={got[0]}，4000 次调用每次一块过 64 KiB arena)；"
          f"manual 耗尽 (rc={got[1]}) —— 定活是真的")


def _mirror_run(mir: Path, in_rel: str, out_rel: str, links: tuple[str, ...] = (),
                ports: bool = True, flags: str = "") -> tuple[int, str]:
    """在 WSL 里用镜像编一个**仓库内相对路径**的 `.ll`。返回 (退出码, stderr)。

    stdout 与退出码不混在一个流里: 先让它跑, 再单独 `echo -n $?` (与 `_run_bin` 同一条纪律)。

    `ports=True`（默认）时带对象就补 `--allow-ports`（`docs/222` §4 的端口门）：链接器
    **默认拒**带未定义符号的外源对象，判据要在开发通道上跑那条还没完工的路，得显式把门
    放开。没有对象就不传 —— 这样"不带对象"的那些调用逐字节仍是老样子。`ports=False`
    是给**门本身**那条判据用的（同一份对象、不给开关 ⇒ 必须拒）。
    """
    tag = f"{_T}lomelf_m.bin"
    extra = "".join(f" --link {x}" for x in links)
    if links and ports:
        extra += " --allow-ports"
    script = (f"cp {_wsl_path(mir)} {tag} && chmod +x {tag} && cd {_wsl_path(ROOT)} && "
              f"{tag} {in_rel} {out_rel}{extra}{flags}; echo -n $?")
    r = _sh(script, 900)
    try:
        rc = int(r.stdout.decode().strip())
    except ValueError:
        rc = -1
    return rc, r.stderr.decode("utf-8", "replace")


# ---------------------------------------------------------------- 用例

@test
def test_lomelf_matches_clang_behavior():
    """同一份 IR: 原生产物与 clang 产物的 stdout 字节 + 退出码完全一致。"""
    clang = _clang()
    if not (clang and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    ok = 0
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        for rel in CORPUS:
            src = ROOT / rel
            name = src.stem
            ll = _ref_ir(src, td)
            ref = td / f"{name}.clang"
            nat = td / f"{name}.native"
            _link_clang(clang, ll, ref)
            blob, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
            nat.write_bytes(blob)
            want_rc, want = _run_bin(ref, f"{name}_c", td)
            got_rc, got = _run_bin(nat, f"{name}_n", td)
            if (want_rc, want) != (got_rc, got):
                raise AssertionError(
                    f"[{name}] 行为不一致: rc clang={want_rc} native={got_rc}\n"
                    f"  clang  ({len(want)}B): {want[:200]!r}\n"
                    f"  native ({len(got)}B): {got[:200]!r}")
            ok += 1
    print(f"      {ok} 个程序的原生产物与 clang 产物 stdout 字节 + 退出码一致")


@test
def test_every_example_is_decided():
    """`loment/examples/*.lomt` 里**每一份**都得有去处: 要么在 CORPUS 里真跑, 要么在
    NOT_RUN 里带一个理由 —— 没有第三种状态 (docs/205 R6)。

    **Why**: R6 的判据是"包里的示例每一个都进判据"。在这条之前只有 4 份被跑过,
    另外的**没有任何东西看着** —— 新加一份示例, 谁也不会发现它没被覆盖。
    文档里那个"N example programs"的数字更是从来没人核过: 2026-09-23 实测,
    README 写 30、QUICKSTART 写 28、盘上是 32, 三个数字互不相同。

    **How to apply**: 加一份示例就**必须**在这里挑一边。挑 NOT_RUN 要写清理由,
    而理由会被 `test_not_run_reasons_hold` 当场核实。
    """
    names = sorted(p.stem for p in (ROOT / "loment" / "examples").glob("*.lomt"))
    ran = sorted(Path(r).stem for r in CORPUS)
    both = sorted(set(ran) & set(NOT_RUN))
    assert not both, f"CORPUS 与 NOT_RUN 两边都有: {both}"
    undecided = sorted(set(names) - set(ran) - set(NOT_RUN))
    assert not undecided, f"没人管的示例 (编排漏了): {undecided}"
    stale = sorted((set(ran) | set(NOT_RUN)) - set(names))
    assert not stale, f"台账里多了已经不存在的文件: {stale}"
    empty = [k for k, (_kind, why) in NOT_RUN.items() if not why.strip()]
    assert not empty, f"理由为空: {empty}"

    # 文档里的数字要**说得对**, 不是"看起来合理" —— 这就是 R6 说的"不能静默腐烂"。
    for doc in ("README.md", "QUICKSTART.md"):
        text = (ROOT / doc).read_text(encoding="utf-8")
        hits = re.findall(r"(\d+) example programs", text)
        assert hits, f"{doc} 里找不到 'N example programs' 这句话"
        wrong = [h for h in hits if int(h) != len(names)]
        assert not wrong, (f"{doc} 写的是 {wrong} 份, 盘上是 {len(names)} 份"
                           " —— 数字不会自己跟上, 它得有人改")
    print(f"      {len(names)} 份示例: {len(ran)} 份真跑 + {len(NOT_RUN)} 份带理由")


@test
def test_not_run_reasons_hold():
    """`NOT_RUN` 里的理由**当场成立** —— 真去链一次、真去编一次, 不是信那句话。

    **Why**: 一份"跑不了"的台账最容易退化成一句没人核过的注释: 后端补齐了、入口加上了、
    `while true` 改成会返回了 —— 台账自己不会知道, 而它照样读起来是对的。
    这里按**类别**把理由跑一遍: `no-entry` 要真被链接器以"没有 _start"拒掉,
    `ir-gap` 要真编不出来, `nonterm` 要源码里真是 `while true`。理由不成立 = 判据红。
    """
    td = Path(tempfile.mkdtemp())
    for name, (kind, _why) in sorted(NOT_RUN.items()):
        src = ROOT / "loment" / "examples" / f"{name}.lomt"
        if kind == "nonterm":
            text = src.read_text(encoding="utf-8")
            assert "while true" in text, f"{name}: 说是设计上不终止, 源码里却没有 while true"
            continue
        try:
            ll, got = _ref_ir(src, td), None
        except Exception as e:  # noqa: BLE001
            ll, got = None, f"{type(e).__name__}: {e}"
        if kind == "ir-gap":
            assert got is not None and "IR 后端" in got, (
                f"{name}: 记的是后端缺口, 实际却编过去了 ({got})")
            continue
        assert got is None, f"{name}: 记的是没有入口, 实际连 IR 都编不出来 ({got})"
        try:
            lomelf.compile_ll(ll.read_text(encoding="utf-8"))
            refused = None
        except Exception as e:  # noqa: BLE001
            refused = f"{type(e).__name__}: {e}"
        assert refused and "没有 _start" in refused, (
            f"{name}: 记的是没有 _start 入口, 链接器给的却是: {refused}")
    print(f"      {len(NOT_RUN)} 条理由都当场核过")


@test
def test_lomelf_reports_unsupported_instead_of_miscompiling():
    """不支持的东西必须**报错退出**, 不许静默编出一个错的 ELF。

    间接调用**不在**这张表里了：`docs/348` 起两只链接器都认 `call %reg`，正向的
    字节比对在 `_MIRROR_SHAPE_IR["indirect_call"]` 那一格。
    """
    bad = [
        ("结构体动态字段下标 GEP",
         "define void @_start() {\nentry:\n  %p = alloca { i32, i32 }\n  %i = load i32, ptr %p\n  %q = getelementptr { i32, i32 }, ptr %p, i32 0, i32 %i\n  ret void\n}\n"),
        ("直接调用超过 16 个实参",
         "define void @_start() {\nentry:\n  call void @f("
         + ", ".join(f"i32 {i}" for i in range(17)) + ")\n  ret void\n}\n\n"
         "define void @f(" + ", ".join(f"i32 %a{i}" for i in range(17)) + ") {\nentry:\n  ret void\n}\n"),
        ("没有 _start 或 main",
         "define void @helper() {\nentry:\n  ret void\n}\n"),
    ]
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        for label, text in bad:
            f = td / "bad.ll"
            f.write_text(text, encoding="utf-8", newline="\n")
            try:
                lomelf.compile_ll(text)
            except lomelf.Unsupported as e:
                assert str(e), f"{label}: 报了 Unsupported 但没有消息"
                continue
            raise AssertionError(f"[{label}] 本该报 Unsupported, 却编过去了")
    print(f"      {len(bad)} 类不支持的输入都报了错")


@test
def test_lomelf_selfhost_reports_oversized_input():
    """自举镜像: 输入超过输入缓冲上限要**报错退出**, 不是截断成一个跑起来就崩的二进制 (docs/192)。

    与上面那条"不支持的要报错"同一个家族 —— **不是"能不能编", 是"编不出来时说不说"**。

    自举镜像的输入缓冲是**固定大小**（`lomelf.lomt` 的 `IN_CAP`，布局算出来的：
    `M_IN` 起、`M_TXT` 接，两者之差就是它 —— 所以**上限从源码里读**：2026-09-19 它从
    2 MiB 抬到 4 MiB（`docs/192` §2），把旧数钉死的话这条会跟着红），而 `read_all`
    **读满就返回**。不加守卫的话超限的 `.ll` 被**悄悄截断** —— `.ll` 是逐行语法，截断点
    之后的函数定义凭空消失，汇编出来的是一个缺胳膊少腿、跑起来就段错误的可执行文件。
    2026-09-18 实测：同一份 `.ll`，这边段错误、clang 汇编完全正常。

    **参考侧没有这个上限**（`lomelf.py` 整个读进来）—— 所以这条只钉自举镜像那一格。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    mir = _mirror()
    seed = ROOT / "loment" / "build" / "selfhost_driver.ll"
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        m = re.search(r"const IN_CAP: u32 = (\d+);",
                      (ROOT / "loment" / "tools" / "lomelf.lomt").read_text(encoding="utf-8"))
        assert m, "在 lomelf.lomt 里找不到 `const IN_CAP: u32 = <数>;`"
        cap = int(m.group(1))
        # 仓库里最大的那一份 `.ll` + 注释填充撑过上限（注释不动语义, 本判据只看"拒不拒"）
        big = td / "big.ll"
        pad = "; " + "x" * 78 + "\n"
        need = cap - seed.stat().st_size
        big.write_text(pad * (need // len(pad) + 2) + seed.read_text(encoding="utf-8"),
                       encoding="utf-8", newline="\n")
        assert big.stat().st_size > cap, f"填充没撑过 {cap} (判据自己坏了)"
        rc, err = _mirror_run(mir, _wsl_path(big), "/tmp/lomelf_oversized.probe")
        assert rc != 0, (f"{big.stat().st_size} B 的输入被接受了 (rc={rc}, 上限 {cap}) —— "
                         f"截断是静默的, 产出的二进制跑起来才会崩")
        assert "does not fit" in err, f"拒了, 但没说清是上限的事: {err[:200]!r}"
        print(f"      超限 {big.stat().st_size} B 的 .ll 被拒（上限 {cap} B, 从源码读的）")


@test
def test_lomelf_cli_check_and_usage():
    """CLI: `--check` 不落盘且 rc=0; 用法错误 rc=2。"""
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        ll = _ref_ir(ROOT / CORPUS[0], td)
        r = subprocess.run([sys.executable, str(ROOT / "tools" / "lomelf.py"), str(ll), "--check"],
                           capture_output=True, text=True, shell=False)
        assert r.returncode == 0, f"--check rc={r.returncode}: {r.stderr[-200:]}"
        assert "[OK]" in r.stdout, r.stdout[-200:]
        assert not (td / "user_hello").exists(), "--check 不该落盘"
        r2 = subprocess.run([sys.executable, str(ROOT / "tools" / "lomelf.py")],
                            capture_output=True, text=True, shell=False)
        assert r2.returncode == 2, f"无参数应当 rc=2, 得到 {r2.returncode}"
    print("      --check 不落盘 rc=0 · 无参数 rc=2")


@test
def test_lomelf_compiles_selfhost_ir_without_clang():
    """**主线判据**: 种子 →(clang 一次)→ stage1 → 发 IR → lomelf 编成 ELF 并跑起来。

    这正是"用户编译一个 Loment 程序不再需要 clang"的形状: clang 只在**从种子重建 stage1**
    那一步出现 (那是 genesis, docs/167 §4 记账), 之后编译用户程序全程没有 clang。
    """
    clang = _clang()
    if not (clang and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    seed = ROOT / "loment" / "build" / "selfhost_driver.ll"
    assert seed.exists(), "缺自举种子 (loment/build/selfhost_driver.ll)"
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        s1 = td / "stage1"
        r = subprocess.run(
            [clang, "--target=x86_64-unknown-linux-gnu", "-nostdlib", "-ffreestanding",
             "-static", "-fuse-ld=lld", "-o", str(s1), str(seed)],
            capture_output=True, text=True, shell=False)
        assert r.returncode == 0, r.stderr[-300:]
        # stage1 发 IR (自举路, 无 Python 无 clang)
        entry = ROOT / "loment" / "examples" / "user_hello.lomt"
        binn = f"{_T}lomelf_s1.bin"
        script = (f"cp {_wsl_path(s1)} {binn} && chmod +x {binn} && "
                  f"cd {_wsl_path(ROOT)} && {binn} loment/examples/user_hello.lomt")
        rr = _sh(script, 300)
        assert rr.returncode == 0, rr.stderr[-300:]
        ll = td / "from_stage1.ll"
        ll.write_bytes(rr.stdout)
        assert b"_start" in rr.stdout, "stage1 的产物不像 IR"
        # lomelf 编它并跑
        blob, _info = lomelf.compile_ll(rr.stdout.decode("utf-8"))
        elf = td / "from_stage1.elf"
        elf.write_bytes(blob)
        rc, out = _run_bin(elf, "from_stage1", td)
        assert rc == 0, f"stage1 发的 IR 编出来的 ELF 跑挂了 rc={rc}"
        assert out == b"M67 RESULT: PASS loment-user\n", f"输出不符: {out!r}"
        assert entry.name == "user_hello.lomt"
    print("      种子 -> stage1 -> IR -> 原生产物 -> 跑出 M67 PASS (编译用户程序全程无 clang)")


@test
def test_lomelf_selfhost_matches_reference():
    """自举侧镜像: `loment/tools/lomelf.lomt` 编出的 ELF 与参考实现**逐字节相同**。

    这条是"编译一个 Loment 程序不需要 clang"真正落脚的地方 —— 参考实现 (Python) 只是
    这格的规格书, 能替用户干活的是自举侧那份。链条里 clang 只出现在"种子 -> stage1"
    一步 (genesis, docs/167 §5 记账)。

    语料是 `CORPUS` 减去 `MIRROR_GAP`（镜像还链不了的那几份, 各带理由; 2026-10-16 起为空）。
    把语料从 4 份放宽到"能跑的每一份"时, 这条**立刻抓到两个缺口** —— 一个是崩
    （issue #102）, 一个是回填表满（当时记成容量, 实为 `do_switch` 的死循环）。
    `MIRROR_GAP` 的执行方式是**只许变短**: 表里每一份每轮都要**真的再链一次**, 链过了就红。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    mir = _mirror()
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        # 语料: 参考 IR -> 镜像编 -> 与参考的字节比。`MIRROR_GAP` 里的先跳过,
        # 下面那段会**反向**核它们 —— 说链不过的, 必须真的还链不过。
        total = 0
        for rel in [r for r in CORPUS if Path(r).stem not in MIRROR_GAP]:
            srcl = ROOT / rel
            ll = _ref_ir(srcl, td)
            want, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
            llrepo = ROOT / "loment" / "build" / f"_mirror_{srcl.stem}.ll"
            elfrepo = ROOT / "loment" / "build" / f"_mirror_{srcl.stem}.elf"
            llrepo.parent.mkdir(parents=True, exist_ok=True)
            try:
                llrepo.write_bytes(ll.read_bytes())
                rc, err = _mirror_run(mir, f"loment/build/_mirror_{srcl.stem}.ll",
                                      f"loment/build/_mirror_{srcl.stem}.elf")
                assert rc == 0, f"[{srcl.stem}] 镜像退出 {rc}: {err[-200:]}"
                nat = elfrepo.read_bytes()
            finally:
                elfrepo.unlink(missing_ok=True)
                llrepo.unlink(missing_ok=True)
            assert nat == want, f"[{srcl.stem}] 镜像产物与参考不同 ({len(nat)}B vs {len(want)}B)"
            total += 1

        # 反向核: MIRROR_GAP 里说"链不过"的, **必须真的还链不过**。哪天链过了, 判据红,
        # 逼你把它挪回语料 —— 这就是这张表"只许变短"的执行方式。
        gone = []
        for stem, (seen, why) in sorted(MIRROR_GAP.items()):
            src = ROOT / "loment" / "examples" / f"{stem}.lomt"
            if not src.exists():
                gone.append(f"{stem}: 文件不在了")
                continue
            ll = _ref_ir(src, td)
            llrepo = ROOT / "loment" / "build" / f"_gap_{stem}.ll"
            elfrepo = ROOT / "loment" / "build" / f"_gap_{stem}.elf"
            try:
                llrepo.write_bytes(ll.read_bytes())
                rc, _err = _mirror_run(mir, f"loment/build/_gap_{stem}.ll",
                                       f"loment/build/_gap_{stem}.elf")
            finally:
                elfrepo.unlink(missing_ok=True)
                llrepo.unlink(missing_ok=True)
            if rc == 0:
                gone.append(f"{stem}: 镜像**已经链得过**了 (记的是 {seen}, {why[:40]}…)")
        assert not gone, ("MIRROR_GAP 该变短了 —— 这几份现在能链, 把它们挪回语料: "
                          + " / ".join(gone))
    print(f"      {total} 个程序: 自举镜像与参考逐字节相同; "
          f"另有 {len(MIRROR_GAP)} 份记在 MIRROR_GAP 里, 已反向核实仍然链不过")


#: 手写 IR 夹具: **两个各自独立把镜像打下来过**的形状（issue #1 的两个真成因）。
#: 这是**形状**不是程序 —— 哪一条回退, 判据直接点名, 不用再把 `tour` 二分一遍。
#: 参考实现每条都编得过, 所以期望值是 `lomelf.compile_ll` 现算的。
_MIRROR_SHAPE_IR: dict[str, tuple[str, str]] = {
    "wide_switch": (
        "switch 的 case 可以写成无符号十进制，也可以超过 32 位（#951）。",
        """define i32 @_start() {
entry:
  switch i32 -1, label %fail [
    i32 4294967295, label %wide
  ]
wide:
  switch i64 -1, label %fail [
    i64 18446744073709551615, label %high
  ]
high:
  switch i64 4294967297, label %fail [
    i64 1, label %fail
    i64 4294967297, label %low
  ]
low:
  switch i64 1, label %ok [
    i64 4294967297, label %fail
  ]
fail:
  br label %out
ok:
  br label %out
out:
  %rc = phi i64 [ 1, %fail ], [ 42, %ok ]
  %r = call i64 asm sideeffect "syscall", "={ax},{ax},{di},{si},{dx},~{cx},~{r11},~{memory}"(i64 60, i64 %rc, i64 0, i64 0)
  ret i32 0
}
"""),
    "indirect_call": (
        "间接调用 `call %reg`（`docs/348` 第九维 `fp`）。两只链接器各写一遍这条指令形状："
        "参考侧在 `_call` 里发 `FF D1`，镜像侧在 `do_call` 里发同样两个字节 —— 漂一个字节"
        "就是另一份产物，而别的判据只比 IR，看不见链接器这一层。",
        """define void @target(i64 %x) {
entry:
  ret void
}

define void @_start() {
entry:
  %r = alloca { i64, i64 }
  %fn = getelementptr { i64, i64 }, ptr %r, i32 0, i32 0
  %code = ptrtoint ptr @target to i64
  store i64 %code, ptr %fn
  %p = load i64, ptr %fn
  %q = inttoptr i64 %p to ptr
  %arg = load i64, ptr %p
  call void %q(i64 %arg)
  ret void
}
"""),
    "i64_global": (
        "64 位全局 + 非零初值（含聚合）。旧 `one_global` 用 u32 的 `pow256` 做除法: "
        "b=4 时 `256^b` 回绕成 0, 除零当场 SIGILL。`@__loment_caps` 就是这形状, "
        "所以能力域程序全都链不出来（issue #102）。",
        """@scalar = internal global i64 7
@big = internal global i64 4294967296
@neg = internal global i64 -1
@arr = internal global [2 x i64] [i64 1, i64 2]
@i32s = internal global i32 8
@caps = internal constant [1 x { i64, i64, i64, i64 }] [{ i64, i64, i64, i64 } { i64 1163935908, i64 0, i64 4, i64 1 }]
@blob = private unnamed_addr constant [4 x i8] c"ab\\00c"

define void @_start() {
  ret void
}
"""),
    "multiline_switch": (
        "case 表跨行的 `switch`（自举 codegen 发出来的就是这种）。旧 `do_switch` 的 `q` 停在"
        "换行上, `next_label` 找不到 `label` 退回 `(0,0)`, 于是 `q` 被赋成 0 —— 从头重来, "
        "每绕一圈发一条回填, 32768 圈后报\"回填表满了\"。第二个函数是**空 case 表**（只把 `]` "
        "写到下一行）, 一条回填都不需要, 照样打满 —— 这就是它不是容量问题的证据"
        "（issue #2 / #10）。",
        """define i32 @f(i32 %x) {
entry:
  switch i32 %x, label %e [
      i32 0, label %a
      i32 1, label %b
    ]
a:
  ret i32 1
b:
  ret i32 2
e:
  ret i32 3
}
define i32 @g(i32 %x) {
entry:
  switch i32 %x, label %z [
    ]
z:
  ret i32 0
}
define void @_start() {
  ret void
}
"""),
}


@test
def test_switch_cases_keep_their_width():
    """#951：不需要运行 ELF 就能核对 i64 的两种 -1 写法和 case 的高 32 位。"""
    text = _MIRROR_SHAPE_IR["wide_switch"][1]
    blob, _ = lomelf.compile_ll(text)
    signed = text.replace("18446744073709551615", "-1")
    assert lomelf.compile_ll(signed)[0] == blob
    other = text.replace("4294967297, label %low", "8589934593, label %low")
    assert lomelf.compile_ll(other)[0] != blob


@test
def test_mirror_links_the_shapes_that_used_to_take_it_down():
    """镜像对这两个形状的产物与参考**逐字节相同**。

    **Why**: issue #1 说的是"自带的 `tour` 示例编不出来, 而且一声不吭"。它有两个**互相
    独立**的成因, 都在 `loment/tools/lomelf.lomt` 里, 而**语料一份都没覆盖它们** ——
    `loment/examples/switch.lomt` 名字叫 switch, 里面**一条 `switch` 都没有**。
    修完把形状单独钉住: 回退时这条点名, 而不是只剩 `tour` 那条泛泛地红。

    **未修时的实测**（2026-10-16）: `i64_global` → SIGILL (rc=132);
    `multiline_switch` → `lomelf: 回填表满了 … (TB_FIX_MAX)` (rc=1)。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    mir = _mirror()
    done = []
    for name, (why, text) in sorted(_MIRROR_SHAPE_IR.items()):
        want, _info = lomelf.compile_ll(text)
        llrepo = ROOT / "loment" / "build" / f"_shape_{name}.ll"
        elfrepo = ROOT / "loment" / "build" / f"_shape_{name}.elf"
        try:
            llrepo.write_text(text, encoding="utf-8", newline="\n")
            rc, err = _mirror_run(mir, f"loment/build/_shape_{name}.ll",
                                  f"loment/build/_shape_{name}.elf")
            assert rc == 0, f"[{name}] 镜像退出 {rc}: {err[-200:]} —— {why}"
            got = elfrepo.read_bytes()
            if name == "wide_switch":
                # 两个 -1 要命中，低 32 位相同的 1 和 4294967297 不能误命中。
                with tempfile.TemporaryDirectory() as tds:
                    rc, out = _run_bin(elfrepo, name, Path(tds))
                    assert (rc, out) == (42, b""), (rc, out)
        finally:
            llrepo.unlink(missing_ok=True)
            elfrepo.unlink(missing_ok=True)
        assert got == want, (f"[{name}] 镜像与参考不同 ({len(got)}B vs {len(want)}B) —— {why}")
        done.append(name)
    print(f"      {len(done)} 个形状: 镜像与参考逐字节相同 ({', '.join(done)})")


#: 第九维 `fp`（`docs/348`）的**运行**语料。两条链路同一份源：
#: `values` 覆盖函数值 / 闭包 / 函数类型形参 / 返回闭包 / 闭包当实参；
#: `gc_auto` 让捕获的 `ptr` 成为**唯一的活引用**（局部 `p` 在 `mk` 返回时就没了），
#: 中间 20000 次 `alloc(64)` 逼收集器反复跑 —— 捕获没被当根就收到"别人"的 1。
_CLOSURE_RUN_SRC: dict[str, tuple[str, bytes]] = {
    "values": (
        """choose write grammar tur2026.2

module closures_run
choose fp
choose runtime

fn inc(x: u64) -> u64 {
    return x + 1;
}

fn apply(f: (u64) -> u64, v: u64) -> u64 {
    return f(v);
}

fn mk(a: u64) -> (u64) -> u64 {
    return (x: u64) => x + a;
}

fn _start() {
    let g: (u64) -> u64 = &inc;
    let k: u64 = 5;
    let h: (u64) -> u64 = (x) => x + k;
    let a: u64 = apply(g, 1);
    let b: u64 = apply(h, 2);
    let c: u64 = apply((x: u64) => x * 3, 4);
    let d: (u64) -> u64 = mk(6);
    let e: u64 = d(1);
    print_num(a as i64);
    print(" ");
    print_num(b as i64);
    print(" ");
    print_num(c as i64);
    print(" ");
    print_num(e as i64);
    print("\\n");
    syscall4(60, 0, 0, 0);
}
""",
        f"{1 + 1} {2 + 5} {4 * 3} {6 + 1}\n".encode()),
    "gc_auto": (
        """choose write grammar tur2026.2

module closures_gc
choose fp
choose runtime
choose gc_auto

fn mk() -> () -> u32 {
    let p: ptr = alloc(16);
    store8(p, 0, 42);
    return () => load8(p, 0);
}

fn _start() {
    let g: () -> u32 = mk();
    let i: u32 = 0;
    while i < 20000 {
        let q: ptr = alloc(64);
        store8(q, 0, 1);
        i = i + 1;
    }
    print_num(g() as i64);
    print("\\n");
    syscall4(60, 0, 0, 0);
}
""",
        b"42\n"),
}


_EFFECT_RUN_SRC: dict[str, tuple[str, bytes]] = {
    "tail": (
        """choose write grammar tur2026.2

module effects_run
choose lspe_effects_true
choose runtime

effect Log {
    fn get() -> u32;
    fn add(v: u32) -> u32;
}

fn _start() {
    let n: u32 = handle Log {
        let a: u32 = perform Log.get();
        let b: u32 = perform Log.add(a);
        a + b
    } with {
        get() => { resume(40); }
        add(v) => { resume(v + 2); }
    };
    print_num(n as i64);
    print("\\n");
    syscall4(60, 0, 0, 0);
}
""",
        f"{40 + (40 + 2)}\n".encode()),
    # 同一个臂被**两个** perform 用，且臂的形参与调用方的局部**同名**：每个内联点
    # 各自一份改名副本，实参不许被臂的改名表改掉。
    "twice": (
        """choose write grammar tur2026.2

module effects_run_twice
choose lspe_effects_true
choose runtime

effect Log {
    fn add(v: u32) -> u32;
}

fn _start() {
    let base: u32 = 5;
    let n: u32 = handle Log {
        let x: u32 = perform Log.add(base);
        let y: u32 = perform Log.add(x);
        x + y
    } with {
        add(arg) => { resume(arg + 1); }
    };
    print_num(n as i64);
    print("\\n");
    syscall4(60, 0, 0, 0);
}
""",
        f"{(5 + 1) + ((5 + 1) + 1)}\n".encode()),
    # 捕获（A3b）：臂读外层 `base`，而 handle 体里又声明了一个同名局部。
    # 捕获在**进入处理器时**取值 —— 臂读到的必须是 40，不是体里的 7。
    "capture": (
        """choose write grammar tur2026.2

module effects_run_capture
choose lspe_effects_true
choose runtime

effect Log {
    fn get() -> u32;
}

fn _start() {
    let base: u32 = 40;
    let n: u32 = handle Log {
        let a: u32 = perform Log.get();
        a + 1
    } with {
        get() => { resume(base + 1); }
    };
    print_num(n as i64);
    print("\\n");
    syscall4(60, 0, 0, 0);
}
""",
        f"{((40 + 1) + 1)}\n".encode()),
    # abort（A3b）：`stop` 的臂不 resume，整个 handle 直接取 9（还捕获了外层 `k`），
    # 体里 `a + b` 不执行。
    "abort": (
        """choose write grammar tur2026.2

module effects_run_abort
choose lspe_effects_true
choose runtime

effect Log {
    fn get() -> u32;
    fn stop() -> u32;
}

fn _start() {
    let k: u32 = 9;
    let n: u32 = handle Log {
        let a: u32 = perform Log.get();
        let b: u32 = perform Log.stop();
        a + b
    } with {
        get() => { resume(40); }
        stop() => { return k; }
    };
    print_num(n as i64);
    print("\\n");
    syscall4(60, 0, 0, 0);
}
""",
        b"9\n"),
}


@test
def test_a_tail_resumptive_handle_runs():
    """A3a 的**运行**判据（`docs/341` §7.3）：尾续处理器跑出来的字节要对。

    **Why**：降级是"把臂体内联到 perform 的位置"。两边一样的错（参数绑错、resume 的值
    接错、语句次序错）时，编译判据照样全绿 —— 只有跑一遍能看见。期望值由 Python 按
    程序语义独立算出（40 + (40 + 2)），不取编译器的任何输出。

    **镜像也跑一遍**：降级之后就是普通 IR，过自举链接器的产物必须与参考逐字节相同。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    mir = _mirror()
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        for tag, (text, want) in sorted(_EFFECT_RUN_SRC.items()):
            src = td / f"eff_{tag}.lomt"
            src.write_text(text, encoding="utf-8", newline="\n")
            ll = _ref_ir(src, td)
            blob, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
            nat = td / f"eff_{tag}.native"
            nat.write_bytes(blob)
            rc, out = _run_bin(nat, f"eff_{tag}", td, timeout=60)
            assert rc == 0, f"[{tag}] 编译产物没跑通：rc={rc}，输出 {out!r}"
            assert out == want, f"[{tag}] 输出不对：期望 {want!r}，得到 {out!r}"
            llrepo = ROOT / "loment" / "build" / f"_eff_{tag}.ll"
            elfrepo = ROOT / "loment" / "build" / f"_eff_{tag}.elf"
            try:
                llrepo.write_bytes(ll.read_bytes())
                rcm, err = _mirror_run(mir, f"loment/build/_eff_{tag}.ll",
                                       f"loment/build/_eff_{tag}.elf")
                assert rcm == 0, f"[{tag}] 镜像退出 {rcm}: {err[-200:]}"
                got = elfrepo.read_bytes()
            finally:
                llrepo.unlink(missing_ok=True)
                elfrepo.unlink(missing_ok=True)
            assert got == blob, f"[{tag}] 镜像与参考不同 ({len(got)}B vs {len(blob)}B)"
    print(f"      {len(_EFFECT_RUN_SRC)} 个尾续处理器程序：跑出来的字节对，两只链接器产物相同")


@test
def test_a_closure_program_runs_through_both_linkers():
    """第九维 `fp`（`docs/348`）的**运行**判据：闭包程序跑出来的字节要对。

    **Why**：其余 fp 判据都停在"两个实现发出的字节相同"（`loment_p8_test` 的 m82 那一格、
    `loment_potato_emit_test`）。两边**一起**错的时候它们照样全绿 —— 闭包记录的捕获槽
    排错位、包装函数的调用约定排错，两边是同一个人写的两份代码，一样会犯。这一条不问
    产物长得像什么，只问**跑出来的字节**；期望值由 Python 按程序语义独立算出，不取编译器
    的任何输出。`gc_auto` 那一半再钉一层：捕获的 `ptr` 是块在堆上的**唯一**活引用，
    收集器每轮都被 20000 次 `alloc(64)` 逼着跑 —— 捕获没登记成根，读回的就是别人的 1。

    **镜像也跑一遍**：同一份 IR 过自举链接器，产物必须与参考**逐字节相同**（相同就只跑一次）。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    mir = _mirror()
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        for tag, (text, want) in sorted(_CLOSURE_RUN_SRC.items()):
            src = td / f"{tag}.lomt"
            src.write_text(text, encoding="utf-8", newline="\n")
            ll = _ref_ir(src, td)
            blob, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
            nat = td / f"{tag}.native"
            nat.write_bytes(blob)
            rc, out = _run_bin(nat, f"fp_{tag}", td, timeout=60)
            assert rc == 0, f"[{tag}] 编译产物没跑通：rc={rc}，输出 {out!r}"
            assert out == want, f"[{tag}] 输出不对：期望 {want!r}，得到 {out!r}"
            llrepo = ROOT / "loment" / "build" / f"_fp_{tag}.ll"
            elfrepo = ROOT / "loment" / "build" / f"_fp_{tag}.elf"
            try:
                llrepo.write_bytes(ll.read_bytes())
                rcm, err = _mirror_run(mir, f"loment/build/_fp_{tag}.ll",
                                       f"loment/build/_fp_{tag}.elf")
                assert rcm == 0, f"[{tag}] 镜像退出 {rcm}: {err[-200:]}"
                got = elfrepo.read_bytes()
            finally:
                llrepo.unlink(missing_ok=True)
                elfrepo.unlink(missing_ok=True)
            assert got == blob, f"[{tag}] 镜像与参考不同 ({len(got)}B vs {len(blob)}B)"
    print(f"      {len(_CLOSURE_RUN_SRC)} 个闭包程序：跑出来的字节对，两只链接器产物相同")


@test
def test_selfhost_mirror_matches_reference_on_thread_spawn():
    """自举镜像的 `thread_spawn` 定制序列与参考 `lomelf.py` **逐字节相同**。

    **Why**：那条序列是**字面机器码**（不是一串 `mov_*` 助手拼出来的），两侧各写一遍 ——
    参考侧是 `Emitter._SPAWN_HEAD` / `_SPAWN_TAIL`，镜像侧是 `do_call_spawn` 里那一串
    `e1`。**它们漂一个字节就是另一份产物**：`jne 0x13` 那个位移是按后面 19 字节算的
    （3+2+5+2+5+2），少一个字节就跳过 `.parent` 落到子线程那条路上；`call` 的相对地址
    错开就是跑飞。而**别的判据一条都看不见** —— `loment_thread_test` 跑的是参考侧发的
    产物，镜像那条路它碰不到（那边要用 clang 建镜像，代价太大，这里已经建过了）。

    **探针源码从 `loment_thread_test` 借**（同一个常量，不抄第二份）：那份是这条构造的
    主人，这里只做"同一份 IR 过两个链接器"的字节比对。
    """
    import loment_thread_test as th
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    mir = _mirror()
    src = ROOT / "loment" / "build" / "_thread_probe.lomt"
    llrepo = ROOT / "loment" / "build" / "_thread_twin.ll"
    elfrepo = ROOT / "loment" / "build" / "_thread_twin.elf"
    src.parent.mkdir(parents=True, exist_ok=True)
    try:
        src.write_text(th._WORKER, encoding="utf-8", newline="\n")
        mod = lomentc.load(src)
        deps = lomentc.resolve_deps(mod, ROOT, src.parent, entry=src)
        errs = lomentc.check(mod, deps=deps, _dep_pass=True)
        assert not errs, f"线程探针自己检查不过: {errs[:2]}"
        ll = lomentc.emit_llvm(mod, ROOT, deps)
        llrepo.write_text(ll, encoding="utf-8", newline="\n")
        want = lomelf.compile_ll(ll)[0]
        rc, err = _mirror_run(mir, "loment/build/_thread_twin.ll",
                              "loment/build/_thread_twin.elf")
        assert rc == 0, f"镜像编线程探针退出 {rc}: {err[-200:]}"
        got = elfrepo.read_bytes()
    finally:
        for p in (src, llrepo, elfrepo):
            p.unlink(missing_ok=True)
    assert got == want, (f"镜像的 thread_spawn 序列与参考不同 "
                         f"({len(got)}B vs {len(want)}B)")
    print(f"      thread_spawn: 镜像与参考逐字节相同 ({len(got)}B)")


@test
def test_both_linkers_agree_on_a_negative_immediate():
    """**负立即数**: 操作数的跨度要含 `-`。

    LLVM IR 的立即数允许负号（`gc_manual` 的分配器里那句 `and i32 %need0, -8` 是第一处），
    而镜像里的操作数是拿"词"量出来的 —— 那一刻它不认 `-`，于是 `-8` 被量成**长度 0**：
    常量物化读到空串，**镜像发 `0`、参考发 `-8`**。

    这条**不依赖分配器**（它哪天不再用负立即数，这条照样在）：把一份语料里的某个正常量
    **取负**，两份链接器仍必须逐字节相同。替换点**找不到就红** —— 免得例句改过之后
    这条静默地什么也没测。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    mir = _mirror()
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        ll = _ref_ir(ROOT / "loment" / "examples" / "user_hello.lomt", td)
        text = ll.read_text(encoding="utf-8")
        old = "(i64 60, i64 0, i64 0, i64 0)"
        assert text.count(old) == 1, f"夹具漂了: user_hello 的 IR 里那个实参串出现 {text.count(old)} 次"
        neg = td / "_neg.ll"
        neg.write_text(text.replace(old, "(i64 -60, i64 0, i64 0, i64 0)"),
                       encoding="utf-8")
        want, _info = lomelf.compile_ll(neg.read_text(encoding="utf-8"))
        llrepo = ROOT / "loment" / "build" / "_neg_imm.ll"
        elfrepo = ROOT / "loment" / "build" / "_neg_imm.elf"
        try:
            llrepo.write_bytes(neg.read_bytes())
            rc, err = _mirror_run(mir, "loment/build/_neg_imm.ll", "loment/build/_neg_imm.elf")
            assert rc == 0, f"镜像退出 {rc}: {err[-200:]}"
            nat = elfrepo.read_bytes()
        finally:
            elfrepo.unlink(missing_ok=True)
            llrepo.unlink(missing_ok=True)
        assert nat == want, (f"负立即数: 镜像与参考不同 ({len(nat)}B vs {len(want)}B) —— "
                             f"量操作数跨度时把 `-` 丢了?")
    print("      负立即数: 两份链接器逐字节相同")


@test
def test_both_linkers_chmod_the_output_to_0755():
    """孪生判据 (#2129): 两个链接器对同一份最小 `.ll` 在 POSIX 上的产物都是 0755。

    `tools/lomelf.py` 写完后 `os.chmod(out, 0o755)`；镜像 (`loment/tools/lomelf.lomt`)
    只 open(0644) 不 chmod —— 直接调用 `loment-lomelf` 的调用方拿到**不可执行**的产物。
    `loment build` 的启动器会补 chmod，所以只测 build 看不见这条漂移；这里直接驱动两个
    链接器本身，产物落在 **WSL 原生 /tmp**（drvfs 上的 mode 位是合成的，全 777 不作数），
    再 `stat -c %a` 核两份产物、并各执行一遍（修前是 `Permission denied`，rc 126）。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    r0 = _sh("python3 --version", 60)
    if r0.returncode != 0:
        print("      SKIP: POSIX shell 里没有 python3（参考链接器 CLI 跑不了）")
        return
    mir = _mirror()
    ir = """define i32 @main() {
entry:
  ret i32 0
}
"""
    llrepo = ROOT / "loment" / "build" / "_2129_mode.ll"
    ref_out = f"{_T}2129_ref.elf"
    mir_out = f"{_T}2129_mir.elf"
    try:
        llrepo.write_text(ir, encoding="utf-8", newline="\n")
        # 参考侧走 CLI（`main()` 的 chmod 只在**落盘**时发生，`lomelf.compile_ll` 不落盘）。
        r1 = _sh(f"cd {_wsl_path(ROOT)} && python3 tools/lomelf.py "
                 f"loment/build/_2129_mode.ll -o {ref_out}; echo -n $?", 300)
        assert r1.returncode == 0, r1.stderr[-300:]
        # `lomelf.py` 会把 `[OK] …` 打到 stdout，退出码接在最后一行。
        assert r1.stdout.decode().strip().splitlines()[-1] == "0", "参考链接器退出非 0"
        rc2, err2 = _mirror_run(mir, "loment/build/_2129_mode.ll", mir_out)
        assert rc2 == 0, f"镜像退出 {rc2}: {err2[-300:]}"
        r3 = _sh(f"stat -c '%a' {ref_out} {mir_out}", 60, text=True)
        modes = r3.stdout.strip().split()
        assert modes == ["755", "755"], f"两份产物的模式不对 (期望都 755): {modes}"
        for out in (ref_out, mir_out):
            r4 = _sh(f"{out}; echo -n $?", 60, text=True)
            assert r4.stdout.strip() == "0", f"{out} 不可执行 (rc {r4.stdout.strip()!r})"
    finally:
        llrepo.unlink(missing_ok=True)
    print("      两个链接器对同一份输入: 产物模式都是 0755 且可直接执行")


@test
def test_lomelf_rebuilds_the_compiler_without_clang():
    """**重建不需要 clang**: lomelf(种子) -> 一个能用的 Loment 编译器, 且它自编译
    `driver.lomt` 的产物**与种子逐字节相同**（定点成立）。整条链没有 clang 参与。

    这是 0.1.4 Alpha2 那条最严口径（"连发布/重建都不需要 C 编译器"）在**参考侧**的落地；
    真正消掉"第一个二进制"的是 docs/167 §5 第 4 条的 genesis。
    """
    if not _wsl():
        print("      SKIP: 无 WSL")
        return
    seed = ROOT / "loment" / "build" / "selfhost_driver.ll"
    assert seed.exists(), "缺自举种子"
    drv, _info = lomelf.compile_ll(seed.read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        elf = td / "drv.elf"
        elf.write_bytes(drv)
        binn = f"{_T}lomelf_drv.bin"
        outp = td / "drv2.ll"
        errp = td / "drv2.err"
        # **stderr 落文件而不是 /dev/null**: 这条曾经偶发红过一次, 而当时错误被丢掉了,
        # 只留下"退出码 1" —— 一份说不出理由的红对本仓库没有用 (旁边那条重建用例一直是这么做的)。
        script = (
            f"cp {_wsl_path(elf)} {binn} && chmod +x {binn} && "
            f"cd {_wsl_path(ROOT)} && {binn} loment/selfhost/driver.lomt "
            f"> {_wsl_path(outp)} 2> {_wsl_path(errp)}; echo -n $?"
        )
        # 1800（2026-11-11）：这一句是"用重建出的编译器编一遍 `driver.lomt`"，而它
        # 与种子同量级增长（6.33 MB）。CI 的 runner 比本机慢一倍多，900 秒在 6.2 MB
        # 那一代就已经贴着边；1800 是**存活护栏**不是性能指标 —— 真挂死仍在半小时内报出。
        # 同一条理由见 `tools/loment_seed.py::bootstrap`。
        r = _sh(script, 1800)
        etxt = errp.read_text(encoding="utf-8", errors="replace")[-400:] if errp.exists() else ""
        assert r.stdout.decode().strip() == "0", \
            f"原生编译器退出非零: {r.stdout[:40]!r} stderr={etxt!r}"
        got = outp.read_bytes()
    want = seed.read_bytes()
    assert got == want, f"[定点不成立] 自编译产物 {len(got)}B != 种子 {len(want)}B"
    print(f"      lomelf(种子) -> 编译器 -> 自编译产物 == 种子 ({len(got)}B), 全程无 clang")


@test
def test_lomelf_selfhost_rebuilds_the_compiler():
    """**自举侧也能重建编译器**: 种子 ->(clang 一次)-> stage1 -> 编出镜像 `lomelf.lomt`
    -> 镜像把**种子**编成一个编译器 -> 那个编译器自编译 `driver.lomt` 的产物 == 种子。

    也就是说"重建这套工具链不需要 C 编译器、也不需要解释器"在**自举侧**成立 ——
    clang 只在第一步（种子 -> stage1）出现，那一步的终点是 docs/167 §5 记的 genesis。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    seed = ROOT / "loment" / "build" / "selfhost_driver.ll"
    assert seed.exists(), "缺自举种子"
    mir = _mirror()
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        # 镜像编种子 -> 新的编译器
        seed_c = td / "seed.elf"
        r3 = _sh(
            f"cp {_wsl_path(mir)} {_T}lomelf_rb2.bin && chmod +x {_T}lomelf_rb2.bin && "
            f"cd {_wsl_path(ROOT)} && {_T}lomelf_rb2.bin loment/build/selfhost_driver.ll "
            f"{_wsl_path(seed_c)}", 1800, text=True)
        assert r3.returncode == 0, f"镜像编种子失败: {r3.stderr[-300:]}"
        # 用它自编译 driver.lomt, 与种子比
        outp = td / "again.ll"
        r4 = _sh(
            f"cp {_wsl_path(seed_c)} {_T}lomelf_rb3.bin && chmod +x {_T}lomelf_rb3.bin && "
            f"cd {_wsl_path(ROOT)} && {_T}lomelf_rb3.bin loment/selfhost/driver.lomt "
            f"> {_wsl_path(outp)} 2> {_wsl_path(td / 'err.txt')}; echo -n $?", 1800,
            text=True)
        errf = td / "err.txt"
        etxt = errf.read_text(encoding="utf-8", errors="replace")[-300:] if errf.exists() else ""
        assert r4.stdout.strip() == "0", f"重建出的编译器退出非零: {r4.stdout[:40]!r} {etxt!r}"
        got = outp.read_bytes()
    want = seed.read_bytes()
    assert got == want, f"[自举侧定点不成立] {len(got)}B != 种子 {len(want)}B"
    print(f"      镜像 -> 编译器 -> 自编译产物 == 种子 ({len(got)}B), 自举侧全程无 clang 无解释器")


@test
def test_lomelf_selfhost_links_foreign_object():
    """**自举链接器也读外部 `.o`** (docs/173 FFI): 镜像 + `--link` 的产物与参考**逐字节相同**,
    而且跑出正确答案。

    这是 `docs/174 §4.1` 那条缺口的判据 —— 在此之前自举侧对 `--link` 是**硬拒**, 也就是说
    **装好的工具链根本链不了 `extern`** (仓库里能跑、包里的不能)。判据落在"镜像能链 +
    产物与参考一致 + 跑对", 不是"IR 里有 declare"。

    两个场景: **单对象** (C ABI 传参) 与 **双对象** (再加"第一个对象的符号名不能被第二个
    对象的读入盖掉")。双对象那条是**必须**的: 名字池的基若放错, 单对象照样绿。

    夹具与 `loment_ffi_test` 共用 (同一份 C 与同一份 Loment 源码), 不抄第二遍 —— 抄一份
    就会漂一份, 而"非交换运算"那条教训正是夹具本身的问题。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    mir = _mirror()
    bld = ROOT / "loment" / "build"
    # (标签, Loment 源码, C 源文件, --link 的顺序, 期望退出码)
    cases = [
        ("ffi", ffitest.LOMENT_SOURCE,
         [(ffitest.C_SOURCE, "c")], ["c"], 52),
        ("ffi2", ffitest.LOMENT_TWO_OBJECTS_SOURCE,
         [(ffitest.C_SOURCE, "c"), (ffitest.C2_SOURCE, "d")], ["c", "d"], 75),
        # 跨对象重定位 (docs/173 阶段 2): a.o 里的 PLT32 指向只有 b.o 知道的 c_sub。
        # 这条必须逐字节比 —— 自举侧重定位算错的话, 参考侧照样绿。
        ("ffi3", ffitest.LOMENT_MULTI_SOURCE,
         [(ffitest.C_CALLER_SOURCE, "a"), (ffitest.C_SUB_SOURCE, "b")], ["a", "b"], 22),
        # **收编面**（`docs/219` §6）：这份 C 要 `memcpy`/`memset`/`memcmp`，两个链接器
        # 各自**发出同一段收编面**（参考侧字面字节、自举侧同一串的 hex）—— 这一格逐字节
        # 比的就是那 102 字节。参考侧发了、自举侧忘了发，这里必红。
        ("ffi4", ffitest.LOMENT_CONSCRIPT_SOURCE,
         [(ffitest.C_CONSCRIPT_SOURCE, "cons")], ["cons"], 130),
        # **C2**（`docs/219` §8）：`malloc`/`free` 是**换 ABI 的薄壳**，底下调我们的堆 ——
        # 壳里的 `call` 是**回填**出来的（两侧都算 rel32），所以这一格逐字节比的就是
        # 那两条薄壳有没有算成同一个地址。
        ("ffi5", ffitest.LOMENT_MALLOC_SOURCE,
         [(ffitest.C_MALLOC_SOURCE, "mallocc")], ["mallocc"], 42),
        # **数据节**（`docs/219` §8b 第 1 条）：`.rodata` 里的字符串 + `.data.rel.ro`
        # 里指向它们的表。这一格逐字节比的是**两边把数据节摆在同一个地址上** ——
        # 摆错顺序（bss 与对象数据重叠）、或数据重定位算错，都会当场红。
        ("ffi6", ffitest.LOMENT_DATA_SOURCE,
         [(ffitest.C_DATA_SOURCE, "datac")], ["datac"], 100),
        # **局部符号按对象改名**（2026-10-15，`FujoJTOP/loment#359`）：两个成员各有同名的
        # 局部常量（`.LC0`），`b.o` 排在前面 —— 老病是"先来的为准"，第二个成员的常量会
        # 解析到第一个上（静默指错）。两侧都要各自解对，产物还要逐字节相同。
        ("ffi7", ffitest.LOMENT_LOCAL_COLLIDE,
         [(ffitest.C_LOCAL_A, "a"), (ffitest.C_LOCAL_B, "b")], ["b", "a"], 7),
        # **C 调用点的栈对齐**（同一天同一笔）：C 侧报进入时 `rsp % 16`，SysV 要 **8**。
        # 自举侧也要有自己的对齐序列，而且与参考**逐字节相同**。
        ("ffi8", ffitest.LOMENT_ALIGN, [(ffitest.C_ALIGN, "al")], ["al"], 8),
    ]
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        bld.mkdir(parents=True, exist_ok=True)
        for tag, lomt_src, csrcs, order, want_rc in cases:
            objs, clones = {}, []
            for text, stem in csrcs:
                (td / f"{stem}.c").write_text(text, encoding="utf-8", newline="\n")
                assert ffitest.compile_c(_clang(), td / f"{stem}.c", td / f"{stem}.o") == 0, \
                    "C 编译失败"
                objs[stem] = td / f"{stem}.o"
            src = td / f"{tag}.lomt"
            src.write_text(lomt_src, encoding="utf-8", newline="\n")
            ll = _ref_ir(src, td)
            want, _info = lomelf.compile_ll(
                ll.read_text(encoding="utf-8"),
                [lomelf.ForeignObject(objs[s]) for s in order],
                allow_ports=True)     # 开发通道：这几份 C 都带端口（docs/222 §4 的门）
            # 外部对象与 IR 都要放成**仓库内相对路径** —— 镜像在 WSL 里按相对路径找。
            llrepo = bld / f"_mirror_{tag}.ll"
            elfrepo = bld / f"_mirror_{tag}.elf"
            rel_objs = [f"loment/build/_mirror_{tag}_{s}.o" for s in order]
            try:
                llrepo.write_bytes(ll.read_bytes())
                for stem, rel in zip(order, rel_objs):
                    p = ROOT / rel
                    p.write_bytes(objs[stem].read_bytes())
                    clones.append(p)
                nat_rc, err = _mirror_run(mir, f"loment/build/_mirror_{tag}.ll",
                                          f"loment/build/_mirror_{tag}.elf", tuple(rel_objs))
                assert nat_rc == 0, f"[{tag}] 镜像 + --link 退出 {nat_rc}: {err[-300:]}"
                nat = elfrepo.read_bytes()
                assert nat == want, f"[{tag}] 镜像的 FFI 产物与参考不同 ({len(nat)}B vs {len(want)}B)"
                rc, out = _run_bin(elfrepo, f"ffi_{tag}", td)
                assert rc == want_rc, f"[{tag}] 跑出的结果不对: rc={rc} (期望 {want_rc}) {out[:120]!r}"
            finally:
                for p in [elfrepo, llrepo, *clones]:
                    p.unlink(missing_ok=True)
    print(f"      镜像 + --link {len(cases)} 例 (单对象/双对象/跨对象重定位/收编面/堆的薄壳/数据节): "
          f"与参考逐字节相同, 退出码 " + " / ".join(str(c[4]) for c in cases))


@test
def test_lomelf_selfhost_links_a_real_archive():
    """**自举链接器读真 `ar` 归档**（`docs/173` 阶段 2，`FujoJTOP/loment#405`）。

    在这之前它一次只驻留**一个** `.o`，对 `.a` 是硬拒 —— 于是"整个 zlib 归档过不过自举
    链接器"这一问答**否**，而包里装的正是这一只。判据沿用 `#359` 那条的**同一份 Loment 源**
    （`loment_ffi_test.ZLIB_STATIC_SRC`，参考那一半在那边过）：真 `libz.a` → 镜像 + `--link`
    → 产物与参考**逐字节相同** → 跑出 `compress → uncompress → 原文`。

    **定点这一半是判据的另一半**：整包收会把 `gz*` 那些成员的 `fopen`/`printf` 一并拖进来，
    端口门于是把整个库拒掉 —— 所以这一格还要求"挑出来的成员**少于**归档里的成员数"
    （见 `test_a_real_static_library_round_trips` 里参考侧的同一条断言）。
    **证伪**：比对方向写反的那一份必须报 40。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    mir = _mirror()
    bld = ROOT / "loment" / "build"
    bld.mkdir(parents=True, exist_ok=True)
    ark = ffitest._system_libz(bld / "_mirror_libz.a")
    if ark is None:
        print("      SKIP: 这台机器上没有 libz.a（要 zlib1g-dev）—— 这一格测不了")
        return
    rel_ark = "loment/build/_mirror_libz.a"
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        try:
            for tag, src_text, want_rc in (("zlib", ffitest.ZLIB_STATIC_SRC, 0),
                                           ("zlibr", ffitest.ZLIB_STATIC_FALSIFIER_SRC, 40)):
                src = td / f"{tag}.lomt"
                src.write_text(src_text, encoding="utf-8", newline="\n")
                ll = _ref_ir(src, td)
                want, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"),
                                                [lomelf.load_foreign(ark)], allow_ports=True)
                llrepo = bld / f"_mirror_{tag}.ll"
                elfrepo = bld / f"_mirror_{tag}.elf"
                try:
                    llrepo.write_bytes(ll.read_bytes())
                    rc, err = _mirror_run(mir, f"loment/build/_mirror_{tag}.ll",
                                          f"loment/build/_mirror_{tag}.elf", (rel_ark,))
                    assert rc == 0, f"[{tag}] 镜像 + --link 退出 {rc}: {err[-300:]}"
                    nat = elfrepo.read_bytes()
                    assert nat == want, \
                        f"[{tag}] 镜像的归档产物与参考不同 ({len(nat)}B vs {len(want)}B)"
                    got, out = _run_bin(elfrepo, f"zlib_{tag}", td)
                    assert got == want_rc, \
                        f"[{tag}] 跑出的结果不对: rc={got} (期望 {want_rc}) {out[:120]!r}"
                finally:
                    elfrepo.unlink(missing_ok=True)
                    llrepo.unlink(missing_ok=True)
        finally:
            ark.unlink(missing_ok=True)
    print("      镜像 + 真 libz.a: 产物与参考逐字节相同, compress/uncompress 回原文 (rc=0)"
          "；证伪件报 40")


@test
def test_a_corrupt_shared_object_is_a_diagnostic_not_a_traceback():
    """改坏**一个字段**的 `.so` 要报 `Unsupported`，不是 Python 栈，也不是转圈（`#592`、`#603`）。

    四个探针与 issue 里那批同一形状：`e_shoff` 越界、`e_shnum` 过大、文件截断一半，
    外加一个 `.gnu.version_d` 的 `vd_next` **自环** —— 最后那一刀在没有界的那一版里是
    死循环（100% CPU、一句话都不说），所以这条判据同时钉住"不会转圈"。

    `Unsupported` 是链接器对"这个输入我处理不了"的唯一口径（`ForeignObject` 那边一直
    如此，见 `#167`）。改成它意味着：**用户拿到的是文件名 + 哪张表越界**，而不是
    `struct.error: unpack_from requires a buffer of at least …`。
    """
    # 走 `_system_so` 的**两条腿**（本机 + WSL）：原先这里是裸 `Path(...).is_file()`，
    # 于是 Windows 侧永远看不见 WSL 里那份 `libz.so.1` —— 库明明装着，判据却报"要 zlib1g"。
    # 同一份文件里另外两条 libz 判据用的都是 `_system_so`，只有这一条漏了。
    with tempfile.TemporaryDirectory() as tds:
        src = ffitest._system_so(Path(tds) / "libz.so.1", ffitest.LIBZ_SO_CANDIDATES)
        if src is None:
            print("      SKIP: 这台机器上没有 libz.so（要 zlib1g）")
            return
        good = src.read_bytes()
    if len(good) < 64 or good[:4] != b"\x7fELF":
        print("      SKIP: libz.so 不是 ELF64")
        return

    def with_u(off: int, fmt: str, val: int) -> bytes:
        b = bytearray(good)
        struct.pack_into(fmt, b, off, val)
        return bytes(b)

    cases = {
        "e_shoff 越界": with_u(40, "<Q", 0xFFFFFF0),
        "e_shnum 过大": with_u(60, "<H", 60000),
        "文件截断一半": good[: len(good) // 2],
    }

    # 版本表自环：自己读一遍节头找到 `.gnu.version_d`，把第一条的 `vd_next` 写成 0
    # （`vo += 0` ⇒ 原地打转）。这一段用独立的最小读法，不借被测代码 —— 否则一个读错
    # 会把夹具也一起读错，两边一致地错。
    e_shoff, = struct.unpack_from("<Q", good, 40)
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", good, 58)
    secs = []
    for k in range(e_shnum):
        _no, _ty, _fl, _ad, off, size, _li, _in, _a2, _en = \
            struct.unpack_from("<IIQQQQIIQQ", good, e_shoff + k * e_shentsize)
        secs.append((_no, off, size))
    sbase = secs[e_shstrndx][1]
    verd = None
    for nameoff, off, size in secs:
        end = good.index(b"\x00", sbase + nameoff)
        if good[sbase + nameoff:end] == b".gnu.version_d":
            verd = (off, size)
            break
    # ⚠ `vd_next == 0` **不是**自环：那条链以 0 结尾，它是"到此为止"。真正的危险是
    # 两种走法：一步跳出这一节（大 nxt），或者一步只走 1 字节、永远踩不到 0。
    if verd is not None:
        b = bytearray(good)
        struct.pack_into("<I", b, verd[0] + 16, 0x00FFFFFF)   # vd_next 跳出这一节
        cases["版本定义链跳出这一节"] = bytes(b)
        b2 = bytearray(good)
        struct.pack_into("<I", b2, verd[0] + 16, 1)           # 每一步只走 1 字节
        cases["版本定义链走不完"] = bytes(b2)

    with tempfile.TemporaryDirectory(prefix="so-mut-") as td:
        for name, data in cases.items():
            p = Path(td) / "m.so"
            p.write_bytes(data)
            try:
                lomelf.SharedObject(p)
            except lomelf.Unsupported as e:
                assert "m.so" in str(e), f"{name}: 报错里没有文件名: {e}"
            except Exception as e:                       # noqa: BLE001
                raise AssertionError(
                    f"{name}: 抛了 {type(e).__name__}，不是 Unsupported: {e}")
            else:
                raise AssertionError(f"{name}: 改坏的 .so 被当成好的收了")
    print(f"      {len(cases)} 种改坏的 .so 都报 Unsupported"
          f"（含版本表跳出/走不完，不再转圈）")

    # **镜像那一侧**（`#593` / `#594`）：包里跑的就是它。它的 `so_load` 把文件长度 `n`
    # 收进形参、一次也没用过 —— 176 字节的坏文件能读到 32 MiB 外（SIGSEGV），或者读到
    # 上一个 `--link` 文件留下的字节（诊断指错方向）；DT_STRTAB 缺了还会把 ELF 头那几个
    # 字节当成 SONAME 写进 `DT_NEEDED`。两半都要**退出非零并说一句话**。
    if not (_clang() and _wsl()):
        print("      SKIP 镜像侧: 无 clang/WSL")
        return
    mir = _mirror()
    bld = ROOT / "loment" / "build"
    bld.mkdir(parents=True, exist_ok=True)
    llrepo = bld / "_mirror_so_mut.ll"
    outrepo = bld / "_mirror_so_mut.elf"
    sorepo = bld / "_mirror_so_mut.so"
    with tempfile.TemporaryDirectory(prefix="so-mut-mir-") as tdm:
        src = Path(tdm) / "m.lomt"
        src.write_text("module m\n\nextern fn compress(a: ptr, b: u32) -> i32;\n\n"
                       "fn _start() -> u32 {\n    return 0;\n}\n",
                       encoding="utf-8", newline="\n")
        llrepo.write_bytes(_ref_ir(src, Path(tdm)).read_bytes())
    # 版本定义链那两刀是**参考侧独有**的：镜像是按**节类型**找 `.dynsym` / `.gnu.version`，
    # 从来不读 `.gnu.version_d`（它不需要"版本名的说法"，那份只用于参考的错误消息）。
    # 它压根不碰那一段，所以改那一段它没反应——**留着会是一条测不到东西的断言**。
    mir_cases = {k: v for k, v in cases.items() if "版本定义链" not in k}
    try:
        for name, data in mir_cases.items():
            sorepo.write_bytes(data)
            rc, err = _mirror_run(mir, "loment/build/_mirror_so_mut.ll",
                                  "loment/build/_mirror_so_mut.elf",
                                  ("loment/build/_mirror_so_mut.so",))
            assert rc != 0, f"[镜像] {name}: 改坏的 .so 被收下了 (rc=0)"
            assert "共享对象" in err, (
                f"[镜像] {name}: 没说出是共享对象（信号？）rc={rc} {err[-200:]!r}")
    finally:
        for f in (llrepo, outrepo, sorepo):
            f.unlink(missing_ok=True)
    print(f"      镜像侧：{len(mir_cases)} 种改坏的 .so 都退出非零并点名")


@test
def test_lomelf_selfhost_links_a_real_shared_object():
    """**自举链接器链真 `.so`**（`docs/183` §4 的 V2，`#360`）。

    与参考那一半（`loment_ffi_test.test_a_real_shared_library_is_bound_at_run_time`）
    **同一份 Loment 源**：真 `libz.so` → 镜像 + `--link` → 产物与参考**逐字节相同** →
    跑出 `compress → uncompress → 原文`。`.so` 的字节一个也不进产物 —— 这条量的是
    "同一个答案，两种实现"。

    **端口门**也在这一格里量**否定**的那一半：同一个 `.so`、不给 `--allow-ports`，
    镜像必须拒（发行通道里这条路是关着的）。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    mir = _mirror()
    bld = ROOT / "loment" / "build"
    bld.mkdir(parents=True, exist_ok=True)
    so = ffitest._system_so(bld / "_mirror_libz.so.1", ffitest.LIBZ_SO_CANDIDATES)
    if so is None:
        print("      SKIP: 这台机器上没有 libz.so（要 zlib1g）—— 这一格测不了")
        return
    rel_so = "loment/build/_mirror_libz.so.1"
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        try:
            for tag, src_text, want_rc in (("zso", ffitest.ZLIB_STATIC_SRC, 0),
                                           ("zsor", ffitest.ZLIB_STATIC_FALSIFIER_SRC, 40)):
                src = td / f"{tag}.lomt"
                src.write_text(src_text, encoding="utf-8", newline="\n")
                ll = _ref_ir(src, td)
                want, info = lomelf.compile_ll(ll.read_text(encoding="utf-8"),
                                               [lomelf.load_foreign(so)], allow_ports=True)
                assert info["shared"] == ["libz.so.1"], info
                llrepo = bld / f"_mirror_{tag}.ll"
                elfrepo = bld / f"_mirror_{tag}.elf"
                try:
                    llrepo.write_bytes(ll.read_bytes())
                    rc, err = _mirror_run(mir, f"loment/build/_mirror_{tag}.ll",
                                          f"loment/build/_mirror_{tag}.elf", (rel_so,))
                    assert rc == 0, f"[{tag}] 镜像 + --link .so 退出 {rc}: {err[-300:]}"
                    nat = elfrepo.read_bytes()
                    assert nat == want, (
                        f"[{tag}] 镜像的动态产物与参考不同 ({len(nat)}B vs {len(want)}B)")
                    got, out = _run_bin(elfrepo, f"zso_{tag}", td)
                    assert got == want_rc, (
                        f"[{tag}] 跑出的结果不对: rc={got}（期望 {want_rc}）{out[:120]!r}")
                finally:
                    elfrepo.unlink(missing_ok=True)
                    if tag == "zsor":
                        llrepo.unlink(missing_ok=True)
            # 端口门（否定那一半）：同一份 `.ll` + 同一个 `.so`，不给开关必须拒。
            rc2, err2 = _mirror_run(mir, "loment/build/_mirror_zso.ll",
                                    "loment/build/_mirror_zso_gate.elf", (rel_so,),
                                    ports=False)
            assert rc2 != 0, "发行通道居然收下了共享对象"
            assert "--allow-ports" in err2, f"拒的理由没说到开关: {err2[-300:]!r}"
            # `#634`：这条消息曾经说"发行版里这条路是关着的"——渠道 2026-10-17 已开。
            assert "关着的" not in err2, f"还在说渠道关着: {err2[-300:]!r}"
        finally:
            (bld / "_mirror_zso.ll").unlink(missing_ok=True)
            (bld / "_mirror_zso_gate.elf").unlink(missing_ok=True)
            so.unlink(missing_ok=True)
    print("      镜像 + 真 libz.so: 产物与参考逐字节相同, compress/uncompress 回原文 (rc=0)"
          "；证伪件报 40；不给 --allow-ports 就拒")


@test
def test_the_mirror_linker_refuses_ports_without_the_dev_flag():
    """自举链接器的**端口门**（`docs/222` §4）：解析之后**仍然悬空**的外源符号，
    不给 `--allow-ports` 就**必须拒**；收编面能提供的不算端口（`#615`）。

    参考侧那条在 `loment_ffi_test::test_the_port_gate_refuses_by_default_...`；这一条是它
    的孪生。**为什么非要有**：包里装的是**自举**那一只链接器 —— 只有它也拒，
    "0.1.4.5 里 libc 不可调用"才是真的。参考拒、自举收，是最坏的那种分叉。

    ⚠ 夹具与参考侧同一次换过（`#615`）：`memcpy`/`memset`/`memcmp` 由收编面提供、
    解析之后不再悬空 —— 拿它们测门等于把"提过一个名字"当成"通向世界"。所以**两份都要测**：
    `cons.o` 不给旗必须**收**（`#615` 的正面），`port.o`（调 `time`）不给旗必须**拒**。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    mir = _mirror()
    td = Path(tempfile.mkdtemp(prefix="mf_"))
    bld = ROOT / "loment" / "build"
    bld.mkdir(parents=True, exist_ok=True)
    src = td / "portgate.lomt"
    src.write_text(ffitest.LOMENT_CONSCRIPT_SOURCE, encoding="utf-8", newline="\n")
    ll = _ref_ir(src, td)
    (td / "cons.c").write_text(ffitest.C_CONSCRIPT_SOURCE, encoding="utf-8", newline="\n")
    assert ffitest.compile_c(_clang(), td / "cons.c", td / "cons.o") == 0
    (td / "port.c").write_text(ffitest.C_PORT_SOURCE, encoding="utf-8", newline="\n")
    assert ffitest.compile_c(_clang(), td / "port.c", td / "port.o") == 0
    llrepo = bld / "_mirror_portgate.ll"
    consrepo = bld / "_mirror_portgate_cons.o"
    portrepo = bld / "_mirror_portgate_port.o"
    try:
        llrepo.write_bytes(ll.read_bytes())
        consrepo.write_bytes((td / "cons.o").read_bytes())
        portrepo.write_bytes((td / "port.o").read_bytes())
        rc, err = _mirror_run(mir, "loment/build/_mirror_portgate.ll",
                              "loment/build/_mirror_portgate_cons.elf",
                              ("loment/build/_mirror_portgate_cons.o",), ports=False)
        assert rc == 0, (
            "收编面能提供的名字被自举链接器当成了端口 —— 解析之后它根本不悬空（`#615`）："
            + err[-300:])
        rc2, err2 = _mirror_run(mir, "loment/build/_mirror_portgate.ll",
                                "loment/build/_mirror_portgate_port.elf",
                                ("loment/build/_mirror_portgate_port.o",), ports=False)
        assert rc2 != 0, (
            "自举链接器**没有**端口门 —— 带未定义符号的对象照收，于是包里的 "
            "`loment build --link` 又把 libc 放进来了（`docs/222` §4）")
        assert "undefined symbols" in err2, f"拒绝理由没说出端口：{err2[-300:]}"
        print("      自举链接器：收编面默认收；真正悬空的符号不给 --allow-ports 就拒")
    finally:
        for q in (llrepo, consrepo, portrepo,
                  bld / "_mirror_portgate_cons.elf", bld / "_mirror_portgate_port.elf"):
            q.unlink(missing_ok=True)


#: `#366` 的语料：刻 N 个块（**一个 `free` 都不写**）→ 用大块把累计请求推过触发阈值、逼出
#: 两次收集 → 再分配 N 个**同尺寸**的块，数有多少落回原来那片区域。
#:
#: 两处刻意的写法（都与 `_SWEEP_PRECISION_SRC` 同一条道理）：
#:   * 尺寸走 `const` **名字**（`alloc(SZ)`）而不是字面量、且每次分配都 `esc = q` 逃逸一次
#:     —— 否则 L0 会把 `alloc(<字面量>)` 提到栈上、L2 会把循环体里那份回卷，测到的就
#:     不是清扫了；
#:   * 逼出**两次**收集：`#366` 丢块发生在**第二次**（第一次时链表是空的，丢了也看不出来）。
#: 触发用的请求是 `BIG`（208 字节），**装不进**刻出来的 80 字节块 —— 于是那段空闲区
#: 在两次收集之间不会被顺手动到，"它还在不在"这个问题才是干净的。
_FREE_LIST_SRC = (
    "module freelist\n%s\nchoose runtime\n\n"
    "const N: u64 = 200;\n"
    "const SZ: u32 = 64;\n"
    "const STRIDE: u64 = 80;\n"
    "const BIG: u32 = 200;\n\n"
    "fn carve_k(k: u64) -> u64 {\n"
    "    let first: u64 = 0;\n"
    "    let last: ptr = alloc(SZ);\n"
    "    store8(last, 0, 42);\n"
    "    let i: u64 = 0;\n"
    "    while i < k {\n"
    "        let p: ptr = alloc(SZ);\n"
    "        store8(p, 0, 42);\n"
    "        if i == 0 {\n"
    "            first = p as u64;\n"
    "        }\n"
    "        last = p;\n"
    "        i = i + 1;\n"
    "    }\n"
    "    return first;\n"
    "}\n\n"
    "fn churn(m: u64) -> u64 {\n"
    "    let esc: ptr = alloc(BIG);\n"
    "    store8(esc, 0, 7);\n"
    "    let g: u64 = 0;\n"
    "    while g < m {\n"
    "        let t: ptr = alloc(BIG);\n"
    "        store8(t, 0, 7);\n"
    "        esc = t;\n"
    "        g = g + 1;\n"
    "    }\n"
    "    return esc as u64;\n"
    "}\n\n"
    "fn _start() {\n"
    "    let first: u64 = carve_k(N);\n"
    "    let _k1: u64 = churn(200);\n"
    "    let _k2: u64 = churn(200);\n"
    "    let hits: u64 = 0;\n"
    "    let esc: ptr = alloc(SZ);\n"
    "    store8(esc, 0, 7);\n"
    "    let j: u64 = 0;\n"
    "    while j < N {\n"
    "        let p: ptr = alloc(SZ);\n"
    "        let a: u64 = p as u64;\n"
    "        if a >= first && a < first + N * STRIDE {\n"
    "            hits = hits + 1;\n"
    "        }\n"
    "        store8(p, 0, 7);\n"
    "        esc = p;\n"
    "        j = j + 1;\n"
    "    }\n"
    "    if hits >= N - 4 {\n        syscall4(60, 7, 0, 0);\n    }\n"
    "    syscall4(60, 3, 0, 0);\n}\n")


@test
def test_a_collection_keeps_the_free_list():
    """一次收集**不许**把当前空闲块丢掉（`#366`）—— 两档各一只，退出码 7 = 拿回了那片区域。

    **Why**：`__loment_collect` / `__loment_minor` 原先在清扫前 `store i32 0, ptr
    @__loment_freehead`，理由是「本来就在链上的块会被再 free 一次（双重插入，链就毁了）」。
    那条理由站在 `#164` **之前** —— 当时 `free` 不验所有权，谁调都往里挂。`#164` 之后
    `__loment_free` 只认**借出中**的块（`next == -1`），已在链上的块**惰性返回**：于是
    重置不再防住什么，却把**当前所有空闲块**从分配器手里**永久**丢掉 —— 清扫撞上它们时
    那道守卫拒绝重挂，而清扫**不会**把它们放回去。字节还在 arena 里、还在前沿之下，
    `alloc` 再也摸不到，直到 `__loment_abort`。

    **How to apply**：`_FREE_LIST_SRC` 两只同源，只差 `choose`；两边都要 `rc == 7`。
    实测：**未修**的树上一档拿回 0/200、另一档也是 0/200（语料里的 `hits >= N - 4` 直接
    不成立）；修完 199/200。**这条判据的证伪方向是"少拿回"**，所以阈值卡在 `N - 4`
    而不是"恰好 N"（那个 1 的差是前沿回卷那一下，与丢块无关）。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        got = {}
        for tier in ("gc_auto", "gc_auto_alpha"):
            src = td / f"{tier}.lomt"
            src.write_text(_FREE_LIST_SRC % f"choose {tier}", encoding="utf-8", newline="\n")
            ll = _ref_ir(src, td)
            blob, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
            nat = td / f"{tier}.native"
            nat.write_bytes(blob)
            got[tier] = _run_bin(nat, f"freelist_{tier}", td, timeout=60)[0]
    bad = [f"{k}={v}" for k, v in got.items() if v != 7]
    assert not bad, (
        f"一次收集把空闲块丢掉了（{', '.join(bad)}；期望都是 7）。成因：清扫前清空了 "
        "`@__loment_freehead`，而清扫**没法**把已在链上的块重新挂回去 —— `__loment_free` "
        "只认借出中的块（`#164` 的守卫），会在那道守卫上惰性返回")
    print(f"      gc_auto={got['gc_auto']} gc_auto_alpha={got['gc_auto_alpha']}"
          " —— 两档收集之后都还拿得回那片空闲区")


def _time_bin(elf: Path, name: str, td: Path, runs: int = 5, timeout: int = 120) -> int:
    """**一次 shell 里跑 `runs` 遍、取最小**，回微秒。

    **为什么不是每遍起一次**（`docs/210` §7 实录过、`docs/226` 也记着）：一次 `wsl` 启动就够
    把被测的那点时间淹掉 —— 第一版每遍起一次，量出来 303/284 ms，而程序本身只有 15 ms；
    同一支二进制两次量到 275/481 ms 也是这么来的。最小值的意义是"这一遍没有被打断"。
    """
    binn = f"{_T}lomelf_{name}.bin"
    script = (f"rm -f {binn} && cp {_wsl_path(elf)} {binn} && chmod +x {binn} && "
              f"best=999999999999; for i in $(seq {runs}); do "
              f"s=$(date +%s%N); {binn} >/dev/null 2>&1; e=$(date +%s%N); "
              f"d=$(( (e - s) / 1000 )); "
              f"if [ $d -lt $best ]; then best=$d; fi; done; echo -n $best")
    r = _sh(script, timeout, text=True)
    try:
        return int(r.stdout.strip())
    except ValueError:
        return -1


@test
def test_the_generational_barrier_has_a_measured_cost():
    """**分代写屏障的墙钟代价**（`FujoJTOP/loment#365`，`docs/210` §2.7/§7）—— 有上界的测量。

    **Why**：`docs/210` §2.7 说写屏障是分代那一档的价钱（**每个 `store8` 站点一次调用**），
    §7 一直写着"墙钟没量"：唯一一次尝试被机器噪声淹掉（同一支 `gc_auto` 二进制在同一时段量到
    275 ms 与 481 ms —— 1.75 倍，而要看的东西比它小）。确定性的那一半已经有了：写重的负载上
    alpha 档的 **IR 是 auto 档的 1.37 倍**，而这个比值由站点数钉住、不会漂。缺的是墙钟。

    **How to apply**：同一份**写重、几乎不分配**的工作量（每圈 8 个 `store8` 打在同一块上，
    循环里一次 `alloc` 都没有 ⇒ 两个档的差别**只有**屏障那一次调用，没有收集器掺进来），
    编两遍 —— `choose gc_auto`（**不发**屏障）与 `choose gc_auto_alpha`（每站发一次）——
    各自**一次 shell 里跑 5 遍取最小**（见 `_time_bin`：一次 `wsl` 启动就能淹掉被测时间）。
    三个断言，而**确定性的那个才是这条判据的意图**：

      * 两只**都跑完**（rc = 7）—— 否则"更快"可能只是崩得早；
      * `gc_auto` 的 IR 里**一条屏障都没有**（那一档不发）；
      * `gc_auto_alpha` 的 IR 里屏障函数定义 **1** 次、**调用次数 == 源里 `store8` 站点数**
        （每站一次）。这三条与机器快慢无关，抓的正是"形状变了"：每字一次会让调用数变成
        8 倍，跟着堆大小走则会随负载漂。

    **墙钟只报不判**（`FujoJTOP/loment#442`）：同一个比值在判据作者那台是 3.2×、本机 4.13×、
    CI runner 5.4×（两次相差 0.5%，不是抖动），而界原先定在 5.0 —— **分开的是机器，不是形状**：
    它在 CI 上恒红、在别的机器上恒绿，与那棵树对不对无关。要让它重新变成门禁，得让它跟
    **同一次运行里、紧接着的对照**比，而不是跟一个绝对比值比。比值仍打印出来，供 `docs/210` §7 记数。
    """
    if not _wsl():
        print("      SKIP: 无 clang/WSL")
        return
    body = ("module barriercost\n%s\nchoose runtime\n\n"
            "fn mk(n: u32) -> ptr {\n"          # 指针**逃逸**：不这么写它会落到 L0/L1，
            "    return alloc(n);\n}\n\n"        # 那块内存根本不上堆，屏障也就不会发
            "fn _start() {\n"
            "    let p: ptr = mk(4096);\n"
            "    let i: u32 = 0;\n"
            "    while i < 1000000 {\n"
            "        store8(p, 0, 1);\n"
            "        store8(p, 1, 2);\n"
            "        store8(p, 2, 3);\n"
            "        store8(p, 3, 4);\n"
            "        store8(p, 4, 5);\n"
            "        store8(p, 5, 6);\n"
            "        store8(p, 6, 7);\n"
            "        store8(p, 7, 8);\n"
            "        i = i + 1;\n"
            "    }\n"
            "    syscall4(60, 7, 0, 0);\n}\n")
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        got = {}
        irs: dict[str, str] = {}
        for tag, tier in (("auto", "choose gc_auto"), ("alpha", "choose gc_auto_alpha")):
            src = td / f"{tag}.lomt"
            src.write_text(body % tier, encoding="utf-8", newline="\n")
            ll = _ref_ir(src, td)
            irs[tag] = ll.read_text(encoding="utf-8")
            blob, _info = lomelf.compile_ll(irs[tag])
            nat = td / f"{tag}.native"
            nat.write_bytes(blob)
            rc, _out = _run_bin(nat, f"barrier_rc_{tag}", td, timeout=60)
            assert rc == 7, f"`{tier}` 那一只没跑完：rc={rc}（比时间之前先确认它真的跑完了）"
            got[tag] = _time_bin(nat, f"barrier_{tag}", td, runs=5)

    # **形状**：数 IR 就够了，与机器快慢无关（`#442` —— 原先唯一的断言是个绝对墙钟比值，
    # 而它在本机 4.13×、CI runner 5.4×、作者那台 3.2×，界 5.0 落在三者的散布里）。
    sites = body.count("store8(")
    assert "__loment_wb" not in irs["auto"], (
        "`choose gc_auto` 的 IR 里出现了写屏障 —— 那一档**不发**屏障，这是形状变了")
    n_def = irs["alpha"].count("define internal void @__loment_wb")
    assert n_def == 1, f"`choose gc_auto_alpha` 里屏障函数定义了 {n_def} 次（应为 1 次）"
    n_call = irs["alpha"].count("call void @__loment_wb")
    assert n_call == sites, (
        f"屏障调用 {n_call} 处，而源里 `store8` 站点 {sites} 个 —— 屏障应当**每站一次**"
        "（每字一次会让它变成 8 倍，跟着堆大小走则会随负载漂）")

    a, b = got["auto"], got["alpha"]
    assert a > 0 and b > 0, f"计时没拿到数：auto={a} alpha={b}（微秒）"
    ratio = b / a
    print(f"      写屏障：auto {a / 1000:.1f} ms / alpha {b / 1000:.1f} ms = {ratio:.2f}×"
          f"（auto 的 IR {len(irs['auto'].splitlines())} 行、无屏障；"
          f"alpha {len(irs['alpha'].splitlines())} 行、{n_call} 处调用 / {sites} 个站点）"
          "（各一次 shell 里 5 遍取最小；比值只报不判，见 docstring）")


@test
def test_the_runtime_guard_does_not_need_a_windows_binary():
    """**这一族的闸门是"能不能跑 Linux ELF"，不是"有没有 `wsl` 这个二进制"**（`FujoJTOP/loment#371`）。

    **Why**：`_wsl()` 原先只是 `shutil.which("wsl")`。必需检查跑在 ubuntu runner 上，而那儿
    **没有**这个二进制（它不是 apt 包，镜像里也没有垫片）—— 于是本文件里**每一条要跑产物的
    判据**都在 `SKIP: 无 clang/WSL` 那条早退路上返回，而早退在运行器里是一次**正常返回**
    ⇒ 记成 PASS ⇒ 门禁报 `31/31 通过`。也就是说：**改收集器、改分配器、改两个链接器的产物形状，
    都能在一条运行期判据都没跑过的情况下过掉必需检查**。跳过的那一族不是抽样，它就是这一族。

    （`#374` 让每一行带上 `N SKIP`、`#382` 让 Linux 上原生跑 —— 这一条钉的是**别再把闸门写回
    "某个二进制在不在"**：机制改回去了，上面那两件事的账就又会静默。）

    **How to apply**：把 `wsl` 从 `shutil.which` 里藏掉（正是 issue 里那份复现），再看 `_wsl()`：
      * Linux 上**必须仍然为真** —— 产物本来就是 Linux ELF，该原生跑；
      * 其它平台上**必须为假** —— 藏掉之后本机确实跑不了，那是实话。
    两个方向都钉住：只钉 Linux 那一半的话，一个恒真的 `_wsl()` 也能过。
    这一条**自己不 SKIP** —— 它测的是"闸门怎么判"，两个平台上都判得了。
    """
    real = shutil.which
    try:
        shutil.which = lambda n: None if n == "wsl" else real(n)
        got = _wsl()
    finally:
        shutil.which = real
    if sys.platform.startswith("linux"):
        assert got is True, (
            "Linux 上把 `wsl` 藏起来之后 `_wsl()` 应当仍为真 —— 否则 runner 上这一族全被"
            "跳过、而门禁照样报满（`FujoJTOP/loment#371`）")
    else:
        assert got is False, (
            f"非 Linux 上把 `wsl` 藏起来之后 `_wsl()` 应当是假，得到 {got!r} —— 一个恒真的"
            "闸门会把'跑不了'变成'假装跑过了'，而那正是 `FujoJTOP/loment#371` 的形状")


# ---------------------------------------------------------------- 产物格式 (#604–#612)

#: 节头 / 程序头解析的小工具。判据要钉的是**产物里的确切字段**，不是"能跑" ——
#: 所以这里不借 `readelf`：`readelf` 的输出格式会漂，而字段偏移不会。


def _elf_phdrs(blob: bytes) -> list[dict]:
    e_phoff, = struct.unpack_from("<Q", blob, 32)
    e_phentsize, e_phnum = struct.unpack_from("<HH", blob, 54)
    out = []
    for k in range(e_phnum):
        o = e_phoff + k * e_phentsize
        typ, flags, off, vaddr, paddr, filesz, memsz, align = \
            struct.unpack_from("<IIQQQQQQ", blob, o)
        out.append({"type": typ, "flags": flags, "off": off, "vaddr": vaddr,
                    "filesz": filesz, "memsz": memsz, "align": align})
    return out


def _elf_sections(blob: bytes) -> list[dict]:
    """读节头表。`e_shnum == 0` 时返回空表 —— **旧产物就是这个形状**（`#606`）。"""
    e_shoff, = struct.unpack_from("<Q", blob, 40)
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", blob, 58)
    if e_shnum == 0:
        return []
    secs = []
    for k in range(e_shnum):
        o = e_shoff + k * e_shentsize
        nameoff, typ, flags, addr, off, size, link, info, align, entsize = \
            struct.unpack_from("<IIQQQQIIQQ", blob, o)
        secs.append({"nameoff": nameoff, "type": typ, "flags": flags, "addr": addr,
                     "off": off, "size": size, "link": link, "info": info,
                     "align": align, "entsize": entsize, "name": ""})
    base = secs[e_shstrndx]["off"]
    for s in secs:
        end = blob.index(b"\x00", base + s["nameoff"])
        s["name"] = blob[base + s["nameoff"]:end].decode("utf-8", "replace")
    return secs


def _elf_dynamic(blob: bytes) -> list[tuple[int, int]]:
    dyn = next(p for p in _elf_phdrs(blob) if p["type"] == 2)
    out = []
    o = dyn["off"]
    while o + 16 <= dyn["off"] + dyn["filesz"]:
        tag, val = struct.unpack_from("<QQ", blob, o)
        o += 16
        if tag == 0:
            break
        out.append((tag, val))
    return out


def _dt_needed(blob: bytes) -> list[str]:
    byname = {s["name"]: s for s in _elf_sections(blob)}
    dynstr = byname[".dynstr"]
    out = []
    for tag, val in _elf_dynamic(blob):
        if tag == 1:
            e = blob.index(b"\x00", dynstr["off"] + val)
            out.append(blob[dynstr["off"] + val:e].decode())
    return out


def _build_src(td: Path, name: str, text: str, objs: tuple[Path, ...] = (),
               interp: str | None = None) -> tuple[bytes, dict]:
    """Loment 源 -> IR -> 产物。判据用，所以 `allow_ports` 一直开着（开发通道）。"""
    src = td / f"{name}.lomt"
    src.write_text(text, encoding="utf-8", newline="\n")
    mod = lomentc.load(src)
    errs = lomentc.check(mod)
    assert not errs, errs
    ir = lomentc.emit_llvm(mod, ROOT)
    kw = {"allow_ports": True}
    if interp is not None:                 # 老实现没有这个参数；默认路径不要碰到它
        kw["interp"] = interp
    return lomelf.compile_ll(ir, [lomelf.load_foreign(p) for p in objs], **kw)


@test
def test_products_carry_a_section_table_that_names_code_and_data():
    """**产物有节头表**（`#606`）：`objdump -d` / `readelf -r` / `strip` 靠它干活。

    原先 `e_shoff = e_shnum = e_shstrndx = 0`：执行合法，但 `objdump -d` 只打一行文件格式，
    `readelf -r` 说"没有静态重定位"，`strip` 连文件都不肯碰。用户链了一个库、程序崩了，
    第一步想反汇编自己的程序 —— 那时手上什么都没有。

    判据直接读字段：静态产物要有 `.text` / `.data` / `.bss` / `.shstrtab`，且 `.text` 的
    `sh_addr/sh_offset/sh_size` 与 `PT_LOAD` 里的那一段一致；动态产物还要有 `.dynstr` /
    `.dynsym` / `.rela.plt`，且 `.rela.plt` 的 `sh_link` 指回 `.dynsym`。
    """
    with tempfile.TemporaryDirectory() as t:
        td = Path(t)
        ll = _ref_ir(ROOT / "loment/examples/user_hello.lomt", td)
        static, _ = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
        secs = _elf_sections(static)
        names = [s["name"] for s in secs]
        assert names[:1] == [""], f"0 号节不是空节: {names[:1]}"
        for want in (".text", ".data", ".bss", ".shstrtab"):
            assert want in names, f"静态产物缺节 {want}: {names}"
        byname = {s["name"]: s for s in secs}
        assert byname[".text"]["addr"] == 0x400000, byname[".text"]
        assert byname[".text"]["off"] == 0x1000, byname[".text"]
        assert byname[".text"]["flags"] & 0x4, "`.text` 没有 SHF_EXECINSTR"
        assert byname[".data"]["addr"] == 0xC00000, byname[".data"]

        # 动态产物：binutils 的重定位视图（`readelf -r`）要有 `.rela.plt`。
        so = ffitest._system_so(td / "libz.so.1", ffitest.LIBZ_SO_CANDIDATES)
        if so is None:
            print("      SKIP 动态那一半: 这台上没有 libz.so")
            return
        dyn, _ = _build_src(td, "sec", ffitest.ZLIB_STATIC_SRC, (so,))
        secs = _elf_sections(dyn)
        names = [s["name"] for s in secs]
        for want in (".text", ".data", ".bss", ".dynstr", ".dynsym", ".rela.plt", ".shstrtab"):
            assert want in names, f"动态产物缺节 {want}: {names}"
        byname = {s["name"]: s for s in secs}
        idx = {s["name"]: k for k, s in enumerate(secs)}
        assert byname[".rela.plt"]["link"] == idx[".dynsym"], (
            f".rela.plt 的 sh_link={byname['.rela.plt']['link']}，应当指向 .dynsym"
            f"（{idx['.dynsym']}）")
        assert byname[".rela.plt"]["info"] == idx[".got.plt"], (
            ".rela.plt 的 sh_info 应当指向 .got.plt")
    print("      静态/动态产物都有节头表：.text/.data/.bss/.shstrtab（动态再加动态表），"
          "偏移与尺寸对得上")


@test
def test_the_dynamic_product_hardens_the_header_page_and_relro():
    """**文件头页不可执行、GOT 加载后只读**（`#608`）。

    原先第一个 `PT_LOAD` 是 R|X 且从偏移 0 起 —— ELF 头与程序头表就落在可执行页里；
    也没有 `PT_GNU_RELRO`，`.got.plt` 一直可写。GOT 覆写是漏洞链的标准第一原语，而
    `DF_BIND_NOW` 已经发了，把 GOT 封成只读在构造上就是安全的。

    判据：第一个 LOAD 从偏移 0 起且**没有 X 位**；代码另有一条 R|X LOAD；存在
    `PT_GNU_RELRO`，范围覆盖 `DT_PLTGOT` 指向的 GOT；`DT_FLAGS` 里 BIND_NOW 仍然在。
    """
    with tempfile.TemporaryDirectory() as t:
        td = Path(t)
        so = ffitest._system_so(td / "libz.so.1", ffitest.LIBZ_SO_CANDIDATES)
        if so is None:
            print("      SKIP: 这台上没有 libz.so（要 zlib1g）")
            return
        blob, _info = _build_src(td, "relro", ffitest.ZLIB_STATIC_SRC, (so,))
        phs = _elf_phdrs(blob)
        loads = [p for p in phs if p["type"] == 1]
        assert loads and loads[0]["off"] == 0, "第一个 PT_LOAD 不从文件偏移 0 起"
        assert not (loads[0]["flags"] & 0x1), (
            f"文件头那一页仍然可执行（flags={loads[0]['flags']}）—— ELF 头不该在 R|X 段里")
        assert any(p["flags"] & 0x1 and p["vaddr"] == 0x400000 for p in loads), (
            "代码段不见了：找不到 vaddr=0x400000 的可执行 PT_LOAD")
        relro = [p for p in phs if p["type"] == 0x6474E552]
        assert relro, "没有 PT_GNU_RELRO —— GOT/.dynamic 加载后仍然可写"
        r = relro[0]
        entries = dict(_elf_dynamic(blob))
        got = entries[3]                                   # DT_PLTGOT
        assert r["vaddr"] <= got < r["vaddr"] + r["memsz"], (
            f"RELRO [{r['vaddr']:#x}, {r['vaddr'] + r['memsz']:#x}) 没罩住 GOT {got:#x}")
        assert entries.get(30, 0) & 8, "DT_FLAGS 里的 DF_BIND_NOW 不见了"
    print("      第一个 LOAD 只读（文件头页不再可执行）；PT_GNU_RELRO 罩住 GOT，BIND_NOW 仍在")


@test
def test_dynamic_products_carry_dt_debug():
    """**`.dynamic` 里有 `DT_DEBUG`**（`#607`）。

    loader 把 `r_debug` 写进这个槽，调试器靠它走已加载对象链。非 PIE 产物没有别的通道，
    缺了它 `gdb` 的 `info sharedlibrary` 就是空的 —— 链了库却看不见库。
    """
    with tempfile.TemporaryDirectory() as t:
        td = Path(t)
        so = ffitest._system_so(td / "libz.so.1", ffitest.LIBZ_SO_CANDIDATES)
        if so is None:
            print("      SKIP: 这台上没有 libz.so（要 zlib1g）")
            return
        blob, _info = _build_src(td, "dbg", ffitest.ZLIB_STATIC_SRC, (so,))
        tags = dict(_elf_dynamic(blob))
        assert 21 in tags, f"没有 DT_DEBUG：动态标签 {sorted(tags)}"
        assert tags[21] == 0, f"链接期 DT_DEBUG 应当是 0（loader 运行期填），得到 {tags[21]}"
    print("      `.dynamic` 带 DT_DEBUG（链接期值为 0），调试器有 r_debug 通道")


@test
def test_a_v2_product_flushes_stdio_through_libc_exit():
    """**链了 libc，出口就走 `exit(3)`**（`#605`）。

    `syscall(60)` 不刷 stdio、不跑 `atexit`：用户 `printf` 的输出安安静静地丢了，
    进程还退出 0 —— 这是链上 libc 之后第一个会撞上的坑。判据让程序打印 `42` 后**返回**，
    由入口桩收尾；stdout 必须一个字节不差地出来。

    密封产物不受影响：没有 libc 时入口桩仍然是裸 `syscall(60)`（现有那一整族静态产物
    判据就是它的回归网）。
    """
    if not _wsl():
        print("      SKIP: 需要 WSL（或 Linux）跑 ELF")
        return
    with tempfile.TemporaryDirectory() as t:
        td = Path(t)
        libc = ffitest._system_so(td / "libc.so.6", ffitest._LIB6_CANDIDATES)
        if libc is None:
            print("      SKIP: 这台上没有 libc.so.6")
            return
        src = ('module p\n\n'
               'extern fn printf(fmt: ptr, v: i32) -> i32;\n\n'
               'fn _start() {\n'
               '    printf(str_ptr("42\\n"), 42 as i32);\n'
               '}\n')
        blob, info = _build_src(td, "pf", src, (libc,))
        assert "exit" in info["imports"], (
            f"入口桩没有导入 libc 的 exit：imports={info['imports']}")
        exe = td / "pf.elf"
        exe.write_bytes(blob)
        rc, out = _run_bin(exe, "printf_exit", td)
        assert rc == 0, f"退出码 {rc}"
        assert out == b"42\n", (
            f"stdout 是 {out!r} —— libc 的 stdio 没被 flush，入口桩还在走 syscall(60)")
    print("      printf 的输出经 libc 的 exit(3) flush 到 stdout（'42\\n'，rc=0）")


@test
def test_the_program_interpreter_can_be_overridden():
    """**`PT_INTERP` 可以指定**（`#604`）：musl / Nix / 非标准布局不再被写死的 glibc 路径挡住。

    原先那条路径是两边实现里的字面量：在 Alpine 上链接照样成功，`execve` 却
    `No such file or directory`，一句话都没有。判据用 `LOMENT_INTERP` 指一个自定义
    loader，产物里的 `PT_INTERP` 必须逐字节是它；`compile_ll(interp=...)` 那条显式通道
    也核一遍。
    """
    with tempfile.TemporaryDirectory() as t:
        td = Path(t)
        so = ffitest._system_so(td / "libz.so.1", ffitest.LIBZ_SO_CANDIDATES)
        if so is None:
            print("      SKIP: 这台上没有 libz.so（要 zlib1g）")
            return
        custom = "/opt/musl/lib/ld-musl-x86_64.so.1"

        def interp_of(blob: bytes) -> str:
            p = next(p for p in _elf_phdrs(blob) if p["type"] == 3)
            return blob[p["off"]:p["off"] + p["filesz"]].rstrip(b"\x00").decode()

        old = os.environ.get("LOMENT_INTERP")
        os.environ["LOMENT_INTERP"] = custom
        try:
            blob, _ = _build_src(td, "env", ffitest.ZLIB_STATIC_SRC, (so,))
        finally:
            if old is None:
                os.environ.pop("LOMENT_INTERP", None)
            else:
                os.environ["LOMENT_INTERP"] = old
        assert interp_of(blob) == custom, (
            f"LOMENT_INTERP 被忽略了，PT_INTERP 仍是 {interp_of(blob)!r}")

        src = td / "kw.lomt"
        src.write_text(ffitest.ZLIB_STATIC_SRC, encoding="utf-8", newline="\n")
        mod = lomentc.load(src)
        ir = lomentc.emit_llvm(mod, ROOT)
        blob, _ = lomelf.compile_ll(ir, [lomelf.load_foreign(so)], allow_ports=True,
                                    interp="/custom/ld.so")
        assert interp_of(blob) == "/custom/ld.so", interp_of(blob)
    print(f"      PT_INTERP 可覆盖：环境变量与 `compile_ll(interp=...)` 都写进产物")


@test
def test_section_alignment_from_the_object_is_honoured():
    """**对象要求的 32/64 字节对齐真的被摆对**（`#612`）。

    `gcc -mavx2` 把常数放进 `.rodata.cst32`（`sh_addralign = 32`），用
    `vmovdqa ymm, [rip + .LC0]` 读 —— 地址只要 `% 32 == 16`，第一次取数就 #GP。
    原先布局把每节硬按 16 摆，第二个数据节正好落在那半边。

    判据让 C 函数把那个 32 对齐常量的地址低位返回，程序以它为退出码：必须是 0。
    """
    clang = _clang()
    if not clang or not _wsl():
        print("      SKIP: 需要 clang + WSL")
        return
    # `volatile` 指针是在**量链接器**：编译器知道 `v32` 声明为 32 对齐，直接写
    # `v32 & 31` 会被常量折成 0 —— 那条判据就什么都没测。地址必须从 `.data` 里
    # **读**出来（重定位由链接器填），再掩低位。
    csrc = ('const char pad8[8] __attribute__((section(".rodata.a8"), aligned(8), used))'
            ' = "abcdefg";\n'
            'const char v32[32] __attribute__((section(".rodata.cst32"), aligned(32), used))'
            ' = "0123456789abcdefghijklmnopqrstu";\n'
            'const char *volatile vp = v32;\n'
            'int align_of32(void) { return (int)((unsigned long)vp & 31); }\n')
    lsrc = ('module a\n\n'
            'extern fn align_of32() -> i32;\n\n'
            'fn _start() {\n'
            '    syscall4(60, align_of32() as u64, 0, 0);\n'
            '}\n')
    with tempfile.TemporaryDirectory() as t:
        td = Path(t)
        (td / "a.c").write_text(csrc, encoding="utf-8", newline="\n")
        assert ffitest.compile_c(clang, td / "a.c", td / "a.o") == 0, "C 编译失败"
        blob, _ = _build_src(td, "align", lsrc, (td / "a.o",))
        exe = td / "align.elf"
        exe.write_bytes(blob)
        rc, _out = _run_bin(exe, "align32", td)
        assert rc == 0, f"32 字节常量的地址低 5 位是 {rc}（应当 0）—— 节对齐被丢掉了"
    print("      `.rodata.cst32` 落在 32 字节边界（运行时地址 & 31 == 0）")


@test
def test_constructors_run_before_start():
    """**构造函数在 `_start` 之前真的被调用**（`#611`）。

    两种写法都要认：gcc/clang 默认的 `.init_array`（`SHT_INIT_ARRAY`，原先被当成
    "非代码节"硬拒），以及老工具链的 `.ctors`（原先**静默摆进去却永远不调用** ——
    库的静态状态没初始化，程序拿到 0，一句诊断都没有）。

    判据：构造函数把全局写成 99，`_start` 把 `get()` 当退出码返回。两种写法都必须是 99。
    """
    clang = _clang()
    if not clang or not _wsl():
        print("      SKIP: 需要 clang + WSL")
        return
    # 值那一半：构造函数把全局写成 99，`_start` 显式 `syscall(60, g)` 把值交出来。
    csrc = ('static int g;\n'
            '__attribute__((constructor)) static void init(void) { g = 99; }\n'
            'int get(void) { return g; }\n')
    lsrc = ('module c\n\n'
            'extern fn get() -> i32;\n\n'
            'fn _start() {\n'
            '    syscall4(60, get() as u64, 0, 0);\n'
            '}\n')
    # 顺序那一半：构造写 "C"、析构写 "F"，`_start` 正常返回 —— 入口桩必须按
    # **C 然后 F** 的顺序跑完再退出。写用裸 `syscall(1)`，不依赖 libc。
    life_c = ('static long wr(const char *p, long n) {\n'
              '    long r;\n'
              '    __asm__ volatile("syscall" : "=a"(r)\n'
              '                     : "a"(1L), "D"(1L), "S"(p), "d"(n)\n'
              '                     : "rcx", "r11", "memory");\n'
              '    return r;\n'
              '}\n'
              '__attribute__((constructor)) static void init(void) { wr("C", 1); }\n'
              '__attribute__((destructor)) static void fini(void) { wr("F", 1); }\n'
              'int get(void) { return 0; }\n')
    life_l = ('module cl\n\n'
              'extern fn get() -> i32;\n\n'
              'fn _start() {\n'
              '    let _v: i32 = get();\n'
              '}\n')
    with tempfile.TemporaryDirectory() as t:
        td = Path(t)
        # `-O0`：`-O1` 会把"构造函数把 g 写成 99、get 读 g"折成 `get` 直接返回 99，
        # 那样这个对象里**根本没有构造函数**，判据（和缺陷）一起消失。
        for tag, extra in (("init_array", ("-O0",)),
                           ("ctors", ("-O0", "-fno-use-init-array"))):
            (td / f"{tag}.c").write_text(csrc, encoding="utf-8", newline="\n")
            obj = td / f"{tag}.o"
            assert ffitest.compile_c(clang, td / f"{tag}.c", obj, extra) == 0, \
                f"[{tag}] C 编译失败"
            blob, _ = _build_src(td, tag, lsrc, (obj,))
            exe = td / f"{tag}.elf"
            exe.write_bytes(blob)
            rc, _out = _run_bin(exe, f"ctor_{tag}", td)
            assert rc == 99, (
                f"[{tag}] 构造函数没跑：get() 返回 {rc}（期望 99）")

            (td / f"{tag}_life.c").write_text(life_c, encoding="utf-8", newline="\n")
            obj2 = td / f"{tag}_life.o"
            assert ffitest.compile_c(clang, td / f"{tag}_life.c", obj2, extra) == 0, \
                f"[{tag}] 生命周期 C 编译失败"
            blob, _ = _build_src(td, f"{tag}_life", life_l, (obj2,))
            exe2 = td / f"{tag}_life.elf"
            exe2.write_bytes(blob)
            rc, out = _run_bin(exe2, f"life_{tag}", td)
            assert (rc, out) == (0, b"CF"), (
                f"[{tag}] 构造/析构没按 C→F 跑：rc={rc} stdout={out!r}")
    print("      .init_array/.ctors 在 _start 之前跑（rc=99）；.fini_array/.dtors 之后逆序跑（输出 CF）")


@test
def test_tls_relocations_against_the_linkers_tls_block():
    """**TLS 变量能用**（`#610`）：`R_X86_64_TPOFF32` 落在链接器自己的 TLS 块上。

    原先这一类以裸数字拒绝（"不认识的重定位类型 23"），而链接器**已经**为
    `-fstack-protector` 装了一块 TLS 并把 `fs` 指过去 —— 只差把 `.tdata/.tbss` 按真实
    TLS 布局摆进去、把 `TPOFF` 算成"相对线程指针"。判据跑一个 `__thread int t = 5` 的
    C 对象，退出码必须是 5。

    另外核一条**否定**：仍不支持的类型（全局动态模型发的 `TLSGD`）必须**报出名字**，
    不是一个用户没法行动的数字。
    """
    clang = _clang()
    if not clang or not _wsl():
        print("      SKIP: 需要 clang + WSL")
        return
    csrc = '__thread int t = 5;\nint get_t(void) { return t; }\n'
    lsrc = ('module tl\n\n'
            'extern fn get_t() -> i32;\n\n'
            'fn _start() {\n'
            '    syscall4(60, get_t() as u64, 0, 0);\n'
            '}\n')
    with tempfile.TemporaryDirectory() as t:
        td = Path(t)
        (td / "t.c").write_text(csrc, encoding="utf-8", newline="\n")
        assert ffitest.compile_c(clang, td / "t.c", td / "t.o") == 0, "C 编译失败"
        blob, _ = _build_src(td, "tls", lsrc, (td / "t.o",))
        exe = td / "tls.elf"
        exe.write_bytes(blob)
        rc, _out = _run_bin(exe, "tls", td)
        assert rc == 5, f"TLS 变量读出来是 {rc}（期望 5）"

        # 否定：-fPIC 的默认 TLS 模型是 global-dynamic（TLSGD），还没做 —— 但要说名字。
        assert ffitest.compile_c(clang, td / "t.c", td / "tp.o",
                                 ("-fPIC", "-O2")) == 0, "C 编译失败"
        try:
            _build_src(td, "tlsgd", lsrc, (td / "tp.o",))
        except lomelf.Unsupported as e:
            assert "R_X86_64_TLSGD" in str(e), f"拒绝理由没点名类型：{e}"
        else:
            raise AssertionError("global-dynamic TLS 居然链过去了 —— 这一档还没实现")
    print("      __thread 变量读回 5（TPOFF32 落在自有 TLS 块）；未支持的 TLSGD 报出名字")


@test
def test_pic_objects_link_through_a_static_got():
    """**`-fPIC` 对象能链**（`#609`）：`GOTPCREL` / `*_GOTPCRELX` 由数据段里的静态 GOT 顶上。

    `-fPIC` 是构建共享库的常规方式（CMake 的 `POSITION_INDEPENDENT_CODE`、Debian 的
    hardening flags 都默认开），而原先整类被拒 —— 用户拿到的是 "不认识的重定位类型 42"。
    判据跑一个 `-fPIC -O2` 的对象，`f()` 必须读回全局的 7。
    """
    clang = _clang()
    if not clang or not _wsl():
        print("      SKIP: 需要 clang + WSL")
        return
    csrc = 'int g = 7;\nint f(void) { return g; }\n'
    lsrc = ('module pc\n\n'
            'extern fn f() -> i32;\n\n'
            'fn _start() {\n'
            '    syscall4(60, f() as u64, 0, 0);\n'
            '}\n')
    with tempfile.TemporaryDirectory() as t:
        td = Path(t)
        (td / "p.c").write_text(csrc, encoding="utf-8", newline="\n")
        assert ffitest.compile_c(clang, td / "p.c", td / "p.o",
                                 ("-fPIC", "-O2")) == 0, "C 编译失败"
        blob, _ = _build_src(td, "pic", lsrc, (td / "p.o",))
        exe = td / "pic.elf"
        exe.write_bytes(blob)
        rc, _out = _run_bin(exe, "pic", td)
        assert rc == 7, f"PIC 对象读回 {rc}（期望 7）"
    print("      -fPIC 对象经静态 GOT 取到全局（rc=7）")


@test
def test_mirror_matches_reference_on_pic_tls_and_weak_objects():
    """自举侧镜像在**外部对象**上与参考实现逐字节相同（`#609` / `#610` / `#617`）。

    镜像原先只认六种重定位、也没有静态 GOT / TLS 块 / 弱引用：一个 `-fPIC` 的发行版库
    （Debian 的 hardening flags 默认开）在**包内那份链接器**上报"不认识的重定位类型 42"，
    而参考实现早就能链 —— 判据只比"两边一致"时看不见这一整类，因为两边都失败也是一致。
    所以每一类都要求**真的链过去、字节相同、退出码相同**。

    四类：`-fPIC` 对象（GOTPCREL 族）、`__thread` 对象（TPOFF32 + 多对象 TLS 片段）、
    弱未定义（解析不到绑 0，且不进端口门）、弱定义 + 强定义（强的那份赢）。
    最后一类额外按**不开 `--allow-ports`** 跑 —— 端口门判的是"所有对象摆完还剩什么"，
    自闭合的多目标文件组合不该被拒（`#615`）。
    """
    clang = _clang()
    if not (clang and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    mir = _mirror()
    lsrc = ('module mo\n\n'
            'extern fn f() -> i32;\n\n'
            'fn _start() {\n'
            '    syscall4(60, f() as u64, 0, 0);\n'
            '}\n')
    cases = [
        ("pic", {"p.c": ('int g = 7;\nint f(void) { return g; }\n', ("-fPIC", "-O2"))},
         ("p.o",), 7, True),
        ("tls", {"t1.c": ('__thread int t = 5;\nint f(void) { return t; }\n', ()),
                 "t2.c": ('__thread long long u = 9;\nint g(void) { return (int)u; }\n', ())},
         ("t1.o", "t2.o"), 5, True),
        ("weak", {"w.c": ('extern void opt(void) __attribute__((weak));\n'
                          'int f(void) { if (opt) opt(); return 7; }\n', ())},
         ("w.o",), 7, True),
        ("wstrong", {"ws.c": ('int f(void) __attribute__((weak));\n'
                              'int f(void) { return 1; }\n', ()),
                     "st.c": ('int f(void) { return 2; }\n', ())},
         ("ws.o", "st.o"), 2, False),
    ]
    with tempfile.TemporaryDirectory() as t:
        td = Path(t)
        for name, cfiles, order, want_rc, ports in cases:
            for cname, (csrc, extra) in cfiles.items():
                (td / cname).write_text(csrc, encoding="utf-8", newline="\n")
                assert ffitest.compile_c(clang, td / cname, td / (cname[:-2] + ".o"),
                                         extra) == 0, f"[{name}] C 编译失败 ({cname})"
            src = td / f"{name}.lomt"
            src.write_text(lsrc, encoding="utf-8", newline="\n")
            ll = _ref_ir(src, td)
            objs = tuple(td / o for o in order)
            ref_blob, _ = lomelf.compile_ll(
                ll.read_text(encoding="utf-8"),
                [lomelf.load_foreign(o) for o in objs], allow_ports=ports)
            links = tuple(str(_wsl_path(o)) for o in objs)
            out = td / f"{name}_mir.elf"
            rc, err = _mirror_run(mir, str(_wsl_path(ll)), str(_wsl_path(out)),
                                  links, ports=ports)
            assert rc == 0, (
                f"[{name}] 镜像链接失败（参考实现链过去了）: {err[-300:]}")
            got = out.read_bytes()
            assert got == ref_blob, (
                f"[{name}] 镜像产物与参考不逐字节相同（{len(got)} vs {len(ref_blob)} B）")
            rc2, _out = _run_bin(out, f"mir_{name}", td)
            assert rc2 == want_rc, f"[{name}] 镜像产物读出 {rc2}（期望 {want_rc}）"
    print("      -fPIC / __thread / 弱未定义 / 弱+强：镜像与参考逐字节相同且行为一致")


@test
def test_a_gnu_ld_script_names_the_file_it_points_to():
    """**GNU ld 链接脚本要说清它指向哪个文件**（`#637`）。

    发行版里的 `libc.so` / `libz.so` 常常不是 ELF，而是一行 `GROUP ( /usr/lib/.../libc.so.6 )`。
    原先两个实现都把它当"不是 ELF 对象"报 —— 用户手上唯一能行动的信息（真正的文件）没了：
    他要么去翻构建脚本，要么以为这个库不能用。判据要求**两份实现**都把目标路径印出来。
    """
    clang = _clang()
    if not (clang and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    mir = _mirror()
    target = "/usr/lib/x86_64-linux-gnu/libc.so.6"
    lsrc = ('module lds\n\n'
            'fn _start() {\n'
            '    syscall4(60, 0, 0, 0);\n'
            '}\n')
    with tempfile.TemporaryDirectory() as t:
        td = Path(t)
        script = td / "libc.so"
        script.write_text(f"/* GNU ld script */\nGROUP ( {target} AS_NEEDED ( libc_nonshared.a ) )\n",
                          encoding="utf-8", newline="\n")
        src = td / "lds.lomt"
        src.write_text(lsrc, encoding="utf-8", newline="\n")
        ll = _ref_ir(src, td)
        try:
            lomelf.load_foreign(script)
        except lomelf.Unsupported as e:
            assert target in str(e), f"参考实现的拒绝理由没印出目标：{e}"
        else:
            raise AssertionError("参考实现把 GNU ld 脚本当成了共享对象")
        out = td / "lds.elf"
        rc, err = _mirror_run(mir, str(_wsl_path(ll)), str(_wsl_path(out)),
                              (str(_wsl_path(script)),), ports=True)
        assert rc != 0, "镜像把 GNU ld 脚本链过去了"
        assert target in err, f"镜像的拒绝理由没印出目标：{err[-300:]}"
    print("      两份实现都点名脚本指向的真文件")


@test
def test_both_linkers_check_a_no_std_claim_against_the_hosted_layer():
    """**`no_std` 的声明要有牙**（`#941` / #539）：IR 说"只用核那一层"，链接器就核它没带宿主层。

    两个方向：诚实的 `no_std` IR 两份链接器都收；一份**伪造**的（声明 `no_std`
    却带着 `; loment-port: hosted`）两份都点名拒。与 `docs/227` 判据 B 同形。
    """
    clang = _clang()
    if not (clang and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    mir = _mirror()
    body = "define i32 @_start() {\nentry:\n  ret i32 0\n}\n"
    honest = "; loment-mode: no_std\n" + body
    forged = "; loment-mode: no_std\n; loment-port: hosted\n" + body
    lomelf.compile_ll(honest, [])
    try:
        lomelf.compile_ll(forged, [])
    except lomelf.Unsupported as e:
        assert "no_std" in str(e), f"参考实现拒绝时没点名 no_std: {e}"
    else:
        raise AssertionError("参考实现收下了声明 no_std 却带宿主层的 IR")
    with tempfile.TemporaryDirectory() as t:
        td = Path(t)
        for tag, text, want_ok in (("honest", honest, True), ("forged", forged, False)):
            f = td / f"{tag}.ll"
            f.write_text(text, encoding="utf-8", newline="\n")
            rc, err = _mirror_run(mir, str(_wsl_path(f)), str(_wsl_path(td / f"{tag}.elf")))
            if want_ok:
                assert rc == 0, f"[{tag}] 镜像拒了诚实的 no_std IR: {err[-300:]}"
            else:
                assert rc != 0, "镜像收下了声明 no_std 却带宿主层的 IR"
                assert "no_std" in err, f"[{tag}] 镜像拒绝时没点名 no_std: {err[-300:]}"
    print("      no_std：两份链接器都收诚实的、都点名拒伪造的")


@test
def test_both_linkers_check_a_no_gc_claim_against_the_collector():
    """**`no_gc` 的声明要有牙**（`#538`）：IR 说"不带收集器"，链接器就核它真的没带。

    两个方向都判：诚实的 `no_gc` IR 两份链接器都收；一份**伪造**的（声明 `no_gc`
    却定义 `@__loment_collect`）两份都点名拒。这是 `docs/227` 判据 B 的镜像 ——
    编译器是那句话的作者，能拿一份不是自己生成的 IR 去核它的，只有链接器这一侧。
    """
    clang = _clang()
    if not (clang and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    mir = _mirror()
    honest = ("; loment-gc: no_gc\n"
              "define i32 @_start() {\nentry:\n  ret i32 0\n}\n")
    forged = ("; loment-gc: no_gc\n"
              "define void @__loment_collect() {\nentry:\n  ret void\n}\n"
              "define i32 @_start() {\nentry:\n  ret i32 0\n}\n")
    # 参考实现：诚实的那份收，伪造的那份拒。
    lomelf.compile_ll(honest, [])
    try:
        lomelf.compile_ll(forged, [])
    except lomelf.Unsupported as e:
        assert "no_gc" in str(e), f"参考实现拒绝时没点名 no_gc: {e}"
    else:
        raise AssertionError("参考实现收下了声明 no_gc 却带收集器的 IR")
    with tempfile.TemporaryDirectory() as t:
        td = Path(t)
        for tag, text, want_ok in (("honest", honest, True), ("forged", forged, False)):
            f = td / f"{tag}.ll"
            f.write_text(text, encoding="utf-8", newline="\n")
            rc, err = _mirror_run(mir, str(_wsl_path(f)), str(_wsl_path(td / f"{tag}.elf")))
            if want_ok:
                assert rc == 0, f"[{tag}] 镜像拒了诚实的 no_gc IR: {err[-300:]}"
            else:
                assert rc != 0, "镜像收下了声明 no_gc 却带收集器的 IR"
                assert "no_gc" in err, f"[{tag}] 镜像拒绝时没点名 no_gc: {err[-300:]}"
    print("      no_gc：两份链接器都收诚实的、都点名拒伪造的")


@test
def test_both_linkers_and_pe_agree_on_every_legal_choose_cell():
    """**每个合法格**都走两条链接器 + PE（`#940` 的判据在链接器这一侧的落点）。

    对每个合法格：同一份 IR，参考与自举镜像各链一次 —— ELF 产物**逐字节相同**并真跑
    （退出码 7）；PE 产物也逐字节相同（不出运行，PE 不在这台机器上跑）。
    格子与冲突对都从 `lomentc.CORE_DIMS` / `lomentc.core_conflicts()` 现算，不写死 ——
    加一维时这张表自己长（#1019 之后冲突表是**算出来的**，narrowing 与 contradiction
    都不算合法格）。`mode` 的 `no_std` 行由上面那条负例钉"声明有牙"。
    """
    clang = _clang()
    if not (clang and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    import itertools  # noqa: PLC0415
    import lomentc as _c  # noqa: PLC0415
    dims = ("mode", "gc", "runtime")
    conflicts = [set(p) for p in _c.core_conflicts()]
    cells = []
    for combo in itertools.product(*(_c.CORE_DIMS[d] for d in dims)):
        if any(pair <= set(combo) for pair in conflicts):
            continue
        cells.append(dict(zip(dims, combo)))
    mir = _mirror()
    with tempfile.TemporaryDirectory() as t:
        td = Path(t)
        for cell in cells:
            name = "-".join(cell[d] for d in dims)
            src = td / f"{name}.lomt"
            src.write_text("module cell\n" + "".join(f"choose {v}\n" for v in cell.values())
                           + "\nfn _start() {\n    syscall4(60, 7, 0, 0);\n}\n",
                           encoding="utf-8", newline="\n")
            mod = lomentc.load(src)
            deps = lomentc.resolve_deps(mod, ROOT, td, entry=src)
            errs = lomentc.check(mod, deps=deps)
            assert not errs, f"{name}: 编不过 {errs[:2]}"
            ir = lomentc.emit_llvm(mod, ROOT, deps)
            ll = td / f"{name}.ll"
            ll.write_text(ir, encoding="utf-8", newline="\n")
            # ELF：参考 vs 镜像，逐字节 + 真跑。
            ref_blob, _ = lomelf.compile_ll(ir, [])
            out = td / f"{name}.elf"
            rc, err = _mirror_run(mir, str(_wsl_path(ll)), str(_wsl_path(out)))
            assert rc == 0, f"{name}: 镜像链接失败: {err[-300:]}"
            assert out.read_bytes() == ref_blob, f"{name}: ELF 产物与参考不同"
            for tag, exe in (("ref", None), ("mir", out)):
                if exe is None:
                    exe = td / f"{name}_ref.elf"
                    exe.write_bytes(ref_blob)
                got, _o = _run_bin(exe, f"cell_{name}_{tag}", td)
                assert got == 7, f"{name}[{tag}]: 跑出 {got}（期望 7）"
            # PE：参考 vs 镜像，逐字节。
            pe_ref, _ = lomelf.compile_pe(ir)
            pe_out = td / f"{name}.exe"
            rc2, err2 = _mirror_run(mir, str(_wsl_path(ll)), str(_wsl_path(pe_out)))
            assert rc2 == 0, f"{name}: 镜像 PE 失败: {err2[-300:]}"
            assert pe_out.read_bytes() == pe_ref, f"{name}: PE 产物与参考不同"
        print(f"      {len(cells)} 个合法格: ELF 与 PE 两份链接器逐字节相同，ELF 真跑 7")


@test
def test_two_shared_objects_link_in_order():
    """**一次可以链两个共享对象**（`#596`）：`libz` 的 `compress` + `libc` 的 `strlen`。

    `docs/219` 让用户同时链 `libz.so.1` 和 `libc.so.6` 拿 `malloc`/`printf`，而原先那条
    命令必然失败（"一次只能链一个共享对象"），这个限制还不在任何文档里。判据把两件事
    一起量：`DT_NEEDED` 两个都在且按 `--link` 顺序，程序跑起来两个库的函数都用上了。
    """
    if not _wsl():
        print("      SKIP: 需要 WSL（或 Linux）跑 ELF")
        return
    with tempfile.TemporaryDirectory() as t:
        td = Path(t)
        libz = ffitest._system_so(td / "libz.so.1", ffitest.LIBZ_SO_CANDIDATES)
        libc = ffitest._system_so(td / "libc.so.6", ffitest._LIB6_CANDIDATES)
        if libz is None or libc is None:
            print("      SKIP: 这台上没有 libz.so / libc.so.6")
            return
        src = ('module two\n'
               'choose runtime\n\n'
               'extern fn strlen(s: ptr) -> u64;\n'
               'extern fn compress(dst: ptr, dstlen: ptr, src: ptr, srclen: u64) -> i32;\n\n'
               'fn _start() -> u32 {\n'
               '    let s: ptr = alloc(8);\n'
               '    store8(s, 0, 65);\n'
               '    store8(s, 1, 0);\n'
               '    if strlen(s) != 1 { return 11; }\n'
               '    let d: ptr = alloc(64);\n'
               '    let l: ptr = alloc(8);\n'
               '    store8(l, 0, 64);\n'
               '    store8(l, 1, 0);\n'
               '    store8(l, 2, 0);\n'
               '    store8(l, 3, 0);\n'
               '    if compress(d, l, s, 1) != 0 { return 12; }\n'
               '    return 0;\n'
               '}\n')
        blob, info = _build_src(td, "two", src, (libz, libc))
        assert info["shared"] == ["libz.so.1", "libc.so.6"], info["shared"]
        assert set(info["imports"]) >= {"compress", "strlen"}, info["imports"]
        assert _dt_needed(blob) == ["libz.so.1", "libc.so.6"], _dt_needed(blob)
        exe = td / "two.elf"
        exe.write_bytes(blob)
        rc, _out = _run_bin(exe, "two_so", td)
        assert rc == 0, f"两个共享对象一起跑的退出码是 {rc}（期望 0）"
    print("      两个 .so 同时链上：DT_NEEDED 按 --link 顺序，两个库的函数都跑通 (rc=0)")


@test
def test_ifunc_exports_from_libc_are_importable():
    """**IFUNC 导出能导入**（`#590`）：glibc 把 `strlen`/`strcmp` 一族发成
    `STT_GNU_IFUNC`（实测 libc.so.6 里 65 个），loader 的 `JUMP_SLOT` 解析会先调
    resolver 再绑 —— 对导入方与普通函数没有差别。原先的导出过滤器只收
    FUNC/OBJECT，这些名字在导出表建成之前就被丢掉了，链接期报"库里没有这个名字"，
    而名字明明在 `.dynsym` 里。

    判据用真 `libc.so.6`，并且只用**不收编**的两个名字：收编面只有
    memcpy/memset/memcmp/malloc/free/__stack_chk_fail，`strlen`/`strcmp` 只能从
    `.so` 的导出表落地。链接成功、导入表里有它们、跑出 0 —— 三件事一起量。
    """
    if not _wsl():
        print("      SKIP: 需要 WSL（或 Linux）跑 ELF")
        return
    with tempfile.TemporaryDirectory() as t:
        td = Path(t)
        libc = ffitest._system_so(td / "libc.so.6", ffitest._LIB6_CANDIDATES)
        if libc is None:
            print("      SKIP: 这台上没有 libc.so.6")
            return
        src = ('module ifunc\n'
               'choose runtime\n\n'
               'extern fn strlen(s: ptr) -> u64;\n'
               'extern fn strcmp(a: ptr, b: ptr) -> i32;\n\n'
               'fn _start() {\n'
               '    let a: ptr = alloc(8);\n'
               '    let b: ptr = alloc(8);\n'
               '    store8(a, 0, 104);\n'
               '    store8(a, 1, 105);\n'
               '    store8(a, 2, 0);\n'
               '    store8(b, 0, 104);\n'
               '    store8(b, 1, 105);\n'
               '    store8(b, 2, 0);\n'
               '    if strlen(a) != 2 { syscall4(60, 11, 0, 0); }\n'
               '    if strcmp(a, b) != 0 { syscall4(60, 12, 0, 0); }\n'
               '}\n')
        blob, info = _build_src(td, "ifunc", src, (libc,))
        assert set(info["imports"]) >= {"strlen", "strcmp"}, (
            f"IFUNC 导出没有变成导入：imports={info['imports']}")
        assert _dt_needed(blob) == ["libc.so.6"], _dt_needed(blob)
        exe = td / "ifunc.elf"
        exe.write_bytes(blob)
        rc, _out = _run_bin(exe, "ifunc", td)
        assert rc == 0, f"IFUNC 导入跑出的退出码是 {rc}（strlen/strcmp 绑错了）"
    print("      libc 的 IFUNC 导出（strlen/strcmp）变成导入并跑通 (rc=0)")


@test
def test_a_notype_function_export_can_be_imported():
    """**`STT_NOTYPE` 的函数导出能导入**（`#591`）：没有 `.type`/`.size` 指令的汇编
    库（`gcc -shared` 出来的正常形状）把函数发成 NOTYPE。它是完全可调用的导出 ——
    loader 对 `R_X86_64_JUMP_SLOT` 不看符号类型，`dlsym` 也照样解析。原先的白名单只有
    OBJECT/FUNC 两种，于是手工汇编库一个都导不进来，诊断还说"库里没有这个名字"。

    夹具是**真 `gcc -shared`** 从一份没有 `.type` 的 `.s` 生成的；先用 `readelf` 确认
    它确实是 `NOTYPE GLOBAL`，再链接、跑出 7。
    """
    if not _wsl():
        print("      SKIP: 需要 WSL（或 Linux）跑 ELF")
        return
    if _sh("command -v gcc", 60).returncode != 0:
        print("      SKIP: 没有 gcc（夹具要真 `gcc -shared` 产物）")
        return
    with tempfile.TemporaryDirectory() as t:
        td = Path(t)
        asm = ('.text\n'
               '.globl asm_func\n'
               'asm_func:\n'
               '    mov $7, %eax\n'
               '    ret\n')
        (td / "notype.s").write_text(asm, encoding="utf-8", newline="\n")
        so = td / "libx_notype.so"
        r = _sh(f"gcc -shared -fPIC -Wl,-soname,libx_notype.so "
                f"-o {_wsl_path(so)} {_wsl_path(td / 'notype.s')}", 180, text=True)
        assert r.returncode == 0, f"gcc 造夹具失败: {r.stderr[-300:]}"
        syms = _sh(f"readelf -sW {_wsl_path(so)}", 120, text=True).stdout
        line = next((ln for ln in syms.splitlines()
                     if ln.rstrip().endswith("asm_func")), "")
        assert "NOTYPE" in line and "GLOBAL" in line, (
            f"夹具形状不对（要 NOTYPE GLOBAL）：{line!r}")
        obj = lomelf.load_foreign(so)
        assert obj.exports.get("asm_func") == ("func", True), obj.exports
        src = ('module notype\n'
               'choose runtime\n\n'
               'extern fn asm_func() -> i32;\n\n'
               'fn _start() {\n'
               '    syscall4(60, asm_func() as u64, 0, 0);\n'
               '}\n')
        blob, info = _build_src(td, "notype", src, (so,))
        assert "asm_func" in info["imports"], info["imports"]
        assert _dt_needed(blob) == ["libx_notype.so"], _dt_needed(blob)
        exe = td / "notype.elf"
        exe.write_bytes(blob)
        binn = f"{_T}lomelf_notype.bin"
        script = (f"rm -f {binn} && cp {_wsl_path(exe)} {binn} && chmod +x {binn} && "
                  f"LD_LIBRARY_PATH={_wsl_path(td)} timeout 20 {binn}; echo -n $?")
        rr = _sh(script, 140)
        rc = int(rr.stdout.decode().strip())
        assert rc == 7, f"asm_func 返回 7，但产物退出码是 {rc}"
    print("      真 gcc 造的 NOTYPE 汇编导出变成导入并跑出 7")


@test
def test_a_shared_object_without_soname_is_recorded_by_the_path_given():
    """**没有 SONAME 的 `.so` 记命令行给的那个路径**（`#595`）：GNU ld 就是这个行为。

    原先回退到 `path.name`，于是 `--link /tmp/mylibs/libadd.so` 的产物把
    `DT_NEEDED` 写成 `libadd.so` —— 而那个名字不在 loader 的任何搜索路径里。链接期
    一声不响，运行期 `cannot open shared object file`。判据用真 `gcc -shared`（不带
    `-Wl,-soname`）造夹具，先确认它真的没有 SONAME，再核产物里记的是完整路径。
    """
    if not _wsl():
        print("      SKIP: 需要 WSL（或 Linux）跑 ELF")
        return
    if _sh("command -v gcc", 60).returncode != 0:
        print("      SKIP: 没有 gcc（夹具要真 `gcc -shared` 产物）")
        return
    with tempfile.TemporaryDirectory() as t:
        td = Path(t)
        (td / "mylibs").mkdir()
        (td / "add.c").write_text("int add(int a, int b) { return a + b; }\n",
                                  encoding="utf-8", newline="\n")
        so = td / "mylibs" / "libadd.so"
        r = _sh(f"gcc -shared -fPIC -o {_wsl_path(so)} {_wsl_path(td / 'add.c')}",
                180, text=True)
        assert r.returncode == 0, f"gcc 造夹具失败: {r.stderr[-300:]}"
        dyn = _sh(f"readelf -dW {_wsl_path(so)}", 120, text=True).stdout
        assert "SONAME" not in dyn, f"夹具带了 SONAME，测不到这条：{dyn[-300:]}"
        obj = lomelf.load_foreign(so)
        assert obj.soname == str(so), (
            f"没有 SONAME 时记的是 {obj.soname!r}，应当记命令行给的路径 {str(so)!r}")
        src = ('module soname\n'
               'choose runtime\n\n'
               'extern fn add(a: i32, b: i32) -> i32;\n\n'
               'fn _start() {\n'
               '    syscall4(60, add(3, 4) as u64, 0, 0);\n'
               '}\n')
        blob, info = _build_src(td, "soname", src, (so,))
        assert info["shared"] == [str(so)], info["shared"]
        assert _dt_needed(blob) == [str(so)], (
            f"DT_NEEDED 是 {_dt_needed(blob)!r} —— 只记 basename 的产物运行期找不到库")
        assert _dt_needed(blob) != [so.name], "DT_NEEDED 又退回成裸文件名了"
    print("      没有 SONAME 的 `.so`：DT_NEEDED 是命令行给的完整路径，不是 basename")


@test
def test_the_conscript_surface_is_emitted_for_a_shared_object_only_link():
    """**只链 `.so` 时也发收编面**（`#631`）：`docs/219` §8c 说未定义的名字只落在
    "收编面"或"`.so` 导出表"两处。原先收编面的判据是 `if objects:` —— 只链 `.so`
    时 `objects` 是空的，收编面从不发出，`memcpy` 只能去 `.so` 的导出表里找；而
    glibc/zlib 那条路要么是 IFUNC、要么根本没有这个名字。

    判据用真 `libz.so`：`memcpy` 必须由收编面落地（不进导入表），`compress` 仍然
    从 `.so` 导入；两者都跑通。若收编面没发，这条在链接期就红（"没有导出 memcpy"）。
    """
    if not _wsl():
        print("      SKIP: 需要 WSL（或 Linux）跑 ELF")
        return
    with tempfile.TemporaryDirectory() as t:
        td = Path(t)
        so = ffitest._system_so(td / "libz.so.1", ffitest.LIBZ_SO_CANDIDATES)
        if so is None:
            print("      SKIP: 这台上没有 libz.so（要 zlib1g）")
            return
        src = ('module con\n'
               'choose runtime\n\n'
               'extern fn memcpy(d: ptr, s: ptr, n: u64) -> ptr;\n'
               'extern fn compress(dst: ptr, dstlen: ptr, src: ptr, srclen: u64) -> i32;\n\n'
               'fn _start() {\n'
               '    let a: ptr = alloc(16);\n'
               '    let b: ptr = alloc(16);\n'
               '    store8(a, 0, 65);\n'
               '    store8(a, 1, 66);\n'
               '    store8(a, 2, 67);\n'
               '    store8(a, 3, 68);\n'
               '    memcpy(b, a, 4);\n'
               '    if load8(b, 2) != 67 { syscall4(60, 11, 0, 0); }\n'
               '    let out: ptr = alloc(64);\n'
               '    let olen: ptr = alloc(8);\n'
               '    store8(olen, 0, 64);\n'
               '    store8(olen, 1, 0);\n'
               '    store8(olen, 2, 0);\n'
               '    store8(olen, 3, 0);\n'
               '    if compress(out, olen, b, 4) != 0 { syscall4(60, 12, 0, 0); }\n'
               '}\n')
        blob, info = _build_src(td, "con", src, (so,))
        assert "memcpy" not in info["imports"], (
            f"memcpy 还在导入表里：{info['imports']} —— 收编面没有为 .so-only 链接发出")
        assert "compress" in info["imports"], info["imports"]
        exe = td / "con.elf"
        exe.write_bytes(blob)
        rc, _out = _run_bin(exe, "conscript", td)
        assert rc == 0, f"收编面的 memcpy + libz 的 compress 跑出 {rc}（期望 0）"
    print("      `.so`-only：memcpy 由收编面提供、compress 走导入，两者都跑通 (rc=0)")


# ------------------------------------------------------------------ 自举链接器容量/镜像 (#597-#602, #621-#625)
#
# 这一组判据全部**手搭夹具**（不经 clang）：量的是"镜像链接器对同一份输入给出与参考
# 逐字节相同的产物"，而触发那些上限的输入（5 MiB 的 `.so`、8300 条导出、4097 条重定位）
# 正是真工具链不肯/很难产出的形状。每条都**先在未修的链接器上跑红**（2026-10-18 实测
# 0/11），修完之后与参考逐字节相同。
#
# 判据吃的是种子自举出来的镜像（`_mirror()`），所以它们的**红/绿**直接对应
# `loment/tools/lomelf.lomt`，不是 Python 参考实现。

import loment_ports_test as _ports   # noqa: E402  (共用 `_elf_obj` / `_make_ar`)


def _fixture_path(name: str) -> Path:
    d = ROOT / "loment" / "build"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"_cap_{name}"


def _shared_object(exports, *, soname="libfixture.so.1", versym=None, pad=0,
                   second=None, dynsym_link_dynstr2=False):
    """搭一个 ELF64 `.so`。`exports` / `second` 项 = (名字, bind, type, value)；
    `st_shndx` 固定指向 `.text`（第 3 节）。`pad` 在文件尾补零字节（两个解析器都忽略）。

    `second` 会再放一条 `SHT_DYNSYM`（`.dynsym2`）；`dynsym_link_dynstr2=True` 时
    `.dynsym` 的 `sh_link` 指向 `.dynstr2` —— 参考按**名字**挑 `.dynstr`，镜像原先按
    `sh_link` 挑，于是两侧会给出不同的导出集（#602）。
    """
    exports = list(exports)
    second = list(second or [])
    nsym, nsym2 = len(exports), len(second)
    phoff, phnum = 64, 2
    dyn_off = phoff + phnum * 56
    dynsz = 6 * 16
    dynsym_off = dyn_off + dynsz
    dynsym_size = 24 * (1 + nsym)
    dstr_off = dynsym_off + dynsym_size
    names = [e[0] for e in exports] + [soname] + [e[0] for e in second]
    dstr = b"\x00"
    offs: dict[str, int] = {}
    for nm in names:
        if nm not in offs:
            offs[nm] = len(dstr)
            dstr += nm.encode() + b"\x00"
    cur = dstr_off + len(dstr)
    dsym2_off = cur
    dsym2_size = 24 * (1 + nsym2)
    if second:
        cur += dsym2_size
    dstr2_off = cur
    dstr2 = b"\x00"
    offs2: dict[str, int] = {}
    for e in second:
        offs2[e[0]] = len(dstr2)
        dstr2 += e[0].encode() + b"\x00"
    if second:
        cur += len(dstr2)
    vs_off = cur
    vs_size = (2 * (1 + nsym)) if versym is not None else 0
    vs_size = (vs_size + 1) // 2 * 2
    cur += vs_size
    shstr_off = cur
    sec_names = [".dynsym", ".dynstr", ".text"]
    if second:
        sec_names += [".dynsym2", ".dynstr2"]
    if versym is not None:
        sec_names += [".gnu.version"]
    sec_names += [".shstrtab"]
    shstr = b"\x00"
    nameoff: dict[str, int] = {}
    for nm in sec_names:
        nameoff[nm] = len(shstr)
        shstr += nm.encode() + b"\x00"
    cur += len(shstr)
    text_off = cur
    text = bytes([(i % 251) + 1 for i in range(max(nsym, nsym2, 1))])
    cur += len(text)
    while cur % 8:
        cur += 1
    shoff = cur
    nsec = 1 + len(sec_names)
    total_unpadded = shoff + nsec * 64
    b = bytearray(total_unpadded + pad)
    b[0:8] = b"\x7fELF\x02\x01\x01\x00"
    struct.pack_into("<H", b, 16, 3)                 # ET_DYN
    struct.pack_into("<H", b, 18, 62)                # EM_X86_64
    struct.pack_into("<I", b, 20, 1)
    struct.pack_into("<Q", b, 32, phoff)
    struct.pack_into("<Q", b, 40, shoff)
    struct.pack_into("<H", b, 52, 64)
    struct.pack_into("<H", b, 54, 56)
    struct.pack_into("<H", b, 56, phnum)
    struct.pack_into("<H", b, 58, 64)
    struct.pack_into("<H", b, 60, nsec)
    struct.pack_into("<H", b, 62, nsec - 1)          # .shstrtab last
    struct.pack_into("<IIQQQQQQ", b, phoff, 1, 5, 0, 0, 0,
                     total_unpadded, total_unpadded, 0x1000)
    struct.pack_into("<IIQQQQQQ", b, phoff + 56, 2, 6, dyn_off, dyn_off,
                     dyn_off, dynsz, dynsz, 8)
    for i, (tag, val) in enumerate(((5, dstr_off), (10, len(dstr)),
                                    (6, dynsym_off), (11, 24),
                                    (14, offs[soname]), (0, 0))):
        struct.pack_into("<QQ", b, dyn_off + i * 16, tag, val)
    b[dstr_off:dstr_off + len(dstr)] = dstr
    if second:
        b[dstr2_off:dstr2_off + len(dstr2)] = dstr2
    b[shstr_off:shstr_off + len(shstr)] = shstr
    b[text_off:text_off + len(text)] = text
    for i, (nm, bind, typ, val) in enumerate(exports, start=1):
        struct.pack_into("<IBBHQQ", b, dynsym_off + i * 24, offs[nm],
                         (bind << 4) | typ, 0, 3, val, 1)
    if second:
        for i, (nm, bind, typ, val) in enumerate(second, start=1):
            struct.pack_into("<IBBHQQ", b, dsym2_off + i * 24, offs2[nm],
                             (bind << 4) | typ, 0, 3, val, 1)
    if versym is not None:
        for i, v in enumerate(versym):
            struct.pack_into("<H", b, vs_off + i * 2, v)
    order = [".dynsym", ".dynstr", ".text"] + (
        [".dynsym2", ".dynstr2"] if second else []) + (
        [".gnu.version"] if versym is not None else []) + [".shstrtab"]
    idx_of = {nm: 1 + k for k, nm in enumerate(order)}

    def sec(k, nm, typ, flags, off, size, link, info, al, ent):
        struct.pack_into("<IIQQQQIIQQ", b, shoff + k * 64, nameoff[nm], typ,
                         flags, 0, off, size, link, info, al, ent)

    for k, nm in enumerate(order, start=1):
        if nm == ".dynsym":
            link = idx_of[".dynstr2"] if dynsym_link_dynstr2 else idx_of[".dynstr"]
            sec(k, nm, 11, 2, dynsym_off, dynsym_size, link, 1, 8, 24)
        elif nm == ".dynstr":
            sec(k, nm, 3, 2, dstr_off, len(dstr), 0, 0, 1, 0)
        elif nm == ".text":
            sec(k, nm, 1, 6, text_off, len(text), 0, 0, 16, 0)
        elif nm == ".dynsym2":
            sec(k, nm, 11, 2, dsym2_off, dsym2_size, idx_of[".dynstr2"], 1, 8, 24)
        elif nm == ".dynstr2":
            sec(k, nm, 3, 2, dstr2_off, len(dstr2), 0, 0, 1, 0)
        elif nm == ".gnu.version":
            sec(k, nm, 0x6FFFFFFF, 2, vs_off, vs_size, idx_of[".dynsym"], 0, 2, 2)
        else:
            sec(k, nm, 3, 0, shstr_off, len(shstr), 0, 0, 1, 0)
    return bytes(b)


def _many_sections_object():
    """一个 260 个 `.rodata` 节的 ET_REL；第 5 与第 261 节各有**节符号**，`.rela.text`
    引用第 261 节。旧镜像把对象号与节号各截成 1 字节，两条合成名撞在一起（#624）。"""
    secs: list[dict] = []
    byname: dict[str, int] = {}

    def add(nm, typ, flags, blob=b"", *, size=None, link=0, info=0, align=1, ent=0):
        idx = len(secs)
        secs.append({"name": nm, "type": typ, "flags": flags, "blob": blob,
                     "size": len(blob) if size is None else size, "link": link,
                     "info": info, "align": align, "entsize": ent, "nameoff": 0})
        byname[nm] = idx
        return idx

    add("", 0, 0)
    add(".text", 1, 6, b"\x00" * 16, align=16)
    for i in range(260):
        add(f".rodata{i}", 1, 2, bytes([i % 251 + 1]))
    strtab = add(".strtab", 3, 0)
    symtab = add(".symtab", 2, 0, align=8, ent=24, link=strtab, info=1)
    rela = add(".rela.text", 4, 0, align=8, ent=24, link=symtab,
               info=byname[".text"])
    shstr = add(".shstrtab", 3, 0)
    sd = bytearray(24)
    for shndx in (5, 261):                       # symbol 1 = section 5, 2 = section 261
        sd += struct.pack("<IBBHQQ", 0, (0 << 4) | 3, 0, shndx, 0, 0)
    secs[symtab]["blob"], secs[symtab]["size"] = bytes(sd), len(sd)
    rb = struct.pack("<QQq", 0, (2 << 32) | 1, 0)   # R_X86_64_32 against symbol 2
    secs[rela]["blob"], secs[rela]["size"] = rb, len(rb)
    sh = bytearray(b"\x00")
    for s in secs:
        s["nameoff"] = len(sh)
        sh += s["name"].encode() + b"\x00"
    secs[shstr]["blob"], secs[shstr]["size"] = bytes(sh), len(sh)
    out = bytearray(64)
    for s in secs:
        while len(out) % s["align"]:
            out.append(0)
        s["off"] = len(out)
        out += s["blob"]
    while len(out) % 8:
        out.append(0)
    shoff = len(out)
    for s in secs:
        out += struct.pack("<IIQQQQIIQQ", s["nameoff"], s["type"], s["flags"], 0,
                           s["off"], s["size"], s["link"], s["info"],
                           s["align"], s["entsize"])
    out[0:16] = b"\x7fELF\x02\x01\x01\x00" + b"\x00" * 8
    struct.pack_into("<HHIQQQIHHHHHH", out, 16, 1, 0x3E, 1, 0, 0, shoff, 0,
                     64, 0, 0, 64, len(secs), shstr)
    return bytes(out)


def _mirror_matches_reference(tag: str, ir: str, fixture, expected=None):
    """跑一次镜像，产物必须与参考逐字节相同。`fixture` = 要写进 `loment/build/` 的
    (文件名, 字节) 列表；返回镜像产物。找不到 clang/WSL 时 SKIP。"""
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return None
    mir = _mirror()
    links = []
    written = []
    try:
        for nm, blob in fixture:
            p = _fixture_path(nm)
            p.write_bytes(blob)
            written.append(p)
            links.append(p.relative_to(ROOT).as_posix())
        ll_rel = f"loment/build/_cap_{tag}.ll"
        out_rel = f"loment/build/_cap_{tag}.elf"
        ll = ROOT / ll_rel
        out = ROOT / out_rel
        ll.write_text(ir, encoding="utf-8", newline="\n")
        written.append(ll)
        want = expected if expected is not None else lomelf.compile_ll(
            ir, [lomelf.load_foreign(p) for p in written if p.suffix != ".ll"],
            allow_ports=True)[0]
        rc, err = _mirror_run(mir, ll_rel, out_rel, tuple(links))
        assert rc == 0, f"[{tag}] 镜像退出 {rc}: {err[-300:]}"
        got = out.read_bytes()
    finally:
        for p in written:
            p.unlink(missing_ok=True)
        (_fixture_path(f"{tag}.elf")).unlink(missing_ok=True)
    assert got == want, f"[{tag}] 镜像与参考不同 ({len(got)}B vs {len(want)}B)"
    return got


_IR_CALL0 = "declare i32 @{n}()\ndefine i32 @_start() {{\nentry:\n  %r = call i32 @{n}()\n  ret i32 %r\n}}\n"


@test
def test_a_shared_object_larger_than_four_mib_links():
    """`#597`：5 MiB 的 `.so`。参考没有上限；镜像原先在**分类之前**就按 4 MiB 拒。"""
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    blob = _shared_object([("add_two", 1, 2, 0)], pad=5 * 1024 * 1024)
    assert len(blob) > 4 * 1024 * 1024
    _mirror_matches_reference("597", _IR_CALL0.format(n="add_two"),
                             [("597.so", blob)])
    print("      5 MiB .so: 镜像照链，与参考逐字节相同")


@test
def test_a_shared_object_with_more_than_8192_exports_links():
    """`#598`：8300 条导出、程序只要一条。镜像原先抄**全部**导出、撞 8192 上限。"""
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    blob = _shared_object([(f"s{i}", 1, 2, i) for i in range(8300)])
    _mirror_matches_reference("598", _IR_CALL0.format(n="s0"), [("598.so", blob)])
    print("      8300 条导出: 只解析用到的那一条，与参考逐字节相同")


@test
def test_a_program_with_more_than_1024_imports_links():
    """`#599`：1030 个不同导入。镜像的 `IMP_MAX` 原先 1024。"""
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    blob = _shared_object([(f"f{i}", 1, 2, i) for i in range(1030)])
    lines = [f"declare i32 @f{i}()" for i in range(1030)]
    lines += ["define i32 @_start() {", "entry:"]
    lines += [f"  %r{i} = call i32 @f{i}()" for i in range(1030)]
    lines += ["  ret i32 0", "}"]
    _mirror_matches_reference("599", "\n".join(lines) + "\n", [("599.so", blob)])
    print("      1030 个导入: 镜像与参考逐字节相同")


@test
def test_export_names_do_not_crowd_out_a_full_input_buffer():
    """`#600`：4.19 MB 的 `.ll` + 8300 条导出的 `.so`。镜像原先把导出名抄进输入缓冲尾。"""
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    blob = _shared_object([(f"s{i}", 1, 2, i) for i in range(8300)])
    pad = "".join(";" + "x" * 999 + "\n" for _ in range(4190))
    ir = _IR_CALL0.format(n="s0") + pad
    assert 4_190_000 < len(ir) < 4_194_304, len(ir)
    _mirror_matches_reference("600", ir, [("600.so", blob)])
    print("      4.19 MB .ll + 真 .so: 镜像与参考逐字节相同")


@test
def test_the_default_version_replaces_the_kind_of_a_name():
    """`#601`：同名先非默认 OBJECT、后默认 FUNC。镜像原先只抬默认位、改不了 kind。"""
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    blob = _shared_object([("sym", 1, 1, 0), ("sym", 1, 2, 1)],
                          versym=[0, 0x8002, 3])
    _mirror_matches_reference("601", _IR_CALL0.format(n="sym"), [("601.so", blob)])
    print("      默认 FUNC 覆盖非默认 OBJECT: 镜像与参考逐字节相同")


@test
def test_dynsym_and_dynstr_are_resolved_by_name():
    """`#602`：两条 `SHT_DYNSYM`，且 `.dynsym.sh_link` 指向 `.dynstr2`。
    参考按**名字**挑 `.dynsym`/`.dynstr`，镜像原先按类型挑最后一条、按 `sh_link` 取串表。"""
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    blob = _shared_object([("add_two", 1, 2, 0)], second=[("other", 1, 2, 0)],
                          dynsym_link_dynstr2=True)
    _mirror_matches_reference("602", _IR_CALL0.format(n="add_two"),
                              [("602.so", blob)])
    print("      两条 .dynsym：按名字取 .dynsym/.dynstr，与参考逐字节相同")


@test
def test_more_than_125_objects_do_not_overwrite_relocations():
    """`#621`：130 个归档成员。`TB_OBJ` 声明的 2048 字节原先只有 1000 可用，第 126 个
    对象压到第一条重定位上。现在表有自己的空间，且越界会点名。"""
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    members = []
    for i in range(130):
        syms = [(f"f{i}", 1, 2, ".text", 0, 1)]
        relocs = []
        if i > 0:
            syms.append((f"f{i-1}", 1, 0, 0, 0, 0))
            relocs = [(".text", 0, 2, 1, 0)]
        members.append((f"m{i}.o", _ports._elf_obj(syms=syms, relocs=relocs)))
    _mirror_matches_reference("621", _IR_CALL0.format(n="f129"),
                              [("621.a", _ports._make_ar(members))])
    print("      130 个对象: 对象表不越界，与参考逐字节相同")


@test
def test_more_than_4096_relocations_do_not_overwrite_the_need_set():
    """`#622`：4097 条重定位 + 一份归档。记录 4097 原先写进归档需要集的第一项；
    让它承载**第一个**需要名，坏的那一侧就挑不到归档成员。"""
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    code = b"\x90" * 16400
    relocs = [(".text", i * 4, 2, 0, 0) for i in range(4097)]
    obj = _ports._elf_obj(code=((".text", code),),
                          syms=[("g", 1, 2, ".text", 0, 1)], relocs=relocs)
    ar = _ports._make_ar([("u.o", _ports._elf_obj(
        syms=[("want", 1, 2, ".text", 0, 1)]))])
    ir = ("declare i32 @want()\ndeclare i32 @g()\ndefine i32 @_start() {\nentry:\n"
          "  %r = call i32 @g()\n  %w = call i32 @want()\n  %c = add i32 %r, %w\n"
          "  ret i32 %c\n}\n")
    _mirror_matches_reference("622", ir, [("622.o", obj), ("622.a", ar)])
    print("      4097 条重定位: 需要集不被踩，与参考逐字节相同")


@test
def test_a_second_archive_does_not_relay_the_first_archives_members():
    """`#623`：两份归档，ELF 成员落在不同偏移。成员表原是全局的、累积的：第二份归档
    会把第一份的偏移按**第二份的字节**重摆一遍。"""
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    a1 = _ports._make_ar([("one.o", _ports._elf_obj(
        syms=[("one", 1, 2, ".text", 0, 1)]))])
    a2 = _ports._make_ar([("other.o", _ports._elf_obj(
        syms=[("other", 1, 2, ".text", 0, 1)])),
        ("two.o", _ports._elf_obj(
            syms=[("two", 1, 2, ".text", 0, 1)]))])
    ir = ("declare i32 @one()\ndeclare i32 @two()\ndefine i32 @_start() {\nentry:\n"
          "  %a = call i32 @one()\n  %b = call i32 @two()\n  %c = add i32 %a, %b\n"
          "  ret i32 %c\n}\n")
    _mirror_matches_reference("623", ir, [("623a.a", a1), ("623b.a", a2)])
    print("      两份归档: 成员按归档号各摆各的，与参考逐字节相同")


@test
def test_section_symbol_names_do_not_collide_after_256_sections():
    """`#624`：第 5 与第 261 节各有节符号。合成名原先对象号/节号各截成 1 字节，
    两条名字撞在一起，重定位静默落到第 5 节。"""
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    _mirror_matches_reference("624", "define i32 @_start() {\nentry:\n  ret i32 0\n}\n",
                              [("624.o", _many_sections_object())])
    print("      第 5 / 261 节: 合成名不再撞，与参考逐字节相同")


@test
def test_an_archive_that_contributes_no_member_does_not_enable_tls_or_the_conscript_surface():
    """`#625`：`--link unused.a`，没有任何成员被挑中。参考的 `objects` 为空 ⇒ 不装
    TLS、不发收编面；镜像原先数的是 `--link` 文件的个数。"""
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    ar = _ports._make_ar([("z.o", _ports._elf_obj(
        syms=[("never", 1, 2, ".text", 0, 1)]))])
    _mirror_matches_reference("625", "define i32 @_start() {\nentry:\n  ret i32 0\n}\n",
                              [("625.a", ar)])
    print("      没人用的归档: 不装 TLS、不发收编面，与参考逐字节相同")


@test
def test_a_gnu_ld_script_is_named_as_one_and_points_at_the_real_file():
    """`#637`：Debian 的 `libz.so` 是 ASCII 的 GNU ld 脚本，不是 ELF。

    原先它掉进 `ForeignObject` 的兜底，报"不是 ELF64 小端目标文件" —— 把共享对象
    叫成"目标文件"，也没说该链哪个。现在点名"链接脚本"并给出它指向的 `.so`。
    """
    with tempfile.TemporaryDirectory() as t:
        script = Path(t) / "libz.so"
        script.write_text(
            "/* GNU ld script\n   Use the shared library.  */\n"
            "GROUP ( /lib/x86_64-linux-gnu/libz.so.1  AS_NEEDED ( /lib64/ld-linux-x86-64.so.2 ) )\n",
            encoding="utf-8", newline="\n")
        try:
            lomelf.load_foreign(script)
        except lomelf.Unsupported as e:
            msg = str(e)
            assert "链接脚本" in msg, msg
            assert "/lib/x86_64-linux-gnu/libz.so.1" in msg, msg
            assert "目标文件" not in msg, msg
        else:
            raise AssertionError("GNU ld 脚本被当成 ELF 收下了")
    print("      GNU ld 脚本: 点名『链接脚本』并给出它指向的 libz.so.1")


@test
def test_selfhost_mirror_emits_identical_hot_metadata():
    """镜像的 `--hot-meta`（`#1149`）与参考实现**逐字节相同**。

    ELF 已经由 `test_lomelf_selfhost_matches_reference` 钉住；这一条钉另一件产物：
    函数顺序、帧布局哈希、调用点 id 与偏移 —— 任何一处不同，重映射就指错。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    mir = _mirror()
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        ll = _ref_ir(ROOT / "loment" / "examples" / "user_hello.lomt", td)
        ir = ll.read_text(encoding="utf-8")
        want_elf, info = lomelf.compile_ll(ir)
        llrepo = ROOT / "loment" / "build" / "_hot_meta.ll"
        elfrepo = ROOT / "loment" / "build" / "_hot_meta.elf"
        metarepo = ROOT / "loment" / "build" / "_hot_meta.lomhot"
        try:
            llrepo.write_bytes(ll.read_bytes())
            rc, err = _mirror_run(
                mir, "loment/build/_hot_meta.ll", "loment/build/_hot_meta.elf",
                flags=" --hot-meta loment/build/_hot_meta.lomhot")
            assert rc == 0, f"镜像退出 {rc}: {err[-200:]}"
            assert elfrepo.read_bytes() == want_elf, "镜像 ELF 与参考不同"
            got = metarepo.read_text(encoding="utf-8")
            assert got == info["hot"], f"元数据不同:\n{got[-300:]}\n---\n{info['hot'][-300:]}"
        finally:
            for p in (llrepo, elfrepo, metarepo):
                p.unlink(missing_ok=True)
    print("      镜像的 --hot-meta 与参考逐字节相同")


@test
def test_selfhost_mirror_merges_a_second_ir_input():
    """#1061: a `--merge` input is linked exactly like the reference's text merge.

    The reference links several IR inputs by merging the texts and resolving a
    `declare` against a `define` in another input; the mirror reads the first
    input and appends each `--merge` file before parsing. Same bytes out.
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    mir = _mirror()
    app = """declare i32 @lib_f()
define i32 @_start() {
entry:
  %r = call i32 @lib_f()
  ret i32 %r
}
"""
    lib = """define i32 @lib_f() {
entry:
  ret i32 7
}
"""
    app_rel = "loment/build/_merge_app.ll"
    lib_rel = "loment/build/_merge_lib.ll"
    out_rel = "loment/build/_merge_out.elf"
    (ROOT / app_rel).write_text(app, encoding="utf-8", newline=chr(10))
    (ROOT / lib_rel).write_text(lib, encoding="utf-8", newline=chr(10))
    try:
        want, _info = lomelf.compile_ll(
            lomelf.merge_ir_texts([app, lib], [app_rel, lib_rel]))
        rc, err = _mirror_run(mir, app_rel, out_rel, flags=f" --merge {lib_rel}")
        assert rc == 0, f"镜像退出 {rc}: {err[-300:]}"
        got = (ROOT / out_rel).read_bytes()
    finally:
        for nm in (app_rel, lib_rel, out_rel):
            (ROOT / nm).unlink(missing_ok=True)
    assert got == want, f"多输入镜像与参考不同 ({len(got)}B vs {len(want)}B)"


@test
def test_selfhost_mirror_hotswap_profile():
    """镜像的 `--profile hotswap`（`#1150`）：槽表、入口闸、元数据三样都相同，且跑起来一样。"""
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    mir = _mirror()
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        ll = _ref_ir(ROOT / "loment" / "examples" / "user_hello.lomt", td)
        ir = ll.read_text(encoding="utf-8")
        want_elf, info = lomelf.compile_ll(ir, hotswap=True)
        reffile = td / "ref_hot.elf"
        reffile.write_bytes(want_elf)
        llrepo = ROOT / "loment" / "build" / "_hot_sw.ll"
        elfrepo = ROOT / "loment" / "build" / "_hot_sw.elf"
        metarepo = ROOT / "loment" / "build" / "_hot_sw.lomhot"
        try:
            llrepo.write_bytes(ll.read_bytes())
            rc, err = _mirror_run(
                mir, "loment/build/_hot_sw.ll", "loment/build/_hot_sw.elf",
                flags=" --hot-meta loment/build/_hot_sw.lomhot --profile hotswap")
            assert rc == 0, f"镜像退出 {rc}: {err[-200:]}"
            assert elfrepo.read_bytes() == want_elf, "hotswap 档的 ELF 与参考不同"
            got = metarepo.read_text(encoding="utf-8")
            assert got == info["hot"], f"hotswap 元数据不同:\n{got[:300]}\n---\n{info['hot'][:300]}"
            a = _run_bin(reffile, "hot_ref", td)
            b = _run_bin(elfrepo, "hot_mir", td)
            assert a == b == (0, b"M67 RESULT: PASS loment-user\n"), (a, b)
        finally:
            for p in (llrepo, elfrepo, metarepo):
                p.unlink(missing_ok=True)
    print("      镜像 hotswap 档：ELF、元数据、实跑三者都与参考一致")


@test
def test_main_is_an_entry_when_start_is_absent():
    """没有 `_start` 时 `main` 接手；带形参的 `main` 被链接器拒。

    **Why**：hello world 不该逼用户认识 `_start`。入口桩对 `main` 的调用是**无参 ABI**，
    所以带形参的 `main` 必须**当场拒**，不能让它读到寄存器里的残留值（那是静默错）。
    **How to apply**：这条走的是**参考链接器**（`lomelf.compile_ll`），真跑在 WSL 里；
    自举镜像对同一份 IR 的逐字节一致由孪生判据覆盖。
    """
    if not _wsl():
        print("      SKIP: 无 WSL")
        return
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        src = td / "m.lomt"
        src.write_text("module m\n\nfn main() {\n    print(\"main-entry-ok\\n\");\n}\n",
                       encoding="utf-8", newline="\n")
        ll = _ref_ir(src, td)
        blob, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
        nat = td / "m.native"
        nat.write_bytes(blob)
        rc, out = _run_bin(nat, "main_entry", td)
        assert (rc, out) == (0, b"main-entry-ok\n"), (rc, out)

        bad = td / "b.lomt"
        bad.write_text("module b\n\nfn main(x: u32) {\n    print(\"x\\n\");\n}\n",
                       encoding="utf-8", newline="\n")
        irb = _ref_ir(bad, td).read_text(encoding="utf-8")
        try:
            lomelf.compile_ll(irb)
        except lomelf.Unsupported as e:
            assert "main" in str(e), e
        else:
            raise AssertionError("带形参的 `main` 被链接器收下了 —— 入口桩会喂它残留值")

        # **自举镜像**必须对同一份 IR 产出逐字节相同的 ELF（入口名回退是两边共用的规则）。
        if _clang():
            mir = _mirror()
            llrepo = ROOT / "loment" / "build" / "_main_entry.ll"
            elfrepo = ROOT / "loment" / "build" / "_main_entry.elf"
            try:
                llrepo.write_bytes(ll.read_bytes())
                rcm, errm = _mirror_run(
                    mir, "loment/build/_main_entry.ll", "loment/build/_main_entry.elf")
                assert rcm == 0, f"镜像退出 {rcm}: {errm[-200:]}"
                assert elfrepo.read_bytes() == blob, (
                    "镜像与参考对 `main` 入口的产物不同 —— 两边入口名回退没对齐")
            finally:
                elfrepo.unlink(missing_ok=True)
                llrepo.unlink(missing_ok=True)
    print("      `main` 入口真跑出输出；带形参的 `main` 被拒；镜像产物逐字节相同")


@test
def test_lgc_pause_and_budget_really_gate_collection():
    """`lgc` 的暂停与时间预算**真的**改变收集行为（`docs/309`）—— 五只程序，只差控制语句。

    与 `test_gc_auto_collects_while_manual_exhausts` 同一个语料（1.4 MB 请求过 64 KiB
    arena），只把循环包进不同的控制里：

      * `gc_auto` + `lgc end;`            → **不收**，耗尽（非 7）；
      * `gc_auto` + `lgc start(1ns)`       → 预算立刻到期，**不收**（非 7）；
      * `gc_auto` + `lgc start(3600s)`       → 收，跑通（7）；
      * `gc_manual` + `lgc start(3600s)`     → 默认关、窗口开，收，跑通（7）；
      * `gc_manual` + `lgc end;`           → 关，耗尽（非 7）。

    `1ns` 那一格是**证伪**：预算若被忽略，它就会和 `10s` 一样跑通。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    body = ("choose write grammar tur2026.3\nmodule lgcgate\n%s\nchoose runtime\n\n"
            "fn churn(n: u32) -> u32 {\n%s"
            "    let i: u32 = 0;\n%s"
            "    while i < n {\n        let t: ptr = alloc(64);\n"
            "        store8(t, 0, 1);\n        i = i + 1;\n    }\n%s"
            "    return 0;\n}\n\n"
            "fn _start() { syscall4(60, churn(20000) as u64, 0, 0);\n"
            "    syscall4(60, 3, 0, 0); }\n")
    cases = [
        ("auto_paused", "choose gc_auto", "    lgc end;\n", "", ""),
        ("auto_tiny", "choose gc_auto", "", "    lgc start(1ns) {\n", "    }\n"),
        ("auto_window", "choose gc_auto", "", "    lgc start(3600s) {\n", "    }\n"),
        ("manual_window", "choose gc_manual", "", "    lgc start(3600s) {\n", "    }\n"),
        ("manual_paused", "choose gc_manual", "    lgc end;\n", "", ""),
    ]
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        rc = {}
        for tag, ch, pre, op, cl in cases:
            src = td / f"{tag}.lomt"
            src.write_text(body % (ch, pre, op, cl), encoding="utf-8", newline="\n")
            ll = _ref_ir(src, td)
            blob, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
            nat = td / f"{tag}.native"
            nat.write_bytes(blob)
            rc[tag] = _run_bin(nat, tag, td, timeout=60)[0]
    assert rc["auto_window"] == 0, f"窗口内的自动档没跑通：{rc}"
    assert rc["manual_window"] == 0, (
        f"`gc_manual` + 窗口没跑通（rc={rc['manual_window']}）—— 手动档的开窗收集没生效")
    for tag in ("auto_paused", "auto_tiny", "manual_paused"):
        assert rc[tag] != 0, (
            f"{tag} 也跑通了（rc={rc[tag]}）—— 暂停/预算没有真的挡住收集")
    print(f"      五个控制格：{rc} —— 窗口收、暂停与到期预算都不收")


@test
def test_lgc_end_window_pauses_and_restores():
    """`lgc end { … }` 在自动档里**短暂关闭**收集，出块恢复（`docs/309`）。

    两格，缺一不可：

      * 把 1.4 MB 的分配包进 `lgc end { … }` ⇒ 耗尽（非 0），证明暂停真的生效；
      * 暂停块里只放一次小分配，**块外**再跑 1.4 MB ⇒ 跑通（0），证明出块把
        `@__loment_gc_on` 写回了 1；恢复没做的话这一格也会耗尽。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    head = ("choose write grammar tur2026.3\nmodule lgc_off\nchoose gc_auto\n"
            "choose runtime\n\n")
    paused = head + (
        "fn _start() {\n    lgc end {\n        let i: u32 = 0;\n"
        "        while i < 20000 {\n            let t: ptr = alloc(64);\n"
        "            store8(t, 0, 1);\n            i = i + 1;\n        }\n    }\n"
        "    syscall4(60, 7, 0, 0);\n}\n")
    restored = head + (
        "fn _start() {\n    lgc end {\n        let a: ptr = alloc(16);\n"
        "        store8(a, 0, 5);\n    }\n"
        "    let i: u32 = 0;\n    while i < 20000 {\n"
        "        let t: ptr = alloc(64);\n        store8(t, 0, 1);\n"
        "        i = i + 1;\n    }\n    syscall4(60, 7, 0, 0);\n}\n")
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        rc = {}
        for tag, src in (("paused", paused), ("restored", restored)):
            p = td / f"{tag}.lomt"
            p.write_text(src, encoding="utf-8", newline="\n")
            ll = _ref_ir(p, td)
            blob, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
            nat = td / f"{tag}.native"
            nat.write_bytes(blob)
            rc[tag] = _run_bin(nat, tag, td, timeout=60)[0]
    assert rc["restored"] == 7, (
        f"暂停块之后的分配没能跑完（rc={rc['restored']}）—— 出块没有恢复收集器")
    assert rc["paused"] != 7, (
        f"`lgc end {{ … }}` 里的 1.4 MB 也跑通了（rc={rc['paused']}）—— 暂停没生效")
    print(f"      窗口暂停：块内耗尽 (rc={rc['paused']})，出块恢复后跑通 (rc={rc['restored']})")


#: `#1461` 的语料：`gc_manual` + `lgc`。5 块 8000 字节是**常活集**（约 40 KB），
#: 窗口里的 1000 字节块是**垃圾** —— 每 24 块就把剩下那 24 KB 吃光，第 25 次分配
#: 在计数器到 32768 之前就失败。救援在那一刻收一次，把那批垃圾还给分配器。
_LGC_OOM_SRC = """choose write grammar tur2026.3
module lgc_oom
choose gc_manual
choose runtime

fn _start() {
    let a: ptr = alloc(8000);
    let b: ptr = alloc(8000);
    let c: ptr = alloc(8000);
    let d: ptr = alloc(8000);
    let e: ptr = alloc(8000);
    store8(a, 0, 7);
    store8(b, 0, 1);
    store8(c, 0, 1);
    store8(d, 0, 1);
    store8(e, 0, 1);
%s
        let i: u32 = 0;
        while i < 400 {
            let t: ptr = alloc(1000);
            store8(t, 0, 1);
            i = i + 1;
        }
    }
    if load8(a, 0) == 7 {
        syscall4(60, 7, 0, 0);
    }
    syscall4(60, 3, 0, 0);
}
"""


@test
def test_manual_with_lgc_collects_when_the_arena_runs_out():
    """`gc_manual` + `lgc` 的窗口撞 OOM 时**先收一次再试**（`#1461`）。

    **Why**：LMS 第 3 级入口 A 的门控原先写的是"这份产物里有收集器（`gc_auto` /
    `gc_auto_alpha`）—— `gc_manual` 下没有东西可收"。`lgc` 落地之后这句不成立了：
    manual 档也有收集器，窗口里那句"开"就是它被允许收的时刻。漏掉那一支，窗口里的
    OOM 直接 abort，而窗口的语义是"这一段可以收"。

    **两格**：同一份源只差 `lgc start {` / `lgc end {`。窗口开着 ⇒ 救援收一次、
    跑完（rc=7，且常活块读回的还是 7）；暂停 ⇒ 一次都不许收，必然耗尽（rc=132）。
    第二格同时是证伪：没有它，"跑完"可能只是 arena 比我以为的大。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        rc = {}
        for tag, open_ in (("window", "    lgc start {"), ("paused", "    lgc end {")):
            src = td / f"{tag}.lomt"
            src.write_text(_LGC_OOM_SRC % open_, encoding="utf-8", newline="\n")
            ll = _ref_ir(src, td)
            blob, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
            nat = td / f"{tag}.native"
            nat.write_bytes(blob)
            rc[tag] = _run_bin(nat, f"oom_{tag}", td, timeout=60)[0]
    assert rc["window"] == 7, (
        f"`gc_manual` + `lgc` 的窗口里 OOM 没被救回来（rc={rc['window']}）—— "
        "第 3 级入口 A 的门控还停在「只认 auto/alpha」")
    assert rc["paused"] == 132, (
        f"暂停窗口里居然跑完了（rc={rc['paused']}）—— 那说明它没收也过来了，"
        "这一格测不出救援")
    print(f"      manual+lgc：窗口里 OOM 被救回 (rc=7)；暂停窗口里耗尽 (rc=132)")


#: `#1830`：两个**有状态**的能力各占 `[64 x i64]` 的一整行。首下标若只走 8 字节，
#: c1 的 guard 会读到 c0 的 slot 1（已被消费）—— 必须活着跑完。
_CAP_ROWS_SRC = """module caprows
choose runtime
capability c0 : sp[0..3] consumed(1)
capability c1 : sp[0..3] consumed(1)
fn main() {
    guard c0(0);
    guard c0(1);
    guard c1(0);
    syscall4(60, 0, 0, 0);
}
"""

#: `#1830`：`@a[1]` 是第二行 `[i8 67, i8 68]`，再取 `[0]` 该是 `C`(67)。
#: 首下标按元素大小步进时，两次下标合起来只走 1 字节 —— 读到 `B`(66)。
_NESTED_GEP_IR = """@a = internal global [2 x [2 x i8]] [ [2 x i8] [i8 65, i8 66], [2 x i8] [i8 67, i8 68] ]

define i32 @_start() {
entry:
  %p = getelementptr [2 x [2 x i8]], ptr @a, i32 0, i32 1
  %c = load i8, ptr %p
  %r = zext i8 %c to i32
  %r64 = zext i32 %r to i64
  %x = call i64 asm sideeffect "syscall", "={ax},{ax},{di},{si},{dx},~{cx},~{r11},~{memory}"(i64 60, i64 %r64, i64 0, i64 0)
  ret i32 0
}
"""


@test
def test_a_second_stateful_capability_gets_its_own_row():
    """`#1830`：首下标按 **pointee 整块**步进 —— 两个有状态能力的行不许重叠。

    未修时参考链接器读到 c0 的 slot 1（1 >= 参数），`guard c1(0)` 变 ud2，rc=132。
    自举镜像发的是同一个 +8 步长，所以两侧都要跑、都要 0。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    mir = _mirror()
    llrepo = ROOT / "loment" / "build" / "_caprows.ll"
    mirrepo = ROOT / "loment" / "build" / "_caprows_mirror.elf"
    try:
        with tempfile.TemporaryDirectory() as tds:
            td = Path(tds)
            src = td / "caprows.lomt"
            src.write_text(_CAP_ROWS_SRC, encoding="utf-8", newline="\n")
            ll = _ref_ir(src, td)
            llrepo.write_text(ll.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
            blob, _info = lomelf.compile_ll(ll.read_text(encoding="utf-8"))
            nat = td / "caprows.native"
            nat.write_bytes(blob)
            rc, _out = _run_bin(nat, "caprows_ref", td)
        assert rc == 0, f"参考链接器：c1 的 guard 读到了 c0 的行（rc={rc}）"
        rc, err = _mirror_run(mir, "loment/build/_caprows.ll",
                              "loment/build/_caprows_mirror.elf")
        assert rc == 0, f"镜像退出 {rc}: {err[-200:]}"
        with tempfile.TemporaryDirectory() as tds:
            rc, _out = _run_bin(mirrepo, "caprows_mir", Path(tds))
        assert rc == 0, f"自举镜像：c1 的 guard 读到了 c0 的行（rc={rc}）"
    finally:
        llrepo.unlink(missing_ok=True)
        mirrepo.unlink(missing_ok=True)
    print("      两个有状态能力各占一整行：两份链接器的产物都跑通")


@test
def test_a_nested_array_gep_steps_by_the_element_type():
    """`#1830`：嵌套数组的 `[i32 0, i32 1]` 该落在第二行（67），不是第二个字节（66）。"""
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    mir = _mirror()
    llrepo = ROOT / "loment" / "build" / "_nested_gep.ll"
    mirrepo = ROOT / "loment" / "build" / "_nested_gep_mirror.elf"
    try:
        blob, _info = lomelf.compile_ll(_NESTED_GEP_IR)
        with tempfile.TemporaryDirectory() as tds:
            td = Path(tds)
            nat = td / "nested.native"
            nat.write_bytes(blob)
            rc, _out = _run_bin(nat, "nested_ref", td)
        assert rc == 67, f"参考链接器：期望 67（'C'），得到 {rc}"
        llrepo.write_text(_NESTED_GEP_IR, encoding="utf-8", newline="\n")
        rc, err = _mirror_run(mir, "loment/build/_nested_gep.ll",
                              "loment/build/_nested_gep_mirror.elf")
        assert rc == 0, f"镜像退出 {rc}: {err[-200:]}"
        with tempfile.TemporaryDirectory() as tds:
            rc, _out = _run_bin(mirrepo, "nested_mir", Path(tds))
        assert rc == 67, f"自举镜像：期望 67，得到 {rc}"
    finally:
        llrepo.unlink(missing_ok=True)
        mirrepo.unlink(missing_ok=True)
    print("      嵌套数组 GEP：首下标按 pointee 步进（两份链接器都得到 67）")


@test
def test_mirror_fault_report_matches_reference():
    """`--fault-report`（`docs/367` stage 2）：镜像的产物与参考**逐字节相同**。

    这比"报告形状一样"更强：四张表（站点 / 函数区间 / 块名 / 名字池）都是**发射后
    回填**的，任何一个地址差一个字节都说明两边对"哪条指令是站点"或"哪个块属于哪一段"
    的判断分叉了。两个入口各一份 —— `_start` 与 `main`（后者在 stage 1 里发的是
    `call i32 @main`，少了括号，`fn main` 的产物根本编不出来；`loment_segv_test` 判据 I
    在参考侧钉住它）。
    """
    if not (_clang() and _wsl()):
        print("      SKIP: 无 clang/WSL")
        return
    mir = _mirror()
    cases = {
        "start": """define i32 @_start() {
entry:
  %p = alloca i32
  store i32 7, ptr %p
  %v = load i32, ptr %p
  ret i32 %v
}
""",
        "main": """define i32 @main() {
entry:
  %p = alloca i32
  store i32 7, ptr %p
  %v = load i32, ptr %p
  ret i32 %v
}
""",
    }
    for name, ir in cases.items():
        llrepo = ROOT / "loment" / "build" / f"_fault_twin_{name}.ll"
        elfrepo = ROOT / "loment" / "build" / f"_fault_twin_{name}.elf"
        try:
            ref, _meta = lomelf.compile_ll(ir, fault_report=True)
            llrepo.write_text(ir, encoding="utf-8", newline="\n")
            rc, err = _mirror_run(mir, f"loment/build/_fault_twin_{name}.ll",
                                  f"loment/build/_fault_twin_{name}.elf",
                                  flags=" --fault-report")
            assert rc == 0, f"{name}: 镜像退出 {rc}: {err[-300:]}"
            got = elfrepo.read_bytes()
        finally:
            llrepo.unlink(missing_ok=True)
            elfrepo.unlink(missing_ok=True)
        assert got == ref, (name, len(got), len(ref))
    # 可恢复故障（`docs/367` §4.3）：同一段运行期 + 新的 shim 尾巴，两边仍须逐字节同。
    heal_ir = """define i32 @_start() {
entry:
  %z = alloca i64
  store i64 65536, ptr %z
  %v = load i64, ptr %z
  %p = inttoptr i64 %v to ptr
  %x = load i32, ptr %p
  ret i32 9
}
"""
    llrepo = ROOT / "loment" / "build" / "_fault_twin_heal.ll"
    elfrepo = ROOT / "loment" / "build" / "_fault_twin_heal.elf"
    try:
        ref, _meta = lomelf.compile_ll(heal_ir, fault_heal=2)
        llrepo.write_text(heal_ir, encoding="utf-8", newline="\n")
        rc, err = _mirror_run(mir, "loment/build/_fault_twin_heal.ll",
                              "loment/build/_fault_twin_heal.elf",
                              flags=" --fault-heal 2")
        assert rc == 0, f"heal: 镜像退出 {rc}: {err[-300:]}"
        got = elfrepo.read_bytes()
    finally:
        llrepo.unlink(missing_ok=True)
        elfrepo.unlink(missing_ok=True)
    assert got == ref, ("heal", len(got), len(ref))
    print("      --fault-report / --fault-heal：镜像与参考逐字节相同")


def main() -> int:
    return loment_suite.run(TESTS, "loment_elf_test")


if __name__ == "__main__":
    sys.exit(main())
