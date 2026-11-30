#!/usr/bin/env python3
# loment_internet_test.py — Internet 标准库 (`lompi/store/internet/0.1.0/`) 的判据
#
# 这是 LibL 家族第三个包的判据, 口径与 `loment_libl_test.py` 一致: **对着真东西比**。
#   * ip / uri / http 的对照物是 CPython 标准库 (`ipaddress` / `urllib.parse` /
#     `http.client`) —— 真的实现, 不是我们手写的期望值;
#   * 端到端那条**真起一个 Python http.server**, 让库自己的 tcp+http 去连它 ——
#     打桩等于把被测的那一段换掉 (与 `loment_lompi_test._serve_registry` 同一理由);
#   * dns 那一层**没有真解析器可用** (工具链里就没有, docs/236), 所以它的线格式判据对的是
#     **按 RFC 1035 独立推出来的字节**, 文件里明写这一点, 不假装对过真解析器。
#
# 探针编成**本机原生**可执行文件 (参考编译器出 IR + 仓内 `lomelf` 链), 于是真发系统调用
# 也能跑 —— 自检那条 Loment->Rust 的路走不了 socket (那里的 syscall 是 Linux 的 asm)。
#
# 运行: python tools/loment_internet_test.py   (退出码 0 = 全绿)

from __future__ import annotations

import http.client
import http.server
import ipaddress
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import loment_suite  # noqa: E402
import lomentc  # noqa: E402
import lomelf  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "lompi" / "store" / "internet" / "0.1.0"
STD = ROOT / "lompi" / "store" / "std" / "0.1.0"
PROBE = ROOT / "loment" / "build" / "internet_probe.lomt"
IS_WIN = sys.platform == "win32"
MODULES = ("ip", "uri", "http", "dns", "sock", "tcp", "udp", "resolver")

TESTS: list[tuple[str, object]] = []


def test(fn):
    TESTS.append((fn.__name__, fn))
    return fn


# ---------------------------------------------------------------- 编 / 跑

def _prelude() -> str:
    """每个探针共用的头: 输出助手 (没有 printf, 十进制与十六进制自己写)。"""
    return """
fn w(s: str) -> u32 {
    return syscall4(1, 1, str_ptr(s) as u64, str_len(s) as u64) as u32;
}

fn wmem(p: ptr, o: u32, n: u32) -> u32 {
    return syscall4(1, 1, (p as u64) + o, n as u64) as u32;
}

fn wd(v: u32) -> u32 {
    let b: ptr = alloc(16);
    let n: u32 = 0;
    let x: u32 = v;
    if x == 0 {
        store8(b, 0, 48 as u8);
        n = 1;
    }
    while x > 0 {
        store8(b, n, (48 + x % 10) as u8);
        x = x / 10;
        n = n + 1;
    }
    let i: u32 = 0;
    while i < n / 2 {
        let lo: u8 = load8(b, i) as u8;
        store8(b, i, load8(b, n - 1 - i) as u8);
        store8(b, n - 1 - i, lo);
        i = i + 1;
    }
    return syscall4(1, 1, b as u64, n as u64) as u32;
}
"""


def _compile(src: str, name: str, td: Path) -> Path:
    """把探针编成**本机原生**可执行文件 (PE on Windows / ELF else), 返回它的路径。"""
    PROBE.parent.mkdir(parents=True, exist_ok=True)
    with PROBE.open("w", encoding="utf-8", newline="\n") as f:
        f.write(src)
    try:
        mod = lomentc.load(PROBE)
        deps = lomentc.resolve_deps(mod, ROOT, PROBE.parent, entry=PROBE)
        errs = lomentc.check(mod, deps=deps, _dep_pass=True)
        assert not errs, f"探针检查不过: {errs[:3]}"
        ll = lomentc.emit_llvm(mod, ROOT, deps)
    finally:
        PROBE.unlink(missing_ok=True)
    tool = lomelf.compile_pe if IS_WIN else lomelf.compile_ll
    raw = tool(ll)[0]
    exe = td / (name + (".exe" if IS_WIN else ".elf"))
    exe.write_bytes(raw)
    exe.chmod(0o755)
    return exe


def _run(exe: Path, timeout: int = 60) -> str:
    """跑探针, 返回 stdout。

    **按字节取回再手工解码**, 不用 `text=True` —— 那个默认做**通用换行转换**, 会把探针
    写出的 `\\r\\n` 悄悄变成 `\\n`。于是"逐字节比请求头"那条判据其实**没在比 CRLF**,
    在 Windows 上还能靠"两边一起被换行"侥幸过 (参考那份同样被转换)。这条是 CI 的 Linux
    上才现形的 —— 那边 CPython 的表和本地不是一版, 顺藤摸出来的。
    """
    r = subprocess.run([str(exe)], capture_output=True, shell=False, timeout=timeout)
    return r.stdout.decode("utf-8", "replace")


def _kv(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for ln in text.splitlines():
        if "|" in ln:
            k, v = ln.split("|", 1)
            out[k] = v
    return out


def _first_diff(got: str, want: str) -> str:
    g, w = got.splitlines(), want.splitlines()
    for i in range(max(len(g), len(w))):
        gl = g[i] if i < len(g) else "<无>"
        wl = w[i] if i < len(w) else "<无>"
        if gl != wl:
            return f"第 {i + 1} 行: 本库={gl!r} 参考={wl!r}"
    return ""


def _head(use: str) -> str:
    """探针的头: `module` 必须在文件最前 (Loment 的硬要求), 预置助手跟在它后面。"""
    return "\n".join(["module internet_probe", "choose runtime", use, ""]) + _prelude()


def _lit(s: str) -> str:
    """Loment 字符串字面量 —— 转义集只有 `\\n \\t \\" \\\\`, 所以只放 ASCII 可见字符。"""
    assert all(32 <= ord(c) < 127 and c not in '"\\' for c in s), f"字面量里有要转义的字符: {s!r}"
    return '"' + s + '"'


# ---------------------------------------------------------------- 结构

@test
def test_internet_modules_are_checkable():
    """每个模块**自己**必须是合法的 L1 单元 (不编可执行, 永远跑)。

    `_dep_pass=True` 的理由与 `loment_libl_test` 相同: 绕开 issue #246 那趟把"其余依赖
    整份"当符号表递下去的假报错。本判据只主张"这几个模块自己是合法单元"。
    """
    for name in MODULES:
        p = PKG / f"{name}.lomt"
        assert p.exists(), f"缺模块 {p}"
        mod = lomentc.load(p)
        deps = lomentc.resolve_deps(mod, ROOT, p.parent, entry=p)
        errs = lomentc.check(mod, deps=deps, _dep_pass=True)
        assert not errs, f"{p.name}: {errs[:2]}"
    assert (PKG / "internet.lomt").exists(), "缺包入口 internet.lomt"
    assert (PKG / "pkg.lomp").exists(), "缺 pkg.lomp"
    print(f"      {len(MODULES)} 个模块 + 入口 + pkg.lomp 都过检查")


@test
def test_internet_package_is_one_unit_without_name_collisions():
    """门面 (7 个模块进同一个单元) 不许有重名 —— 顶层名字是**平的**, 不做 mangling。"""
    entry = PKG / "internet.lomt"
    mod = lomentc.load(entry)
    deps = lomentc.resolve_deps(mod, ROOT, entry.parent, entry=entry)
    errs = lomentc.check(mod, deps=deps, _dep_pass=True)
    assert not errs, f"门面检查不过: {errs[:3]}"
    print(f"      门面 ({len(MODULES)} 个模块一个单元) 检查通过")


def _top_names(path: Path) -> set[str]:
    m = lomentc.load(path)
    out: set[str] = set()
    for group in (m.funcs, m.consts, m.structs, m.enums, m.traits, m.externs):
        for d in group:
            out.add(d.name)
    return out


@test
def test_internet_names_do_not_collide_with_std():
    """**internet 的顶层名字与 std 一个都不能撞。**

    这条钉住的是一条**隐性硬规则**: `resolve_name` 在包内模块层 (`store/<包>/<版本>/<名>.ext`)
    遇到**两处命中就直接报错** (lomentc 的 `_pkg_module_hits`), 而顶层名字在一个单元里是
    **平的**。所以两个包的同名顶层声明同时被 `use` 到时, 后果不是"后者覆盖前者", 是**编译
    错误** —— 在这条判据之前没有任何东西看着它。取了一个 std 已经用掉的内部前缀
    (例如 `u_`, 那是 `std/url.lomt` 的) 就会踩到。
    """
    mine: set[str] = set()
    for name in MODULES:
        mine |= _top_names(PKG / f"{name}.lomt")
    theirs: set[str] = set()
    for f in sorted(STD.glob("*.lomt")):
        theirs |= _top_names(f)
    # `Option` / `Result` 是**语言预置泛型**, 每个模块的名册里都有 —— 不是 std 声明的,
    # 所以先比掉它们 (否则这条判据对任何包都恒红)。
    builtin = {"Option", "Result"}
    clash = sorted((mine & theirs) - builtin)
    assert not clash, (
        f"internet 有 {len(clash)} 个顶层名字与 std 撞了: {clash[:8]} —— "
        "换掉公开前缀或内部前缀 (顶层名字在一个单元里是平的)")
    print(f"      internet {len(mine)} 个顶层名字与 std {len(theirs)} 个无一相撞")


# ---------------------------------------------------------------- ip 对 ipaddress

_IP_V4 = ["0.0.0.0", "1.2.3.4", "255.255.255.255", "255.1.0.9", "192.168.1.1",
          "127.0.0.1", "01.2.3.4", "1.2.3", "1.2.3.4.5", "256.1.1.1", "1.2.3.256",
          "1..2.3", "a.b.c.d", "1.2.3.04", "10.0.0.0", "", "1.2.3.4 "]
_IP_V6 = ["::", "::1", "1::", "2001:db8::1", "2001:0:0:1:0:0:0:1",
          "1:2:3:4:5:6:7:8", "::ffff:1.2.3.4", "1:2:3:4:5:6:1.2.3.4",
          "1::2::3", "1:2:3:4:5:6:7:8:9", "fe80::a:b:c:d", "2001:DB8::1",
          "0:0:0:0:0:0:0:0", "::ffff:0:0", "1:2:3:4:5:6:7",
          # #677: 点分四段只能落在最后 32 位 —— 压缩之前出现 `.` 一律拒。
          "1.2.3.4::", "1.2.3.4::1", "1.2.3.4:5::", "::1.2.3.4::",
          "1:2:3:4:5:6:1.2.3.4::", "1.2.3.4:1:2:3:4:5:6:7"]
_IN_NET = [("10.1.2.3", "10.0.0.0", 8), ("10.1.2.3", "10.1.0.0", 16),
           ("10.1.2.3", "10.1.2.0", 24), ("10.1.2.3", "11.0.0.0", 8),
           ("192.168.5.9", "192.168.0.0", 16), ("1.2.3.4", "0.0.0.0", 0),
           ("1.2.3.4", "0.0.0.0", 32)]


def _ip_probe() -> str:
    b = [_head("use ip")]
    b.append("""
fn rd32(p: ptr) -> u32 {
    return load8(p, 0) | (load8(p, 1) << 8) | (load8(p, 2) << 16) | (load8(p, 3) << 24);
}

fn pv4(s: str) -> u32 {
    let v: ptr = alloc(4);
    let ok: u32 = ip_v4_parse(str_ptr(s), 0, str_len(s), v);
    w(s);
    w("|");
    if ok == 0 { w("NO"); } else { wd(rd32(v)); }
    w("\\n");
    return 0;
}

fn pv6(s: str) -> u32 {
    let a: ptr = alloc(16);
    let buf: ptr = alloc(64);
    let ok: u32 = ip_v6_parse(str_ptr(s), 0, str_len(s), a);
    w(s);
    w("|");
    if ok == 0 { w("NO\\n"); return 0; }
    let n: u32 = ip_v6_fmt(buf, 0, a);
    wmem(buf, 0, n);
    w("\\n");
    return 0;
}

fn innet(s: str, net: u32, bits: u32) -> u32 {
    let v: ptr = alloc(4);
    let ok: u32 = ip_v4_parse(str_ptr(s), 0, str_len(s), v);
    let r: u32 = 0;
    if ok == 1 && ip_v4_in_net(rd32(v), net, bits) { r = 1; }
    w(s);
    w("|");
    wd(r);
    w("\\n");
    return 0;
}

fn _start() {
""")
    for s in _IP_V4:
        b.append(f"    pv4({_lit(s)});")
    for s in _IP_V6:
        b.append(f"    pv6({_lit(s)});")
    for a, net, bits in _IN_NET:
        b.append(f"    innet({_lit(a)}, {int(ipaddress.IPv4Address(net))}, {bits});")
    b.append("    syscall4(60, 0, 0, 0);")
    b.append("}")
    return "\n".join(b) + "\n"


#: **Python 3.12 是唯一一个把 IPv4 映射地址印成十六进制组的版本。** 3.11 / 3.13 / 3.14 都印
#: `::ffff:1.2.3.4`（RFC 5952 §5 建议的写法，也是本库的写法），只有 3.12 印 `::ffff:102:304`
#: —— 而 CI 的容器**正好**是 3.12（本机是 3.11、WSL 是 3.14，两边都绿，所以它只在 CI 现形）。
#: 处置与 `_SUPERSEDED` 同一套：**点名**容忍那一种渲染，而且**只在 `::ffff:0:0/96` 里** ——
#: 别的一律逐字节比。将来再有分歧，这条会红，那是该看见的信号。
def _v6_same_address(our_text: str, ref_text: str) -> bool:
    if our_text == ref_text:
        return True
    try:
        a = ipaddress.IPv6Address(our_text)
        b = ipaddress.IPv6Address(ref_text)
    except ValueError:
        return False
    return a == b and a in ipaddress.IPv6Network("::ffff:0:0/96")


@test
def test_ip_matches_python_ipaddress():
    """ip 的解析 / 格式化 / 网段归属与 CPython `ipaddress` 逐字节一致。"""
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        got = _run(_compile(_ip_probe(), "ip_probe", td))
    want: list[str] = []
    for s in _IP_V4:
        try:
            want.append(f"{s}|{int(ipaddress.IPv4Address(s))}")
        except ValueError:
            want.append(f"{s}|NO")
    v6_lo = len(want)
    for s in _IP_V6:
        try:
            want.append(f"{s}|{ipaddress.IPv6Address(s)}")
        except ValueError:
            want.append(f"{s}|NO")
    v6_hi = len(want)
    for a, net, bits in _IN_NET:
        n = ipaddress.IPv4Network(f"{net}/{bits}")
        want.append(f"{a}|{1 if ipaddress.IPv4Address(a) in n else 0}")
    g, w = got.splitlines(), want
    assert len(g) == len(w), f"探针打出的行数不对: 本库 {len(g)} / 参考 {len(w)}"
    tolerated = 0
    for i in range(len(w)):
        if g[i] == w[i]:
            continue
        our = g[i].split("|", 1)[1] if "|" in g[i] else g[i]
        ref = w[i].split("|", 1)[1] if "|" in w[i] else w[i]
        if v6_lo <= i < v6_hi and _v6_same_address(our, ref):
            tolerated += 1
            continue
        raise AssertionError(f"ip 与 ipaddress 不一致 @ 第 {i + 1} 行: 本库={g[i]!r} 参考={w[i]!r}")
    note = f"（其中 {tolerated} 项走 CPython 3.12 独有的 IPv4 映射渲染，已点名容忍）" if tolerated else ""
    print(f"      ip: {len(want)} 项与 CPython ipaddress 一致{note}")


# ---------------------------------------------------------------- uri 对 urllib

_URI = ["http://user@host:8080/a/b?q=1#f", "http://a/b/c/d;p?q", "https://x.y/",
        "ftp://ftp.is.co.za/rfc/rfc1808.txt", "http://[::1]:80/x", "mailto:a@b.c",
        "//host/p", "/abs/path", "rel/path", "?only=query", "#frag",
        "http://h/p?q#f", "http://h", "http://h/p?", "urn:isbn:0451450523"]
_JOIN = [("http://a/b/c/d;p?q", "g"), ("http://a/b/c/d;p?q", "./g"),
         ("http://a/b/c/d;p?q", "g/"), ("http://a/b/c/d;p?q", "/g"),
         ("http://a/b/c/d;p?q", "../g"), ("http://a/b/c/d;p?q", "../../g"),
         ("http://a/b/c/d;p?q", "?y"), ("http://a/b/c/d;p?q", "g?y"),
         ("http://a/b/c/d;p?q", ""), ("http://a/b/c/d;p?q", "."),
         ("http://a/b/c/d;p?q", ".."), ("http://a/b/c/d;p?q", ";x"),
         ("http://a/b/c/d;p?q", "g;x"), ("http://a/b/c/d;p?q", "#s"),
         ("http://a/b/c/d;p?q", "http://z/"), ("http://a/b/c/d;p?q", "//z/w"),
         ("http://a/b/c/d;p?q", "g#s"), ("http://a/b/c/d;p?q", "/./g"),
         ("http://a/b/c/d;p?q", "/../g")]


def _uri_probe() -> str:
    b = [_head("use uri")]
    b.append("""
fn part(d: ptr, rec: ptr, which: u32) -> u32 {
    let oo: ptr = alloc(4);
    let ol: ptr = alloc(4);
    if uri_part(rec, which, oo, ol) == 0 { return 0; }
    let o: u32 = load8(oo, 0) | (load8(oo, 1) << 8) | (load8(oo, 2) << 16) | (load8(oo, 3) << 24);
    let l: u32 = load8(ol, 0) | (load8(ol, 1) << 8) | (load8(ol, 2) << 16) | (load8(ol, 3) << 24);
    wmem(d, o, l);
    return 0;
}

fn sp(s: str) -> u32 {
    let d: ptr = str_ptr(s);
    let rec: ptr = alloc(URI_REC);
    if uri_parse(d, 0, str_len(s), rec) == 0 { w(s); w("|BAD\\n"); return 0; }
    w(s); w("|");
    part(d, rec, 0); w("|");
    part(d, rec, 2); w("|");
    let pt: u32 = uri_port(rec);
    if pt == URI_NO { w("-"); } else { wd(pt); }
    w("|");
    part(d, rec, 3); w("|");
    part(d, rec, 4); w("|");
    part(d, rec, 5);
    w("\\n");
    return 0;
}

fn join(base: str, ref: str) -> u32 {
    let bd: ptr = str_ptr(base);
    let rd: ptr = str_ptr(ref);
    let brec: ptr = alloc(URI_REC);
    let rrec: ptr = alloc(URI_REC);
    let out: ptr = alloc(512);
    w(base); w("|"); w(ref); w("|");
    if uri_parse(bd, 0, str_len(base), brec) == 0 { w("BAD\\n"); return 0; }
    if uri_parse(rd, 0, str_len(ref), rrec) == 0 { w("BAD\\n"); return 0; }
    let n: u32 = uri_resolve(bd, brec, rd, rrec, out, 512);
    if n == URI_NO { w("NO\\n"); return 0; }
    wmem(out, 0, n);
    w("\\n");
    return 0;
}

fn _start() {
""")
    for s in _URI:
        b.append(f"    sp({_lit(s)});")
    for base, ref in _JOIN:
        b.append(f"    join({_lit(base)}, {_lit(ref)});")
    b.append("    syscall4(60, 0, 0, 0);")
    b.append("}")
    return "\n".join(b) + "\n"


@test
def test_uri_matches_python_urllib():
    """uri 的拆解对 `urllib.parse.urlsplit`, 相对引用解析对 `urljoin`。"""
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        got = _run(_compile(_uri_probe(), "uri_probe", td))
    want: list[str] = []
    for s in _URI:
        u = urllib.parse.urlsplit(s)
        port = str(u.port) if u.port is not None else "-"
        want.append("|".join([s, u.scheme, u.hostname or "", port, u.path,
                              u.query, u.fragment]))
    for base, ref in _JOIN:
        want.append("|".join([base, ref, urllib.parse.urljoin(base, ref)]))
    diff = _first_diff(got, "\n".join(want))
    assert not diff, f"uri 与 urllib.parse 不一致 @ {diff}"
    print(f"      uri: {len(want)} 项与 CPython urllib.parse 逐字节一致")


# ---------------------------------------------------------------- http 对 http.client

_HTTP_CODES = [100, 101, 102, 103, 200, 201, 202, 203, 204, 205, 206, 207, 208, 226,
               300, 301, 302, 303, 304, 305, 307, 308, 400, 401, 402, 403, 404, 405,
               406, 407, 408, 409, 410, 411, 412, 413, 414, 415, 416, 417, 421, 422,
               423, 424, 425, 426, 428, 429, 431, 451, 500, 501, 502, 503, 504, 505,
               506, 507, 508, 510, 511]

#: 一条合成的应答: 头 + 体。用来对 http.client 的分帧与头查找。
_HTTP_RESP = (b"HTTP/1.1 404 Not Found\r\n"
              b"Content-Length: 42\r\n"
              b"X-Mixed-Case:   spaced value  \r\n"
              b"Connection: close\r\n"
              b"\r\n"
              b"the body follows here, exactly forty-two b!")


def _http_probe() -> str:
    b = [_head("use http")]
    b.append("""
fn reason(code: u32) -> u32 {
    let out: ptr = alloc(64);
    let n: u32 = http_reason(code, out, 64);
    wd(code);
    w("|");
    if n == HTTP_NO { w("NO"); } else { wmem(out, 0, n); }
    w("\\n");
    return 0;
}

fn crlf(out: ptr, o: u32) -> u32 {
    store8(out, o, 13 as u8);
    store8(out, o + 1, 10 as u8);
    return o + 2;
}

fn putln(out: ptr, o: u32, s: str) -> u32 {
    let n: u32 = str_len(s);
    let i: u32 = 0;
    while i < n {
        store8(out, o + i, str_byte(s, i) as u8);
        i = i + 1;
    }
    return crlf(out, o + n);
}

fn _start() {
""")
    for c in _HTTP_CODES:
        b.append(f"    reason({c});")
    b.append("""
    let rq: ptr = alloc(1024);
    let rn: u32 = http_req_build(rq, 1024, "GET", "/x", "h.example", 8080, 0);
    w("REQ|"); wmem(rq, 0, rn); w("\\n");
    let rq2: ptr = alloc(1024);
    let rn2: u32 = http_req_build(rq2, 1024, "GET", "/", "h.example", 80, 1);
    w("REQ2|"); wmem(rq2, 0, rn2); w("\\n");
    let resp: ptr = alloc(1024);
    let rp: u32 = 0;
    let code_out: ptr = alloc(4);
    rp = putln(resp, rp, "HTTP/1.1 404 Not Found");
    rp = putln(resp, rp, "Content-Length: 42");
    rp = putln(resp, rp, "X-Mixed-Case:   spaced value  ");
    rp = putln(resp, rp, "Connection: close");
    rp = crlf(resp, rp);
    w("HDREND|"); wd(http_hdr_end(resp, 0, rp)); w("\\n");
    let bs: u32 = http_body_start(resp, 0, rp);
    w("BODYSTART|"); wd(bs); w("\\n");
    let so: u32 = http_status_line(resp, 0, rp, code_out);
    w("STATUSOK|"); wd(so); w("|");
    wd(load8(code_out, 0) | (load8(code_out, 1) << 8)); w("\\n");
    let oo: ptr = alloc(4);
    let ol: ptr = alloc(4);
    let found: u32 = http_hdr_find(resp, 0, bs, "content-length", oo, ol);
    w("CL|"); wd(found); w("|");
    let clo: u32 = load8(oo, 0) | (load8(oo, 1) << 8);
    let cll: u32 = load8(ol, 0) | (load8(ol, 1) << 8);
    wmem(resp, clo, cll); w("\\n");
    let found2: u32 = http_hdr_find(resp, 0, bs, "x-mixed-case", oo, ol);
    w("XM|"); wd(found2); w("|");
    let xo: u32 = load8(oo, 0) | (load8(oo, 1) << 8);
    let xl: u32 = load8(ol, 0) | (load8(ol, 1) << 8);
    wmem(resp, xo, xl); w("\\n");
    let absent: u32 = http_hdr_find(resp, 0, bs, "nope", oo, ol);
    w("ABSENT|"); wd(absent); w("\\n");
    syscall4(60, 0, 0, 0);
}
""")
    return "\n".join(b) + "\n"


#: RFC 9110（2022）给这几个码**改过名**，模块带的是**现行**写法，而 CPython 的表随版本走
#: （3.11 是旧写法、更新的那几版是新写法）。所以这里**点名**列出被取代的旧写法，只容忍这四条；
#: 别的一律逐字节比 —— 将来再有改名，这条会红，那是该看见的信号。
_SUPERSEDED = {
    413: "Request Entity Too Large",
    414: "Request-URI Too Long",
    416: "Requested Range Not Satisfiable",
    422: "Unprocessable Entity",
}


@test
def test_http_matches_python_client():
    """http 的原因短语对 `http.client.responses`; 请求构建与头查找对 `http.client`。"""
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        got = _run(_compile(_http_probe(), "http_probe", td))
    want = [f"{c}|{http.client.responses[c]}" for c in _HTTP_CODES]
    # 请求头那两条**不能走按行解析**: 值本身就含 CRLF, 会被切碎。整串子串比对。
    for k, v in (("REQ", "GET /x HTTP/1.1\r\nHost: h.example:8080\r\nConnection: close\r\n\r\n"),
                 ("REQ2", "GET / HTTP/1.1\r\nHost: h.example\r\nConnection: keep-alive\r\n\r\n")):
        assert (k + "|" + v) in got, f"{k} 与期望的字节不同 (期望 {v!r})"
    head, _, _body = _HTTP_RESP.partition(b"\r\n\r\n")
    want.append(f"HDREND|{len(head)}")
    want.append(f"BODYSTART|{len(head) + 4}")
    want.append("STATUSOK|1|404")
    want.append("CL|1|42")
    want.append("XM|1|spaced value")
    want.append("ABSENT|0")
    g = _kv(got)
    for line in want:
        k, _, v = line.partition("|")
        assert k in g, f"探针没打出 {k}"
        ok = g[k] == v
        if not ok and k.isdigit():
            # 只容忍 RFC 9110 已公布的改名 (旧写法仍然出现在旧版 CPython 的表里)
            ok = v == _SUPERSEDED.get(int(k))
        assert ok, f"{k}: 本库={g[k]!r} CPython={v!r}"
    print(f"      http: 原因短语 {len(_HTTP_CODES)} 条 + 报文框架 7 项与 CPython 一致")


@test
def test_http_req_build_rejects_line_breaks():
    """`http_req_build` 拒掉 method / target / host 里的 CR、LF、NUL（#790）。

    **Why**：这三个字段直接变成请求行与头行。一个从文件 / argv / URL 拼出来的 host 里
    混进 LF，就多出一整行头（甚至拆出第二个请求）—— CRLF 注入 / request splitting
    （CWE-113）。公共构建器是**唯一**该做这次校验的地方；"调用方自己记得查"正是每个
    在这块出过 CVE 的 HTTP 库试过的第一条路。

    **How to apply**：七个被污染的输入（每个字段各 CR / LF，host 再加 NUL）都必须返回
    `HTTP_NO`，而且 `out` 一个字节都不许被写（先填 `A`，拒后仍是 `A`）。另有一条
    正常构建当对照 —— 否则"永远返回 HTTP_NO"也能过。
    """
    probe = _head("use http") + r"""
fn _start() {
    let o: ptr = alloc(256);
    let ok: u32 = http_req_build(o, 256, "GET", "/x", "h.example", 80, 0);
    w("OK|"); wd(ok); w("|"); wd(load8(o, 0)); w("\n");
    store8(o, 0, 65 as u8);
    let m1: u32 = http_req_build(o, 256, "GE\nT", "/x", "h.example", 80, 0);
    w("M_LF|"); wd(m1); w("|"); wd(load8(o, 0)); w("\n");
    store8(o, 0, 65 as u8);
    let m2: u32 = http_req_build(o, 256, "GE\rT", "/x", "h.example", 80, 0);
    w("M_CR|"); wd(m2); w("|"); wd(load8(o, 0)); w("\n");
    store8(o, 0, 65 as u8);
    let t1: u32 = http_req_build(o, 256, "GET", "/x\nX-Injected: yes", "h.example", 80, 0);
    w("T_LF|"); wd(t1); w("|"); wd(load8(o, 0)); w("\n");
    store8(o, 0, 65 as u8);
    let t2: u32 = http_req_build(o, 256, "GET", "/x\rX-Injected: yes", "h.example", 80, 0);
    w("T_CR|"); wd(t2); w("|"); wd(load8(o, 0)); w("\n");
    store8(o, 0, 65 as u8);
    let h1: u32 = http_req_build(o, 256, "GET", "/x", "a.example\nX-Injected: yes", 80, 0);
    w("H_LF|"); wd(h1); w("|"); wd(load8(o, 0)); w("\n");
    store8(o, 0, 65 as u8);
    let h2: u32 = http_req_build(o, 256, "GET", "/x", "a.example\rX-Injected: yes", 80, 0);
    w("H_CR|"); wd(h2); w("|"); wd(load8(o, 0)); w("\n");
    store8(o, 0, 65 as u8);
    let h3: u32 = http_req_build(o, 256, "GET", "/x", "a.example\0X-Injected: yes", 80, 0);
    w("H_NUL|"); wd(h3); w("|"); wd(load8(o, 0)); w("\n");
    syscall4(60, 0, 0, 0);
}
"""
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        g = _kv(_run(_compile(probe, "http_inject", td)))
    assert "OK" in g, g
    ok_len, ok_first = g["OK"].split("|")
    assert ok_len != str(4294967295) and int(ok_len) > 0, f"正常的请求构建失败了: {g['OK']!r}"
    assert ok_first == "71", f"正常构建没写进 out（首字节应为 'G'=71）: {g['OK']!r}"
    for k in ("M_LF", "M_CR", "T_LF", "T_CR", "H_LF", "H_CR", "H_NUL"):
        assert k in g, f"探针没打出 {k}"
        val, first = g[k].split("|")
        assert val == str(4294967295), f"{k} 没有被拒：返回值 {val}（期望 HTTP_NO）"
        assert first == "65", f"{k} 被拒之前已经写了 out（首字节 {first}，应保持 65）"
    print("      method/target/host 的 CR/LF/NUL 全部拒掉，且没有写脏 out")


# ---------------------------------------------------------------- 端到端 (真服务器)

def _serve(root: Path) -> tuple[object, int]:
    """起一个**真的** HTTP 服务器 (127.0.0.1, 端口由内核分配)。打桩等于把被测段换掉。"""
    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=str(root), **k)

        def log_message(self, *a):
            pass

    httpd = socketserver.TCPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, httpd.server_address[1]


def _e2e_probe(port: int) -> str:
    return _head("use internet") + f"""
fn _start() {{
    let sa: ptr = alloc(16);
    let ip4: u32 = {int(ipaddress.IPv4Address("127.0.0.1"))};
    let fd: i64 = tcp_connect4(ip4, {port}, sa);
    if fd < 0 {{
        w("CONNECT-FAIL\\n");
        syscall4(60, 1, 0, 0);
    }}
    let rq: ptr = alloc(1024);
    let rn: u32 = http_req_build(rq, 1024, "GET", "/hello.txt", "127.0.0.1", {port}, 0);
    if rn == HTTP_NO {{
        w("REQ-FAIL\\n");
        syscall4(60, 1, 0, 0);
    }}
    let snt: i64 = tcp_send_all(fd, rq, rn as u64);
    if snt < 0 {{
        w("SEND-FAIL\\n");
        syscall4(60, 1, 0, 0);
    }}
    let buf: ptr = alloc(32768);
    let got: u64 = 0;
    let run: u32 = 1;
    while run == 1 && got < 32768 {{
        let dst: ptr = ((buf as u64) + got) as ptr;
        let r: i64 = tcp_recv(fd, dst, 32768 - got);
        if r <= 0 {{
            run = 0;
        }} else {{
            got = got + (r as u64);
        }}
    }}
    sock_close(fd);
    let code: ptr = alloc(4);
    let so: u32 = http_status_line(buf, 0, got as u32, code);
    w("STATUS|");
    if so == 0 {{ w("BAD\\n"); }} else {{ wd(load8(code, 0) | (load8(code, 1) << 8)); w("\\n"); }}
    let bs: u32 = http_body_start(buf, 0, got as u32);
    w("BODY|");
    if bs == HTTP_NO {{ w("BAD\\n"); }} else {{ wmem(buf, bs, (got as u32) - bs); w("\\n"); }}
    syscall4(60, 0, 0, 0);
}}
"""


@test
def test_http_client_against_real_server():
    """端到端: 库自己的 tcp + http **真连**一个 Python http.server, 取回真文件。"""
    body = b"hello from a real http.server\n"
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        root = td / "www"
        root.mkdir()
        (root / "hello.txt").write_bytes(body)
        httpd, port = _serve(root)
        try:
            exe = _compile(_e2e_probe(port), "e2e_probe", td)
            out = _run(exe)
        finally:
            httpd.shutdown()
            httpd.server_close()
    want = f"STATUS|200\nBODY|{body.decode()}\n"
    assert out == want, f"端到端不一致: 本库={out!r} 期望={want!r}"
    print("      端到端: tcp+http 真连 Python http.server 取回 200 + 真文件内容")


# ---------------------------------------------------------------- dns 对 RFC 1035

_DNS_NAMES = ["example.com", "www.example.com", "a.b", "localhost", "a",
              "x.y.z.w", "sub.domain.example.org"]


def _dns_probe() -> str:
    b = [_head("use dns")]
    b.append("""
fn hex(p: ptr, n: u32) -> u32 {
    let tbl: str = "0123456789abcdef";
    let o: ptr = alloc(2048);
    let i: u32 = 0;
    while i < n {
        let v: u32 = load8(p, i);
        store8(o, i * 2, str_byte(tbl, (v >> 4) & 15) as u8);
        store8(o, i * 2 + 1, str_byte(tbl, v & 15) as u8);
        i = i + 1;
    }
    wmem(o, 0, n * 2);
    return 0;
}

fn enc(s: str) -> u32 {
    let out: ptr = alloc(256);
    let n: u32 = dns_name_encode(s, out, 256);
    w(s); w("|");
    if n == DNS_NO { w("NO\\n"); return 0; }
    hex(out, n);
    w("\\n");
    return 0;
}

fn _start() {
""")
    for s in _DNS_NAMES:
        b.append(f"    enc({_lit(s)});")
    b.append("""
    let q: ptr = alloc(512);
    let qn: u32 = dns_query_build(q, 512, 4660, "example.com", DNS_A, 1);
    w("QUERY|"); hex(q, qn); w("\\n");
    syscall4(60, 0, 0, 0);
}
""")
    return "\n".join(b) + "\n"


def _rfc1035_name(name: str) -> bytes:
    """**独立按 RFC 1035 §3.1 推**出来的线格式 (不是拿本库的输出当期望值)。"""
    out = b""
    for label in name.split("."):
        if not label:
            raise ValueError(name)
        out += bytes([len(label)]) + label.encode()
    return out + b"\x00"


def _rfc1035_query(name: str, qid: int, qtype: int) -> bytes:
    """独立推一条查询: 12 字节头 + 问题。"""
    hdr = qid.to_bytes(2, "big") + (0x0100).to_bytes(2, "big") \
        + (1).to_bytes(2, "big") + b"\x00\x00\x00\x00\x00\x00"
    return hdr + _rfc1035_name(name) + qtype.to_bytes(2, "big") + (1).to_bytes(2, "big")


@test
def test_dns_wire_format():
    """域名编码与查询报文对**独立按 RFC 1035 推出来的字节**。

    **边界如实说**: 工具链里没有解析器 (docs/236), 所以这里**没有**真解析器当对照物;
    期望值是本文件里按 RFC 1035 手推的 (`_rfc1035_name` / `_rfc1035_query`)。这条判据能
    证"我们的编码 == RFC 的编码", **不能**证"我们和某个真实现对上"。
    """
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        got = _run(_compile(_dns_probe(), "dns_probe", td))
    want = [f"{n}|{_rfc1035_name(n).hex()}" for n in _DNS_NAMES]
    want.append("QUERY|" + _rfc1035_query("example.com", 4660, 1).hex())
    diff = _first_diff(got, "\n".join(want))
    assert not diff, f"dns 线格式与 RFC 1035 推出来的字节不一致 @ {diff}"
    print(f"      dns: {len(_DNS_NAMES)} 个域名的编码 + 一条查询报文与 RFC 1035 推导一致")


# ---------------------------------------------------------------- 防守 (审计回归)
#
# 这一组对着一次审计里**实测**出来的缺陷 (issue #284..#297)。口径与前几条一致: 探针编成
# 原生可执行文件跑。期望值不是"我们现在的输出", 而是**缺陷的反面**: 越界写要变成"一个字节
# 都不写"、回绕要变成"拒绝"、越界的选择子要变成 0。每一条都在修之前实测过 (见对应 issue)。

def _hardening_prelude() -> str:
    """三个探针共用的抓手: 填缓冲、数写出去多少字节、写一个字面量。"""
    return """
fn fillv(p: ptr, n: u32, v: u32) -> u32 {
    let i: u32 = 0;
    while i < n { store8(p, i, v as u8); i = i + 1; }
    return 0;
}

fn changed(p: ptr, n: u32, v: u32) -> u32 {
    let i: u32 = 0;
    let c: u32 = 0;
    while i < n { if load8(p, i) != (v as u8) { c = c + 1; } i = i + 1; }
    return c;
}

fn putl(p: ptr, o: u32, s: str) -> u32 {
    let i: u32 = 0;
    while i < str_len(s) { store8(p, o + i, str_byte(s, i) as u8); i = i + 1; }
    return o + str_len(s);
}
"""


def _hard_head(use: str) -> str:
    return _head(use).replace(_prelude(), _prelude() + _hardening_prelude())


def _hardening_http_probe() -> str:
    return _hard_head("use http") + """
fn _start() {
    // #284 一个让 `w + sz` 回绕的块长: 先 10 字节, 再 0xFFFFFFF6 (= 2^32 - 10)。
    // 修之前: cap=64 却能写上千字节。修之后: 先拒, 只留下第一块那 10 字节 (<= cap)。
    let b: ptr = alloc(2048);
    fillv(b, 2048, 187);
    let p: u32 = putl(b, 0, "A");
    store8(b, p, 13 as u8);
    store8(b, p + 1, 10 as u8);
    let q: u32 = putl(b, p + 2, "BBBBBBBBBB");
    store8(b, q, 13 as u8);
    store8(b, q + 1, 10 as u8);
    let hp: u32 = putl(b, q + 2, "FFFFFFF6");
    store8(b, hp, 13 as u8);
    store8(b, hp + 1, 10 as u8);
    let o: ptr = alloc(4096);
    fillv(o, 4096, 170);
    w("CHUNK_WRAP|"); wd(http_chunked_decode(b, 0, 1024, o, 64));
    w("|"); wd(changed(o, 4096, 170)); w("\\n");

    // #284 块长写成 2^32 (`"100000000"`)。修之前回绕成 0 -> 被当成"最后一块",
    // body 被悄悄截断。修之后: 拒。
    let b2: ptr = alloc(256);
    fillv(b2, 256, 187);
    let s2: u32 = putl(b2, 0, "100000000");
    store8(b2, s2, 13 as u8);
    store8(b2, s2 + 1, 10 as u8);
    let o2: ptr = alloc(64);
    fillv(o2, 64, 170);
    w("CHUNK_2P32|"); wd(http_chunked_decode(b2, 0, s2 + 2, o2, 64));
    w("|"); wd(changed(o2, 64, 170)); w("\\n");

    // #287 keep_alive + 四位端口: 任何小于真实长度的 cap 都必须被拒, 且写出去的字节
    // 不得超过 cap。`full` 是 cap 给足时的长度; `bad` 是违规次数。
    let pr: ptr = alloc(256);
    fillv(pr, 256, 170);
    let full: u32 = http_req_build(pr, 256, "GET", "/", "h", 8080, 1);
    let bad: u32 = 0;
    let k: u32 = 1;
    while k < full {
        let bb: ptr = alloc(256);
        fillv(bb, 256, 170);
        let r: u32 = http_req_build(bb, k, "GET", "/", "h", 8080, 1);
        if r != HTTP_NO && (changed(bb, 256, 170) > k || r > k) {
            bad = bad + 1;
        }
        k = k + 1;
    }
    w("REQ_KA|"); wd(full); w("|"); wd(bad); w("\\n");

    // #288 超 u32 的 Content-Length 必须拒; 正常值照收。
    let oo: ptr = alloc(4);
    let ol: ptr = alloc(4);
    let h1: ptr = alloc(64);
    let n1: u32 = putl(h1, 0, "Content-Length: 4294967296");
    w("CL_2P32|"); wd(http_hdr_dec(h1, 0, n1, "Content-Length", oo, ol)); w("\\n");
    let h2: ptr = alloc(64);
    let n2: u32 = putl(h2, 0, "Content-Length: 99999999999");
    w("CL_BIG|"); wd(http_hdr_dec(h2, 0, n2, "Content-Length", oo, ol)); w("\\n");
    let h3: ptr = alloc(64);
    let n3: u32 = putl(h3, 0, "Content-Length: 42");
    w("CL_OK|"); wd(http_hdr_dec(h3, 0, n3, "Content-Length", oo, ol)); w("\\n");

    // #292 只发 LF 的头, 而 body 里带 CRLF CRLF。头结束是**空行那两个 LF 里的第一个**
    // (偏移 20), body 从 22 起 —— 修之前会认到 body 里的 26。
    let m: ptr = alloc(256);
    let a1: u32 = putl(m, 0, "HTTP/1.0 200 OK");
    store8(m, a1, 10 as u8);
    let a2: u32 = putl(m, a1 + 1, "X: 1");
    store8(m, a2, 10 as u8);
    store8(m, a2 + 1, 10 as u8);
    let a3: u32 = putl(m, a2 + 2, "BODY");
    store8(m, a3, 13 as u8);
    store8(m, a3 + 1, 10 as u8);
    store8(m, a3 + 2, 13 as u8);
    store8(m, a3 + 3, 10 as u8);
    let tot: u32 = putl(m, a3 + 4, "TAIL");
    w("HDR_LF|"); wd(http_hdr_end(m, 0, tot));
    w("|"); wd(http_body_start(m, 0, tot)); w("\\n");

    // #685 状态行版本只认 `HTTP/<digit>.<digit>` + 空格。
    let st: ptr = alloc(64);
    let co: ptr = alloc(4);
    let s1: u32 = putl(st, 0, "HTTP/ 200 OK");
    store8(st, s1, 13 as u8); store8(st, s1 + 1, 10 as u8);
    w("ST_NOSPACE|"); wd(http_status_line(st, 0, s1 + 2, co)); w("\\n");
    let s2: u32 = putl(st, 0, "HTTP/x 200 OK");
    store8(st, s2, 13 as u8); store8(st, s2 + 1, 10 as u8);
    w("ST_X|"); wd(http_status_line(st, 0, s2 + 2, co)); w("\\n");
    let s3: u32 = putl(st, 0, "HTTP/2 200 OK");
    store8(st, s3, 13 as u8); store8(st, s3 + 1, 10 as u8);
    w("ST_2|"); wd(http_status_line(st, 0, s3 + 2, co)); w("\\n");
    let s4: u32 = putl(st, 0, "HTTP/1.1 200 OK");
    store8(st, s4, 13 as u8); store8(st, s4 + 1, 10 as u8);
    w("ST_OK|"); wd(http_status_line(st, 0, s4 + 2, co)); w("|");
    wd(load8(co, 0) | (load8(co, 1) << 8) | (load8(co, 2) << 16) | (load8(co, 3) << 24));
    w("\\n");

    // #686 字段值里的 NUL 必须拒 (RFC 9110 §5.5)。
    let hb: ptr = alloc(128);
    fillv(hb, 128, 0);
    let he: u32 = putl(hb, 0, "X: ab");
    store8(hb, he + 2, 13 as u8); store8(hb, he + 3, 10 as u8);
    store8(hb, he + 4, 13 as u8); store8(hb, he + 5, 10 as u8);
    let fo: ptr = alloc(4);
    let fl: ptr = alloc(4);
    w("HDR_NUL|"); wd(http_hdr_find(hb, 0, he + 6, "X", fo, fl)); w("\\n");

    // #681 端口位数：真实长度 63，旧估算 61 —— cap=62 时旧代码写到第 63 字节。
    let rq: ptr = alloc(256);
    fillv(rq, 256, 170);
    w("REQ_BIG|"); wd(http_req_build(rq, 62, "GET", "/x", "h.example", 1000000, 0));
    w("|"); wd(changed(rq, 256, 170)); w("\\n");
    let rq2: ptr = alloc(256);
    fillv(rq2, 256, 170);
    w("REQ_FIT|"); wd(http_req_build(rq2, 63, "GET", "/x", "h.example", 1000000, 0)); w("\\n");
    syscall4(60, 0, 0, 0);
}
"""


def _hardening_dns_probe() -> str:
    #: 四个 63 字节标签 = 文本 255 字符 / 线格式 257 字节 —— RFC 1035 §3.1 的上限之外。
    big = ".".join(ch * 63 for ch in "abcd")
    return (_hard_head("use dns") + """
fn _start() {
    // #285 一个 63 字节的标签 + cap=8: 必须拒, 而且**一个字节都不写**
    // (修之前写 64 字节, 然后才返回 DNS_NO)。
    let b: ptr = alloc(256);
    fillv(b, 256, 170);
    let r: u32 = dns_name_encode(\"""" + ("A" * 63) + """.B", b, 8);
    w("ENC_CAP|"); wd(r); w("|"); wd(changed(b, 256, 170)); w("\\n");

    // #294 文档写着"允许结尾的 `.`" —— 修之前这条写法反而被拒。
    let c: ptr = alloc(64);
    w("ENC_DOT|"); wd(dns_name_encode("a.", c, 64)); w("\\n");
    w("ENC_ROOT|"); wd(dns_name_encode(".", c, 64)); w("\\n");
    w("ENC_EMPTY|"); wd(dns_name_encode("", c, 64)); w("\\n");
    w("ENC_DBLDOT|"); wd(dns_name_encode("a..b", c, 64)); w("\\n");
    w("ENC_OK|"); wd(dns_name_encode("a.b", c, 64)); w("\\n");

    // #291 which 只有 0..3; 越界原来会去读 12 字节头之外。
    let m: ptr = alloc(64);
    fillv(m, 64, 0);
    store8(m, 20, 190 as u8);
    store8(m, 21, 186 as u8);
    w("HC_OOR|"); wd(dns_hdr_count(m, 8)); w("\\n");
    w("HC_OK|"); wd(dns_hdr_count(m, 1)); w("\\n");

    // #293 保留的标签长度 (64..191) 必须拒。
    let m2: ptr = alloc(256);
    fillv(m2, 256, 0);
    store8(m2, 0, 100 as u8);
    store8(m2, 101, 0 as u8);
    let out: ptr = alloc(256);
    w("DEC_LEN100|"); wd(dns_name_decode(m2, 102, 0, out, 256)); w("\\n");

    // #682 0xE0..0xFF **是**指针（14 位偏移）。这一条报文里的指针指向前方 -> 仍然拒；
    // 下一段证明偏移 8192 的**合法**指针能用。
    let m3: ptr = alloc(64);
    fillv(m3, 64, 0);
    store8(m3, 0, 224 as u8);
    store8(m3, 1, 0 as u8);
    w("DEC_E0|"); wd(dns_name_decode(m3, 64, 0, out, 256)); w("\\n");

    // #682 名字在 8192、指针在 8999（0xE0 0x00 = 偏移 8192）。修之前 8192 以上一律拒。
    let big: ptr = alloc(9001);
    fillv(big, 9001, 0);
    store8(big, 8192, 1 as u8);
    store8(big, 8193, 97 as u8);
    store8(big, 8999, 224 as u8);
    store8(big, 9000, 0 as u8);
    w("DEC_E0_BACK|"); wd(dns_name_decode(big, 9001, 8999, out, 256)); w("\\n");
    let m4: ptr = alloc(64);
    fillv(m4, 64, 0);
    store8(m4, 0, 192 as u8);
    store8(m4, 1, 10 as u8);
    w("DEC_FWD|"); wd(dns_name_decode(m4, 64, 0, out, 256)); w("\\n");
    let m5: ptr = alloc(64);
    fillv(m5, 64, 0);
    let n5: u32 = dns_name_encode("example.com", m5, 64);
    store8(m5, n5, 192 as u8);
    store8(m5, n5 + 1, 0 as u8);
    w("DEC_BACK|"); wd(dns_name_decode(m5, n5 + 2, n5, out, 256)); w("\\n");

    // #684 RFC 1035 §3.1: 名字上限 255 字节（含结尾 0）。四个 63 字节标签 = 257 -> 拒。
    let nm: ptr = alloc(512);
    w("ENC_255|"); wd(dns_name_encode(BIG_NAME, nm, 512)); w("\\n");
    let wb: ptr = alloc(512);
    fillv(wb, 512, 97);
    let wo: u32 = 0;
    let li: u32 = 0;
    while li < 4 {
        store8(wb, wo, 63 as u8);
        wo = wo + 64;
        li = li + 1;
    }
    store8(wb, wo, 0 as u8);
    w("DEC_255|"); wd(dns_name_decode(wb, wo + 1, 0, out, 512)); w("\\n");

    // #683 CNAME 的 RDATA 只有 2 字节 (`[1]['a']`)，终结符在 RDATA 之外。
    // 修之前 `dns_name_decode` 拿到整条报文长度，会把下一条记录的 0 当成结尾。
    let rp: ptr = alloc(64);
    fillv(rp, 64, 0);
    store8(rp, 7, 1 as u8);                  // ANCOUNT = 1
    store8(rp, 12, 0 as u8);                 // 根名字
    store8(rp, 14, 5 as u8);                 // TYPE = CNAME (13..14)
    store8(rp, 16, 1 as u8);                 // CLASS = IN (15..16)
    store8(rp, 22, 2 as u8);                 // RDLENGTH = 2 (21..22)
    store8(rp, 23, 1 as u8);                 // RDATA: [1]['a']
    store8(rp, 24, 97 as u8);
    store8(rp, 25, 0 as u8);                 // 终结符在 RDATA 之外
    w("RES_RDLEN|"); wd(dns_resp_find(rp, 26, DNS_CNAME, out, 256)); w("\\n");

    // #688 CLASS 不是 IN 的记录不是同一个名字空间里的东西。
    store8(rp, 15, 3 as u8);
    store8(rp, 16, 3 as u8);
    w("RES_CLASS|"); wd(dns_resp_find(rp, 26, DNS_CNAME, out, 256)); w("\\n");
    syscall4(60, 0, 0, 0);
}
""").replace("BIG_NAME", _lit(big))


def _hardening_uri_probe() -> str:
    return _hard_head("use uri") + """
fn _start() {
    // #290 分量只有 0..5。修之前 `which = 6` 会读到记录外的槽位。
    let s: ptr = alloc(64);
    let n: u32 = putl(s, 0, "http://h/p#f");
    let rec: ptr = alloc(64);
    fillv(rec, 64, 170);
    uri_parse(s, 0, n, rec);
    let oo: ptr = alloc(4);
    let ol: ptr = alloc(4);
    w("PART6|"); wd(uri_part(rec, 6, oo, ol)); w("\\n");
    w("PART0|"); wd(uri_part(rec, 0, oo, ol)); w("\\n");
    w("PART4|"); wd(uri_part(rec, 4, oo, ol)); w("\\n");
    w("PART5|"); wd(uri_part(rec, 5, oo, ol)); w("\\n");

    // #680 `]` 之后只许 `:port` 或直接结束；非括号主机里不许出现方括号。
    let u1: ptr = alloc(64);
    let n1: u32 = putl(u1, 0, "http://[::1]junk/x");
    w("U6_JUNK|"); wd(uri_parse(u1, 0, n1, rec)); w("\\n");
    let u2: ptr = alloc(64);
    let n2: u32 = putl(u2, 0, "http://[::1]x:80/");
    w("U6_X|"); wd(uri_parse(u2, 0, n2, rec)); w("\\n");
    let u3: ptr = alloc(64);
    let n3: u32 = putl(u3, 0, "http://a[b]/");
    w("U_BRACKET|"); wd(uri_parse(u3, 0, n3, rec)); w("\\n");

    // #687 RFC 3986 `port = *DIGIT`：语法上没有范围，65535 的界属于拨号那一侧。
    let u4: ptr = alloc(64);
    let n4: u32 = putl(u4, 0, "http://host:65536/");
    w("U_PORT65536|"); wd(uri_parse(u4, 0, n4, rec)); w("|"); wd(uri_port(rec)); w("\\n");
    let u5: ptr = alloc(64);
    let n5: u32 = putl(u5, 0, "http://host:70000/");
    w("U_PORT70000|"); wd(uri_parse(u5, 0, n5, rec)); w("|"); wd(uri_port(rec)); w("\\n");
    syscall4(60, 0, 0, 0);
}
"""


@test
def test_http_parser_hardening():
    """审计回归 #284 / #287 / #288 / #292: 回绕的块长、keep-alive 的容量估算、
    超 u32 的 Content-Length、LF-only 的头结束 —— 四条都必须 fail closed。"""
    with tempfile.TemporaryDirectory() as tds:
        got = _run(_compile(_hardening_http_probe(), "hard_http", Path(tds)))
    want = "\n".join([
        "CHUNK_WRAP|4294967295|10",     # 拒; 只留下第一块那 10 字节 (<= cap 64)
        "CHUNK_2P32|4294967295|0",      # 拒; 一个字节都不写 (不再回绕成 0 当结尾)
        "REQ_KA|56|0",                  # 真实长度 56; cap < 57 一律被拒, 越界写 0 次
        "CL_2P32|4294967295",           # 2^32 不再读成 0
        "CL_BIG|4294967295",            # 99999999999 不再读成 1215752191
        "CL_OK|42",                     # 正常值照收
        "HDR_LF|20|22",                 # LF 结束的头: 20 与 22, 不是 body 里的 26 与 30
        "ST_NOSPACE|0",                 # #685 版本里没有数字
        "ST_X|0",                       # #685 版本里不是数字
        "ST_2|0",                       # #685 少一个 `.digit`
        "ST_OK|1|200",                  # 正常版本照收
        "HDR_NUL|0",                    # #686 值里有 NUL -> 拒
        "REQ_BIG|4294967295|0",         # #681 cap=62 < 真实长度 63 -> 拒, 一个字节都不写
        "REQ_FIT|63",                   # 同一个请求, cap 给足 -> 63
    ])
    diff = _first_diff(got, want)
    assert not diff, f"http 防守用例不一致 @ {diff}"
    print("      http: 4 条审计缺陷 (块长回绕 / keep-alive 估算 / Content-Length 回绕 / LF 头结束) 全部 fail closed")


@test
def test_dns_parser_hardening():
    """审计回归 #285 / #291 / #293 / #294 / #297: 容量先查后写、越界的选择子、
    保留的标签长度、文档说允许的结尾 `.`、指针的范围与方向。"""
    with tempfile.TemporaryDirectory() as tds:
        got = _run(_compile(_hardening_dns_probe(), "hard_dns", Path(tds)))
    want = "\n".join([
        "ENC_CAP|4294967295|0",     # 拒, 且一个字节都不写 (修之前写 64)
        "ENC_DOT|3",                # "a." -> [1]'a' + 0
        "ENC_ROOT|1",               # "." -> 根, 一个 0 字节
        "ENC_EMPTY|1",              # "" 同上
        "ENC_DBLDOT|4294967295",    # 空标签仍然非法
        "ENC_OK|5",                 # "a.b" -> [1]'a' [1]'b' 0
        "HC_OOR|0",                 # which=8 -> 0 (不再读头之外)
        "HC_OK|0",                  # which=1 且报文全 0 -> 0
        "DEC_LEN100|4294967295",    # 保留标签长度 100 -> 拒
        "DEC_E0|4294967295",        # 0xE0 现在是指针，但这条指出界外 -> 拒
        "DEC_E0_BACK|1",            # #682 偏移 8192 的合法指针 -> 1 ("a")
        "DEC_FWD|4294967295",       # 往前指的指针 -> 拒
        "DEC_BACK|11",              # 往回指的指针照收 -> "example.com"
        "ENC_255|4294967295",       # #684 四个 63 字节标签 = 257 字节 -> 拒
        "DEC_255|4294967295",       # #684 解码侧同一个上限
        "RES_RDLEN|4294967295",     # #683 名字不落在自己的 RDATA 里 -> 拒
        "RES_CLASS|4294967295",     # #688 CLASS 不是 IN -> 跳过
    ])
    diff = _first_diff(got, want)
    assert not diff, f"dns 防守用例不一致 @ {diff}"
    print("      dns: 5 条审计缺陷 (容量先查后写 / 越界选择子 / 保留标签长 / 结尾点 / 指针范围) 全部 fail closed")


@test
def test_uri_parser_hardening():
    """审计回归 #290: 越界的分量选择子不再读记录之外的槽位。"""
    with tempfile.TemporaryDirectory() as tds:
        got = _run(_compile(_hardening_uri_probe(), "hard_uri", Path(tds)))
    want = "\n".join([
        "PART6|0",      # 越界 -> 拒 (修之前返回 1 并带回记录外的长度)
        "PART0|1",      # scheme 在场
        "PART4|0",      # query 缺席
        "PART5|1",      # fragment 在场
        "U6_JUNK|0",        # #680 `]` 后面的尾随字节
        "U6_X|0",           # #680 同上
        "U_BRACKET|0",      # #680 主机里的方括号
        "U_PORT65536|1|65536",   # #687 端口没有语法范围
        "U_PORT70000|1|70000",
    ])
    diff = _first_diff(got, want)
    assert not diff, f"uri 防守用例不一致 @ {diff}"
    print("      uri: 越界的分量选择子已拒绝 (不再读记录之外的槽位)")


# ---------------------------------------------------------------- DNS 解析器 (本机假 resolver)

def _dns_qname(q: bytes, off: int) -> tuple[str, int]:
    """把一条**查询**里的 QNAME 解成点分文本。查询不带压缩指针。"""
    labels: list[str] = []
    p = off
    while p < len(q):
        n = q[p]
        if n == 0:
            return ".".join(labels), p + 1
        if n >= 192:
            raise ValueError("压缩指针不该出现在查询里")
        labels.append(q[p + 1:p + 1 + n].decode("ascii", "replace"))
        p += 1 + n
    raise ValueError("QNAME 截断")


class _FakeDNS:
    """本机假 resolver (127.0.0.1, 端口由内核分配)。

    只认 A: `a.test` -> 203.0.113.7, `retry.test` -> 198.51.100.9 (先丢首包),
    `nx.test` -> NXDOMAIN, `timeout.test` -> 不回。**不打外网。**
    """

    def __init__(self) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.2)
        self.port: int = self.sock.getsockname()[1]
        self.counts: dict[str, int] = {}
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def __enter__(self) -> "_FakeDNS":
        return self

    def __exit__(self, *a: object) -> None:
        self._stop.set()
        self.sock.close()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                data, addr = self.sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                return
            resp = self._answer(data)
            if resp is not None:
                self.sock.sendto(resp, addr)

    def _answer(self, q: bytes) -> bytes | None:
        if len(q) < 17:
            return None
        qid = q[:2]
        name, pos = _dns_qname(q, 12)
        if pos + 4 > len(q):
            return None
        qtype = int.from_bytes(q[pos:pos + 2], "big")
        self.counts[name] = self.counts.get(name, 0) + 1
        if name == "timeout.test":
            return None
        if name == "retry.test" and self.counts[name] == 1:
            return None
        question = q[12:pos + 4]
        if name == "nx.test":
            return (qid + b"\x81\x83" + (1).to_bytes(2, "big")
                    + b"\x00\x00" * 3 + question)
        if name == "a.test":
            rdata = bytes([203, 0, 113, 7])
        elif name == "retry.test":
            rdata = bytes([198, 51, 100, 9])
        else:
            return (qid + b"\x81\x83" + (1).to_bytes(2, "big")
                    + b"\x00\x00" * 3 + question)
        answer = (b"\xc0\x0c" + qtype.to_bytes(2, "big") + b"\x00\x01"
                  + (60).to_bytes(4, "big") + len(rdata).to_bytes(2, "big") + rdata)
        return (qid + b"\x81\x80" + (1).to_bytes(2, "big") + (1).to_bytes(2, "big")
                + b"\x00\x00" * 2 + question + answer)


def _resolver_probe(port: int) -> str:
    return _head("use resolver\nuse netretry") + f"""
fn mark(n: i64) -> u32 {{
    if n < 0 {{
        return (0 as i32 - n) as u32;
    }}
    return 0;
}}

fn octet(p: ptr) -> u32 {{
    wd(load8(p, 0)); w("."); wd(load8(p, 1)); w(".");
    wd(load8(p, 2)); w("."); wd(load8(p, 3));
    return 0;
}}

fn _start() {{
    let out: ptr = alloc(64);
    let sc: ptr = alloc(DNS_SCRATCH_BYTES);
    let n1: i64 = dns_resolve_at(2130706433, {port}, "a.test", DNS_A, out, 64, 150, 7, sc, DNS_SCRATCH_BYTES);
    w("A|"); wd(n1 as u32); w("|");
    if n1 == 4 {{
        octet(out);
    }}
    w("\\n");

    let n2: i64 = dns_resolve_at(2130706433, {port}, "nx.test", DNS_A, out, 64, 150, 7, sc, DNS_SCRATCH_BYTES);
    w("NX|"); wd(mark(n2)); w("\\n");

    let n3: i64 = dns_resolve_at(2130706433, {port}, "timeout.test", DNS_A, out, 64, 120, 7, sc, DNS_SCRATCH_BYTES);
    w("TMO|"); wd(mark(n3)); w("\\n");

    let n4: i64 = dns_resolve_at(2130706433, {port}, "retry.test", DNS_A, out, 64, 150, 7, sc, DNS_SCRATCH_BYTES);
    w("RETRY|"); wd(n4 as u32); w("|");
    if n4 == 4 {{
        octet(out);
    }}
    w("\\n");

    w("BK|");
    let a: u32 = 0;
    while a < 6 {{
        if a > 0 {{
            w(",");
        }}
        wd(nr_delay_ms(a, 100, 1000, 0));
        a = a + 1;
    }}
    w("\\n");

    let s0: u32 = nr_delay_ms(2, 100, 1000, 0);
    let s1: u32 = nr_delay_ms(2, 100, 1000, 12345);
    let inb: u32 = 0;
    if s0 >= 300 && s0 <= 500 {{
        inb = 1;
    }}
    let dif: u32 = 0;
    if s0 != s1 {{
        dif = 1;
    }}
    w("BKS|"); wd(inb); w("|"); wd(dif); w("\\n");
    syscall4(60, 0, 0, 0);
}}
"""


@test
def test_dns_resolver_and_retry():
    """DNS resolver 端到端: 本机假 resolver 返回 A / NXDOMAIN, 首包丢弃后重试成功。

    **不依赖外网**: 假 resolver 与探针都在本机。超时那条走 3 次 120ms 的
    `SO_RCVTIMEO`; 重试那条由服务端只丢首包, 断言它**恰好**被问了 2 次。
    """
    with _FakeDNS() as srv:
        with tempfile.TemporaryDirectory() as tds:
            got = _kv(_run(_compile(_resolver_probe(srv.port), "dns_resolve",
                                    Path(tds)), timeout=30))
    assert got.get("A") == "4|203.0.113.7", f"A 记录不对: {got.get('A')!r}"
    assert got.get("NX") == "1", f"NXDOMAIN 没按 -1 返回: {got.get('NX')!r}"
    assert got.get("TMO") == "3", f"超时没按 -3 返回: {got.get('TMO')!r}"
    assert got.get("RETRY") == "4|198.51.100.9", f"重试后没拿到第二条: {got.get('RETRY')!r}"
    assert got.get("BK") == "75,150,300,600,750,750", \
        f"退避表不对: {got.get('BK')!r}"
    assert got.get("BKS") == "1|1", f"抖动不在界内或与种子无关: {got.get('BKS')!r}"
    assert srv.counts.get("retry.test") == 2, \
        f"首包丢弃后应恰好重试 1 次 (共 2 问): {srv.counts}"
    assert srv.counts.get("timeout.test") == 3, \
        f"超时应重发 2 次 (共 3 问): {srv.counts}"
    print("      dns resolver: A / NXDOMAIN / 超时 / 首包丢弃重试 全绿; 退避表逐项相等")


# ---------------------------------------------------------------- 入口

def main(argv: list[str] | None = None) -> int:
    return loment_suite.run(TESTS, "loment_internet_test", only=(argv[0] if argv else None))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
