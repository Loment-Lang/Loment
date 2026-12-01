#!/usr/bin/env python3
"""lvm_twin_test.py — LVM 自举镜像的**孪生判据**（`docs/243` §5）。

**同一份 `.ll` 喂两个实现** —— `tools/lvm.py`（参考，进程内跑）与
`loment/tools/lvm.lomt`（自举镜像，**走种子自举链**编成 ELF 后跑）—— 比
**stdout 的字节 + 退出码**。

与 `loment_elf_test` 里那对 `lomelf`/`lomelf.lomt` 是**两种活**：那一格比产出的 ELF
**逐字节**，这一格比**跑出来的行为**。它同时也是"自举链把 `lvm.lomt` 编得对不对"的
判据 —— 镜像的输入是**另一个程序**，任何一处编错都会从行为上露出来。

⚠ **孪生判据只证"两边一致"，不证"对"**（`docs/158`、以及那条记忆）。"这一份产物本身
对不对"由 `tools/lvm_test.py` 管 —— 它比的是 **原生产物**。

链条里 clang 只出现在"种子 → stage1"一步（genesis，`docs/167` §5 记账）。没有 clang
就 SKIP：这条判据在**没有 clang 的机器上不成立**，但它也**不假装成立**。

用法: python tools/lvm_twin_test.py
"""

from __future__ import annotations

import contextlib
import io
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import loment_suite  # noqa: E402
import lomentc  # noqa: E402
import lvm  # noqa: E402
import loment_elf_test as ELF  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


#: `#371`: 能不能跑 Linux ELF 取决于**平台** —— Linux 上原生跑, Windows 上经 WSL。
#: 写法上是个**前缀**（`[*_WSLCMD, "bash", "-lc", …]`），所以各调用点不必知道细节。
_WSLCMD = [] if sys.platform.startswith("linux") else ["wsl", "-e"]



#: 语料**复用 `loment_elf_test.CORPUS`，不另抄一份** —— 抄了必然漂。
#: `lvm_test.VM_KNOWN_GAPS` 从 2026-11-22 起是空的（表外的号回 `-ENOSYS`，`docs/311`
#: §4.2），所以这一格比的是**整份语料**，没有"参考跑不了、于是自动出局"的条目。
CORPUS = ELF.CORPUS

#: **棘轮**：参考跑得了、而镜像跑不了或对不上的那些。**只许变短** ——
#: 每条都要写清"为什么"，哪天它跑通了这条判据会红，逼着把条目删掉。今天是**空的**。
TWIN_GAPS: dict[str, str] = {}

_MIRROR: Path | None = None
_MIRROR_TD: tempfile.TemporaryDirectory | None = None


def _clang() -> str | None:
    return ELF._clang()


def _wsl() -> bool:
    if sys.platform != "win32":
        return False
    return shutil.which("wsl") is not None


def _build(seq: list[list[str]], timeout: int = 900) -> subprocess.CompletedProcess:
    return subprocess.run(seq, capture_output=True, timeout=timeout, shell=False)


def _mirror() -> Path:
    """`loment/tools/lvm.lomt` 的产物 —— **能替用户干活的那份**解释器。

    种子 ->(clang 一次)-> stage1 ->(自举, 无 Python 无 clang)-> 镜像。
    整条链**只跑一次**并在本进程内缓存（三段自举编译每次一分多钟, 几条判据各建一遍是纯浪费）。

    ⚠ **链接那一步也在宿主上用同一个 clang**（`--target` 出 Linux ELF）—— 别指望 WSL 里
    也有 clang：本机就是这样（宿主有 `C:\Program Files\LLVM`, WSL 里 `clang: command not found`）。
    """
    global _MIRROR, _MIRROR_TD
    if _MIRROR is not None:
        return _MIRROR
    clang = _clang()
    assert clang, "缺 clang"
    seed = ROOT / "loment" / "build" / "selfhost_driver.ll"
    assert seed.exists(), "缺自举种子 (loment/build/selfhost_driver.ll)"
    _MIRROR_TD = tempfile.TemporaryDirectory()
    td = Path(_MIRROR_TD.name)
    s1 = td / "stage1"
    r = _build([clang, "--target=x86_64-unknown-linux-gnu", "-nostdlib", "-ffreestanding",
                "-static", "-fuse-ld=lld", "-o", str(s1), str(seed)])
    assert r.returncode == 0, f"种子编不出来: {r.stderr[-300:]!r}"

    if sys.platform == "win32":
        binn = f"/tmp/lvm_s1_{os.getpid()}.bin"
        # 二进制先拷进 WSL 自己的文件系统：`/mnt/d` 上就地覆盖后 WSL 会**拿旧的**，
        # 症状是"改了源码但跑的是上一版"，而且不报任何错。
        rr = _build([*_WSLCMD, "bash", "-lc",
                     f"rm -f {binn}; cp {ELF._wsl_path(s1)} {binn}; chmod +x {binn}; "
                     f"cd {ELF._wsl_path(ROOT)} && timeout 900 {binn} loment/tools/lvm.lomt"])
    else:
        rr = _build([str(s1), "loment/tools/lvm.lomt"])
    assert rr.returncode == 0, f"stage1 编译镜像失败: {rr.stderr[-300:]!r}"
    mir_ll = td / "lvm.ll"
    mir_ll.write_bytes(rr.stdout)
    assert len(rr.stdout) > 100000, f"镜像 IR 太小 ({len(rr.stdout)}B)"

    mir = td / "lvm.bin"
    r2 = _build([clang, "--target=x86_64-unknown-linux-gnu", "-nostdlib", "-ffreestanding",
                 "-static", "-fno-pie", "-fuse-ld=lld", "-Wl,-e,_start",
                 str(mir_ll), "-o", str(mir)])
    assert r2.returncode == 0, f"镜像链接失败: {r2.stderr[-300:]!r}"
    _MIRROR = mir
    return mir


def _mirror_input_path(ll: Path) -> str:
    """镜像**看到的**输入路径 —— 与 `_run_mirror` 给它的那个实参**必须是同一个字符串**。

    这不是照抄一遍：`docs/243` §3.4 之下，这个字符串就是**被解释程序的 argv[0]**
    （镜像把它当"程序自己的名字"合成进 `/proc/self/cmdline`）。所以参考那侧也得**用
    这个名字**跑 —— 否则两边量到的根本不是同一个输入。
    """
    if sys.platform != "win32":
        return str(ll)
    return f"/tmp/lvm_twin_{os.getpid()}.ll"


def _run_mirror(mir: Path, ll: Path, prof: Path | None = None,
                timeout: int = 180) -> tuple[int, bytes, bytes]:
    """跑镜像 -> `(退出码, stdout 字节, 剖面字节)`。**Linux 上直接跑；Windows 上借 WSL**。

    给了 `prof` 就把它作为第二个实参传进去（T1，`docs/247`），并把**剖面**也要回来 ——
    判据 E 比的就是那一段字节。

    ⚠ 两边都先把**二进制与输入**拷进自己的临时区：`/mnt/d` 上就地覆盖后 WSL 会**拿旧的**
    （drvfs 有缓存），症状是"改了源码但跑的是上一版"，而且**不报任何错**。

    ⚠ 递给镜像的那个输入路径**就是被解释程序的 argv[0]**（`docs/243` §3.4），所以它与
    `_mirror_input_path` **必须一致** —— 改了这里那句 `{tag}.ll` 就要改那边。
    """
    if sys.platform != "win32":
        args = [str(mir), str(ll)] + ([str(prof)] if prof is not None else [])
        r = subprocess.run(args, capture_output=True, timeout=timeout, shell=False)
        p = prof.read_bytes() if prof is not None and prof.exists() else b""
        return r.returncode, r.stdout, p
    tag = f"/tmp/lvm_twin_{os.getpid()}"
    # ⚠ 落回 Windows 的那两个文件**也要按 pid 分开**：WSL 里的 `{tag}.out` 是每进程的，
    # 而 `%TEMP%\lvm_twin_out.bin` 不是 —— 本机同时跑两份判据时，一份会把另一份**刚取回
    # 的字节**覆盖掉，症状是某份语料"镜像打印了另一个程序的输出"。
    outp = Path(tempfile.gettempdir()) / f"lvm_twin_out_{os.getpid()}.bin"
    pout = Path(tempfile.gettempdir()) / f"lvm_twin_prof_{os.getpid()}.bin"
    arg2 = f"{tag}.prof" if prof is not None else ""
    script = (f"rm -f {tag}.bin {tag}.ll {tag}.out {tag}.prof; "
              f"cp {ELF._wsl_path(mir)} {tag}.bin && cp {ELF._wsl_path(ll)} {tag}.ll && "
              f"chmod +x {tag}.bin && cd /tmp && "
              f"timeout {timeout} {tag}.bin {tag}.ll {arg2} > {tag}.out 2>/dev/null; echo -n $?")
    r = subprocess.run([*_WSLCMD, "bash", "-lc", script],
                       capture_output=True, timeout=timeout + 180, shell=False)
    got = _build([*_WSLCMD, "bash", "-lc", f"base64 -w0 {tag}.out"])
    import base64  # noqa: PLC0415
    outp.write_bytes(base64.b64decode(got.stdout))
    p = b""
    if prof is not None:
        g2 = _build([*_WSLCMD, "bash", "-lc", f"base64 -w0 {tag}.prof 2>/dev/null || true"])
        if g2.stdout.strip():
            p = base64.b64decode(g2.stdout)
            pout.write_bytes(p)
    try:
        rc = int(r.stdout.decode().strip())
    except ValueError:
        rc = -1
    return rc, outp.read_bytes(), p


def _run_mirror_stderr(mir: Path, arg: str, timeout: int = 180) -> tuple[int, str]:
    """跑镜像一次，把 **stderr** 要回来（`_run_mirror` 只收 stdout + 剖面）。

    `arg` 是**镜像看到的那个字符串** —— Windows 上它必须是 WSL 里真存在（或真不存在）
    的路径，所以由调用方先备好（见下面那条判据）。被解释程序那侧它就是 `argv[0]`
    （`docs/243` §3.4）；这条判据比的是**报文**，名字只求两边一致。
    """
    if sys.platform != "win32":
        r = subprocess.run([str(mir), arg], capture_output=True, timeout=timeout,
                           shell=False)
        return r.returncode, r.stderr.decode("utf-8", "replace")
    tag = f"/tmp/lvm_twin_err_{os.getpid()}"
    script = (f"rm -f {tag}.bin {tag}.err && cp {ELF._wsl_path(mir)} {tag}.bin && "
              f"chmod +x {tag}.bin && cd /tmp && timeout {timeout} {tag}.bin "
              f"{shlex.quote(arg)} > /dev/null 2>{tag}.err; echo -n $?")
    r = subprocess.run([*_WSLCMD, "bash", "-lc", script], capture_output=True,
                       timeout=timeout + 180, shell=False)
    try:
        rc = int(r.stdout.decode().strip())
    except ValueError:
        rc = -1
    b = subprocess.run([*_WSLCMD, "bash", "-lc", f"base64 -w0 {tag}.err 2>/dev/null || true"],
                       capture_output=True, timeout=120, shell=False)
    import base64  # noqa: PLC0415
    err = base64.b64decode(b.stdout).decode("utf-8", "replace") if b.stdout.strip() else ""
    return rc, err


def test_a_zero_byte_input_is_empty_not_unreadable() -> None:
    """issue #718: **0 字节**是一个合法的长度，不是"读不了输入"。

    `read_file` 原先把"打不开"与"读到 0 字节"都回成 `0`，于是空 IR 文件被报成
    「读不了输入」—— 它**读得了**，只是里面没有 `_start`。同一条路径上 T0/T2 一直报对
    （"这份 IR 里没有 `_start`"），差别只在这句判断。

    两面都钉：**空文件**说得出"没有 `_start`"、**缺文件**仍说"读不了输入" —— 修的是把
    两者分开，不是把报错换成另一句。参考实现（`tools/lvm.py`）在同一份输入上给的是同一
    句话，这里一并对齐，免得"孪生一致"变成"两边一起换了个说法"。
    """
    if not (_clang() and (sys.platform != "win32" or _wsl())):
        print("      SKIP: 没有 clang（这条判据要它把种子编成 stage1）")
        return
    import io  # noqa: PLC0415
    mir = _mirror()
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        if sys.platform == "win32":
            tag = f"/tmp/lvm_twin_zero_{os.getpid()}"
            empty_arg, missing_arg = f"{tag}.ll", f"{tag}.missing.ll"
            subprocess.run([*_WSLCMD, "bash", "-lc",
                            f": > {empty_arg} && rm -f {missing_arg}"],
                           capture_output=True, timeout=60, shell=False)
        else:
            empty = td / "empty.ll"
            empty.write_text("", encoding="utf-8", newline="\n")
            empty_arg, missing_arg = str(empty), str(td / "no-such.ll")

        rc, err = _run_mirror_stderr(mir, empty_arg)
        assert rc == 2, f"空 IR 应当退 2（LVM 的失败码）, 得到 {rc}: {err[-300:]}"
        assert "没有 `_start`" in err, f"空文件没有说成「没有 _start」: {err[-300:]!r}"
        assert "读不了输入" not in err, f"空文件仍被说成读不了（#718）: {err[-300:]!r}"

        rc, err = _run_mirror_stderr(mir, missing_arg)
        assert rc == 2, f"缺文件应当退 2, 得到 {rc}: {err[-300:]}"
        assert "读不了输入" in err, f"缺文件不再说「读不了」: {err[-300:]!r}"
        assert "没有 `_start`" not in err, f"缺文件被说成空文件: {err[-300:]!r}"

    try:
        lvm.run_ir("", io.BytesIO())
    except lvm.LvmError as e:
        assert "没有 `_start`" in str(e), f"参考实现的说法变了: {e}"
    else:
        raise AssertionError("参考实现对空 IR 没有报错 —— 那这本就不该走到这里")


def _ref_ir(src: Path, td: Path) -> Path:
    mod = lomentc.load(src)
    deps = lomentc.resolve_deps(mod, ROOT, src.parent, entry=src)
    errs = lomentc.check(mod, deps=deps)
    assert not errs, f"{src.name} 自己检查不过: {errs[:2]}"
    ll = td / (src.stem + ".ll")
    # ⚠ `newline="\n"`：本机 `write_text` 会写成 CRLF，而镜像的行解析按**行尾**判块边界。
    with ll.open("w", encoding="utf-8", newline="\n") as f:
        f.write(lomentc.emit_llvm(mod, ROOT, deps))
    return ll


def test_twin_matches_reference() -> None:
    """判 A：同一份 IR，参考与自举镜像各跑一遍，比 stdout 字节 + 退出码。"""
    if not (_clang() and (sys.platform != "win32" or _wsl())):
        print("      SKIP: 没有 clang（这条判据要它把种子编成 stage1）")
        return
    import io  # noqa: PLC0415
    mir = _mirror()
    ran, gap, out_of_reach = [], [], []
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        for rel in CORPUS:
            src = ROOT / rel
            ll = _ref_ir(src, td)
            buf = io.BytesIO()
            prof = lvm.Profile()
            try:
                ref = (lvm.run_ir(ll.read_text(encoding="utf-8"), buf, prof,
                                  [_mirror_input_path(ll)]), buf.getvalue())
            except Exception as e:  # noqa: BLE001
                # 参考自己跑不了 —— 出局，不是缺口（`lvm_test.py` 那张棘轮管它）。
                out_of_reach.append((src.stem, str(e)[:56]))
                continue
            pfile = td / f"{src.stem}.prof"
            rc, out, pmir = _run_mirror(mir, ll, pfile)
            if (ref[0], ref[1]) != (rc, out):
                gap.append((src.stem, f"两边对不上: 参考 rc={ref[0]} {ref[1][:40]!r} / "
                                      f"镜像 rc={rc} {out[:40]!r}"))
                continue
            # **判 E（T1）**：剖面逐字节。这是 VM 第一件**两边能直接比字节**的产物 ——
            # 在此之前，孪生只能比行为（两边跑的是同一份 IR，中间产物没有可比性）。
            pref = prof.text().encode("utf-8")
            if pref != pmir:
                a = pref.decode().split("\n")
                b = pmir.decode("utf-8", "replace").split("\n")
                k = next((i for i in range(max(len(a), len(b))) if a[i:i + 1] != b[i:i + 1]), -1)
                gap.append((src.stem, f"剖面不同 @第 {k} 行: 参考 {a[k:k + 1]} / 镜像 {b[k:k + 1]}"))
                continue
            ran.append(src.stem)
    # **棘轮**（两个方向都判）：没登记的分歧 ⇒ 红；登记了却**跑通了** ⇒ 也红。
    unregistered = [f"{s}: {w}" for s, w in gap if s not in TWIN_GAPS]
    assert not unregistered, ("这两条路对不上，而它们**没有登记**在 TWIN_GAPS 里：\n  "
                              + "\n  ".join(unregistered))
    for stem, why in TWIN_GAPS.items():
        assert any(s == stem for s, _ in gap), (
            f"{stem}: 登记在 TWIN_GAPS 里，但它**已经对上了** —— 请删掉那条登记（{why[:60]}…）")
    print(f"      两边逐字节相同（stdout + rc + **剖面**）: {len(ran)}/{len(ran)}"
          f"（{', '.join(ran)}）")
    if gap:
        print(f"      已知缺口（棘轮，只许变短）: {', '.join(s for s, _ in gap)}")
    if out_of_reach:
        print(f"      目标之外（参考实现自己也跑不了）: {', '.join(s for s, _ in out_of_reach)}")
    assert ran, "一份都没跑成 —— 判据没测到东西"


def test_corpus_is_the_elf_corpus() -> None:
    """语料是**同一份对象**，不是抄的第二份清单（抄了必然漂）。"""
    assert CORPUS is ELF.CORPUS, "语料被抄成第二份了"
    assert any(r.endswith("tour.lomt") for r in CORPUS), CORPUS


def test_usage_is_refused() -> None:
    """CLI：没有实参 ⇒ rc=2 且点名用法；读不了输入 ⇒ rc=2。"""
    if not (_clang() and (sys.platform != "win32" or _wsl())):
        print("      SKIP: 没有 clang")
        return
    mir = _mirror()
    if sys.platform != "win32":
        r = subprocess.run([str(mir)], capture_output=True, timeout=60, shell=False)
        assert r.returncode == 2, r.returncode
    else:
        tag = f"/tmp/lvm_use_{os.getpid()}"
        script = (f"rm -f {tag}.bin; cp {ELF._wsl_path(mir)} {tag}.bin && chmod +x {tag}.bin && "
                  f"cd /tmp && ./{os.path.basename(tag)}.bin > /dev/null 2>&1; echo -n $?")
        r = subprocess.run([*_WSLCMD, "bash", "-lc", script],
                           capture_output=True, timeout=180, shell=False)
        assert r.stdout.decode().strip() == "2", r.stdout
    with tempfile.TemporaryDirectory() as tds:
        missing = Path(tds) / "nope.ll"
        missing.write_text("", encoding="utf-8")
        rc, _o, _p = _run_mirror(mir, missing, timeout=60)
        assert rc == 2, f"空输入应当 rc=2，得到 {rc}"
    print("      没有实参 / 读不了输入 ⇒ 都是 rc=2")


def _ref_cli(ll: Path) -> tuple[int, bytes, bytes]:
    """参考实现走**真前门**（`lvm --ir`）—— 退出码与 stderr 由此才是 CLI 的产物，
    可以和镜像那侧逐字节比。"""
    import io  # noqa: PLC0415
    so = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", newline="\n", write_through=True)
    se = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", newline="\n", write_through=True)
    real = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = so, se
    try:
        rc = lvm.main(["--ir", str(ll)])
        so.flush()
        se.flush()
        return rc, so.buffer.getvalue(), se.buffer.getvalue()
    finally:
        sys.stdout, sys.stderr = real


def _run_mirror_full(mir: Path, ll: Path, timeout: int = 180) -> tuple[int, bytes, bytes]:
    """跑镜像 -> `(退出码, stdout, **stderr**)`。`_run_mirror` 不往回带 stderr，
    而这一条判据要比的正是那句错话。"""
    if sys.platform != "win32":
        r = subprocess.run([str(mir), str(ll)], capture_output=True,
                           timeout=timeout, shell=False)
        return r.returncode, r.stdout, r.stderr
    tag = f"/tmp/lvm_err_{os.getpid()}"
    script = (f"rm -f {tag}.bin {tag}.ll {tag}.out {tag}.err; "
              f"cp {ELF._wsl_path(mir)} {tag}.bin && cp {ELF._wsl_path(ll)} {tag}.ll && "
              f"chmod +x {tag}.bin && cd /tmp && "
              f"timeout {timeout} {tag}.bin {tag}.ll > {tag}.out 2> {tag}.err; echo -n $?")
    r = subprocess.run([*_WSLCMD, "bash", "-lc", script],
                       capture_output=True, timeout=timeout + 180, shell=False)
    import base64  # noqa: PLC0415
    out = _build([*_WSLCMD, "bash", "-lc",
                  f"base64 -w0 {tag}.out 2>/dev/null || true"]).stdout
    err = _build([*_WSLCMD, "bash", "-lc",
                  f"base64 -w0 {tag}.err 2>/dev/null || true"]).stdout
    try:
        rc = int(r.stdout.decode().strip())
    except ValueError:
        rc = -1
    return (rc,
            base64.b64decode(out) if out.strip() else b"",
            base64.b64decode(err) if err.strip() else b"")


#: 三份**报错**的 IR（issue #716 / #717）与一份**成功**的 IR（issue #715）。
#: 它们钉的是"同一份输入 -> 同一句诊断 / 同一个答案"，而不是"能跑"。
_PARITY_CASES = {
    "arity_few": """define void @f(i32 %a, i32 %b) {
entry:
  ret void
}
define i32 @_start() {
entry:
  call void @f(i32 1)
  ret i32 0
}
""",
    "arity_extra": """define void @f(i32 %a, i32 %b) {
entry:
  ret void
}
define i32 @_start() {
entry:
  call void @f(i32 1, i32 2, i32 %zzz)
  ret i32 0
}
""",
    "neg_shift": """define i32 @_start() {
entry:
  %q = shl i32 5, -1
  %r = trunc i32 %q to i32
  ret i32 %r
}
""",
    "dyn_gep": """define i32 @_start() {
entry:
  %p = alloca {i32,i32}
  %f1 = getelementptr {i32,i32}, ptr %p, i32 0, i32 1
  store i32 22, ptr %f1
  %i = add i32 1, 0
  %q = getelementptr {i32,i32}, ptr %p, i32 0, i32 %i
  %v = load i32, ptr %q
  %c = icmp eq i32 %v, 22
  br i1 %c, label %ok, label %bad
ok:
  ret i32 0
bad:
  unreachable
}
""",
}


def test_twin_error_parity() -> None:
    """判 F（issue #715 / #716 / #717）：同一份 IR 喂参考与镜像，**退出码 + stdout +
    stderr 逐字节相同**。

    这是孪生唯一能比"诊断"的一处：两边都是 `lvm: <一句话>` 再退 2。三种错以前各说各的
    （T0 容忍 / T2 另一句 / 镜像第三种），这条判据把它们钉成一个答案。
    动态下标的成功样例一并比 —— 它证明镜像那条路本来就能算，是参考的 T2 在拒。
    """
    if not (_clang() and (sys.platform != "win32" or _wsl())):
        print("      SKIP: 没有 clang（这条判据要它把种子编成 stage1）")
        return
    mir = _mirror()
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        for name, ir in _PARITY_CASES.items():
            ll = td / f"{name}.ll"
            with ll.open("w", encoding="utf-8", newline="\n") as f:
                f.write(ir)
            ref = _ref_cli(ll)
            got = _run_mirror_full(mir, ll)
            assert ref == got, (
                f"[{name}] 参考与镜像对不上：参考 rc={ref[0]} out={ref[1][:40]!r} "
                f"err={ref[2][:60]!r} / 镜像 rc={got[0]} out={got[1][:40]!r} "
                f"err={got[2][:60]!r}")
    print(f"      四份 IR 的退出码 / stdout / stderr 逐字节相同（{', '.join(_PARITY_CASES)}）")


# ---------------------------------------------------------------- sw_cap（docs/363）
#
# `docs/360` B7：两套解释器对**同一故障**给同一 code + site。自举侧没有 SSA 能力表
# （`VAL_REC` 只有 16 字节），所以它落的是**按地址**的那一半；三条探针钉住两边的
# 退出码与站点，合法语料钉住「加了检查，没加行为」。

_CAP_PROBES = {
    "cap_oob": """module cap_oob
choose runtime
fn _start() {
    let a: [u32; 4] = [1, 2, 3, 4];
    let i: u32 = 10;
    a[i] = 99;
    syscall4(60, a[0] as u64, 0, 0);
}
""",
    "cap_uaf": """module cap_uaf
choose runtime
use bytes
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
fn _start() {
    let p: ptr = alloc(16);
    store32(p, 0, 7);
    let slot: ptr = alloc(8);
    w64(slot, 0, p as u64);
    free(p);
    let q: ptr = r64(slot, 0) as ptr;
    let v: u32 = load32(q, 0);
    syscall4(60, v as u64, 0, 0);
}
""",
    "cap_heap_oob": """module cap_heap_oob
choose runtime
use bytes
fn _start() {
    let p: ptr = alloc(16);
    store32(p, 16, 99);
    syscall4(60, 0, 0, 0);
}
""",
}


def _ref_ir_text(text: str, name: str, td: Path) -> Path:
    src = td / f"{name}.lomt"
    src.write_text(text, encoding="utf-8", newline="\n")
    mod = lomentc.load(src)
    deps = lomentc.resolve_deps(mod, ROOT, src.parent, entry=src)
    errs = lomentc.check(mod, deps=deps)
    assert not errs, f"{name}: {errs[:2]}"
    ll = td / f"{name}.ll"
    with ll.open("w", encoding="utf-8", newline="\n") as f:
        f.write(lomentc.emit_llvm(mod, ROOT, deps))
    return ll


def _ref_cap(ll: Path, argv0: str) -> tuple[int, bytes, str]:
    import io as _io  # noqa: PLC0415
    buf, err = _io.BytesIO(), _io.StringIO()
    with contextlib.redirect_stderr(err):
        rc = lvm.run_ir(ll.read_text(encoding="utf-8"), buf, None, [argv0],
                        "t0", substrate="sw_cap")
    return rc, buf.getvalue(), err.getvalue()


def _run_mirror_args(mir: Path, ll: Path, extra: list[str],
                     timeout: int = 180, tag_extra: str = "") -> tuple[int, bytes, bytes]:
    """镜像 + 任意附加实参 -> `(rc, stdout, stderr)`。输入路径与 `_mirror_input_path` 同名。

    `tag_extra` 给 WSL 里的那份输入换个名字 —— 用来量"宿主 argv 与快照里的不同"
    （W5 的命令行那条判据）。同一内容、不同路径 ⇒ FNV 仍匹配。
    """
    args = " ".join(extra)
    if sys.platform != "win32":
        r = subprocess.run([str(mir), str(ll), *extra], capture_output=True,
                           timeout=timeout, shell=False)
        return r.returncode, r.stdout, r.stderr
    tag = f"/tmp/lvm_twin_{os.getpid()}{tag_extra}"
    script = (f"rm -f {tag}.bin {tag}.ll {tag}.out {tag}.err; "
              f"cp {ELF._wsl_path(mir)} {tag}.bin && cp {ELF._wsl_path(ll)} {tag}.ll && "
              f"chmod +x {tag}.bin && cd /tmp && "
              f"timeout {timeout} {tag}.bin {tag}.ll {args} > {tag}.out 2> {tag}.err; echo -n $?")
    r = subprocess.run([*_WSLCMD, "bash", "-lc", script],
                       capture_output=True, timeout=timeout + 180, shell=False)
    import base64  # noqa: PLC0415
    out = _build([*_WSLCMD, "bash", "-lc",
                  f"base64 -w0 {tag}.out 2>/dev/null || true"]).stdout
    err = _build([*_WSLCMD, "bash", "-lc",
                  f"base64 -w0 {tag}.err 2>/dev/null || true"]).stdout
    try:
        rc = int(r.stdout.decode().strip())
    except ValueError:
        rc = -1
    return (rc,
            base64.b64decode(out) if out.strip() else b"",
            base64.b64decode(err) if err.strip() else b"")


def _run_mirror_cap(mir: Path, ll: Path, timeout: int = 180) -> tuple[int, bytes, bytes]:
    return _run_mirror_args(mir, ll, ["sw_cap"], timeout)


def _snapshot_token(td: Path, name: str) -> str:
    """镜像**看得见**的快照路径（Windows 上在 WSL 的 `/tmp`，Linux 上就是临时目录）。"""
    if sys.platform != "win32":
        return str(td / name)
    snap = f"/tmp/lvm_cross_{os.getpid()}_{name}"
    subprocess.run([*_WSLCMD, "bash", "-lc", f"rm -f {snap}"],
                   capture_output=True, timeout=60, shell=False)
    return snap


def _snapshot_to_mirror(blob: bytes, snap: str) -> None:
    """参考侧的快照字节送到镜像能读的位置（Windows 上经宿主临时文件 + WSL 的 `cp`）。"""
    if sys.platform != "win32":
        Path(snap).write_bytes(blob)
        return
    host = Path(tempfile.gettempdir()) / f"lvm_cross_{os.getpid()}.snap"
    host.write_bytes(blob)
    subprocess.run([*_WSLCMD, "bash", "-lc",
                    f"cp {ELF._wsl_path(host)} {snap}"],
                   capture_output=True, timeout=120, shell=False)


def _snapshot_from_mirror(snap: str) -> bytes:
    if sys.platform != "win32":
        p = Path(snap)
        return p.read_bytes() if p.exists() else b""
    out = _build([*_WSLCMD, "bash", "-lc",
                  f"base64 -w0 {snap} 2>/dev/null || true"]).stdout
    import base64  # noqa: PLC0415
    return base64.b64decode(out) if out.strip() else b""


def _fault_line(err: str) -> str:
    line = next((x for x in err.splitlines() if x.startswith("lvm: F0")), "")
    return line.split(" (")[0]          # 码 + 站点；witness 文案两边可以不同


def test_cap_faults_match_reference() -> None:
    """判 I（B7）：越界 / 悬垂 / 堆越界 —— 两边的退出码与 `F0k + 站点` 相同。"""
    if not (_clang() and (sys.platform != "win32" or _wsl())):
        print("      SKIP: 没有 clang（这条判据要它把种子编成 stage1）")
        return
    mir = _mirror()
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        for name, text in _CAP_PROBES.items():
            ll = _ref_ir_text(text, name, td)
            rrc, _rout, rerr = _ref_cap(ll, "prog")
            mrc, _mout, merr = _run_mirror_cap(mir, ll)
            assert rrc == mrc, f"[{name}] 退出码不同：参考 {rrc} / 镜像 {mrc}"
            rl = _fault_line(rerr)
            ml = _fault_line(merr.decode("utf-8", "replace"))
            assert rl and ml, f"[{name}] 有一边没有故障行：参考 {rerr!r} / 镜像 {merr!r}"
            assert rl == ml, f"[{name}] 站点不同：参考 {rl!r} / 镜像 {ml!r}"
    print("      三条故障：两边的退出码与 `F0k + 站点` 逐字节同")


def test_cap_faults_render_details_on_both_sides() -> None:
    """判 O（`docs/366`）：同一个越界，两边的详细块**形状**都在；首行仍是故障行。"""
    if not (_clang() and (sys.platform != "win32" or _wsl())):
        print("      SKIP: 没有 clang")
        return
    mir = _mirror()
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        for name, text in list(_CAP_PROBES.items())[:1]:
            ll = _ref_ir_text(text, name, td)
            rrc, _rout, rerr = _ref_cap(ll, "prog")
            mrc, _mout, merr = _run_mirror_cap(mir, ll)
            assert rrc == mrc, f"[{name}] 退出码不同：参考 {rrc} / 镜像 {mrc}"
            for side, err in (("参考", rerr), ("镜像", merr.decode("utf-8", "replace"))):
                assert err.splitlines()[0].startswith("lvm: F0"), (side, err[:200])
                for want in ("error[F01]:", "  --> IR:", "这里访问", "= 事实：",
                             "= 站点：函数 ", "= 建议："):
                    assert want in err, (side, want, err[:300])
            assert "= 对象 #" in rerr or "最近的活对象" in rerr, rerr[:400]
            assert "= 对象 #" in merr.decode("utf-8", "replace") or \
                "最近的活对象" in merr.decode("utf-8", "replace"), merr[:400]
    print("      越界：两边都是首行 + Lomenterr 形状的详细块")


def test_cap_legal_programs_match() -> None:
    """判 J：合法语料在 `sw_cap` 下两边同答 —— 加了检查，没加行为。"""
    if not (_clang() and (sys.platform != "win32" or _wsl())):
        print("      SKIP: 没有 clang")
        return
    mir = _mirror()
    ran = 0
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        for rel in CORPUS:
            ll = _ref_ir(ROOT / rel, td)
            try:
                rrc, rout, _rerr = _ref_cap(ll, _mirror_input_path(ll))
            except Exception:  # noqa: BLE001
                continue                 # 参考自己跑不了（`lvm_test` 的棘轮管它）
            mrc, mout, merr = _run_mirror_cap(mir, ll)
            assert (rrc, rout) == (mrc, mout), (
                f"{rel}: 参考 rc={rrc} out={rout[:40]!r} / 镜像 rc={mrc} "
                f"out={mout[:40]!r} err={merr[-120:]!r}")
            ran += 1
    assert ran >= len(CORPUS) - 2, f"只跑成了 {ran} 份"
    print(f"      {ran} 份合法语料：sw_cap 下两边 stdout + rc 逐字节同")


_CKPT_PROG = """module cap_ckpt
choose runtime

fn add(a: u32, b: u32) -> u32 {
    return a + b;
}

fn _start() {
    print("A");
    let s: u32 = 0;
    let i: u32 = 0;
    while i < 10 {
        s = add(s, i);
        i = i + 1;
    }
    print("B");
    syscall4(60, s as u64, 0, 0);
}
"""


def test_checkpoint_matches_reference() -> None:
    """判 K：同一份 IR、同一个停点 —— 两边各自存/取，最后的 rc + stdout 相同。"""
    if not (_clang() and (sys.platform != "win32" or _wsl())):
        print("      SKIP: 没有 clang")
        return
    mir = _mirror()
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        ll = _ref_ir_text(_CKPT_PROG, "cap_ckpt", td)
        ir = ll.read_text(encoding="utf-8")

        base = io.BytesIO()
        base_rc = lvm.run_ir(ir, base, None, ["prog"], "t0")
        for at in (0, 40):
            b1, b2 = io.BytesIO(), io.BytesIO()
            _rc1, blob = lvm.run_checkpointed(ir, b1, "none", at, None, ["prog"])
            assert blob is not None, f"参考实现在 {at} 条指令处没有停"
            rc2, blob2 = lvm.run_checkpointed(ir, b2, "none", None, blob, ["prog"])
            assert blob2 is None
            ref = (rc2, b1.getvalue() + b2.getvalue())
            assert ref == (base_rc, base.getvalue()), (
                f"参考自己就不一致（at={at}）：{(base_rc, base.getvalue())} vs {ref}")

            snap = f"/tmp/lvm_ckpt_{os.getpid()}_{at}.snap"
            subprocess.run([*_WSLCMD, "bash", "-lc", f"rm -f {snap}"],
                           capture_output=True, timeout=60, shell=False)
            mrc1, mout1, merr1 = _run_mirror_args(
                mir, ll, [f"ckpt={at}", f"ckpt-out={snap}"])
            mrc2, mout2, merr2 = _run_mirror_args(mir, ll, [f"resume={snap}"])
            assert (mrc1, mrc2) == (0, ref[0]), (
                f"镜像存/取退出码不对（at={at}）：{mrc1}/{mrc2}（参考 {ref[0]}）"
                f" err1={merr1[-120:]!r} err2={merr2[-120:]!r}")
            assert mout1 + mout2 == ref[1], (
                f"镜像 stdout 不同（at={at}）：{mout1 + mout2!r} vs {ref[1]!r}")
    print("      停点 0 与 40：两边各自存/取，最后的 rc + stdout 相同")


def test_checkpoint_cross_reference_first() -> None:
    """判 L（`docs/365`）：参考存下的快照，**镜像**接着跑 —— 与一口气跑完同 rc + stdout。"""
    if not (_clang() and (sys.platform != "win32" or _wsl())):
        print("      SKIP: 没有 clang")
        return
    mir = _mirror()
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        ll = _ref_ir_text(_CKPT_PROG, "cross_ckpt", td)
        ir = ll.read_text(encoding="utf-8")
        base = io.BytesIO()
        base_rc = lvm.run_ir(ir, base, None, ["prog"], "t0")
        for at in (0, 40):
            pre = io.BytesIO()
            _prc, blob = lvm.run_checkpointed(ir, pre, "none", at, None, ["prog"])
            assert blob is not None, f"参考在 {at} 条指令处没有停"
            snap = _snapshot_token(td, f"ref_{at}.snap")
            _snapshot_to_mirror(blob, snap)
            mrc, mout, merr = _run_mirror_args(mir, ll, [f"resume={snap}"])
            got = pre.getvalue() + mout
            assert (mrc, got) == (base_rc, base.getvalue()), (
                f"参考→镜像（at={at}）：rc={mrc}（要 {base_rc}）"
                f" stdout={got!r}（要 {base.getvalue()!r}）err={merr[-160:]!r}")
    print("      停点 0 与 40：参考存 → 镜像恢复，rc + stdout 与一口气跑完相同")


def test_checkpoint_cross_mirror_first() -> None:
    """判 M（`docs/365`）：镜像存下的快照，**参考**接着跑 —— 同上一条的反方向。"""
    if not (_clang() and (sys.platform != "win32" or _wsl())):
        print("      SKIP: 没有 clang")
        return
    mir = _mirror()
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        ll = _ref_ir_text(_CKPT_PROG, "cross_ckpt", td)
        ir = ll.read_text(encoding="utf-8")
        base = io.BytesIO()
        base_rc = lvm.run_ir(ir, base, None, ["prog"], "t0")
        for at in (0, 40):
            snap = _snapshot_token(td, f"mir_{at}.snap")
            mrc1, mout1, merr1 = _run_mirror_args(
                mir, ll, [f"ckpt={at}", f"ckpt-out={snap}"])
            assert mrc1 == 0, (
                f"镜像在 {at} 处没有正常停（rc={mrc1}）：{merr1[-160:]!r}")
            blob = _snapshot_from_mirror(snap)
            assert blob, f"镜像没有写下快照：{snap}"
            post = io.BytesIO()
            rc2, _blob2 = lvm.run_checkpointed(ir, post, "none", None, blob, ["prog"])
            got = mout1 + post.getvalue()
            assert (rc2, got) == (base_rc, base.getvalue()), (
                f"镜像→参考（at={at}）：rc={rc2}（要 {base_rc}）"
                f" stdout={got!r}（要 {base.getvalue()!r}）")
    print("      停点 0 与 40：镜像存 → 参考恢复，rc + stdout 与一口气跑完相同")


_CMDLINE_PROG = """module w5_cmdline
choose runtime

fn _start() {
    let p: ptr = alloc(64);
    let at: i64 = (0 as i64) - (100 as i64);
    let fd: i64 = syscall4(257, at as u64, str_ptr("/proc/self/cmdline") as u64, 0 as u64);
    let n1: i64 = syscall4(0, fd as u64, p as u64, 8 as u64);
    let i: u32 = 0;
    while i < 20 {
        i = i + 1;
    }
    let n2: i64 = syscall4(0, fd as u64, (p as u64) + (8 as u64), 40 as u64);
    let n: u64 = (n1 + n2) as u64;
    syscall4(1, 1 as u64, p as u64, n);
    syscall4(3, fd as u64, 0 as u64, 0 as u64);
    syscall4(60, 0 as u64, 0 as u64, 0 as u64);
}
"""


def test_checkpoint_cross_carries_the_command_line() -> None:
    """判 N（W5，`docs/360` §4）：合成命令行的**字节与读游标**跨实现交接。

    两个方向各带一个"宿主 argv 与快照里不同"的陷阱：参考存的那份由镜像在**另一个
    路径名**下恢复；镜像存的那份由参考在**另一组 argv** 下恢复。只认宿主 argv 的实现
    会打印另一个名字 —— 快照里的那一份必须盖过它。
    """
    if not (_clang() and (sys.platform != "win32" or _wsl())):
        print("      SKIP: 没有 clang")
        return
    mir = _mirror()
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        ll = _ref_ir_text(_CMDLINE_PROG, "w5_cmdline", td)
        ir = ll.read_text(encoding="utf-8")
        argv0 = _mirror_input_path(ll)
        base = io.BytesIO()
        base_rc = lvm.run_ir(ir, base, None, [argv0], "t0")
        assert base_rc == 0 and base.getvalue().endswith(b"\0"), base.getvalue()
        ghost = td / "w5_ghost.ll"
        ghost.write_bytes(ll.read_bytes())
        for at in (0, 20, 40, 50):
            pre = io.BytesIO()
            _rc, blob = lvm.run_checkpointed(ir, pre, "none", at, None, [argv0])
            assert blob is not None, f"参考在 {at} 处没有停"
            snap = _snapshot_token(td, f"w5_ref_{at}.snap")
            _snapshot_to_mirror(blob, snap)
            mrc, mout, merr = _run_mirror_args(
                mir, ghost, [f"resume={snap}"], tag_extra=f"_g{at}")
            assert (mrc, pre.getvalue() + mout) == (base_rc, base.getvalue()), (
                f"参考→镜像（at={at}）：rc={mrc} out={pre.getvalue() + mout!r}"
                f"（要 {base.getvalue()!r}）err={merr[-160:]!r}")

            msnap = _snapshot_token(td, f"w5_mir_{at}.snap")
            mrc1, mout1, merr1 = _run_mirror_args(
                mir, ll, [f"ckpt={at}", f"ckpt-out={msnap}"])
            assert mrc1 == 0, f"镜像在 {at} 处没有停：{merr1[-160:]!r}"
            blob2 = _snapshot_from_mirror(msnap)
            post = io.BytesIO()
            rc2, _b = lvm.run_checkpointed(ir, post, "none", None, blob2,
                                           ["different-argv"])
            assert (rc2, mout1 + post.getvalue()) == (base_rc, base.getvalue()), (
                f"镜像→参考（at={at}）：rc={rc2} out={mout1 + post.getvalue()!r}"
                f"（要 {base.getvalue()!r}）")
    print("      停点 0/20/40/50：两边都按快照里的命令行与游标接着读")


#: `docs/368` dismemory 的孪生夹具：一份**真前端**的合法程序 + 五份**手写**的禁止操作。
#: 手写的那几份在 Loment 源里写不出来（`ptrtoint` / 跨体减法 / `inttoptr`）—— 那正是
#: 这一档要的；要证明边界拒绝它们，只能直接喂 IR。
_DIS_SRC = """module dis_twin
choose lvm_dismemory_true
choose runtime
use bytes

fn _start() {
    let a: [u32; 4] = [1, 2, 3, 4];
    let s: u32 = 0;
    let i: u32 = 0;
    while i < 4 {
        s = s + a[i];
        i = i + 1;
    }
    let p: ptr = alloc(16);
    store32(p, 0, s);
    let v: u32 = load32(p, 0);
    free(p);
    print("dis twin\n");
    print_num(v as i64);
    print("\n");
    let b: ptr = alloc(2);
    store8(b, 0, 65);
    let w: i64 = syscall4p(1, 1, b, 1);
    syscall4(60, v as u64, 0, 0);
}
"""

_DIS_FAULTS = {
    "oob": """; loment-memory: dismemory
@x = global [4 x i8] zeroinitializer
define void @_start() {
entry:
  %q = getelementptr [4 x i8], ptr @x, i64 0, i64 4
  %v = load i8, ptr %q
  ret void
}
""",
    "pti": """; loment-memory: dismemory
@x = global [4 x i8] zeroinitializer
define void @_start() {
entry:
  %n = ptrtoint ptr @x to i64
  ret void
}
""",
    "cross": """; loment-memory: dismemory
@x = global [4 x i8] zeroinitializer
@y = global [4 x i8] zeroinitializer
define void @_start() {
entry:
  %d = sub i64 @x, @y
  ret void
}
""",
    "dang": """; loment-memory: dismemory
define ptr @mk() {
entry:
  %p = alloca [4 x i8]
  ret ptr %p
}
define void @_start() {
entry:
  %p = call ptr @mk()
  store i8 1, ptr %p
  ret void
}
""",
    "null": """; loment-memory: dismemory
define void @_start() {
entry:
  %v = load i8, ptr null
  ret void
}
""",
}


def test_dismemory_matches_reference() -> None:
    """判 L（`docs/368`）：没有地址那一档的孪生 —— 合法程序的 rc/stdout + 故障的码/站点。

    详细块的**文案可以不同**（`docs/366` §5.3：两边不主张逐字节同文），但 `lvm: F0k`
    的码与 `函数:块#序号` 必须同 —— 那是"两边死在同一处"的那句话。
    """
    if not (_clang() and (sys.platform != "win32" or _wsl())):
        print("      SKIP: 没有 clang/WSL（要它把种子编成 stage1）")
        return
    import contextlib  # noqa: PLC0415
    import io  # noqa: PLC0415
    mir = _mirror()
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        src = td / "dis.lomt"
        src.write_text(_DIS_SRC, encoding="utf-8", newline="\n")
        mod = lomentc.load(src)
        deps = lomentc.resolve_deps(mod, ROOT, td, entry=src)
        errs = lomentc.check(mod, deps=deps)
        assert not errs, errs[:2]
        ir = lomentc.emit_llvm(mod, ROOT, deps)
        ll = td / "dis.ll"
        ll.write_text(ir, encoding="utf-8", newline="\n")
        for k in (0, 1, 7):
            buf = io.BytesIO()
            ref_rc = lvm.run_ir(ir, buf, relocate_every=k)
            rc, out, err = _run_mirror_args(mir, ll, [f"relocate={k}"])
            assert ref_rc == 10, (ref_rc, k)
            assert (rc, out) == (ref_rc, buf.getvalue()), (
                k, rc, ref_rc, out[:80], buf.getvalue()[:80], err[-300:])
        for name, body in _DIS_FAULTS.items():
            p = td / f"{name}.ll"
            p.write_text(body, encoding="utf-8", newline="\n")
            e = io.StringIO()
            with contextlib.redirect_stderr(e):
                ref_rc = lvm.run_ir(body, io.BytesIO())
            rc, _out, err = _run_mirror_args(mir, p, [])
            merr = err.decode("utf-8", "replace")
            assert rc == ref_rc, (name, rc, ref_rc, merr[-300:])
            assert _fault_line(e.getvalue()) == _fault_line(merr), (
                name, e.getvalue()[:200], merr[:200])
        # 判 O（`docs/375` §2.4）：摆法在 guest 看来不存在 —— 参考与镜像都要同答。
        for sh in (1, 7):
            buf = io.BytesIO()
            ref_rc = lvm.run_ir(ir, buf, shuffle=sh)
            rc, out, err = _run_mirror_args(mir, ll, [f"shuffle={sh}"])
            assert ref_rc == 10, (ref_rc, sh)
            assert (rc, out) == (ref_rc, buf.getvalue()), (
                sh, rc, ref_rc, out[:80], buf.getvalue()[:80], err[-300:])
        body = _DIS_FAULTS["oob"]
        p = td / "oob_sh.ll"
        p.write_text(body, encoding="utf-8", newline="\n")
        for sh in (1, 7):
            e = io.StringIO()
            with contextlib.redirect_stderr(e):
                ref_rc = lvm.run_ir(body, io.BytesIO(), shuffle=sh)
            rc, _out, err = _run_mirror_args(mir, p, [f"shuffle={sh}"])
            merr = err.decode("utf-8", "replace")
            assert rc == ref_rc, (sh, rc, ref_rc, merr[-200:])
            assert _fault_line(e.getvalue()) == _fault_line(merr), (
                sh, e.getvalue()[:200], merr[:200])
    print("      dismemory：合法程序 K=0/1/7 同答；五条故障的码 + 站点两边同；"
          "shuffle=1/7 也同答")



def test_dismemory_checkpoint_matches_on_both_sides() -> None:
    """判 O2（`docs/375` §2.5）：dismemory 的快照**每边各自**存/取，答案与一口气相同。

    这一段的格式不是共同格式：参考的帧是**体**、镜像是**密排区**（两边在这一点上
    本来就不同，`docs/375` §2.3 写明了）。所以这里只主张"同一侧能续跑、两侧同答"，
    **不主张**参考的快照能被镜像恢复 —— 跨实现的 dismemory 快照今天不在命题里。
    """
    if not (_clang() and (sys.platform != "win32" or _wsl())):
        print("      SKIP: 没有 clang")
        return
    mir = _mirror()
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        ll = _ref_ir_text(_DIS_SRC, "dis_ckpt", td)
        ir = ll.read_text(encoding="utf-8")
        base = io.BytesIO()
        base_rc = lvm.run_ir(ir, base, None, ["prog"], "t0")
        mrc0, mout0, merr0 = _run_mirror_args(mir, ll, [])
        assert (mrc0, mout0) == (base_rc, base.getvalue()), (
            "镜像一口气跑就不同答", mrc0, mout0, base_rc, base.getvalue(),
            merr0[-200:])
        for at in (0, 12, 30):
            b1, b2 = io.BytesIO(), io.BytesIO()
            _rc1, blob = lvm.run_checkpointed(ir, b1, "none", at, None, ["prog"])
            assert blob is not None, f"参考在 {at} 没有停"
            rc2, blob2 = lvm.run_checkpointed(ir, b2, "none", None, blob, ["prog"])
            ref = (rc2, b1.getvalue() + b2.getvalue())
            assert ref == (base_rc, base.getvalue()), (
                f"参考自己不一致（at={at}）：{ref} vs {(base_rc, base.getvalue())}")
            snap = f"/tmp/lvm_dckpt_{os.getpid()}_{at}.snap"
            subprocess.run([*_WSLCMD, "bash", "-lc", f"rm -f {snap}"],
                           capture_output=True, timeout=60, shell=False)
            mrc1, mout1, merr1 = _run_mirror_args(
                mir, ll, [f"ckpt={at}", f"ckpt-out={snap}"])
            mrc2, mout2, merr2 = _run_mirror_args(mir, ll, [f"resume={snap}"])
            assert (mrc1, mrc2) == (0, base_rc), (
                f"镜像存/取退出码不对（at={at}）：{mrc1}/{mrc2}（参考 {base_rc}）"
                f" err1={merr1[-160:]!r} err2={merr2[-160:]!r}")
            assert mout1 + mout2 == base.getvalue(), (
                f"镜像 stdout 不同（at={at}）：{mout1 + mout2!r} vs {base.getvalue()!r}")
    print("      dismemory：参考与镜像各自存/取（at=0/12/30），rc/stdout 同答")

def test_sw_tag_checkpoint_keeps_the_tags() -> None:
    """判 M2（`docs/375` 的 S4）：镜像的 `sw_tag` 快照带上对象标签与每帧能力。

    合法程序停在中间再续跑，`rc` 不变；**悬垂**的程序从停点续跑后仍撞同一处
    F02 —— 标签/能力若没进快照，恢复后要么提前漏、要么晚到别处。
    """
    if not (_clang() and (sys.platform != "win32" or _wsl())):
        print("      SKIP: 没有 clang/WSL（要它把种子编成 stage1）")
        return
    mir = _mirror()
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        safe = _ref_ir_text(_TAG_SAFE, "tag_cp_safe", td)
        base = _run_mirror_args(mir, safe, ["sw_tag"])
        assert (base[0], base[1]) == (10, b""), (base[0], base[1], base[2][-160:])
        for at in (2, 6):
            snap = f"/tmp/lvm_tag_{os.getpid()}_{at}.snap"
            subprocess.run([*_WSLCMD, "bash", "-lc", f"rm -f {snap}"],
                           capture_output=True, timeout=60, shell=False)
            m1 = _run_mirror_args(mir, safe, ["sw_tag", f"ckpt={at}",
                                              f"ckpt-out={snap}"])
            m2 = _run_mirror_args(mir, safe, ["sw_tag", f"resume={snap}"])
            assert (m1[0], m2[0]) == (0, 10), (
                at, m1[0], m2[0], m1[2][-160:], m2[2][-160:])
            assert m1[1] + m2[1] == b"", (at, m1[1], m2[1])
        uaf = _ref_ir_text(_TAG_UAF, "tag_cp_uaf", td)
        one = _run_mirror_args(mir, uaf, ["sw_tag"])
        snap = f"/tmp/lvm_tag_u_{os.getpid()}.snap"
        subprocess.run([*_WSLCMD, "bash", "-lc", f"rm -f {snap}"],
                       capture_output=True, timeout=60, shell=False)
        m1 = _run_mirror_args(mir, uaf, ["sw_tag", "ckpt=1", f"ckpt-out={snap}"])
        m2 = _run_mirror_args(mir, uaf, ["sw_tag", f"resume={snap}"])
        assert m1[0] == 0 and m2[0] == one[0], (m1[0], m2[0], one[0])
        assert (_fault_line(m2[2].decode("utf-8", "replace"))
                == _fault_line(one[2].decode("utf-8", "replace"))), (
            one[2][-160:], m2[2][-160:])
    print("      sw_tag：at=2/6 续跑 rc 不变；悬垂从停点续跑仍撞同一处 F02")


#: 判 M 的夹具：合法程序 + 未复用悬垂 + 碰撞扫描（与 `lvm_cap_test` 判 H/I 同一形状，
#: 但这里的重点是**两边同答**，不是参考自己）。
_TAG_SAFE = """module tag_safe
choose runtime
use bytes

fn _start() {
    let a: [u32; 4] = [1, 2, 3, 4];
    let s: u32 = 0;
    let i: u32 = 0;
    while i < 4 {
        s = s + a[i];
        i = i + 1;
    }
    let p: ptr = alloc(16);
    store32(p, 0, s);
    let v: u32 = load32(p, 0);
    free(p);
    syscall4(60, v as u64, 0, 0);
}
"""

_TAG_UAF = """module tag_uaf
choose runtime
use bytes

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

fn _start() {
    let p: ptr = alloc(16);
    store32(p, 0, 7);
    let slot: ptr = alloc(8);
    w64(slot, 0, p as u64);
    free(p);
    let q: ptr = r64(slot, 0) as ptr;
    let v: u32 = load32(q, 0);
    syscall4(60, v as u64, 0, 0);
}
"""

_TAG_COLL = """module tag_coll
choose runtime
use bytes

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

fn _start() {
    let p: ptr = alloc(16);
    store32(p, 0, 7);
    let slot: ptr = alloc(8);
    w64(slot, 0, p as u64);
    let alias: ptr = r64(slot, 0) as ptr;
    free(alias);
    let k: u32 = 0;
    while k < @N@ {
        let q: ptr = alloc(16);
        free(q);
        k = k + 1;
    }
    let last: ptr = alloc(16);
    store32(last, 0, 9);
    let v: u32 = load32(p, 0);
    syscall4(60, v as u64, 0, 0);
}
"""


def _run_ref_tag(ir: str) -> tuple[int, bytes, str]:
    """参考侧跑一遍 `sw_tag`；stderr 单独要回来（故障行在里面）。"""
    out, err = io.BytesIO(), io.StringIO()
    with contextlib.redirect_stderr(err):
        rc = lvm.run_ir(ir, out, None, ["prog"], "t0", substrate="sw_tag")
    return rc, out.getvalue(), err.getvalue()


def test_sw_tag_matches_reference() -> None:
    """判 M（`docs/364` §2）：自举镜像也有 `sw_tag`，且与参考**同答**。

    4 位标签、确定性轮转、概率检测：合法程序两边都过；未复用的悬垂两边都是 F02；
    复用长度 N=0..16 扫一遍，两边在**同一个 N** 漏（标签碰撞）—— 那才是"模拟了 4 位"
    的证据，而不是"恰好都抓得住"。
    """
    if not (_clang() and (sys.platform != "win32" or _wsl())):
        print("      SKIP: 没有 clang/WSL（要它把种子编成 stage1）")
        return
    mir = _mirror()

    def build(name: str, body: str, td: Path) -> tuple[str, Path]:
        src = td / f"{name}.lomt"
        src.write_text(body, encoding="utf-8", newline="\n")
        mod = lomentc.load(src)
        deps = lomentc.resolve_deps(mod, ROOT, td, entry=src)
        errs = lomentc.check(mod, deps=deps)
        assert not errs, errs[:2]
        ir = lomentc.emit_llvm(mod, ROOT, deps)
        ll = td / f"{name}.ll"
        ll.write_text(ir, encoding="utf-8", newline="\n")
        return ir, ll

    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        ir, ll = build("tag_safe", _TAG_SAFE, td)
        ref_rc, ref_out, _e = _run_ref_tag(ir)
        rc, out, _err = _run_mirror_args(mir, ll, ["sw_tag"])
        assert (rc, out) == (ref_rc, ref_out) == (10, b""), (rc, ref_rc, out)
        ir, ll = build("tag_uaf", _TAG_UAF, td)
        ref_rc, ref_out, ref_err = _run_ref_tag(ir)
        rc, out, err = _run_mirror_args(mir, ll, ["sw_tag"])
        assert (rc, out) == (ref_rc, ref_out), (rc, ref_rc, out[:60])
        assert _fault_line(err.decode("utf-8", "replace")) == _fault_line(ref_err), (
            ref_err[:160], err[:160])
        passes = faults = 0
        for n in range(17):
            ir, ll = build(f"tag_coll_{n}", _TAG_COLL.replace("@N@", str(n)), td)
            ref_rc, ref_out, ref_err = _run_ref_tag(ir)
            rc, out, err = _run_mirror_args(mir, ll, ["sw_tag"])
            assert (rc, out) == (ref_rc, ref_out), (
                f"N={n}: rc {rc} vs {ref_rc}", n, out[:40], ref_out[:40])
            if ref_rc == 100 + lvm.FAULT_DANGLING:
                assert _fault_line(err.decode("utf-8", "replace")) == _fault_line(ref_err), (
                    n, ref_err[:120], err[:120])
                faults += 1
            else:
                passes += 1
        assert passes and faults, f"没有出现标签碰撞（过 {passes} / 故障 {faults}）"
    print(f"      sw_tag：合法同答、未复用悬垂同码同站点；N=0..16 里 "
          f"{faults} 抓 / {passes} 漏（两边同一批）")


#: `hw_cap` 判据 N 的夹具：合法程序与空指针故障各一份（`docs/384` §6 S2）。
_HW_PROBE = """define void @_start() {
entry:
  %p = alloca i64
  %q = add i64 1, 2
  store i64 %q, ptr %p
  %v = load i64, ptr %p
  %c = icmp eq i64 %v, 3
  br i1 %c, label %ok, label %bad
ok:
  ret void
bad:
  ret void
}
"""

_HW_NULL = """define void @_start() {
entry:
  %v = load i64, ptr null
  ret void
}
"""


def _sw_events(ir: str):
    """`sw_cap` 那一侧的事件流（参考实现）。"""
    import lvm_receipt  # noqa: PLC0415

    j = lvm_receipt.Journal()
    with contextlib.redirect_stderr(io.StringIO()):
        rc = lvm.run_ir(ir, io.BytesIO(), None, ["hw-probe"], "t0",
                        substrate="sw_cap", journal=j)
    if not j.closed:
        j.exit(0)
    return rc, j.events


def _hw_events(ir: str):
    """`hw_cap` 那一侧的事件流（第二实现，`tools/lvm_hw.py`）。"""
    import lvm_hw  # noqa: PLC0415
    import lvm_receipt  # noqa: PLC0415

    j = lvm_receipt.Journal()
    rc = lvm_hw.run_ir(ir, journal=j)
    if not j.closed:
        j.exit(0)
    return rc, j.events


def test_hw_cap_matches_reference_event_by_event() -> None:
    """判 N：同一份字节码，`sw_cap` / `dismemory` 与 `hw_cap` **逐事件同答**（`docs/384` §6 S2/S3）。

    不是 `rc + stdout` 相同 —— 那对"两个基质走了同一条路"不够。覆盖最小闭环 +
    S3 完整形状（GEP 路径 / 聚合 / 多函数跨帧退休 / `brk` / 堆悬垂 / 系统调用 I/O）
    以及一条常驻降级必红（吞掉检查必被事件流抓红）。
    """
    import lvm_dismemory_test as DT  # noqa: PLC0415
    import lvm_hw  # noqa: PLC0415
    import lvm_receipt  # noqa: PLC0415

    for name, ir in (("legal", _HW_PROBE), ("null", _HW_NULL)):
        sw_rc, sw_ev = _sw_events(ir)
        hw_rc, hw_ev = _hw_events(ir)
        assert sw_rc == hw_rc, (name, sw_rc, hw_rc)
        if lvm_receipt.canonical(sw_ev) != lvm_receipt.canonical(hw_ev):
            raise AssertionError(
                f"{name}: 事件流不同\n  sw={sw_ev}\n  hw={hw_ev}")

    # S3：深度 4 形状语料（GEP/聚合/切片/堆/print_num/str_num）逐事件同答
    s3_count = 0
    for name, body in DT._SHAPES.items():
        ir = DT._ir(
            DT._SHAPE_BASE.format(name=name, body=body)
            .replace("choose runtime", "choose runtime\nchoose lvm_dismemory_true")
        )
        j_ref, o_ref = lvm_receipt.Journal(), io.BytesIO()
        with contextlib.redirect_stderr(io.StringIO()):
            rc_ref = lvm.run_ir(ir, o_ref, None, ["hw-s3"], "t0", journal=j_ref)
        if not j_ref.closed:
            j_ref.exit(rc_ref)
        j_hw, o_hw = lvm_receipt.Journal(), io.BytesIO()
        rc_hw = lvm_hw.run_ir(ir, out=o_hw, argv=["hw-s3"], journal=j_hw)
        if not j_hw.closed:
            j_hw.exit(rc_hw)
        assert (rc_ref, o_ref.getvalue()) == (rc_hw, o_hw.getvalue()), (
            name, rc_ref, rc_hw, o_ref.getvalue(), o_hw.getvalue())
        assert lvm_receipt.canonical(j_ref.events) == lvm_receipt.canonical(j_hw.events), (
            f"S3 {name}: 事件流分歧")
        s3_count += 1

    # 常驻降级必红：吞掉 F03 检查后，孪生对拍必红
    class _SilentNull(lvm_hw.Machine):
        def load(self, ty, h):
            if h is None or h == 0:
                return 0
            return super().load(ty, h)

    sw_rc, sw_ev = _sw_events(_HW_NULL)
    j_bad = lvm_receipt.Journal()
    bad_rc = lvm_hw.run_ir(_HW_NULL, journal=j_bad, machine=_SilentNull())
    if not j_bad.closed:
        j_bad.exit(bad_rc)
    assert bad_rc != sw_rc or lvm_receipt.canonical(j_bad.events) != lvm_receipt.canonical(sw_ev), (
        "吞掉 F03 检查的降级机逃过了孪生判据")
    print(f"      legal + null + {s3_count} 份 S3 形状：rc/stdout/事件流逐字节同；降级必红")


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_")]



def main() -> int:
    return loment_suite.run(TESTS, "lvm_twin_test")


if __name__ == "__main__":
    sys.exit(main())
