#!/usr/bin/env python3
"""loment_potato_emit_test.py — 自举侧的 **Potato v5 发射** 逐字节判据（`docs/189` S1）。

对照面是 `tools/lomentc.py::emit_potato`：同一份源，自举驱动发的形式对象与参考实现发的
必须**逐字节相同**。形式对象不是"差不多就行"的那种产物 —— 它是**跨线契约的那一侧**
（`docs/147` §5 承诺过旧版可回放），差一个字节就是两个对象。

    stage1 <unit.lomt> --emit-potato     ←→     lomentc.emit_potato(...)

## 三条判据，各管一件事

1. `test_potato_emit_matches_reference` —— **语料上逐字节**。语料是**枚举的**
   （`COVERED`），而且 `test_every_example_is_decided` 钉住"`loment/examples` 下每一份
   要么在 `COVERED`、要么在 `REFUSED`、要么在 `SKIPPED` 里"。新加一份示例而没做决定会
   红在那一条 —— 这一格最怕的不是测错，是**新语料悄悄不测**。
2. `test_out_of_subset_is_refused_by_name` —— 子集外的每一条轴**点名拒绝**（退出码 1，
   话里出现那个轴的名字），而不是发一个空壳或者错壳出去。这一条是这一格的**下限**：
   绿在"覆盖的那片对"上不算数，还得保证"没覆盖的那片不会被静默糊过去"。
3. `test_seed_is_not_stale` —— 判据跑的是**种子链成的 stage1**。种子与树不同步时这一条
   先红，免得"绿"是在测上一版二进制（`loment_seed_test` 也管这件事，这里重说一遍是因为
   **这一格的绿完全依赖它**）。

用法: python tools/loment_potato_emit_test.py     （缺 clang 时 SKIP，退出码 0）
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import loment_suite  # noqa: E402
import lomentc  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
EX = ROOT / "loment" / "examples"

#: stage1 编一条大单元的**上限**。300 秒在 `lomcli.lomt` 上不够：2026-11-19/20 的
#: 门禁里这条命令在并行分片（`-j 4`、十片同时跑）下要 330–420 秒，于是
#: `loment_potato_emit_test` / `loment_cli_test` 双双超时（`#1770`）。本机同一份单元
#: 约 115 秒，所以这是**负载下的墙钟**，不是编译器真退化了。抬到 900 秒留出三倍余量。
STAGE1_TIMEOUT = 900

#: 这一格**覆盖**的语料: 单文件（不带 `use`）、非泛型、无 trait/impl 的那一片。
#: 逐份与参考实现比字节 —— 不挑"有代表性"的几份。
COVERED = (
    "bootprobe.lomt",
    "bytes.lomt",
    # ---- 命令单元（`docs/223`）：两种写法各一份，形式对象与参考实现逐字节比
    "cmd_hello.lomt",           # 形态 B：`pub fn loment_command()` + `command_main`
    "register_hello.lomt",      # 形态 A：`register <名字> { … }`
    "mathutil.lomt",
    "native.lomt",
    "native_agg.lomt",
    "native_bits.lomt",
    "native_brk.lomt",
    "native_cap.lomt",          # capability + guard(2) + revocable
    "native_concat.lomt",
    "native_entry.lomt",
    "native_match_full.lomt",
    "native_mem.lomt",
    "native_mut.lomt",          # `mut [u32]` / `[u32]` 形参 —— 类型渲染的边界
    "native_slice.lomt",
    "native_str.lomt",
    "native_trait.lomt",        # trait + 两个 impl —— `traits`/`impls` 的原始视图 +
                                # impl 方法的 `self`（改名 `__self` + 填接受者类型）
    # ---- 泛型**函数/类型**的单态化（`instances` 那一格 + 函数表被替换）
    "all_loment.lomt",          # `max_of_u32` —— 实例名 = 基名 + 实参类型
    "native_res.lomt",          # M7: 预置 `Result<T, E>` 的实例化（`Result_u32_u32`）——
                                # 枚举实例 + 签名里的改名 + `generics` 那三组
    "native_gen_sig.lomt",      # M7: 泛型 struct 的实例化（`Box_i32` / `Box_u32`）+ 字段替换,
                                # **两份实例**用来钉住"按串排序"（不排就会分叉）
    "native_gen.lomt",          # **字段访问当泛型实参**（`max(p.a, p.b)`）—— 参考实现按
                                # **字段**类型推（`p.a` → `u32`，于是实例名 `max_u32`），
                                # 这一格 2026-09-23 起也这么推（`pt_field_arg_ty`）。
                                # 泛型 struct 的字段类型**就是那个类型形参**时要换成**声明处
                                # 写的实参** —— 那一段 token 本来就在单元里，指回去即可。
    "demo.lomt",                # M-L0: `use "lom/fujr.lom"` —— `layouts` 那一格要**读那个 L0 文件**
                                # 并解析它的 `record`（Header/Section；字段按偏移排）
    "tour.lomt",                # 同上；同时带着 `Entry`/`Kind` 两张大表
    "selfcheck.lomt",
    "switch.lomt",              # 开关取值要进对象: `switches` 那一格
    "toolchain.lomt",
    "user_hello.lomt",
    # ---- 带 `use` 的（`imports` 那一格 + **根/依赖的边界**）
    "ahci.lomt",                # 一个依赖
    "allocator.lomt",           # 一个依赖 + const
    "native_chain.lomt",        # **链式泛型**（泛型函数体里再调泛型函数）—— 2026-09-23 起
                                # 不拒了：`outer<T>` 的实例 `outer_u32` 的体里那句
                                # `pick(a, b)` 推得出 `pick_u32`（M6 改成跑到**不动点**，
                                # 与参考实现那 8 轮同构）。实例的**创建顺序**也要对上。
    "fuc_node.lomt",            # 一个依赖
    "lumtui_demo.lomt",         # 五个 `use` —— 依赖的**传递闭包**共 6 份（`lumtui_font`
                                # 是被 `lumtui_layout` 拉进来的），顺序也要对上
)

#: **点名拒绝**的那些（文件 -> 拒绝话里必须出现的那个轴的名字）。
#: 每一条都对应 `loment/selfhost/potato.lomt` 头上写的那几条边界。
#:
#: **2026-09-23 起这里是空的** —— 原来唯一那条是 `native_chain.lomt`（链式泛型）。
#: 它现在**不拒了**：自举侧的 M6 改成了**跑到不动点**（走单元里的非泛型声明，再逐轮走
#: 新建**实例的体**，形参类型按实参换掉），于是 `outer_u32` 的体里那句 `pick(a, b)`
#: 推得出 `pick_u32` —— 与参考实现那 8 轮同构。它进了 `COVERED`，逐字节相同。
REFUSED: dict[str, str] = {}

#: 连**检查**都还没过的（与这一格无关，但必须有一格，否则"没做决定"那条判据会把它当成漏网）。
SKIPPED = {
    "native_raii.lomt": "自举检查器还不认 `Drop`（trait/impl 那一格之前的事）",
}

#: `loment/examples` 之外再点几份 —— 它们各自钉住一处在示例里**覆盖不到**的边界。
EXTRA_COVERED = (
    # 常量值的量级。`num.lomt` 的 `4294967296` 与 `hash.lomt` 的 `14695981039346656037`
    # 都**装不进 u32** —— 这一格第一版按 u32 累加，就在这里发出了回绕过的数（`value: 0`）。
    # 这三份是那次实测的**回归钉子**，不是随手挑的语料。
    "lompi/store/std/0.1.0/num.lomt",
    "lompi/store/std/0.1.0/hash.lomt",
    "lompi/store/std/0.1.0/f64bits.lomt",
    # 工具链核心库（`use <名字>` 两边的名字冲突规则就是它们定的）
    "loment/lib/num.lomt",
    "loment/lib/mem.lomt",
    # 自举侧自己的 IR 单元：`[u8; N]` / 切片 / 大段 const 都有
    "loment/selfhost/ir_mem.lomt",
    "loment/selfhost/ir_for.lomt",
    # ---- 借用类型（`docs/299`，#2122）：`&V` / `&mut V` / `&[u32]` / `&[u32; 2]` /
    # `&a [u32]` 的形参、返回与结构体字段。这一支曾经发成 `"type": "&"`（被引用类型
    # 丢掉），钉"参考与自举对借用参数逐字节一致"。
    "loment/selfhost/pos/borrow.lomt",        # `&V`/`&mut V` 形参 + `&u32` 字段 + `&[u32]`
    "loment/selfhost/pos/slice_borrow.lomt",  # `&[u32; 2]` + 区域标记返回 `&a [u32]`
                                              # （`choose lifetime_manual`）
    "loment/selfhost/ir_borrow.lomt",         # `&Holder` / `&mut u32` / `&u32` 解引用
    # 第九维 `fp`（`docs/348`）：函数类型的**渲染**（`(A,B)->C` 无空格）与
    # 闭包/包装函数在形态对象里的样子 —— 别的语料一份都没有函数类型。
    "loment/selfhost/fp/ir_fp.lomt",
    "loment/tools/lomsyscalls.lomt",
    # ---- 带依赖的库与工具（`imports` 那一格在真实规模上的样子）
    "lompi/store/host/0.1.0/fs.lomt",       # 一个依赖
    "lompi/store/std/0.1.0/text.lomt",      # 两个依赖 —— `imports` 的顺序要按依赖序
    "loment/tools/lomcli.lomt",             # 三个依赖、31 KB 的对象（这一格最大的语料）
    "loment/lib/lumtui.lomt",               # 11 KB、一大批 const 与 struct
    # `addin` 拉进来的开关设定：这一份是**仓库级 sweep 抓出来的**——
    # 参考实现走 `load_unit`（带开关预扫）时 `switches` 里有 addin 那条定义，
    # 而直接 `load()` 只有根自己那份。它钉住"这一格是**整个程序**的表"。
    "loment/examples/addin/main.lomt",
    # **嵌套泛型实参**（`Outer<Inner<u32>>`）—— 2026-09-23 起**支持**（`docs/147` §实例命名
    # 定义了嵌套实例名：`Outer_Inner__u32`，里层用两个下划线）。这一份是那次改动的钉子：
    # 它同时钉住**名字的规则**（`test_nested_instance_name_follows_the_rule`）与
    # **逐字节**（这一份进 `COVERED` 就自动比）。
    "loment/examples/nested_gen/main.lomt",
    # **四层梯各来一站**（`gc_ladder`, `docs/210` §2/§3）—— 这一份是 v10 的钉子：它是**唯一**
    # 一份 `choose gc_auto_alpha` 的语料，于是 `gc_ladder` 的 `l0`/`l1`/`l2` 都非零，
    # 两个实现数出来的**组成**才真的被比过。别的语料全是 `gc_manual`，那里三个数恒为 0 ——
    # 只比那些，"自举侧重推四层"这件事从没被验过。
    "loment/examples/gc_ladder/main.lomt",
    # **联网的四档宽度各来一站**（`net_ladder`, `docs/237`）—— 与上一份同一个道理：树里
    # 别处**一处联网站点都没有**（`docs/218` §1④ 实测 0 处），只有这一份能让四个数都非零，
    # 于是"两张号表（面与宽度档）在两个实现里数得一样"才真的被比过。
    "loment/examples/net_ladder/main.lomt",
)

#: 语料之外单独点的拒绝轴：`comefor` 与外部代码块都由**驱动器**拒（那不是这一格的判断，
#: 但必须是"点名拒绝"而不是"发个壳出去"）。
EXTRA_REFUSED = {
    "loment/comefor/def_dialect.lomt": "comefor",
    "loment/extblock/evil.lomt": "external code blocks",
    # `choose write grammar python` 那种源：自举侧的前门本来就收不了（docs/188 §7.1），
    # 与这一格无关，但"收不了"也要看得见。
    "loment/lib/lumtui_math.lomt": "grammar",
    # **数组/切片当泛型实参**（`Box<[u32]>`）—— 与"两边都拒"那一类同形。2026-09-23 查它的顺序
    # 值得记：**先问这东西能不能存在，再吵它叫什么** —— 它**没有名字规则**（`Box_[u32]` 不是
    # 标识符），但更前面的是**后端 M23**（struct 字段暂只支持标量）挡着，`Box<ptr>` 就证明了
    # 这条：名字没问题，IR 照样拒。两个实现现在都**点名拒**。
    # 2026-11-09 起自举侧**更早**就拒：检查器的 `chk_span_arg`（E41）在静态检查里点名，
    # 走不到形式对象那一句 —— 所以这里比的轴是它的话（`docs/299` §9）。
    "loment/examples/arg_shape/main.lomt": "自举侧还不收",
}

#: **类型面全表**（`#2122`）：每一行一种类型语法，配它该发出的形参类型串。
#:
#: 右边是**第三种意见** —— 从 `docs/299` 的规范化口径抄下来的字面量，不是从哪个实现
#: 跑出来的：切片借用（`&[T]` / `&mut [T]`）规范化成切片本身，数组借用（`&[T; N]`）
#: **不**规范化，区域标记（`&a T`）照写进串，泛型实参在形式对象里已经是**实例名**
#: （`Pair_u32_u32`）。两个实现一起错，这条也会红。
#:
#: 区域标记那一组的第一格 `a: [u32]` 是**区域名必须指向形参**（`docs/299` §5）：
#: `&a u32` 的 `a` 指的是形参 `a` 的借用区域，所以不能凭空写一个 `a`。
#:
#: **表里没有的两格**（各自有登记，不是漏了）：
#:   * `[Wrap<u32>]` / `[Wrap<u32>; 2]` / `&Wrap<u32>` / `&[Wrap<u32>]` —— 自举侧的实例
#:     改名是**整串精确匹配**（`pt_map_slice` 拿整段类型串查表），落在容器里的实例名
#:     不改；参考实现先单态化再发，给的是 `Wrap_u32`。放进来必然红 —— 在把改名做成
#:     结构化之前，这一格由 `#2164` 盯着。
#:   * `Wrap<Wrap<u32>>` / `Pair<Wrap<u32>, u32>` —— 嵌套泛型实参在自举检查器报 E0185，
#:     是**已登记的子集边界**（`tools/loment_crash_test.py` 那段注解），两边本来就不该一致。
TYPE_FORMS = (
    # (形参声明, 按声明顺序该出现的类型串)
    ("p: u32", ("u32",)),
    ("p: Pair<u32, u32>", ("Pair_u32_u32",)),
    ("p: [u32]", ("[u32]",)),
    ("p: mut [u32]", ("mut [u32]",)),
    ("p: [u32; 4]", ("[u32; 4]",)),
    ("p: &u32", ("&u32",)),
    ("p: &mut u32", ("&mut u32",)),
    ("p: &V", ("&V",)),
    ("p: &[u32]", ("[u32]",)),                 # 切片借用 -> 切片本身
    ("p: &mut [u32]", ("mut [u32]",)),
    ("p: &[u32; 4]", ("&[u32; 4]",)),          # 数组借用**不**规范化
    ("p: &mut [u32; 4]", ("&mut [u32; 4]",)),
    ("p: (u32) -> u32", ("(u32)->u32",)),      # 函数类型：逗号后无空格
    ("p: (u32, &u8) -> [u16]", ("(u32,&u8)->[u16]",)),
    # ---- 区域标记（`choose lifetime_manual`）
    ("a: [u32], p: &a u32", ("[u32]", "&a u32")),
    ("a: [u32], p: &mut a u32", ("[u32]", "&mut a u32")),
    ("a: [u32], p: &a [u32]", ("[u32]", "[u32]")),          # 区域不进串（放不下）
    ("a: [u32], p: &a [u32; 2]", ("[u32]", "&a [u32; 2]")),
    ("a: [u32], p: &a V", ("[u32]", "&a V")),
)


TESTS: list = []


def test(fn):
    TESTS.append(fn)
    return fn


def _stage1() -> Path | None:
    """种子 -> stage1（走发行包构建的同一条路）。seed 不新鲜时由 `_assert_seed_fresh` 报。"""
    try:
        import loment_dist  # noqa: PLC0415
        return loment_dist.build_stage1()
    except Exception as e:  # noqa: BLE001
        print(f"      SKIP: 拿不到 stage1 ({type(e).__name__}: {e})")
        return None


def _run(stage1: Path, rel: str) -> subprocess.CompletedProcess:
    return subprocess.run([str(stage1), rel, "--emit-potato"], cwd=str(ROOT),
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", shell=False, timeout=STAGE1_TIMEOUT)


def _want(rel: str) -> str:
    """参考实现给这份源发的对象 —— **走 CLI 那一个入口**（`lomentc.load_unit`）。

    两处不这么走就会**算的是另一件事**：

    * `load_unit` 里带**开关预扫**（`prescan_switches`）。直接 `load()` 的话
      `mod.switches` 只有**根自己那份**，而 `addin` 拉进来的开关设定不在里面 ——
      `loment/ examples/addin/main.lomt` 就是这么被扫出来的（参考 `[]`、
      自举侧有那条定义，两边"都算出了对象"却不是一个）。
    * `lom_root` 是 `--lom-root` 的默认值（**仓根**，不是 `loment/`）：`use "lom/fujr.lom"`
      那种 L0 布局是相对仓根找的，传错了会让 `layouts` 那一格静静地变成空表。
    """
    mod, deps = lomentc.load_unit(ROOT / rel, ROOT)
    return lomentc.emit_potato(mod, ROOT, deps)


@test
def test_seed_is_not_stale():
    """判据跑的是种子链成的 stage1 —— 种子过期就**先红这里**，别让绿落在旧二进制上。"""
    from loment_seed import reference_ir  # noqa: PLC0415
    seed = (ROOT / "loment" / "build" / "selfhost_driver.ll").read_text(encoding="utf-8")
    want = reference_ir()
    assert seed == want, (
        f"种子过期：盘上 {len(seed)}B vs 参考 {len(want)}B —— 跑 "
        f"`python tools/loment_seed.py --emit`（改了 driver 链就必须跟上）"
    )
    print(f"      种子与参考逐字符一致（{len(want)}B）")


@test
def test_potato_emit_matches_reference():
    """语料上逐字节相同 —— 这一格就是它。"""
    stage1 = _stage1()
    if stage1 is None:
        return
    ok = 0
    for name in COVERED:
        rel = f"loment/examples/{name}"
        want = _want(rel)
        r = _run(stage1, rel)
        assert r.returncode == 0, f"{name}: stage1 退出码 {r.returncode}，stderr={r.stderr[-300:]}"
        got = r.stdout
        if got != want:
            g, w = got.splitlines(), want.splitlines()
            i = next((k for k in range(min(len(g), len(w))) if g[k] != w[k]),
                     min(len(g), len(w)))
            raise AssertionError(
                f"{name}: 第 {i + 1} 行不同\n  盘: {g[i] if i < len(g) else '<eof>'!r}\n"
                f"  参: {w[i] if i < len(w) else '<eof>'!r}")
        ok += 1
    for rel in EXTRA_COVERED:
        want = _want(rel)
        r = _run(stage1, rel)
        assert r.returncode == 0, f"{rel}: stage1 退出码 {r.returncode}，stderr={r.stderr[-300:]}"
        got = r.stdout
        if got != want:
            g, w = got.splitlines(), want.splitlines()
            i = next((k for k in range(min(len(g), len(w))) if g[k] != w[k]),
                     min(len(g), len(w)))
            raise AssertionError(
                f"{rel}: 第 {i + 1} 行不同\n  盘: {g[i] if i < len(g) else '<eof>'!r}\n"
                f"  参: {w[i] if i < len(w) else '<eof>'!r}")
        ok += 1
    print(f"      {ok} 份单元的形式对象与参考实现逐字节相同")


@test
def test_type_forms_match_reference_byte_for_byte():
    """类型面**逐支**对齐（`#2122`）：每个写法一份最小单元。

    `test_potato_emit_matches_reference` 只在**语料**上比 —— `#2122` 漏的正是"语料里
    没有一份带借用形参"，于是那条判据绿着、缺口也绿着。这里把类型语法按分支列出来，
    漏一支就红在那一支的写法上。断言分两半：先钉**串**（`TYPE_FORMS` 的第三种意见，
    两个实现一起错也逃不掉），再钉**字节**（自举侧发的整个对象与参考实现相同）。
    """
    stage1 = _stage1()
    if stage1 is None:
        return
    pre = (
        "module typeforms\n"
        "choose lifetime_manual\n"
        "choose fp\n"
        "\n"
        "struct V {\n    a: u32,\n}\n"
        "\n"
        "struct Wrap<T> {\n    v: T,\n}\n"
        "\n"
        "struct Pair<A, B> {\n    a: A,\n    b: B,\n}\n"
        "\n"
    )
    with tempfile.TemporaryDirectory(prefix="loment-typeforms-") as td:
        for i, (decl, want) in enumerate(TYPE_FORMS):
            p = Path(td) / f"tf{i}.lomt"
            p.write_text(pre + f"fn take({decl}) -> u32 {{\n    return 0;\n}}\n",
                         encoding="utf-8")
            rel = p.relative_to(ROOT).as_posix() if p.is_relative_to(ROOT) else str(p)
            ref = _want(rel)
            got = tuple(q["type"] for q in json.loads(ref)["functions"][0]["params"])
            assert got == want, f"{decl!r}: 形参类型串 {list(got)} != 期望 {list(want)}"
            r = _run(stage1, rel)
            assert r.returncode == 0, (
                f"{decl!r}: stage1 退出码 {r.returncode}，stderr={r.stderr[-300:]}")
            if r.stdout != ref:
                g, w = r.stdout.splitlines(), ref.splitlines()
                j = next((k for k in range(min(len(g), len(w))) if g[k] != w[k]),
                         min(len(g), len(w)))
                raise AssertionError(
                    f"{decl!r}: 第 {j + 1} 行不同\n"
                    f"  盘: {g[j] if j < len(g) else '<eof>'!r}\n"
                    f"  参: {w[j] if j < len(w) else '<eof>'!r}")
    print(f"      {len(TYPE_FORMS)} 种类型语法逐支对齐（串 + 逐字节）")


@test
def test_out_of_subset_is_refused_by_name():
    """子集外必须**点名拒绝**：退出码 1 + 话里出现那个轴的名字。"""
    stage1 = _stage1()
    if stage1 is None:
        return
    n = 0
    for name, axis in REFUSED.items():
        rel = f"loment/examples/{name}"
        ref = None
        try:
            ref = _want(rel)
        except Exception:  # noqa: BLE001
            pass
        if ref is None:
            # 参考实现自己都发不出来（那这一份就不该挂在"拒绝"名下）—— 挪去 SKIPPED。
            raise AssertionError(f"{name}: 参考实现发不出对象，它不属于 `REFUSED`（挪到 `SKIPPED`）")
        r = _run(stage1, rel)
        assert r.returncode != 0, f"{name}: 在子集外却发了对象（静默的那种错）"
        assert axis in r.stderr, f"{name}: 拒绝话里没有轴 {axis!r}：{r.stderr[-200:]!r}"
        n += 1
    for rel, axis in EXTRA_REFUSED.items():
        r = _run(stage1, rel)
        assert r.returncode != 0, f"{rel}: 在子集外却发了对象"
        assert axis in r.stderr, f"{rel}: 拒绝话里没有轴 {axis!r}：{r.stderr[-200:]!r}"
        n += 1
    print(f"      {n} 份子集外的单元各自点名拒绝（没有一个静默发出去）")


@test
def test_nested_instance_name_follows_the_rule():
    """**嵌套泛型实参**（`Outer<Inner<u32>>`）：实例名按 `docs/147` §「实例命名」——
    **分隔的长度 = 嵌套深度**（一层 `_`、两层 `__`）。

    这条判据 2026-09-23 之前叫 `test_nested_generic_is_refused_by_both`，钉的是"**两边都
    发不出来**"：参考实现按旧规则把名字拼成 `Outer_Inner<u32>`（`<` `>` 还在里面，**不是
    标识符**），被它**自己的**形式对象自检拒掉。`docs/147` 定了命名规则之后两边都能发了，
    判据随之从"两边都拒"改成"**名字按规则**"。

    ⚠ 钉在**名字**上、不是"能跑就行"：`Outer_Inner__u32`（一个嵌套实参）与
    `Outer<Inner, u32>` → `Outer_Inner_u32`（两个实参）**不能撞名**，这条就是那道线 ——
    只写"发得出来"的话，撞名了也看不出来。
    """
    d = json.loads(_want("loment/examples/nested_gen/main.lomt"))
    got = {i["name"]: i["args"] for i in d["instances"] if i["kind"] == "type"}
    want = {"Inner_u32": ["u32"], "Outer_Inner__u32": ["Inner_u32"]}
    assert got == want, f"嵌套实例名/实参不符规则：{got}（应为 {want}）"
    print("      嵌套实例名：Outer<Inner<u32>> -> Outer_Inner__u32（与两实参的 …_u32 不撞）")


@test
def test_non_scalar_generic_arg_refused_by_name():
    """**数组/切片当泛型实参**（`Box<[u32]>`）：两个实现都**点名拒**，且参考侧**不再是内部错误**。

    这条钉两件事：

    1. **参考侧给的是有名字的拒绝**，不是"形式对象自检失败"那种崩（2026-09-23 之前它是后者：
    名字拼成 `Box_[u32]`、被它自己的校验器拒掉）。**内部错误是工具在说自己坏了** —— 修法
    是让它把话说清，不是让人去读自检输出。
    2. **理由里带着真正的卡点**：结构体的字段类型目前只支持标量（用户看到的是这句话，
   不是内部里程碑号 —— `#484`）。顺序很重要 ——
    **先问这东西能不能存在，再争它叫什么**：`Box<ptr>` 是证据（名字完全没问题，IR 照样拒）。
    """
    rel = "loment/examples/arg_shape/main.lomt"
    p = ROOT / rel
    mod = lomentc.load(p)
    deps = lomentc.resolve_deps(mod, ROOT, p.parent, entry=p)
    assert not lomentc.check(mod, deps=deps), "夹具本身要能过检查 —— 出界的是形式对象那一层"
    got = None
    try:
        lomentc.emit_potato(mod, ROOT, deps)
    except Exception as e:  # noqa: BLE001
        got = str(e)
    assert got is not None, "参考实现居然发出来了？那这一格要重判"
    assert "形状" in got, f"参考侧的拒绝话里没有那个轴：{got[:200]}"
    assert "自检失败" not in got, f"参考侧又退回**内部错误**了（该是点名拒）：{got[:200]}"
    assert "只支持标量" in got, f"拒绝话里该带上真正的卡点（字段类型只支持标量）：{got[:200]}"
    print("      Box<[u32]>：参考侧与自举侧都**点名拒**（真正卡点是字段类型只支持标量，不是命名）")


@test
def test_flomtc_true_changes_nothing_but_the_path():
    """`flomtc`（`docs/350`，第十维）：只换编译路径，**产物逐字节相同**，也不进 Potato。

    两份同一源，只差一行 `choose flomtc_true`：

    * 参考侧 Potato 相同；
    * 自举 `--emit-potato` 相同，且都等于参考；
    * Potato 里**没有** `flomtc` 这一格 —— 与 `mode`/`gc` 那种"必填"相反：
      它说的是**这份产物是怎么被编出来的**，不是这份产物的性质。

    语料带一个**声明了但没调用**的泛型函数：这正是快路径要跳过的形状
    （跳过 `pt_mono_all` 与参考侧的 deepcopy 都只在这里发生）。
    """
    stage1 = _stage1()
    if stage1 is None:
        return
    body = ("module flomtc_probe\n{ch}\n"
            "fn pick<T>(a: T, b: T) -> T {{\n    return a;\n}}\n\n"
            "fn _start() {{\n}}\n")
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)
        pots = {}
        for tag, ch in (("off", ""), ("on", "choose flomtc_true")):
            p = td / f"{tag}.lomt"
            p.write_text(body.format(ch=ch), encoding="utf-8", newline="\n")
            mod, deps = lomentc.load_unit(p, ROOT)
            errs = lomentc.check(mod, deps=deps)
            assert not errs, f"{tag}: 参考侧检查失败 {errs[:2]}"
            pots[tag] = lomentc.emit_potato(mod, ROOT, deps)
            r = _emit_potato_on(stage1, p)
            assert r.returncode == 0, f"{tag}: 自举拒绝 {r.stderr[-300:]}"
            assert r.stdout == pots[tag], f"{tag}: 自举与参考不同"
            assert "flomtc" not in json.loads(pots[tag]), (
                "flomtc 进了 Potato —— 它是编译路径开关，不是产物性质")
        assert pots["off"] == pots["on"], "flomtc_true 改变了产物"
    print("      flomtc_false / flomtc_true：参考与自举两侧逐字节相同")


@test
def test_flomtc_true_leaves_every_covered_example_byte_identical():
    """**全部覆盖语料**上，`flomtc_true` 的 Potato 与 IR 与默认档逐字节相同。

    前一条只钉一份小探针；这一条把 `COVERED` 的每一份单文件示例都过一遍 ——
    泛型、能力域、聚合、字符串、命令单元都在里面，快路径的每一处分支都会碰到。

    开关写在 **`module` 那一行**、不新增行：IR 的临时名带行号，插一行会让它们整体
    位移（那是 IR 的既有性质，与 flomtc 无关）。所以这一条比较的是"路径不同、字节
    相同"，不带探针自身的扰动。
    """
    import re

    import potato_from

    orig = potato_from.front_door

    def emit_one(rel: str, on: bool):
        path = (ROOT / rel).resolve()

        def patched(p):
            fu = orig(p)
            if on and Path(p).resolve() == path:
                m = re.search(r"^(module[^\n]*)\n", fu.source, re.M)
                if m:
                    fu.source = (fu.source[:m.start()] + m.group(1)
                                 + " choose flomtc_true\n" + fu.source[m.end():])
            return fu

        potato_from.front_door = patched
        try:
            mod, deps = lomentc.load_unit(path, ROOT)
            if lomentc.check(mod, deps=deps):
                return None
            return (lomentc.emit_potato(mod, ROOT, deps),
                    lomentc.emit_llvm(mod, ROOT, deps))
        finally:
            potato_from.front_door = orig

    same = 0
    for name in COVERED:
        rel = f"loment/examples/{name}"
        a = emit_one(rel, False)
        if a is None:
            continue
        b = emit_one(rel, True)
        assert b == a, f"{name}: flomtc_true 改变了产物"
        same += 1
    assert same >= 30, f"只比到 {same} 份示例 —— COVERED 缩水了，先解释再改这条"
    print(f"      {same} 份示例：flomtc_false / flomtc_true 的 Potato 与 IR 逐字节相同")


@test
def test_every_example_is_decided():
    """`loment/examples` 下**每一份**都得有一个说法：覆盖 / 拒绝 / 跳过。

    没有这一条，这一格的"绿"会被**新增一份没测到的示例**悄悄稀释 —— 而这一格最怕的
    正是"少测了却不知道"。新加一份示例时必须在这里显式表态。
    """
    decided = set(COVERED) | set(REFUSED) | set(SKIPPED)
    have = {p.name for p in EX.glob("*.lomt")}
    undecided = sorted(have - decided)
    assert not undecided, f"这些示例还没被这一格表态（加进 COVERED/REFUSED/SKIPPED）: {undecided}"
    stale = sorted(decided - have)
    assert not stale, f"这些名字在列表里但文件没了: {stale}"
    missing = sorted(m for m in SKIPPED if m not in have)
    assert not missing, f"SKIPPED 里有不存在的文件: {missing}"
    print(f"      {len(have)} 份示例全部有说法（{len(COVERED)} 覆盖 / "
          f"{len(REFUSED)} 拒绝 / {len(SKIPPED)} 跳过）")


@test
def test_lspe_ledger_matches_on_guards_and_indices():
    """E1/E2/E3/E4 四族站点都在场：两侧台账逐字节相同（`docs/262` §8）。

    这份源故意把 E1/E2/E3/E4 的站点都放进去：guard、字面量/非字面量下标、`free`
    （有可达的用，所以 `Alive` 不证）、未初始化 `let`（赋值后读）、一个 deref-only
    被调（`Interproc`）、一个泄漏首参的被调（洞），以及一个**带 `lspe pass` 的被调**
    （摘要 `Unchecked` ⇒ 调用点不证，`#786` 第 3 条）。
    `Exclusive` 的孪生不在这份夹具里：自举侧前门目前对 `&mut` 实参直接报 E15，
    到不了台账那一层（那是前门的差，不是普查的差）。
    """
    s1 = _stage1()
    if s1 is None:
        return
    src = (
        "module lspe_q1\n\n"
        "choose runtime\n"
        # ⚠ **这份夹具故意含一处"用完再放"**（`free(q)` 之后 `deref(q)`）—— 它要的就是
        # 那条 `free` 站点上的 LSPE 台账。而 LMS 第 1 级（E029）从 2026-10-18 起
        # **默认开着**（默认档 `lms_full`），会把这份源直接拒掉。所以这里显式降到
        # 「只要管理器」那一档：关掉的是那条检查，不是这份夹具要测的东西
        # （`docs/270` §6 的"逐条改，不放宽"）。
        "choose lms_manage_only_admin\n\n"
        "capability d : disk[0..8]\n\n"
        "fn deref(p: ptr) -> u32 {\n"
        "    return load8(p, 0);\n"
        "}\n\n"
        "fn leak(p: ptr) -> ptr {\n"
        "    return p;\n"
        "}\n\n"
        # 带旁路的被调：摘要变成 `Unchecked`（`#786` 第 3 条），于是 `checked(q)` 那个
        # 调用点**不证**。这一格两侧必须同样地不给证明（安全表是从 token 流算的，
        # 自举侧摘表那一步在 `lspe_drop_unchecked`）。
        "fn checked(p: ptr) -> u32 {\n"
        "    lspe pass \"caller checked\" {\n"
        "        return load8(p, 0);\n"
        "    }\n"
        "}\n\n"
        "fn f(a: [u32; 4], i: u32, q: ptr) -> u32 {\n"
        "    guard d(i);\n"
        "    let x: u32 = a[0];\n"
        "    let u: u32;\n"
        "    u = 3;\n"
        "    free(q);\n"
        "    let y: u32 = deref(q);\n"
        "    let c: ptr = leak(q);\n"
        "    let z: u32 = checked(q);\n"
        "    lspe pass \"manual bound check\" {\n"
        "        let p1: u32 = a[1];\n"
        "    }\n"
        "    return a[i] + x + u + y + z + p1;\n"
        "}\n"
    )
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "lspe_q1.lomt"
        p.write_text(src, encoding="utf-8", newline="\n")
        r = _run(s1, str(p))
        assert r.returncode == 0, r.stderr[-400:]
        want = _want(str(p))
    assert r.stdout == want, "LSPE 台账在两侧不一致"


@test
def test_lspe_bounds_sites_match_on_both_implementations():
    """LMS g1 的内联界检查是两个实现的**同一批** `bounds` 站点（`#1021`）。

    它没有自己的语法：两侧都只能从 token 形状认（`let p: ptr = alloc(<常量>)` 之后的
    `load8` / `store8`）。这条钉的是"认出来的条数一样"—— 参考侧的数还另有一条判据
    （`lomentc_test`）与 IR 里的 `icmp ult i32 …, <const>` 对账。
    """
    s1 = _stage1()
    if s1 is None:
        return
    src = (
        "module lspe_bounds\n\n"
        "choose runtime\n\n"
        "fn f() -> u32 {\n"
        "    let p: ptr = alloc(16);\n"
        "    store8(p, 0, 1);\n"
        "    let a: u32 = load8(p, 15);\n"
        "    free(p);\n"
        "    return a;\n"
        "}\n"
    )
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "lspe_bounds.lomt"
        p.write_text(src, encoding="utf-8", newline="\n")
        r = _run(s1, str(p))
        assert r.returncode == 0, r.stderr[-400:]
        want = _want(str(p))
    assert r.stdout == want, "bounds 站点在两侧的台账不一致"
    lp = json.loads(want)["lspe"]
    assert lp["per_kind"].get("InBounds") == "2/2", lp


@test
def test_lspe_effect_sites_match_on_both_implementations():
    """E11 的效应站点在两侧台账里逐字节相同（`docs/341` §11 / A2c）。

    能**编译通过**的效应源里只有三种站点：`effect_decl`（每个 `effect`）、`row`
    （每个 `fn`）、`row_call`（每个本单元调用点）。`perform` / `handle` / `resume`
    在这一版是 E023（拒编），到不了发射这一层 —— 与参考实现同一条边界。

    这份夹具把三种都放进去了：声明的行盖住了推断（`g`）、没写行（`h`）、
    声明的行**盖不住**被调方的行（`f`：行写 `B`，而 `g` 要 `A`）。
    最后一种让一个 `row` 与一个 `row_call` 同时落在 UNDECIDED 上。级别也一起验：
    `Typed` 从 L1 起、`Interproc` 从 L2 起（`docs/262` §5.6）。
    """
    s1 = _stage1()
    if s1 is None:
        return
    src = (
        "module lspe_eff\n\n"
        "choose lspe_effects_true\n\n"
        "effect A {\n"
        "    fn a() -> ();\n"
        "}\n\n"
        "effect B {\n"
        "    fn b() -> ();\n"
        "}\n\n"
        "fn g(x: u32) -> u32 effects A {\n"
        "    return x;\n"
        "}\n\n"
        "fn h(x: u32) -> u32 {\n"
        "    let n: u32 = g(x);\n"
        "    return n;\n"
        "}\n\n"
        "fn f(x: u32) -> u32 effects B {\n"
        "    let n: u32 = g(x);\n"
        "    return n;\n"
        "}\n"
    )
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "lspe_eff.lomt"
        p.write_text(src, encoding="utf-8", newline="\n")
        for lvl, want_counts in ((3, "5/7"), (1, "4/7"), (0, "3/7")):
            r = subprocess.run([str(s1), str(p), "--emit-potato",
                                "--lspe-level", str(lvl)], cwd=str(ROOT),
                               capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=STAGE1_TIMEOUT, shell=False)
            assert r.returncode == 0, r.stderr[-400:]
            mod, deps = lomentc.load_unit(p, ROOT, lspe_level=lvl)
            want = lomentc.emit_potato(mod, ROOT, deps)
            assert r.stdout == want, f"lvl {lvl}: 台账在两侧不一致"
            got = json.loads(want)["lspe"]["per_kind"].get("EffectAllowed")
            assert got == want_counts, f"lvl {lvl}: EffectAllowed {got} != {want_counts}"


#: **从表的大小反推输入**（FujoJTOP/loment#774）。三处容量各配一份**刚好越过**
#: 边界的最小源：1537 个局部变量（`PT_EMAX = 1536`）、33 个带 `alloc` 的循环
#: （`PT_GLRMX = 32`）、17 个字段的 `record`（`PT_FMAX = 16`）。
#:
#: 这一条判的是 `#774` 要的形状：**不是**"编译成功"，而是**编译器带着一句点名的
#: 诊断退出**。改之前三份都是"退出码 0 + 一份看起来正常的对象"（17 字段那份的
#: `layouts` 名字/尺寸都是错的，33 循环那份把第 33 个分配算成 L3 而与参考实现分叉）。
def _emit_potato_on(stage1: Path, p: Path) -> subprocess.CompletedProcess:
    return subprocess.run([str(stage1), str(p), "--emit-potato"], cwd=str(ROOT),
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", shell=False, timeout=STAGE1_TIMEOUT)


@test
def test_capacity_bounds_fail_closed_by_name():
    """越过三张表的上界时，编译器**点名拒**，不静默截断/写穿（`#774`）。"""
    stage1 = _stage1()
    if stage1 is None:
        return
    with tempfile.TemporaryDirectory() as tds:
        td = Path(tds)

        # ① 局部变量表：1537 个 `let`。`pt_env_put` 原先静默丢第 1537 个。
        loc = ("module cap_locals\nchoose runtime\n"
               "fn g<T>(x: T) -> T { return x; }\n"
               "fn f() {\n"
               + "".join(f"    let a{i}: u32 = {i % 100};\n" for i in range(1537))
               + "}\nfn _start() {\n}\n")
        p = td / "cap_locals.lomt"
        p.write_text(loc, encoding="utf-8", newline="\n")
        r = _emit_potato_on(stage1, p)
        assert r.returncode != 0, "1537 个局部变量居然编过了 —— `PT_EMAX` 的守卫没落地"
        assert "1536 locals or parameters" in r.stderr, \
            f"拒绝了，但没点名是哪张表: {r.stderr[-300:]}"

        # ② 纪元范围表：33 个各自带 `alloc` 的循环。原先停在 32，剩下那个算 L3。
        loops = ("module cap_loops\nchoose runtime\nchoose gc_auto_alpha\n"
                 "fn g<T>(x: T) -> T { return x; }\n"
                 "fn f(sz: u32) {\n"
                 + "".join(
                     f"    let i{i}: u32 = 0;\n"
                     f"    while i{i} < 3 {{\n"
                     f"        let b{i}: ptr = alloc(sz);\n"
                     f"        store8(b{i}, 0, 1 as u8);\n"
                     f"        i{i} = i{i} + 1;\n"
                     f"    }}\n"
                     for i in range(33))
                 + "}\nfn _start() {\n}\n")
        p = td / "cap_loops.lomt"
        p.write_text(loops, encoding="utf-8", newline="\n")
        r = _emit_potato_on(stage1, p)
        assert r.returncode != 0, "33 个纪元循环居然编过了 —— `PT_GLRMX` 的守卫没落地"
        assert "32 loop bodies" in r.stderr, \
            f"拒绝了，但没点名是哪张表: {r.stderr[-300:]}"

        # ③ L0 字段表：17 个字段的 `record`。原先 `nf` 越表、读出垃圾，对象里
        #    名字与尺寸都不对（而退出码是 0）。
        lp = td / "cap_rec.lom"
        lp.write_text(
            "module cap_l0\n"
            "record R layout(packed, size=76, endian=little) {\n"
            + "".join(f"  f{i} : u32 @{i * 4}\n" for i in range(17))
            + "}\n", encoding="utf-8", newline="\n")
        use = ("module cap_rec\nchoose runtime\n"
               f'use "{lp.as_posix()}"\n'
               "fn _start() {\n}\n")
        p = td / "cap_rec.lomt"
        p.write_text(use, encoding="utf-8", newline="\n")
        r = _emit_potato_on(stage1, p)
        assert r.returncode != 0, "17 字段的 record 居然编过了 —— `PT_FMAX` 的守卫没落地"
        assert "16 fields" in r.stderr, \
            f"拒绝了，但没点名是哪张表: {r.stderr[-300:]}"
    print("      PT_EMAX / PT_GLRMX / PT_FMAX：越界三份都点名拒")


@test
def test_alpha_block_scope_potato_matches_reference():
    """`docs/353`：alpha 语料的 Potato 与参考逐字节同（含 E12 `ReclaimScoped`）。

    这一条走**整条自举链**：驱动认 `choose write grammar tur2027.1Alpha`、checker 过、
    codegen 发 IR、`potato.lomt` 的 `pt_reclaim_census` 数站点。参考侧是
    `lomentc.load_unit` + `emit_potato`。
    """
    stage1 = _stage1()
    if stage1 is None:
        return
    for rel in ("loment/selfhost/ir_scope.lomt",
                "loment/selfhost/ir_scope_gc.lomt"):
        want = _want(rel)
        r = _run(stage1, rel)
        assert r.returncode == 0, f"{rel}: stage1 退出码 {r.returncode}，stderr={r.stderr[-400:]}"
        got = r.stdout
        if got != want:
            g, w = got.splitlines(), want.splitlines()
            i = next((k for k in range(min(len(g), len(w))) if g[k] != w[k]),
                     min(len(g), len(w)))
            raise AssertionError(
                f"{rel}: 第 {i + 1} 行不同\n  盘: {g[i] if i < len(g) else '<eof>'!r}\n"
                f"  参考: {w[i] if i < len(w) else '<eof>'!r}")
    print("      alpha 语料：自举 Potato 与参考逐字节一致（含 E12 站点）")


def main() -> int:
    return loment_suite.run(TESTS, "loment_potato_emit_test")


if __name__ == "__main__":
    sys.exit(main())
