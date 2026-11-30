#!/usr/bin/env python3
# lomentc.py — L1 Loment 编译器 v0 (docs/143)
#
# Loment = L0 接口层 (.lom 布局/契约) + 行为 (函数) + 能力声明。
# v0 策略 (docs/140 §4): 语法是 Rust 的严格子集 —— 不发明语法, 规避 LLM 零语料;
# 先转译到 Rust, 不写后端 —— 可行性判据 = 不写后端就能跑。
#
# 用法:
#   python tools/lomentc.py foo.lomt --emit-rust out.rs
#   python tools/lomentc.py foo.lomt --emit-potato out.json
#   python tools/lomentc.py foo.lomt --check          # 生成物与磁盘对账
#
# 退出码: 0 = 成功 / 1 = 语法或语义错误 / 2 = 用法错误。

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import sys
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lomc  # noqa: E402
#: 版次表的**单一真源**（`potato_from`）。这里只借 `DEFAULT_EDITION`：函数签名的
#: 缺省值不该各自写死一个旧版次名 —— 那会让"默认 = 最新"分散成七处手动同步。
import potato_from  # noqa: E402

# LSPE 是独立子系统（`loment/lspe/`）：编译器只导入它的语义面与求解器，不在这里定义它们。
sys.path.append(str(Path(__file__).resolve().parents[1] / "loment"))
import lspe  # noqa: E402

Tok = lomc.Tok
LomError = lomc.LomError

INT_TYPES = ("u8", "u16", "u32", "u64", "i8", "i16", "i32", "i64")
TYPES = INT_TYPES + ("bool", "str", "ptr", "()")

# 内建函数: 名字 -> (参数类型, 返回类型) —— 由两后端各自降级 (M1/M2)
BUILTINS = {
    "str_len": (("str",), "u32"),
    "str_eq": (("str", "str"), "bool"),
    "str_concat": (("str", "str"), "str"),   # M2
    "str_num": (("u32",), "str"),            # 2026.3: 无符号十进制 -> str（插值的底）
    # 2026.3: 插值的两种取值（`docs/341`）。签名的实参类型只是占位 —— 两者都收
    # `str` / `bool` / 任意整型，真正的检查在 `_walk_expr` 里各一条。
    "str_show": (("str",), "str"),
    "str_repr": (("str",), "str"),
    # 2026.3: 插值的宽度 / 补零（`docs/341` §7）。`align`：0 = 左、1 = 右、2 = 居中。
    "str_pad": (("str", "u32", "u8", "u32"), "str"),
    "str_byte": (("str", "u32"), "u32"),
    "panic": (("u32",), "u32"),  # M19: 不可返回 (类型仅占位)
    "alloc": (("u32",), "ptr"),  # M15
    "free": (("ptr",), "u32"),
    "load8": (("ptr", "u32"), "u32"),
    "store8": (("ptr", "u32", "u8"), "u32"),
    "atomic_add": (("ptr", "u32"), "u32"),  # M21
    "inb": (("u16",), "u32"),               # M20 (仅 Rust 路径)
    "outb": (("u16", "u8"), "u32"),
    "get_bits": (("u8", "u32", "u32"), "u8"),        # M22: 位域读
    "set_bits": (("u8", "u32", "u32", "u8"), "u8"),  # M22: 位域写
    "str_ptr": (("str",), "ptr"),                    # M67: str 数据指针 (syscall 用)
    "print": (("str",), "u32"),                      # 写 stdout: write(1, ptr, len)
    # 本程序读的是 **Tur 的哪一版**（`docs/296` §1.1）。值是规范名，编译期定死。
    "tur_edition": ((), "str"),
    "ptr_add": (("ptr", "u32"), "ptr"),              # M73: 指针字节偏移
    "ptr_sub": (("ptr", "u32"), "ptr"),
    "syscall4": (("u64", "u64", "u64", "u64"), "i64"),  # M67: nr, a0..a2 (rax/rdi/rsi/rdx)
    # `docs/375` §3：带**类型化指针槽**的 syscall。第三个实参声明成 `ptr`，lowering **不**
    # 做 ptrtoint —— dismemory 下令牌原样进寄存器，运行期按号解码。普通档里它就是一个
    # 地址，语义与 syscall4 同。
    "syscall4p": (("u64", "u64", "ptr", "u64"), "i64"),
    "syscall6p": (("u64", "u64", "ptr", "u64", "u64", "u64"), "i64"),
    "syscall6": (("u64", "u64", "u64", "u64", "u64", "u64"), "i64"),  # M72: nr, a0..a4
    # M72+: nr + a0..a5 —— 名字里的数就是**值**的个数（与 syscall4 / syscall6 同一约定），
    # 所以 7 = nr + 6 个实参，正好把 Linux 的六个实参寄存器（rdi/rsi/rdx/r10/r8/**r9**）用满。
    # 为什么非要有它：`sendto`(44) 与 `recvfrom`(45) 的第 6 个实参是 `socklen_t`，
    # 在 syscall6 上**没有地方放**（递过去的是寄存器里的残留值）—— 于是"带地址的 UDP"
    # 从 Loment 源码里写不出来（`docs/217` §5 点名的那个缺口，`docs/220` 关掉它）。
    "syscall7": (("u64", "u64", "u64", "u64", "u64", "u64", "u64"), "i64"),
    # M84: 真线程 (docs/245)。**入口是编译期的名字**（字符串字面量）—— 子线程落地后
    # **直接** `call @名字`，不是间接调用，所以静态调用图一个字不动（`docs/208` 那两条
    # 承重门禁的前提不破）。这也是它与"函数指针"（线 B）分家的那条线：这里没有地址，
    # 只有一个由产物写死的调用边。
    # 第四个实参是**完成通知地址**（0 = 不要通知）：子线程在入口返回**之后**原子加一
    # 并 `futex_wake` 那一个地址，然后才 exit。为什么非要有它：子线程的尾声是**编译器
    # 发的**（入口一 return 就 exit），所以**工作线程没有机会在返回之后跑任何代码** ——
    # 没有一个自动的通知点，`join` 就只能靠"工作线程自己记得喊一声"，忘了就是挂死。
    # 只在 ELF/lomelf 目标可用（Windows 没有 `clone`）；PE 目标报错并点名，不静默错编。
    "thread_spawn": (("str", "u64", "u64", "u64"), "i64"),
}
BUILTIN_DIVERGES = ("panic",)  # 求值后不可继续 (M19)

#: **只在 Tur 2 是内建**的那些（`docs/296` §2.7）。Tur 1 里这些名字是普通标识符 ——
#: 用户自己定义的 `fn print_num` 不会被顶掉，所以查表时不能把它们并进 `BUILTINS`。
#: 解析器见到 `tur2026.2` 里这些名字的调用会给 AST 打一个 `tur2=True`，三处查表
#: （`expr_type` / `_walk_expr` / 发射器）都认那个标记。
#: 继承 Tur 2 全部语法/内建的版次（版次是累积的：2026.3 ⊃ 2026.2 ⊃ 2026.1）。
TUR2_PLUS = ("tur2026.2", "tur2026.3", "tur2027.1Alpha")

#: **2026.3 及以后**（版次累积）。开新版时把它加进来，
#: 别写成 `profile >= "..."`：规范名是字符串，词法序不是版次序。
TUR3_PLUS = ("tur2026.3", "tur2027.1Alpha")

#: **块作用域版次**（`docs/353`）。只有这一个 alpha 版次开启：
#: 所有带花括号的体都是词法作用域、允许嵌套遮蔽、同块重复声明报错、
#: 独立 `{ … }` 块是合法语句。旧版次（含默认的 `tur2026.3`）保持原来的
#: 函数级泄漏语义 —— 冻结版次的兼容承诺（LLS §26.1）对它们有效。
BLOCK_SCOPE_EDITIONS: tuple[str, ...] = ("tur2027.1Alpha",)


def block_scope_on(profile: str) -> bool:
    return profile in BLOCK_SCOPE_EDITIONS

TUR2_BUILTINS: dict[str, tuple[tuple[str, ...], str]] = {
    "print_num": (("i64",), "u32"),
}


def _builtin_sig(e) -> tuple[tuple[str, ...], str] | None:
    """这次调用解析成哪个内建签名；`None` = 不是内建（按用户函数走）。"""
    if e.name in BUILTINS:
        return BUILTINS[e.name]
    if getattr(e, "tur2", False):
        return TUR2_BUILTINS.get(e.name)
    return None

#: **产物的版次元数据**（`docs/296` §1.1）：每份 IR 发一个外部可见的只读全局，
#: 内容是 `LOMENT-TUR:` + 规范版次名 + NUL。两个用途：
#:   * 运行期 —— `tur_edition()` 内建返回冒号之后那一段（`ptr`/`len` 都从这一条来）；
#:   * 事后 —— `loment version <exe>` 在二进制里找这个标记，报出它属于哪一版。
#: **不靠 `.note` 段**：两只链接器都不必为它动布局，ELF/PE 两侧同一条路。
_TUR_MAGIC = "LOMENT-TUR:"
_TUR_MAGIC_LEN = len(_TUR_MAGIC)
_TUR_SYM = "loment.tur.edition"

#: `thread_spawn` 的入口名（M84）。**链接器把名字原样当符号用**，所以这里就是能安全落进
#: `.ll` 的 asm 串、又能被符号表接住的那一类 —— 比"合法标识符"再收一点（不许点，免得与
#: `函数$块` 那种内部标签撞面）。不用正则：`lomentc` 顶层不 import `re`。
def _is_fn_name(s: str) -> bool:
    if not s or not (s[0].isascii() and (s[0].isalpha() or s[0] == "_")):
        return False
    return all(c.isascii() and (c.isalnum() or c == "_") for c in s[1:])

_IR_RUNTIME = '''
; ---- Loment freestanding 运行时 (M31: 无 libc) ----
define internal i32 @__loment_memcmp(ptr %a, ptr %b, i64 %n) {
entry:
  br label %loop
loop:
  %i = phi i64 [ 0, %entry ], [ %i1, %cont ]
  %done = icmp uge i64 %i, %n
  br i1 %done, label %eq, label %body
body:
  %pa = getelementptr i8, ptr %a, i64 %i
  %pb = getelementptr i8, ptr %b, i64 %i
  %ca = load i8, ptr %pa
  %cb = load i8, ptr %pb
  %ne = icmp ne i8 %ca, %cb
  br i1 %ne, label %diff, label %cont
cont:
  %i1 = add i64 %i, 1
  br label %loop
diff:
  %da = zext i8 %ca to i32
  %db = zext i8 %cb to i32
  %r = sub i32 %da, %db
  ret i32 %r
eq:
  ret i32 0
}

define internal void @__loment_memset(ptr %p, i8 %v, i64 %n) {
entry:
  br label %loop
loop:
  %i = phi i64 [ 0, %entry ], [ %i1, %body ]
  %done = icmp uge i64 %i, %n
  br i1 %done, label %end, label %body
body:
  %q = getelementptr i8, ptr %p, i64 %i
  store i8 %v, ptr %q
  %i1 = add i64 %i, 1
  br label %loop
end:
  ret void
}

define internal void @__loment_memcpy(ptr %d, ptr %s, i64 %n) {
entry:
  br label %loop
loop:
  %i = phi i64 [ 0, %entry ], [ %i1, %body ]
  %done = icmp uge i64 %i, %n
  br i1 %done, label %end, label %body
body:
  %sp = getelementptr i8, ptr %s, i64 %i
  %b = load i8, ptr %sp
  %dp = getelementptr i8, ptr %d, i64 %i
  store i8 %b, ptr %dp
  %i1 = add i64 %i, 1
  br label %loop
end:
  ret void
}

define internal void @__loment_abort() {
  call void @llvm.trap()
  unreachable
}

declare void @llvm.trap()
'''

#: **LMS fault ABI**（`docs/356` §5.3 / `docs/363`）：`100 + kind`。
#: 只在 `choose lms_pangu_true` 时发；默认档一个字节都不加。
#: 站点由 LVM 的 `sw_cap` 基质报（`<函数>:<块>#<序号>`）；原生侧这一版只报 kind。
_IR_FAULT = '''
; ---- LMS fault ABI (docs/363): 100 + kind ----
define internal void @__loment_fault(i32 %kind) {
  %c = add i32 %kind, 100
  %c64 = sext i32 %c to i64
  %r = call i64 asm sideeffect "syscall", "={ax},{ax},{di},{si},{dx},~{cx},~{r11},~{memory}"(i64 60, i64 %c64, i64 0, i64 0)
  unreachable
}'''

#: 能力域运行时（`docs/306`–`docs/308`）：虚拟钟 + 形状/极性/时律的统一判决。
#: **只在真用到 `guard` / `tick;` 时发**（与自举侧 `emit_guard_runtime` 同位置）。
_IR_GUARD_RUNTIME = '''; ---- 能力域运行时 (docs/306-308, 313): 虚拟钟 + 块级域 ----
@__loment_now = internal global i64 0
@__loment_used = internal global [16 x [64 x i64]] zeroinitializer
@__loment_wit = internal global [16 x [64 x i64]] zeroinitializer
@__loment_obl = internal global [16 x [64 x i64]] zeroinitializer
@__loment_gen = internal global [16 x [64 x i64]] zeroinitializer
@__loment_rev = internal global [64 x [2 x i64]] zeroinitializer
@__loment_revfree = internal global [2 x i64] zeroinitializer
@__loment_qual = internal global [16 x i64] [i64 255, i64 255, i64 255, i64 255, i64 255, i64 255, i64 255, i64 255, i64 255, i64 255, i64 255, i64 255, i64 255, i64 255, i64 255, i64 255]

define internal void @__loment_tick() {
entry:
  %n = load i64, ptr @__loment_now
  %n1 = add i64 %n, 1
  store i64 %n1, ptr @__loment_now
  ret void
}

define internal void @__loment_revoke(ptr %rv, i64 %idx, i64 %all) {
entry:
  %isf = icmp ne i64 %all, 0
  br i1 %isf, label %whole, label %pos
whole:
  store i64 1, ptr %rv
  ret void
pos:
  %mp = getelementptr i64, ptr %rv, i64 1
  %m = load i64, ptr %mp
  %s = and i64 %idx, 63
  %b = shl i64 1, %s
  %m1 = or i64 %m, %b
  store i64 %m1, ptr %mp
  ret void
}

define internal void @__loment_qual_store(ptr %st, i64 %v) {
entry:
  %big = icmp ugt i64 %v, 255
  %zb = zext i1 %big to i64
  %keep = sub i64 %zb, 1
  %okv = and i64 %v, %keep
  %sel = sub i64 0, %zb
  %fif = and i64 %sel, 255
  %q = or i64 %okv, %fif
  store i64 %q, ptr %st
  ret void
}

define internal void @__loment_discharge(ptr %st, i64 %cap, i64 %idx) {
entry:
  %now = load i64, ptr @__loment_now
  %slot = and i64 %idx, 63
  %p = getelementptr [64 x i64], ptr %st, i64 0, i64 %slot
  %v = load i64, ptr %p
  %have = icmp ne i64 %v, 0
  %late = icmp ugt i64 %now, %v
  %none = xor i1 %have, true
  %bad = or i1 %none, %late
  br i1 %bad, label %fail, label %ok
fail:
  call void @__loment_abort()
  unreachable
ok:
  store i64 0, ptr %p
  ret void
}

define internal i64 @__loment_gen_read(ptr %st, i64 %idx, i64 %lo, i64 %hi, i64 %flags) {
entry:
  %fl = and i64 %flags, 1
  %linf = icmp ne i64 %fl, 0
  %fh = and i64 %flags, 2
  %hinf = icmp ne i64 %fh, 0
  %ge = icmp uge i64 %idx, %lo
  %lob = or i1 %linf, %ge
  %le = icmp ule i64 %idx, %hi
  %hib = or i1 %hinf, %le
  %bound = and i1 %lob, %hib
  br i1 %bound, label %ok, label %bad
bad:
  call void @__loment_abort()
  unreachable
ok:
  %off0 = sub i64 %idx, %lo
  %big = icmp uge i64 %off0, 64
  %zb = zext i1 %big to i64
  %mbo = sub i64 %zb, 1
  %off = and i64 %off0, %mbo
  %p = getelementptr [64 x i64], ptr %st, i64 0, i64 %off
  %v = load i64, ptr %p
  ret i64 %v
}

define internal void @__loment_gen_bump(ptr %st, i64 %idx, i64 %lo, i64 %hi, i64 %flags) {
entry:
  %fl = and i64 %flags, 1
  %linf = icmp ne i64 %fl, 0
  %fh = and i64 %flags, 2
  %hinf = icmp ne i64 %fh, 0
  %ge = icmp uge i64 %idx, %lo
  %lob = or i1 %linf, %ge
  %le = icmp ule i64 %idx, %hi
  %hib = or i1 %hinf, %le
  %bound = and i1 %lob, %hib
  br i1 %bound, label %ok, label %bad
bad:
  call void @__loment_abort()
  unreachable
ok:
  %off0 = sub i64 %idx, %lo
  %big = icmp uge i64 %off0, 64
  %zb = zext i1 %big to i64
  %mbo = sub i64 %zb, 1
  %off = and i64 %off0, %mbo
  %p = getelementptr [64 x i64], ptr %st, i64 0, i64 %off
  %v = load i64, ptr %p
  %v1 = add i64 %v, 1
  store i64 %v1, ptr %p
  ret void
}

define internal void @__loment_guard2(ptr %st, i64 %cap, i64 %idx, i64 %aux, i64 %lo, i64 %hi, i64 %kind, i64 %param, i64 %flags, ptr %rv) {
entry:
  %now = load i64, ptr @__loment_now
  %pm0 = icmp eq i64 %param, 0
  %pmz = zext i1 %pm0 to i64
  %pm = or i64 %param, %pmz
  %fl = and i64 %flags, 1
  %linf = icmp ne i64 %fl, 0
  %fh = and i64 %flags, 2
  %hinf = icmp ne i64 %fh, 0
  %ge = icmp uge i64 %idx, %lo
  %lob = or i1 %linf, %ge
  %le = icmp ule i64 %idx, %hi
  %hib = or i1 %hinf, %le
  %bound = and i1 %lob, %hib
  %nb = xor i1 %bound, true
  %ks = and i64 %kind, 127
  %sil = and i64 %kind, 128
  %sn = icmp ne i64 %sil, 0
  %k1 = icmp eq i64 %ks, 1
  %nk1 = xor i1 %k1, true
  %p1a = and i1 %nb, %k1
  %p1b = and i1 %bound, %nk1
  %a1 = or i1 %p1a, %p1b
  %k2 = icmp eq i64 %ks, 2
  %et = icmp ult i64 %now, %pm
  %e = and i1 %et, %bound
  %nk2 = xor i1 %k2, true
  %p2a = and i1 %e, %k2
  %p2b = and i1 %a1, %nk2
  %a2 = or i1 %p2a, %p2b
  %k3 = icmp eq i64 %ks, 3
  %seg = udiv i64 %now, %pm
  %sego = mul i64 %seg, %pm
  %org = add i64 %lo, %sego
  %end = add i64 %org, %pm
  %o1 = icmp uge i64 %idx, %org
  %o2 = icmp ult i64 %idx, %end
  %ow = and i1 %o1, %o2
  %o = and i1 %ow, %bound
  %nk3 = xor i1 %k3, true
  %p3a = and i1 %o, %k3
  %p3b = and i1 %a2, %nk3
  %a3 = or i1 %p3a, %p3b
  %k4 = icmp eq i64 %ks, 4
  %slt = icmp ult i64 %now, %pm
  %slo = sub i64 %now, %pm
  %zs = zext i1 %slt to i64
  %ms = sub i64 %zs, 1
  %slo2 = and i64 %slo, %ms
  %s1 = icmp uge i64 %idx, %slo2
  %s2 = icmp ule i64 %idx, %now
  %s = and i1 %s1, %s2
  %nk4 = xor i1 %k4, true
  %p4a = and i1 %s, %k4
  %p4b = and i1 %a3, %nk4
  %a4 = or i1 %p4a, %p4b
  %k5 = icmp eq i64 %ks, 5
  %dt = icmp ule i64 %now, %pm
  %d = and i1 %dt, %bound
  %nk5 = xor i1 %k5, true
  %p5a = and i1 %d, %k5
  %p5b = and i1 %a4, %nk5
  %a5 = or i1 %p5a, %p5b
  %k6 = icmp eq i64 %ks, 6
  %gr = mul i64 %now, %pm
  %gend = add i64 %lo, %gr
  %g1 = icmp ule i64 %idx, %gend
  %g = and i1 %g1, %bound
  %nk6 = xor i1 %k6, true
  %p6a = and i1 %g, %k6
  %p6b = and i1 %a5, %nk6
  %a6 = or i1 %p6a, %p6b
  %off0 = sub i64 %idx, %lo
  %big = icmp uge i64 %off0, 64
  %zb = zext i1 %big to i64
  %mbo = sub i64 %zb, 1
  %off = and i64 %off0, %mbo
  %up = getelementptr [64 x i64], ptr %st, i64 0, i64 %off
  %uv = load i64, ptr %up
  %uc = icmp ult i64 %uv, %pm
  %k7 = icmp eq i64 %ks, 7
  %c = and i1 %uc, %bound
  %nk7 = xor i1 %k7, true
  %p7a = and i1 %c, %k7
  %p7b = and i1 %a6, %nk7
  %a7 = or i1 %p7a, %p7b
  %k8 = icmp eq i64 %ks, 8
  %c8w = urem i64 %idx, %pm
  %c8a = icmp uge i64 %c8w, %lo
  %c8b = icmp ule i64 %c8w, %hi
  %c8n = and i1 %c8a, %c8b
  %nk8 = xor i1 %k8, true
  %p8a = and i1 %c8n, %k8
  %p8b = and i1 %a7, %nk8
  %a8 = or i1 %p8a, %p8b
  %k9 = icmp eq i64 %ks, 9
  %g9s = udiv i64 %now, %pm
  %g9o = and i64 %g9s, 1
  %g9i = icmp ne i64 %g9o, 0
  %g9n = xor i1 %bound, %g9i
  %nk9 = xor i1 %k9, true
  %p9a = and i1 %g9n, %k9
  %p9b = and i1 %a8, %nk9
  %a9 = or i1 %p9a, %p9b
  %k10 = icmp eq i64 %ks, 10
  %adw = sub i64 %hi, %lo
  %adq = load i64, ptr %st
  %adm = mul i64 %adw, %adq
  %adr = udiv i64 %adm, 255
  %adh = add i64 %lo, %adr
  %adb1 = icmp uge i64 %idx, %lo
  %adb2 = icmp ule i64 %idx, %adh
  %adn = and i1 %adb1, %adb2
  %nk10 = xor i1 %k10, true
  %p10a = and i1 %adn, %k10
  %p10b = and i1 %a9, %nk10
  %a10 = or i1 %p10a, %p10b
  %k11 = icmp eq i64 %ks, 11
  %sb11 = and i64 %aux, 63
  %sb11s = lshr i64 %param, %sb11
  %sb11b = and i64 %sb11s, 1
  %sb11n = icmp ne i64 %sb11b, 0
  %sb11p = and i1 %sb11n, %bound
  %nk11 = xor i1 %k11, true
  %p11a = and i1 %sb11p, %k11
  %p11b = and i1 %a10, %nk11
  %a11 = or i1 %p11a, %p11b
  %k12 = icmp eq i64 %ks, 12
  %w12s = and i64 %aux, 63
  %w12p = getelementptr [64 x i64], ptr %st, i64 0, i64 %w12s
  %w12v = load i64, ptr %w12p
  %w12c = icmp ult i64 %w12v, %pm
  %w12n = and i1 %w12c, %bound
  %w12v1 = add i64 %w12v, 1
  %nk12 = xor i1 %k12, true
  %p12a = and i1 %w12n, %k12
  %p12b = and i1 %a11, %nk12
  %a12 = or i1 %p12a, %p12b
  %k13 = icmp eq i64 %ks, 13
  %f13d = and i64 %aux, 65535
  %f13s = shl i64 %idx, 16
  %f13k = or i64 %f13s, %f13d
  %f13a = icmp uge i64 %f13k, %lo
  %f13b = icmp ule i64 %f13k, %hi
  %f13n = and i1 %f13a, %f13b
  %nk13 = xor i1 %k13, true
  %p13a = and i1 %f13n, %k13
  %p13b = and i1 %a12, %nk13
  %a13 = or i1 %p13a, %p13b
  %k14 = icmp eq i64 %ks, 14
  %o14s = and i64 %idx, 63
  %o14p = getelementptr [64 x i64], ptr %st, i64 0, i64 %o14s
  %o14v = load i64, ptr %o14p
  %o14f = icmp eq i64 %o14v, 0
  %o14n = and i1 %o14f, %bound
  %nk14 = xor i1 %k14, true
  %p14a = and i1 %o14n, %k14
  %p14b = and i1 %a13, %nk14
  %a14 = or i1 %p14a, %p14b
  %k15 = icmp eq i64 %ks, 15
  %g15o0 = sub i64 %idx, %lo
  %g15b = icmp uge i64 %g15o0, 64
  %g15z = zext i1 %g15b to i64
  %g15m = sub i64 %g15z, 1
  %g15o = and i64 %g15o0, %g15m
  %g15p = getelementptr [64 x i64], ptr %st, i64 0, i64 %g15o
  %g15v = load i64, ptr %g15p
  %g15e = icmp eq i64 %g15v, %aux
  %g15n = and i1 %g15e, %bound
  %nk15 = xor i1 %k15, true
  %p15a = and i1 %g15n, %k15
  %p15b = and i1 %a14, %nk15
  %a15 = or i1 %p15a, %p15b
  %rvf = load i64, ptr %rv
  %rvmp = getelementptr i64, ptr %rv, i64 1
  %rvm = load i64, ptr %rvmp
  %rvs = and i64 %idx, 63
  %rvsh = lshr i64 %rvm, %rvs
  %rvb = and i64 %rvsh, 1
  %rvany = or i64 %rvf, %rvb
  %rvz = icmp eq i64 %rvany, 0
  %ok = and i1 %a15, %rvz
  br i1 %ok, label %pass, label %fail
fail:
  call void @__loment_abort()
  unreachable
pass:
  br i1 %sn, label %done, label %aaudit
aaudit:
  %ap = getelementptr i64, ptr @__loment_audit, i64 %cap
  %av = load i64, ptr %ap
  %av1 = add i64 %av, 1
  store i64 %av1, ptr %ap
  br i1 %k7, label %consume, label %wcheck
wcheck:
  br i1 %k12, label %witness, label %ocheck
witness:
  store i64 %w12v1, ptr %w12p
  br label %ocheck
ocheck:
  br i1 %k14, label %oblige, label %done
oblige:
  %odl = add i64 %now, %pm
  store i64 %odl, ptr %o14p
  br label %done
consume:
  %cv = load i64, ptr %up
  %cv1 = add i64 %cv, 1
  store i64 %cv1, ptr %up
  br label %done
done:
  ret void
}
'''

#: `print_num` 的十进制转换（`docs/296` §2.7）。**不在 `_IR_RUNTIME` 里** —— 那一段是
#: 目标无关的 freestanding 文本，而这里有一句 x86 的 `syscall` asm；并进去会让 aarch64
#: 交叉编译收到一段它不懂的汇编（`loment_p9_test` 当场红）。只在真调用 `print_num` 时发。
_IR_PRINT_NUM = '''define internal i32 @__loment_print_num(i64 %v) {
entry:
  %buf = alloca [24 x i8]
  %neg = icmp slt i64 %v, 0
  br i1 %neg, label %negp, label %pos
negp:
  %m0 = sub i64 0, %v
  br label %conv
pos:
  br label %conv
conv:
  %m = phi i64 [ %m0, %negp ], [ %v, %pos ]
  %end0 = getelementptr inbounds [24 x i8], ptr %buf, i64 0, i64 24
  br label %loop
loop:
  %p = phi ptr [ %end0, %conv ], [ %p2, %loop ]
  %x = phi i64 [ %m, %conv ], [ %q, %loop ]
  %d = urem i64 %x, 10
  %q = udiv i64 %x, 10
  %c = trunc i64 %d to i8
  %c2 = add i8 %c, 48
  %pi = ptrtoint ptr %p to i64
  %pj = sub i64 %pi, 1
  %p2 = inttoptr i64 %pj to ptr
  store i8 %c2, ptr %p2
  %done = icmp eq i64 %q, 0
  br i1 %done, label %after, label %loop
after:
  br i1 %neg, label %sign, label %wr
sign:
  %si = ptrtoint ptr %p2 to i64
  %sj = sub i64 %si, 1
  %p3 = inttoptr i64 %sj to ptr
  store i8 45, ptr %p3
  br label %wr
wr:
  %st = phi ptr [ %p2, %after ], [ %p3, %sign ]
  %sp = ptrtoint ptr %st to i64
  %ep = ptrtoint ptr %end0 to i64
  %ln = sub i64 %ep, %sp
  %r = call i64 asm sideeffect "syscall", "={ax},{ax},{di},{si},{dx},~{cx},~{r11},~{memory}"(i64 1, i64 1, i64 %sp, i64 %ln)
  %t = trunc i64 %r to i32
  ret i32 %t
}
'''

#: `str_num` 的十进制转换（`docs/337`）。与 `print_num` 同一段循环，但写进调用方给的
#: 缓冲区、返回长度 —— 因此不带 `syscall`，只在真调用 `str_num` 时发。
_IR_PRINT_NUM_DIS = '''define internal i32 @__loment_print_num(i64 %v) {
entry:
  %buf = alloca [24 x i8]
  %neg = icmp slt i64 %v, 0
  br i1 %neg, label %negp, label %pos
negp:
  %m0 = sub i64 0, %v
  br label %conv
pos:
  br label %conv
conv:
  %m = phi i64 [ %m0, %negp ], [ %v, %pos ]
  br label %loop
loop:
  %i = phi i64 [ 24, %conv ], [ %i2, %loop ]
  %x = phi i64 [ %m, %conv ], [ %q, %loop ]
  %d = urem i64 %x, 10
  %q = udiv i64 %x, 10
  %c = trunc i64 %d to i8
  %c2 = add i8 %c, 48
  %i2 = sub i64 %i, 1
  %slot = getelementptr [24 x i8], ptr %buf, i64 0, i64 %i2
  store i8 %c2, ptr %slot
  %done = icmp eq i64 %q, 0
  br i1 %done, label %after, label %loop
after:
  br i1 %neg, label %sign, label %wr
sign:
  %i3 = sub i64 %i2, 1
  %sslot = getelementptr [24 x i8], ptr %buf, i64 0, i64 %i3
  store i8 45, ptr %sslot
  br label %wr
wr:
  %st = phi i64 [ %i2, %after ], [ %i3, %sign ]
  %sp = getelementptr [24 x i8], ptr %buf, i64 0, i64 %st
  %ln = sub i64 24, %st
  %r = call i64 asm sideeffect "syscall", "={ax},{ax},{di},{si},{dx},~{cx},~{r11},~{memory}"(i64 1, i64 1, ptr %sp, i64 %ln)
  %t = trunc i64 %r to i32
  ret i32 %t
}
'''

_IR_NUM_TO_DEC_DIS = '''define internal i32 @__loment_num_to_dec(ptr %out, i64 %v, i32 %sgn) {
entry:
  %buf = alloca [24 x i8]
  %z1 = icmp slt i64 %v, 0
  %z2 = icmp ne i32 %sgn, 0
  %neg = and i1 %z1, %z2
  %nv = sub i64 0, %v
  br i1 %neg, label %negp, label %pos
negp:
  br label %conv
pos:
  br label %conv
conv:
  %x0 = phi i64 [ %nv, %negp ], [ %v, %pos ]
  br label %loop
loop:
  %i = phi i64 [ 24, %conv ], [ %i2, %loop ]
  %x = phi i64 [ %x0, %conv ], [ %q, %loop ]
  %d = urem i64 %x, 10
  %q = udiv i64 %x, 10
  %c = trunc i64 %d to i8
  %c2 = add i8 %c, 48
  %i2 = sub i64 %i, 1
  %slot = getelementptr [24 x i8], ptr %buf, i64 0, i64 %i2
  store i8 %c2, ptr %slot
  %done = icmp eq i64 %q, 0
  br i1 %done, label %after, label %loop
after:
  br i1 %neg, label %sign, label %copy
sign:
  %i3 = sub i64 %i2, 1
  %sslot = getelementptr [24 x i8], ptr %buf, i64 0, i64 %i3
  store i8 45, ptr %sslot
  br label %copy
copy:
  %st = phi i64 [ %i2, %after ], [ %i3, %sign ]
  %sp = getelementptr [24 x i8], ptr %buf, i64 0, i64 %st
  %ln = sub i64 24, %st
  %ln32 = trunc i64 %ln to i32
  call void @__loment_memcpy(ptr %out, ptr %sp, i64 %ln)
  ret i32 %ln32
}
'''

_IR_NUM_TO_DEC = '''define internal i32 @__loment_num_to_dec(ptr %out, i64 %v, i32 %sgn) {
entry:
  %buf = alloca [24 x i8]
  %end0 = getelementptr inbounds [24 x i8], ptr %buf, i64 0, i64 24
  %z1 = icmp slt i64 %v, 0
  %z2 = icmp ne i32 %sgn, 0
  %neg = and i1 %z1, %z2
  %nv = sub i64 0, %v
  br i1 %neg, label %negp, label %pos
negp:
  br label %conv
pos:
  br label %conv
conv:
  %x0 = phi i64 [ %nv, %negp ], [ %v, %pos ]
  br label %loop
loop:
  %p = phi ptr [ %end0, %conv ], [ %p2, %loop ]
  %x = phi i64 [ %x0, %conv ], [ %q, %loop ]
  %d = urem i64 %x, 10
  %q = udiv i64 %x, 10
  %c = trunc i64 %d to i8
  %c2 = add i8 %c, 48
  %pi = ptrtoint ptr %p to i64
  %pj = sub i64 %pi, 1
  %p2 = inttoptr i64 %pj to ptr
  store i8 %c2, ptr %p2
  %done = icmp eq i64 %q, 0
  br i1 %done, label %after, label %loop
after:
  br i1 %neg, label %sign, label %copy
sign:
  %si = ptrtoint ptr %p2 to i64
  %sj = sub i64 %si, 1
  %p3 = inttoptr i64 %sj to ptr
  store i8 45, ptr %p3
  br label %copy
copy:
  %st = phi ptr [ %p2, %after ], [ %p3, %sign ]
  %sp = ptrtoint ptr %st to i64
  %ep = ptrtoint ptr %end0 to i64
  %ln = sub i64 %ep, %sp
  %ln32 = trunc i64 %ln to i32
  call void @__loment_memcpy(ptr %out, ptr %st, i64 %ln)
  ret i32 %ln32
}
'''

#: `str_show(bool)` 的两个词（`docs/341`）：写进调用方的缓冲区、返回长度。
#: 不发明珠常量 —— 参考侧与自举侧的 `.str.<fn>.<n>` 编号必须逐字节相同，而合成出来的
#: 全局常量自举侧的前置扫描看不见。
_IR_BOOL_TO_STR = '''define internal i32 @__loment_bool_to_str(ptr %out, i1 %v) {
entry:
  br i1 %v, label %t, label %f
t:
  store i8 116, ptr %out
  %t1 = getelementptr i8, ptr %out, i64 1
  store i8 114, ptr %t1
  %t2 = getelementptr i8, ptr %out, i64 2
  store i8 117, ptr %t2
  %t3 = getelementptr i8, ptr %out, i64 3
  store i8 101, ptr %t3
  br label %e
f:
  store i8 102, ptr %out
  %f1 = getelementptr i8, ptr %out, i64 1
  store i8 97, ptr %f1
  %f2 = getelementptr i8, ptr %out, i64 2
  store i8 108, ptr %f2
  %f3 = getelementptr i8, ptr %out, i64 3
  store i8 115, ptr %f3
  %f4 = getelementptr i8, ptr %out, i64 4
  store i8 101, ptr %f4
  br label %e
e:
  %n = phi i32 [ 4, %t ], [ 5, %f ]
  ret i32 %n
}
'''

#: `str_repr(str)`（`docs/341`）：`"` + 转义后的字节 + `"`。转义表与词法器同一张
#: （`\\` `"` `\n` `\t` `\r`）；其它字节原样。最坏 2n+2 字节，由调用方分配。
_IR_STR_REPR = '''define internal i64 @__loment_str_repr(ptr %out, ptr %p, i64 %n) {
entry:
  store i8 34, ptr %out
  br label %loop
loop:
  %i = phi i64 [ 0, %entry ], [ %i2, %step ]
  %j = phi i64 [ 1, %entry ], [ %j2, %step ]
  %ip = getelementptr i8, ptr %p, i64 %i
  %c = load i8, ptr %ip
  %q0 = icmp eq i8 %c, 34
  br i1 %q0, label %esc0, label %ck1
ck1:
  %q1 = icmp eq i8 %c, 92
  br i1 %q1, label %esc1, label %ck2
ck2:
  %q2 = icmp eq i8 %c, 10
  br i1 %q2, label %esc2, label %ck3
ck3:
  %q3 = icmp eq i8 %c, 9
  br i1 %q3, label %esc3, label %ck4
ck4:
  %q4 = icmp eq i8 %c, 13
  br i1 %q4, label %esc4, label %plain
esc0:
  br label %bs
esc1:
  br label %bs
esc2:
  br label %bs
esc3:
  br label %bs
esc4:
  br label %bs
bs:
  %e = phi i8 [ 34, %esc0 ], [ 92, %esc1 ], [ 110, %esc2 ], [ 116, %esc3 ], [ 114, %esc4 ]
  %bp = getelementptr i8, ptr %out, i64 %j
  store i8 92, ptr %bp
  %j1 = add i64 %j, 1
  %bp1 = getelementptr i8, ptr %out, i64 %j1
  store i8 %e, ptr %bp1
  %js = add i64 %j, 2
  br label %step2
plain:
  %pp = getelementptr i8, ptr %out, i64 %j
  store i8 %c, ptr %pp
  %jp = add i64 %j, 1
  br label %step2
step2:
  %j2 = phi i64 [ %js, %bs ], [ %jp, %plain ]
  br label %step
step:
  %i2 = add i64 %i, 1
  %more = icmp ult i64 %i2, %n
  br i1 %more, label %loop, label %done
done:
  %zp = getelementptr i8, ptr %out, i64 %j2
  store i8 34, ptr %zp
  %j3 = add i64 %j2, 1
  ret i64 %j3
}
'''

#: `str_pad`（`docs/341` §7）：先用 `fill` 填满 `w` 字节，再把 `n` 个字节按对齐位置
#: 拷进去。对齐：0 = 左、1 = 右、2 = 居中（居中是 `(w-n)/2`，左边多一个，与 Python 一致）。
_IR_PAD = '''define internal void @__loment_pad(ptr %out, ptr %p, i64 %n, i64 %w, i8 %fill, i32 %align) {
entry:
  %d = sub i64 %w, %n
  %isc = icmp eq i32 %align, 2
  br i1 %isc, label %c, label %ck
c:
  %half = lshr i64 %d, 1
  br label %j
ck:
  %isr = icmp eq i32 %align, 1
  br i1 %isr, label %r, label %l
r:
  br label %j
l:
  br label %j
j:
  %off = phi i64 [ %half, %c ], [ %d, %r ], [ 0, %l ]
  call void @__loment_memset(ptr %out, i8 %fill, i64 %w)
  %dp = getelementptr i8, ptr %out, i64 %off
  call void @__loment_memcpy(ptr %dp, ptr %p, i64 %n)
  ret void
}
'''


#: **分配器**（`docs/175` §3.4 的 `gc_manual`）。
#:
#: 它**单独一个常量**，因为它**有自己的全局**（`@__loment_heap` / `@__loment_off` /
#: `@__loment_freehead`）。而「发运行期」与「发全局」若是两个独立条件，就会有一个
#: 程序发出 `__loment_alloc` 却没有任何全局可引用 —— **实测**：一份只用整数除法
#: （于是 `@__loment_` 出现、运行期被发出）而不用 `alloc` 的单元，编译期直接报
#: `use of undefined value '@__loment_freehead'`。分配器与它的全局**同进同出**。
_IR_HEAP = '''; ---- 分配器（docs/175 §3.4 的 `gc_manual`）------------------------------------
;
; 这里以前是**纯 bump**（`@__loment_off` 只涨不落），而 `free` 是个**占位** ——
; 写它编得过、跑起来什么都不发生。`docs/175` §3.4 把那种形状点名叫「**允诺却不兑现**」，
; 所以这一版把它兑现：**bump + 地址序空闲链表**。
;
; 块的形状（8 字节头，**载荷 16 字节对齐**）：
;   +0  i32  size   —— 这一块的**总长**（含头），永远是 16 的倍数
;   +4  i32  next   —— 下一块**空闲**块的偏移；0 = 链尾（所以偏移 0 永远不是块）
;                    **负数 = 这块正借在外面**（`alloc` 发的）—— `free` 看**符号**挡双重释放。
;                    值是 `-(mask + 2)`，`mask` 是**块内槽掩码**（`docs/210` §2.9）：
;                    `-1`（恰好是原先那个数）⇒ 块内**整块保守扫**；`≤ -2` ⇒ 块内精确。
;                    掩码**不进任何表** —— 它就是这个字本身。
; 载荷从 +8 开始。整个 arena 是 `@__loment_heap`，偏移从 0 起算。
; **头仍是 8 字节，但 `%need` 按 16 向上取整**：块起点恒为 8 (mod 16)，载荷（+8）因此
; 落在 16 的倍数上。C 的 `malloc` 契约要求 `max_align_t` (16) 对齐，`-mavx2` 的
; `vmovdqa` 直接依赖它（`#620`）。
;
; 三条规则，各有它要挡的东西：
;   * **第一次适配 + 拆分**：空闲块大到有余（余量 ≥ 16）就切一块出来，余下的还回链上。
;     不拆的话一次大分配会把整个链表吃光。**记录尺寸永远等于这块的实际跨度** ——
;     不拆的时候**不把 size 改小**（余量不足 16 字节，改小它换不来可用空间，
;     只让按 size 走的遍历掉进块内部，`FujoJTOP/loment#368`）。
;   * **地址序**：链表按地址升序，`free` 线性找插入点。顺序让「前沿回退」可判。
;   * **前沿回退**：释放的那一块**正好顶到 bump 前沿**时，直接把前沿退回去。
;     这是 LIFO（分配—释放—再分配）不涨内存的原因；没有它，`free` 只是把块挂起来，
;     bump 前沿照样一路涨到 OOM。
;
;   * **`free` 先验所有权**（2026-10-13）：越界 / 未对齐 / 头不合常理 / **已经释放过**的，
;     一律**惰性返回**（不 abort，也绝不挂链）。双重释放会把同一块**同时**放在前沿与空闲
;     链表上，于是两次 `alloc` 拿到同一段内存 —— 那是这个分配器唯一能真正毁掉程序的形状。
;     残余边界（对齐得正好、后面那个字又恰好是**负数**的派生指针）写在 `docs/210` §2.8。
;
; **还没做的**（下一层）：物理相邻的两块不合并（coalesce）。非 LIFO 的碎片化因此还在，
; 而且它是收集器那一层的活（`docs/175` §3.4 的 `gc_auto`）。
define internal ptr @__loment_alloc(i32 %size) {
entry:
  %need0 = add i32 %size, 23
  %need = and i32 %need0, -16
  %head = load i32, ptr @__loment_freehead
  br label %floop
floop:
  %cur = phi i32 [ %head, %entry ], [ %nxt, %fnext ]
  %prev = phi i32 [ 0, %entry ], [ %cur, %fnext ]
  %fend = icmp eq i32 %cur, 0
  br i1 %fend, label %bump, label %fit
fit:
  %hp = getelementptr [65536 x i8], ptr @__loment_heap, i32 0, i32 %cur
  %bsz = load i32, ptr %hp
  %big = icmp uge i32 %bsz, %need
  br i1 %big, label %take, label %fnext
fnext:
  %n4 = add i32 %cur, 4
  %npp = getelementptr [65536 x i8], ptr @__loment_heap, i32 0, i32 %n4
  %nxt = load i32, ptr %npp
  br label %floop
take:
  %slack = sub i32 %bsz, %need
  %cansplit = icmp uge i32 %slack, 16
  %t4 = add i32 %cur, 4
  %tpp = getelementptr [65536 x i8], ptr @__loment_heap, i32 0, i32 %t4
  %rest = load i32, ptr %tpp
  br i1 %cansplit, label %split, label %nosplit
split:
  ; **块的记录尺寸只在「真拆了」的时候才改小**（`FujoJTOP/loment#368`）——
  ; 原来这句在 `taken:` 里无条件执行，于是**不拆分**那条路（余量 < 16 字节，
  ; 块还是那么大，只是没切）也会把 size 改成 `need`。后果有两层：
  ;   * 按 `size` 往前走的每一趟（`__loment_alloc` 的首次适配、`__loment_sweep`、
  ;     `__loment_propagate`、以及收集器的两步）都会从 `cur + need` 继续，
  ;     而那已经不是下一块了 —— 它掉进**块的内部**，把载荷当尺寸读；
  ;   * 载荷里的字节多半是 0 ⇒ `i += 0` ⇒ **死循环**（实测：2 分钟不返回）。
  ; 判据：`loment_elf_test::test_a_reused_block_keeps_its_recorded_extent`。
  %so = add i32 %cur, %need
  %spp = getelementptr [65536 x i8], ptr @__loment_heap, i32 0, i32 %so
  store i32 %slack, ptr %spp
  %so4 = add i32 %so, 4
  %spp4 = getelementptr [65536 x i8], ptr @__loment_heap, i32 0, i32 %so4
  store i32 %rest, ptr %spp4
  store i32 %need, ptr %hp
  br label %relink
nosplit:
  ; 不拆：**尺寸原样留着**（就是 `%bsz`）—— 那几十字节的余量仍然在块里，
  ; 只是不足以另立一块。改小它不会让那点余量变得可用，只会让遍历失步。
  br label %relink
relink:
  %newhead = phi i32 [ %so, %split ], [ %rest, %nosplit ]
  %ishead = icmp eq i32 %prev, 0
  br i1 %ishead, label %sethead, label %setprev
sethead:
  store i32 %newhead, ptr @__loment_freehead
  br label %taken
setprev:
  %p4 = add i32 %prev, 4
  %ppp = getelementptr [65536 x i8], ptr @__loment_heap, i32 0, i32 %p4
  store i32 %newhead, ptr %ppp
  br label %taken
taken:
  %t4b = add i32 %cur, 4
  %tppb = getelementptr [65536 x i8], ptr @__loment_heap, i32 0, i32 %t4b
  store i32 -1, ptr %tppb
  %ko = add i32 %cur, 8
  %kp = getelementptr [65536 x i8], ptr @__loment_heap, i32 0, i32 %ko
  ret ptr %kp
bump:
  %off = load i32, ptr @__loment_off
  %nxtoff = add i32 %off, %need
  %fits = icmp ule i32 %nxtoff, 65536
  br i1 %fits, label %bok, label %boom
boom:
  call void @__loment_abort()
  unreachable
bok:
  store i32 %nxtoff, ptr @__loment_off
  %wp = getelementptr [65536 x i8], ptr @__loment_heap, i32 0, i32 %off
  store i32 %need, ptr %wp
  %w4 = add i32 %off, 4
  %wp4 = getelementptr [65536 x i8], ptr @__loment_heap, i32 0, i32 %w4
  store i32 -1, ptr %wp4
  %bo = add i32 %off, 8
  %bp = getelementptr [65536 x i8], ptr @__loment_heap, i32 0, i32 %bo
  ret ptr %bp
}

define internal void @__loment_free(ptr %p) {
entry:
  %base = ptrtoint ptr @__loment_heap to i64
  %pi = ptrtoint ptr %p to i64
  %d64 = sub i64 %pi, %base
  %d32 = trunc i64 %d64 to i32
  %alo = icmp uge i32 %d32, 16
  br i1 %alo, label %inrange, label %out
inrange:
  %offa = load i32, ptr @__loment_off
  %ahi = icmp ule i32 %d32, %offa
  br i1 %ahi, label %align, label %out
align:
  %m7 = and i32 %d32, 7
  %aok = icmp eq i32 %m7, 0
  br i1 %aok, label %hdr, label %out
hdr:
  %hi = sub i32 %d32, 8
  %hp = getelementptr [65536 x i8], ptr @__loment_heap, i32 0, i32 %hi
  %sz = load i32, ptr %hp
  %h4 = add i32 %hi, 4
  %hpp = getelementptr [65536 x i8], ptr @__loment_heap, i32 0, i32 %h4
  %nx = load i32, ptr %hpp
  %onloan = icmp slt i32 %nx, 0
  br i1 %onloan, label %sane, label %out
sane:
  %szok = icmp uge i32 %sz, 8
  %hend = add i32 %hi, %sz
  %endok = icmp ule i32 %hend, %offa
  %hok = and i1 %szok, %endok
  br i1 %hok, label %check, label %out
check:
  ; ---- 擦除载荷（#789）------------------------------------------------------------
  ; `free` 之后这块随时会被下一次 `alloc` 原样交出去。不擦的话，新主人读到的是
  ; 上一任留下的字节 —— 分配的是 `cap`、只填了 `n`、把 `cap` 发出去的程序因此静默
  ; 泄密（Heartbleed 形状，CWE-200/457）。arena 的 `zeroinitializer` 只覆盖**第一次**
  ; 分配，覆盖不到复用。代价是一次按块长的 `memset`（这里展开成逐字节循环）。
  ; 范围是 `[hi+8, hend)`：`hend = hi + sz` 是这块的**记录总长**，擦的正是下一个
  ; 主人能合法看到的那段载荷。
  %zstart = add i32 %hi, 8
  br label %zloop
zloop:
  %zi = phi i32 [ %zstart, %check ], [ %znext, %zbody ]
  %zdone = icmp uge i32 %zi, %hend
  br i1 %zdone, label %zend, label %zbody
zbody:
  %zpp = getelementptr [65536 x i8], ptr @__loment_heap, i32 0, i32 %zi
  store i8 0, ptr %zpp
  %znext = add i32 %zi, 1
  br label %zloop
zend:
  %off = load i32, ptr @__loment_off
  %istail = icmp eq i32 %hend, %off
  br i1 %istail, label %rewind, label %link
out:
  ret void
rewind:
  store i32 %hi, ptr @__loment_off
  ret void
link:
  %head = load i32, ptr @__loment_freehead
  br label %lloop
lloop:
  %cur = phi i32 [ %head, %link ], [ %nxt, %lcont ]
  %prev = phi i32 [ 0, %link ], [ %cur, %lcont ]
  %lend = icmp eq i32 %cur, 0
  %after = icmp ugt i32 %cur, %hi
  %stop = or i1 %lend, %after
  br i1 %stop, label %ins, label %lcont
lcont:
  %l4 = add i32 %cur, 4
  %lpp = getelementptr [65536 x i8], ptr @__loment_heap, i32 0, i32 %l4
  %nxt = load i32, ptr %lpp
  br label %lloop
ins:
  %i4 = add i32 %hi, 4
  %ipp = getelementptr [65536 x i8], ptr @__loment_heap, i32 0, i32 %i4
  store i32 %cur, ptr %ipp
  %ishead2 = icmp eq i32 %prev, 0
  br i1 %ishead2, label %sethead, label %setprev
sethead:
  store i32 %hi, ptr @__loment_freehead
  ret void
setprev:
  %q4 = add i32 %prev, 4
  %qpp = getelementptr [65536 x i8], ptr @__loment_heap, i32 0, i32 %q4
  store i32 %hi, ptr %qpp
  ret void
}

@__loment_heap = internal global [65536 x i8] zeroinitializer
@__loment_off = internal global i32 8
@__loment_freehead = internal global i32 0
'''

#: **运行期并发的全部状态**（`FujoJTOP/loment#778`）。
#:
#: 今天只有一条**取号锁**（ticket lock）：`atomic_add` 拿到了锁，`owner` 记持有者的
#: `gettid()`，于是同一线程的重入（`alloc` 里的 `alloc`、根帧里再 `alloc`）只加深度。
#: 为什么不是"加一试试、失败再减回去"：那个形状在 A 拿到锁之后会被 B 的加一减一
#: 骗回 0（`docs/245` §8 实测过），取号锁天然公平且只用 `atomicrmw add`（本后端的
#: IR 子集只有这一种原子）。
#:
#: **谁拿它**：`alloc` / `free` / 根表 push-pop。线程体不拿 —— 见 `_IR_RT_THREADS`。
#: 一份不用 `thread_spawn` 的单元**一个字节都不发**（门槛在 `emit_llvm` 那一侧）。
#:
#: **线程标志**（`1` = 这份产物起过线程）。它不数"当前活几个"，因为那需要在子线程
#: 的退出路径上减一，而那条路径是**链接器发的机器码尾声**（`lomelf._SPAWN_TAIL`），
#: 加一次调用要同时改两只链接器的字节序列。取号锁把这一点换成一个**单调**的边界：
#: 起过线程之后，自动收集在**本进程剩余的生命里整个不跑**（`maybe_collect` 直接返回）。
#: 代价是线程程序的堆只增不减（`free` 仍然兑现、LIFO 仍然后退前沿）；换来的是
#: **收集器永远不与任何线程交错**，不需要 stop-the-world，也不需要停任何人。
_IR_RT_THREADS = "@__loment_rt_threads = internal global i32 0\n"

_IR_RT_LOCK = '''; ---- 运行期锁（`FujoJTOP/loment#778`）----------------------------------------
;
; **模型**（`docs/245` §10）：一条全局取号锁串行化 `alloc` / `free` / 根表游标；
; 自动收集在**有线程活着**时**整个不跑**（`@__loment_rt_threads != 0` 时 `maybe_collect`
; 直接返回）。于是收集器只在「起过线程之前」运行 —— 它不去停
; 任何一个 mutator，也不需要停。线程之间真正并发；`atomic_add` 是 seq_cst。
;
; 重入靠 `@__loment_rt_own`（持有者的 tid；`tid` 永远 > 0，0 = 没人持有）。
@__loment_rt_next = internal global i32 0
@__loment_rt_serving = internal global i32 0
@__loment_rt_own = internal global i32 0
@__loment_rt_depth = internal global i32 0

define internal i32 @__loment_rt_tid() {
entry:
  %t = call i64 asm sideeffect "syscall", "={ax},{ax},{di},{si},{dx},~{cx},~{r11},~{memory}"(i64 186, i64 0, i64 0, i64 0)
  %r = trunc i64 %t to i32
  ret i32 %r
}

define internal void @__loment_rt_acquire() {
entry:
  %ti = call i32 @__loment_rt_tid()
  %o = atomicrmw add ptr @__loment_rt_own, i32 0 seq_cst
  %mine = icmp eq i32 %o, %ti
  br i1 %mine, label %reenter, label %wait
reenter:
  %d0 = load i32, ptr @__loment_rt_depth
  %d1 = add i32 %d0, 1
  store i32 %d1, ptr @__loment_rt_depth
  ret void
wait:
  %tkt = atomicrmw add ptr @__loment_rt_next, i32 1 seq_cst
  br label %spin
spin:
  %srv = atomicrmw add ptr @__loment_rt_serving, i32 0 seq_cst
  %ours = icmp eq i32 %srv, %tkt
  br i1 %ours, label %got, label %spin
got:
  %own = atomicrmw add ptr @__loment_rt_own, i32 %ti seq_cst
  store i32 1, ptr @__loment_rt_depth
  ret void
}

define internal void @__loment_rt_release() {
entry:
  %d0 = load i32, ptr @__loment_rt_depth
  %d1 = sub i32 %d0, 1
  store i32 %d1, ptr @__loment_rt_depth
  %z = icmp eq i32 %d1, 0
  br i1 %z, label %drop, label %done
drop:
  %o = atomicrmw add ptr @__loment_rt_own, i32 0 seq_cst
  %neg = sub i32 0, %o
  %clr = atomicrmw add ptr @__loment_rt_own, i32 %neg seq_cst
  %rel = atomicrmw add ptr @__loment_rt_serving, i32 1 seq_cst
  br label %done
done:
  ret void
}

'''

#: `hosted` 那一份 arena 的字节数（`docs/228` §3.3）。**编译期常量**，并且**写进产物**
#: （`; loment-heap: platform <N>`）—— 与上面那个 `; loment-port: hosted` 同一个道理：
#: 构建那一侧要知道这件事，而它不该去读源码（读源码要它懂 Loment 的词法，而 IR 本来就是
#: 构建的输入）。写进字节之后，"这一份到底吃没吃到 A"是**量**出来的，不是**声明**出来的。
HOSTED_ARENA_BYTES = 1 << 20

#: **`hosted` 那一份分配器**（`docs/228` 的 A；`docs/219` §8b 的 **S1e**）。
#:
#: 与 `_IR_HEAP` **同序、同一条空闲链表**，只换两件事：
#:   ① arena 不是 `.bss` 里的 `[65536 x i8]`，而是 `@__loment_arena()` 向**宿主**要的一块；
#:   ② 于是寻址全走 `%hb`（基址），而不是数组符号。
#: 块的形状、地址序、首次适配 + 拆分、前沿回退**一个字节没动** —— 因为 arena 仍是
#: **一段连续内存**：`free` 靠 `ptrtoint - 基址` 反算偏移（`:237`），多段才是重写分配器
#: （`docs/228` §1 第三行、§4 的 B2）。
#:
#: **要谁**：宿主的 `malloc`（`docs/228` §3.1）。`hosted` 的产物本来就由 C 工具链链出
#: （`loment_hosted_test` 那条判据链的是真的 `libz.so`），所以宿主分配器就是"OS 那一层"
#: 在这条路上的正确接口；raw syscall 反而要**多一张平台表**，与 `docs/219` §5 的记账面重复。
#: **惰性**：第一次 `alloc` 才要（不在启动路径上挂钩子）；要不到就落 `__loment_abort`。
#:
#: **`sealed` 走不到这一段** —— 它走 `_IR_HEAP`，逐字节不变（`docs/228` §2）。
_IR_HEAP_HOSTED_HEAD = '''; ---- 分配器（`docs/228`：arena 从**外面**来的那一份；`docs/175` §3.4）--------------------
;
; 与 `_IR_HEAP` 同序、同一条空闲链表，只换两件事：arena 从**外面**来
; （**谁给**写在下面那段 `@__loment_arena()` 里：宿主给的、或产物里那块静态的）、
; 寻址走 `%hb`（基址）。
;
; **`free` 的所有权校验与 `_IR_HEAP` 是同一套**（借出标记是负数 + 四条廉价检查；2026-10-13 起
; 标记由原先那个 `-1` 放宽成 `-(掩码 + 2)`，好让块头带上**块内槽掩码**，见 `docs/210` §2.9），
; 残余边界同样写在 `docs/210` §2.8。
; 块的形状、地址序、首次适配 + 拆分、前沿回退一个字节没动 —— 因为 arena 仍是**一段
; 连续内存**（偏移是 i32；多段才是重写分配器，见 `docs/228` §4 的 B2）。
;
; 一次要 `@ARENA@` 字节，惰性（第一次 `alloc` 才要）；要不到就 `__loment_abort`。

'''

#: `@__loment_arena()` 的**宿主版**：向宿主要一块（`malloc`）。
#:
#: 返回值**按 16 向上取整**（`#620`）：载荷从 `基址 + 8` 开始，基址必须 16 对齐才让
#: `malloc` 满足 `max_align_t`。多要 16 字节是为了取整后那一小截仍在块内。
_IR_ARENA_HOST = '''; **宿主版**：向宿主要一块（`malloc`），惰性（第一次 `alloc` 才要）。
define internal ptr @__loment_arena() {
entry:
  %h = load ptr, ptr @__loment_heap
  %nul = icmp eq ptr %h, null
  br i1 %nul, label %ask, label %have
ask:
  %m = call ptr @malloc(i64 @ARENA16@)
  %bad = icmp eq ptr %m, null
  br i1 %bad, label %oom, label %set
oom:
  call void @__loment_abort()
  unreachable
set:
  store ptr %m, ptr @__loment_heap
  br label %have
have:
  %r = phi ptr [ %h, %entry ], [ %m, %set ]
  %ri = ptrtoint ptr %r to i64
  %ra = add i64 %ri, 15
  %rm = and i64 %ra, -16
  %al = inttoptr i64 %rm to ptr
  ret ptr %al
}
'''

#: `@__loment_arena()` 的**封着版**：arena 是一块**就在产物里**的静态数组
#: （`docs/219` §8b 的 **S2**，2026-10-15）。
#:
#: **为什么要单独一版**：`sealed` 的定义是"底下没有东西"（`docs/228` §2），所以没有宿主
#: `malloc` 可问；而一个真 C 库（zlib 的 `deflateInit` 就是）要 **256–512 KiB**，比
#: `_IR_HEAP` 那 64 KiB 大一档。两者合起来只有一条路：**arena 封在产物里，但给够**。
#: "向外面要"（`mmap`/`brk`，即 `docs/219` §8b 的 **S1e B**）**不在这条路上** —— 它要一张
#: 平台表，是另一格的事；这里**明说**代价：`[N x i8]` 是 `.bss`，而本仓的链接器把 `.bss`
#: 按零字节摆进数据段（S1f 的取舍）⇒ **产物文件会大 N 字节**。
#:
#: **谁走这一版**：根开了运行期、声明了 `extern fn`、且**不是** `hosted` 的单元
#: （见 `emit_llvm` 里那个门）。判据落在**产物自己说出来**的 `; loment-heap: ffi <N>` 上。
_IR_ARENA_STATIC = '''@__loment_arena_block = internal global [@ARENA16@ x i8] zeroinitializer

define internal ptr @__loment_arena() {
entry:
  ; **按 16 向上取整**（`#620`）：块的载荷在 `基址 + 8`，基址 16 对齐之后 `malloc`
  ; 才满足 C 的 `max_align_t`。多出的 16 字节保证取整后的尾端仍在数组内。
  %i = ptrtoint ptr @__loment_arena_block to i64
  %ia = add i64 %i, 15
  %im = and i64 %ia, -16
  %r = inttoptr i64 %im to ptr
  ret ptr %r
}
'''

#: `_IR_HEAP_HOSTED` 的**身子**：分配器本体 + 三个全局。与上面两段拼出两种 arena。
_IR_HEAP_HOSTED_BODY = '''define internal ptr @__loment_alloc(i32 %size) {
entry:
  %hb = call ptr @__loment_arena()
  %need0 = add i32 %size, 23
  %need = and i32 %need0, -16
  %head = load i32, ptr @__loment_freehead
  br label %floop
floop:
  %cur = phi i32 [ %head, %entry ], [ %nxt, %fnext ]
  %prev = phi i32 [ 0, %entry ], [ %cur, %fnext ]
  %fend = icmp eq i32 %cur, 0
  br i1 %fend, label %bump, label %fit
fit:
  %hp = getelementptr i8, ptr %hb, i32 %cur
  %bsz = load i32, ptr %hp
  %big = icmp uge i32 %bsz, %need
  br i1 %big, label %take, label %fnext
fnext:
  %n4 = add i32 %cur, 4
  %npp = getelementptr i8, ptr %hb, i32 %n4
  %nxt = load i32, ptr %npp
  br label %floop
take:
  %slack = sub i32 %bsz, %need
  %cansplit = icmp uge i32 %slack, 16
  %t4 = add i32 %cur, 4
  %tpp = getelementptr i8, ptr %hb, i32 %t4
  %rest = load i32, ptr %tpp
  br i1 %cansplit, label %split, label %nosplit
split:
  ; **块的记录尺寸只在「真拆了」的时候才改小**（`FujoJTOP/loment#368`）—— 理由见
  ; `_IR_HEAP` 同一条（这段与那一份逐字同源，只换 arena 的来处与寻址）。
  %so = add i32 %cur, %need
  %spp = getelementptr i8, ptr %hb, i32 %so
  store i32 %slack, ptr %spp
  %so4 = add i32 %so, 4
  %spp4 = getelementptr i8, ptr %hb, i32 %so4
  store i32 %rest, ptr %spp4
  store i32 %need, ptr %hp
  br label %relink
nosplit:
  ; 不拆：**尺寸原样留着**（就是 `%bsz`）。
  br label %relink
relink:
  %newhead = phi i32 [ %so, %split ], [ %rest, %nosplit ]
  %ishead = icmp eq i32 %prev, 0
  br i1 %ishead, label %sethead, label %setprev
sethead:
  store i32 %newhead, ptr @__loment_freehead
  br label %taken
setprev:
  %p4 = add i32 %prev, 4
  %ppp = getelementptr i8, ptr %hb, i32 %p4
  store i32 %newhead, ptr %ppp
  br label %taken
taken:
  %t4b = add i32 %cur, 4
  %tppb = getelementptr i8, ptr %hb, i32 %t4b
  store i32 -1, ptr %tppb
  %ko = add i32 %cur, 8
  %kp = getelementptr i8, ptr %hb, i32 %ko
  ret ptr %kp
bump:
  %off = load i32, ptr @__loment_off
  %nxtoff = add i32 %off, %need
  %fits = icmp ule i32 %nxtoff, @ARENA@
  br i1 %fits, label %bok, label %boom
boom:
  call void @__loment_abort()
  unreachable
bok:
  store i32 %nxtoff, ptr @__loment_off
  %wp = getelementptr i8, ptr %hb, i32 %off
  store i32 %need, ptr %wp
  %w4 = add i32 %off, 4
  %wp4 = getelementptr i8, ptr %hb, i32 %w4
  store i32 -1, ptr %wp4
  %bo = add i32 %off, 8
  %bp = getelementptr i8, ptr %hb, i32 %bo
  ret ptr %bp
}

define internal void @__loment_free(ptr %p) {
entry:
  %hb = call ptr @__loment_arena()
  %base = ptrtoint ptr %hb to i64
  %pi = ptrtoint ptr %p to i64
  %d64 = sub i64 %pi, %base
  %d32 = trunc i64 %d64 to i32
  %alo = icmp uge i32 %d32, 16
  br i1 %alo, label %inrange, label %out
inrange:
  %offa = load i32, ptr @__loment_off
  %ahi = icmp ule i32 %d32, %offa
  br i1 %ahi, label %align, label %out
align:
  %m7 = and i32 %d32, 7
  %aok = icmp eq i32 %m7, 0
  br i1 %aok, label %hdr, label %out
hdr:
  %hi = sub i32 %d32, 8
  %hp = getelementptr i8, ptr %hb, i32 %hi
  %sz = load i32, ptr %hp
  %h4 = add i32 %hi, 4
  %hpp = getelementptr i8, ptr %hb, i32 %h4
  %nx = load i32, ptr %hpp
  %onloan = icmp slt i32 %nx, 0
  br i1 %onloan, label %sane, label %out
sane:
  %szok = icmp uge i32 %sz, 8
  %hend = add i32 %hi, %sz
  %endok = icmp ule i32 %hend, %offa
  %hok = and i1 %szok, %endok
  br i1 %hok, label %check, label %out
check:
  ; ---- 擦除载荷（#789）------------------------------------------------------------
  ; 与 `_IR_HEAP` 同一条：`free` 之后这块随时会被下一次 `alloc` 原样交出去，不擦就是
  ; 上一任的字节泄给新主人（CWE-200/457）。arena 来自宿主 `malloc`，**更没有**零初
  ; 保证 —— 第一次分配就可能看到别的进程/旧分配留下的内容，所以这条在这里更要紧。
  %zstart = add i32 %hi, 8
  br label %zloop
zloop:
  %zi = phi i32 [ %zstart, %check ], [ %znext, %zbody ]
  %zdone = icmp uge i32 %zi, %hend
  br i1 %zdone, label %zend, label %zbody
zbody:
  %zpp = getelementptr i8, ptr %hb, i32 %zi
  store i8 0, ptr %zpp
  %znext = add i32 %zi, 1
  br label %zloop
zend:
  %off = load i32, ptr @__loment_off
  %istail = icmp eq i32 %hend, %off
  br i1 %istail, label %rewind, label %link
out:
  ret void
rewind:
  store i32 %hi, ptr @__loment_off
  ret void
link:
  %head = load i32, ptr @__loment_freehead
  br label %lloop
lloop:
  %cur = phi i32 [ %head, %link ], [ %nxt, %lcont ]
  %prev = phi i32 [ 0, %link ], [ %cur, %lcont ]
  %lend = icmp eq i32 %cur, 0
  %after = icmp ugt i32 %cur, %hi
  %stop = or i1 %lend, %after
  br i1 %stop, label %ins, label %lcont
lcont:
  %l4 = add i32 %cur, 4
  %lpp = getelementptr i8, ptr %hb, i32 %l4
  %nxt = load i32, ptr %lpp
  br label %lloop
ins:
  %i4 = add i32 %hi, 4
  %ipp = getelementptr i8, ptr %hb, i32 %i4
  store i32 %cur, ptr %ipp
  %ishead2 = icmp eq i32 %prev, 0
  br i1 %ishead2, label %sethead, label %setprev
sethead:
  store i32 %hi, ptr @__loment_freehead
  ret void
setprev:
  %q4 = add i32 %prev, 4
  %qpp = getelementptr i8, ptr %hb, i32 %q4
  store i32 %hi, ptr %qpp
  ret void
}

@__loment_heap = internal global ptr zeroinitializer
@__loment_off = internal global i32 8
@__loment_freehead = internal global i32 0
'''


def _heap_indirect(arena: str, nbytes: int) -> str:
    """把"头 + 一段 `@__loment_arena()` + 身子"拼成一份**间接寻址**的分配器。

    两处用它：`hosted`（arena 从宿主的 `malloc` 来）与 **FFI**（arena 是产物里那块静态
    数组，见 `_IR_ARENA_STATIC`）。拼出来的两份**只差 arena 那一段** —— 分配器本体、分配器
    状态、块的形状都是同一份文本，因为那才是"换 arena 不该动的东西"。
    """
    return (_IR_HEAP_HOSTED_HEAD + arena + "\n" + _IR_HEAP_HOSTED_BODY).replace(
        "@ARENA16@", str(nbytes + 16)).replace("@ARENA@", str(nbytes))


_IR_HEAP_HOSTED = _heap_indirect(_IR_ARENA_HOST, HOSTED_ARENA_BYTES)

#: `FFI` 那一份的 arena 字节数（`docs/219` §8b 的 S2）。
#:
#: **量出来的，不是挑的**：真 `libz.a` 的 `deflateInit`（memLevel 默认 8）在这里要
#: **256–512 KiB** —— 512 KiB 起 `compress → uncompress → 原文` 才跑完（实测矩阵见
#: `docs/219` §8b）。取 1 MiB 是给它留一档余量。
#:
#: ⚠ **与 `HOSTED_ARENA_BYTES` 绑在一起**：`gc_auto` 那一档的收集器（标记表 = `arena/8`
#: 行）**两份共用同一段文本**（`_IR_GC_HOSTED`）—— 前提就是这两个数**相等**。改一个必须
#: 同时改另一个，否则 FFI + `gc_auto` 那份的表按错的 arena 算。这条不是注释，是约束。
FFI_ARENA_BYTES = 1 << 20
assert FFI_ARENA_BYTES == HOSTED_ARENA_BYTES, "FFI 与 hosted 的收集器共用文本，两个数必须相等"
_IR_HEAP_FFI = _heap_indirect(_IR_ARENA_STATIC, FFI_ARENA_BYTES)

_RUST_RUNTIME = '''
// ---- Loment 运行时 (M15 堆分配) ----
#[allow(static_mut_refs)]
static mut __LOMENT_HEAP: [u8; 65536] = [0; 65536];
#[allow(static_mut_refs)]
static mut __LOMENT_OFF: usize = 0;

fn __loment_alloc(size: u32) -> *mut u8 {
    unsafe {
        let off = __LOMENT_OFF;
        let end = off + size as usize;
        if end > 65536 {
            panic!("loment: heap oom");
        }
        __LOMENT_OFF = end;
        __LOMENT_HEAP.as_mut_ptr().add(off)
    }
}
fn __loment_load8(p: *mut u8, off: u32) -> u8 {
    unsafe { *p.add(off as usize) }
}
// `print_num`（`docs/296` §2.7）。原生后端是运行期里那段不借 libc 的十进制转换；
// 这一侧 Rust 有 `format!`，用的是同一个十进制写法，输出字节相同。
fn __loment_print_num(n: i64) -> u32 {
    let s = format!("{}", n);
    let mut __r: i64;
    unsafe { core::arch::asm!("syscall", inlateout("rax") 1i64 => __r,
        in("rdi") 1i64, in("rsi") s.as_ptr() as i64, in("rdx") s.len() as i64,
        lateout("rcx") _, lateout("r11") _); }
    (__r as u32)
}
fn __loment_store8(p: *mut u8, off: u32, v: u8) {
    unsafe { *p.add(off as usize) = v; }
}

// ---- P4: 能力域运行时 ----
#[allow(static_mut_refs)]
static mut __LOMENT_AUDIT: [u64; 16] = [0; 16];

// **审计只在放行那一支里加**（`#162`）。原先 `__loment_guard` 先 `+= 1` 再判界,
// 于是越界的那一次**已经写了审计**才 panic —— SECURITY.md 属性 1（traps, with no
// other side effect）与属性 2（计数 == 放行次数）都不成立, 而且与 IR 后端分岔:
// 那边的审计只在 `gok` 块里, trap 块是光秃秃的 `__loment_abort()/unreachable`。
// 结构照 IR 镜像: 放行 -> `__loment_audit`, 越界 -> `__loment_trap`, 两个函数各管一事。
fn __loment_audit(cap: usize) {
    unsafe {
        __LOMENT_AUDIT[cap] += 1;
    }
}
fn __loment_trap(cap: usize, idx: u64) {
    panic!("loment: capability {} violation at {}", cap, idx);
}

// ---- 能力域：虚拟钟与十五种判决（docs/306-308）----
#[allow(static_mut_refs)]
static mut __LOMENT_NOW: u64 = 0;
#[allow(static_mut_refs)]
static mut __LOMENT_USED: [[u64; 64]; 16] = [[0; 64]; 16];
#[allow(static_mut_refs)]
static mut __LOMENT_WIT: [[u64; 64]; 16] = [[0; 64]; 16];
#[allow(static_mut_refs)]
static mut __LOMENT_OBL: [[u64; 64]; 16] = [[0; 64]; 16];
#[allow(static_mut_refs)]
static mut __LOMENT_GEN: [[u64; 64]; 16] = [[0; 64]; 16];
#[allow(static_mut_refs)]
static mut __LOMENT_QUAL: [u64; 16] = [255; 16];

// `docs/320` S1：对象代。读与翻页都先判界；界外 panic，不静默回绕。
fn __loment_gen_read(st: &[u64], idx: u64, lo: u64, hi: u64, flags: u64) -> u64 {
    let bound = ((flags & 1) != 0 || idx >= lo) && ((flags & 2) != 0 || idx <= hi);
    if !bound {
        panic!("loment: generation index {} out of [{}, {}]", idx, lo, hi);
    }
    st[(idx - lo) as usize]
}

fn __loment_gen_bump(st: &mut [u64], idx: u64, lo: u64, hi: u64, flags: u64) {
    let bound = ((flags & 1) != 0 || idx >= lo) && ((flags & 2) != 0 || idx <= hi);
    if !bound {
        panic!("loment: generation index {} out of [{}, {}]", idx, lo, hi);
    }
    st[(idx - lo) as usize] += 1;
}

fn __loment_tick() {
    unsafe {
        __LOMENT_NOW += 1;
    }
}

// `docs/313`：每个域实例的状态是一段 `&mut [u64]` —— 顶层能力传全局表的那一行，
// 块级域传块入口分配的栈数组。`kind | 128` = 只判成员、不记账（链上的祖先）。
fn __loment_qual_store(st: &mut [u64], v: u64) {
    st[0] = if v > 255 { 255 } else { v };
}

fn __loment_discharge(st: &mut [u64], cap: usize, idx: u64) {
    let slot = (idx & 63) as usize;
    let v = st[slot];
    if v == 0 || unsafe { __LOMENT_NOW } > v {
        panic!("loment: capability {} has no live obligation", cap);
    }
    st[slot] = 0;
}

fn __loment_guard2(st: &mut [u64], cap: usize, idx: u64, aux: u64, lo: u64, hi: u64,
                   kind: u64, param: u64, flags: u64) {
    let k = kind & 127;
    let silent = (kind & 128) != 0;
    let pm = if param == 0 { 1 } else { param };
    let bound = ((flags & 1) != 0 || idx >= lo) && ((flags & 2) != 0 || idx <= hi);
    let now = unsafe { __LOMENT_NOW };
    let ok = match k {
        1 => !bound,
        2 => now < pm && bound,
        3 => {
            let org = lo + (now / pm) * pm;
            idx >= org && idx < org + pm && bound
        }
        4 => {
            let lo0 = if now > pm { now - pm } else { 0 };
            idx >= lo0 && idx <= now
        }
        5 => now <= pm && bound,
        6 => bound && idx <= lo + pm * now,
        7 => bound && st[(idx - lo) as usize] < pm,
        8 => {
            let w = idx % pm;
            w >= lo && w <= hi
        }
        9 => {
            let odd = (now / pm) & 1 != 0;
            bound != odd
        }
        10 => {
            let q = st[0];
            idx >= lo && idx <= lo + ((hi - lo) * q) / 255
        }
        11 => ((param >> (aux & 63)) & 1) != 0 && bound,
        12 => bound && st[(aux & 63) as usize] < pm,
        13 => {
            let key = (idx << 16) | (aux & 0xffff);
            key >= lo && key <= hi
        }
        14 => bound && st[(idx & 63) as usize] == 0,
        15 => bound && st[(idx - lo) as usize] == aux,
        _ => bound,
    };
    if !ok {
        __loment_trap(cap, idx);
    }
    if silent {
        return;
    }
    __loment_audit(cap);
    if k == 7 {
        st[(idx - lo) as usize] += 1;
    }
    if k == 12 {
        st[(aux & 63) as usize] += 1;
    }
    if k == 14 {
        st[(idx & 63) as usize] = now + pm;
    }
}
'''


def _rust_t(t: str) -> str:
    if t == "str":
        return "&'static str"
    if t == "ptr":  # M15
        return "*mut u8"
    if t == "()":  # M16: unit
        return "()"
    if _is_mut_slice(t):
        return f"&mut [{_slice_elem(t)}]"
    if _is_slice(t):
        return f"&[{_slice_elem(t)}]"
    return t
BIN_OPS = (
    "||", "&&", "==", "!=", "<=", ">=", "<", ">",
    "|", "^", "&", "<<", ">>", "+", "-", "*", "/", "%",
)
UN_OPS = ("-", "!", "&")
# Rust 的运算符优先级 (数值越大结合越紧)
PRECEDENCE = {
    "||": 1, "&&": 2,
    "==": 3, "!=": 3,
    "<": 4, "<=": 4, ">": 4, ">=": 4,
    "|": 5, "^": 6, "&": 7,
    "<<": 8, ">>": 8,
    "+": 9, "-": 9,
    "*": 10, "/": 10, "%": 10,
    # `as` 低于一元、高于二元乘除（#2116）：`*r as u64` 是 `(*r) as u64`，
    # `x as u64 * 2` 是 `(x as u64) * 2`。它不在下面的二元循环里消费
    # （右侧是类型不是表达式），只由 `_parse_expr` 的那格 ident 分支读这个数。
    "as": 11,
}

# ---------------------------------------------------------------- 语法树


def _is_array(t: str) -> bool:
    return t.startswith("[") and t.endswith("]") and ";" in t


def _is_slice(t: str) -> bool:
    """只读切片 `[T]` 或可变切片 `mut [T]` (M3/M4): ptr + len 视图。"""
    return (t.startswith("[") and t.endswith("]") and ";" not in t) or (
        t.startswith("mut [") and t.endswith("]")
    )


def _is_mut_slice(t: str) -> bool:
    return t.startswith("mut [")


def _slice_elem(t: str) -> str:
    return t[5:-1].strip() if _is_mut_slice(t) else t[1:-1].strip()


def _array_elem(t: str) -> str:
    return t[1:t.rindex(";")].strip()


def _array_len(t: str) -> int:
    return int(t[t.rindex(";") + 1:-1].strip())


def _fn_ty_split(t: str) -> tuple[list[str], str] | None:
    """`(A,B)->C` -> `(["A", "B"], "C")`；不是函数类型返回 `None`。

    类型在参考实现里是**字符串**，所以函数类型也编成字符串。**逗号后不留空格** ——
    两个实现拼出来的那一串必须逐字符相同，否则同一个类型"看着一样却不相等"。
    实参表里可以嵌 `(B)->C` / `[T; N]` / `Pair<u32>`，切逗号要按括号深度走。
    """
    if not t.startswith("("):
        return None
    depth = 0
    i = 0
    while i < len(t):
        c = t[i]
        if c in "(<[":
            depth += 1
        elif c in ")>]":
            depth -= 1
            if depth == 0:
                break
        i += 1
    if depth != 0 or not t.startswith("->", i + 1) or i + 3 >= len(t):
        return None
    inner = t[1:i]
    ret = t[i + 3:]
    args: list[str] = []
    if inner:
        start, d = 0, 0
        for k, c in enumerate(inner):
            if c in "(<[":
                d += 1
            elif c in ")>]":
                d -= 1
            elif c == "," and d == 0:
                args.append(inner[start:k])
                start = k + 1
        args.append(inner[start:])
    return args, ret


def _fn_ty_make(args: list[str], ret: str) -> str:
    """`(["A", "B"], "C")` -> `"(A,B)->C"`（无空格，见 `_fn_ty_split`）。"""
    return f"({','.join(args)})->{ret}"


def _is_ref(t: str) -> bool:
    """`&T` / `&mut T` / `&a T` / `&mut a T`（`docs/299`）。"""
    return t.startswith("&")


#: 借用类型的**解析式**：`&` [mut ] [区域名 ] 被借类型。
#: 区域标记与普通类型靠**空格**分开（`&a u32` vs `&u32`；`&Pair<u32, u32>` 里的
#: 空格前面不是标识符，所以不会被误读成标记）。
_REF_RE = re.compile(r"^&(mut )?(?:([A-Za-z_]\w*) )?(.+)$")


def _ref_parts(t: str) -> tuple[bool, str, str]:
    """`(可变?, 区域标记, 被借类型)` —— 不是借用类型时抛 `ValueError`。"""
    m = _REF_RE.match(t)
    if m is None:
        raise ValueError(f"不是借用类型: {t!r}")
    return bool(m.group(1)), (m.group(2) or ""), m.group(3)


def _ref_mut(t: str) -> bool:
    return _ref_parts(t)[0]


def _ref_region(t: str) -> str:
    return _ref_parts(t)[1]


def _ref_elem(t: str) -> str:
    return _ref_parts(t)[2]


def _deref_type(t: str | None) -> str | None:
    """自动解一层借用（字段/下标访问用，`docs/299` §3.4）。"""
    return _ref_elem(t) if t and _is_ref(t) else t


#: `docs/345` C2：本模块已降级的类层次。只用于**引用**的子类型检查
#: （`&Child` -> `&Base`）；按值转换会改变布局，C2 不做。
_CLASS_PARENTS: dict[str, str] = {}


def _is_subclass(a: str, b: str) -> bool:
    seen: set[str] = set()
    cur = a
    while cur and cur not in seen:
        if cur == b:
            return True
        seen.add(cur)
        cur = _CLASS_PARENTS.get(cur, "")
    return False


def _type_compat(a: str | None, b: str | None) -> bool:
    """两个类型**同形**吗（`docs/299`）：区域标记只是来源标注，不参与比较。

    `&a u32` 与 `&u32` 是同一个类型；`&mut T` 与 `&T` 不是。C2 起，
    `&Child` 可以传给 `&Base`（单继承的引用子类型）。
    """
    if a == b:
        return True
    if a is None or b is None:
        return False
    if _is_ref(a) and _is_ref(b):
        ae, be = _ref_elem(a), _ref_elem(b)
        return (_ref_mut(a) == _ref_mut(b)
                and (_type_compat(ae, be)
                     or (not _is_ref(ae) and not _is_ref(be)
                         and _is_subclass(ae, be))))
    return False


def _type_ok(t: str, known: set[str]) -> bool:
    """类型是否已声明: 基类型 / struct 名 / 由它们构成的数组、切片、借用或函数类型。"""
    if t in known:
        return True
    fn = _fn_ty_split(t)
    if fn is not None:
        args, ret = fn
        return _type_ok(ret, known) and all(_type_ok(a, known) for a in args)
    if _is_ref(t):
        return _type_ok(_ref_elem(t), known)
    if _is_array(t):
        return _type_ok(_array_elem(t), known)
    if _is_slice(t):
        return _type_ok(_slice_elem(t), known)
    return False


#: 类型位置上的未知名 —— **一条独立的诊断**（`#323`），消息形如
#: `未知类型 f64（let a 的类型）`，分类进 **E030**。
#:
#: **为什么不并进 E002**：按 `loment_diag` 那张表"码按修法分"的口径，两边的修法根本不是
#: 一件事。E002 的修法是"先声明这个名字 / 改拼写 / 补 `use`"；而 `f64` 在类型位上，用户
#: 要做的是"**这门语言没有这个类型**"（Loment 没有浮点，`loment types` 只列整型与聚合）。
#: 并进去的代价实测过：0.1.4.5 给的是 `error[E002]: undeclared name` + 一张讲"没有类型推断、
#: 先定义后使用、跨模块要 `pub`"的建议表 —— 三条都不适用，用户会去找一个不存在的拼写错误。
#:
#: **消息里为什么带那段括号**：同一个码在六处触发（字段 / 载荷 / 返回 / 形参 / let / 数组
#: 元素），而渲染器只给 `--> file:line`，丢了角色就只剩一个光秃秃的类型名。角色是**事实**，
#: 不是建议，所以它并进消息不违反上面的分工。
#:
#: **那六处为什么把字面文本写在各自的 f-string 里，不共用一个助手函数**：判据
#: `loment_err_test::test_every_message_the_compiler_can_print_has_a_code` 是**扫模板**的 ——
#: 它把 `errs.append(...)` 的参数取出来，非字面量的占位代成 `1` 再送 `classify()`。助手函数
#: 会让模板退化成 `1: 1`，那条判据当场红。这里重复六遍字面量是**判据要求的**，不是疏忽。


def _extern_ty_ok(t: str) -> bool:
    """`extern fn` 签名里允许的类型 (docs/173 §3)。

    第 1 阶段只收**标量与 ptr**。三条被挡在外面, 每条都有理由, 而且都会**改变调用点的
    代码形状** —— 那正是"报错退出、不静默错编"要挡的东西:

    * `str` —— 它是"指针 + 长度", **不是 C 字符串**。谁补 NUL、谁负责释放, 是一层独立的
      约定, 得先有 `cstr` 之类的转换 (阶段 2)。
    * 聚合按值 (struct/enum/数组/切片) —— System V 要按字段分类拆进寄存器, 大于 16 字节
      走内存。这是独立一块规则, 不是"顺手支持一下"。
    * 变参 —— 第 1 阶段的签名是定长的。
    """
    return t in INT_TYPES or t in ("ptr", "bool")


@dataclass
class Capability:
    name: str
    space: str
    lo: int
    hi: int
    revocable: bool
    line: int
    #: 时律 / 极性（`docs/306` §2–§5）。`regular` = 一般类闭区间，今天的行为。
    kind: str = "regular"
    #: 时律参数（窗口 / 周期 / 预算 / 次数）。`0` = 该律不吃参数。
    param: int = 0
    #: 形状的开端：true = 该侧无界（`[()..hi]` / `[lo..()]` / `[()..()]`）。
    lo_inf: bool = False
    hi_inf: bool = False


#: 时律 / 极性 → 运行期编号（`tools/lomentc.py` 与 `loment/selfhost/codegen.lomt` 必须一致）。
CAP_KIND_ID = {
    "regular": 0,
    "danger": 1,
    "epoch": 2,
    "far": 3,
    "sliding": 4,
    "decaying": 5,
    "growing": 6,
    "consumed": 7,
    # 时类剩下的三条（`docs/306` §5.1–§5.2）与语境类四条（`docs/307` §1–§5）。
    "cyclic": 8,
    "generational": 9,
    "adaptive": 10,
    "subject": 11,
    "witnessed": 12,
    "flow": 13,
    "reachable": 14,
    #: `docs/320` S1：对象代。第二个实参是**期望的代**，不是主体/票号。
    "revision": 15,
}
#: 吃一个整型参数的律。
CAP_PARAM_KINDS = ("epoch", "far", "sliding", "decaying", "growing", "consumed",
                   "cyclic", "generational", "subject", "witnessed", "reachable")
#: 守卫要第二个实参（`guard cap(x, aux);`）的律。`flow` 的 aux 是目标节点，
#: `subject` 的是主体号，`witnessed` 的是票号，`revision` 的是对象代。
CAP_AUX_KINDS = ("subject", "witnessed", "flow", "revision")
#: 有状态（每个域实例一份）的律：消耗 / 自适应 / 见证 / 可达 / 对象代（`docs/313` §4）。
_STATEFUL_KINDS = (7, 10, 12, 14, 15)
#: 编号 → 律名（检查器拿回字符串用）。
CAP_KIND_NAME = {v: k for k, v in CAP_KIND_ID.items()}
#: 要第二个实参的那几种（编号版）。
_AUX_KIND_IDS = (CAP_KIND_ID["subject"], CAP_KIND_ID["witnessed"], CAP_KIND_ID["flow"],
                 CAP_KIND_ID["revision"])


def _cap_shape(c: Capability) -> str:
    """形状的源码写法，用于诊断（`[()..hi]` / `[lo..()]` / `[()..()]`）。"""
    lo = "()" if c.lo_inf else str(c.lo)
    hi = "()" if c.hi_inf else str(c.hi)
    return f"[{lo}..{hi}]"


def _cap_constraint_errors(noun: str, name: str, lo: int, hi: int, lo_inf: bool,
                           hi_inf: bool, kind: str, param: int, line: int) -> list:
    """形状 / 时律参数的共同前提（顶层 `capability` 与块级 `domain` 同一套）。"""
    out = []
    if kind in CAP_PARAM_KINDS and param <= 0:
        out.append(f"{line}: {noun} {name} 的 {kind} 参数必须为正")
    if kind in CAP_PARAM_KINDS and param >= (1 << 24):
        # 自举侧把 kind/flags/param 打包进表项剩下的 4 字节（param 占 24 位）。
        out.append(f"{line}: {noun} {name} 的 {kind} 参数必须小于 2^24")
    if kind == "consumed":
        if lo_inf or hi_inf:
            out.append(f"{line}: {noun} {name} 是 consumed，域必须有上下界")
        elif hi - lo + 1 > 64:
            out.append(f"{line}: {noun} {name} 是 consumed，域宽 {hi - lo + 1} 超过 64")
    if kind == "cyclic":
        if lo_inf or hi_inf:
            out.append(f"{line}: {noun} {name} 是 cyclic，域必须有上下界")
        elif param <= hi:
            out.append(f"{line}: {noun} {name} 的 cyclic 周期 {param} 必须大于上界 {hi}")
    if kind in ("generational", "adaptive", "flow"):
        if lo_inf or hi_inf:
            out.append(f"{line}: {noun} {name} 是 {kind}，域必须有上下界")
    if kind == "reachable":
        if lo_inf or hi_inf:
            out.append(f"{line}: {noun} {name} 是 reachable，域必须有上下界")
        elif hi - lo + 1 > 64:
            out.append(f"{line}: {noun} {name} 是 reachable，域宽 {hi - lo + 1} 超过 64")
    if kind == "revision":
        if noun == "域":
            # `docs/320` S1：对象代只挂在顶层 capability 上。块级域是每帧实例，
            # 它的"对象代"就是块的寿命，不需要再开一张表。
            out.append(f"{line}: {noun} {name} 不能是 revision（对象代只用于顶层 capability）")
        if lo_inf or hi_inf:
            out.append(f"{line}: {noun} {name} 是 revision，域必须有上下界")
        elif hi - lo + 1 > 64:
            out.append(f"{line}: {noun} {name} 是 revision，域宽 {hi - lo + 1} 超过 64")
    return out


@dataclass
class Struct:
    name: str
    fields: list  # list[tuple[str, str]]
    line: int
    pub: bool = False
    tparams: list = field(default_factory=list)  # M7
    from_generic: str = ""                       # M45: 由哪个泛型声明单态化而来
    generic_args: list = field(default_factory=list)  # M45: 单态化实参
    #: 与 `fields` 一一对应的**字段名 token 行号**（1-based）。`lomdoc` 取字段的 `///`
    #: 要用它；空表 = 这份声明不是从源码读出来的（预置 / 合成），生成器就当没有注释。
    field_lines: list = field(default_factory=list)


@dataclass
class ClassMethod:
    """C0 的类方法骨架（`docs/345` §1.1）：修饰符是数据，语义留给 C1/C2。"""
    func: "Func"
    virtual: bool = False
    override: bool = False
    abstract: bool = False


@dataclass
class ClassDecl:
    """C0 的类骨架：只存名字/父类/字段/方法与修饰符；不发射、不进 vtable。"""
    name: str
    line: int
    parent: str = ""
    abstract: bool = False
    pub: bool = False
    fields: list = field(default_factory=list)  # list[tuple[str, str, int]]
    methods: list = field(default_factory=list)  # list[ClassMethod]


@dataclass
class FieldAccess:
    obj: object
    name: str
    line: int


@dataclass
class StructLit:
    name: str
    inits: list  # list[tuple[str, object]]
    line: int


@dataclass
class Param:
    name: str
    type: str
    #: 值的空间标签（`docs/313` §2）：`a: [u32; 64] in disk` 的 `disk`。空 = 没有。
    space: str = ""
    #: 切片借用上的区域标记（`b: &a [u32]`，`docs/299` §3.3）：规范化之后类型串是 `[u32]`，
    #: 标记放这里。非切片借用的标记仍编码在 `type` 里（`&a u32`）。
    region: str = ""


@dataclass
class IntLit:
    value: int
    line: int


@dataclass
class BoolLit:
    value: bool
    line: int


@dataclass
class StrLit:
    value: str
    line: int


@dataclass
class Ident:
    name: str
    line: int


@dataclass
class Call:
    name: str
    args: list
    line: int
    #: Tur 2 才有的内建（`TUR2_BUILTINS`）：Tur 1 里同名的用户函数照旧优先。
    tur2: bool = False


@dataclass
class GenOf:
    """`generation CAP(EXPR)` —— 读一个 `revision` 槽的当前对象代（`docs/320` S1）。

    返回 `u64`。这是"对象代"在源码里的最小入口：调用方把读到的代随引用一起保存，
    之后用 `guard CAP(idx, gen)` 判它还是不是同一个对象。
    """
    cap: str
    expr: object
    line: int
    cap_id: int = 0
    is_block: bool = False
    kind_id: int = -1
    lo: int = 0
    hi: int = 0
    flags: int = 0


@dataclass
class Bin:
    op: str
    left: object
    right: object
    line: int


@dataclass
class Un:
    op: str
    expr: object
    line: int


@dataclass
class Lambda:
    """`(x) => expr` / `(x: T, y) => expr` —— 闭包（`docs/348`）。

    `params` 的类型可以缺省：从**期望类型**（`let` 的标注、实参位置、返回位置）推。
    `captures` 由检查器填：`(名字, 类型, 是否按借)`。按借的捕获存**地址**，其余按值
    存进闭包记录；两种都在调用时由被生成的函数体从 `%env` 取。
    """
    params: list = field(default_factory=list)
    body: object = None
    line: int = 0
    captures: list = field(default_factory=list)


@dataclass
class EnumDecl:
    name: str
    variants: list  # list[str]
    line: int
    payloads: dict = field(default_factory=dict)  # variant -> 载荷类型 (无载荷者不出现)
    pub: bool = False
    tparams: list = field(default_factory=list)  # M7
    from_generic: str = ""                       # M45
    generic_args: list = field(default_factory=list)  # M45
    from_prelude: bool = False   # M10 预置 Option/Result: 由 load() 注入**每个**模块,
                                 # 单元级唯一性检查必须排除它 (否则多模块单元必报假重名)
    #: 与 `variants` 一一对应的**变体名 token 行号**（1-based），用法同 `Struct.field_lines`。
    variant_lines: list = field(default_factory=list)


@dataclass
class EnumPath:
    enum: str
    variant: str
    line: int
    bind: str | None = None  # match 模式绑定名


@dataclass
class EnumCtor:
    enum: str
    variant: str
    arg: object
    line: int


@dataclass
class AssocCall:
    """`Type::name(args)` —— 类/枚举的关联调用（`docs/345` §1.1）。

    解析器手里没有类型表，分不清 `Shape::new` 与 `Color::Rgb`；降级那一趟
    （`_lower_classes`）拿到本模块的类/枚举之后把它落成 `Call` 或 `EnumCtor`。
    单实参的 `Color::Rgb(x)` 仍按旧路直接出 `EnumCtor`，所以默认档的 AST 不变。
    """
    ty: str
    name: str
    args: list
    line: int


@dataclass
class Match:
    subject: object
    arms: list  # list[tuple[Path | None, list]]  None = 通配 _
    line: int


@dataclass
class MatchExpr:
    """Tur 2026.3 的 `match e { P => a, _ => b }` 表达式（`docs/336`）。

    **只存在于解析到反糖之间**：`_desugar_matchexpr` 把它降成一条普通 `Match`
    语句，每一臂的表达式变成给目标赋值的块。v1 只收 `let` 的整个初值；
    臂体各是一个表达式、用逗号分隔。
    """

    subject: object
    arms: list  # list[tuple[Path | None, object]]
    line: int


@dataclass
class For:
    var: str
    lo: object
    hi: object
    body: list
    line: int
    #: 循环体的 **token 跨度**（半开）与"末尾能不能批量归还"（`docs/210` §2 的 L2）。
    #: 跨度由解析器记（它是唯一同时握着 token 流与 AST 的地方）；`l2` 由 `parse()` 末尾
    #: 那一趟填 —— 与 `Func.l0` 同一个理由：**规则定义在 token 流上**（见 `_l0_promotable`）。
    tok_at: int = 0
    tok_end: int = 0
    l2: bool = False
    #: **L1**（`docs/210` §2.5）：本循环之后要还掉的名字（"最后一次用处"落在体内）。
    l1: list = field(default_factory=list)


@dataclass
class ForEach:
    """Tur 2 的 `for x in xs { }`（`docs/296` §2.2）：**只存在于解析到反糖之间**。

    反糖（`_desugar_foreach`）把它变成普通的 `let __i$N` + `while`，所以检查器、代码生成、
    Rust 后端、L0/L1/L2 那些按语句类型分派的趟**一行都不用认识它**。
    源可以是**具名的数组/切片变量**（Tur 2），或 2026.3 的**调用**（`src_expr`，
    返回数组/切片）；元素类型在反糖时定下来。
    """

    var: str
    src: str
    body: list
    line: int
    tok_at: int = 0
    tok_end: int = 0
    #: Tur 2026.3 的 `for i, x in xs`：`i` 是下标副本（`u32`），`x` 是元素副本。
    idx: str | None = None
    #: Tur 2026.3 的 `for x in <call> {`：源是表达式时非 None，`src` 为空串。
    #: v1 只收调用（自举侧只有 `fn_ret` 能给出类型 token，`docs/334`）。
    src_expr: object | None = None


@dataclass
class ConstDecl:
    name: str
    type: str
    #: 整数常量是 `int`；`const NAME: str = "…"`（2026.3+，`docs/342`）是 `str`。
    value: object
    line: int
    pub: bool = False


@dataclass
class ArrayLit:
    items: list
    line: int


@dataclass
class Index:
    obj: object
    idx: object
    line: int
    #: `domain` 块的自动守卫链（`docs/313` §3）：外→内，每项是
    #: `(audit_id, lo, hi, kind, param, flags)`。空 = 不自动受检。
    doms: list = field(default_factory=list)


@dataclass
class Guard:
    cap: str
    expr: object
    line: int
    cap_id: int = 0   # 解析后填充
    lo: int = 0
    hi: int = 0
    #: 解析后填充：时律编号、参数、形状标志（bit0 = 下端无界，bit1 = 上端无界）。
    kind_id: int = 0
    param: int = 0
    flags: int = 0
    #: 语境类的第二个实参（`docs/307` §1–§5）：主体号 / 票号 / 目标节点。
    aux: object = None
    #: true = 指向块级域（`docs/313`），false = 顶层 capability。
    #: ⚠ **不要**在这里放回指 DomainBlock 的字段：`_machine_call_sites` 是通用
    #: dataclass 遍历，回指会成环（实测：递归上限当场炸）。
    is_block: bool = False
    #: **竖向树的整条链**（`docs/315` §4.1）：`(audit_id, lo, hi, kind, param, flags,
    #: is_leaf)`，外→内。显式 `guard leaf(x)` 也判祖先 —— 与自动守卫同一条事务性规则
    #: （`docs/308` §1.2：任一为假即拒绝，只有被点名的那层记账 / 转移）。
    chain: list = field(default_factory=list)
    #: **联动边 `⇄` 的伙伴**（`docs/315` §5.1）：`(cap_id, lo, hi, kind, param, flags,
    #: is_block)`。判决自己的那条之后，每个伙伴再判一次（silent：只判成员，不记账）。
    partners: list = field(default_factory=list)
    #: 反糖产生的守卫（`domain:for` 的循环头）。审计站点数**不数**它 —— 它不是用户
    #: 写的 `guard`，而自举侧只看得见源 token。
    synthetic: bool = False


@dataclass
class Tick:
    """`tick;` —— 推进一次虚拟钟（`docs/308` §2.1）。"""
    line: int


@dataclass
class Quality:
    """`quality cap = expr;` —— 喂给自适应域的质量（`docs/306` §5.2 第 7 条）。

    0..255，255 = 满宽（默认）。缩立即生效，扩要显式写这一句 —— 与 `docs/306` §3.2
    的单调律一致：写出来就是那次确认。
    """
    cap: str
    expr: object
    line: int
    cap_id: int = 0
    is_block: bool = False
    #: 联动组里的其它成员（`docs/315` §5）：质量写到整组。
    partners: list = field(default_factory=list)
    dom_kind_id: int = -1


@dataclass
class Couple:
    """`couple A, B;` —— 联动边 `⇄`（`docs/306` §6.2 / `docs/315` §5.1）。

    联动 = 同一个续期单位：对任一成员的守卫还要（**静默地**）确认其余成员在同一个
    位置上也仍然有效；`quality` 写到任一自适应成员上时，整组一起写。若干条 `couple`
    连成一片就求强连通分量 —— 一个分量就是一个**原子续期单位**（`docs/308` §2.5）。
    """
    names: list
    line: int


@dataclass
class Solid:
    """`solid NAME : A, B, …;` —— 立体图的**体**（`docs/315` §5.2）。

    一条 `solid` 等于：`couple A, B, …;` + 一个**名字**。名字解析到**第一个成员**
    （"体的根"）：`guard NAME(x)` 于是 = "判根本身 + 静默判其余成员"（剩下的由联动
    已经做了），`quality NAME = q;` 写到整组。体的审计落在根成员那一格 —— 一个体
    因此只多一条审计，不多占槽。

    三条轴由成员与它们的关系给出：位置（形状）、时间（律 / 续期）、质量（adaptive
    成员）。跨层（祖先与后代同体）允许 —— 祖先本来就在链上，后代作为伙伴再判一次。
    """
    names: list      # [体名, 成员0, 成员1, …]
    line: int


@dataclass
class Mutex:
    """`mutex A, B;` —— 互斥边 `⊥`（`docs/306` §6.2）：两个域的形状必须可证不相交。

    这是**编译期**的承诺（常量形状），运行期不产生任何指令。
    """
    names: list
    line: int


@dataclass
class Sibling:
    """`sibling A, B;` —— 显式的兄弟边（`docs/315` §4.2 横向树）。

    兄弟关系本来只由作用域隐含：同一个父下声明两个域，它们就是兄弟。写上这一句之后，
    "这两个域**有意的**是同一层的兄弟"成了可读、可查的声明 —— 父必须是同一个（块域看
    词法父，顶层能力看根），形状随各自声明。

    运行期一条指令都不发：它只是把横向树的一条边说出来。
    """
    names: list
    line: int


@dataclass
class Discharge:
    """`discharge cap(expr);` —— 结清一条 `reachable(k)` 义务（`docs/307` §5）。"""
    cap: str
    expr: object
    line: int
    cap_id: int = 0
    is_block: bool = False
    dom_kind_id: int = -1


@dataclass
class Retire:
    """`retire CAP(EXPR);` —— 把一个槽的对象代翻一页（O(1)，`docs/320` S1）。

    与 `free` 不是同一件事：`free` 归还存储，`retire` 只宣告"这个指称物的这条命结束了"。
    之后所有携带旧代的引用在下一次 `guard` 上失败。
    """
    cap: str
    expr: object
    line: int
    cap_id: int = 0
    is_block: bool = False
    kind_id: int = -1
    lo: int = 0
    hi: int = 0
    flags: int = 0


@dataclass
class Revoke:
    """`revoke NAME;` / `revoke NAME(x);` —— 撤销（`docs/306` §6.1 的 C2）。

    撤父 ⇒ 整棵子树拒绝：守卫本来就走整条竖向链，链上每一层各自读自己的撤销位，
    级联因此是链的自然结果，不需要额外的传播指令。顶层能力的撤销是**永久**的
    （墓碑：同一份产物里不会再被复位）；块域实例的撤销随实例结束而结束 ——
    下一轮循环是新实例，也就是新的节点（`docs/308` 的"块 = 实例"）。

    体的名字撤**全组成员**（`docs/315` §5.2：体要么整体续期、要么整体拒绝）。
    """
    name: str
    expr: object  # None = 撤整个实例；否则只撤一个位置
    line: int
    #: 解析后填（`_resolve_domains`）：[(is_block, audit_id)]，体名展开成全部成员。
    targets: list = field(default_factory=list)


@dataclass
class EffectOp:
    """`effect` 声明里的一个操作（`docs/341` §5.1）。A2 只收集，不发射。"""
    name: str
    params: list          # [(形参名, 类型)]
    ret: str
    requires: str         # 能力域要求；空串 = 不要求
    line: int


@dataclass
class EffectDecl:
    """`effect NAME { fn op(…) -> T; … }`（`docs/341` §5.1）。"""
    name: str
    ops: list             # [EffectOp]
    line: int


@dataclass
class Perform:
    """`perform E.op(…)` / `perform op(…)`（`docs/341` §5.2）。"""
    effect: str           # 空串 = 未限定，按 op 名唯一归因
    op: str
    args: list
    line: int


@dataclass
class HandlerArm:
    """处理器的一条臂（`docs/341` §5.3）。"""
    op: str
    params: list          # [形参名]
    body: list
    line: int


@dataclass
class Handle:
    """`handle E { BODY } with { ARMS }`（`docs/341` §5.3）。"""
    effect: str
    body: list
    arms: list            # [HandlerArm]
    line: int


@dataclass
class Resume:
    """处理器臂里的 `resume(x)`（`docs/341` §5.3）。"""
    arg: object
    line: int


@dataclass
class Let:
    name: str
    type: str
    expr: object  # None = 未初始化声明 (M9: let x: T;)
    line: int
    #: 值的空间标签（`docs/313` §2）：`let a: [u32; 64] in disk` 的 `disk`。
    space: str = ""


@dataclass
class DomainBlock:
    """`domain [NAME :] SPACE[lo..hi] [law]? { … }`（`docs/313` §2）。

    块 = 域实例：进入开始、退出结束。有状态的律在块入口于当前栈帧分配状态
    （`docs/313` §4）。`NAME` 为空 = 匿名块，只能用自动守卫。
    """
    name: str
    space: str
    lo: int
    hi: int
    lo_inf: bool
    hi_inf: bool
    kind: str
    param: int
    revocable: bool
    body: list
    line: int
    #: 审计槽号（模块内唯一；参考实现的 `_resolve_domains` 填）。
    audit_id: int = 0
    #: 显式的树边 `child_of PARENT`（`docs/315` §4.1）。空 = 只由括号隐含。
    child_of: str = ""
    #: **借用生命周期域**（`docs/318` §1）：`domain v : borrow(xs) { … }` 的 `xs`。
    #: 非空时 `space` 是 `borrow` / `borrow_mut`，形状的 lo/hi 不参与判断 —— 域的形状
    #: 是**区域**，不是位置。空 = 今天那种位置/时律形状。
    borrow_src: str = ""
    #: `borrow_mut(xs)` = 独占域；`borrow(xs)` = 共享域（`view` / `freeze` 都是它）。
    borrow_mut: bool = False
    #: 期 2 的三种形状（`docs/318` §2.3–§2.5）：`window` / `split` / `cursor`。
    #: 空串 = 期 1 的两种（`borrow` / `borrow_mut`）。三种的形状都是区域，不是位置。
    dom_mode: str = ""
    #: `window(xs, LO, N)` / `split(xs, LO, N)` 的两个**编译期**整数（期 2 只收字面量）。
    win_lo: int = 0
    win_n: int = 0


@dataclass
class Cast:
    expr: object
    type: str
    line: int


@dataclass
class Try:
    expr: object
    line: int


@dataclass
class Assign:
    target: object  # Ident | Index
    expr: object
    line: int


@dataclass
class Block:
    """**独立块语句**：`{ stmt* }`（`tur2027.1Alpha`，`docs/353` §2）。

    旧版次里写在语句位的 `{` 是解析错（#44）；alpha 起它是一个真正的块：
    里面的 `let` 只活到 `}`，出块即不可见。它没有值 —— 不是表达式。

    `kind` 只用于**审计块的来源**（`lspe pass` / `lgc` 窗口）：
    空串 = 用户写的独立块；其余 = 编译器摊平窗口时包的那层壳。
    """
    body: list
    line: int
    kind: str = ""
    #: `{` 之后 / `}` 的 token 下标（与 `If.then_at/then_end` 同一约定）。
    tok_at: int = 0
    tok_end: int = 0


@dataclass
class If:
    cond: object
    then: list
    otherwise: list
    line: int
    #: **两支各自的 token 跨度**（半开，`[at, end)`）—— 同 `While.tok_at/tok_end` 的约定：
    #: `at` 取 `{` **之后**那一格、`end` 取 `}` 那一格。`else if` 链上 `otherwise` 是
    #: **一条**语句，跨度就是那条语句本身。
    then_at: int = 0
    then_end: int = 0
    else_at: int = 0
    else_end: int = 0
    #: **L2**（`docs/210` §2.3）：这一支能不能在末尾批量归还（把前沿退回去）。
    #: 与 `While.l2` 同一条规则（`_l2_ok`），只是"体"换成了分支。
    then_l2: bool = False
    else_l2: bool = False


@dataclass
class IfExpr:
    """Tur 2026.3 的 `if c { a } else { b }` 表达式（`docs/335`）。

    **只存在于解析到反糖之间**：`_desugar_ifexpr` 把它降成一条普通 `If` 语句，
    两支各给目标赋一次值（目标先以 `let x: T;` 声明）。v1 只收 `let` 的初值位置，
    两支各是**一个表达式**（没有语句、必须有 `else`）。
    """

    cond: object
    then: object
    otherwise: object
    line: int
    then_at: int = 0
    then_end: int = 0
    else_at: int = 0
    else_end: int = 0


def _find_node(o, cls):
    """深度优先找出**第一个** `cls` 节点（`None` = 没有）。

    `catch return` / `catch |e|` 的类型规则要拿到那个 `Fallback` 节点本身，而
    `_contains_node` 只回答"有没有"。遍历面与它同一条（dataclass 字段 + list/tuple）。
    """
    if isinstance(o, cls):
        return o
    if is_dataclass(o) and not isinstance(o, type):
        for fd in fields(o):
            if fd.name in ("line", "col", "off", "len"):
                continue
            r = _find_node(getattr(o, fd.name), cls)
            if r is not None:
                return r
    elif isinstance(o, (list, tuple)):
        for y in o:
            r = _find_node(y, cls)
            if r is not None:
                return r
    return None


def _contains_node(o, cls) -> bool:
    """这棵 AST 里有没有 `cls` 的节点（不论在哪个位置）—— 反糖只能处理初值位置。"""
    if isinstance(o, cls):
        return True
    if isinstance(o, (list, tuple)):
        return any(_contains_node(x, cls) for x in o)
    if is_dataclass(o):
        return any(_contains_node(getattr(o, f.name), cls) for f in fields(o))
    return False


def _contains_ifexpr(o) -> bool:
    return _contains_node(o, IfExpr)


@dataclass
class While:
    cond: object
    body: list
    line: int
    #: 同 `For.tok_at/tok_end/l2`。
    tok_at: int = 0
    tok_end: int = 0
    l2: bool = False
    #: **L1**（`docs/210` §2.5）：本循环之后要还掉的名字（"最后一次用处"落在体内）。
    l1: list = field(default_factory=list)
    #: **`continue` 的更新步**（`docs/296` §2.5）：Tur 2 的 for-in 反糖成 while 之后，
    #: 下标自增放在这里 —— `continue` 先跑它再回到条件，用户 while 里这里是空的。
    step: list = field(default_factory=list)
    #: **`domain:for` 已证的位置**（`docs/315`）：`(变量名, 空间名)`。循环头已经守卫过
    #: 这个位置，体内对同空间值的 `x[变量]` **不再**挂自动守卫 —— 有状态的域否则会被
    #: 扣两次（循环头一次、每个访问一次）。
    proven: tuple = ()


@dataclass
class Fallback:
    """Tur 2 的 `x orelse d` / `x catch d`（`docs/296` §2.4）—— **只在 `let`/赋值右侧**。

    `orelse` 认 `Option` 形状（`Some(T)` / `None`），`catch` 认 `Result` 形状
    （`Ok(T)` / `Err(E)`）；成功那一支取载荷，另一支取 `d`。两支都要求枚举来自预置
    （`__prelude` 一注入，两个实现在同一份枚举名上工作）。
    """

    value: object
    #: `catch_return` 没有兜底表达式（`default is None`）—— 失败支直接 `return`。
    default: object | None
    kind: str          # "orelse" | "catch" | "catch_block" | "catch_return"
    line: int
    #: `catch |e| { … }`（`docs/343`）的错误载荷绑定名。
    bind: str = ""


@dataclass
class Defer:
    """Tur 2 的 `defer f(a, b);`（`docs/296` §2.3）：属于**所在块**，块退出时 LIFO 执行。

    v1 只收**函数调用**。参数在**声明处**求值（捕获），调用在块出口重放 —— 所以
    `defer free(p);` 之后 `p` 被重新赋值，退出时释放的仍是当时那一块。
    """

    call: object
    line: int


@dataclass
class Raw:
    """**已经求值好**的值（`defer` 重放时用）：表达式位置只回 `(类型, 文本)`，不发指令。"""

    ty: str
    val: str


@dataclass
class Break:
    line: int


@dataclass
class Continue:
    line: int


#: `lgc` 的时长单位 → 纳秒（2026.3）。只收整数字面量 + 单位，**编译期**折算成 u64。
LGC_UNITS = {"ns": 1, "us": 1_000, "ms": 1_000_000, "s": 1_000_000_000,
             "m": 60_000_000_000}


@dataclass
class Lgc:
    """Tur 2026.3 的 GC 时间控制（`docs/309`）。

    * `lgc end;` / `lgc start;` —— 暂停 / 恢复收集器（运行期状态，不做词法恢复）；
    * `lgc start { … }` —— 词法窗口：块内开启收集，出块恢复之前的状态；
    * `lgc start(<预算>) { … }` —— 同上，并给一个**协作式**时间预算（纳秒）。

    窗口在 **AST 里是摊平的**：`begin` + 体语句 + `close`（与 `lspe pass` 同一个做法）。
    于是二十来个手工 AST 走查器不必各加一条"进入 body"的分支；`return` 提前离开时
    由发射器的窗口栈恢复（见 `_Ir.lgc_restore_all`）。代价与 `lspe pass` 相同：
    块里声明的 `let` 在块之后仍然可见（不是新的变量作用域）。
    """

    action: str                    # "pause" | "resume" | "begin" | "close"
    budget: object | None          # 仅 begin：纳秒表达式（None = 不限时）
    line: int


@dataclass
class Return:
    #: `None` = Tur 2 的裸 `return;`（`docs/296` §2.6）：只许出现在**没有返回类型**的
    #: 函数里，发射成 `ret void`。
    expr: object | None
    line: int
    #: **L1**（`docs/210` §2.5）：本 `return` **求值之后、`ret` 之前**要还掉的名字。
    l1: list = field(default_factory=list)


@dataclass
class ExprStmt:
    expr: object
    line: int


@dataclass
class Func:
    name: str
    params: list
    ret: str
    body: list
    line: int
    pub: bool = False            # M12: 跨模块可见
    tparams: list = field(default_factory=list)  # M6: 泛型参数
    interrupt: bool = False      # M33: x86 中断处理函数
    from_generic: str = ""       # M45: 由哪个泛型声明单态化而来
    generic_args: list = field(default_factory=list)  # M45: 单态化实参
    extern: bool = False         # docs/173: 外部函数声明 (只有签名, 由链接进来的目标文件提供)
    #: 切片返回类型上的区域标记（`-> &a [u32]`，`docs/299` §3.3）：类型串是 `[u32]`，
    #: 标记单独记。空 = 没有标记（省略规则照旧）。
    ret_region: str = ""
    #: **L0 静态提升**（`docs/210` §2 / `gc_auto_alpha`）：`{局部名: 提升到栈的字节数}`。
    #: 由**解析器**在 `parse()` 末尾填（见 `_l0_promotable`：规则定义在 token 流上，
    #: 而解析器是唯一同时握着 token 流与函数体跨度的地方）。其它档一律为空 dict。
    l0: dict = field(default_factory=dict)
    #: 函数体的 **token 跨度**（半开，`[tok_at, tok_end)`）—— L0 分析要它。
    #: 单态化克隆走 `deepcopy`，两个数跟着走 —— **这是对的**：规则看的是表面 token，
    #: 于是泛型参数写成 `T` 的函数在单态化成 `ptr` 之后**仍然不提升**（自举侧同判）。
    tok_at: int = 0
    tok_end: int = 0
    #: **L0.5**（`docs/210` §2.10）：函数级**栈区**，静态段。`l05_static = {名字: (偏移, 字节)}`；
    #: `l05_cap` 是整块的字节数。其它档一律为空。
    l05_static: dict = field(default_factory=dict)
    l05_cap: int = 0
    #: **L1**（`docs/210` §2.5）：**函数末尾**要还掉的名字 —— "最后一次用处"不落在任何
    #: 循环体内的那些（落点选函数末尾的理由见 `_l1_place`）。
    l1: list = field(default_factory=list)
    #: **跨函数 deref-only 参数分析的小结**（`docs/210` §7 的那次放宽）。形如
    #: `None`（首参不是 `ptr`，不参与）或 `(escapes, callees)`：
    #: `escapes` = 首参**有没有**逃逸的用法；`callees` = 首参**只**当"整个第一个实参"
    #: 流进去的那些被调名字的集合。由**解析器**在 token 流上填（见 `_deref_summary`：
    #: 规则定义在 token 流上，与 L0/L1/L2 同一条纪律）。全局不动点见 `_gc_alpha_pass`。
    #: 存**小结**而不是 token 流：它小、随 `deepcopy` 走，且不必把整条词法流留在模块上。
    deref: object = None
    #: **效应行**（`docs/341` §5.2）：`effects Log, Net` 的 `["Log", "Net"]`。
    #: `None` = 没写（A0/A1 的检查器把它当"推断"）；A2 只收集，发射器不看它。
    effects: object = None


def _rename_self(stmts: list) -> None:
    """impl 方法里 self -> __self (Rust 参数名不能是 self)。"""
    def rx(e) -> None:
        if isinstance(e, Ident) and e.name == "self":
            e.name = "__self"
        elif isinstance(e, Bin):
            rx(e.left)
            rx(e.right)
        elif isinstance(e, Un):
            rx(e.expr)
        elif isinstance(e, Call):
            for a in e.args:
                rx(a)
        elif isinstance(e, MethodCall):
            rx(e.obj)
            for a in e.args:
                rx(a)
        elif isinstance(e, Index):
            rx(e.obj)
            rx(e.idx)
        elif isinstance(e, FieldAccess):
            rx(e.obj)
        elif isinstance(e, ArrayLit):
            for it in e.items:
                rx(it)
        elif isinstance(e, StructLit):
            for _, fe in e.inits:
                rx(fe)
        elif isinstance(e, EnumCtor):
            rx(e.arg)
        elif isinstance(e, Fallback):
            rx(e.value)
            rx(e.default)
        elif isinstance(e, Cast):
            rx(e.expr)

    for s in stmts:
        if isinstance(s, Let):
            rx(s.expr)
        elif isinstance(s, Assign):
            rx(s.expr)
            rx(s.target)
        elif isinstance(s, If):
            rx(s.cond)
            _rename_self(s.then)
            _rename_self(s.otherwise)
        elif isinstance(s, Block):
            _rename_self(s.body)
        elif isinstance(s, While):
            rx(s.cond)
            _rename_self(s.body)
        elif isinstance(s, For):
            rx(s.lo)
            rx(s.hi)
            _rename_self(s.body)
        elif isinstance(s, Match):
            rx(s.subject)
            for _, b in s.arms:
                _rename_self(b)
        elif isinstance(s, Return):
            if s.expr is not None:
                rx(s.expr)
        elif isinstance(s, ExprStmt):
            rx(s.expr)


def _resolve_guards(mods, caps_map: dict) -> None:
    """P4: guard 语句按能力表填充 id/lo/hi (供后端发射, 避免再传上下文)。

    `docs/320` S1：`generation` / `retire` 也在这趟里拿顶层能力的 id/界；
    块级域的那一份由 `_resolve_domains` 覆盖（它后跑，且能看见块作用域）。
    """
    def ex(e) -> None:
        if isinstance(e, GenOf):
            info = caps_map.get(e.cap)
            if info:
                e.cap_id, e.lo, e.hi, e.kind_id, _param, e.flags = info
            ex(e.expr)
            return
        if isinstance(e, Bin):
            ex(e.left)
            ex(e.right)
        elif isinstance(e, Un):
            ex(e.expr)
        elif isinstance(e, Cast):
            ex(e.expr)
        elif isinstance(e, Try):
            ex(e.expr)
        elif isinstance(e, Call):
            for a in e.args:
                ex(a)
        elif isinstance(e, MethodCall):
            ex(e.obj)
            for a in e.args:
                ex(a)
        elif isinstance(e, FieldAccess):
            ex(e.obj)
        elif isinstance(e, Index):
            ex(e.obj)
            ex(e.idx)
        elif isinstance(e, ArrayLit):
            for it in e.items:
                ex(it)
        elif isinstance(e, StructLit):
            for _, fe in e.inits:
                ex(fe)
        elif isinstance(e, Fallback):
            ex(e.value)
            ex(e.default)

    def walk(stmts) -> None:
        for s in stmts:
            if isinstance(s, Guard):
                info = caps_map.get(s.cap)
                if info:
                    s.cap_id, s.lo, s.hi, s.kind_id, s.param, s.flags = info
                ex(s.expr)
                ex(s.aux)
            elif isinstance(s, Quality):
                s.cap_id = caps_map.get(s.cap, (0,))[0]
                ex(s.expr)
            elif isinstance(s, Discharge):
                s.cap_id = caps_map.get(s.cap, (0,))[0]
                ex(s.expr)
            elif isinstance(s, Retire):  # docs/320 S1
                info = caps_map.get(s.cap)
                if info:
                    s.cap_id, s.lo, s.hi, s.kind_id, _param, s.flags = info
                ex(s.expr)
            elif isinstance(s, Let):
                ex(s.expr)
            elif isinstance(s, Assign):
                ex(s.target)
                ex(s.expr)
            elif isinstance(s, If):
                ex(s.cond)
                walk(s.then)
                walk(s.otherwise)
            elif isinstance(s, Block):
                walk(s.body)
            elif isinstance(s, While):
                ex(s.cond)
                walk(s.body)
            elif isinstance(s, For):
                ex(s.lo)
                ex(s.hi)
                walk(s.body)
            elif isinstance(s, DomainBlock):
                walk(s.body)   # 块里的顶层能力名照常解析；块域名由 _resolve_domains 接管
            elif isinstance(s, Block):
                walk(s.body)
            elif isinstance(s, Match):
                ex(s.subject)
                for _, b in s.arms:
                    walk(b)
            elif isinstance(s, (Return, ExprStmt)):
                ex(s.expr)

    for m in mods:
        for f in m.funcs:
            walk(f.body)


def _resolve_domains(mod, cap_base: int | None = None) -> None:
    """`docs/313`：块级域的作用域、自动守卫链、审计槽号。

    - 审计槽号：顶层能力先占 `0..len(caps)-1`，块按出现顺序接在后面；
    - `guard NAME` 先查块作用域，命中就是块域守卫（块外不可见）；
    - 值带空间标签（`let a: [u32; 64] in disk` / 形参）时，对它的下标访问
      挂上**同空间**的域链（外→内），发射器据此在取址前插判决。
    """
    base = len(mod.caps) if cap_base is None else cap_base
    nxt = [base]
    #: 联动组（`docs/315` §5）：第一遍 walk 时还是空的，`couple` 收完之后第二遍再填。
    comp_of: dict = {}
    members: dict = {}
    #: `domain:for` 在体内**已经证过**的位置（`While.proven`）。栈式保存/恢复：
    #: 进入这种循环的体时设上，离开时还原 —— 嵌套循环各自的那一份互不覆盖。
    cur_prov: list = [()]

    def ex(e, stack, vs) -> None:
        if isinstance(e, Index):
            ex(e.obj, stack, vs)
            ex(e.idx, stack, vs)
            if isinstance(e.obj, Ident):
                sp = vs.get(e.obj.name, "")
                provs = cur_prov[0]
                chain = [d for d in stack if d.space == sp]
                # **只有点到最内层那个域**才算"已证"：`domain:for i in 外层` 走在外层
                # 的形状上，体内的访问仍归最内层域判（它可能更窄）。并行的几个域各算一条。
                proven = bool(chain) and isinstance(e.idx, Ident) and any(
                    sp == p[1] and chain[-1].name == p[2] and e.idx.name == p[0]
                    for p in provs)
                if sp and not proven:
                    e.doms = [
                        (d.audit_id, d.lo, d.hi, CAP_KIND_ID[d.kind], d.param,
                         (1 if d.lo_inf else 0) | (2 if d.hi_inf else 0), True)
                        for d in chain
                    ]
                    # 联动组的伙伴插在**叶子之前**：发射器把最后一条当叶子（记账），
                    # 其余 silent —— 伙伴因此只判成员、不转移（`docs/315` §5）。
                    cf_, mf_ = comp_by_fn.get(cur_fn[0], ({}, {}))
                    if chain and cf_:
                        key = ("b", chain[-1].audit_id)
                        seen = {t[0] for t in e.doms}
                        live = {d.audit_id for d in stack}
                        extra = [mf_[k][1:] for k in cf_.get(key, ())
                                 if k != key and k not in
                                 {("b", x.audit_id) for x in chain}
                                 and mf_.get(k) is not None
                                 and (k[0] != "b" or k[1] in live)
                                 and mf_[k][1] not in seen]
                        if extra:
                            e.doms = e.doms[:-1] + extra + e.doms[-1:]
            return
        if isinstance(e, GenOf):  # docs/320 S1
            ex(e.expr, stack, vs)
            d = find(stack, e.cap)
            if d is not None:
                e.is_block = True
                e.cap_id = d.audit_id
                e.kind_id = CAP_KIND_ID[d.kind]
                e.lo, e.hi = d.lo, d.hi
                e.flags = (1 if d.lo_inf else 0) | (2 if d.hi_inf else 0)
            return
        if isinstance(e, (IntLit, BoolLit, StrLit, Ident, EnumPath, EnumCtor)):
            if isinstance(e, EnumCtor):
                ex(e.arg, stack, vs)
            return
        if isinstance(e, Bin):
            ex(e.left, stack, vs)
            ex(e.right, stack, vs)
        elif isinstance(e, Un):
            ex(e.expr, stack, vs)
        elif isinstance(e, Cast):
            ex(e.expr, stack, vs)
        elif isinstance(e, Try):
            ex(e.expr, stack, vs)
        elif isinstance(e, Call):
            for a in e.args:
                ex(a, stack, vs)
        elif isinstance(e, MethodCall):
            ex(e.obj, stack, vs)
            for a in e.args:
                ex(a, stack, vs)
        elif isinstance(e, FieldAccess):
            ex(e.obj, stack, vs)
        elif isinstance(e, ArrayLit):
            for it in e.items:
                ex(it, stack, vs)
        elif isinstance(e, StructLit):
            for _, fe in e.inits:
                ex(fe, stack, vs)
        elif isinstance(e, Fallback):
            ex(e.value, stack, vs)
            ex(e.default, stack, vs)

    def find(stack, name):
        for d in reversed(stack):
            if d.name and d.name == name:
                return d
        return None

    def walk(stmts, stack, vs) -> None:
        for s in stmts:
            if isinstance(s, DomainBlock):
                s.audit_id = nxt[0]
                nxt[0] += 1
                stack.append(s)
                walk(s.body, stack, dict(vs))
                stack.pop()
            elif isinstance(s, Block):
                walk(s.body, stack, dict(vs))
            elif isinstance(s, Let):
                ex(s.expr, stack, vs)
                if s.space:
                    vs[s.name] = s.space
            elif isinstance(s, Assign):
                ex(s.target, stack, vs)
                ex(s.expr, stack, vs)
            elif isinstance(s, ExprStmt):
                ex(s.expr, stack, vs)
            elif isinstance(s, Return):
                ex(s.expr, stack, vs)
            elif isinstance(s, Guard):
                ex(s.expr, stack, vs)
                ex(s.aux, stack, vs)
                al = aliases.get(cur_fn[0], {}).get(s.cap)
                if al:
                    s.cap = al        # 体的判决落在根成员上（其余由联动判）
                d = find(stack, s.cap)
                if d is not None:
                    s.is_block = True
                    s.cap_id = d.audit_id
                    s.lo, s.hi = d.lo, d.hi
                    s.kind_id = CAP_KIND_ID[d.kind]
                    s.param = d.param
                    s.flags = (1 if d.lo_inf else 0) | (2 if d.hi_inf else 0)
                    # 竖向链（`docs/315` §4.1）：同空间、从根到被点名的那个域。
                    # 祖先只判成员（silent），只有叶子上账 / 转移。
                    idx = next(i for i, x in enumerate(stack) if x is d)
                    s.chain = [
                        (x.audit_id, x.lo, x.hi, CAP_KIND_ID[x.kind], x.param,
                         (1 if x.lo_inf else 0) | (2 if x.hi_inf else 0),
                         1 if x is d else 0)
                        for x in stack[:idx + 1] if x.space == d.space
                    ]
            elif isinstance(s, Quality):
                ex(s.expr, stack, vs)
                al = aliases.get(cur_fn[0], {}).get(s.cap)
                if al:
                    s.cap = al
                d = find(stack, s.cap)
                if d is not None:
                    s.cap_id = d.audit_id
                    s.is_block = True
                    s.dom_kind_id = CAP_KIND_ID[d.kind]
            elif isinstance(s, Discharge):
                ex(s.expr, stack, vs)
                d = find(stack, s.cap)
                if d is not None:
                    s.cap_id = d.audit_id
                    s.is_block = True
                    s.dom_kind_id = CAP_KIND_ID[d.kind]
            elif isinstance(s, Retire):  # docs/320 S1
                ex(s.expr, stack, vs)
                d = find(stack, s.cap)
                if d is not None:
                    s.cap_id = d.audit_id
                    s.is_block = True
                    s.kind_id = CAP_KIND_ID[d.kind]
                    s.lo, s.hi = d.lo, d.hi
                    s.flags = (1 if d.lo_inf else 0) | (2 if d.hi_inf else 0)
            elif isinstance(s, If):
                ex(s.cond, stack, vs)
                walk(s.then, stack, dict(vs))
                walk(s.otherwise, stack, dict(vs))
            elif isinstance(s, Block):
                walk(s.body, stack, dict(vs))
            elif isinstance(s, While):
                ex(s.cond, stack, vs)
                old = cur_prov[0]
                cur_prov[0] = getattr(s, "proven", ())
                try:
                    walk(s.body, stack, dict(vs))
                finally:
                    cur_prov[0] = old
            elif isinstance(s, For):
                ex(s.lo, stack, vs)
                ex(s.hi, stack, vs)
                b = dict(vs)
                walk(s.body, stack, b)
            elif isinstance(s, Match):
                ex(s.subject, stack, vs)
                for _, arm in s.arms:
                    walk(arm, stack, dict(vs))
            elif isinstance(s, Defer):
                ex(s.call, stack, vs)
            elif isinstance(s, (Tick, Break, Continue)):
                pass

    # 立体图的体（`docs/315` §5.2）：`solid 名 : A, B;` 是 couple + 别名（名 -> A）。
    # 别名按函数作用域，先扫一遍 —— 判决点的名字要在 walk 里就能换成根成员。
    def alias_scan(stmts, out) -> None:
        for s in stmts:
            if isinstance(s, Solid) and len(s.names) > 1:
                out[s.names[0]] = s.names[1]
            elif isinstance(s, DomainBlock):
                alias_scan(s.body, out)
            elif isinstance(s, Block):
                alias_scan(s.body, out)
            elif isinstance(s, If):
                alias_scan(s.then, out)
                alias_scan(s.otherwise, out)
            elif isinstance(s, (While, For)):
                alias_scan(s.body, out)
            elif isinstance(s, Match):
                for _p, arm in s.arms:
                    alias_scan(arm, out)

    aliases: dict = {}
    for f in mod.funcs:
        d: dict = {}
        alias_scan(f.body, d)
        aliases[f.name] = d
    cur_fn: list = [""]
    #: 函数名 -> (comp_of, members)；第一遍 walk 时还是空的（空 = 没有伙伴）。
    comp_by_fn: dict = {}

    def run_walk() -> None:
        nxt[0] = base
        for f in mod.funcs:
            cur_fn[0] = f.name
            vs = {p.name: p.space for p in f.params if p.space}
            walk(f.body, [], vs)

    run_walk()
    mod.domain_slots = nxt[0]

    # ---- 域图（`docs/315` §5）：联动 `⇄` 与互斥 `⊥`
    #
    # **每个函数一份**联动图：跨函数共享会把另一帧里的块域算进伙伴 —— 那个状态在
    # 这里根本没有活的那一份，判决点会引用一个悬空的槽（2026-11-08 抓到）。
    # 一个分量 = 一个原子续期单位（`docs/308` §2.5）；互斥是编译期承诺。
    def build_components(f) -> None:
        parent: dict = {}

        def uf_find(k):
            parent.setdefault(k, k)
            while parent[k] != k:
                parent[k] = parent[parent[k]]
                k = parent[k]
            return k

        def uf_union(a, b):
            ra, rb = uf_find(a), uf_find(b)
            if ra != rb:
                parent[rb] = ra

        def desc_of(name, stack):
            d = find(stack, name)
            if d is not None:
                return (("b", d.audit_id), d.audit_id, d.lo, d.hi,
                        CAP_KIND_ID[d.kind], d.param,
                        (1 if d.lo_inf else 0) | (2 if d.hi_inf else 0), True)
            for i, c in enumerate(mod.caps):
                if c.name == name:
                    return (("c", i), i, c.lo, c.hi, CAP_KIND_ID[c.kind], c.param,
                            (1 if c.lo_inf else 0) | (2 if c.hi_inf else 0), False)
            return None

        descs: dict = {}

        def scan(stmts, stack) -> None:
            for s in stmts:
                if isinstance(s, DomainBlock):
                    stack.append(s)
                    scan(s.body, stack)
                    stack.pop()
                elif isinstance(s, Block):
                    scan(s.body, stack)
                elif isinstance(s, If):
                    scan(s.then, stack)
                    scan(s.otherwise, stack)
                elif isinstance(s, (While, For)):
                    scan(s.body, stack)
                elif isinstance(s, Match):
                    for _p, arm in s.arms:
                        scan(arm, stack)
                elif isinstance(s, (Couple, Solid)):
                    names = s.names[1:] if isinstance(s, Solid) else s.names
                    ds = []
                    for n in names:
                        d = desc_of(n, stack)
                        if d is None:
                            raise LomError(s.line, 1,
                                           f"`couple` 引用了不在作用域里的域 {n}")
                        ds.append(d)
                        descs[d[0]] = d
                    # 联动是**同一位置**上的同生共死：形状至少得有一个共同位置。
                    for i in range(len(ds)):
                        for j in range(i + 1, len(ds)):
                            x, y = ds[i], ds[j]
                            if (not (x[6] & 3 or y[6] & 3)
                                    and (x[3] < y[2] or y[3] < x[2])):
                                raise LomError(
                                    s.line, 1,
                                    f"`couple` 的两个域没有共同位置（{names[i]} 与 "
                                    f"{names[j]}）—— 联动是同一位置上一起续期")
                    for d in ds[1:]:
                        uf_union(ds[0][0], d[0])
                elif isinstance(s, Sibling):
                    # 显式兄弟边（`docs/315` §4.2）：同一个父下的几个域。
                    # 名字指向**本语句所在那一层的**直接子块（与声明顺序无关），或者
                    # 顶层能力（它们的父都是根）。两者不能混 —— 混了就不同层。
                    kids = {d.name for d in stmts
                            if isinstance(d, DomainBlock) and d.name}
                    caps = {c.name for c in mod.caps}
                    as_kid = [n in kids for n in s.names]
                    as_cap = [n in caps and n not in kids for n in s.names]
                    if not (all(as_kid) or all(as_cap)):
                        missing = [n for n, k, c in zip(s.names, as_kid, as_cap)
                                   if not (k or c)]
                        # 名字**在**作用域里、只是不在这一层（祖先 / 别处的兄弟）——
                        # 那是"不同层"，不是"没声明"。
                        if missing and find(stack, missing[0]) is None:
                            raise LomError(s.line, 1,
                                           f"`sibling` 引用了不在作用域里的域 {missing[0]}")
                        raise LomError(
                            s.line, 1,
                            "`sibling` 的域不在同一个父下 —— 兄弟边只连同层的域"
                            "（同一个 `domain` 块里的直接子域，或顶层能力）")
                elif isinstance(s, Mutex):
                    ds = []
                    for n in s.names:
                        d = desc_of(n, stack)
                        if d is None:
                            raise LomError(s.line, 1,
                                           f"`mutex` 引用了不在作用域里的域 {n}")
                        ds.append(d)
                    for i in range(len(ds)):
                        for j in range(i + 1, len(ds)):
                            a, b = ds[i], ds[j]
                            if a[5] == 1 or b[5] == 1 or a[6] & 3 or b[6] & 3:
                                raise LomError(
                                    s.line, 1,
                                    "`mutex` 需要可证不相交的有限形状 —— "
                                    "无界 / danger 的那一侧证不了")
                            if not (a[3] < b[2] or b[3] < a[2]):
                                raise LomError(
                                    s.line, 1,
                                    f"`mutex` 的两个域重叠了（{s.names[i]} 与 {s.names[j]}）"
                                    " —— 互斥是两个永不相交的形状")

        scan(f.body, [])
        comps: dict = {}
        for k in sorted(parent):
            comps.setdefault(uf_find(k), []).append(k)
        comp_of, members = {}, {}
        for _root, ks in comps.items():
            ks = sorted(ks)
            for k in ks:
                comp_of[k] = tuple(ks)
                members[k] = descs.get(k)
        comp_by_fn[f.name] = (comp_of, members)

    for f in mod.funcs:
        build_components(f)

    # 组件已知 —— 再走一遍，让自动守卫在下标上也挂上伙伴（`docs/315` §5）。
    run_walk()
    mod.domain_slots = nxt[0]

    def attach(stmts, stack, comp_of, members, al) -> None:
        for s in stmts:
            if isinstance(s, DomainBlock):
                stack.append(s)
                attach(s.body, stack, comp_of, members, al)
                stack.pop()
                continue
            if isinstance(s, Block):
                attach(s.body, stack, comp_of, members, al)
                continue
            if isinstance(s, If):
                attach(s.then, stack, comp_of, members, al)
                attach(s.otherwise, stack, comp_of, members, al)
                continue
            if isinstance(s, (While, For)):
                attach(s.body, stack, comp_of, members, al)
                continue
            if isinstance(s, Match):
                for _p, arm in s.arms:
                    attach(arm, stack, comp_of, members, al)
                continue
            if isinstance(s, Revoke):  # docs/306 §6.1 C2：撤销的目标与级联面
                s.targets = revoke_targets(s, stack, comp_of, al)
            if isinstance(s, Guard):
                key = ("b", s.cap_id) if s.is_block else ("c", s.cap_id)
                if key in comp_of:
                    seen = {c[0] for c in s.chain}
                    live = {d.audit_id for d in stack}
                    s.partners = [members[k][1:] for k in comp_of[key]
                                  if k != key and k not in seen
                                  and (k[0] != "b" or k[1] in live)
                                  and members.get(k) is not None]
            elif isinstance(s, Quality):
                key = ("b", s.cap_id) if s.is_block else ("c", s.cap_id)
                if key in comp_of:
                    # 质量只写给自适应成员：普通域没有"宽度"可缩（`docs/306` §5.2）。
                    live = {d.audit_id for d in stack}
                    s.partners = [members[k][1:] for k in comp_of[key]
                                  if k != key and (k[0] != "b" or k[1] in live)
                                  and members.get(k) is not None
                                  and members[k][4] == 10]

    def block_of(stack, name):
        for d in reversed(stack):
            if d.name and d.name == name:
                return d
        return None

    def cap_of(name):
        for i, c in enumerate(mod.caps):
            if c.name == name:
                return i, c
        return -1, None

    def need_revocable(name, line) -> None:
        raise LomError(line, 1,
                       f"`revoke` 只能撤 `revocable` 的域（{name} 没声明）")

    def revoke_targets(s, stack, comp_of, al) -> list:
        """`revoke NAME;` 的目标（`docs/306` §6.1 C2）。

        体名 → **全组成员**：块的按作用域由外到内、能力的按声明序 —— 这个顺序
        与自举侧的枚举一致（`dom_partners` 同序），孪生判据才逐字节对得上。
        """
        root = al.get(s.name)
        if root:
            rb = block_of(stack, root)
            if rb is not None:
                key = ("b", rb.audit_id)
            else:
                ci, _c = cap_of(root)
                if ci < 0:
                    raise LomError(s.line, 1,
                                   f"`revoke {s.name}` 的根成员 {root} 不在作用域里")
                key = ("c", ci)
            comp = set(comp_of.get(key, (key,)))
            out = []
            for d in stack:
                if d.name and ("b", d.audit_id) in comp:
                    if not d.revocable:
                        need_revocable(d.name, s.line)
                    out.append((True, d.audit_id))
            for i, c in enumerate(mod.caps):
                if ("c", i) in comp:
                    if not c.revocable:
                        need_revocable(c.name, s.line)
                    out.append((False, i))
            if not out:
                raise LomError(s.line, 1, f"`revoke {s.name}` 找不到任何成员")
            return out
        d = block_of(stack, s.name)
        if d is not None:
            if not d.revocable:
                need_revocable(d.name, s.line)
            return [(True, d.audit_id)]
        ci, c = cap_of(s.name)
        if c is None:
            raise LomError(s.line, 1, f"`revoke` 引用了未声明的域 {s.name}")
        if not c.revocable:
            need_revocable(c.name, s.line)
        return [(False, ci)]

    for f in mod.funcs:
        cf, mf = comp_by_fn.get(f.name, ({}, {}))
        attach(f.body, [], cf, mf, aliases.get(f.name, {}))


def _method_fn(ot: str | None, name: str, funcs: dict):
    """按接收者类型找方法；`&T` / `&mut T` 自动解一层（与字段访问同一条规则）。"""
    if not ot:
        return None
    fn = funcs.get(f"{ot}_{name}")
    if fn is not None:
        return fn
    base = _deref_type(ot)
    if base and base != ot:
        return funcs.get(f"{base}_{name}")
    return None


def _resolve_methods(mods, funcs_map: dict, structs: dict, enums: dict) -> None:
    """给 MethodCall 打上具体函数名 (静态派发): obj.m(...) -> Type_m(obj, ...)。"""
    def rx(e, scope) -> None:
        if isinstance(e, MethodCall):
            rx(e.obj, scope)
            for a in e.args:
                rx(a, scope)
            ot = expr_type(e.obj, scope, funcs_map, structs)
            fn = _method_fn(ot, e.name, funcs_map)
            if fn is not None:
                e.mangled = fn.name
            base = _deref_type(ot) if ot else None
            st = structs.get(base) if base else None
            slot = (getattr(st, "class_virtual", {}) or {}).get(e.name) if st else None
            if slot is not None:
                e.virtual_slot = slot
                e.virtual_class = base
                e.mangled = f"{base}_{e.name}" if f"{base}_{e.name}" in funcs_map else e.mangled
            return
        if isinstance(e, Bin):
            rx(e.left, scope)
            rx(e.right, scope)
        elif isinstance(e, Un):
            rx(e.expr, scope)
        elif isinstance(e, Cast):
            rx(e.expr, scope)
        elif isinstance(e, Call):
            for a in e.args:
                rx(a, scope)
        elif isinstance(e, Index):
            rx(e.obj, scope)
            rx(e.idx, scope)
        elif isinstance(e, FieldAccess):
            rx(e.obj, scope)
        elif isinstance(e, ArrayLit):
            for it in e.items:
                rx(it, scope)
        elif isinstance(e, StructLit):
            for _, fe in e.inits:
                rx(fe, scope)
        elif isinstance(e, EnumCtor):
            rx(e.arg, scope)

    def walk(stmts, scope) -> None:
        for s in stmts:
            if isinstance(s, Let):
                if s.expr is not None:
                    rx(s.expr, scope)
                scope[s.name] = s.type
            elif isinstance(s, Assign):
                rx(s.expr, scope)
                rx(s.target, scope)
            elif isinstance(s, If):
                rx(s.cond, scope)
                walk(s.then, dict(scope))
                walk(s.otherwise, dict(scope))
            elif isinstance(s, Block):
                walk(s.body, dict(scope))
            elif isinstance(s, While):
                rx(s.cond, scope)
                walk(s.body, dict(scope))
            elif isinstance(s, For):
                rx(s.lo, scope)
                rx(s.hi, scope)
                walk(s.body, dict(scope))
            elif isinstance(s, Match):
                rx(s.subject, scope)
                for _, b in s.arms:
                    walk(b, dict(scope))
            elif isinstance(s, Return):
                if s.expr is not None:
                    rx(s.expr, scope)
            elif isinstance(s, ExprStmt):
                rx(s.expr, scope)
            elif isinstance(s, (Guard, Quality, Discharge, Revoke)):
                if s.expr is not None:
                    rx(s.expr, scope)
                if isinstance(s, Guard) and s.aux is not None:
                    rx(s.aux, scope)

    for m in mods:
        for f in m.funcs:
            walk(f.body, {p.name: p.type for p in f.params})


@dataclass
class Trait:
    name: str
    methods: list  # list[tuple[str, str]]  (方法名, 返回类型)
    line: int
    pub: bool = False


@dataclass
class Impl:
    trait: str
    type: str
    funcs: list  # list[Func], 第 0 个参数是 self
    line: int


@dataclass
class MethodCall:
    obj: object
    name: str
    args: list
    line: int
    mangled: str = ""  # 解析后的具体函数名 (静态派发)


@dataclass
class ExtBlock:
    """一个**外部代码块**（`docs/185` S1）：`let c { … }` / 声明过的 `c { … }`。

    `body` 是 `{` 与 `}` 之间的**原始字节**（词法器按 raw 模式收的，不经过转义表）。
    **Loment 不看它一眼** —— 它只是一个要被原样带到产物里去的东西；谁去编它是 S2 的事。
    """
    lang: str
    body: str
    line: int


@dataclass
class Module:
    name: str
    uses: list[str] = field(default_factory=list)      # use "*.lom"  (L0 布局; 只有路径形式)
    imports: list[str] = field(default_factory=list)   # use "*.lomt" (L1 模块; 路径形式)
    name_imports: list[str] = field(default_factory=list)   # use <名字>  (L1 模块; 名字形式)
    #: 每条 `use` 写在第几行（`(文本, 行)`，两种写法都记）。`#480`：装载期的每一条
    #: 报错原来都钉在 `1:1`，caret 落在 `module m` 上 —— 而 `use` 在几十行之外。
    use_lines: list[tuple[str, int]] = field(default_factory=list)
    caps: list[Capability] = field(default_factory=list)
    structs: list[Struct] = field(default_factory=list)
    #: **类声明**（`docs/345`；只在 `choose class_on` 时非空）。解析末尾就降成
    #: 结构体 + 普通函数（C1），这里只保留到 `_lower_classes` 为止。
    classes: list[ClassDecl] = field(default_factory=list)
    #: 降级后是否带着类方法：`prepare()` 要因此跑一遍方法名解析（C1）。
    has_class_methods: bool = False
    enums: list[EnumDecl] = field(default_factory=list)
    consts: list[ConstDecl] = field(default_factory=list)
    traits: list[Trait] = field(default_factory=list)
    impls: list[Impl] = field(default_factory=list)
    funcs: list[Func] = field(default_factory=list)
    #: 外部函数声明 (`extern fn`, docs/173)。**与 funcs 分开存** —— 它们没有函数体、不参与
    #: 单态化、发射时出 `declare` 而不是 `define`。混进 funcs 会让"发 define"那条路
    #: 发出一条没有函数体的 define (非法 IR), 所以要分开。
    externs: list[Func] = field(default_factory=list)
    excluded: list[str] = field(default_factory=list)
    #: **核心模式**的取值，按**维**记（`docs/175` §3.0 / §3.4）：`{"mode": "no_std"}`
    #: 或 `{"gc": "gc_auto"}`。某一维不写 = 那一维的默认档（`CORE_DEFAULTS`）——
    #: 所以"缺这一维"与"显式写了默认值"**语义上一样**，但**报错上不一样**：
    #: 同一维写两次要报（在 `check()` 里，语法层只收集）。
    #:
    #: **它是核心语法的硬写法**（用户 2026-09-17）：这几维都不走下面那套**可定义**的
    #: 开关机制，保有自己的规则（`docs/182` §1.3）。
    chooses: dict[str, str] = field(default_factory=dict)
    #: 每一维**写在第几行**（`(维, 取值, 行)`）。**留成列表而不是只留最后一个**：
    #: "这一维写了两次"要能报出第一次在哪一行、写的是什么。
    choose_lines: list[tuple[str, str, int]] = field(default_factory=list)
    #: **维度之后的第二位置**（`CORE_SLOTS` / `docs/262` §10.7）：`<维>_<槽>_<值>`，
    #: 例如 `lspe_aicheck_true`。它与该维的主取值**正交**，所以不占"每维一次"，
    #: 也不覆盖 `chooses`。今天只有 `aicheck` 一格。
    slots: dict[str, str] = field(default_factory=dict)
    #: 每一格写在第几行（`(槽, 取值, 行)`），理由同 `choose_lines`。
    slot_lines: list[tuple[str, str, int]] = field(default_factory=list)
    #: **开关表**（`docs/182` §1）: `set choose <名字> {…}` 定义, `choose <名字>` /
    #: `choose close <名字>` 取值。由 `_apply_switches` 在**词法流上**落定后挂上来 ——
    #: 开关是**编译期**的事, 它的行不进 AST（关着的那段体连 token 都不进 parser）。
    switches: "SwitchTable | None" = None
    #: **本模块自己**声明了哪些开关。与 `switches` 分开是必须的 —— 两个问题：
    #:   * `switches` = **整个程序**的表（含 `addin` 单元里的定义）。"未定义的开关"、
    #:     "同名两次"、超上限、进 Potato，用的都是**它**；
    #:   * `own_switches` = **本模块自己写了没写**。只有"库不许 `choose`"用它 ——
    #:     混用的话，每个被 `use` 进来的库都会"因为全局表里有定义"而被误判成库写了 choose。
    own_switches: "SwitchTable | None" = None
    #: **只给"直接读源码"的路径用**：LMS 七个细开关的显式取值（`docs/253` §11.4）。
    #: 走真前门时这些行在 `_apply_switches` 那一趟就被吞掉、记进 `switches`；而判据里
    #: 大量调用 `Parser(...).parse()` 直接读源码（不经装载器），那一趟根本不跑 ——
    #: 没有这个字段，`choose close lms_guard` 在那里就等于没写。
    lms_writes: dict[str, bool] = field(default_factory=dict)
    #: **外部代码块**（`docs/185` S1）。两个字段而不是一个:
    #:   * `ext_langs` = `command <语言>` / `foruse <语言>` **声明**过的语言名。
    #:     词法器就是靠它消歧的（不带 `let` 的写法只认声明过的名字），parser 只是
    #:     把它记下来 —— **S1 里它不驱动任何东西**，真去拉编译器是 S2；
    #:   * `ext_blocks` = 块本身（语言名 + 正文）。
    ext_langs: list[str] = field(default_factory=list)
    ext_blocks: list[ExtBlock] = field(default_factory=list)
    #: **这个单元注册的 `loment` 命令名**（`docs/223` 形态 B）。声明写成：
    #:
    #:     pub fn loment_command() -> str { return "mycmd"; }
    #:
    #: `None` = 没声明。"声明了但名字取不出来"是**另一种状态**，靠 `command_line` 分：
    #: `command_line > 0 && command is None` 就是形状不对（要报，不能当成"没声明"）。
    #:
    #: **它不是语法** —— 词法器扫标签读出来的（与 `loment.conf` 的 `source_ext` 同一种
    #: 读法），所以没有新关键字、没有新 AST 节点。
    command: "str | None" = None
    #: `command()` 那个函数写在第几行（报错要点到它）。
    command_line: int = 0
    #: 写了 `command()` 但名字取不出来时的**原因**（空串 = 取出来了 / 压根没写）。
    #: 它存在就说明"声明形状不对" —— 必须报，不能当成"没声明"。
    command_bad: str = ""
    #: 这个单元有没有 `command_main`（命令体入口）。它与 `_start` **互斥** ——
    #: 两个都是进程入口，同时写就是两个入口（`check()` 里报）。
    command_main: bool = False
    #: `addin <名字>` 的位置（`docs/182` §1.4）。**只有根单元能写** —— 与"库不许 `choose`"
    #: 是同一条纪律的两半。它不进 AST（`_apply_switches` 会抹掉），但**"写了没生效"必须报出来**：
    #: 预扫只走"根 + `addin` 目标"那一张图，所以**被 `use` 进来的库里的 `addin` 会静默失效**
    #: —— 那正是本仓反复要消灭的东西。
    addin_lines: list[tuple[str, int]] = field(default_factory=list)
    #: 这个模块是**根单元用 `addin` 拉进来的**（`docs/182` §1.4）。它与 `use` 进来的库
    #: 在 `check()` 里**待遇相反**：库不许 `choose`、也不许 `addin`；而 addin 单元
    #: **正是**为了写 `choose` 才存在的，它自己还常常以 `addin <自己>` 开头。
    #: 不加这个标记，`chooseset.lomt` 会被自己的规则判死。
    from_addin: bool = False
    #: **这个模块的源文件路径**（`load()` 填）。**只给调试信息用**（`docs/190`）——
    #: DWARF 的 `!DIFile` 要说清"这一行在哪个文件里"，而 `name` 是**模块名**，不是路径。
    #:
    #: 原先用 `{name}.lomt` + 仓库根拼出来的路径**指向一个不存在的文件**（实测：
    #: `loment/examples/user_hello.lomt` 的行表显示成 `D:/Dev/Loment-DEV\user_hello.lomt`）。
    #: 那让 `loment dbg`（M75）报的"源码级符号化"指不到源，也让断点无从对起 ——
    #: **调试器就是被这一条挡住的**。
    src: "Path | None" = None
    #: **直接依赖的单元身份**（`resolve_deps` 填，`_unit_id` 的取值）。“依赖体检那一趟”
    #: 要用它：每个单元**只拿自己的依赖**再接一遍，而不是整份闭包（#726）。
    #:
    #: **为什么这不是"更窄所以更危险"**：闭包里的**兄弟单元**会被当成它的依赖 —— 于是
    #: `f64bits`（没有一条 `use`）会收到"依赖 `mem` 要求 `runtime`"这种话，而它不是
    #: 根的依赖、只是**根的另一个依赖的依赖**。`check()` 里那句"传给整份闭包只会漏报、
    #: 不会误报"就是从这儿被证伪的。
    dep_ids: list = field(default_factory=list)
    #: 本模块的**词法流**（`load()` 填，已在开关/`comefor` 之后）。L0/L1/L2 的判据都
    #: 定义在 token 流上，而"跨函数 deref-only"那次放宽（`docs/210` §7）让分析**不能在
    #: `parse()` 里做**了 —— 安全表要 root + deps 一起算，那只有 `emit_*` 那一层够得着，
    #: 于是函数体跨度（`f.tok_at/tok_end`）得能重新对着 token 流核。**只在需要时读**。
    toks: list = field(default_factory=list)
    #: 运行期需求来自包清单（`pkg.lomp`）时，包名写在这里；
    #: 空串 = 需求来自本模块自己的 `choose runtime`（`docs/325`）。
    rt_from_pkg: str = ""
    #: 同包清单写的 `requires()`（逗号分隔的构造名）。判据拿它与 `package_features`
    #: 比 —— 清单漏写或多写都当场红（`docs/325`）。
    pkg_requires: str = ""
    #: **会把运行期拖进产物的构造**（`docs/217`）：`[(点名, 行), …]`，按出现序。
    #: 由**解析器**在 `parse()` 末尾填（与 `Func.deref` 同一个位置、同一个理由：规则定义
    #: 在 token 流上，而解析器是唯一握着它的地方）。`no_runtime` 那条强保证读它。
    rt_sites: list = field(default_factory=list)
    #: **效应声明**（`docs/341`，A2）。只在 `choose lspe_effects_true` 时非空。
    effects: list = field(default_factory=list)
    #: **解析到了但 A2 还不发射的效应构造**：`[(kind, 行, 列), …]`，`kind` 是
    #: `perform` / `handle` / `resume`。`check()` 把它们报成 E023（编译器限制），
    #: 而不是在发射器里炸出 Python 栈 —— A3 才落运行期。
    effect_runtime: list = field(default_factory=list)


# ---------------------------------------------------------------- 开关 (docs/182 §1)

#: 单个文件的 `choose`（含 `set choose`）条数上限。用户 2026-09-17 定**至少 500**。
#: 与 `use` 的 300 条上限同一种保护: 超限**报错**, **绝不静默丢** —— 静默丢在这里的
#: 后果比丢一个 use 更坏: 开关少了一个, 那段代码凭空消失, 而报错一句都没有。
MAX_CHOOSE = 500

#: `addin` 的**条数**上限（`docs/182` §1.4）。与 `MAX_USE` (300) 同一种保护：
#: **超限报错，绝不静默丢** —— 静默丢在这里的后果是"开关少了一条"，那段代码凭空消失，
#: 而一句报错都没有。
MAX_ADDIN = 300

#: 依赖/`addin` 的**嵌套深度**上限，与自举 `loment/selfhost/driver.lomt:29 MAXDEPTH` 同值。
#:
#: **参考实现以前没有这个上限，而自举有 —— 而且是静默截断**（`driver.lomt:784-786`
#: `if depth >= MAXDEPTH { return off; }`）。于是**同一份源码，依赖链深过 8 层时两个实现
#: 给出不同的单元**。这与 `MAX_USE` 那条（`driver.lomt:46-50` 自己记的"2026-09-16 发现"）
#: 是同一个形状 —— 那次修的是**条数**，**深度**没跟着修。这一轮补齐：**两边同值，
#: 超限一律报错**。实测仓库里最深是 7（`lompi/lpi_test.lomt`），离静默截断只差一个 `use`。
MAXDEPTH = 8


#: **核心模式的维**（`docs/175` §3.0 / §3.4）。它与可定义的开关**不是一类东西**
#: （`docs/182` §1.3）：核心模式是**核心语法的硬写法**、由编译器检查、进 Potato；
#: 开关是用户可定义的，几万个也行。
#:
#: 所有维共用一条规矩：**每一维整个程序恰好一个取值，而且只有根单元能定**。
#: 所以这里是一张**维 → 取值**的表，而不是一串散在各处的字面量 —— 加一维就只动这一处。
#: （改之前 `("std", "no_std")` 裸写了三遍，那种写法加第二维必漏。）
#:
#: 今天五维：
#:   * `mode`    —— `std` / `no_std`：跑在宿主上还是裸机上（`docs/143` §3.2）；
#:   * `gc`      —— `gc_manual` / `gc_auto` / `gc_auto_alpha`：回收由谁做（`docs/175` §3.4）；
#:   * `runtime` —— `runtime` / `no_runtime`：产物里**有没有运行期**（`docs/175` §3.6）；
#:   * `port`    —— `sealed` / `hosted`：产物**通不通着世界**（`docs/222` §4）；
#:   * `lvm`     —— `lvm` / `no_lvm`：**要哪种执行模型**（`docs/231`；v24 起由 `vm` 改名）；
#:   * `lms`     —— **档名**：七级安全梯子开哪几级（`docs/253` §11.3）。
#:
#: `runtime` 的取值**刻意只说"有没有"**，不说"里面装了什么"：装的东西会随年份长
#: （今天是收集器，明天可能是线程、宿主服务），把它钉进值名里，两年后加能力就得回头
#: 改这一维的定义。它今天装的就是 `gc_auto` 要的那个运行期。
CORE_DIMS: dict[str, tuple[str, ...]] = {
    "mode": ("std", "no_std"),
    # `gc_auto_alpha` = **混合档**（用户 2026-09-23 定，`docs/175` §3.4.1）：
    # 静态内存管理 + 动态回收，**不存在任何冻结全部业务的阶段**，且自适应。
    # 名字带 `alpha` 是**明说的**：这一档在动，用它的项目认这一点。
    # `no_gc`（`#538`，`docs/266`）：产物**不带收集器**。它不是第四个"更自动"的档，
    # 而是把「没有收集器」这件事变成**程序自己的声明** —— 与 `no_runtime` 同一条
    # 纪律（`docs/227`）：一个断言，而不是读者从数字里推出来的结论。
    "gc": ("gc_manual", "gc_auto", "gc_auto_alpha", "no_gc"),
    # 用户 2026-09-23：「运行期是海量工程必经之路，我们不得不利用 `choose` 开关
    # 启动/关闭 runtime」。**默认是关的** —— 默认档不许改变任何现有程序的行为。
    "runtime": ("runtime", "no_runtime"),
    # **对外端口**（`docs/222` §4，用户 2026-10-10 拍的价）。`docs/219` 把"链接结束后仍未
    # 定义的符号集合"翻成一份**世界端口表**；这一维声明的是**这份产物允不允许有端口**。
    # `sealed`（封闭）= 今天的形状，也是**默认** —— 默认档不许改变任何现有程序的行为；
    # `hosted`（对外）= 允许链真 libc / 真共享库，端口表就是它声明的世界面。
    # 取值**刻意不带生态名**：今天是 libc/zlib，明天是 JVM/CPython —— 与 `runtime` 同一条
    # 纪律，装的东西不进值名。
    "port": ("sealed", "hosted"),
    # **执行模型**（`docs/231`，用户 2026-10-11 定第五维）。与 `runtime` 同一条纪律：
    # 取值**只说"有没有"**，不说"是哪一档"—— 照 `docs/229` §1.5.5 那张梯子，档位会随年份长
    # （T0 解释 / T1 反馈向量 / T2 基线编译 / T3 优化+去优化），钉进值名里就等于把今天的内容
    # 钉成这一维的身份。**默认 `no_lvm`** —— 默认档不许改变任何现有程序的行为。
    #
    # 2026-10-11 起它被**渠道闸**关在发行版外面（写得出、却什么也拿不到，比写不出来更坏）；
    # **2026-10-17 放开**（用户裁决，`docs/231` 页首）：两个渠道都收它。
    # 它仍是**声明**，不是保证 —— 引擎凭什么说"可用"在 `docs/264` 那五条判据上。
    #
    # **2026-11-21 改名**（用户裁决）：`vm` / `no_vm` → `lvm` / `no_lvm`。
    # 旧拼写**不是别名** —— `choose vm` 从此是未定义的开关（E022），Potato v13–v23
    # 的对象仍按旧拼写回放（v24 起才是这一格）。
    # **2026-11-21 第三个取值**（用户裁决，`docs/373`）：`lvm_dismemory_true` ——
    # LVM 在**没有地址**的内存模型上跑（体 + 句柄 + 三维排他）。它仍然是一个 `lvm`
    # 取值（第五维），只是给引擎多一句"按 dismemory 跑"的声明；IR 末尾因此多一行
    # `; loment-memory: dismemory`（与 `; loment-gc: no_gc` 同一条路），原生链接器拒收。
    "lvm": ("lvm", "no_lvm", "lvm_dismemory_true"),
    # **内存安全**（`docs/253`，用户 2026-10-15 定第六维）。与 `gc` **正交** ——
    # `gc` 管"谁归还"（生命周期的**内向可达**），这一维管"谁能碰"（许可的**外向**）；
    # `docs/210` §6.2 那句"箭头反了"说的就是这两条是同一张图上的相反方向。
    #
    # **取值是档名，不是开/关**（`docs/253` §11.3，用户 2026-10-15 三裁）：
    # `lms_full`（默认，七级全开）/ `lms_forensic_admin`（1+2+3+4）/
    # `lms_daily_admin`（1+3+4）/ `lms_manage_only_admin`（2）。
    #
    # ⚠ **这一维的方向与别的维相反**：别的维写了 `choose` 是**多**一点东西，
    # 这一维写了是**少**一点 —— 因为默认已经是满的。`choose lms_daily_admin`
    # 读作"**从满档降到日常档**"，不是"打开日常档"。
    #
    # ⚠ **非满档一律带 `_admin`**：这是 `docs/262` §10.1 立的仓级规则
    # （"关闭关键安全系统的取值必须带 `_admin`"）第一次被**机械检查** ——
    # `LMS_TIERS` 那张表在导入期逐个核，`loment_lms_test` 也钉着。
    # 满档不是关闭，所以不带。
    #
    # **它不引入运行期组件**（`docs/253` §11.2）：七级的落地都是**指令**
    # （一条 `cmp` / 一个 `llvm.trap` / 一段内联桩），没有表、没有位图 ——
    # 所以它与 `no_runtime` **不冲突**，`CORE_FORBIDS` 里因此没有它。
    # 取值**刻意不带机制名**：今天是边界检查，明天可能是派生指针追踪 ——
    # 与 `runtime` / `lvm` 同一条纪律，装的东西不进值名。
    "lms": ("lms_full", "lms_forensic_admin", "lms_daily_admin",
            "lms_manage_only_admin", "lms_close_admin"),
    # **安全审计**（`docs/262`，用户 2026-10-18 定第七维）。与其它六维**正交**：
    # 它不改变任何判决，只决定"放行有没有来源"的记录在不在。
    # `lspe_open_admin`（开）= 默认；`lspe_close_admin`（关）= **关审计，不关检查** ——
    # LMS / LGC / runtime / 能力域的判决一条不少，关掉的只是"凭什么放行"的台账。
    # **关闭带 `_admin`**：关关键系统是一次管理动作（`docs/262` §10.1）。
    # 取值**带维名前缀**（`lspe_*`），理由同 `lms_*`：`open` / `close` 单独太泛。
    "lspe": ("lspe_open_admin", "lspe_close_admin"),
    # **生命周期**（`docs/299`，用户 2026-11-08 定第八维）。它与 `gc` / `lms` 都
    # **正交**：`gc` 管运行期"谁归还"，`lms` 管运行期"谁能碰"，这一维管**编译期**
    # "这个借用能活到哪"—— 三条是同一张图上的不同方向，互不替代。
    #
    # `lifetime_no` 是**绝对关闭**（今天的形状：`&` 不能进类型位置）；`lifetime_auto`
    # 是默认档（区域推断 + 省略规则，源码零标注）；`lifetime_manual` 才允许写显式的
    # 借用来源标记 `&a T`。**默认不是"no"** —— 用户 2026-11-08 的裁定：新写的代码
    # 默认就该有 Rust 同级的内存安全。
    #
    # ⚠ **默认值随版次走**：`tur2026.3` 起默认 `lifetime_auto`；2026.1 / 2026.2
    # 仍默认 `lifetime_no`（`docs/305` 的封版承诺：旧版次一个字节都不变）。
    # 生效值由 `core_default("lifetime", profile)` 算，**不要**直接读 `CORE_DEFAULTS`。
    "lifetime": ("lifetime_no", "lifetime_auto", "lifetime_manual"),
    # **间接分派**（用户 2026-11-12 定）。`no_fp`（默认）下函数值 / 闭包 / 间接调用是
    # **编译错误并点名**；`fp` 才让这一整类进语言。理由与当年刻意排除它的那一条相同
    # （`docs/232` §3.3）：默认产物保持**静态调用图**，`closed` 与可达性门禁的前提不动。
    # 取值只说"有没有"，与 `runtime` / `lvm` 同一条纪律。
    "fp": ("fp", "no_fp"),
    # **类继承**（`docs/345` C0，`docs/344` 的地基）。`class_off` 是今天的语法；
    # `class_on` 才收 `class`/`extends`/`virtual`/`override`/`abstract`。C0 只落语法
    # 骨架，布局与派发在 C1/C2。默认关，现有程序逐字节不变。
    "class": ("class_off", "class_on"),
    # **编译加速**（`docs/350`，用户 2026-11-18 定）：`flomtc_false`（默认）走原路径；
    # `flomtc_true` 才启用 emit_potato 的去深拷贝/按使用判定快路径。产物语义不变。
    "flomtc": ("flomtc_false", "flomtc_true"),
}
#: **维度之后的第二位置**（用户 2026-11-08）：`<维>_<槽>_<值>`。
#:
#: 主取值是"这一维是什么"（`lspe_open_admin` / `lspe_close_admin`）；槽是**正交**的
#: 构建旋钮，所以它可以和主取值**同时写**，不触发"这一维写了两次"。
#: 两个理由必须写在名字里：**属哪一维**（`lspe_` 前缀）与**哪一格**（`aicheck`）。
#:
#: 今天有两格：
#:   * `lspe_aicheck_true|false` —— AI 检查器是外部、非确定的，默认关；打开它只让
#:     台账/CLI 多一类**问题**（Q014），不给任何义务添证据；
#:   * `lspe_effects_true|false` —— **效应语法面**（`docs/341` 的 A2）。默认关，所以
#:     旧源一个字节都不变；打开它，参考解析器才认 `effect` / `effects` / `perform` /
#:     `handle` / `resume`。它是**构建旋钮**，不是第九维（`docs/262` §7.6 的形状）。
CORE_SLOTS: dict[str, tuple[str, tuple[str, ...]]] = {
    "aicheck": ("lspe", ("true", "false")),
    "effects": ("lspe", ("true", "false")),
}
CORE_SLOT_WORDS = frozenset(f"{dim}_{slot}_{v}"
                            for slot, (dim, vs) in CORE_SLOTS.items() for v in vs)
#: 槽取值 → `(槽, 值)`。与 `CORE_DIM_OF` 分开：报错时"这一维写了两次"不适用于槽。
CORE_SLOT_OF = {f"{dim}_{slot}_{v}": (slot, v)
                for slot, (dim, vs) in CORE_SLOTS.items() for v in vs}
#: 每一格**不写**时的取值 —— 与 `CORE_DEFAULTS` 同一条纪律（默认不改变行为）。
#: 依赖要核"根满足了吗"，核的就是这张表补出来的**生效值**。
CORE_SLOT_DEFAULTS = {"aicheck": "false", "effects": "false"}

#: 冲突**两两查**时的维序。**写死的** —— 报错文本里两个取值的先后由它决定，
#: 而两个实现比的是字节，所以它不能是集合迭代顺序。
#: `lms` / `lspe` / `lifetime` 排在最后：它们**没有冲突对**，追加在尾部不会改动
#: 任何既有配对的先后。
CORE_DIM_ORDER: tuple[str, ...] = ("mode", "gc", "runtime", "port", "lvm", "lms", "lspe",
                                   "lifetime", "fp", "class", "flomtc")
#: 所有核心模式的取值 —— "这一个 `choose` 是核心模式还是开关"就看它在不在这里面。
#: 槽取值也算核心写法（否则它会被当成**用户开关**吞掉，`choose lspe_aicheck_true`
#: 就变成一次未定义的开关取值）。
CORE_WORDS = (frozenset(w for _ws in CORE_DIMS.values() for w in _ws)
              | CORE_SLOT_WORDS)
#: 取值 → 属于哪一维（报错要说清是**哪一维**写了两次）。
CORE_DIM_OF = {w: d for d, ws in CORE_DIMS.items() for w in ws}
#: 每一维**不写**时的取值 —— 默认档，且默认**不改变任何现有程序的行为**。
CORE_DEFAULTS = {"mode": "std", "gc": "gc_manual", "runtime": "no_runtime",
                 "port": "sealed", "lvm": "no_lvm", "lms": "lms_full",
                 "lspe": "lspe_open_admin", "lifetime": "lifetime_auto", "fp": "no_fp",
                 "class": "class_off", "flomtc": "flomtc_false"}
#: 生命周期维在**旧版次**里的默认值（`docs/305`：封版的版次一个字节都不变）。
#: 2026.3 起才翻到 `lifetime_auto`（用户 2026-11-08 裁）。
LIFETIME_DEFAULT_EDITION = "tur2026.3"


def core_default(dim: str, profile: str = "") -> str:
    """某一维**不写**时的生效值。

    只有 `lifetime` 跟着版次走 —— 它是 2026.3 的新语义，旧版次必须保持
    `lifetime_no`。其余维的默认与版次无关，照 `CORE_DEFAULTS` 读。
    """
    if dim == "lifetime" and profile and profile < LIFETIME_DEFAULT_EDITION:
        return "lifetime_no"
    return CORE_DEFAULTS[dim]


def effective_dims(mod, profile: str = "") -> dict[str, str]:
    """一份单元的**生效维度**：显式写的优先，没写的取 `core_default`。"""
    prof = profile or getattr(mod, "profile", "") or ""
    return {d: mod.chooses.get(d, core_default(d, prof)) for d in CORE_DIM_ORDER}
#: 维的**人话**名字。报错要说清是**哪一维**写了两次 —— `gc` 对用户不是一个词，
#: 而"核心模式只能声明一次"在有两维之后就**说不清是哪一维**了。
CORE_DIM_ZH = {
    "mode": "运行模式（`std` / `no_std`）",
    "gc": "回收档（`gc_manual` / `gc_auto` / `gc_auto_alpha` / `no_gc`）",
    "runtime": "运行期（`runtime` / `no_runtime`）",
    "port": "对外端口（`sealed` / `hosted`）",
    "lvm": "执行模型（`lvm` / `no_lvm` / `lvm_dismemory_true`）",
    "lms": "内存安全档（`lms_full` / `lms_forensic_admin` / "
           "`lms_daily_admin` / `lms_manage_only_admin`）",
    "lspe": "安全审计（`lspe_open_admin` / `lspe_close_admin`）",
    "lifetime": "生命周期（`lifetime_no` / `lifetime_auto` / `lifetime_manual`）",
    "fp": "间接分派（`fp` / `no_fp`）",
    "class": "类继承（`class_off` / `class_on`）",
    "flomtc": "编译加速（`flomtc_false` / `flomtc_true`）",
}

#: **LMS 的七个细开关**（`docs/253` §11.4 ①），次序就是七级的次序 ——
#: 判据与 `lms_levels` 那个 Potato 字段都按这个次序，所以它**写死**。
LMS_TOGGLES: tuple[str, ...] = (
    "lms_check",     # 1 检查器（编译期拒）
    "lms_manage",    # 2 管理器（全内存可见）
    "lms_guard",     # 3 保障器（先拉回）
    "lms_reject",    # 4 拒绝器（跳过错的那一条指令）
    "lms_crash",     # 5 崩溃器（退出进程）
    "lms_restart",   # 6 重启器（C 写的，进程外）
    "lms_seed",      # 7 最小子集（信任地板的尺寸与哈希）
)

#: **每一级声明的运行期预算**（`docs/253` §11.2.1，#1023）。取值只有四个：
#:
#:   * `none`         —— 编译期 / 产物属性，不碰运行期；
#:   * `instructions` —— 只发指令（比较、`br`、`llvm.trap`、本帧 `alloca`），**不发
#:                      运行期组件、不引入 `@__loment_` 符号**；
#:   * `state`        —— 需要一份**运行期状态**（表 / 位图 / 堆快照）；
#:   * `outside`      —— 在进程外（重启器是另一个程序）。
#:
#: ⚠ **这张表是 #1023 的承重点**：`no_runtime` + `lms_full` 今天是合法的，因为七级
#: 恰好全是 `none` / `instructions` / `outside`。若有一天第 2 级真的要做运行期堆快照，
#: 把这里的 `none` 改成 `state`，检查器会**当场**拒绝 `no_runtime` 的产物，并点名
#: 是哪一级、预算是多少 —— 而不是等一个用户撞上"说好没有运行期，产物里却有一张表"。
LMS_LEVEL_BUDGETS: dict[str, str] = {
    "lms_check": "none",
    "lms_manage": "none",       # 今天是编译期内存图（`docs/270` §3.1）；真做成运行期快照时改 `state`
    "lms_guard": "instructions",
    "lms_reject": "instructions",
    "lms_crash": "instructions",
    "lms_restart": "outside",
    "lms_seed": "none",
}
LMS_BUDGETS = ("none", "instructions", "state", "outside")
assert tuple(LMS_LEVEL_BUDGETS) == LMS_TOGGLES, (tuple(LMS_LEVEL_BUDGETS), LMS_TOGGLES)
assert set(LMS_LEVEL_BUDGETS.values()) <= set(LMS_BUDGETS), LMS_LEVEL_BUDGETS

#: **档 → 七个开关的初值**（`docs/253` §11.4 ③）。
#:
#: ⚠ **这张表必须住在编译器里**，不能只在 `chooseset` 文件里 —— 档要先于开关落定
#: （开关决定"解析前抹不抹"），而 `set choose` 的定义在另一个单元里，预扫时还没读到。
#: 于是它是**新的一张登记表**：两套实现各一份、逐字节一致（同 `CORE_DIMS` 的纪律）。
#:
#: ⚠ `lms_daily_admin` 是 **1+3+4**，不是初稿的 1+4（`docs/253` §5.4）：
#: 拒绝器**不自己发现错误**，它的判决只能来自第 2 或第 3 级。1+4 的日常档里
#: 没有任何东西给它喂判决 —— 那不是"便宜一点"，那是一个**不会响的级**。
LMS_TIERS: dict[str, tuple[bool, ...]] = {
    "lms_full":             (True, True, True, True, True, True, True),
    # 用户 2026-11-10：**暴力彻底关掉七级** —— 一个都不留。
    # 「O FUCK WHAT A PUSSY, CLOSE THAT FUCKING LMS」
    "lms_close_admin":      (False, False, False, False, False, False, False),
    "lms_forensic_admin":   (True, True, True, True, False, False, False),
    "lms_daily_admin":      (True, False, True, True, False, False, False),
    "lms_manage_only_admin": (False, True, False, False, False, False, False),
}

#: **`_admin` 规则**（`docs/262` §10.1）：关掉关键安全系统的取值必须带 `_admin`。
#: LMS 是这条规则第一次被**机械检查**的地方 —— 满档之外全是降级，所以全都得带。
#: 导入期就核：表写错在这里炸，而不是等某个人读错一个档名。
for _t, _lv in LMS_TIERS.items():
    assert len(_lv) == len(LMS_TOGGLES), (_t, _lv)
    assert _t == "lms_full" or _t.endswith("_admin"), (
        f"`{_t}` 降级了内存安全却没有 `_admin` 后缀（`docs/262` §10.1）")
assert set(LMS_TIERS) == set(CORE_DIMS["lms"]), (set(LMS_TIERS), CORE_DIMS["lms"])


def lms_report(mod, deps: list | None = None) -> str:
    """**第 2 级（管理器）的产物**（`docs/253` §5.0 / #386）：这份单元的内存图。

    ⚠ **这是对那句"详细输出所有内存"的一次改判**，理由写在这里而不是写在文档里：

    * 原话要的是一份**运行期**的全景。可那样一来管理器就必须是**有状态**的运行期，
      而默认档是 `no_runtime`（`docs/175` §3.6 是一条**保证**），而且它与
      `docs/253` §13.2「默认产物不带一个新符号」直接打架 —— 除非把管理器做成默认关，
      可裁定说默认是满档。
    * 编译期这份图回答的是**同一类问题**（"这份程序的内存长什么样"），而且是
      **不读源码可判**的：它把每一处 `alloc` 站点、它的大小（常量 / 动态）、
      所属单元与函数、以及 arena 的上限一起列出来。

    于是第 2 级落到**构建期**：它不改变产物一个字节，只回答"内存在哪"。

    ⚠ **不主张**它是运行期的堆快照。运行期那份（带时间轴的"这块在 S12 被释放"）
    仍然没有 —— `docs/253` §5.2 的报错器那一格因此还是空的，这一页不冒充它。
    """
    mods = [mod] + list(deps or [])
    out = ["# lms report v1",
           f"unit {mod.name}",
           f"tier {mod.chooses.get('lms', CORE_DEFAULTS['lms'])}",
           "levels " + " ".join(n for n in LMS_TOGGLES if _lms_level(mod, n))]
    port = mod.chooses.get("port", CORE_DEFAULTS["port"])
    out.append(f"arena {HOSTED_ARENA_BYTES if port == 'hosted' else 65536}")
    total = 0
    dynamic = 0
    for m in mods:
        toks = getattr(m, "toks", [])
        if not toks:
            continue
        for f in m.funcs:
            i = f.tok_at
            while i < f.tok_end:
                t = toks[i]
                if t.kind == "ident" and t.val == "alloc" \
                        and i + 1 < len(toks) and toks[i + 1].kind == "punct" \
                        and toks[i + 1].val == "(":
                    prev = toks[i - 1] if i > 0 else None
                    if not (prev is not None and prev.kind == "ident" and prev.val == "fn"):
                        size = "dynamic"
                        # `alloc(<单个数字字面量>)` 与 `alloc(<模块常量>)` 都算得出；
                        # 其余一律记 `dynamic` —— **猜一个数比承认算不出更坏**。
                        if i + 3 < len(toks) and toks[i + 3].val == ")":
                            a = toks[i + 2]
                            if a.kind == "number":
                                size = a.val
                            elif a.kind == "ident":
                                c = next((c for c in m.consts if c.name == a.val), None)
                                if c is not None:
                                    size = str(c.value)
                        if size == "dynamic":
                            dynamic += 1
                        total += 1
                        out.append(f"alloc {m.name}:{f.name} line={t.line} size={size}")
                i += 1
    out.append(f"total_alloc_sites {total}")
    out.append(f"dynamic_alloc_sites {dynamic}")
    return "\n".join(out) + "\n"


def _lms_level(mod, name: str) -> bool:
    """这一份产物里第几级开着（`docs/253` §11.4 叠加规则的读法）。

    **先看开关表**：预扫已经按档铺过初值，显式写覆盖过。表不在（单元是测试里直接
    构造的、没走装载器）才回退到档名 —— 那条回退走的是**同一张表**，所以两处不会漂。
    """
    sw = getattr(mod, "switches", None)
    if sw is not None and (name in sw.seeded or name in sw.vals or name in sw.defs):
        return sw.state(name)
    writes = getattr(mod, "lms_writes", None)
    if writes and name in writes:
        return writes[name]
    tier = getattr(mod, "chooses", {}).get("lms", CORE_DEFAULTS["lms"])
    return LMS_TIERS.get(tier, LMS_TIERS["lms_full"])[LMS_TOGGLES.index(name)]


def _switch_on(mod, name: str) -> bool:
    """一个**用户开关**（`set choose` 定义的）在整份程序里开没开。

    `_lms_level` 只查七级那张表；盘古档的开关（`lms_pangu_true`）走这一条。
    表不在（测试里直接构造的单元）⇒ 关。
    """
    sw = getattr(mod, "switches", None)
    if sw is not None and (name in sw.seeded or name in sw.vals or name in sw.defs):
        return bool(sw.state(name))
    return False
#: **每个取值"需要什么"**（`docs/175` §3.4 / #1019）。冲突**从这里算**，不再手写配对：
#: 一个单元生效的取值并起来的 `needs` 与 `forbids` 一相交，冲突就出来了。
#: 特征名是全表共用的一小组词汇（`runtime` / `collector` / `adaptive` / `host_libs`）——
#: 加一个值只写它自己的那张小集合，**不加配对行**。
CORE_NEEDS: dict[str, frozenset[str]] = {
    "gc_auto": frozenset({"runtime", "collector"}),
    "gc_auto_alpha": frozenset({"runtime", "collector", "adaptive"}),
    "hosted": frozenset({"host_libs"}),
}

#: **每个取值"禁止什么"**。与 `CORE_NEEDS` 同一种词汇。
#: `no_std` 禁 `runtime` 是**划窄**（核那一层还能有收集器，只是今天没建）；
#: `no_runtime` 禁 `runtime` 是**定义**（它说的就是"产物里没有运行期"）——
#: 两者形状一样，判决由 `CORE_OPENINGS` 分开。
CORE_FORBIDS: dict[str, frozenset[str]] = {
    "no_std": frozenset({"host_libs", "runtime"}),
    "no_runtime": frozenset({"runtime"}),
    "gc_auto_alpha": frozenset({"host_libs"}),
}

#: **一条 narrowing 的开出条件**。键 = `(禁止方取值, 打架的特征)`。
#: 不在这里的冲突一律是 **contradiction**（不可满足）。这一格让 narrowing 不会
#: 悄悄变成永久结论 —— 每条都写着"什么变了它就能开"，而不是"暂时不行"。
CORE_OPENINGS: dict[tuple[str, str], str] = {
    ("no_std", "runtime"): "一个不依赖 OS 服务的收集器（`docs/175` §4 的受约束子集）",
    ("gc_auto_alpha", "host_libs"): "一个不回卷分配器前沿的 L2（`docs/228` §7）",
}

#: 冲突诊断的**正文**（`docs/175` §3.4 ⚠）。键是**已经算出来**的取值对；
#: 报错要**点名这两档为什么冲突**，不能泛泛说"非法组合"。
#: ⚠ 正文是**逐字节**比对的（`loment_choose_matrix_test`），改一个字都是改用户看到的诊断。
#: 没有正文的冲突（新加的值）会走下面那条通用模板 —— 所以加值本身不需要动这张表，
#: 想给它一句更好的话时再来这里补。
CORE_CONFLICT_TEXT: dict[tuple[str, str], str] = {
    ("no_std", "gc_auto"): (
        "自动回收要一个**运行期**，而 `no_std` 的定义是"
        "「只能用核那一层」—— 两者放在一起等于要求**核里带一个收集器**，"
        "那不是「核保持小」。这一档**先划窄**：真有人要，再按 `docs/175` §4 那条"
        "「能独立校验」的路子把它开成一个**受约束的子集**"),
    # `gc_auto_alpha` 比 `gc_auto` 更依赖运行期（它要自适应、要策略池），所以同一条冲突
    # 对它**只强不弱** —— 它一样不能与 `no_std` 并存。
    ("no_std", "gc_auto_alpha"): (
        "混合档（`gc_auto_alpha`）比 `gc_auto` **更依赖运行期**（它要自适应、要有策略池），"
        "而 `no_std` 的定义是「只能用核那一层」—— 同一条冲突，对它只强不弱"),
    # `runtime` 一进语言，上面那两条冲突就**说得更直白**了：自动回收要的就是那个运行期，
    # 而 `no_runtime` 是明说不要它。所以这一对不是"暂时划窄"，是**定义上就矛盾**。
    # 注意 `gc_manual` **不与 `no_runtime` 冲突** —— "要运行期、但内存我自己管"是一条
    # 必须能表达的档（线程／宿主服务在，收集器不在）。
    ("gc_auto", "no_runtime"): (
        "自动回收**要的就是那个运行期**（根表、收集点、收集器本身都住在里面），"
        "而 `no_runtime` 是明说产物里不要运行期 —— 这一对是**定义上就矛盾**，"
        "不是暂时划窄。要手动回收请写 `choose gc_manual`；"
        "要运行期就把它开着（`choose runtime`），两者不冲突"),
    ("gc_auto_alpha", "no_runtime"): (
        "混合档（`gc_auto_alpha`）**更依赖运行期**（它要自适应、要策略池，"
        "还要放编译期算不出来的那部分），"
        "而 `no_runtime` 是明说产物里不要运行期 —— 同一条冲突，对它只强不弱"),
    # `hosted` 那两条（`docs/222` §4.2）。**两条理由不同，所以各写一份** —— 与
    # `no_std`+`gc_auto` / `no_runtime`+`gc_auto` 那一对的分法同形。
    ("no_std", "hosted"): (
        "`no_std` 的定义是「只能用核那一层」——**没有宿主**；"
        "而 `hosted` 要链的是**宿主上的**库（libc / 共享库）。"
        "这一对是**定义上就矛盾**：一个说「底下没有东西」，一个说「往下链东西」"),
    ("gc_auto_alpha", "hosted"): (
        "混合档的 L2（块纪元）是**分配器前沿回卷**（`docs/210` §2.3），买的是栈纪律；"
        "而外部库把指针放进**它自己的结构**里（zlib 的 `z_stream` 就是），"
        "那些指针在 Loment 的栈之外 —— 前沿一回卷，C 手里那个指针就指到了**已经退回去"
        "的地方**。`docs/219` §6.1 已把这一对写成硬边界；"
        "要 hosted 请用 `gc_manual` 或 `gc_auto`。"
        "这是一条**划窄（narrowing）**，不是「非法组合」：开出它的条件是"
        "**一个不回卷前沿的 L2**（`docs/228` §7 的判决表）"),
}


def core_conflicts() -> dict[tuple[str, str], tuple[str, str]]:
    """**算出来的**冲突表：取值对 → `(verdict, why)`（#1019）。

    `verdict` 是 `"contradiction"`（不可满足）或 `"narrowing"`（合法但还没建，
    开出的条件在 `CORE_OPENINGS`）。判定只有一条规则：**一边的 `needs` 与另一边的
    `forbids` 相交即冲突**；相交的特征若有开出条件，就是 narrowing，否则是 contradiction。

    顺序由 `CORE_DIM_ORDER` 决定（报错文本要逐字节比，不能靠集合迭代顺序）——
    `_pair` 里的两个取值因此**恒按维序**排。
    """
    out: dict[tuple[str, str], tuple[str, str]] = {}
    vals = [w for d in CORE_DIM_ORDER for w in CORE_DIMS[d]]
    for i, a in enumerate(vals):
        for b in vals[i + 1:]:
            if CORE_DIM_OF[a] == CORE_DIM_OF[b]:
                continue
            clash: tuple[str, str] | None = None
            for x, y in ((a, b), (b, a)):
                both = CORE_NEEDS.get(x, frozenset()) & CORE_FORBIDS.get(y, frozenset())
                if both:
                    # 一个取值对今天最多打在一个特征上；`min` 只让顺序确定。
                    clash = (min(both), y)
                    break
            if clash is None:
                continue
            feat, forb = clash
            verdict = ("narrowing" if (forb, feat) in CORE_OPENINGS
                       else "contradiction")
            why = CORE_CONFLICT_TEXT.get((a, b))
            if why is None:
                # 新值只写 needs/forbids 就能得到一句说得清的话 —— 不加配对行。
                needer = b if forb == a else a
                why = (f"`{needer}` 需要 `{feat}`，而 `{forb}` 禁止它 —— "
                       + ("这一档先划窄" if verdict == "narrowing"
                          else "两者定义上矛盾"))
            out[(a, b)] = (verdict, why)
    return out


#: 正文表不许**多出**算不出来的配对 —— 删掉一条 `forbids` 而忘了清正文，这里当场红。
_STALE_CONFLICT_TEXT = set(CORE_CONFLICT_TEXT) - set(core_conflicts())
assert not _STALE_CONFLICT_TEXT, (
    "CORE_CONFLICT_TEXT 里有算不出来的配对（`needs`/`forbids` 变了？）: "
    f"{sorted(_STALE_CONFLICT_TEXT)}")


class SwitchTable:
    """`docs/182` §1 的开关表: 名字 -> (定义行, 取值)。

    **为什么开关要能和核心模式分开**: 核心模式 (`std`/`no_std`) 是**硬写法**、是核心语法;
    开关是**可定义**的, 一个程序可以有几万个（上限见 `MAX_CHOOSE`）。两者同用一个词
    `choose`, 但只要看**名字是不是 `std`/`no_std`** 就分得开（`docs/182` §1.3）。
    """

    def __init__(self) -> None:
        self.defs: dict[str, int] = {}                  # 名字 -> 定义行（首次）
        self.vals: dict[str, tuple[bool, int]] = {}     # 名字 -> (开?, 取值行)（首次）
        #: **档铺进来的初值**（`docs/253` §11.4 叠加规则）：`vals[name]` 的行号是 `0`
        #: —— **它们不是"写的"，是"默认的"**。分开记的理由是判据，不是洁癖：
        #: 一次显式写必须能**覆盖**初值而不被判成"写了两遍"。若初值也进 `defs`/`vals`
        #: 的正常轨道，`_collect_switches` 那条重复检查就会把用户的每一次覆盖都报成 E022。
        self.seeded: set[str] = set()
        #: `(名字, 重复行, 首次行)` —— **同一件事写两遍要报出来**，不是后一个盖前一个。
        #: 与"`choose` 只能出现一次"删除之后留下的那个空档正好互补：条数放开了，
        #: 但**同名**仍然只许一次，否则"这个开关到底开没开"就没有答案。
        self.dup: list[tuple[str, int, int]] = []
        self.ndup = 0                                   # 重复的额外条数（不重复计）

    def state(self, name: str) -> bool:
        """**没写就是关**。定义过但没取值, 与没定义过一样都是 `False`。"""
        v = self.vals.get(name)
        return v[0] if v else False

    def dump(self) -> list[dict]:
        """进 Potato 的形状（用户 2026-09-17：**开关取值要进 Potato**）。

        **按名字排序**：确定性是判据（同一份源 -> 同一串字节），字典序是唯一不依赖
        遍历顺序的排法。只收**定义过的**开关 —— 取值一个没定义的名字是错误
        （`check()` 里报），不该悄悄进对象。
        """
        # ⚠ **档铺进来的初值不进这里**（2026-10-18）：`switches` 记的是"源码写了什么"，
        # 而"实际开着哪几级"由 `lms_levels` 那个字段答 —— 两件事分开，判据才分得清
        # "用户写的"与"档给的"。混在一处会让 `switches` 变成两个来源的并集。
        return [{"name": n, "on": self.state(n)} for n in sorted(self.defs)]


def _collect_switches(toks: list, tbl: SwitchTable) -> None:
    """把 token 流里**深度 0** 的开关声明收进 `tbl`：定义 + 取值。

    先收全部、再摊开/抹掉 —— 这样"先定义后取值"与"先取值后定义"一个样（取值可能写在
    体的**后面**，见 `_apply_switches` 的说明）。

    **只收，不动 `toks`** —— 所以预扫那一趟可以直接用它（`prescan_switches`）。
    """
    depth = 0
    i = 0
    while i < len(toks):
        t = toks[i]
        if t.kind == "punct" and t.val in "{[(":
            depth += 1
        elif t.kind == "punct" and t.val in "}])":
            depth -= 1
        elif depth == 0 and t.kind == "ident" and t.val == "set" \
                and i + 2 < len(toks) and toks[i + 1].kind == "ident" \
                and toks[i + 1].val == "choose" and toks[i + 2].kind == "ident":
            # **`set choose X` 是定义, 不是取值** —— 漏掉这一条会把定义当"打开"，
            # 关着的开关于是照样摊开（实测撞到：`choose close x` 之后体仍被编进去）。
            dn = toks[i + 2]
            if dn.val in tbl.defs:
                tbl.dup.append((dn.val, t.line, tbl.defs[dn.val]))
                tbl.ndup = tbl.ndup + 1
            else:
                tbl.defs[dn.val] = t.line
            i = i + 2
            continue
        elif depth == 0 and t.kind == "ident" and t.val == "choose":
            nxt = toks[i + 1] if i + 1 < len(toks) else None
            if nxt is not None and nxt.kind == "ident" and nxt.val == "close":
                nn = toks[i + 2] if i + 2 < len(toks) else None
                if nn is not None and nn.kind == "ident":
                    if nn.val in tbl.seeded:
                        # **显式写覆盖档铺的初值**（`docs/253` §11.4 叠加规则）。
                        # 它是"写的"，从此不再算初值 —— 于是**第二次**写才会撞重复。
                        tbl.seeded.discard(nn.val)
                        tbl.vals[nn.val] = (False, t.line)
                    elif nn.val in tbl.vals:
                        tbl.dup.append((nn.val, t.line, tbl.vals[nn.val][1]))
                        tbl.ndup = tbl.ndup + 1
                    else:
                        tbl.vals[nn.val] = (False, t.line)
            elif nxt is not None and nxt.kind == "ident" and nxt.val not in CORE_WORDS:
                if nxt.val in tbl.seeded:
                    tbl.seeded.discard(nxt.val)
                    tbl.vals[nxt.val] = (True, t.line)
                elif nxt.val in tbl.vals:
                    tbl.dup.append((nxt.val, t.line, tbl.vals[nxt.val][1]))
                    tbl.ndup = tbl.ndup + 1
                else:
                    tbl.vals[nxt.val] = (True, t.line)
        i = i + 1


def _reject_nested_switch_decls(toks: list) -> None:
    """开关声明（`set choose X` / `choose X` / `addin X`）**不许出现在任何块内部**。

    为什么必须掐掉（`docs/182` §1.10）：`set choose A { … }` 的体是**任意代码**，所以
    `set choose A { set choose B { … } }` 语法上是可能的；可 `B` 算不算数取决于 `A` 开没开
    —— 而 `A` 的状态正是装载器要算的东西。放开它就把"状态"变成**求不动点**，而不动点迭代
    没有显然的终止证明（而且它自己就又需要一条判据）。

    **必须在摊开之前判**：摊开之后"体里的声明"与"顶层的声明"在 token 流上就分不开了。

    **判据是"声明形状"而不是词本身** —— `set`/`choose`/`addin` **都不是保留字**
    （`docs/158` §4 第 12 条：参考实现接受关键字做标识符），所以 `fn set() -> u32`、
    `let choose: u32 = 1;` 全都合法，按词判会误伤。形状对上了才报。
    """
    depth = 0
    i = 0
    while i < len(toks):
        t = toks[i]
        if t.kind == "punct" and t.val in "{[(":
            depth += 1
            i = i + 1
            continue
        if t.kind == "punct" and t.val in "}])":
            depth -= 1
            i = i + 1
            continue
        if depth > 0 and t.kind == "ident":
            nxt = toks[i + 1] if i + 1 < len(toks) else None
            nxt2 = toks[i + 2] if i + 2 < len(toks) else None
            is_ident = nxt is not None and nxt.kind == "ident"
            if t.val == "set" and is_ident and nxt.val == "choose" \
                    and nxt2 is not None and nxt2.kind == "ident":
                raise LomError(t.line, t.col, "开关声明不许写在另一个开关体里"
                                               "（`set choose`）—— 预扫看不见它，"
                                               "它算不算数取决于外层开关开没开")
            if t.val == "choose" and is_ident and nxt.val not in CORE_WORDS:
                raise LomError(t.line, t.col, "开关取值不许写在另一个开关体里"
                                               "（`choose`）—— 同上")
            if t.val == "addin" and is_ident:
                raise LomError(t.line, t.col, "`addin` 不许写在另一个开关体里 —— 同上")
        i = i + 1


def _check_chooseset(toks: list, where: str) -> None:
    """`addin` 拉进来的单元**只许写 `choose` 相关代码**（`docs/182` §1.4）。

    白名单（深度 0 的顶层）：`module <名字>` / `addin <名字>` / `set choose <名字> { … }` /
    `choose <名字>` / `choose close <名字>`。注释词法器已经吃掉了，不用管。

    **为什么要有这条**：`addin` 拉的是**一份开关设定**，不是库。它里面一旦能写 `fn`/`struct`/
    `use`，就等于"用 `addin` 从另一个方向绕开库的纪律" —— `use` 那条路禁 `choose`，
    这条路就得禁**其余的一切**。两个方向都堵上，"装代码"与"装开关"才真的是两件事。
    """
    allowed = ("module", "addin", "set", "choose")
    depth = 0
    i = 0
    while i < len(toks):
        t = toks[i]
        if t.kind == "eof":                 # 词法器末尾补的那个 —— `val` 是空串
            break
        if t.kind == "punct" and t.val in "{[(":
            depth += 1
            i += 1
            continue
        if t.kind == "punct" and t.val in "}])":
            depth -= 1
            i += 1
            continue
        if depth > 0:                       # 体是**代码** —— 白名单只管顶层
            i += 1
            continue
        if t.kind != "ident" or t.val not in allowed:
            raise LomError(t.line, t.col,
                           f"`addin` 拉进来的单元里只能写 choose 相关代码（在 {where}）"
                           f" —— 这里是 {t.val!r}；装代码请用 `use`（那是库），"
                           f"装开关才用 `addin`")
        if t.val in ("module", "addin"):
            i += 2                          # 吃掉名字
        elif t.val == "set":
            i += 3                          # `set choose <名字>`
        else:
            nxt = toks[i + 1] if i + 1 < len(toks) else None
            i += 3 if (nxt is not None and nxt.kind == "ident"
                       and nxt.val == "close") else 2
    return


def _apply_switches(toks: list, tbl: SwitchTable, collect: bool = True) -> list:
    """在**词法流**上把开关落定（`docs/182` §2）。

    **为什么要在这一层做**：关着的那段体要"**在解析之前**跳过"，而状态可能写在体的
    **后面**：

        set choose lomenterr { ... }      // 定义在前
        choose close lomenterr            // 取值在后

    在 token 流上做，那个顺序问题就消失了 —— 先扫一遍收全部取值，再扫第二遍摊开/抹掉。
    而且这样**"关着就解析跳过"是字面为真的**：那段 token 根本没进 parser。

    **花括号配对照做**（`docs/182` §2 那张表）：关着也要能挡住"少一个 `}` 把整份源
    结构弄塌"这种错。

    返回**新的** token 列表：
      * `set choose X { 体 }` 开着 -> 换成 **体本身**（摊到顶层，那段代码从此属于模块）
      * `set choose X { 体 }` 关着 -> **整段抹掉**
      * `choose X` / `choose close X` / `set choose X` 的行 -> 抹掉（开关是编译期的事，
        不进 AST；进 Potato 走 `SwitchTable.dump`）
      * `choose std` / `choose no_std` -> **原样留着**（核心模式，parser 要读）
      * `addin <名字>` -> 抹掉（装载器的事，`docs/182` §1.4；与 `choose` 同理，不进 AST）

    `collect=False` 时**跳过第一遍**：表已由预扫定死（`prescan_switches`，`docs/182` §1.10）。
    这是给"两趟装载"留的 —— 真装载趟不该把表再收一遍。
    """
    _reject_nested_switch_decls(toks)

    # 第一遍: 收**定义**与**取值**（抽成 `_collect_switches` —— 预扫那一趟也要用它，
    # 而且必须**同一段代码**：两处各写一份就是两份会漂的实现）。
    if collect:
        _collect_switches(toks, tbl)

    # 第二遍: 摊开或抹掉。
    out: list = []
    depth = 0
    i = 0
    while i < len(toks):
        t = toks[i]
        if depth == 0 and t.kind == "ident" and t.val == "set" \
                and i + 2 < len(toks) and toks[i + 1].kind == "ident" \
                and toks[i + 1].val == "choose" \
                and toks[i + 2].kind == "ident":
            sname = toks[i + 2].val
            tbl.defs.setdefault(sname, t.line)
            j = i + 3
            if j >= len(toks) or toks[j].kind != "punct" or toks[j].val != "{":
                raise LomError(t.line, t.col, "`set choose` 后面要跟一个块 `{ … }`")
            # 找配对的 `}`
            d = 1
            body_start = j + 1
            k = j + 1
            while k < len(toks) and d > 0:
                if toks[k].kind == "punct" and toks[k].val == "{":
                    d += 1
                elif toks[k].kind == "punct" and toks[k].val == "}":
                    d -= 1
                k += 1
            if d != 0:
                raise LomError(t.line, t.col, f"开关 `{sname}` 的块没闭合")
            body_end = k - 1                      # 指向那个 `}`
            if tbl.state(sname):
                out.extend(toks[body_start:body_end])   # 开着: 体摊到顶层
            # 关着: 一个 token 都不留 —— 这就是"解析跳过"
            i = k
            continue
        if depth == 0 and t.kind == "ident" and t.val == "choose":
            nxt = toks[i + 1] if i + 1 < len(toks) else None
            if nxt is not None and nxt.kind == "ident" and nxt.val == "close":
                i = i + 3                        # 吞掉 `choose close <名字>`
                continue
            if nxt is not None and nxt.kind == "ident" and nxt.val not in CORE_WORDS:
                i = i + 2                        # 吞掉 `choose <名字>`
                continue
        if depth == 0 and t.kind == "ident" and t.val == "addin":
            nxt = toks[i + 1] if i + 1 < len(toks) else None
            if nxt is not None and nxt.kind == "ident":
                i = i + 2                        # 吞掉 `addin <名字>`
                continue
        if t.kind == "punct" and t.val in "{[(":
            depth += 1
        elif t.kind == "punct" and t.val in "}])":
            depth -= 1
        out.append(t)
        i = i + 1
    return out


# ---------------------------------------------------------------- 语法分析

#: **嵌套深度上限**（`#44`）。解析器是递归下降的：一层块 = 好几帧 Python 栈，
#: 而 400 层嵌套块（4 KB 的一份源）原先直接把栈用穿 —— 参考实现抛 `RecursionError`
#: 冒到命令行上，**自举侧那边是 SIGSEGV**（C 的栈更小）。两种都不是诊断。
#: 本仓最深的语料是 12 层，64 给了 5 倍余量；上限存在的意义是"报出来"，不是"够用"。
MAX_NEST = 64


def _prescan_slot(toks: list, slot: str) -> str:
    """解析之前把某一格槽位的取值找出来（`docs/341` 的 A2 用法）。

    与 `_prescan_lifetime` 同一条理由：语法决策发生在 `choose` 那一行**之前**是合法的，
    所以不能在 `parse_items` 里边走边读。只认**深度 0**、`choose` 后面紧跟槽词。
    """
    depth = 0
    i = 0
    while i + 1 < len(toks):
        t = toks[i]
        if t.kind == "punct" and t.val in "{[(":
            depth += 1
        elif t.kind == "punct" and t.val in "}])":
            depth -= 1
        elif depth == 0 and t.kind == "ident" and t.val == "choose":
            if not (i > 0 and toks[i - 1].kind == "ident" and toks[i - 1].val == "set"):
                nxt = toks[i + 1]
                if nxt.kind == "ident" and nxt.val in CORE_SLOT_OF:
                    if CORE_SLOT_OF[nxt.val][0] == slot:
                        return CORE_SLOT_OF[nxt.val][1]
        i += 1
    return CORE_SLOT_DEFAULTS[slot]


def _prescan_dim(toks: list, dim: str) -> str:
    """解析之前把某一维的 `choose <值>` 找出来（`docs/345` C0）。

    只认**深度 0**、`choose` 后面紧跟该维取值的形状；`set choose` 是定义，不算取值。
    默认直接读 `CORE_DEFAULTS`；`class` 当前只有这一个用户。
    """
    depth = 0
    i = 0
    while i + 1 < len(toks):
        t = toks[i]
        if t.kind == "punct" and t.val in "{[(":
            depth += 1
        elif t.kind == "punct" and t.val in "}])":
            depth -= 1
        elif depth == 0 and t.kind == "ident" and t.val == "choose":
            if not (i > 0 and toks[i - 1].kind == "ident" and toks[i - 1].val == "set"):
                nxt = toks[i + 1]
                if nxt.kind == "ident" and nxt.val in CORE_DIMS[dim]:
                    return nxt.val
        i += 1
    return CORE_DEFAULTS[dim]


def _prescan_lifetime(toks: list, profile: str) -> str:
    """解析之前把 `choose lifetime_*` 找出来（`docs/299`）。

    只认**深度 0**、`choose` 后面紧跟三个取值之一的形状。显式写的优先；没写就按
    版次取默认（2026.3 起 `lifetime_auto`，旧版次 `lifetime_no`）。
    """
    depth = 0
    i = 0
    while i + 1 < len(toks):
        t = toks[i]
        if t.kind == "punct" and t.val in "{[(":
            depth += 1
        elif t.kind == "punct" and t.val in "}])":
            depth -= 1
        elif depth == 0 and t.kind == "ident" and t.val == "choose":
            # `set choose X { … }` 是**定义**，不是取值 —— 别把开关名当核心取值。
            if not (i > 0 and toks[i - 1].kind == "ident" and toks[i - 1].val == "set"):
                nxt = toks[i + 1]
                if nxt.kind == "ident" and nxt.val in CORE_DIMS["lifetime"]:
                    return nxt.val
        i += 1
    return core_default("lifetime", profile)


class Parser:
    """复用 lomc 的词法器; 只实现 L1 的顶层与语句/表达式。"""

    def __init__(self, toks: list[Tok], src: str,
                 profile: str = potato_from.DEFAULT_EDITION):
        self.toks, self.src, self.i = toks, src, 0
        #: 版次（`docs/296` §1.1）。只有 Tur 2 认 `elif` 的隐式条件（前门已把
        #: `elif` 抹成 `else`，这里补上缺的那个 `if`）。
        self.profile = profile
        self.no_struct = 0  # >0 时禁止结构体字面量 (if/while 条件位置的歧义)
        #: >0 时才允许 `if` 表达式（2026.3，`docs/335`）：只开在 `let` 的初值位置。
        self.allow_ifexpr = 0
        #: >0 时才允许 `match` 表达式（2026.3，`docs/336`）：同样只开在 `let` 的初值位置。
        self.allow_matchexpr = 0
        #: 当前嵌套深度（块 + 表达式共用一个计数）—— 见 `MAX_NEST`。
        self.depth = 0
        #: 循环嵌套层数（Tur 2 的 `break`/`continue` 只在循环里合法）。
        self.loop_depth = 0
        #: 正在解析的 `domain` 块（`docs/315`）：`domain:for` 要靠它拿形状。
        self.dom_stack: list = []
        #: 匿名域块的内部编号（`__dom$N`，用户写不出来；名字不进 IR）。
        self.dom_seq = 0
        #: **生命周期档**（`docs/299`）。类型位置要不要认 `&` 只看它，而它在
        #: `choose lifetime_*` 那一行 —— 类型可能在那一行**之前**就被解析（顶层顺序自由），
        #: 所以在构造时**预扫一遍**，不依赖 `parse_items` 的先后。
        self.lifetime = _prescan_lifetime(toks, profile)
        #: 刚解析完的类型上的**区域标记**（`docs/299` §3.3）。非切片借用把它编码在类型串
        #: 里（`&a u32`）；切片借用规范化成 `[T]` 之后类型串装不下标记，于是放在这里，
        #: 由 `parse_fn` 取走（形参与返回类型各一格）。每次 `type_name()` 入口清零。
        self.last_region = ""
        #: **效应语法面**（`docs/341` A2）。与 `lifetime` 同一条"构造时预扫"：
        #: `choose` 可能写在用到它的声明之后，而语法决策是**边走边做**的。
        self.effects = _prescan_slot(toks, "effects") == "true"
        #: **类语法骨架**（`docs/345` C0）。`choose class_on` 可能写在 `class` 之后；
        #: 与 `lifetime` / `effects` 同一条构造时预扫。默认 `class_off` 时完全不认。
        self.class_on = _prescan_dim(toks, "class") == "class_on"
        #: 解析到、但 A2 不发射的效应构造（`perform` / `handle` / `resume`）。
        #: `parse()` 末尾抄进 `Module.effect_runtime`，`check()` 统一报 E023。
        self.effect_runtime: list[tuple[str, int, int]] = []
        #: >0 时块的最后一条表达式语句可以省掉 `;`（`handle` 的体是**值块**，
        #: 与 `if`/`match` 表达式同一个形状；`docs/341` §5.3）。
        self.allow_tail_expr = 0

    # -- 基础
    def peek(self, k: int = 0) -> Tok:
        return self.toks[min(self.i + k, len(self.toks) - 1)]

    def next(self) -> Tok:
        t = self.toks[self.i]
        self.i += 1
        return t

    def at(self, kind: str, val: str | None = None) -> bool:
        t = self.peek()
        return t.kind == kind and (val is None or t.val == val)

    def accept(self, kind: str, val: str | None = None) -> Tok | None:
        return self.next() if self.at(kind, val) else None

    def expect(self, kind: str, val: str | None = None, what: str = "") -> Tok:
        if not self.at(kind, val):
            t = self.peek()
            raise LomError(t.line, t.col, f"期望 {val or kind}{what}，得到 {t.val or '<eof>'!r}")
        return self.next()

    def ident(self, what: str = "标识符") -> str:
        return self.expect("ident", None, f"（{what}）").val

    def int_lit(self) -> int:
        neg = bool(self.accept("punct", "-"))
        t = self.expect("number", None, "（整数）")
        v = int(t.val, 16) if t.val[:2].lower() == "0x" else int(t.val, 10)
        return -v if neg else v

    def type_name(self) -> str:
        """类型名: 基类型 / struct / 数组 [T; N] / 只读切片 [T] / 可变切片 mut [T] /
        借用 `&T` / `&mut T`（后者只在 `choose lifetime_*` 非 `no` 时，`docs/299`）/
        函数类型 `(A, B) -> C`（`docs/348`）。"""
        self.last_region = ""
        if self.at("punct", "("):
            # 函数类型。`()` 作**返回类型**（unit）由 `parse_fn` 在 `{` / `;` 那一格先接走，
            # 走不到这里；所以类型位置上一见到 `(` 就只能是 `(A, …) -> R`。
            self.next()
            fargs: list[str] = []
            while not self.at("punct", ")"):
                fargs.append(self.type_name())
                if not self.accept("punct", ","):
                    break
            self.expect("punct", ")")
            self.expect("punct", "-")
            self.expect("punct", ">")
            return _fn_ty_make(fargs, self.type_name())
        if self.at("punct", "&") and self.lifetime != "lifetime_no":
            amp = self.next()
            mut = False
            if self.at("ident", "mut"):
                mut = True
                self.next()
            region = ""
            if self.peek().kind == "ident":
                nxt = self.peek(1)
                # `&a T` / `&a [T]`：区域标记后面**紧跟**类型或 `[`。`&u32` / `&Foo<…>`
                # 的第二个 token 不是这两种，所以不会被误读成标记。
                if nxt.kind == "ident" or (nxt.kind == "punct" and nxt.val == "["):
                    region = self.next().val
            inner = self.type_name()
            # 切片借用**规范化**到已有的切片类型（它们本来就是 ptr+len 的借用视图）：
            # `&[T]` → `[T]`，`&mut [T]` → `mut [T]`。区域标记在类型串里放不下
            # （`_is_slice` 要求以 `]` 结尾），于是记在 `last_region`，由 `parse_fn`
            # 取到形参/返回类型上 —— 它只影响函数摘要，不影响布局（`docs/353`）。
            if _is_slice(inner):
                self.last_region = region
                elem = _slice_elem(inner)
                return f"mut [{elem}]" if mut else f"[{elem}]"
            return ("&mut " if mut else "&") + (f"{region} " if region else "") + inner
        if self.at("ident", "mut") and self.peek(1).kind == "punct" and self.peek(1).val == "[":
            self.next()
            self.next()
            elem = self.type_name()
            self.expect("punct", "]")
            return f"mut [{elem}]"
        if self.at("punct", "["):
            self.next()
            elem = self.type_name()
            if self.accept("punct", ";"):
                n = self.int_lit()
                self.expect("punct", "]")
                if n <= 0:
                    raise LomError(self.peek().line, self.peek().col, "数组长度必须为正")
                return f"[{elem}; {n}]"
            self.expect("punct", "]")
            return f"[{elem}]"
        name = self.ident("类型名")
        if self.at("punct", "<"):  # M7: 泛型实参 Pair<u32>
            self.next()
            args: list[str] = []
            while not self.at("punct", ">"):
                args.append(self.type_name())
                if not self.accept("punct", ","):
                    break
            self.expect("punct", ">")
            return f"{name}<{', '.join(args)}>"
        return name

    def parse_tparams(self) -> list[str]:
        out: list[str] = []
        if self.at("punct", "<"):
            self.next()
            while not self.at("punct", ">"):
                out.append(self.ident("类型参数"))
                if not self.accept("punct", ","):
                    break
            self.expect("punct", ">")
        return out

    # -- 顶层
    def parse(self) -> Module:
        self.expect("ident", "module", "（文件必须以 module 开头）")
        mod = Module(self.ident("模块名"))
        self.parse_items(mod)
        # `docs/345` C1：类在**读入时**就降成“结构体 + 普通函数”。放在这里而不是
        # `prepare()`，是为了让 L0/L1/L2 与 deref 小结也能看到方法体 —— 它们按 token
        # 跨度算，方法体是 `parse_fn` 收的，晚于这一步就没有跨度了。
        _lower_classes(mod)
        # **deref-only 小结**（`docs/210` §7 那次放宽的原料）：每个函数算一次"首参流进
        # 哪些被调"。**规则定义在 token 流上**（同 L0/L1/L2），所以在这里算 —— 解析器是
        # 唯一同时握着 token 流与函数体跨度的地方。**与档位无关**：它只描述形状，"安全
        # 与否"由跨函数、跨模块的全局不动点定（`_gc_alpha_pass`）。
        for f in mod.funcs + [g for im in mod.impls for g in im.funcs]:
            f.deref = _deref_summary(f, self.toks)
        # 本模块的**词法流留在模块上** —— L0/L1/L2 的分析搬去了 `_gc_alpha_pass`（发射前），
        # 因为那次放宽要一张**跨模块**的安全表，而解析器手上只有本模块。
        mod.toks = self.toks
        # **版次挂在模块上**（`docs/296` §1.1）：`load()` 原先自己设一次，但直接
        # `Parser(...).parse()` 的路径（判据、语言服务）就没有它 —— 而
        # `lifetime` 的默认值随版次走（`core_default`），缺了它 2026.2 会被当成 2026.3。
        mod.profile = self.profile
        # **拖运行期的构造**（`docs/227`）：与 `f.deref` 同一条理由 —— 规则定义在
        # token 流上，解析器是唯一能一次扫全模块的地方（`check()` 里再扫就要第二份实现）。
        mod.rt_sites = _runtime_sites(self.toks, self.profile)
        # **A2 解析到但还不发射的效应构造**（`docs/341`）：`check()` 统一报 E023。
        mod.effect_runtime = list(self.effect_runtime)
        return mod

    def parse_items(self, mod: Module, nested: bool = False) -> None:
        """顶层条目。`nested=True` 是 `register <名字> { … }` 块里那一层：**同一批条目**，
        只是遇到 `}` 就停（收尾那一步归调用方）。

        块里的条目就是**普通条目** —— 它们照常进 `mod.funcs` / `mod.structs` / …，
        于是后面每一趟（符号表、类型检查、发射、L0/L1 分析）都**不必知道 register 存在**。
        声明本身（名字、E024/E025/E026）全部由**词法标签那一趟**给出（`command_label_from_tokens`）
        —— 名字在这里只被**吃掉**，不另存一份（两处存必然漂，自举侧更是只有扫描那一处）。
        """
        while not self.at("eof") and not (nested and self.at("punct", "}")):
            t = self.peek()
            if t.kind != "ident":
                raise LomError(t.line, t.col, f"顶层只允许 use/capability/fn，得到 {t.val!r}")
            is_pub = False
            if t.val == "pub":  # M12
                self.next()
                is_pub = True
                t = self.peek()
                if t.kind != "ident":
                    raise LomError(t.line, t.col, "pub 之后需要一项声明")
            if t.val == "register":  # docs/223 §2 形态 A
                self.next()
                if not self.accept("string"):
                    # 名字：标识符（常用）或字符串字面量（要带 `-` 时用 —— 合法名字的字符集
                    # 是 `[A-Za-z0-9_-]`，而 `-` 不是标识符字符）。
                    self.ident("命令名")
                self.expect("punct", "{", "（`register <名字> { … }`：块里放这条命令的东西）")
                self.parse_items(mod, nested=True)
                self.expect("punct", "}")
            elif t.val == "use":
                self.next()
                # 两种写法并存:
                #   use "loment/examples/bytes.lomt"   路径形式
                #   use bytes                          名字形式 (后缀见 resolve_name)
                nxt = self.peek()
                if nxt.kind == "ident":
                    _nm = self.next()
                    mod.name_imports.append(_nm.val)
                    mod.use_lines.append((_nm.val, t.line))
                else:
                    p = self.expect("string", None, "（.lom 或源文件路径）").val
                    mod.use_lines.append((p, t.line))
                    # **L0 只有 `.lom` 一种后缀**, 别的任何后缀都算 L1 源 —— 后缀不是
                    # 语言的一部分, 只是习惯 (用户 2026-09-16: "Loment 也可以作为其他
                    # 文件名后缀的诞生地")。别把这条改回"等于 .lomt 才算 L1": 那样
                    # `use "x.foo"` 会被当成 L0 去找 .lom 而报"不存在"。
                    if p.endswith(L0_EXT):
                        mod.uses.append(p)
                    else:
                        mod.imports.append(p)
            elif t.val == "capability":
                mod.caps.append(self.parse_capability())
            elif t.val == "struct":
                s = self.parse_struct()
                s.pub = is_pub
                mod.structs.append(s)
            elif t.val == "enum":
                e = self.parse_enum()
                e.pub = is_pub
                mod.enums.append(e)
            elif t.val == "const":
                c = self.parse_const()
                c.pub = is_pub
                mod.consts.append(c)
            elif (t.val == "abstract" and self.class_on
                  and self.peek(1).kind == "ident" and self.peek(1).val == "class"):
                self.next()
                c = self.parse_class(abstract=True)
                c.pub = is_pub
                mod.classes.append(c)
            elif t.val == "class" and self.class_on:
                c = self.parse_class()
                c.pub = is_pub
                mod.classes.append(c)
            elif t.val == "excluded":
                self.next()
                mod.excluded.append(self.expect("string", None, "（出界声明）").val)
            elif t.val == "trait":
                mod.traits.append(self.parse_trait())
            elif t.val == "impl":
                im = self.parse_impl()
                mod.impls.append(im)
                for f in im.funcs:
                    f.name = f"{im.type}_{f.name}"  # 静态派发: 名字按接收者类型混淆
                    mod.funcs.append(f)
            elif t.val in ("command", "foruse"):
                # 语言名声明（`docs/185` §3）。**语法层只收集** —— 与 `choose` 同一条路数。
                # S1 里它唯一的作用是**让词法器消歧**（不带 `let` 的外部块只认声明过的名字）；
                # 真去拉目标语言的编译器是 S2。
                self.next()
                lang = self.expect("ident", None, "（语言名，例如 c / py）").val
                if lang not in mod.ext_langs:
                    mod.ext_langs.append(lang)
            elif (t.val == "let" and self.peek(1).kind == "ident"
                    and self.peek(2).kind == "raw"):
                # `let <语言> { 正文 }`（`docs/185` §3）。词法器已经把 `{…}` 收成**一个**
                # raw token，所以这里看的是 `let` `IDENT` `raw` 三个。
                self.next()
                lang = self.next().val
                r = self.next()
                mod.ext_blocks.append(ExtBlock(lang, r.val, r.line))
            elif t.val in mod.ext_langs and self.peek(1).kind == "raw":
                # 不带 `let` 的写法 —— **只有声明过的语言名走得到这里**（词法器已经按这条
                # 规则决定过要不要收 raw token；这里是同一规则在语法侧的镜像）。
                lang = self.next().val
                r = self.next()
                mod.ext_blocks.append(ExtBlock(lang, r.val, r.line))
            elif t.val == "choose":  # docs/143 §3.2 + docs/175 §3.4: 核心模式
                line = t.line
                self.next()
                w = self.expect("ident", None,
                                "（核心模式的取值：std / no_std / gc_manual / gc_auto / gc_auto_alpha / no_gc）")
                # **记录每个出现位置, 判定放到 check()** —— 与 `extern` 的重名同一条路数:
                # 语法层只收集, 规则集中在一处, 两个实现要对齐的也就只有那一处。
                # 值属于**哪一维**由 `CORE_DIM_OF` 查 —— 加一维不必再动这两行。
                # （非核心的词在 `_apply_switches` 那一趟就被吞掉了, 到不了这里。）
                # ⚠ 只有**核心维的取值**才记进 `chooses`。普通开关（含 LMS 的七个
                # 细开关 `lms_check` … `lms_seed`）在 `_apply_switches` 那一趟就被吞掉了；
                # 直接拿源码跑 parser 的路径（判据里到处都是）会把它送到这里 —— 那是
                # **开关**，不是某一维的取值，跳过而不是崩。
                if w.val in CORE_DIM_OF:
                    mod.chooses[CORE_DIM_OF[w.val]] = w.val
                    mod.choose_lines.append((CORE_DIM_OF[w.val], w.val, line))
                elif w.val in CORE_SLOT_OF:
                    # 维度之后的第二位置（`lspe_aicheck_true`）：**不碰** `chooses`。
                    _slot, _sv = CORE_SLOT_OF[w.val]
                    mod.slots[_slot] = _sv
                    mod.slot_lines.append((_slot, _sv, line))
                elif w.val == "close":
                    # `choose close <名字>`：整个语句都是开关，吃掉名字。
                    if self.peek(0).kind == "ident":
                        nn = self.next()
                        if nn.val in LMS_TOGGLES:
                            mod.lms_writes[nn.val] = False
                elif w.val in LMS_TOGGLES:
                    # 直接读源码的路径（不经 `_apply_switches`）也要看得见显式开关。
                    mod.lms_writes[w.val] = True
                # 其余：`choose <开关名>` —— 只吃掉那一个词。
            elif t.val == "extern":  # docs/173: 外部函数声明
                self.next()
                f = self.parse_fn(extern=True)
                f.pub = is_pub
                mod.externs.append(f)
            elif t.val == "interrupt":  # M33: 中断处理函数
                self.next()
                f = self.parse_fn()
                f.interrupt = True
                f.pub = is_pub
                mod.funcs.append(f)
            elif (t.val == "effect" and self.effects
                    and self.peek(1).kind == "ident"
                    and self.peek(2).kind == "punct" and self.peek(2).val == "{"):
                # `effect NAME { fn op(…) -> T; … }`（`docs/341` 的 A2，语法面）。
                mod.effects.append(self.parse_effect())
            elif t.val == "fn":
                f = self.parse_fn()
                f.pub = is_pub
                mod.funcs.append(f)
            else:
                raise LomError(t.line, t.col, f"未知顶层关键字 {t.val!r}")

    def parse_effect(self) -> EffectDecl:
        """`effect NAME { fn op(p: T, …) -> R [requires CAP]; … }`（`docs/341` §5.1）。

        A2 只收集：声明本身不发射（与 `capability` 同一条路数），行也一样。
        """
        kw = self.expect("ident", "effect")
        name = self.ident("效应名")
        self.expect("punct", "{")
        ops: list[EffectOp] = []
        while not self.at("punct", "}"):
            okw = self.expect("ident", "fn", "（效应体里只允许 fn 操作声明）")
            opname = self.ident("操作名")
            self.expect("punct", "(")
            params: list[tuple[str, str]] = []
            while not self.at("punct", ")"):
                pn = self.ident("参数名")
                self.expect("punct", ":")
                params.append((pn, self.type_name()))
                if not self.accept("punct", ","):
                    break
            self.expect("punct", ")")
            self.expect("punct", "-")
            self.expect("punct", ">")
            if self.at("punct", "(") and self.peek(1).kind == "punct" \
                    and self.peek(1).val == ")":
                self.next()
                self.next()
                ret = "()"
            else:
                ret = self.type_name()
            requires = ""
            if self.accept("ident", "requires"):
                requires = self.ident("能力域名")
            self.expect("punct", ";")
            ops.append(EffectOp(opname, params, ret, requires, okw.line))
        self.expect("punct", "}")
        return EffectDecl(name, ops, kw.line)

    def parse_struct(self) -> Struct:
        kw = self.expect("ident", "struct")
        name = self.ident("结构体名")
        tparams = self.parse_tparams()
        self.expect("punct", "{")
        fields: list[tuple[str, str]] = []
        field_lines: list[int] = []
        while not self.at("punct", "}"):
            # 先把行号取下来再吃 token —— 字段的 `///` 是挂在**名字那一行**上的
            # （`lomdoc` 取注释用；不用 token 之后回推）。
            field_lines.append(self.peek().line)
            fn = self.ident("字段名")
            self.expect("punct", ":")
            fty = self.type_name()
            if self.last_region:
                # 切片字段的标记在类型串里放不下（`Param.region` 是形参专用的），
                # 而设计上字段本来就不带标记：区域由构造处的来源决定（`docs/299` §3.3）。
                raise LomError(kw.line, kw.col,
                               f"结构体 {name} 的字段 {fn} 不能带区域标记"
                               f"（`&{self.last_region} …`）—— 字段的区域由构造处的"
                               f"来源决定（`docs/299` §3.3）")
            fields.append((fn, fty))
            if not self.accept("punct", ","):
                self.accept("punct", ";")
        self.expect("punct", "}")
        return Struct(name, fields, kw.line, False, tparams, field_lines=field_lines)

    def parse_class(self, abstract: bool = False) -> ClassDecl:
        """C0 类骨架（`docs/345` §1.1）：字段 + 方法 + 修饰符；不发射。

        `[abstract] class Name [extends Base] { field: T, [virtual|override] fn … {…}
        abstract fn …; }`。布局、槽位、`override` 校验与 `super` 在 C1/C2。
        """
        kw = self.expect("ident", "class")
        name = self.ident("类名")
        parent = ""
        if self.accept("ident", "extends"):
            parent = self.ident("父类名")
        self.expect("punct", "{")
        fields: list[tuple[str, str, int]] = []
        methods: list[ClassMethod] = []
        while not self.at("punct", "}"):
            modifier = ""
            if (self.peek().kind == "ident"
                    and self.peek().val in ("virtual", "override", "abstract")):
                modifier = self.next().val
                if not (self.peek().kind == "ident" and self.peek().val == "fn"):
                    raise LomError(self.peek().line, self.peek().col,
                                   f"类体里的 {modifier} 之后只允许 fn（`docs/345` §1.1）")
            if self.at("ident", "fn"):
                f = self.parse_fn(sig_only=(modifier == "abstract"))
                methods.append(ClassMethod(f, virtual=(modifier == "virtual"),
                                           override=(modifier == "override"),
                                           abstract=(modifier == "abstract")))
            else:
                if modifier:
                    raise LomError(self.peek().line, self.peek().col,
                                   f"类体里的 {modifier} 之后只允许 fn（`docs/345` §1.1）")
                line = self.peek().line
                fn = self.ident("字段名")
                self.expect("punct", ":")
                fields.append((fn, self.type_name(), line))
                if not self.accept("punct", ","):
                    self.accept("punct", ";")
        self.expect("punct", "}")
        return ClassDecl(name, kw.line, parent, abstract, False, fields, methods)

    def parse_enum(self) -> EnumDecl:
        """L1 枚举: 变体可带单载荷 (v1)。"""
        kw = self.expect("ident", "enum")
        name = self.ident("枚举名")
        tparams = self.parse_tparams()
        self.expect("punct", "{")
        variants: list[str] = []
        payloads: dict[str, str] = {}
        variant_lines: list[int] = []
        while not self.at("punct", "}"):
            variant_lines.append(self.peek().line)
            v = self.ident("变体名")
            variants.append(v)
            if self.accept("punct", "("):
                payloads[v] = self.type_name()
                self.expect("punct", ")")
            if not self.accept("punct", ","):
                self.accept("punct", ";")
        self.expect("punct", "}")
        return EnumDecl(name, variants, kw.line, payloads, False, tparams,
                        variant_lines=variant_lines)

    def parse_trait(self) -> Trait:
        """trait Name { fn m(self, ...) -> R; ... }"""
        kw = self.expect("ident", "trait")
        name = self.ident("trait 名")
        self.expect("punct", "{")
        methods: list[tuple[str, str]] = []
        while not self.at("punct", "}"):
            self.expect("ident", "fn", "（trait 内只允许 fn）")
            mname = self.ident("方法名")
            self.expect("punct", "(")
            self.expect("ident", "self", "（方法第一个参数必须是 self）")
            while not self.at("punct", ")"):
                self.expect("punct", ",")
                if self.at("punct", ")"):
                    break
                self.ident("参数名")
                self.expect("punct", ":")
                self.type_name()
            self.expect("punct", ")")
            self.expect("punct", "-")
            self.expect("punct", ">")
            ret = self.type_name()
            self.expect("punct", ";")
            methods.append((mname, ret))
        self.expect("punct", "}")
        return Trait(name, methods, kw.line)

    def parse_impl(self) -> Impl:
        """impl Trait for Type { fn m(self, ...) -> R { ... } }"""
        kw = self.expect("ident", "impl")
        tr = self.ident("trait 名")
        self.expect("ident", "for")
        ty = self.type_name()
        self.expect("punct", "{")
        funcs: list[Func] = []
        while not self.at("punct", "}"):
            f = self.parse_fn()
            if not f.params or f.params[0].name != "self":
                raise LomError(f.line, 1, f"impl 方法 {f.name} 第一个参数必须是 self")
            f.params[0].name = "__self"
            f.params[0].type = ty  # 接收者类型
            _rename_self(f.body)
            funcs.append(f)
        self.expect("punct", "}")
        return Impl(tr, ty, funcs, kw.line)

    def parse_const(self) -> ConstDecl:
        kw = self.expect("ident", "const")
        name = self.ident("常量名")
        self.expect("punct", ":")
        ty = self.type_name()
        self.expect("punct", "=")
        # `const NAME: str = "…"`（2026.3+，`docs/342`）：字符串常量就是那个字面量。
        # 旧版次照旧只吃整数字面量（沿用原来的解析错）。
        if ty == "str" and self.profile in TUR3_PLUS and self.at("string"):
            val = self.expect("string", None, "（常量值）").val
        else:
            val = self.int_lit()
        self.expect("punct", ";")
        return ConstDecl(name, ty, val, kw.line)

    def parse_shape(self) -> tuple:
        """`[lo..hi]`：`()` 表示该侧无界（`docs/306` §2）。返回 (lo, hi, lo_inf, hi_inf)。"""
        self.expect("punct", "[")
        lo_inf = False
        hi_inf = False
        if self.at("punct", "("):
            self.next()
            self.expect("punct", ")")
            lo_inf, lo = True, 0
        else:
            lo = self.int_lit()
        self.expect("punct", ".")
        self.expect("punct", ".")
        if self.at("punct", "("):
            self.next()
            self.expect("punct", ")")
            hi_inf, hi = True, 0
        else:
            hi = self.int_lit()
        self.expect("punct", "]")
        return lo, hi, lo_inf, hi_inf

    def parse_law_tail(self) -> tuple:
        """可选的时律 / 极性尾巴词（`docs/306` §3、§5）。返回 (kind, param)。"""
        kind = "regular"
        param = 0
        if self.peek().kind == "ident" and self.peek().val in CAP_KIND_ID:
            kind = self.next().val
            if kind in CAP_PARAM_KINDS:
                self.expect("punct", "(")
                param = self.int_lit()
                self.expect("punct", ")")
        return kind, param

    def parse_capability(self) -> Capability:
        kw = self.expect("ident", "capability")
        name = self.ident("能力名")
        self.expect("punct", ":")
        space = self.ident("能力空间")
        lo, hi, lo_inf, hi_inf = self.parse_shape()
        kind, param = self.parse_law_tail()
        revocable = bool(self.accept("ident", "revocable"))
        return Capability(name, space, lo, hi, revocable, kw.line, kind, param, lo_inf, hi_inf)

    def _at_domain_block(self) -> bool:
        """`domain` 是**上下文关键字**：只有 `domain NAME : SPACE[` / `domain SPACE[`
        才是块。别处的 `domain`（比如 `sock_new(domain: u64, …)`）照旧是普通名字。"""
        a, b, c, d = self.peek(1), self.peek(2), self.peek(3), self.peek(4)
        if a.kind == "ident" and b.val == ":" and c.kind == "ident" and d.val == "[":
            return True
        # `docs/318`：区域形状 —— `domain V : borrow(xs)` / `domain borrow_mut(xs)`。
        # 只认 `borrow` / `borrow_mut` 这两个名字（`domain(...)` 仍可以是普通调用）。
        if a.kind == "ident" and b.val == ":" and c.kind == "ident" and d.val == "(":
            return c.val in _REGION_SHAPES
        # `domain e : epoch { … }`（期 3）：不带括号的那种 —— 形状是"本块"。
        if a.kind == "ident" and b.val == ":" and c.val == "epoch" and d.val == "{":
            return True
        if a.kind == "ident" and b.val == "(" and a.val in _REGION_SHAPES:
            return True
        return a.kind == "ident" and b.val == "["

    def _at_domain_loop(self) -> bool:
        """`domain:for …`（`docs/315`）—— `domain` 后面紧跟 `:` 再紧跟 `for`。

        与 `_at_domain_block` 一样是**上下文**判定：`domain` 本身不进关键字表，
        `sock_new(domain: u64, …)` 照旧编得过。"""
        a, b = self.peek(1), self.peek(2)
        return (a.kind == "punct" and a.val == ":" and b.kind == "ident"
                and b.val == "for")

    def _dom_named(self, kw, name: str):
        for d in reversed(self.dom_stack):
            if d.name == name:
                return d
        raise LomError(kw.line, 1,
                       f"`domain:for` 的域名 {name} 不在作用域里（块名只在它的 {{}} 内可见）")

    def parse_domain_for(self):
        """`domain:for VAR[, VAR]* [in NAME[, NAME]*] [step N] { … }`（`docs/315` §2）。

        反糖成普通的 `while`：`let VAR: u32 = lo; while VAR <= hi { guard NAME(VAR); …;
        VAR = VAR + N; }`。`step -N` 反向（从 hi 走到 lo）。多个「变量, 域」是**横向并行**
        （`docs/315` §4.2）：跨度必须相同，一轮里每个域各判一次。

        反糖带来三件事，都不用下游知道这是新语法：

        - 守卫落在**循环头**（一轮一次），体内的同位置下标不再挂自动守卫
          （`While.proven`，`_resolve_domains` 据此跳过）；
        - 回边由 `While` 自己的发射路径处理，自动 tick 因此**一条都不少**；
        - 检查器、IR、Rust 后端、token 扫描的那些趟都不必认识 `domain:for`。

        只收**有限、可顺序遍历**的域：无界形状（`[()..hi]` / `[lo..()]`）与
        `danger` 极性没有"第一个位置"，`subject` / `witnessed` / `flow` 还要第二个实参
        —— 这五类都在这里拒。
        """
        kw = self.expect("ident", "domain")
        self.expect("punct", ":")
        self.expect("ident", "for")
        vars_ = [self.ident("循环变量")]
        while self.accept("punct", ","):
            vars_.append(self.ident("循环变量"))
        doms = []
        if self.accept("ident", "in"):
            doms.append(self._dom_named(kw, self.ident("域名")))
            while self.accept("punct", ","):
                doms.append(self._dom_named(kw, self.ident("域名")))
        else:
            if not self.dom_stack:
                raise LomError(kw.line, 1,
                               "`domain:for` 要么写在 `domain` 块里，要么写成 `domain:for i in 名字`")
            doms = [self.dom_stack[-1]]
        if len(doms) != len(vars_):
            raise LomError(kw.line, 1,
                           f"`domain:for` 有 {len(vars_)} 个变量、{len(doms)} 个域 —— "
                           "并行的变量与域必须一一对应")
        if len(set(vars_)) != len(vars_):
            raise LomError(kw.line, 1, "`domain:for` 的循环变量重名了")
        step = 1
        reverse = False
        if self.accept("ident", "step"):
            if self.accept("punct", "-"):
                reverse = True            # 反向：从 hi 走到 lo
            step = self.int_lit()
            if step <= 0:
                raise LomError(kw.line, 1, "`domain:for` 的步长必须大于 0（反向写成 `step -N`）")
            if reverse:
                step = -step
        for d in doms:
            if d.lo_inf or d.hi_inf:
                raise LomError(kw.line, 1,
                               "`domain:for` 只能遍历有限形状 —— 无界的那一侧没有终点")
            if d.kind == "danger":
                raise LomError(kw.line, 1,
                               "`domain:for` 不能遍历危险域 —— 它补集的那一部分没有顺序")
            if d.kind in ("subject", "witnessed", "flow"):
                raise LomError(kw.line, 1,
                               f"`domain:for` 不能在 {CAP_KIND_NAME[CAP_KIND_ID[d.kind]]} 域上跑"
                               " —— 它的判决还要第二个实参")
            if d.lo > d.hi:
                # `docs/315` §7：空区间不跑，但"一次都不跑"几乎总是把形状写反了 ——
                # 在写得出来的地方报，别留给运行期表现成"循环体没生效"。
                raise LomError(kw.line, 1,
                               f"`domain:for` 的域 {d.name or '形状'} 是空区间"
                               f"（{d.lo} > {d.hi}）—— 它一次都不会跑")
        if len(doms) > 1:
            spans = {d.hi - d.lo for d in doms}
            if len(spans) != 1:
                raise LomError(kw.line, 1,
                               "并行的几个域跨度不一致 —— 一轮里每个位置都要对得上")
        body_at = self.i + 1              # '{' 之后 —— 与普通循环同一个起点
        self.loop_depth += 1
        try:
            body = self.parse_block()
        finally:
            self.loop_depth -= 1
        heads = [Guard(d.name, Ident(v, kw.line), kw.line) for v, d in zip(vars_, doms)]
        for h in heads:
            h.synthetic = True
        first = doms[0]
        cond = Bin(">=" if reverse else "<=",
                   Ident(vars_[0], kw.line),
                   IntLit(first.lo if reverse else first.hi, kw.line), kw.line)
        w = While(cond, heads + body, kw.line)
        w.step = [Assign(Ident(v, kw.line),
                         Bin("+", Ident(v, kw.line), IntLit(step, kw.line), kw.line),
                         kw.line) for v in vars_]
        # 名字也要记：`in NAME` 点到**外层**域时，体内同空间的下标**不能**免卫士
        # （最内层域可能更窄 —— 见 `_resolve_domains` 的比对）。
        w.proven = tuple((v, d.space, d.name) for v, d in zip(vars_, doms))
        w.tok_at, w.tok_end = body_at, self.i - 1
        # 变量取 **u32**：域的判决口 `@__loment_guard2` 收的是 i64，而守卫发射走的是
        # `zext i32 … to i64`（与所有显式 `guard` 同一条路）。用 u64 会发出一条
        # `zext i32 %i64值` —— 非法 IR，两侧都过不了 clang。
        lets = [Let(v, "u32", IntLit(d.hi if reverse else d.lo, kw.line), kw.line)
                for v, d in zip(vars_, doms)]
        return lets + [w]

    def parse_domain_block(self) -> "DomainBlock":
        """`domain [NAME :] SPACE[lo..hi] [law]? { … }`（`docs/313` §2）。"""
        kw = self.expect("ident", "domain")
        name = ""
        if (self.peek().kind == "ident" and self.peek(1).kind == "punct"
                and self.peek(1).val == ":"):
            name = self.next().val
            self.next()
        # **区域形状**（`docs/318`）：期 1 的 `borrow(xs)` / `borrow_mut(xs)`，
        # 期 2 的 `window(xs, LO, N)` / `split(xs, LO, N)` / `cursor(xs)`，
        # 期 3 的 `loan(x)` / `session(x)` / `seal(x)`；`epoch` 不带括号，单独认。
        # 形状是区域，不是位置 —— lo/hi 不参与判断，时律固定成 `regular`。
        if self.at("ident") and self.peek().val == "epoch" and self.peek(1).val == "{":
            self.next()
            if not name:
                self.dom_seq += 1
                name = f"__dom${self.dom_seq}"
            blk = DomainBlock(name, "epoch", 0, 0, False, False, "regular", 0, False, [],
                              kw.line, dom_mode="epoch")
            self.dom_stack.append(blk)
            try:
                blk.body = self.parse_block()
            finally:
                self.dom_stack.pop()
            return blk
        if (self.at("ident") and self.peek().val in _REGION_SHAPES
                and self.peek(1).val == "("):
            mode = self.next().val
            self.expect("punct", "(")
            src = self.ident("被借用的名字")
            wlo = wn = 0
            if mode in ("window", "split"):
                # 期 2 只收**编译期字面量**：动态界要运行期检查，那是期 3。
                self.expect("punct", ",")
                wlo = self.int_lit()
                self.expect("punct", ",")
                wn = self.int_lit()
                if wn <= 0:
                    raise LomError(kw.line, 1,
                                   f"`{mode}` 的宽度必须是正的编译期整数（得到 {wn}）")
            self.expect("punct", ")")
            if not name:
                self.dom_seq += 1
                name = f"__dom${self.dom_seq}"
            dom_mode = "" if mode in ("borrow", "borrow_mut") else mode
            blk = DomainBlock(name, mode, 0, 0, False, False, "regular", 0, False, [],
                              kw.line, borrow_src=src,
                              borrow_mut=(mode == "borrow_mut"),
                              dom_mode=dom_mode, win_lo=wlo, win_n=wn)
            self.dom_stack.append(blk)
            try:
                blk.body = self.parse_block()
            finally:
                self.dom_stack.pop()
            return blk
        space = self.ident("空间名")
        lo, hi, lo_inf, hi_inf = self.parse_shape()
        kind, param = self.parse_law_tail()
        revocable = bool(self.accept("ident", "revocable"))
        child_of = ""
        if self.accept("ident", "child_of"):
            child_of = self.ident("父域名")
        if not name:
            # 匿名块也要能被 `domain:for` 点到 —— 给它一个用户写不出来的名字
            # （`$` 不在标识符字符集里）。名字不进 IR，两个实现的编号各走各的。
            self.dom_seq += 1
            name = f"__dom${self.dom_seq}"
        blk = DomainBlock(name, space, lo, hi, lo_inf, hi_inf, kind, param,
                          revocable, [], kw.line, child_of=child_of)
        if child_of:
            par = next((d for d in reversed(self.dom_stack) if d.name == child_of), None)
            if par is None:
                raise LomError(kw.line, 1,
                               f"`child_of {child_of}` 的父域不在外层作用域里 —— "
                               "树边只能连到一个**正在包围它**的域")
            if par.space != space:
                raise LomError(kw.line, 1,
                               f"`child_of` 的父子必须同一空间（{par.space} vs {space}）")
            if ((not par.lo_inf and lo < par.lo) or (not par.hi_inf and hi > par.hi)
                    or (lo_inf and not par.lo_inf) or (hi_inf and not par.hi_inf)):
                raise LomError(kw.line, 1,
                               "`child_of` 的子域形状必须在父域之内（C1）")
        self.dom_stack.append(blk)
        try:
            blk.body = self.parse_block()
        finally:
            self.dom_stack.pop()
        return blk

    def parse_fn(self, extern: bool = False, sig_only: bool = False) -> Func:
        kw = self.expect("ident", "fn")
        name = self.ident("函数名")
        tparams: list[str] = []
        if self.at("punct", "<"):  # M6: 泛型参数
            self.next()
            while not self.at("punct", ">"):
                tparams.append(self.ident("类型参数"))
                if not self.accept("punct", ","):
                    break
            self.expect("punct", ">")
        self.expect("punct", "(")
        params: list[Param] = []
        while not self.at("punct", ")"):
            pn = self.ident("参数名")
            if pn == "self" and not self.at("punct", ":"):
                params.append(Param("self", ""))  # 类型由 impl 填 (M8)
            else:
                self.expect("punct", ":")
                pty = self.type_name()
                pregion = self.last_region      # 切片借用上的 `&a [T]`（`docs/299` §3.3）
                pspace = ""
                if self.accept("ident", "in"):
                    pspace = self.ident("空间名")
                params.append(Param(pn, pty, pspace, pregion))
            if not self.accept("punct", ","):
                break
        self.expect("punct", ")")
        # M16: 无返回类型 = ()。**外部函数没有函数体**, 所以"后面是 `;`"同样表示无返回 ——
        # 只认 `{` 的话 `extern fn f(p: ptr);` 会被当成"缺了 `->`"而报错。
        ret_region = ""
        if self.at("punct", "{") or (extern and self.at("punct", ";")):
            ret = "()"
        else:
            self.expect("punct", "-")
            self.expect("punct", ">")
            ret = self.type_name()
            ret_region = self.last_region   # `-> &a [u32]` 的标记（类型串里放不下）
        # `effects A, B`（`docs/341` §5.2）：A2 只把它记在函数上，发射器不看它。
        row = None
        if self.effects and self.at("ident", "effects"):
            self.next()
            row = []
            while self.peek().kind == "ident":
                nm = self.ident("效应名")
                if nm not in row:
                    row.append(nm)
                if not self.accept("punct", ","):
                    break
            if not row:
                raise LomError(self.peek().line, self.peek().col,
                               f"期望 效应名（`effects` 后面至少要写一个），"
                               f"得到 {self.peek().val!r}")
        if extern or sig_only:
            # 外部函数**没有函数体**, 末尾是分号 (docs/143 §3.1)。泛型参数对它也说不通 ——
            # 单态化要靠看得到源码, 而 extern 的定义根本不在手上。
            if extern and tparams:
                raise LomError(kw.line, kw.col, f"外部函数 {name} 不能带类型参数")
            self.expect("punct", ";", "（声明末尾要分号）")
            f = Func(name, params, ret, [], kw.line, False, tparams)
            f.extern = extern
            f.effects = row
            f.ret_region = ret_region
            return f
        body_at = self.i + 1          # '{' 之后 —— 与自举侧 find_body 同一个起点
        body = self.parse_block()
        f = Func(name, params, ret, body, kw.line, False, tparams)
        f.effects = row
        f.ret_region = ret_region
        f.tok_at, f.tok_end = body_at, self.i - 1   # '}' 的下标（不含）
        return f

    def deeper(self) -> None:
        """进一层嵌套。**超了在这里报出来** —— 不让 Python / C 的栈去当那道闸（`#44`）。"""
        self.depth += 1
        if self.depth > MAX_NEST:
            t = self.peek()
            raise LomError(t.line, t.col,
                           f"嵌套超过 {MAX_NEST} 层 —— 编译器是递归下降的，再深就要把栈"
                           f"用穿了（自举那一边直接段错误，不是诊断）。把中间那几层提成"
                           f"函数，或把这段拆开")

    def _append_stmt(self, out: list, s) -> None:
        # `lspe pass "r" { … }` 是**纯审计标注**：块内的语句照常检查、照常发射，
        # 所以解析时直接并把它们接进外层语句表（语言没有块作用域）。
        if isinstance(s, list):
            out.extend(s)
        else:
            out.append(s)

    def parse_block(self) -> list:
        self.deeper()
        try:
            self.expect("punct", "{")
            out = []
            while not self.at("punct", "}"):
                self._append_stmt(out, self.parse_stmt())
            self.expect("punct", "}")
            return out
        finally:
            self.depth -= 1

    def parse_block_node(self, kind: str = "") -> "Block":
        """`{ … }` -> `Block`，带上与 `If.then_at/then_end` 同一约定的 token 跨度。"""
        t = self.peek()
        at = self.i + 1
        body = self.parse_block()
        return Block(body, t.line, kind, at, self.i - 1)

    def _if_chain(self, line: int):
        """`if` 头已经吃掉：条件 + 块 + 可选的 `else` 链（含 Tur 2 的隐式 elif）。"""
        self.no_struct += 1
        cond = self.parse_expr()
        self.no_struct -= 1
        then_at = self.i + 1              # '{' 之后 —— 与自举侧同一个起点
        then = self.parse_block()
        then_end = self.i - 1             # '}' 的下标（不含）
        otherwise = []
        else_at = 0
        else_end = 0
        if self.at("ident", "else"):
            et = self.next()
            if self.at("ident", "if"):  # else if 链
                # **不给跨度**：`else if` 是一条**语句**（`otherwise = [If(...)]`），
                # 它自己那两支的跨度由它自己的解析填 —— 在这里再包一层，自举侧那一份
                # 就对不上（它走的是 `stmt()` 递归，没有对应的一层）⇒ 逐字节判据会红。
                otherwise = []
                self._append_stmt(otherwise, self.parse_stmt())
            elif self.profile in TUR2_PLUS and not self.at("punct", "{"):
                # `elif` 被前门抹成 `else`（`docs/296` §2.1）：这里补上隐式的 `if`。
                # 与 `else if` 同形：它是一条语句，跨度由它自己的解析填。
                otherwise = []
                self._append_stmt(otherwise, self._if_chain(et.line))
            else:
                else_at = self.i + 1
                otherwise = self.parse_block()
                else_end = self.i - 1
        s = If(cond, then, otherwise, line)
        s.then_at, s.then_end = then_at, then_end
        s.else_at, s.else_end = else_at, else_end
        return s

    def parse_stmt(self):
        t = self.peek()
        if t.val == "{" and self.profile in BLOCK_SCOPE_EDITIONS:
            # `tur2027.1Alpha`（`docs/353` §2）：独立块语句。旧版次里这里是解析错
            # （#44：`期望表达式，得到 '{'`），所以只有 alpha 收它。
            return self.parse_block_node()
        if t.val == "lspe" and self.peek(1).kind == "ident" and self.peek(1).val == "pass":
            self.next()
            self.next()
            reason = self.peek()
            if reason.kind != "string" or not reason.val.strip():
                raise LomError(reason.line, reason.col,
                               "`lspe pass` 必须写明理由（E038）")
            self.next()
            if self.profile in BLOCK_SCOPE_EDITIONS:
                return self.parse_block_node("lspe_pass")
            return self.parse_block()
        if t.val == "guard":  # P4: 能力域守卫
            self.next()
            cap = self.ident("能力名")
            self.expect("punct", "(")
            e = self.parse_expr()
            aux = None
            if self.accept("punct", ","):  # 语境类（docs/307）：第二个实参
                aux = self.parse_expr()
            self.expect("punct", ")")
            self.expect("punct", ";")
            return Guard(cap, e, t.line, aux=aux)
        if t.val == "solid" and self.peek(1).kind == "ident"                 and self.peek(2).val == ":":
            # `solid NAME : A, B, …;`（`docs/315` §5.2）—— 上下文体关键字。
            kw = self.next()
            name = self.ident("体的名字")
            self.expect("punct", ":")
            members = [self.ident("域名")]
            while self.accept("punct", ","):
                members.append(self.ident("域名"))
            self.expect("punct", ";")
            return Solid([name] + members, kw.line)
        if t.val in ("couple", "mutex", "sibling") and self.peek(1).kind == "ident"                 and self.peek(2).val in (",", ";"):
            # 上下文关键字（`docs/315` §5 / §4.2）：`couple A, B;` / `mutex A, B;` /
            # `sibling A, B;`。单独一个同名变量照旧是普通名字。
            kw = self.next()
            names = [self.ident("域名")]
            while self.accept("punct", ","):
                names.append(self.ident("域名"))
            self.expect("punct", ";")
            if kw.val == "sibling":
                if len(names) < 2:
                    raise LomError(kw.line, 1,
                                   "`sibling` 至少要两个域 —— 兄弟边是**两个**同层域之间的关系")
                return Sibling(names, kw.line)
            return (Couple(names, kw.line) if kw.val == "couple"
                    else Mutex(names, kw.line))
        if t.val == "domain" and self._at_domain_loop():  # docs/315：域循环
            return self.parse_domain_for()
        if t.val == "domain" and self._at_domain_block():  # docs/313 §2：块级域
            return self.parse_domain_block()
        if t.val == "tick":
            self.next()
            self.expect("punct", ";")
            return Tick(t.line)
        if t.val == "quality":  # docs/306 §5.2 第 7 条：自适应域的质量
            self.next()
            cap = self.ident("能力名")
            self.expect("punct", "=")
            e = self.parse_expr()
            self.expect("punct", ";")
            return Quality(cap, e, t.line)
        if t.val == "discharge":  # docs/307 §5：结清 reachable 义务
            self.next()
            cap = self.ident("能力名")
            self.expect("punct", "(")
            e = self.parse_expr()
            self.expect("punct", ")")
            self.expect("punct", ";")
            return Discharge(cap, e, t.line)
        if t.val == "retire":  # docs/320 S1：对象代翻页
            self.next()
            cap = self.ident("能力名")
            self.expect("punct", "(")
            e = self.parse_expr()
            self.expect("punct", ")")
            self.expect("punct", ";")
            return Retire(cap, e, t.line)
        if (t.val == "revoke" and self.peek(1).kind == "ident"  # docs/306 §6.1 C2
                and (self.peek(2).val == ";" or self.peek(2).val == "(")):
            # `revoke NAME;` / `revoke NAME(x);`。**上下文关键字**：只有这种形状才是
            # 撤销，`name, revoke = 1;` 里的 `revoke` 仍是普通标识符。
            self.next()
            cap = self.ident("域名")
            idx = None
            if self.accept("punct", "("):
                idx = self.parse_expr()
                self.expect("punct", ")")
            self.expect("punct", ";")
            return Revoke(cap, idx, t.line)
        if t.val == "let":
            self.next()
            name = self.ident("变量名")
            _c = self.peek()
            # `let x := e;`（`docs/347`）：类型推断的另一种拼法，与 `let x: auto = e;`
            # 同义。**要求 `:` 与 `=` 紧挨着**（相邻判定，中间夹空白不算）—— 否则
            # `let x: = e` 会被悄悄读成推断，而它本该是"`: ` 后面缺类型"的错。
            # 旧版次里 `:=` 不是一条读法：`:` 后面缺类型，解析错。
            _shorthand = (
                self.profile in TUR3_PLUS
                and _c.kind == "punct" and _c.val == ":"
                and self.peek(1).kind == "punct" and self.peek(1).val == "="
                and self.peek(1).off == _c.off + _c.len
            )
            if _shorthand:
                self.next()          # `:`
                self.next()          # `=`
                ty = "auto"
            else:
                self.expect("punct", ":")
                ty = self.type_name()
            space = ""
            if self.accept("ident", "in"):  # docs/313 §2：值的空间标签
                space = self.ident("空间名")
            if not _shorthand:
                if self.accept("punct", ";"):  # M9: 未初始化声明
                    return Let(name, ty, None, t.line, space)
                self.expect("punct", "=")
            # 2026.3 的 `if` 表达式只在这一格开口（`docs/335`）；解析完再确认它
            # **就是**初值本身，而不是藏在别的表达式里 —— 藏在里面反糖不了。
            self.allow_ifexpr += 1
            self.allow_matchexpr += 1
            try:
                e = self._fallback_rhs(self.parse_expr(), t.line)
            finally:
                self.allow_ifexpr -= 1
                self.allow_matchexpr -= 1
            if ty == "auto" and isinstance(e, (IfExpr, MatchExpr)):
                # `auto` 的推断在检查期做，而 `if` / `match` 表达式在**装载期**就被
                # 反糖成"先声明、两支各自赋值" —— `let x: auto;` 反糖之后没有可赋的
                # 类型。所以这一格在解析期就拒，不等到检查期（`docs/347`）。
                raise LomError(t.line, 1,
                               "`auto` 不能接 `if` / `match` 表达式 —— 初值先写显式类型")
            if not isinstance(e, (IfExpr, MatchExpr)) and _contains_ifexpr(e):
                raise LomError(t.line, 1,
                               "`if` 表达式 v1 只能作 `let` 的整个初值，不能嵌在别的"
                               "表达式里（docs/335）")
            if not isinstance(e, (IfExpr, MatchExpr)) and _contains_node(e, MatchExpr):
                raise LomError(t.line, 1,
                               "`match` 表达式 v1 只能作 `let` 的整个初值，不能嵌在别的"
                               "表达式里（docs/336）")
            self.expect("punct", ";")
            return Let(name, ty, e, t.line, space)
        if t.val == "if":
            self.next()
            if self.at("ident", "let"):  # M10: if let 语法糖 -> match
                self.next()
                en = self.ident("枚举名")
                self.expect("punct", ":")
                self.expect("punct", ":")
                vn = self.ident("变体名")
                bind = None
                if self.accept("punct", "("):
                    bind = self.ident("绑定名")
                    self.expect("punct", ")")
                self.expect("punct", "=")
                self.no_struct += 1
                subj = self.parse_expr()
                self.no_struct -= 1
                then = self.parse_block()
                otherwise = []
                if self.at("ident", "else"):
                    self.next()
                    otherwise = self.parse_block()
                return Match(subj, [(EnumPath(en, vn, t.line, bind), then), (None, otherwise)], t.line)
            return self._if_chain(t.line)
        if t.val == "while":
            self.next()
            self.no_struct += 1
            cond = self.parse_expr()
            self.no_struct -= 1
            at = self.i + 1                  # '{' 之后 —— 与自举侧同一个起点
            self.loop_depth += 1
            try:
                body = self.parse_block()
            finally:
                self.loop_depth -= 1
            w = While(cond, body, t.line)
            w.tok_at, w.tok_end = at, self.i - 1
            return w
        if t.val == "for":
            self.next()
            var = self.ident("循环变量")
            idx: str | None = None
            if self.profile in TUR3_PLUS and self.at("punct", ","):
                # Tur 2026.3：`for i, x in xs`（`docs/332` §5 第 2 项）。
                self.next()
                idx = var
                var = self.ident("循环变量")
            self.expect("ident", "in")
            # Tur 2：`for x in xs {`（具名数组/切片）。只看一眼就够了 —— 区间是
            # `for i in lo..hi`，`in` 后面紧跟一个 ident、再紧跟 `{` 才可能是 for-in。
            if (self.profile in TUR2_PLUS and self.at("ident")
                    and self.peek(1).kind == "punct" and self.peek(1).val == "{"):
                src = self.next().val
                at = self.i + 1
                self.loop_depth += 1
                try:
                    body = self.parse_block()
                finally:
                    self.loop_depth -= 1
                fe = ForEach(var, src, body, t.line, idx=idx)
                fe.tok_at, fe.tok_end = at, self.i - 1
                return fe
            self.no_struct += 1
            lo = self.parse_expr()
            # Tur 2026.3：`for x in <call> {` —— 源是一段表达式，不再是具名变量
            # （`docs/334`）。v1 只收调用，因为自举侧只有调用能拿到返回类型 token。
            if self.profile in TUR3_PLUS and self.at("punct", "{"):
                self.no_struct -= 1
                at = self.i + 1
                self.loop_depth += 1
                try:
                    body = self.parse_block()
                finally:
                    self.loop_depth -= 1
                fe = ForEach(var, "", body, t.line, idx=idx, src_expr=lo)
                fe.tok_at, fe.tok_end = at, self.i - 1
                return fe
            self.expect("punct", ".")
            self.expect("punct", ".")
            hi = self.parse_expr()
            self.no_struct -= 1
            at = self.i + 1                  # '{' 之后
            self.loop_depth += 1
            try:
                body = self.parse_block()
            finally:
                self.loop_depth -= 1
            fl = For(var, lo, hi, body, t.line)
            fl.tok_at, fl.tok_end = at, self.i - 1
            return fl
        if t.val == "match":
            self.next()
            self.no_struct += 1
            subj = self.parse_expr()
            self.no_struct -= 1
            self.expect("punct", "{")
            arms = []
            while not self.at("punct", "}"):
                pat = self.parse_pattern(t.line)
                self.expect("punct", "=")
                self.expect("punct", ">")
                arms.append((pat, self.parse_block()))
            self.expect("punct", "}")
            return Match(subj, arms, t.line)
        if t.val == "return":
            self.next()
            if self.profile in TUR2_PLUS and self.at("punct", ";"):
                # 裸 `return;`（`docs/296` §2.6）：只在没有返回类型的函数里成立，由检查器判。
                self.next()
                return Return(None, t.line)
            e = self.parse_expr()
            self.expect("punct", ";")
            return Return(e, t.line)
        if t.val == "defer" and self.profile in TUR2_PLUS:
            # `defer f(a, b);`（`docs/296` §2.3）。v1 只收**函数调用** —— 参数在声明处
            # 求值、调用在块出口重放，所以它必须是一条调用（而不是任意语句）。
            self.next()
            e = self.parse_expr()
            self.expect("punct", ";")
            if not isinstance(e, Call):
                raise LomError(t.line, t.col,
                               "defer 只收函数调用（`defer f(a, b);`）—— docs/296 s2.3")
            return Defer(e, t.line)
        if t.val == "lgc" and self.profile in TUR3_PLUS:
            # GC 的时间控制（`docs/309`）。只在新开的 2026.3 里是关键字 —— 旧版次里
            # `lgc` 仍是普通标识符（`lgc end;` 会照旧报"未声明的变量"）。
            self.next()
            if not self.at("ident"):
                raise LomError(t.line, t.col, "`lgc` 后面要跟 `start` 或 `end`")
            act = self.next()
            if act.val == "end":
                if self.accept("punct", "("):
                    raise LomError(act.line, act.col,
                                   "`lgc end` 不接受时长 —— 它是暂停。"
                                   "要短暂暂停写 `lgc end { … }`；要限时收集写 "
                                   "`lgc start(10ms) { … }`（docs/309）")
                if self.at("punct", "{"):
                    if self.profile in BLOCK_SCOPE_EDITIONS:
                        return [Lgc("off_begin", None, t.line),
                                self.parse_block_node("lgc"), Lgc("close", None, t.line)]
                    body = self.parse_block()
                    return [Lgc("off_begin", None, t.line), *body,
                            Lgc("close", None, t.line)]
                self.expect("punct", ";")
                return Lgc("pause", None, t.line)
            if act.val != "start":
                raise LomError(act.line, act.col,
                               "`lgc` 只认 `start` 与 `end`（docs/309）")
            budget = None
            if self.accept("punct", "("):
                budget = self._parse_lgc_budget()
                self.expect("punct", ")")
            if self.at("punct", "{"):
                if self.profile in BLOCK_SCOPE_EDITIONS:
                    return [Lgc("begin", budget, t.line),
                            self.parse_block_node("lgc"), Lgc("close", None, t.line)]
                body = self.parse_block()
                return [Lgc("begin", budget, t.line), *body,
                        Lgc("close", None, t.line)]
            self.expect("punct", ";")
            if budget is not None:
                raise LomError(t.line, t.col,
                               "带预算的 `lgc start(… )` 必须带块："
                               "`lgc start(10ms) { … }`（docs/309）")
            return Lgc("resume", None, t.line)
        if t.val in ("break", "continue") and self.profile in TUR2_PLUS:
            # Tur 2 的循环控制（`docs/296` §2.5）；Tur 1 里它们是普通标识符，照旧报
            # "未声明的变量"。
            self.next()
            self.expect("punct", ";")
            if self.loop_depth == 0:
                raise LomError(t.line, t.col,
                               f"`{t.val}` can only be used inside a loop (docs/296 s2.5)")
            return Break(t.line) if t.val == "break" else Continue(t.line)
        # 表达式语句或赋值 (左值: 标识符 / 下标)
        e = self.parse_expr()
        if self.at("punct", "="):
            self.next()
            rhs = self._fallback_rhs(self.parse_expr(), t.line)
            self.expect("punct", ";")
            return Assign(e, rhs, t.line)
        if self.allow_tail_expr > 0 and self.at("punct", "}"):
            return ExprStmt(e, t.line)
        self.expect("punct", ";")
        return ExprStmt(e, t.line)

    def _parse_lgc_budget(self):
        """`lgc start( … )` 的预算：**编译期**整数字面量 + 单位（ns/us/ms/s/m）。

        只收字面量是 v1 的边界：两个实现都要在**不看运行期**的地方判它，而
        `lgc start(some_u64) { … }` 需要一套两边一致的类型推断。字面量够表达
        "这一帧最多收 2ms" 这类用法；要变量预算，等预算值真的来自运行期时再加。
        """
        if self.at("number"):
            n = self.next()
            mult = 1
            if (self.at("ident") and self.peek(0).val in LGC_UNITS):
                mult = LGC_UNITS[self.next().val]
            else:
                # 裸数字按**纳秒**收（`lgc start(500000)`）。
                mult = 1
            val = _int_lit(n.val) * mult
            if val > 0xFFFFFFFFFFFFFFFF:
                raise LomError(n.line, n.col,
                               f"`lgc` 的时长 `{n.val}` 超出 u64 纳秒")
            return IntLit(val, n.line)
        raise LomError(self.peek().line, self.peek().col,
                       "`lgc` 的预算要一个编译期时长（`10ms` / `500us` / `1s`）")

    def _fallback_rhs(self, e, line: int):
        """Tur 2 的 `x orelse d` / `x catch d`（`docs/296` §2.4）：只认**紧跟**的那一个词。"""
        if self.profile not in TUR2_PLUS or not self.at("ident"):
            return e
        kind = self.peek(0).val
        if kind not in ("orelse", "catch"):
            return e
        self.next()
        if kind == "catch" and self.profile in TUR3_PLUS:
            # `docs/343`：`x catch return`（把错误原样返回）与 `x catch |e| { 表达式 }`
            # （看一眼错误载荷再给兜底值）。两条都只在 `let` / 赋值右侧成立（同上）。
            if self.at("ident", "return"):
                self.next()
                return Fallback(e, None, "catch_return", line)
            if self.at("punct", "|"):
                self.next()
                bind = self.ident("错误绑定名")
                self.expect("punct", "|")
                self.expect("punct", "{")
                self.no_struct += 1
                body = self.parse_expr()
                self.no_struct -= 1
                self.expect("punct", "}")
                return Fallback(e, body, "catch_block", line, bind=bind)
        return Fallback(e, self.parse_expr(), kind, line)

    # -- 表达式 (优先级爬升)
    def parse_expr(self, min_prec: int = 0):
        # 表达式也递归（括号 / 一元前缀 / 后缀调用），**同一个计数** ——
        # `((((…))))` 与 `if` 套 400 层是同一件事（`#44`）。
        self.deeper()
        try:
            return self._parse_expr(min_prec)
        finally:
            self.depth -= 1

    def _parse_expr(self, min_prec: int = 0):
        left = self.parse_unary()
        while True:
            t = self.peek()
            # `as` 在**一元之后、二元之前**消费（#2116）。原来 parse_postfix 把 `as`
            # 吸进一元操作数的后缀里，于是 `*r as u64` 被解析成 `*(r as u64)`：
            # cast 的右值拿去解引用、借用的结果拿去 cast，报出两条假错。自举侧
            # （checker 按 token 区间判 `as` 在最外层）与 Rust 都是 `(*r) as u64`。
            # 消费之后仍接 parse_postfix：`.f` / `[i]` / `?` 照旧比 `as` 结合得紧。
            if t.kind == "ident" and t.val == "as":
                if PRECEDENCE["as"] < min_prec:
                    break
                self.next()
                left = self.parse_postfix(Cast(left, self.type_name(), t.line))
                continue
            if t.kind != "punct":
                break
            op = t.val
            nxt = self.peek(1)
            if nxt.kind == "punct" and nxt.val == "=" and t.val in ("=", "!", "<", ">"):
                op = t.val + "="
            elif nxt.kind == "punct" and nxt.val == t.val and t.val in ("&", "|", "<", ">"):
                op = t.val * 2
            if op not in PRECEDENCE or PRECEDENCE[op] < min_prec:
                break
            self.next()
            if len(op) == 2:
                self.next()
            right = self.parse_expr(PRECEDENCE[op] + 1)
            left = Bin(op, left, right, t.line)
        return left

    def parse_unary(self):
        t = self.peek()
        # `*r` 解引用（`docs/299`）。只在生命周期档非 `no` 时存在 —— `no` 是绝对关闭，
        # 连这个符号都不该冒出来（它的二元用法 `a * b` 走优先级那一支，不受影响）。
        if t.kind == "punct" and t.val == "*" and self.lifetime != "lifetime_no":
            self.next()
            return Un("*", self.parse_unary(), t.line)
        if t.kind == "punct" and t.val == "&" and self.peek(1).kind == "ident" \
                and self.peek(1).val == "mut":
            self.next()
            self.next()
            return Un("&mut", self.parse_unary(), t.line)
        if t.kind == "punct" and t.val in UN_OPS:
            self.next()
            return Un(t.val, self.parse_unary(), t.line)
        return self.parse_primary()

    def _lambda_ahead(self) -> bool:
        """当前位置是 `(`：它到配对的 `)` 之后是不是 `=>`（闭包，`docs/348`）。

        只看形状，不看名字：`(x) =>` 是闭包，`(x + 1)` 不是。参数合法性由
        `parse_lambda` 判 —— 挪进这里会让 `(a + b)` 被误判成坏闭包。
        """
        d = 0
        i = self.i
        while i < len(self.toks):
            tv = self.toks[i]
            if tv.kind == "punct":
                if tv.val == "(":
                    d += 1
                elif tv.val == ")":
                    d -= 1
                    if d == 0:
                        n1 = self.toks[i + 1] if i + 1 < len(self.toks) else None
                        n2 = self.toks[i + 2] if i + 2 < len(self.toks) else None
                        return (n1 is not None and n2 is not None
                                and n1.kind == "punct" and n1.val == "="
                                and n2.kind == "punct" and n2.val == ">")
            i += 1
        return False

    def parse_lambda(self, line: int):
        """`(x) => expr` / `(x: T, y) => expr` —— 闭包（`docs/348`）。"""
        self.expect("punct", "(")
        params: list[tuple[str, str | None]] = []
        while not self.at("punct", ")"):
            pn = self.ident("形参名")
            pty: str | None = None
            if self.accept("punct", ":"):
                pty = self.type_name()
            params.append((pn, pty))
            if not self.accept("punct", ","):
                break
        self.expect("punct", ")")
        self.expect("punct", "=")
        self.expect("punct", ">")
        return self.parse_postfix(Lambda(params, self.parse_expr(), line))

    def parse_perform(self) -> Perform:
        """`perform E.op(a, …)` / `perform op(a, …)`（`docs/341` §5.2）。"""
        kw = self.next()
        effect = ""
        if (self.peek().kind == "ident" and self.peek(1).kind == "punct"
                and self.peek(1).val == "." and self.peek(2).kind == "ident"):
            effect = self.next().val
            self.next()
            op = self.ident("操作名")
        else:
            op = self.ident("操作名")
        self.expect("punct", "(")
        args = []
        while not self.at("punct", ")"):
            args.append(self.parse_expr())
            if not self.accept("punct", ","):
                break
        self.expect("punct", ")")
        self.effect_runtime.append(("perform", kw.line, kw.col))
        return Perform(effect, op, args, kw.line)

    def parse_handle(self) -> Handle:
        """`handle E { BODY } with { op(p) => { … } … }`（`docs/341` §5.3）。"""
        kw = self.next()
        effect = self.ident("效应名")
        self.allow_tail_expr += 1
        try:
            body = self.parse_block()
        finally:
            self.allow_tail_expr -= 1
        self.expect("ident", "with", "（处理器臂要写成 `with { … }`）")
        self.expect("punct", "{")
        arms: list[HandlerArm] = []
        while not self.at("punct", "}"):
            okw = self.peek()
            op = self.ident("操作名")
            self.expect("punct", "(")
            params: list[str] = []
            while not self.at("punct", ")"):
                params.append(self.ident("臂参数名"))
                if not self.accept("punct", ","):
                    break
            self.expect("punct", ")")
            self.expect("punct", "=")
            self.expect("punct", ">")
            arm_body = self.parse_block()
            arms.append(HandlerArm(op, params, arm_body, okw.line))
        self.expect("punct", "}")
        self.effect_runtime.append(("handle", kw.line, kw.col))
        return Handle(effect, body, arms, kw.line)

    def parse_primary(self):
        t = self.peek()
        if self.effects and t.kind == "ident" and t.val == "perform":
            return self.parse_postfix(self.parse_perform())
        if self.effects and t.kind == "ident" and t.val == "handle" \
                and self.peek(1).kind == "ident" and self.peek(2).val == "{":
            return self.parse_postfix(self.parse_handle())
        if self.effects and t.kind == "ident" and t.val == "resume" \
                and self.peek(1).kind == "punct" and self.peek(1).val == "(":
            kw = self.next()
            self.next()
            arg = self.parse_expr()
            self.expect("punct", ")")
            self.effect_runtime.append(("resume", kw.line, kw.col))
            return self.parse_postfix(Resume(arg, kw.line))
        if t.kind == "ident" and t.val == "if" and self.profile in TUR3_PLUS:
            # 2026.3 的 `if` 表达式（`docs/335`）。语句位置的 `if` 在 `parse_stmt`
            # 就分走了；能走到这里说明它在表达式里 —— v1 只开在 `let` 初值位置。
            if self.allow_ifexpr <= 0:
                raise LomError(t.line, t.col,
                               "`if` 表达式 v1 只能作 `let` 的初值（docs/335）")
            return self.parse_postfix(self.parse_ifexpr(t.line))
        if t.kind == "ident" and t.val == "match" and self.profile in TUR3_PLUS:
            # 2026.3 的 `match` 表达式（`docs/336`）：同一条，只开在 `let` 初值位置。
            if self.allow_matchexpr <= 0:
                raise LomError(t.line, t.col,
                               "`match` 表达式 v1 只能作 `let` 的初值（docs/336）")
            return self.parse_postfix(self.parse_matchexpr(t.line))
        if t.kind == "number":
            return self.parse_postfix(IntLit(self.int_lit(), t.line))
        if t.kind == "string":
            return self.parse_postfix(StrLit(self.next().val, t.line))
        if t.kind == "punct" and t.val == "(":
            if self._lambda_ahead():
                return self.parse_lambda(t.line)
            self.next()
            e = self.parse_expr()
            self.expect("punct", ")")
            return self.parse_postfix(e)
        if t.kind == "punct" and t.val == "[":
            self.next()
            items = []
            while not self.at("punct", "]"):
                items.append(self.parse_expr())
                if not self.accept("punct", ","):
                    break
            self.expect("punct", "]")
            return self.parse_postfix(ArrayLit(items, t.line))
        if t.kind == "ident":
            # `generation CAP(EXPR)`（`docs/320` S1）—— 上下文形式：`generation` 后面
            # 紧跟一个名字再紧跟 `(`。写成普通函数调用 `generation(x)` 的照旧走调用。
            if (t.val == "generation" and self.peek(1).kind == "ident"
                    and self.peek(2).kind == "punct" and self.peek(2).val == "("):
                self.next()
                cap = self.ident("能力名")
                self.expect("punct", "(")
                e = self.parse_expr()
                self.expect("punct", ")")
                return self.parse_postfix(GenOf(cap, e, t.line))
            if t.val == "true":
                self.next()
                return self.parse_postfix(BoolLit(True, t.line))
            if t.val == "false":
                self.next()
                return self.parse_postfix(BoolLit(False, t.line))
            name = self.next().val
            if self.at("punct", ":") and self.peek(1).kind == "punct" and self.peek(1).val == ":":
                self.next()
                self.next()
                vn = self.ident("变体名")
                if self.at("punct", "("):
                    self.next()
                    args = []
                    while not self.at("punct", ")"):
                        args.append(self.parse_expr())
                        if not self.accept("punct", ","):
                            break
                    self.expect("punct", ")")
                    # 单实参保持旧路：枚举变体载荷只有一个，默认档的 AST/产物都不动。
                    if len(args) == 1:
                        return EnumCtor(name, vn, args[0], t.line)
                    return AssocCall(name, vn, args, t.line)
                return EnumPath(name, vn, t.line)
            if self.at("punct", "("):
                self.next()
                args = []
                while not self.at("punct", ")"):
                    args.append(self.parse_expr())
                    if not self.accept("punct", ","):
                        break
                self.expect("punct", ")")
                c = Call(name, args, t.line)
                if self.profile in TUR2_PLUS and name in TUR2_BUILTINS:
                    c.tur2 = True
                return self.parse_postfix(c)
            if self.at("punct", "{") and self.no_struct == 0:
                self.next()
                inits: list[tuple[str, object]] = []
                while not self.at("punct", "}"):
                    ftok = self.peek()
                    fn = self.ident("字段名")
                    if (self.profile in TUR3_PLUS
                            and (self.at("punct", ",") or self.at("punct", "}"))):
                        # Tur 2026.3 的字段简写（`docs/296` §5）：`S { a }` 就是
                        # `S { a: a }`。**只在 2026.3+ 收** —— 旧版次里它仍是语法错，
                        # 封版版次一个字节都不动。值就是同名的标识符，类型检查、
                        # 未声明变量、字段类型全部走原来的路。
                        inits.append((fn, Ident(fn, ftok.line)))
                    else:
                        self.expect("punct", ":")
                        inits.append((fn, self.parse_expr()))
                    if not self.accept("punct", ","):
                        break
                self.expect("punct", "}")
                return StructLit(name, inits, t.line)
            return self.parse_postfix(Ident(name, t.line))
        raise LomError(t.line, t.col, f"期望表达式，得到 {t.val or '<eof>'!r}")

    def parse_pattern(self, line):
        """`match` 的臂图案：`_` 或 `Enum::Variant` / `Enum::Variant(bind)`。"""
        if self.at("ident", "_"):
            self.next()
            return None
        en = self.ident("枚举名")
        self.expect("punct", ":")
        self.expect("punct", ":")
        vn = self.ident("变体名")
        bind = None
        if self.accept("punct", "("):
            bind = self.ident("绑定名")
            self.expect("punct", ")")
        return EnumPath(en, vn, line, bind)

    def parse_matchexpr(self, line):
        """`match e { P => a, _ => b }` —— 臂体各**一个表达式**，逗号分隔（`docs/336`）。"""
        self.next()                          # `match`
        self.no_struct += 1
        subj = self.parse_expr()
        self.no_struct -= 1
        self.expect("punct", "{")
        arms: list[tuple[object, object]] = []
        while not self.at("punct", "}"):
            pat = self.parse_pattern(line)
            self.expect("punct", "=")
            self.expect("punct", ">")
            e = self.parse_expr()
            if _contains_ifexpr(e) or _contains_node(e, MatchExpr):
                raise LomError(line, 1,
                               "`match` 表达式的 v1 不支持在臂体里再嵌一个 `if` / "
                               "`match` 表达式（docs/336）")
            arms.append((pat, e))
            if not self.accept("punct", ","):
                break
        self.expect("punct", "}")
        if not arms:
            raise LomError(line, 1, "`match` 表达式至少要有一条臂（docs/336）")
        return MatchExpr(subj, arms, line)

    def parse_ifexpr(self, line):
        """`if c { a } else { b }` —— 两支各**一个表达式**（`docs/335`）。"""
        self.next()                          # `if`
        self.no_struct += 1
        cond = self.parse_expr()
        self.no_struct -= 1
        self.expect("punct", "{")
        then_at = self.i
        then = self.parse_expr()
        then_end = self.i
        self.expect("punct", "}")
        if not self.at("ident", "else"):
            t = self.peek()
            raise LomError(t.line, t.col, "`if` 表达式必须有 `else`（docs/335）")
        self.next()
        if self.at("ident", "if"):
            t = self.peek()
            raise LomError(t.line, t.col,
                           "`if` 表达式的 v1 不支持 `else if`（docs/335）")
        self.expect("punct", "{")
        else_at = self.i
        other = self.parse_expr()
        else_end = self.i
        self.expect("punct", "}")
        if _contains_ifexpr(then) or _contains_ifexpr(other):
            raise LomError(line, 1,
                           "`if` 表达式的 v1 不支持在分支里再嵌一个 `if` 表达式（docs/335）")
        return IfExpr(cond, then, other, line, then_at, then_end, else_at, else_end)

    def parse_postfix(self, e):
        """后缀: 字段访问 a.b / 下标 a[i]"""
        while True:
            if self.at("punct", ".") and self.peek(1).kind == "ident":
                t = self.next()
                fname = self.ident("字段/方法名")
                if self.at("punct", "("):  # M8: 方法调用
                    self.next()
                    args = []
                    while not self.at("punct", ")"):
                        args.append(self.parse_expr())
                        if not self.accept("punct", ","):
                            break
                    self.expect("punct", ")")
                    e = MethodCall(e, fname, args, t.line)
                else:
                    e = FieldAccess(e, fname, t.line)
            elif self.at("punct", "["):
                t = self.next()
                idx = self.parse_expr()
                self.expect("punct", "]")
                e = Index(e, idx, t.line)
            elif self.at("punct", "?"):  # M9: 错误传播
                t = self.next()
                e = Try(e, t.line)
            else:
                return e


# ---------------------------------------------------------------- 单态化 (M6)

def _fnv1a32(s: str) -> int:
    h = 0x811C9DC5
    for b in s.encode("utf-8"):
        h ^= b
        h = (h * 0x01000193) & 0xFFFFFFFF
    return h


_WIDTHS = {"u8": 8, "u16": 16, "u32": 32, "u64": 64,
           "i8": 8, "i16": 16, "i32": 32, "i64": 64}


def _common_type(a: str, b: str) -> str | None:
    """a 与 b 的**公共类型**：两个值都装得下、且不改变任何一个值的那个类型。

    没有就返回 None —— 那才是"要写 `as`"的场合。
    """
    if a not in _WIDTHS or b not in _WIDTHS:
        return None
    sa, sb = a in _SIGNED, b in _SIGNED
    if sa == sb:
        return a if _WIDTHS[a] >= _WIDTHS[b] else b
    u, s = (a, b) if not sa else (b, a)
    return s if _WIDTHS[u] < _WIDTHS[s] else None


def _bit_width(t: str) -> int:
    if t == "bool":
        return 1
    if t in INT_TYPES:
        return int(t[1:])
    return 64  # ptr 等


def _is_generic_type(t: str) -> bool:
    # `&Box<u32>` 是**借用**，不是泛型声明；它的 `<` 属于被借的那个类型。
    return not t.startswith("&") and "<" in t and t.endswith(">")


def _generic_parts(t: str) -> tuple[str, list[str]]:
    base, rest = t.split("<", 1)
    inner = rest[:-1]
    args, depth, cur = [], 0, ""
    for ch in inner:
        if ch == "," and depth == 0:
            args.append(cur.strip())
            cur = ""
        else:
            if ch == "<":
                depth += 1
            elif ch == ">":
                depth -= 1
            cur += ch
    if cur.strip():
        args.append(cur.strip())
    return base.strip(), args


def _display_ty(t: str) -> str:
    """实例名回成**人写的样子**：`Box_[u32]` -> `Box<[u32]>`（`#484`）。

    只认"基名 + `_[…]`"这一种形状 —— 它正是**没有名字规则**的那些实参拼出来的，
    所以只在给用户看的消息里出现。别的实例名（`Outer_Inner__u32`）原样返回：
    拆回去要靠泛型表，而消息里已经有 `it["of"]` / `it["args"]` 可以直接拼。
    """
    m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)_\[(.*)\]$", t)
    if m:
        return f"{m.group(1)}<{m.group(2)}>"
    return t


def _mangle_name(t: str, depth: int = 0) -> str:
    """泛型类型 -> **实例名**（规则见 `docs/147` §「实例命名」）。

    `_` 连接基名与它的实参；**嵌套层用更长的分隔**（第 `depth` 层用 `depth + 1` 个下划线）。
    于是：

        Box<u32>              -> Box_u32            （一层，与原规则一致）
        Outer<Inner<u32>>     -> Outer_Inner__u32   （里层用两个）
        Outer<Inner, u32>     -> Outer_Inner_u32    （两个实参，**不与上面撞名**）
        Wrap<Outer<Inner<u32>>> -> Wrap_Outer__Inner___u32

    旧规则是 `base + "_" + "_".join(args)`，对嵌套会拼出 `Outer_Inner<u32>` —— 那**不是
    标识符**，于是被形式对象自检拒掉（2026-09-23 补夹具时撞到）。
    """
    if _is_ref(t):
        # 借用当泛型实参（`Box<&u32>`）也要有**标识符**的实例名。
        # 区域标记不进名字：它不影响布局，`&a u32` 与 `&u32` 是同一个实例。
        mut, _region, elem = _ref_parts(t)
        sep = "_" * (depth + 1)
        return ("refmut" if mut else "ref") + sep + _mangle_name(elem, depth + 1)
    if not _is_generic_type(t):
        return t.strip()
    base, args = _generic_parts(t)
    sep = "_" * (depth + 1)
    return base + sep + sep.join(_mangle_name(a, depth + 1) for a in args)


def _replace_type(t: str, mapping: dict[str, str]) -> str:
    """按映射重写类型串 (含泛型实参递归); mapping 可含 "Pair<u32>" -> "Pair_u32"。"""
    if t in mapping:
        return mapping[t]
    if _is_ref(t):
        mut, region, elem = _ref_parts(t)
        return ("&mut " if mut else "&") + (f"{region} " if region else "") \
            + _replace_type(elem, mapping)
    if _is_generic_type(t):
        base, args = _generic_parts(t)
        return f"{base}<{', '.join(_replace_type(a, mapping) for a in args)}>"
    if _is_array(t):
        return f"[{_replace_type(_array_elem(t), mapping)}; {_array_len(t)}]"
    if _is_slice(t):
        inner = _replace_type(_slice_elem(t), mapping)
        return f"mut [{inner}]" if _is_mut_slice(t) else f"[{inner}]"
    return t


def _subst_type(t: str, m: dict[str, str]) -> str:
    if t in m:
        return m[t]
    if _is_ref(t):
        mut, region, elem = _ref_parts(t)
        return ("&mut " if mut else "&") + (f"{region} " if region else "") \
            + _subst_type(elem, m)
    if _is_array(t):
        return f"[{_subst_type(_array_elem(t), m)}; {_array_len(t)}]"
    if _is_slice(t):
        inner = _subst_type(_slice_elem(t), m)
        return f"mut [{inner}]" if _is_mut_slice(t) else f"[{inner}]"
    return t


def _subst_stmts(stmts: list, m: dict[str, str]) -> None:
    for s in stmts:
        if isinstance(s, Let):
            s.type = _subst_type(s.type, m)
        elif isinstance(s, If):
            _subst_stmts(s.then, m)
            _subst_stmts(s.otherwise, m)
        elif isinstance(s, Block):
            _subst_stmts(s.body, m)
        elif isinstance(s, While):
            _subst_stmts(s.body, m)
        elif isinstance(s, DomainBlock):
            _subst_stmts(s.body, m)
        elif isinstance(s, For):
            _subst_stmts(s.body, m)
        elif isinstance(s, Match):
            for _, b in s.arms:
                _subst_stmts(b, m)


def _instantiate(gf: Func, m: dict[str, str], name: str) -> Func:
    import copy as _c

    g = _c.deepcopy(gf)
    g.name, g.tparams, g.pub = name, [], True
    for p in g.params:
        p.type = _subst_type(p.type, m)
    g.ret = _subst_type(g.ret, m)
    _subst_stmts(g.body, m)
    return g


def _infer_targs(gf: Func, argtypes: list) -> dict[str, str] | None:
    m: dict[str, str] = {}
    for p, at in zip(gf.params, argtypes):
        if p.type in gf.tparams:
            if at is None:
                continue
            if p.type in m and m[p.type] != at:
                return None
            m[p.type] = at
        elif _is_slice(p.type) and _slice_elem(p.type) in gf.tparams and at is not None:
            if _is_slice(at):
                m[_slice_elem(p.type)] = _slice_elem(at)
            elif _is_array(at):
                m[_slice_elem(p.type)] = _array_elem(at)
    return m if all(t in m for t in gf.tparams) else None


def _mono_expr(e, scope, generics, insts, structs, enums) -> None:
    if isinstance(e, Call):
        for a in e.args:
            _mono_expr(a, scope, generics, insts, structs, enums)
        gf = generics.get(e.name)
        if gf is not None:
            argt = [expr_type(a, scope, {}, structs) for a in e.args]
            m = _infer_targs(gf, argt)
            if m is not None:
                key = (gf.name,) + tuple(m[t] for t in gf.tparams)
                if key not in insts:
                    inst = _instantiate(gf, m, gf.name + "_" + "_".join(m[t] for t in gf.tparams))
                    inst.from_generic = gf.name
                    inst.generic_args = [m[t] for t in gf.tparams]
                    insts[key] = inst
                e.name = insts[key].name
        return
    if isinstance(e, Bin):
        _mono_expr(e.left, scope, generics, insts, structs, enums)
        _mono_expr(e.right, scope, generics, insts, structs, enums)
    elif isinstance(e, Un):
        _mono_expr(e.expr, scope, generics, insts, structs, enums)
    elif isinstance(e, Cast):
        _mono_expr(e.expr, scope, generics, insts, structs, enums)
    elif isinstance(e, Index):
        _mono_expr(e.obj, scope, generics, insts, structs, enums)
        _mono_expr(e.idx, scope, generics, insts, structs, enums)
    elif isinstance(e, FieldAccess):
        _mono_expr(e.obj, scope, generics, insts, structs, enums)
    elif isinstance(e, ArrayLit):
        for it in e.items:
            _mono_expr(it, scope, generics, insts, structs, enums)
    elif isinstance(e, StructLit):
        for _, fe in e.inits:
            _mono_expr(fe, scope, generics, insts, structs, enums)
    elif isinstance(e, EnumCtor):
        _mono_expr(e.arg, scope, generics, insts, structs, enums)
    elif isinstance(e, Fallback):
        _mono_expr(e.value, scope, generics, insts, structs, enums)
        _mono_expr(e.default, scope, generics, insts, structs, enums)


def _mono_stmts(stmts, scope, generics, insts, structs, enums) -> None:
    for s in stmts:
        if isinstance(s, Let):
            if s.expr is not None:
                _mono_expr(s.expr, scope, generics, insts, structs, enums)
            scope[s.name] = s.type
        elif isinstance(s, Assign):
            _mono_expr(s.target, scope, generics, insts, structs, enums)
            _mono_expr(s.expr, scope, generics, insts, structs, enums)
        elif isinstance(s, If):
            _mono_expr(s.cond, scope, generics, insts, structs, enums)
            _mono_stmts(s.then, dict(scope), generics, insts, structs, enums)
            _mono_stmts(s.otherwise, dict(scope), generics, insts, structs, enums)
        elif isinstance(s, Block):
            _mono_stmts(s.body, dict(scope), generics, insts, structs, enums)
        elif isinstance(s, While):
            _mono_expr(s.cond, scope, generics, insts, structs, enums)
            _mono_stmts(s.body, dict(scope), generics, insts, structs, enums)
        elif isinstance(s, DomainBlock):
            _mono_stmts(s.body, dict(scope), generics, insts, structs, enums)
        elif isinstance(s, For):
            _mono_expr(s.lo, scope, generics, insts, structs, enums)
            _mono_expr(s.hi, scope, generics, insts, structs, enums)
            bs = dict(scope)
            bs[s.var] = expr_type(s.lo, scope, {}, structs) \
                or expr_type(s.hi, scope, {}, structs) or "u32"
            _mono_stmts(s.body, bs, generics, insts, structs, enums)
        elif isinstance(s, Match):
            _mono_expr(s.subject, scope, generics, insts, structs, enums)
            for _, b in s.arms:
                _mono_stmts(b, dict(scope), generics, insts, structs, enums)
        elif isinstance(s, Return):
            if s.expr is not None:
                _mono_expr(s.expr, scope, generics, insts, structs, enums)
        elif isinstance(s, ExprStmt):
            _mono_expr(s.expr, scope, generics, insts, structs, enums)
        elif isinstance(s, (Guard, Quality, Discharge, Revoke)):
            if s.expr is not None:
                _mono_expr(s.expr, scope, generics, insts, structs, enums)
            if isinstance(s, Guard) and s.aux is not None:
                _mono_expr(s.aux, scope, generics, insts, structs, enums)


def _collect_types(mods) -> set[str]:
    refs: set[str] = set()

    def add(t: str) -> None:
        """收一个类型，**连它的组成部分一起**收。

        借用/数组/切片/泛型实参里都可能藏着要先实例化的泛型
        （`&Box<&u32>` 里的 `Box<&u32>`）—— 只收整串会让单态化漏掉它。
        """
        if not t or t in refs:
            return
        refs.add(t)
        if _is_ref(t):
            add(_ref_elem(t))
        elif _is_generic_type(t):
            for a in _generic_parts(t)[1]:
                add(a)
        elif _is_array(t):
            add(_array_elem(t))
        elif _is_slice(t):
            add(_slice_elem(t))

    def walk_stmts(stmts) -> None:
        for s in stmts:
            if isinstance(s, Let):
                add(s.type)
            elif isinstance(s, If):
                walk_stmts(s.then)
                walk_stmts(s.otherwise)
            elif isinstance(s, While):
                walk_stmts(s.body)
            elif isinstance(s, Block):
                walk_stmts(s.body)
            elif isinstance(s, DomainBlock):
                walk_stmts(s.body)
            elif isinstance(s, For):
                walk_stmts(s.body)
            elif isinstance(s, Match):
                for _, b in s.arms:
                    walk_stmts(b)

    for m in mods:
        for f in m.funcs:
            add(f.ret)
            for p in f.params:
                add(p.type)
            walk_stmts(f.body)
        for s in m.structs:
            for _, ft in s.fields:
                add(ft)
        for e in m.enums:
            for _, pt in e.payloads.items():
                add(pt)
    return refs


def _rewrite_types(mods, mapping: dict[str, str]) -> None:
    def walk_stmts(stmts) -> None:
        for s in stmts:
            if isinstance(s, Let):
                s.type = _replace_type(s.type, mapping)
            elif isinstance(s, If):
                walk_stmts(s.then)
                walk_stmts(s.otherwise)
            elif isinstance(s, While):
                walk_stmts(s.body)
            elif isinstance(s, DomainBlock):
                walk_stmts(s.body)
            elif isinstance(s, For):
                walk_stmts(s.body)
            elif isinstance(s, Match):
                for _, b in s.arms:
                    walk_stmts(b)

    for m in mods:
        for f in m.funcs:
            f.ret = _replace_type(f.ret, mapping)
            for p in f.params:
                p.type = _replace_type(p.type, mapping)
            # 实例自己的**实参**也要改写：嵌套时它是 `Inner<u32>`，而形式对象要求
            # `instances[].args` 是**合法类型串**（`_type_ok` 不认泛型语法）——
            # 所以它得写成那个实例的名字 `Inner_u32`（2026-09-23 加嵌套支持时撞到）。
            f.generic_args = [_replace_type(a, mapping) for a in f.generic_args]
            walk_stmts(f.body)
        for s in m.structs:
            s.fields = [(fn, _replace_type(ft, mapping)) for fn, ft in s.fields]
            s.generic_args = [_replace_type(a, mapping) for a in s.generic_args]
        for e in m.enums:
            e.payloads = {v: _replace_type(pt, mapping) for v, pt in e.payloads.items()}
            e.generic_args = [_replace_type(a, mapping) for a in e.generic_args]


def _fix_generic_literals(mods, bases: set[str]) -> None:
    """字面量名随 let 注解的实例名改写: Pair { .. } -> Pair_u32 { .. }。"""
    def walk(stmts, scope: dict) -> None:
        for s in stmts:
            if isinstance(s, Let):
                e = s.expr
                if e is None:
                    scope[s.name] = s.type
                    continue
                if isinstance(e, StructLit) and e.name in bases:
                    e.name = s.type
                elif isinstance(e, EnumCtor) and e.enum in bases:
                    e.enum = s.type
                elif isinstance(e, EnumPath) and e.enum in bases:
                    e.enum = s.type
                scope[s.name] = s.type
            elif isinstance(s, If):
                walk(s.then, dict(scope))
                walk(s.otherwise, dict(scope))
            elif isinstance(s, While):
                walk(s.body, dict(scope))
            elif isinstance(s, Block):
                walk(s.body, dict(scope))
            elif isinstance(s, DomainBlock):
                walk(s.body, dict(scope))
            elif isinstance(s, For):
                walk(s.body, dict(scope))
            elif isinstance(s, Return):
                if s.expr is not None and isinstance(s.expr, (EnumCtor, EnumPath)) \
                        and s.expr.enum in bases:
                    s.expr.enum = f.ret  # 按函数返回类型解析
            elif isinstance(s, Assign):
                if isinstance(s.target, Ident) and isinstance(s.expr, (EnumCtor, EnumPath)) \
                        and s.expr.enum in bases and s.target.name in scope:
                    s.expr.enum = scope[s.target.name]
            elif isinstance(s, Match):
                st = expr_type(s.subject, scope, {}, {})
                for pat, b in s.arms:
                    if pat is not None and pat.enum in bases and st:
                        pat.enum = st  # 模式枚举名随主体实例名改写
                    walk(b, dict(scope))

    for m in mods:
        for f in m.funcs:
            walk(f.body, {p.name: p.type for p in f.params})


def _ds_stmts(stmts, scope, f, funcs_map, structs):
    out = []
    for s in stmts:
        if isinstance(s, Let) and isinstance(s.expr, Try):
            inner = s.expr.expr
            rt = expr_type(inner, scope, funcs_map, structs)
            if rt is None or not rt.startswith("Result_"):
                out.append(s)
                continue
            tmp, v, er = f"__t{s.line}", f"__v{s.line}", f"__e{s.line}"
            out.append(Let(tmp, rt, inner, s.line))
            out.append(Let(s.name, s.type, None, s.line))
            arms = [
                (EnumPath(rt, "Ok", s.line, v),
                 [Assign(Ident(s.name, s.line), Ident(v, s.line), s.line)]),
                (EnumPath(rt, "Err", s.line, er),
                 [Return(EnumCtor(rt, "Err", Ident(er, s.line), s.line), s.line)]),
            ]
            out.append(Match(Ident(tmp, s.line), arms, s.line))
            scope[s.name] = s.type
            continue
        if isinstance(s, If):
            s.then = _ds_stmts(s.then, dict(scope), f, funcs_map, structs)
            s.otherwise = _ds_stmts(s.otherwise, dict(scope), f, funcs_map, structs)
        elif isinstance(s, Block):
            s.body = _ds_stmts(s.body, dict(scope), f, funcs_map, structs)
        elif isinstance(s, While):
            s.body = _ds_stmts(s.body, dict(scope), f, funcs_map, structs)
        elif isinstance(s, DomainBlock):
            s.body = _ds_stmts(s.body, dict(scope), f, funcs_map, structs)
        elif isinstance(s, For):
            s.body = _ds_stmts(s.body, dict(scope), f, funcs_map, structs)
        elif isinstance(s, Match):
            s.arms = [(p, _ds_stmts(b, dict(scope), f, funcs_map, structs)) for p, b in s.arms]
        out.append(s)
    return out


def _desugar_try(mods, funcs_map, structs) -> None:
    """M9: `let x: T = e?;` -> 临时绑定 + match (Err 早退)。"""
    for m in mods:
        for f in m.funcs:
            f.body = _ds_stmts(f.body, {p.name: p.type for p in f.params}, f, funcs_map, structs)


def _has_try(mods) -> bool:
    def scan_e(e) -> bool:
        if isinstance(e, Try):
            return True
        for child in (getattr(e, "left", None), getattr(e, "right", None), getattr(e, "expr", None),
                      getattr(e, "obj", None), getattr(e, "idx", None), getattr(e, "arg", None)):
            if child is not None and scan_e(child):
                return True
        return any(scan_e(a) for a in getattr(e, "args", []) or [])

    def scan_s(stmts) -> bool:
        for s in stmts:
            for e in (getattr(s, "expr", None), getattr(s, "cond", None), getattr(s, "subject", None)):
                if e is not None and scan_e(e):
                    return True
            for key in ("then", "otherwise", "body"):
                sub = getattr(s, key, None)
                if sub and scan_s(sub):
                    return True
            for _, b in getattr(s, "arms", []) or []:
                if scan_s(b):
                    return True
        return False

    return any(scan_s(f.body) for m in mods for f in m.funcs)


def _has_guard(mods) -> bool:
    """这份单元有没有"要拿能力表才能解析"的判决点（含 `docs/320` 的 `generation`）。"""
    def gen_expr(e) -> bool:
        if e is None:
            return False
        if isinstance(e, GenOf):
            return True
        if isinstance(e, Bin):
            return gen_expr(e.left) or gen_expr(e.right)
        if isinstance(e, Un):
            return gen_expr(e.expr)
        if isinstance(e, (Cast, Try)):
            return gen_expr(e.expr)
        if isinstance(e, Call):
            return any(gen_expr(a) for a in e.args)
        if isinstance(e, MethodCall):
            return gen_expr(e.obj) or any(gen_expr(a) for a in e.args)
        if isinstance(e, FieldAccess):
            return gen_expr(e.obj)
        if isinstance(e, Index):
            return gen_expr(e.obj) or gen_expr(e.idx)
        if isinstance(e, ArrayLit):
            return any(gen_expr(i) for i in e.items)
        if isinstance(e, StructLit):
            return any(gen_expr(v) for _, v in e.inits)
        if isinstance(e, Fallback):
            return gen_expr(e.value) or gen_expr(e.default)
        return False

    def scan(stmts) -> bool:
        for s in stmts:
            if isinstance(s, (Guard, Quality, Discharge, Retire)):
                return True
            if isinstance(s, Let) and gen_expr(s.expr):
                return True
            if isinstance(s, Assign) and (gen_expr(s.target) or gen_expr(s.expr)):
                return True
            if isinstance(s, (Return, ExprStmt)) and gen_expr(s.expr):
                return True
            if isinstance(s, Block) and scan_s(s.body):
                return True
            if isinstance(s, If) and gen_expr(s.cond):
                return True
            if isinstance(s, While) and gen_expr(s.cond):
                return True
            if isinstance(s, For) and (gen_expr(s.lo) or gen_expr(s.hi)):
                return True
            if isinstance(s, Match) and gen_expr(s.subject):
                return True
            for key in ("then", "otherwise", "body"):
                sub = getattr(s, key, None)
                if sub and scan(sub):
                    return True
            for _, b in getattr(s, "arms", []) or []:
                if scan(b):
                    return True
        return False

    return any(scan(f.body) for m in mods for f in m.funcs)


def _resolve_solid_aliases(mod: Module) -> None:
    """`solid 名 : A, B;` 的判决点名字换成根成员（`docs/315` §5.2）。

    **必须排在 `_resolve_guards` 之前**：能力型成员的 `cap_id / lo / hi / kind` 是那一趟
    填的；晚了就会留下一条 lo=hi=0、kind=regular 的空判决（实测：`guard body(3)`
    在参考实现里发出一条空形状的调用，与自举分叉）。
    """
    def scan(stmts, out) -> None:
        for s in stmts:
            if isinstance(s, Solid) and len(s.names) > 1:
                out[s.names[0]] = s.names[1]
            elif isinstance(s, DomainBlock):
                scan(s.body, out)
            elif isinstance(s, Block):
                scan(s.body, out)
            elif isinstance(s, If):
                scan(s.then, out)
                scan(s.otherwise, out)
            elif isinstance(s, (While, For)):
                scan(s.body, out)
            elif isinstance(s, Match):
                for _p, arm in s.arms:
                    scan(arm, out)

    def apply(stmts, al) -> None:
        for s in stmts:
            if isinstance(s, (Guard, Quality)) and s.cap in al:
                s.cap = al[s.cap]
            elif isinstance(s, DomainBlock):
                apply(s.body, al)
            elif isinstance(s, Block):
                apply(s.body, al)
            elif isinstance(s, If):
                apply(s.then, al)
                apply(s.otherwise, al)
            elif isinstance(s, (While, For)):
                apply(s.body, al)
            elif isinstance(s, Match):
                for _p, arm in s.arms:
                    apply(arm, al)

    for f in mod.funcs:
        al: dict = {}
        scan(f.body, al)
        apply(f.body, al)


def _needs_full_prepare(allmods: list[Module]) -> bool:
    """`prepare` 是否真的需要跑（泛型**使用** / impls / 类方法 / try / guard）。

    只看泛型**声明**是不够的：预置里带着 `Option<T>` / `Result<T,E>`，一个完全
    不用泛型的单元也会因此被整模块深拷贝。这里按使用判定；泛型函数声明暂时保守
    地算作需要（还没有调用点扫描）。
    """
    if any(m.impls for m in allmods) or any(
            getattr(m, "has_class_methods", False) for m in allmods):
        return True
    if _has_try(allmods) or _has_guard(allmods):
        return True
    if any(_is_generic_type(t) for t in _collect_types(allmods)):
        return True
    return any(f.tparams for m in allmods for f in m.funcs)


def _strip_unused_generic_decls(mod: Module, deps: list[Module]) -> tuple[Module, list[Module]]:
    """去掉**没有使用**的泛型声明（预置的 `Option<T>` / `Result<T,E>` 那一类）。

    只在 `choose flomtc_true` 且 `_needs_full_prepare` 为假时走：没有泛型使用就没有
    实例要造，过滤声明与慢路径的产物相同 —— 省掉的是整模块 `deepcopy`。
    **浅拷贝**：调用者手里的模块（`emit_potato` 在 `emit_llvm` 之前跑）不能被动到。
    """
    import copy as _c
    mod = _c.copy(mod)
    mod.structs = [s for s in mod.structs if not s.tparams]
    mod.enums = [e for e in mod.enums if not e.tparams]
    deps = [_c.copy(m) for m in deps]
    for m in deps:
        m.structs = [s for s in m.structs if not s.tparams]
        m.enums = [e for e in m.enums if not e.tparams]
    return mod, deps


def prepare(mod: Module, deps: list[Module] | None = None) -> tuple[Module, list[Module]]:
    """M6/M7: 单态化 —— 泛型函数与泛型类型展开为具体副本 (幂等)。"""
    import copy as _c

    deps = list(deps or [])
    allmods = deps + [mod]
    # `flomtc_true` 的快路径（`docs/350` §12.5）：只有泛型**声明**、没有使用时，
    # 不深拷贝，过滤声明后直接跑那三道与泛型无关的解析。后续三道对已解析的结点
    # 是幂等的（`check` / `emit_llvm` / `emit_potato` 会各跑一遍）。
    if (mod.chooses.get("flomtc", CORE_DEFAULTS["flomtc"]) == "flomtc_true"
            and not _needs_full_prepare(allmods)):
        mod, deps = _strip_unused_generic_decls(mod, deps)
        allmods = deps + [mod]
        _resolve_solid_aliases(mod)
        all_caps = [c for m in allmods for c in m.caps]
        _resolve_guards(allmods, {
            c.name: (i, c.lo, c.hi, CAP_KIND_ID[c.kind], c.param,
                     (1 if c.lo_inf else 0) | (2 if c.hi_inf else 0))
            for i, c in enumerate(all_caps)})
        _resolve_domains(mod, len(all_caps))
        return mod, deps
    if not (any(f.tparams for m in allmods for f in m.funcs)
            or any(s.tparams for m in allmods for s in m.structs)
            or any(e.tparams for m in allmods for e in m.enums)
            or any(m.impls for m in allmods)
            or any(getattr(m, "has_class_methods", False) for m in allmods)
            or _has_try(allmods)
            or _has_guard(allmods)):
        return mod, deps
    mod, deps = _c.deepcopy(mod), _c.deepcopy(deps)
    allmods = deps + [mod]

    # ---- M7: 泛型类型实例化
    gs = {s.name: s for m in allmods for s in m.structs if s.tparams}
    ge = {e.name: e for m in allmods for e in m.enums if e.tparams}
    if gs or ge:
        made: dict[str, str] = {}
        for _ in range(8):
            refs = sorted(t for t in _collect_types(allmods) if _is_generic_type(t) and t not in made)
            if not refs:
                break
            for ref in refs:
                base, args = _generic_parts(ref)
                name = _mangle_name(ref)
                made[ref] = name
                mp = {t: a for t, a in zip(gs.get(base, ge.get(base)).tparams, args)} if (
                    base in gs or base in ge) else None
                if mp is None:
                    continue
                mp[ref] = name
                if base in gs:
                    g = gs[base]
                    s = Struct(
                        name, [(fn, _replace_type(ft, mp)) for fn, ft in g.fields], g.line, True, [])
                    s.from_generic, s.generic_args = base, list(args)
                    # 单态化出来的那份与原声明是**同一处源码**：字段行号跟着走，
                    # 否则泛型结构体的字段注释会静默消失（`lomdoc` 只看行号）。
                    s.field_lines = list(g.field_lines)
                    mod.structs.append(s)
                else:
                    g = ge[base]
                    e = EnumDecl(
                        name, list(g.variants), g.line,
                        {v: _replace_type(pt, mp) for v, pt in g.payloads.items()}, True, [])
                    e.from_generic, e.generic_args = base, list(args)
                    e.variant_lines = list(g.variant_lines)
                    mod.enums.append(e)
        _rewrite_types(allmods, made)
        _fix_generic_literals(allmods, set(gs) | set(ge))
        mod.structs = [s for s in mod.structs if not s.tparams]
        mod.enums = [e for e in mod.enums if not e.tparams]
        for m in deps:
            m.structs = [s for s in m.structs if not s.tparams]
            m.enums = [e for e in m.enums if not e.tparams]

    # ---- M6: 泛型函数单态化
    structs_map = {s.name: s for m in allmods for s in m.structs}
    enums_map = {e.name: e for m in allmods for e in m.enums}
    generics = {f.name: f for m in allmods for f in m.funcs if f.tparams}
    if generics:
        insts: dict[tuple, Func] = {}
        walked: set[str] = set()
        for _ in range(8):
            before = len(insts)
            pool = [x for m in allmods for x in m.funcs] + list(insts.values())
            for f in pool:
                if f.tparams or f.name in walked:
                    continue
                walked.add(f.name)
                _mono_stmts(f.body, {p.name: p.type for p in f.params}, generics, insts,
                            structs_map, enums_map)
            if len(insts) == before:
                break
        mod.funcs = [f for f in mod.funcs if not f.tparams] + list(insts.values())
        for m in deps:
            m.funcs = [f for f in m.funcs if not f.tparams]

    funcs_map = {f.name: f for m in allmods for f in m.funcs}
    if any(m.impls or getattr(m, "has_class_methods", False) for m in allmods):
        _resolve_methods(allmods, funcs_map, structs_map, enums_map)
    if _has_try(allmods):  # M9: ? 语法糖
        _desugar_try(allmods, funcs_map, structs_map)
    _resolve_solid_aliases(mod)
    # 能力名是**单元级**的（与自举侧的 ctab 同一口径）：依赖先、入口后。
    # 从前这里只取 `mod.caps`，于是依赖里的 guard 查不到，`Guard` 保留默认
    # `[0..0]` —— 安全边界随安装的编译器变化（#1175）。
    all_caps = [c for m in allmods for c in m.caps]
    # `generation` / `retire`（`docs/320`）也要拿能力表，所以这一趟不能只在
    # "有 guard" 时跑 —— 一份只有 `retire` 的单元同样要解析。
    _resolve_guards(allmods, {
        c.name: (i, c.lo, c.hi, CAP_KIND_ID[c.kind], c.param,
                 (1 if c.lo_inf else 0) | (2 if c.hi_inf else 0))
        for i, c in enumerate(all_caps)})
    _resolve_domains(mod, len(all_caps))  # docs/313：块级域、自动守卫链、审计槽号
    return mod, deps


# ---------------------------------------------------------------- 语义检查

def _const_int(e) -> int | None:
    """`-字面量` 的值, 否则 None。

    只用来判一件事：两侧都没有声明类型时，**负字面量**是不是在参与比较/取模/移位
    —— 是就按有符号定宽（`#237` 第二处根）。**故意只认 `- <IntLit>` 这一种形状**：
    自举那侧只扫两个 token 就能判同一个条件，两边因此可证明一致；更复杂的常量式
    （`(0 - 1) < 0`）退回原来的 u32 缺省，不在这里悄悄改变语义。
    """
    if isinstance(e, IntLit):
        return e.value
    if isinstance(e, Un) and e.op == "-" and isinstance(e.expr, IntLit):
        return -e.expr.value
    return None


def _auto_type(e, scope: dict[str, str], funcs: dict[str, Func],
               structs: dict[str, Struct], consts: dict[str, str]) -> str | None:
    """`let x: auto = e` 的推断（`docs/347`）：**初值必须把类型写在源里**。

    v1 只收三副形状 —— 局部/形参（含字段链）、整条初值是一个 `as T` 转换、
    `true` / `false`。**调用与运算不收**：`expr_type` 对它们给得出答案，但那份答案
    有几种来自**没有 token 的类型**（`alloc` 这类 `ptr` 返回的内建、`syscall*` 的
    `i64`），自举侧的 `expr_type` 只能回"未知"。收进来的话，同一份源在两侧一个过、
    一个不过 —— 那是最难查的一种分叉。所以 v1 的门槛是"类型出现在源里"，两边照
    token 判，逐字一致。

    模块级常量**不收**：检查期的 scope 里有它，而两套实现的发射期都看不见常量类型
    （`st_kind` 那一格正是在补这个缺口），`let x := SOME_CONST` 会在自举侧落成
    `u32`。这一条与"初值要写着类型"同一个判据面：**发射期也看得见的类型**。
    """
    if isinstance(e, Cast):
        return e.type
    if isinstance(e, BoolLit):
        return "bool"
    if isinstance(e, (Ident, FieldAccess)):
        root = e
        while isinstance(root, FieldAccess):
            root = root.obj
        if not isinstance(root, Ident) or root.name in consts:
            return None
        if root.name not in scope:
            return None
        return expr_type(e, scope, funcs, structs)
    return None


def expr_type(e, scope: dict[str, str], funcs: dict[str, Func], structs: dict[str, Struct]) -> str | None:
    if isinstance(e, IntLit):
        return None  # 整型字面量: 由上下文定宽
    if isinstance(e, Fallback):
        # 载荷类型由 `_walk_expr` 校验时写回（`expr_type` 手上没有枚举表）。
        return getattr(e, "ty", None)
    if isinstance(e, BoolLit):
        return "bool"
    if isinstance(e, StrLit):
        return "str"
    if isinstance(e, Ident):
        t = scope.get(e.name)
        if t is not None:
            return t
        # 函数名在**值位置**就是函数值（`docs/348`）：类型取它的签名。
        f = funcs.get(e.name)
        if f is not None and not getattr(f, "extern", False):
            return _fn_ty_make([p.type for p in f.params], f.ret)
        return None
    if isinstance(e, GenOf):
        return "u64"
    if isinstance(e, Call):
        # 间接调用 `f(a, b)`（`docs/348`）：callee 是 `(A)->B` 类型的**局部**。
        _vt = scope.get(e.name)
        _vtf = _fn_ty_split(_vt) if _vt is not None else None
        if _vtf is not None:
            return _vtf[1]
        if e.name in ("str_num", "str_show", "str_repr", "str_pad"):
            return "str"
        sig = _builtin_sig(e)
        if sig is not None:
            return sig[1]
        if e.name == "slice_len":
            return "u32"
        return funcs[e.name].ret if e.name in funcs else None
    if isinstance(e, Cast):
        st = expr_type(e.expr, scope, funcs, structs)
        # **空指针字面量**（`0 as ptr`）的类型就是 ptr（`#373`）。漏了这一条，它在
        # **实参位置**被判成"整型字面量"而拒，而 `let pin: ptr = 0 as ptr;` 与
        # `if pin != (0 as ptr)` 又过 —— 同一句只因为位置不同得到两个裁决。
        # 只认字面量 0：发射器对字面量的 ptr 期望印 `null`，非零字面量没有这个含义。
        if e.type == "ptr" and isinstance(e.expr, IntLit) and e.expr.value == 0:
            return "ptr"
        if st == "ptr" and e.type in ("u64", "i64"):  # M67
            return e.type
        if e.type == "ptr" and st in INT_TYPES:  # M83: 整数 -> 指针 (brk/mmap 取内存)
            return "ptr"
        if st is None and isinstance(e.expr, IntLit) and e.type in INT_TYPES:
            return e.type
        if st is not None and (st in INT_TYPES or st == "bool") \
                and (e.type in INT_TYPES or e.type == "bool"):
            return e.type
        return None
    if isinstance(e, MethodCall):
        ot = expr_type(e.obj, scope, funcs, structs)
        fn = _method_fn(ot, e.name, funcs)
        return fn.ret if fn else None
    if isinstance(e, Lambda):
        inner = dict(scope)
        for n, ty in e.params:
            if ty is None:
                return None
            inner[n] = ty
        for n, ty, _ in getattr(e, "captures", []):
            inner[n] = ty
        rt = expr_type(e.body, inner, funcs, structs)
        if rt is None:
            return None
        return _fn_ty_make([ty for _, ty in e.params], rt)
    if isinstance(e, (EnumPath, EnumCtor)):
        return e.enum
    if isinstance(e, StructLit):
        return e.name if e.name in structs else None
    if isinstance(e, ArrayLit):
        if not e.items:
            return None
        et = None
        for it in e.items:
            t = expr_type(it, scope, funcs, structs)
            if t is not None:
                et = t
                break
        return f"[{et}; {len(e.items)}]" if et else None
    if isinstance(e, Index):
        # 借用自动解一层（`docs/299`）：`r: &[u32; 4]` 的 `r[0]` 与 `a[0]` 同义。
        ot = _deref_type(expr_type(e.obj, scope, funcs, structs))
        if ot and _is_array(ot):
            return _array_elem(ot)
        if ot and _is_slice(ot):
            return _slice_elem(ot)
        return None
    if isinstance(e, FieldAccess):
        # 借用字段访问自动解一层（Rust 的写法：`r.field`）。
        ot = _deref_type(expr_type(e.obj, scope, funcs, structs))
        st = structs.get(ot) if ot else None
        if st is None:
            return None
        for fn, ft in st.fields:
            if fn == e.name:
                return ft
        return None
    if isinstance(e, Un):
        inner = expr_type(e.expr, scope, funcs, structs)
        if e.op in ("&", "&mut") and inner is not None and _fn_ty_split(inner) is not None:
            # `&fn` 与裸名字是同一个函数值（`docs/348`），不是"借用的函数"。
            return inner
        if e.op == "*":
            # `ptr` 的 `*` 是**逃生舱**：按字节读（`u8`）。借用类型的 `*` 解一层。
            if inner == "ptr":
                return "u8"
            return _ref_elem(inner) if inner and _is_ref(inner) else None
        if e.op == "&":  # M3: 数组 -> 只读切片；切片 -> 再借；其余 -> 借用
            if inner and _is_array(inner):
                return f"[{_array_elem(inner)}]"
            if inner and _is_slice(inner):
                return f"[{_slice_elem(inner)}]"      # `&xs`（xs 已是切片）= 只读再借
            return f"&{inner}" if inner else None
        if e.op == "&mut":  # M4: 数组 -> 可变切片；切片 -> 再借；其余 -> 可变借用
            if inner and _is_array(inner):
                return f"mut [{_array_elem(inner)}]"
            if inner and _is_slice(inner):
                return f"mut [{_slice_elem(inner)}]"  # `&mut xs`（xs 已是切片）= 可变再借
            return f"&mut {inner}" if inner else None
        if e.op == "!":
            if inner == "bool":
                return "bool"
            if inner in INT_TYPES:
                return inner
            return None
        return inner
    if isinstance(e, Bin):
        lt = expr_type(e.left, scope, funcs, structs)
        rt = expr_type(e.right, scope, funcs, structs)
        if e.op in ("&&", "||", "==", "!=", "<", "<=", ">", ">="):
            return "bool"
        # **移位量不是参与运算的值**：`<<`/`>>` 的右操作数只是个位数，任何整型都收
        # （C、C++、Rust 都这样），结果类型只看左操作数。少了这一条，C++ 写法里
        # 最常见的 `unsigned row >> int i` 会变成"没有公共类型"，而那是完全正常的 C++。
        if e.op in ("<<", ">>"):
            return lt or rt
        # **算术/位运算出的是两侧的公共类型**（`_common_type`），不是左操作数 ——
        # 发射器按同一个函数定型（`Emitter.binop`），两边必须是同一条规则，否则
        # `(x:i32 + y:i64) > 0` 里的加法在 64 位、外层比较又退回 32 位（`#133`）。
        # 有一侧是字面量（None）时维持原样：它按上下文定宽。
        return _common_type(lt, rt) or lt or rt
    return None


def _is_place(e) -> bool:
    """借用只能作用于**有地址的东西**（`docs/299` §3.1）：变量 / 字段 / 下标。

    `&(a + b)` 在 Rust 里合法（临时值也会落内存），Loment 的临时值是 SSA 值、没有
    地址 —— 所以这一格**明说不收**，而不是悄悄发一个指向临时槽的指针。
    """
    if isinstance(e, Ident):
        return True
    if isinstance(e, FieldAccess):
        return _is_place(e.obj)
    if isinstance(e, Index):
        return _is_place(e.obj)
    if isinstance(e, Un) and e.op == "*":
        # `*r` 是借用指向的**地方**：它已经有地址，所以显式重借 `&*r` / `&mut *r`
        # 合法（`docs/299` §3.4；`&mut` 局部的第二次使用就靠它）。
        return _is_place(e.expr)
    return False


def _borrows_of(e, out: dict[str, list[str]]) -> None:
    """收集表达式里的借用（**路径键** -> 借用种类列表，保留次数）。

    键是 `_place_key`：`a` / `a.x` / `a[0]`。于是 `f(&mut v.x, &mut v.y)` 不再被误判成
    “同一变量借了两次”，而 `f(&mut v.x, &mut v.x)` 会被判到。
    """
    if isinstance(e, Un) and e.op in ("&", "&mut"):
        k = _borrow_key(e.expr)
        if k is not None:
            out.setdefault(k, []).append(e.op)
        # `&&x` 里层也是一次借用
        _borrows_of(e.expr, out)
        return
    if isinstance(e, Call):
        for a in e.args:
            _borrows_of(a, out)
    elif isinstance(e, Bin):
        _borrows_of(e.left, out)
        _borrows_of(e.right, out)
    elif isinstance(e, Un):
        _borrows_of(e.expr, out)
    elif isinstance(e, Index):
        _borrows_of(e.obj, out)
        _borrows_of(e.idx, out)
    elif isinstance(e, FieldAccess):
        _borrows_of(e.obj, out)
    elif isinstance(e, ArrayLit):
        for it in e.items:
            _borrows_of(it, out)


def _check_borrows(args: list, line: int, errs: list[str]) -> None:
    """同一次调用里的借用冲突（E007），**按地方**而不是按变量名判。

    * 同一个键上既借又可变借 / 可变借两次 -> 报；
    * 两个键**重叠**（`a` 与 `a.x`）且任一侧是可变借 -> 报；
    * 不相交的字段（`v.x` 与 `v.y`）互不干扰。
    """
    b: dict[str, list[str]] = {}
    for a in args:
        _borrows_of(a, b)
    keys = sorted(b)
    for i, k in enumerate(keys):
        kinds = b[k]
        if len(set(kinds)) > 1:
            errs.append(f"{line}: 变量 {_place_name(k)} 在同一次调用里既被可变借用又被借用")
            continue
        if kinds.count("&mut") > 1:
            errs.append(f"{line}: 变量 {_place_name(k)} 被可变借用两次 (不允许别名)")
            continue
        for k2 in keys[i + 1:]:
            if not _place_overlap(k, k2):
                continue
            if "&mut" not in kinds and "&mut" not in b[k2]:
                continue
            if "&mut" in kinds and "&mut" in b[k2]:
                errs.append(f"{line}: 变量 {_place_name(k)} 被可变借用两次 (不允许别名)")
            else:
                errs.append(f"{line}: 变量 {_place_name(k)} 在同一次调用里既被可变借用又被借用")


def _is_int_const(e) -> bool:
    """**整型常量表达式**：只由整数字面量与整型算子组成（issue #703）。

    `expr_type` 对整数字面量返回 `None`（"由上下文定宽"），所以**全是字面量的算式**也返回
    `None`。`as` 那一格要问的是"这个操作数**是不是整型**" —— `(1 + 1)` 当然是，判 `None`
    就把它当成"不知道类型"，于是 `(1 << 20) as u64` 被说成"不是整型"，而同一式子带一个
    变量就放行。自举侧（`checker.lomt` 同处按 `chk_ty_is_int`）一直放行它，所以那还是
    一处**孪生分歧**：同一份源一个实现能编、另一个拒，而且报文说的是假的理由。

    **只对 `as` 那一格用它**，不动 `expr_type` 本身：`expr_type` 返回 `None` 有它自己的
    用处（绑定、实参按上下文定宽），在那儿硬塞一个宽度会让 `let x: u64 = (1 + 1) * 大数`
    这类式子走错路。
    """
    if isinstance(e, IntLit):
        return True
    if isinstance(e, Un):
        return e.op == "-" and _is_int_const(e.expr)
    if isinstance(e, Bin):
        return (e.op in ("+", "-", "*", "/", "%", "<<", ">>", "&", "|", "^")
                and _is_int_const(e.left) and _is_int_const(e.right))
    return False


#: 当前单元允许函数值 / 闭包 / 间接调用吗 —— `check()` 按生效维设置。
#: 参考实现**单线程编译**，所以用一个格子就够；不往下传参数是为了不让这个新概念
#: 出现在 `_walk_expr` 的四十多个递归调用点上（那会让每个调用点都可能漏传）。
_FP_ALLOWED: list[bool] = [False]

#: `docs/345` C3：函数值类型 -> 被取址的函数名集合。封闭世界的目标集；
#: 间接调用点按这个集合算调用边。
_FP_TARGETS: dict[str, set[str]] = {}
#: 一次检查里出现过的间接调用 `(类型, 行)`（用来判"目标集为空"）。
_FP_CALLS: list[tuple[str, int]] = []


def _fp_ok() -> bool:
    return _FP_ALLOWED[0]


def _fn_value_err(line: int, errs: list[str]) -> None:
    """`choose fp` 没开时，用到函数值/闭包的那一处点名报（`docs/348`）。"""
    errs.append(f"{line}: 使用函数值需要 `choose fp`（默认 `no_fp` 保持静态调用图）")


def _free_idents(e, out: set[str]) -> None:
    """表达式里出现的**名字**（闭包捕获分析用）；嵌套闭包的形参不算自由的。"""
    if isinstance(e, Ident):
        out.add(e.name)
    elif isinstance(e, Lambda):
        inner = {n for n, _ in e.params}
        sub: set[str] = set()
        _free_idents(e.body, sub)
        out |= (sub - inner)
    elif isinstance(e, Bin):
        _free_idents(e.left, out)
        _free_idents(e.right, out)
    elif isinstance(e, Un):
        _free_idents(e.expr, out)
    elif isinstance(e, Cast):
        _free_idents(e.expr, out)
    elif isinstance(e, Call):
        for a in e.args:
            _free_idents(a, out)
    elif isinstance(e, MethodCall):
        _free_idents(e.obj, out)
        for a in e.args:
            _free_idents(a, out)
    elif isinstance(e, Index):
        _free_idents(e.obj, out)
        _free_idents(e.idx, out)
    elif isinstance(e, FieldAccess):
        _free_idents(e.obj, out)
    elif isinstance(e, ArrayLit):
        for it in e.items:
            _free_idents(it, out)
    elif isinstance(e, StructLit):
        for _, fe in e.inits:
            _free_idents(fe, out)
    elif isinstance(e, EnumCtor):
        _free_idents(e.arg, out)
    elif isinstance(e, Fallback):
        _free_idents(e.value, out)
        _free_idents(e.default, out)
    elif isinstance(e, GenOf):
        _free_idents(e.expr, out)


def _ref_idents(e, out: set[str]) -> None:
    """被 `&名字` 取过地址的名字（闭包里 = 按借捕获）。"""
    if isinstance(e, Un):
        if e.op in ("&", "&mut") and isinstance(e.expr, Ident):
            out.add(e.expr.name)
        _ref_idents(e.expr, out)
    elif isinstance(e, Lambda):
        _ref_idents(e.body, out)
    elif isinstance(e, Bin):
        _ref_idents(e.left, out)
        _ref_idents(e.right, out)
    elif isinstance(e, Cast):
        _ref_idents(e.expr, out)
    elif isinstance(e, Call):
        for a in e.args:
            _ref_idents(a, out)
    elif isinstance(e, MethodCall):
        _ref_idents(e.obj, out)
        for a in e.args:
            _ref_idents(a, out)
    elif isinstance(e, Index):
        _ref_idents(e.obj, out)
        _ref_idents(e.idx, out)
    elif isinstance(e, FieldAccess):
        _ref_idents(e.obj, out)
    elif isinstance(e, ArrayLit):
        for it in e.items:
            _ref_idents(it, out)
    elif isinstance(e, StructLit):
        for _, fe in e.inits:
            _ref_idents(fe, out)
    elif isinstance(e, EnumCtor):
        _ref_idents(e.arg, out)
    elif isinstance(e, Fallback):
        _ref_idents(e.value, out)
        _ref_idents(e.default, out)


def _bind_lambda(e, want: str | None) -> None:
    """把期望类型里的形参类型填进闭包（缺省的那些）。**不改已写了的标注**。"""
    if not isinstance(e, Lambda) or want is None:
        return
    wf = _fn_ty_split(want)
    if wf is None or len(wf[0]) != len(e.params):
        return
    e.params = [(n, t if t is not None else wf[0][k])
                for k, (n, t) in enumerate(e.params)]


def _walk_expr(e, scope: dict[str, str], funcs: dict[str, Func], structs: dict[str, Struct],
               errs: list[str], enums: dict[str, EnumDecl] | None = None,
               lifetime: str = "lifetime_no") -> None:
    """结构性问题 (未声明变量 / 未知函数 / 结构体字段 / 枚举变体) 的递归报告。

    **这里没有档参数**（2026-10-16）：`lms` 曾经只喂 `Index` 那一支的 E028，而那条
    已经**升成语言规则**（`docs/205` §1.1 C5：字面量越界编译期拒）—— 见下面那一段的注解。
    另一个第 1 级检查（E029 用完再放）在 `_move_check` 里，它自己的参数自己带。
    """
    enums = enums or {}
    if isinstance(e, (IntLit, BoolLit, StrLit)):
        return
    if isinstance(e, Ident):
        if e.name in scope:
            return
        f = funcs.get(e.name)
        if f is not None:
            # 函数名在值位置（`docs/348`）。`extern fn` 走平台 ABI，与本语言的函数类型
            # 不是一回事，**不能**取成函数值。
            if getattr(f, "extern", False):
                errs.append(f"{e.line}: extern fn {e.name} 不能当函数值 —— 它走平台 ABI，"
                            f"与本语言的函数类型不是一回事")
            elif not _fp_ok():
                _fn_value_err(e.line, errs)
            else:
                _FP_TARGETS.setdefault(
                    _fn_ty_make([p.type for p in f.params], f.ret),
                    set()).add(f.name)
            return
        errs.append(f"{e.line}: 使用未声明的变量 {e.name}")
        return
    if isinstance(e, GenOf):
        _walk_expr(e.expr, scope, funcs, structs, errs, enums, lifetime)
        at = expr_type(e.expr, scope, funcs, structs)
        if at is not None and at not in INT_TYPES:
            errs.append(f"{e.line}: generation 的索引类型 {at}，应为整型")
        if getattr(e, "kind_id", -1) not in (-1, CAP_KIND_ID["revision"]):
            errs.append(f"{e.line}: generation 只用于 revision 域，"
                        f"能力 {e.cap} 是 {CAP_KIND_NAME.get(e.kind_id, '未声明')}")
        return
    if isinstance(e, Fallback):
        # `docs/296` §2.4：泛型形状 —— **恰好两个变体**，第一个（成功）带载荷、第二个
        # （失败）不带。预置的 `Option { Some(T), None }` 与 `Result { Ok(T), Err(E) }`
        # 都是这个形状，所以 `orelse` / `catch` 在检查器里是同一条规则；兜底值必须是
        # **载荷那个类型**。校验完把载荷类型写回节点 —— `expr_type` 没有枚举表。
        st = expr_type(e.value, scope, funcs, structs)
        ed = enums.get(st) if st is not None else None
        pty = None
        if ed is None:
            errs.append(f"{e.line}: `{e.kind}` 左侧是 {st or '未知类型'} —— 要两变体的枚举")
        elif len(ed.variants) != 2 or ed.variants[0] not in ed.payloads:
            errs.append(f"{e.line}: 枚举 {st} 不是 Option/Result 形状"
                        f"（要 `V(载荷), U` 两个变体）")
        else:
            pty = ed.payloads[ed.variants[0]]
            if e.kind == "catch_block":
                # `catch |e| { 表达式 }`（`docs/343`）：错误载荷绑在 `e` 上，
                # 块里那一个表达式要给出**与成功载荷同型**的兜底值。
                evt = ed.payloads.get(ed.variants[1])
                if evt is None:
                    errs.append(f"{e.line}: 枚举 {st} 的失败变体 {ed.variants[1]} 没有载荷，"
                                f"不能 `catch |e|`")
                else:
                    bscope = dict(scope)
                    bscope[e.bind] = evt
                    _walk_expr(e.default, bscope, funcs, structs, errs, enums, lifetime)
                    dt = expr_type(e.default, bscope, funcs, structs)
                    if dt is not None and dt != pty:
                        errs.append(f"{e.line}: `catch |{e.bind}|` 的值类型 {dt}，期望 {pty}")
            elif e.kind == "catch_return":
                # `catch return` 要把**错误载荷**原样装回去，没有载荷就装不了。
                if ed.payloads.get(ed.variants[1]) is None:
                    errs.append(f"{e.line}: 枚举 {st} 的失败变体 {ed.variants[1]} 没有载荷，"
                                f"不能用 `catch return`")
            else:
                dt = expr_type(e.default, scope, funcs, structs)
                if dt is not None and dt != pty:
                    errs.append(f"{e.line}: `{e.kind}` 的兜底值类型 {dt}，期望 {pty}")
        e.ty = pty
        _walk_expr(e.value, scope, funcs, structs, errs, enums, lifetime)
        # `catch_block` 的块体已经在**带绑定**的作用域里走过一遍了。
        if e.default is not None and e.kind != "catch_block":
            _walk_expr(e.default, scope, funcs, structs, errs, enums, lifetime)
        return
    if isinstance(e, EnumPath):
        if e.enum not in enums:
            errs.append(f"{e.line}: 未知枚举 {e.enum}")
        elif e.variant not in enums[e.enum].variants:
            errs.append(f"{e.line}: 枚举 {e.enum} 无变体 {e.variant}")
        return
    if isinstance(e, EnumCtor):
        ed = enums.get(e.enum)
        if ed is None:
            errs.append(f"{e.line}: 未知枚举 {e.enum}")
        elif e.variant not in ed.variants:
            errs.append(f"{e.line}: 枚举 {e.enum} 无变体 {e.variant}")
        elif e.variant not in ed.payloads:
            errs.append(f"{e.line}: 变体 {e.enum}::{e.variant} 无载荷，不能带参数")
        else:
            at = expr_type(e.arg, scope, funcs, structs)
            pt = ed.payloads[e.variant]
            if at is not None and at != pt:
                errs.append(f"{e.line}: 载荷类型 {at}，声明为 {pt}")
        _walk_expr(e.arg, scope, funcs, structs, errs, enums, lifetime)
        return
    if isinstance(e, Cast):
        _walk_expr(e.expr, scope, funcs, structs, errs, enums, lifetime)
        st = expr_type(e.expr, scope, funcs, structs)
        if st == "ptr" and e.type in ("u64", "i64"):  # M67: 指针转整数
            return
        if e.type == "ptr" and st in INT_TYPES:  # M83: 整数 -> 指针 (brk/mmap 取内存)
            return
        if st is None and _is_int_const(e.expr):  # 整型字面量/常量式按目标定宽
            # `ptr` 也算: 字面量的类型是 None, 所以上面那条 `e.type == "ptr" and st in
            # INT_TYPES` 够不着它 —— 于是 `0 as ptr`(空指针的惯用写法) 被当成非法目标。
            # 镜那边 (selfhost/checker.lomt, 同处按 `chk_ty_is_int`) 一直是放行的, 于是
            # 同一份源码**参考报错、打包版能编**。2026-09-15 由 lompi 的 `0 as ptr` 实测抓到。
            #
            # **`_is_int_const` 而不是 `IntLit`**（issue #703）：全是字面量的算式
            # （`(1 + 1)`、`(1 << 20)`、`(3 * 1024)`）也是整型，可 `expr_type` 按
            # "字面量由上下文定宽"给的是 `None` —— 于是 `as` 把它们说成"不是整型"，
            # 而同一式子带一个变量就放行。自举侧一直放行，那是一处**孪生分歧**。
            if e.type not in INT_TYPES and e.type != "ptr":
                errs.append(f"{e.line}: as 目标类型非法 {e.type}")
            return
        if st is None or not (st in INT_TYPES or st == "bool"):
            errs.append(f"{e.line}: as 只能作用于整型/布尔 (得到 {st})")
        elif e.type not in INT_TYPES and e.type != "bool":
            errs.append(f"{e.line}: as 目标类型非法 {e.type}")
        return
    if isinstance(e, Try):
        errs.append(f"{e.line}: ? 只能用于 let 绑定 (let x: T = e?;)")
        return
    if isinstance(e, MethodCall):
        _walk_expr(e.obj, scope, funcs, structs, errs, enums, lifetime)
        ot = expr_type(e.obj, scope, funcs, structs)
        fn = _method_fn(ot, e.name, funcs)
        if fn is None:
            errs.append(f"{e.line}: 类型 {ot} 没有方法 {e.name}（需要 impl 或类方法）")
        elif len(e.args) + 1 != len(fn.params):
            errs.append(f"{e.line}: 方法 {e.name} 需要 {len(fn.params) - 1} 个实参，得到 {len(e.args)}")
        for a in e.args:
            _walk_expr(a, scope, funcs, structs, errs, enums, lifetime)
        return
    if isinstance(e, Call):
        _vt = scope.get(e.name)
        _vtf = _fn_ty_split(_vt) if _vt is not None else None
        if _vtf is not None:
            # 间接调用（`docs/348`）：callee 是 `(A)->B` 类型的**局部**。
            if not _fp_ok():
                _fn_value_err(e.line, errs)
            else:
                _FP_CALLS.append((_vt, e.line))
            _fargs, _fret = _vtf
            if len(e.args) != len(_fargs):
                errs.append(f"{e.line}: {e.name} 需要 {len(_fargs)} 个实参，"
                            f"得到 {len(e.args)}")
            else:
                for a, wt in zip(e.args, _fargs):
                    _bind_lambda(a, wt)
                    at = expr_type(a, scope, funcs, structs)
                    if at is None:
                        if wt not in INT_TYPES and not _is_slice(wt):
                            errs.append(f"{e.line}: {e.name} 实参期望 {wt}，得到整型字面量")
                    elif not _type_compat(at, wt):
                        errs.append(f"{e.line}: {e.name} 实参类型 {at}，期望 {wt}")
            for a in e.args:
                _walk_expr(a, scope, funcs, structs, errs, enums, lifetime)
            return
        if e.name == "slice_len":  # M3: 切片长度
            if len(e.args) != 1:
                errs.append(f"{e.line}: slice_len 需要 1 个实参，得到 {len(e.args)}")
            else:
                at = expr_type(e.args[0], scope, funcs, structs)
                # `p: &[T; N]` 与别的下标访问同一条：自动解一层借用（`docs/299` §3.4）。
                seen = _deref_type(at)
                if seen is not None and not (_is_slice(seen) or _is_array(seen)):
                    errs.append(f"{e.line}: slice_len 实参 {at} 不是数组或切片")
            for a in e.args:
                _walk_expr(a, scope, funcs, structs, errs, enums, lifetime)
            return
        if e.name == "print_num" and getattr(e, "tur2", False):
            # `docs/296` §2.7：实参是**任意整型**（字面量也可以），发射时按符号扩到 i64。
            if len(e.args) != 1:
                errs.append(f"{e.line}: 内建 print_num 需要 1 个实参，得到 {len(e.args)}")
            else:
                at = expr_type(e.args[0], scope, funcs, structs)
                if at is not None and at not in INT_TYPES:
                    errs.append(f"{e.line}: 内建 print_num 实参期望整型，得到 {at}")
                _walk_expr(e.args[0], scope, funcs, structs, errs, enums, lifetime)
            return
        if e.name == "str_num":
            # `docs/337`：实参是**任意整型**（字面量也可以）；发射时按符号扩到 i64。
            if len(e.args) != 1:
                errs.append(f"{e.line}: 内建 str_num 需要 1 个实参，得到 {len(e.args)}")
            else:
                at = expr_type(e.args[0], scope, funcs, structs)
                if at is not None and at not in INT_TYPES:
                    errs.append(f"{e.line}: 内建 str_num 实参期望整型，得到 {at}")
                _walk_expr(e.args[0], scope, funcs, structs, errs, enums, lifetime)
            return
        if e.name in ("str_show", "str_repr"):
            # `docs/341`：插值孔收 `str` / `bool` / 任意整型。`str_repr` 与 `str_show`
            # 收同一组实参（整型与布尔的表示相同，`str` 的差别在发射时才分）。
            if len(e.args) != 1:
                errs.append(f"{e.line}: 内建 {e.name} 需要 1 个实参，得到 {len(e.args)}")
            else:
                at = expr_type(e.args[0], scope, funcs, structs)
                if at is not None and at not in INT_TYPES and at not in ("str", "bool"):
                    errs.append(f"{e.line}: 内建 {e.name} 实参期望 str / bool / 整型，得到 {at}")
                _walk_expr(e.args[0], scope, funcs, structs, errs, enums, lifetime)
            return
        sig = _builtin_sig(e)
        if sig is not None:
            want_t, _ret = sig
            if len(e.args) != len(want_t):
                errs.append(f"{e.line}: 内建 {e.name} 需要 {len(want_t)} 个实参，得到 {len(e.args)}")
            else:
                for a, wt in zip(e.args, want_t):
                    at = expr_type(a, scope, funcs, structs)
                    if at is None:
                        if wt not in INT_TYPES:
                            errs.append(f"{e.line}: 内建 {e.name} 实参期望 {wt}，得到整型字面量")
                    elif at != wt:
                        errs.append(f"{e.line}: 内建 {e.name} 实参类型 {at}，期望 {wt}")
                # M84 （docs/245）: 入口那三条 —— **是字面量**、**名字合法**、**是本单元里
                # 恰好一个形参的函数**。三条都在编译期判得出来，那正是"直接调用"买到的东西：
                # 产物里写的是一条写死的调用边（`call @名字`），不是运行期取得到的值。
                # 形参个数那一条不是洁癖 —— 子线程只压**一个**实参，入口要是声明了两个，
                # 第二个读到的是栈上的垃圾，那是**静默错编**，比报错坏得多。
                # （消息措辞是按 `loment_diag.RULES` 的正则挑的：分类只看消息，不看调用点。）
                if e.name == "thread_spawn" and not isinstance(e.args[0], StrLit):
                    errs.append(
                        f"{e.line}: 内建 thread_spawn 实参 1 必须是**字符串字面量** —— 它是"
                        f"编译期的名字（产物里是一条直接调用边），不是运行期取得到的值")
                elif e.name == "thread_spawn":
                    ent = e.args[0].value
                    if not _is_fn_name(ent):
                        errs.append(
                            f"{e.line}: 内建 thread_spawn 实参 1 不是合法的函数名: {ent!r}")
                    elif ent not in funcs:
                        errs.append(
                            f"{e.line}: thread_spawn 的入口 {ent} 是未定义的函数"
                            f"（入口必须是本单元里写着的、能被直接调用的 Loment 函数）")
                    elif len(funcs[ent].params) != 1:
                        errs.append(
                            f"{e.line}: thread_spawn 的入口 {ent} 需要 1 个实参，"
                            f"得到 {len(funcs[ent].params)}（子线程只压一个槽）")
        elif e.name not in funcs:
            errs.append(f"{e.line}: 调用未定义的函数 {e.name}（跨模块调用需要 pub）")
        else:
            params = funcs[e.name].params
            _check_borrows(e.args, e.line, errs)  # M5
            if len(e.args) != len(params):
                errs.append(f"{e.line}: {e.name} 需要 {len(params)} 个实参，得到 {len(e.args)}")
            else:
                for a, p in zip(e.args, params):
                    _bind_lambda(a, p.type)           # 实参位置的闭包从形参类型推
                    at = expr_type(a, scope, funcs, structs)
                    if at is None:
                        if p.type not in INT_TYPES and not _is_slice(p.type):
                            errs.append(f"{e.line}: {e.name} 实参期望 {p.type}，得到整型字面量")
                    elif _type_compat(at, p.type):
                        pass
                    elif _is_slice(p.type) and _is_array(at) and _slice_elem(p.type) == _array_elem(at):
                        pass  # 数组 -> 切片 协变 (M3)
                    elif _is_slice(p.type) and _is_slice(at) and _slice_elem(p.type) == _slice_elem(at):
                        if _is_mut_slice(p.type) and not _is_mut_slice(at):
                            errs.append(f"{e.line}: {e.name} 形参要求可变切片，实参是只读切片")
                        # 可变 -> 只读 允许
                    else:
                        errs.append(f"{e.line}: {e.name} 实参类型 {at}，期望 {p.type}")
        for a in e.args:
            _walk_expr(a, scope, funcs, structs, errs, enums, lifetime)
        return
    if isinstance(e, Lambda):
        if not _fp_ok():
            _fn_value_err(e.line, errs)
        ptypes: list[str] = []
        for n, ty in e.params:
            if ty is None:
                errs.append(f"{e.line}: 闭包形参类型推不出来 —— 写 (x: T) => …，"
                            f"或把它用在有标注的位置")
                return
            if not _type_ok(ty, set(TYPES) | set(structs)):
                errs.append(f"{e.line}: 未知类型 {ty}（闭包形参 {n} 的类型）")
                return
            ptypes.append(ty)
        # 闭包里**只有**形参与捕获在作用域里 —— 不能拿外层的 scope 直接当起点，
        # 否则每个外层变量都"已经在作用域里"，捕获集永远是空的。
        inner: dict[str, str] = {}
        for n, ty in e.params:
            inner[n] = ty
        # 捕获：自由名字里，外层作用域有的就是捕获。默认按值；被 `&名字` 取过的按借。
        free: set[str] = set()
        _free_idents(e.body, free)
        refs: set[str] = set()
        _ref_idents(e.body, refs)
        caps: list[tuple[str, str, bool]] = []
        for n in sorted(free):
            if n in inner or n in funcs or n in structs or n in TYPES:
                continue
            ty = scope.get(n)
            if ty is None:
                continue                       # 交给 body 的走查报"未声明"
            by_ref = n in refs
            if ty not in INT_TYPES and ty not in ("bool", "ptr"):
                errs.append(f"{e.line}: 闭包按值捕获的类型 {ty} 还不支持 —— "
                            f"v1 只收整型 / bool / ptr")
                continue
            caps.append((n, ty, by_ref))
            inner[n] = ty
        e.captures = caps
        _walk_expr(e.body, inner, funcs, structs, errs, enums, lifetime)
        _lt = expr_type(e, inner, funcs, structs)
        if _lt is not None:
            # 闭包也是封闭世界里的一个目标（运行期名是 `__lam_*`，这里只记类型集）。
            _FP_TARGETS.setdefault(_lt, set()).add(f"lambda:{e.line}")
        return
    if isinstance(e, StructLit):
        st = structs.get(e.name)
        if st is None:
            errs.append(f"{e.line}: 未知结构体 {e.name}")
            return
        if getattr(st, "is_class", False) and getattr(st, "class_abstract", False):
            errs.append(f"{e.line}: 抽象类 {e.name} 不能实例化")
            return
        want = {n: t for n, t in _class_user_fields(st)}
        got: set[str] = set()
        for fn, fe in e.inits:
            if getattr(st, "is_class", False) and fn == CLASS_VTABLE_FIELD:
                errs.append(f"{e.line}: {e.name}.{CLASS_VTABLE_FIELD} 由编译器填")
            elif fn not in want:
                errs.append(f"{e.line}: 结构体 {e.name} 无字段 {fn}")
            elif fn in got:
                errs.append(f"{e.line}: 结构体 {e.name} 字段 {fn} 重复初始化")
            got.add(fn)
            _walk_expr(fe, scope, funcs, structs, errs, enums, lifetime)
        for fn in want:
            if fn not in got:
                errs.append(f"{e.line}: 结构体 {e.name} 缺字段 {fn}")
        return
    if isinstance(e, FieldAccess):
        _walk_expr(e.obj, scope, funcs, structs, errs, enums, lifetime)
        ot = _deref_type(expr_type(e.obj, scope, funcs, structs))
        st = structs.get(ot) if ot else None
        if st is None:
            errs.append(f"{e.line}: 对非结构体类型取字段 .{e.name}")
        elif not any(fn == e.name for fn, _ in st.fields):
            errs.append(f"{e.line}: 结构体 {ot} 无字段 {e.name}")
        return
    if isinstance(e, ArrayLit):
        if not e.items:
            errs.append(f"{e.line}: 数组字面量不能为空")
        ts = []
        for it in e.items:
            _walk_expr(it, scope, funcs, structs, errs, enums, lifetime)
            ts.append(expr_type(it, scope, funcs, structs))
        concrete = {t for t in ts if t is not None}
        if len(concrete) > 1:
            errs.append(f"{e.line}: 数组字面量元素类型不一致: {sorted(concrete)}")
        elif concrete and any(t is None for t in ts) and not all(t in INT_TYPES for t in concrete):
            errs.append(f"{e.line}: 数组字面量元素类型不一致 (整型字面量混入 {sorted(concrete)[0]})")
        return
    if isinstance(e, Index):
        _walk_expr(e.obj, scope, funcs, structs, errs, enums, lifetime)
        _walk_expr(e.idx, scope, funcs, structs, errs, enums, lifetime)
        # 借用自动解一层（`docs/299`）：`p: &[u32; 2]` 的 `p[0]` 与 `a[0]` 同义。
        ot = _deref_type(expr_type(e.obj, scope, funcs, structs))
        if ot is None or not (_is_array(ot) or _is_slice(ot)):
            errs.append(f"{e.line}: 对非数组/切片类型取下标")
        it = expr_type(e.idx, scope, funcs, structs)
        if it is not None and it not in INT_TYPES:
            errs.append(f"{e.line}: 下标类型 {it}，应为整型")
        # **E028**：**字面量下标越过定长数组的界**当场拒。
        #
        # **2026-10-16 起它不再看 `lms`**（issue #18）。原先这条只在 `choose lms_open`
        # 时发 —— 那是当时**开发通道的中间态**（`docs/253` §14.2；旧取值 2026-10-18 已
        # 删除，改成四档后 `lms` 随 0.1.5 进发行版），于是发行版里的用户拿不到它。
        # 可它本来就不是一条 LMS 检查：`docs/205` §1.1 C5
        # 早就把「越界访问在**字面量**时编译期拒」写成语言规则，只是那一格**只覆盖
        # `guard`**（`docs/146` §3：`guard cap(9)` 对域 `[0..4]` 是编译错误）。
        # 同一个"字面量越界"，两个构造两个答案 —— 那正是 issue #18 点名的那处不一致。
        # 于是它升成语言规则：**默认档也拒**（`docs/253` §14.2 那条"默认档一个字的检查都
        # 不加"说的是 LMS 那几级，与这条语言规则不是一回事）。
        #
        # 为什么这一格值得拒：实测（`docs/253` §4.4）：`let x: u32 = a[10]` 配 `[u32; 4]`
        # 发出来的是 `getelementptr inbounds [4 x i32], ptr %a.addr, i32 0, i32 10`，
        # 而 `inbounds` 在 LLVM IR 里**恰是"越界即 UB"的标记**。
        #
        # 只对**定长数组**成立：切片 `[T]` 的长度是运行期的，界不是编译期常量 ——
        # 那一半的裁决见 `docs/205` §1.1 C5（`lms_open` 按站点发内联界检查；默认档
        # 不检查，用 `slice_len` + 一个显式的 `if` 自己挡）。
        if ot is not None and _is_array(ot) and isinstance(e.idx, IntLit):
            n = _array_len(ot)
            if e.idx.value >= n:
                # **码不写进正文**（`#486`）：渲染器在头一行已经印了 `error[E028]`，
                # 正文再写一次就是同一件事印两遍。分类靠的是这句话本身
                # （`loment_diag.RULES` 匹配的是"越过定长数组的界"），不是前缀。
                errs.append(f"{e.line}: 下标 {e.idx.value} 越过定长数组的界"
                            f"（{ot} 的长度是 {n}）")
        return
    if isinstance(e, Un):
        if e.op in ("&", "&mut") and isinstance(e.expr, Ident) \
                and e.expr.name not in scope and e.expr.name in funcs:
            # `&fn` 与裸名字是**同一个值**（`docs/348`）；类型由 `expr_type` 给。
            if getattr(funcs[e.expr.name], "extern", False):
                errs.append(f"{e.line}: extern fn {e.expr.name} 不能当函数值 —— 它走平台 ABI，"
                            f"与本语言的函数类型不是一回事")
            elif not _fp_ok():
                _fn_value_err(e.line, errs)
            return
        _walk_expr(e.expr, scope, funcs, structs, errs, enums, lifetime)
        if e.op in ("&", "&mut"):
            inner = expr_type(e.expr, scope, funcs, structs)
            if lifetime == "lifetime_no":
                if inner is None or not _is_array(inner):
                    errs.append(f"{e.line}: {e.op} 只能作用于数组 (得到 {inner})")
            elif inner is None:
                errs.append(f"{e.line}: 借用的目标类型未知（{e.op}）")
            elif not _is_place(e.expr):
                errs.append(
                    f"{e.line}: {e.op} 只能作用于变量、字段或下标 —— "
                    f"没有临时值可以借（Rust 允许 `&(a + b)`，Loment 的临时值不落内存）")
        elif e.op == "*":
            inner = expr_type(e.expr, scope, funcs, structs)
            if inner is None or (not _is_ref(inner) and inner != "ptr"):
                errs.append(f"{e.line}: `*` 只能解引用借用或 `ptr`（得到 {inner}）")
        return
    if isinstance(e, Bin):
        _walk_expr(e.left, scope, funcs, structs, errs, enums, lifetime)
        _walk_expr(e.right, scope, funcs, structs, errs, enums, lifetime)
        # **两个整型操作数必须有一个公共类型**（`_common_type`）。没有就点名报 ——
        # 让发射器"挑一个"就是替用户改数：`#133` 里原先挑的是**左操作数**的类型，
        # 于是 `x:i32 + y:i64` 在 32 位里算，同一个子表达式一处等于 2³¹、一处为负。
        # 字面量的类型是 None（按上下文定宽），不参与这条 —— `x:u64 + 1` 照旧。
        lt = expr_type(e.left, scope, funcs, structs)
        rt = expr_type(e.right, scope, funcs, structs)
        if lt in INT_TYPES and rt in INT_TYPES and e.op not in ("<<", ">>") \
                and _common_type(lt, rt) is None:
            errs.append(
                f"{e.line}: 表达式类型 {lt} 与 {rt} 没有公共类型 —— 两个都装不下对方"
                f"（`{lt}` 装不下 `{rt}` 的全部取值，反过来也一样）。"
                f"写 `as` 说清这一处用哪一个：`… as {lt}` 或 `… as {rt}`")
        return


#: `use <名字>` 的搜索根 (相对仓库根, 按序找 `<名字>.lomt`)。
#: **只解析 .lomt** —— 名字形式是给 L1 模块用的; L0 布局 (`*.lom`) 继续走路径形式,
#: 于是不存在"这个名字算 L0 还是 L1"的歧义。顺序: 标准库在前, 后面三个覆盖仓库自身。
#: 这四个根是**仓库自己的纪律** (名字不许重), 见 `resolve_name` 第 3 层。
NAME_ROOTS = ("loment/lib", "loment/examples", "loment/selfhost", "loment/tools", "loment/lspe")
#: 工具链自己拥有的包名 (#980): 项目本地的 `deps/<名字>/` 不许顶掉它们 —— 否则一个
#: 注册表里叫 `std` 的包就替换掉整个标准库。与 `lompi/lpi_cli.lomt` 的
#: `pkg_reserved_name`、`loment/selfhost/driver.lomt` 的 `name_reserved` **一起改**。
RESERVED_PACKAGE_NAMES = frozenset(("std", "libl", "host", "internet", "os"))
#: `pkg.lomp` 里"这是工具链自带的标准库"的标记（`docs/331`）。**不是密码学签名** ——
#: 它是声明；配合内容哈希与发行签名才有意义。
LOMENT_ITEM = "LomentItem"
#: L0 布局的**唯一**后缀。**L1 没有专属后缀** —— 路径形式里"不是 .lom 就是 L1 模块",
#: 所以 `use "x.foo"` 是合法的 L1 导入 (用户 2026-09-16 定)。名字形式找的文件后缀见
#: `L1_EXT`, 那个是可以配的 (`loment.conf`)。
L0_EXT = ".lom"
#: 名字形式 `use <名字>` 找的文件后缀。默认 `.lomt`; 可由工具链旁边的 `loment.conf`
#: 的 `source_ext()` 改写 (见 `source_ext_of`)。
DEFAULT_L1_EXT = ".lomt"

#: 项目本地的依赖目录 —— lompi `plan/install --into deps` 的落点:
#: `<项目根>/deps/<名字>/<名字>.lomt`。项目根 = 入口文件所在目录 (docs/168 §4.1)。
LOCAL_DEPS = "deps"
#: 工具链**随包自带**的库, 按 lompi 的 store 布局放: `<工具目录>/../share/lompi/store/`。
#: 有它, 装在用户机器上 (没有仓库、也没有 `deps/`) 时 `use std` 才命中得了 ——
#: 用户 2026-09-16 定: "像 python/java 那样, 简单方便"。
TOOLCHAIN_STORE = ("share", "lompi", "store")
#: **开发 checkout** 里 store 的位置 —— `<仓根>/lompi/store`。发布包把它拷到
#: `share/lompi/store` 去, 所以那条路 (`TOOLCHAIN_STORE`) 才是给装出来的前缀用的;
#: 这一条是给"在本仓里编译"用的 (见 `store_roots`)。
STORE_IN_REPO = Path("lompi") / "store"
#: 单个文件的 `use` 条数上限 (路径形式 + 名字形式合起来算)。
#: **超限报错, 绝不静默丢** —— 自举镜的暂存区原先按 8 条布局, 超出的直接丢掉, 而参考
#: 实现无上限: 同一份源码两个实现给出**不同的单元** (2026-09-16 发现, 语料里没有超过
#: 3 条的用例, 所以一直没暴露)。抬到 300 是让 std 那种多模块门面装得下。
MAX_USE = 300


def _conf_ext_from_tokens(toks: list) -> str | None:
    """从词法流里取 `source_ext` 之后**第一个字符串字面量** (去掉两端引号)。

    用**词法器**而不是解析器, 与 `lompi` 读 `lompi.conf` / `pkg.lomp` 的做法一致 (它那里是
    `lex_find_label`): 配置文件里常常是一堆注释加一行标签, 为它套一个完整 parser 不值得,
    而且"注释里的同名字符串误命中"这件事词法器天然就不会犯。**自举镜用同一条规则**
    (`driver.lomt:cfg_source_ext`), 两边必须一起改。
    """
    for i, t in enumerate(toks):
        if t.kind != "ident" or t.val != "source_ext":
            continue
        for t2 in toks[i + 1:]:
            if t2.kind == "string":
                v = t2.val          # 这里的 `val` 已经去掉引号 (自举镜的 token 是**原始跨度**,
                                    # 含引号, 它那边自己剥 —— 两边的差别只在这一层, 别互相抄)
                if not v.startswith(".") or "\\" in v:
                    return None     # 不以 `.` 开头 = 没配; 带转义的也拒 —— 后缀是文件名的一段,
                                    # 不该有转义, 而"转义解不解"正是两个实现最容易分叉的地方
                return v
        return None      # 有标签但后面没有字符串 = 没配
    return None


#: `loment` **官方**的命令名（`docs/223` §3.3）：注册成这些名字的命令**直接拒**。
#:
#: **为什么编译器要管这件事**：启动器是"官方优先"的（`docs/169` §3b）—— `loment version`
#: 永远走官方那份，`PATH` 上的 `loment-version` 顶不掉。所以撞名的命令**永远跑不到**：
#: 编得过、装得上、敲了没反应。用户 2026-10-09 定的处置是**编的时候就拦住**
#: （"撞官方确定的名称直接报错，这是非法 token，不能被编译构建"）。
#:
#: **这份表是手抄的一份 38 条清单，所以有一条判据钉着它**（`tools/loment_register_test.py`：
#: 逐条等于 `loment commands` 打出来的那批）。官方加一条命令而这里没跟上 -> 那条红。
#: 自举镜在 `loment/selfhost/driver.lomt` 的 `cmd_reserved`，**同一份表，两处一起改**。
RESERVED_COMMANDS = (
    "about", "build", "builtins", "caps", "cat", "check", "cheat", "codes", "color",
    "commands", "count", "doc", "doctor", "env", "example", "examples", "explain", "fmt",
    "fns", "grep", "hash", "help", "ir", "keywords", "ls", "lsp", "new", "run", "skill",
    "stat", "syntax", "todo", "tokens", "tools", "tree", "types", "version", "where",
)


def valid_command_name(name: str) -> bool:
    """命令名合不合法（`docs/223` §3.4：名字是**平的**）。

    启动器按**文件名**找命令（`loment mycmd` -> `PATH` 上的 `loment-mycmd`），所以名字里
    出现路径分隔符、空格、或什么都不能有——拼出来的那个文件名要么指到别处、要么根本不是
    一个可靠的路径。只收 `[A-Za-z0-9_-]`，非空、带长度上限（与 `PATH` 上的文件名同一条规矩）。
    """
    if not name or len(name) > 64:
        return False
    return all(c.isascii() and (c.isalnum() or c in "-_") for c in name)


def _brace_close(toks: list, b: int) -> int:
    """与 `toks[b]`（一个 `{`）**配对**的那个 `}` 的下标；配不上返回 -1。"""
    depth = 1
    j = b + 1
    n = len(toks)
    while j < n and depth > 0:
        if toks[j].kind == "punct":
            if toks[j].val == "{":
                depth += 1
            elif toks[j].val == "}":
                depth -= 1
        j += 1
    return j - 1 if depth == 0 else -1


def _reg_one_fn(toks: list, b: int) -> bool:
    """`register <名字> { … }` 那个块的形状：**恰好一个函数**（`docs/223` §3.3）。

    **为什么钉死这一条**（与自举镜 `lex_reg_one_fn` 同源）：块那层壳对"按深度走"的读者
    （`potato` 收函数那两趟，将来还会有）是**可见**的，而语义上它是**透明**的（块里的函数
    就是顶层函数 —— 参考实现按 AST 收，根本没有这一层）。钉成"只有一个函数"之后，需要
    "看穿这层壳"的地方就只剩**函数**那两处；别的条目（`const` / `impl` / `use`）**进不来** ——
    它们会被判成形状不对，而不是在某一侧被悄悄丢掉。

    `toks[b]` 是块的 `{`。
    """
    n = len(toks)
    f = b + 1
    if f < n and toks[f].kind == "ident" and toks[f].val == "pub":
        f += 1
    if f >= n or toks[f].kind != "ident" or toks[f].val != "fn":
        return False                       # 块里第一样东西不是函数
    e = _brace_close(toks, b)
    if e < 0:
        return False                       # 块没有收尾
    body = f + 1
    while body < n and not (toks[body].kind == "punct" and toks[body].val == "{"):
        if toks[body].kind == "punct" and toks[body].val == ";":
            return False                   # 签名式（没有体）—— 命令体必须有体
        body += 1
    if body >= n:
        return False
    # 函数体的 `}` **紧贴**块的 `}`（块里除它之外什么都没有，前面只有可选的 `pub`）——
    # 注意不是"同一个 `}`"：块的收尾在函数体收尾的**后一格**。
    return _brace_close(toks, body) == e - 1


def command_label_from_tokens(toks: list) -> tuple[int, "str | None", str]:
    """从词法流里取**命令声明**（`docs/223`），两种写法：

      * 形态 B：`pub fn loment_command() -> str { return "x"; }`
      * 形态 A：`register x { … }` —— 名字就在语法里，块里是这条命令的条目

    返回 `(行号, 名字, 拒绝的原因)`：

      * 没写这个标签 -> `(0, None, "")` —— 这个单元不是一条命令，一切照旧；
      * 写了、名字取出来了 -> `(行, "x", "")`；
      * 写了但形状不对 -> `(行, None, 原因)` —— **不能当成"没声明"**：那样写错一个字母
        就会静默地编出一个普通的 `_start` 程序，而这正是本仓反复要消灭的东西。

    **读法与 `_conf_ext_from_tokens` 同源**（词法器扫标签，不套完整 parser）。比它多两条
    约束，都是"在真实单元里不误命中"必须的：

      * 标签后面**必须紧跟 `(`** —— 命令声明是个**函数**。不加这条的话，一个叫 `command`
        的变量后面随便哪个字符串都会被当成命令名；
      * 名字取**函数体顶层** `return` 后面紧跟的那个字符串字面量 —— 不是"体里第一个
        字面量"。差别实测得到：`let s: str = "x"; return s;` 那种写法在松规则下会**扫到
        `"x"` 并当成命令名**，而它根本不是常量（名字是**扫**出来的，不是算出来的）。宁拒勿猜。

    形态 A 那边只多一条约束：`register` 后面必须**真的是一个名字**（`fn register(…)` 那种
    下一个 token 是 `(`，不是本构造，直接放过）—— 误命中的面因此只剩 `register <名字>`。
    **不做深度判断**：扫出第一个就停，于是块里再套一个 `register` 自然被忽略（只认最外层
    那个），两个实现因此不必各写一套嵌套规则。

    **自举镜用同一条规则**（`loment/selfhost/lexer.lomt` 的 `lex_cmd_find`），两边必须一起改
    —— 与 `source_ext` 那条棘轮同源（`docs/158`：「两个实现的读法必须逐字节同源」）。
    """
    for i, t in enumerate(toks):
        if t.kind != "ident":
            continue
        if t.val == "register":  # 形态 A
            if i + 1 >= len(toks):
                continue
            n1 = toks[i + 1]
            if n1.kind == "ident":
                name = n1.val
            elif n1.kind == "string":
                # 名字里要带 `-`（合法名字的字符集是 `[A-Za-z0-9_-]`）就得写字符串 ——
                # `val` 已经去掉引号（自举镜那边是原始跨度、它自己剥）。
                name = n1.val
            else:
                continue          # `fn register(…)` 那种：下一个不是名字，不是本构造
            if i + 2 >= len(toks) or toks[i + 2].kind != "punct" or toks[i + 2].val != "{":
                return t.line, None, "名字后面要跟 `{`"
            if not _reg_one_fn(toks, i + 2):
                return t.line, None, "块里要**恰好一个函数**"
            return t.line, name, ""
        if t.val != "loment_command":
            continue
        if i + 1 >= len(toks) or toks[i + 1].kind != "punct" or toks[i + 1].val != "(":
            continue
        j = i + 2
        while j < len(toks) and not (toks[j].kind == "punct" and toks[j].val == "{"):
            if toks[j].kind == "punct" and toks[j].val == ";":
                return t.line, None, "没有函数体"
            j += 1
        if j >= len(toks):
            return t.line, None, "没有函数体"
        depth = 1
        k = j + 1
        while k < len(toks) and depth > 0:
            tk = toks[k]
            if tk.kind == "punct" and tk.val == "{":
                depth += 1
            elif tk.kind == "punct" and tk.val == "}":
                depth -= 1
            elif (depth == 1 and tk.kind == "ident" and tk.val == "return"
                    and k + 1 < len(toks) and toks[k + 1].kind == "string"):
                # `val` 已经去掉引号（自举镜那边是原始跨度、含引号，它自己剥 —— 这个差别
                # 只在这一层，别互相抄，与 `_conf_ext_from_tokens` 那条注解同源）。
                return t.line, toks[k + 1].val, ""
            k += 1
        return t.line, None, "函数体里没有 `return \"…\";`"
    return 0, None, ""


def source_ext_of(proj: Path | None, tool_dir: Path | None) -> str:
    """名字形式 `use <名字>` 找的文件后缀: **项目自己那份 `loment.conf` 优先**, 再工具链
    旁边那份, 都没配就是 `DEFAULT_L1_EXT`（`.lomt`）。

    配置就是**一份 Loment 源码** —— 与 `lompi.conf` / `pkg.lomp` 同一种形状, 只认一个标签:

        pub fn source_ext() -> str { return ".foo"; }

    读不出来（没文件 / 没这个标签 / 后面不是字符串）一律当没配 —— 配置文件坏掉不该让编译
    炸。后缀必须以 `.` 开头, 否则也当没配: 写错一个字母就把名字形式指到一堆奇怪的文件上,
    不如退回默认那个。
    """
    for d in (proj, tool_dir):
        if d is None:
            continue
        conf = d / "loment.conf"
        if not conf.is_file():
            continue
        try:
            ext = _conf_ext_from_tokens(lomc.lex(conf.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001  (读不动 = 没配, 不是编译错误)
            continue
        if ext:
            return ext
    return DEFAULT_L1_EXT


def _ext_chain(ext: str) -> tuple[str, ...]:
    """候选后缀, 按优先级。配了自定义后缀就**再兜一个默认 `.lomt`** —— 项目把自己的源
    改成 `.foo` 之后，工具链自带的那些模块仍然是 `.lomt`，名字形式得两个都找得到。"""
    return (ext,) if ext == DEFAULT_L1_EXT else (ext, DEFAULT_L1_EXT)


def _store_pick(store: Path, name: str, ext: str) -> Path | None:
    """自带 store 里取 `<store>/<名字>/<版本>/<名字><后缀>`; 没有这个包返回 None。

    版本那一层**只允许一个**: 编译器不做版本选择 (docs/168 §4.2 —— 多版本是"物化"那层
    解决的, 编译器完全不需要知道版本存在)。有多个就明说并指向 `deps/`, 不猜。
    """
    pkg = store / name
    if not pkg.is_dir():
        return None
    vers = sorted(d.name for d in pkg.iterdir() if d.is_dir())
    if not vers:
        return None
    if len(vers) > 1:
        raise LomError(1, 1, f"自带的库里 {name} 有 {len(vers)} 个版本 ({', '.join(vers)})"
                             f" —— 编译器不做版本选择, 要指定版本就用 deps/{name}/")
    return pkg / vers[0] / f"{name}{ext}"


def _pkg_module_hits(base: Path | None, name: str, exts: tuple[str, ...],
                     versioned: bool) -> list[Path]:
    """`<名字><后缀>` 作为**包内模块**的候选: 遍历 `<base>/*/` 下每一个包。

    包有两种布局, 由 `versioned` 选一种 (与 `deps/` 和 store 各自的形状对齐):

      * `versioned=False` —— `<base>/<包>/<名字><后缀>` (项目本地 `deps/`, lompi 落点)
      * `versioned=True`  —— `<base>/<包>/<版本>/<名字><后缀>` (随包 store)

    **为什么要这一层**: 包是"一个目录", 目录里除了与包同名的那个入口模块, 还有别的模块
    (`std/vec.lomt`、`host/fs.lomt`)。没有这一层, 包内模块**只有一个入口够得着** ——
    而那个入口把整包拖进同一个单元, 于是 128 个模块挤在**平的**发射符号空间里 (冲突)
    且编译代价按模块数的超线性涨 (实测自举侧 n=64 已 187 秒)。按模块取是唯一实用的路。

    多版本包**跳过**: 那是包入口那一层报的事 (编译器不做版本选择), 这里再报一次只会
    把同一件事说两遍。
    """
    if base is None or not base.is_dir():
        return []
    hits: list[Path] = []
    for pkg in sorted(p for p in base.iterdir() if p.is_dir()):
        d = pkg
        if versioned:
            vers = sorted(v for v in pkg.iterdir() if v.is_dir())
            if len(vers) != 1:
                continue
            d = vers[0]
        for e in exts:
            if (d / f"{name}{e}").exists():
                hits.append(d / f"{name}{e}")
                break
    return hits


def store_roots(root: Path, tool_dir: Path | None) -> list[Path]:
    """随包自带 store 的候选根, **按序** (第一个有命中的赢, 与层内"先命中先用"同规矩):

      1. `<工具目录>/../share/lompi/store` —— **装出来的前缀**。`bin/loment` 旁边就是
         `share/lompi/store/`, 这是发布包的形状 (`loment_dist.STORE_DIR`)。
      2. `<仓根>/lompi/store` —— **开发 checkout**。仓里 store 直接在 `lompi/` 下, 不摆
         `share/` 那一层 —— 那一层是打包时拷出来的。没有这一条, 在本仓里写 `use vec`
         一律 E018, 而"本仓能不能用 std"正是加它要回答的问题。

    两条都**必须存在**才进候选 (不存在就跳过), 所以发布包里第 2 条自然落空。

    **`LOMENT_NO_STORE=1` 让这一层整体消失**（`docs/331`）：编裸金属时不该有任何
    "顺手拉一份标准库"的可能。此时名字解析只剩 `deps/` 与内置四根。
    """
    if _env_truthy("LOMENT_NO_STORE"):
        return []
    out: list[Path] = []
    if tool_dir is not None:
        out.append(tool_dir.parent.joinpath(*TOOLCHAIN_STORE))
    out.append(root / STORE_IN_REPO)
    seen: set[Path] = set()
    uniq: list[Path] = []
    for d in out:
        try:
            k = d.resolve()
        except OSError:
            continue
        if k in seen or not d.is_dir():
            continue
        seen.add(k)
        uniq.append(d)
    return uniq


def _in_store_root(importer: Path | None, stores: list[Path]) -> bool:
    """导入方这个文件**是不是住在商店的包里**。见 `resolve_name` 的 §归属。"""
    if importer is None:
        return False
    try:
        p = Path(importer).resolve()
    except OSError:
        return False
    for s in stores:
        try:
            p.relative_to(s.resolve())
            return True
        except (ValueError, OSError):
            continue
    return False


def resolve_name(name: str, root: Path, proj: Path | None = None,
                 tool_dir: Path | None = None, ext: str = DEFAULT_L1_EXT,
                 importer: Path | None = None) -> Path:
    """`use <名字>` -> 真实文件。**按层搜, 先命中先用** (像 PYTHONPATH):

      1. `<项目根>/deps/<名字>/<名字><后缀>`  —— 项目本地 (lompi materialize 的落点)
         **保留名除外** (`RESERVED_PACKAGE_NAMES`, #980): 工具链自己拥有的包名
         (`std` / `libl` / `host` / `internet` / `os`) 跳过这一层, 由内置根与 store 解析 ——
         项目本地的 `deps/std` 不能替换标准库。
      1b. `<项目根>/deps/<包>/<名字><后缀>`   —— 项目本地的**包内模块**
      2. 内置四根 `<仓根>/<根>/<名字><后缀>`  —— **这一层命中必须唯一**
      3. `<store>/<名字>/<版本>/<名字><后缀>`  —— 随包自带 (`store_roots`: 前缀的
         `share/lompi/store`, 或开发 checkout 的 `<仓根>/lompi/store`)
      3b. `<store>/<包>/<版本>/<名字><后缀>`   —— 随包自带的**包内模块**

    **§归属 (2026-09-20): 第 2 层与第 3 层谁在前面, 看导入方自己住在哪边。**

    这是加包内模块那一层时撞出来的, 不是设计的: 商店里同时存在 `mem.lomt`(std 包) 与
    `loment/lib/mem.lomt`(工具链自带), `interp.lomt`(std 包) 与
    `loment/selfhost/interp.lomt`(编译器源码)。**两个方向都撞**:

      * 商店放前面 -> `loment/selfhost/comefor.lomt` 的 `use interp` 拿到 std 那份,
        而那份没有 `CT_HEAP_BYTES`, 驱动直接编不过;
      * 四根放前面 -> `store/host/0.1.0/stat.lomt` 的 `use mem` 拿到 `loment/lib/mem.lomt`,
        而那份没有 `mem_load64`, host 包编不过。

    所以规矩是**"在谁的库里, 先用谁的名字"**: 商店里的文件先在商店里找, 其余文件先在
    四根里找。两边各自内部自洽, 而"用户项目里的 `use`"走的是"先四根"那条 (与加这一层
    之前**完全一致** —— 这一层没有改动任何既有解析结果, 它只补上了原先够不着的那些名字)。

    **#980 起, 商店里的文件连项目本地的 `deps/` 也不看** —— 否则使用者的一个
    `deps/mem` 就能改掉标准库内部的 `use mem`。用户项目自己的 `use` 仍按上面的层序。

    1b/3b 这两层**命中多处必须报错**, 理由与第 2 层同 —— 两个包里都有 `<名字>.lomt` 时
    "先搜到哪个"不能变成隐藏语义。

    后缀来自 `loment.conf`（`source_ext_of`），默认 `.lomt`；每层都按 `_ext_chain` 的顺序
    试（自定义后缀优先，再兜默认），所以项目换后缀不会把工具链自带的模块弄丢。

    ---- **渠道闸（`libl`）：已放开**（`docs/232` §1.1 / §1.3，2026-10-15）

    这里原先有一条与 `choose vm` 同形的闸：发行版里 `use libl` 直接报错（用户 2026-10-12
    「LibL 仍然在仓库中，和 LVM 一样发行再锁」）。`#358` 把它**放开**了 —— 放开的条件是
    **先把承诺写下来**，那就是 `docs/232` §1.3（哪些名字算数、加是自由的减不是、偏离写在
    模块头注里）。

    所以这一层现在**没有** `libl` 的判断：名字照常解析。**留这段注释是为了让"闸去哪了"
    有据可查** —— 判据那一侧也按棘轮规矩**反转**（`loment_channel_test` 从"发行版拒
    `use libl`"改成"发行版收 `use libl`"），而不是把那条判据删掉。

    （同一天那次**也包括** LVM 那一维：2026-10-17 它一起放开了，所以这里没有闸可留。）
    """
    exts = _ext_chain(ext)
    stores = store_roots(root, tool_dir)

    def in_store() -> Path | None:
        for store in stores:
            for e in exts:
                f = _store_pick(store, name, e)
                if f is not None:
                    if not f.exists():
                        raise LomError(1, 1, f"自带的库里 {name} 缺同名模块 {name}{e}: {f}")
                    _require_builtin_origin(f, name)
                    return f
        for store in stores:
            h = _pkg_module_hits(store, name, exts, versioned=True)
            if len(h) == 1:
                _require_builtin_origin(h[0], name)
                return h[0]
            if len(h) > 1:
                rel = ", ".join(x.as_posix() for x in h)
                raise LomError(1, 1, f"名字导入有歧义 {name}: 自带的库里多个包含这个模块 —— "
                                     f"命中 {rel} 多处")
        return None

    def in_roots() -> Path | None:
        hits = [root / rel / f"{name}{e}" for rel in NAME_ROOTS for e in exts
                if (root / rel / f"{name}{e}").exists()]
        # 同一个根里 `.foo` 与 `.lomt` 都在时**只算一次命中** —— 兜底那条不该把"唯一性"
        # 顶成假歧义 (那是"这份源码该用哪个后缀"的问题, 跟"两个根里都有"是两回事)。
        uniq: dict[Path, Path] = {}
        for h in hits:
            uniq.setdefault(h.parent, h)
        hits = sorted(uniq.values())
        if len(hits) > 1:
            rel = ", ".join(str(h.relative_to(root)).replace("\\", "/") for h in hits)
            raise LomError(1, 1, f"名字导入有歧义 {name}: 命中 {rel} 多处")
        return hits[0] if hits else None

    # **导入方住在商店里时不看项目本地** (#980): store 包自己的 `use` 不能被使用者的
    # `deps/` 劫持 —— 那会让标准库的内部模块也被顶掉。
    # 保留名 = 写死的那几个 + **store 里现有的每一个包名**（`docs/331`）：社区包不能顶替
    # 标准库；新加一个包时这条自动跟上，不用回来改表。
    reserved = RESERVED_PACKAGE_NAMES | _store_package_names(stores)
    if proj is not None and name not in reserved \
            and not _in_store_root(importer, stores):
        d = proj / LOCAL_DEPS / name
        if d.is_dir():
            for e in exts:
                if (d / f"{name}{e}").exists():
                    return d / f"{name}{e}"
            raise LomError(1, 1, f"依赖 {name} 里没有同名模块 {name}{ext} —— "
                                 f"`use <名字>` 指的是**包内与包同名的那个模块**")
        pk = _pkg_module_hits(proj / LOCAL_DEPS, name, exts, versioned=False)
        if len(pk) == 1:
            return pk[0]
        if len(pk) > 1:
            rel = ", ".join(str(h.relative_to(proj)).replace("\\", "/") for h in pk)
            raise LomError(1, 1, f"名字导入有歧义 {name}: 项目本地有多个包含这个模块 —— "
                                 f"命中 {rel} 多处")
    order = ((in_store, in_roots) if _in_store_root(importer, stores) else (in_roots, in_store))
    for pick in order:
        got = pick()
        if got is not None:
            return got
    where = (f"项目本地 {proj / LOCAL_DEPS} (含包内模块)、内置根 {', '.join(NAME_ROOTS)}、"
             f"以及工具链自带的库 (含包内模块)" if proj is not None
             else f"内置根 {', '.join(NAME_ROOTS)} 与工具链自带的库")
    raise LomError(1, 1, f"名字导入找不到模块 {name}: {where} 下都没有 {name}{ext}")


def _lms_tier_of(toks: list) -> str:
    """根单元里写的 `lms` 档名；没写就是 `CORE_DEFAULTS["lms"]`。

    **只看深度 0**，而且跳过 `set choose <名字> { … }` 那一段的 `set`（那是在**定义**
    一个开关，不是在选档）。与自举侧 `checker.lomt` 的 `chk_lms_tier` 同一条规则 ——
    两边扫的是同一串 token，判据是产物的字节。
    """
    depth = 0
    i = 0
    while i < len(toks):
        t = toks[i]
        if t.kind == "punct" and t.val in "{[(":
            depth += 1
        elif t.kind == "punct" and t.val in "}])":
            depth -= 1
        elif depth == 0 and t.kind == "ident" and t.val == "choose" \
                and i + 1 < len(toks) and toks[i + 1].kind == "ident" \
                and toks[i + 1].val in LMS_TIERS:
            prev = toks[i - 1] if i > 0 else None
            if not (prev is not None and prev.kind == "ident" and prev.val == "set"):
                return toks[i + 1].val
        i += 1
    return CORE_DEFAULTS["lms"]


#: **编译器定义的开关**（用户不必也不该用 `set choose` 定义它们）。与 LMS 那七个
#: 细开关同一个位置：它们是某一维的细分，定义写在编译器里。
#: `domain_clock_explicit`（`docs/315`）：关掉"回边即 tick"，回到显式 `tick;`。
DOMAIN_SWITCHES: tuple[str, ...] = ("domain_clock_explicit",)


def _seed_domain_switches(tbl: SwitchTable) -> None:
    """`docs/315`：默认**自动**（回边即 tick）；写这一句才是显式。

    与 `_seed_lms` 同一个规矩：初值行号记 `0`，用户显式写会覆盖它而不被判成"写两遍"。
    """
    for name in DOMAIN_SWITCHES:
        tbl.vals[name] = (False, 0)
        tbl.seeded.add(name)


def _seed_lms(tbl: SwitchTable, tier: str) -> None:
    """**档铺初值**（`docs/253` §11.4 叠加规则的第二步）。

    ⚠ **必须在 `_collect_switches` 之前**：显式写的开关要在初值**之上**覆盖。
    反过来（先收再铺）时，初值会盖掉用户写的值 —— 而那只在"用户写了与档不同的值"
    时才看得出来，是一条**会静默**的错序。
    """
    for name, on in zip(LMS_TOGGLES, LMS_TIERS[tier]):
        tbl.vals[name] = (on, 0)          # 行号 0 = 初值，不是"写的"
        tbl.seeded.add(name)


def prescan_switches(entry: Path, root: Path, proj: Path | None,
                     tool_dir: Path | None, ext: str) -> tuple[SwitchTable, list[Path]]:
    """**两趟装载的第一趟**：只做词法，定出整张开关表（`docs/182` §1.6 ②、§1.10）。

    返回 `(表, addin 目标路径)` —— 后者**不能丢**：`addin` 拉进来的单元不只是"一堆声明"，
    它**本身要作为单元参与编译**（`set choose X { … }` 的体是**代码**，X 开着时那段代码
    就是程序的一部分）。`docs/182` §1.7 把 C2 叫"**跨单元**"就是这个意思。

    **为什么必须有这一趟**（§1.6 ② 那个鸡生蛋）：§2 定的语义是"关着就**在解析之前**
    跳过"，所以开关状态必须在装载**之前**定；而状态来自根单元的 `choose`，`choose` 又按
    名字找 `set choose` 的定义 —— 那份定义可能在 `addin` 进来的单元里，**还没读到**。

    **做法与 `_conf_ext_from_tokens` 同源**：用**词法器**而不是解析器。为它套一个完整
    parser 不值得，而且"注释里的同名标识符误命中"这件事词法器天然就不会犯。

    递归走在 **`addin` 图上**（**不是** `use` 图）—— `addin` 目标里还能有 `addin`。
    **环 = 去重，不是错误**：同一份开关设定套两次是幂等的，与 `use` 复查同处理
    （`resolve_deps` 的 `seen`）。

    这一趟**只收，不摊开也不抹掉** —— 摊开/抹掉是第二趟（`_apply_switches`）的事。
    收的那一段与第二趟**共用同一个函数**（`_collect_switches`）：两处各写一份就是两份
    会漂的实现。
    """
    tbl = SwitchTable()
    seen: set[Path] = set()
    addin_paths: list[Path] = []       # `addin` 目标，按遇到的顺序 —— 它们**要作为单元参与编译**
    n_addin = 0

    def _resolve_addin(name: str, base_dir: Path) -> Path:
        """`addin <名字>` -> 真实文件。**先看同目录，再走 `use` 那套。**

        为什么必须多这一层：`resolve_name` 的四层是 `deps/<名字>/`、工具链 store、
        内置四根 —— **没有一层是"入口文件旁边"**。可 `chooseset.lomt` 恰恰就住在项目根
        （`docs/182` §1.4），只走 `resolve_name` 会把 `addin chooseset` 判成**找不到**。
        """
        for e in _ext_chain(ext):
            cand = base_dir / f"{name}{e}"
            if cand.is_file():
                return cand
        return resolve_name(name, root, proj, tool_dir, ext)

    def scan(path: Path, depth: int) -> None:
        nonlocal n_addin
        rp = path.resolve()
        if rp in seen:
            return
        seen.add(rp)
        if depth >= MAXDEPTH:
            raise LomError(1, 1, f"`addin` 嵌套超过 {MAXDEPTH} 层: {rp} —— "
                                 f"开关设定不该套这么深")
        # **读法由声明决定，所以这一趟也要过前门**（`docs/188` §7.2）。
        #
        # **只接 `load` 是不够的** —— 预扫**自己**读一遍源。2026-09-18 实测：只接了 `load`
        # 的时候，一份 `choose write grammar python` 的 `.lomt` 在**这一趟**被读成
        # "未定义的开关 `write`"（`choose` 是开关关键字，`choose write` = 取开关 `write`），
        # 而那是**命令行**上先撞到的（`lomentc --check`）—— 库那一侧的判据全绿。
        # 这正是 `docs/182` §1.9 那张"读 L1 源的入口"清单的形状：**入口不止一处**。
        from potato_from import front_door          # noqa: PLC0415

        toks = lomc.lex(front_door(rp).source)
        # 嵌套声明在这里也要拦：预扫**只收深度 0**（与第二趟同规则），体里那份定义它
        # 本来就看不见 —— 不在这儿拦下，它会被**静默当成普通代码**。
        _reject_nested_switch_decls(toks)
        # **`addin` 目标只许是 chooseset** —— 而根单元是正常程序，不受这条管。
        if depth > 0:
            _check_chooseset(toks, str(rp))
        else:
            # **`lms` 档铺初值，且必须在收开关之前**（`docs/253` §11.4 叠加规则）。
            _seed_lms(tbl, _lms_tier_of(toks))
        _seed_domain_switches(tbl)
        _collect_switches(toks, tbl)
        i = 0
        while i < len(toks):
            t = toks[i]
            if t.kind == "ident" and t.val == "addin" \
                    and i + 1 < len(toks) and toks[i + 1].kind == "ident":
                n_addin = n_addin + 1
                if n_addin > MAX_ADDIN:
                    raise LomError(t.line, t.col, f"`addin` 有 {n_addin} 条, 超过上限 "
                                                  f"{MAX_ADDIN} —— 绝不静默丢")
                nm = toks[i + 1]
                try:
                    tgt = _resolve_addin(nm.val, rp.parent)
                except LomError as e:
                    raise LomError(nm.line, nm.col, f"`addin {nm.val}` 找不到: {e}") from e
                if tgt.resolve() not in seen:
                    addin_paths.append(tgt)
                scan(tgt, depth + 1)
                i = i + 1
            i = i + 1

    scan(Path(entry), 0)
    return tbl, addin_paths


def resolve_deps(mod: Module, root: Path, base: Path, entry: Path | None = None,
                 sw: SwitchTable | None = None,
                 addin_paths: list[Path] | None = None,
                 profile: str | None = None) -> list[Module]:
    """按依赖序返回导入的 L1 模块 (被依赖者在前), 去重 + 循环检测。

    `proj` 是**项目根** (= 入口文件所在目录), 名字形式的第 1 层 `deps/` 相对**它** ——
    不是相对每个文件: 依赖包里的 `use std` 也得找到**项目根**的 `deps/std/`, 因为 lompi
    把整个闭包摊平在项目根的 `deps/` 下 (照每个文件找会变成 `<包>/deps/std`, 永远找不到)。
    """
    order: list[Module] = []
    seen: set[Path] = set()
    stack: set[Path] = set()
    proj = Path(entry).resolve().parent if entry is not None else base
    tool_dir = Path(__file__).resolve().parent
    # 名字形式找什么后缀: 项目自己那份 loment.conf 优先, 再工具链旁边那份, 默认 .lomt
    ext = source_ext_of(proj, tool_dir)
    if entry is not None:
        rp = Path(entry).resolve()
        seen.add(rp)
        stack.add(rp)

    def visit(m: Module, cur_base: Path, depth: int) -> None:
        # **超深度报错, 不静默丢。** 自举侧原先在这里是 `if depth >= MAXDEPTH { return off; }`
        # —— 依赖被悄悄丢掉、编译继续, 而参考实现根本没有上限: 同一份源码, 链深过 8 层时
        # 两个实现给出**不同的单元**。与 `MAX_USE` 那条是同一个形状（那次修了条数, 深度没跟）。
        if depth >= MAXDEPTH:
            raise LomError(1, 1, f"依赖嵌套超过 {MAXDEPTH} 层（在 {m.name} 这一层）—— "
                                 f"拆掉一层中间门面; 上限与自举同值")
        n_use = len(m.imports) + len(m.name_imports)
        if n_use > MAX_USE:
            # 指到**第 MAX_USE+1 条** `use` 那一行：那条正是越界的第一条。
            _ln = m.use_lines[MAX_USE][1] if len(m.use_lines) > MAX_USE else 1
            raise LomError(_ln, 1, f"模块 {m.name} 的 use 有 {n_use} 条, 超过上限 "
                                   f"{MAX_USE} —— 门面拆小, 别把整库塞进一个文件")
        # **每条报错指到那条 `use` 自己的行**（`#480`）：原先一律 `1:1`，caret 落在
        # `module m` 上，而 `use` 可能在几十行之外 —— 用户照着 caret 改不到东西。
        def use_line(text: str) -> int:
            for _t, _ln in m.use_lines:
                if _t == text:
                    return _ln
            return 1
        # 名字形式先落到绝对路径, 之后与路径形式走同一条流水线 (去重/循环/先序)
        # `is_addin` 跟着走 —— 它决定 `check()` 里那份模块算"库"还是算"开关设定"。
        paths: list[tuple[str, bool, str]] = [(p, False, p) for p in m.imports]
        for _n in m.name_imports:
            try:
                _rp = str(resolve_name(_n, root, proj, tool_dir, ext, importer=cur_base))
            except LomError as _e:
                raise LomError(use_line(_n), 1, _e.msg) from None
            paths.append((_rp, False, _n))
        if depth == 0 and addin_paths:
            # `addin` 目标**只在根单元这一层**展开：`addin` 是根单元专属语法，库里的
            # `addin` 已被 `check()` 拒（写了也不会生效 —— 报出来，不静默）。
            paths += [(str(p), True, m.addin_lines[0][0] if m.addin_lines else "") for p in addin_paths]
        for imp, is_addin, _src in paths:
            p = Path(imp)
            cand = p if p.is_absolute() else None
            if cand is None or not cand.exists():
                for base_try in (root, cur_base):
                    q = base_try / imp
                    if q.exists():
                        cand = q
                        break
            if cand is None or not cand.exists():
                raise LomError(use_line(_src) if _src else 1, 1,
                               f"导入的 .lomt 不存在: {imp}")
            rp = cand.resolve()
            if rp in stack:
                raise LomError(use_line(_src) if _src else 1, 1, f"循环导入: {imp}")
            if rp in seen:
                # 边**先记**在 `seen` 之前那道 `continue` 上：同一份文件被两个单元
                # `use`，第二个单元的依赖图里也得有这条边，否则它的体检会少看见它。
                m.dep_ids.append(rp)
                continue
            seen.add(rp)
            stack.add(rp)
            sub = load(rp, sw=sw, profile=profile)
            m.dep_ids.append(_unit_id(sub))
            if is_addin:
                sub.from_addin = True
            visit(sub, rp.parent, depth + 1)
            order.append(sub)
            stack.discard(rp)

    visit(mod, base, 0)
    return order


def load_unit(path: Path, root: Path, lspe_level: int = 3,
              lspe_mode: str = "full",
              answers: dict[str, str] | None = None) -> tuple[Module, list[Module]]:
    """**读一个编译单元的唯一入口**：预扫 → 装载 → 解析依赖（`docs/182` §1.10）。

    **别处别再自己拼 `load()` + `resolve_deps()`。** 少了预扫那一趟，`addin` 就白写了 ——
    症状是"未定义的开关"加上 `addin` 目标**根本没进单元**。**实测**：`tools/loment.py`
    的 `ir` 子命令原先就是自己拼的，加 `addin` 之后当场红；而编译链的判据全绿 ——
    和 `docs/182` §1.9 那两条消费者缺口是同一个形状。

    返回 `(根模块, 依赖)`；开关表挂在 `mod.switches`（**整个程序**的那张）。
    """
    tool_dir = Path(__file__).resolve().parent
    ext = source_ext_of(path.parent, tool_dir)
    from lomt_from import NotRepresentable          # noqa: PLC0415
    from potato_from import FrontDoorRefused        # noqa: PLC0415
    try:
        sw, addin_paths = prescan_switches(path, root, path.parent, tool_dir, ext)
        mod = load(path, sw=sw, lspe_level=lspe_level, lspe_mode=lspe_mode,
                   answers=answers)
        deps = resolve_deps(mod, root, path.parent, entry=path, sw=sw,
                            addin_paths=addin_paths, profile=mod.profile)
    except (FrontDoorRefused, NotRepresentable) as e:
        # **前门拒了这份源**（声明非法 / 这门拼法翻不出来）。它抛的**本来就是给人看的话**，
        # 不是给栈看的 —— 在**这一处**（读单元的**唯一入口**）翻成编译器自己的 `LomError`，
        # 于是**八个调用点**都按既有方式报错，而不是让用户看 traceback。
        # （`docs/182` §1.9：入口不止一处 —— 所以要拦在唯一入口上，而不是逐个调用点补。）
        # **位置传 0**：话里已经写着"第 N 行"了（`read_grammar_decl` 报的）。
        # 传 1:1 是**编一个位置**，而"错要指在错的地方"的反面正是"指到假的地方去"。
        raise LomError(0, 0, str(e)) from None
    return mod, deps


#: **会把运行期拖进产物的构造**（`docs/217` / `docs/175` §3.6）。
#: 键 = token 值（punct 的 `/` `%`，ident 的那六个内建/关键字），值 = 报错时点名的名字。
#:
#: 这张表**刻意长在 token 层**（与 `_l0_promotable` 同一个理由，`docs/210` §2.2）：自举侧
#: 手上只有 token 流，规则写在 token 上，两个实现才可能逐字节一致。
#:
#: 它是**保守的**：一个叫 `alloc` 的用户函数也会被算进来。多报的代价是一次点名拒，
#: 漏报的代价是"声明了 `no_runtime` 而产物里有运行期" —— 那是这一维唯一的失败形状，
#: 两边的代价不对称，所以往保守那边偏。`tools/loment_runtime_test.py` 在全仓语料上核
#: "被拒 ⟺ 产物真带运行期"，把这笔保守账钉成可证伪的。
_RUNTIME_SITES: dict[str, str] = {
    # `/` 与 `%` **不在表里**（docs/324）：整数除法发的是裸 `udiv`/`sdiv`，
    # 产物里一个 `@__loment_*` 都不多 —— 它不拖运行期，只是早先被保守地算了进来。
    "alloc": "`alloc`",
    "free": "`free`",
    "str_concat": "`str_concat`",
    "str_num": "`str_num`",
    # 插值的两个取值（`docs/341`）。**保守**：`str_show(str)` 其实是恒等、`str_show(bool)`
    # 也不分配，但这一维的判据长在 token 上，看不见实参类型 —— 往"会拖运行期"那侧偏。
    "str_show": "`str_show`（插值）",
    "str_repr": "`str_repr`（插值 `!r`）",
    "str_pad": "`str_pad`（插值的宽度 / 补零）",
    "str_eq": "`str_eq`",
    "panic": "`panic`",
    # `docs/296` §2.7：`print_num` 的十进制转换在运行期那一块里（24 字节栈缓冲、一次
    # `write`），所以它和 `print` 不同 —— **它会把运行期拖进产物**，`no_runtime` 要拒。
    "print_num": "`print_num`",
    "guard": "`guard`（能力域守卫）",
    "tick": "`tick`（虚拟钟）",
    "quality": "`quality`（自适应域的质量）",
    "domain": "`domain`（块级域）",
    "discharge": "`discharge`（可达域义务）",
    "generation": "`generation`（对象代）",
    "retire": "`retire`（对象代翻页）",
    # `docs/306` §6.1 C2：`revoke` 发的是运行期的 `@__loment_revoke` —— 与 `guard` 同级。
    "revoke": "`revoke`（撤销）",
    # `#778`：真线程要把运行期的锁与活线程计数带进产物（`alloc`/`free`/根表在
    # 线程之间共享）。所以它和 `alloc` 一样，是"会把运行期拖进来"的构造。
    "thread_spawn": "`thread_spawn`（运行期锁）",
    # `docs/309`：`lgc` 发的是运行期的控制全局与四个函数 —— 与 `guard` 同级。
    "lgc": "`lgc`（GC 时间控制）",
}


def _runtime_sites(toks: list,
                   profile: str = potato_from.DEFAULT_EDITION) -> list[tuple[str, int]]:
    """扫出本单元里所有**会把运行期拖进产物**的构造（`docs/217`）。

    **为什么是 token 而不是 AST**：同 `_l0_promotable`。自举侧没有 AST，只有 token 流；
    两边要数的必须是同一个东西，所以规则只能写在两边都完整持有的那个表示上。

    **为什么保守**：见 `_RUNTIME_SITES` 的注释 —— 多报一次是点名拒，漏报一次是
    "保证了产物里没有运行期而它其实有"。
    """
    out: list[tuple[str, int]] = []
    n = len(toks)
    for i, t in enumerate(toks):
        if t.kind != "ident" or t.val not in _RUNTIME_SITES:
            continue
        # `print_num` **只在 Tur 2 是内建**（`docs/296` §2.7）：Tur 1 里同名的用户函数
        # 不拖运行期，拒它就是拒一份本来编得过的老代码。
        if t.val == "print_num" and profile not in TUR2_PLUS:
            continue
        # **只有"用"才触发，名字本身不触发**。这一条是被两处**实测的假阳性**逼出来的：
        #   * 一份 Java 语料的接口单元里有 `pub extern fn guard(...)` —— **方法叫 `guard`**；
        #   * 同一份里还有个**结构体字段** `guard: Guard,`。
        # 两者都只是名字，一个构造都没产生，却都会把产物判成"要运行期"。
        # 收紧成**位置**判据：
        #   * `fn` 后面的那个名字 —— 声明，不算；
        #   * 其余那五个（`alloc`/`free`/`str_concat`/`str_eq`/`panic`）—— **紧跟 `(`** 才算（调用）；
        #   * `guard` —— 语法里它是**语句**（`guard c(0);`），所以**紧跟一个名字**才算；
        #     写成 `guard: Guard` 或 `let g: guard` 都不符合这两条，自然落选。
        prev = toks[i - 1].val if i > 0 else ""
        if prev == "fn":
            continue
        nxt = toks[i + 1] if i + 1 < n else None
        if t.val == "domain":
            # `domain` 是**上下文关键字**：只有 `domain NAME : SPACE[` / `domain SPACE[`
            # 才是块；`sock_new(domain: u64, …)` 那样的名字不算（也不拖运行期）。
            a = toks[i + 1] if i + 1 < n else None
            b = toks[i + 2] if i + 2 < n else None
            c = toks[i + 3] if i + 3 < n else None
            d = toks[i + 4] if i + 4 < n else None
            hit = (a is not None and a.kind == "ident" and (
                (b is not None and b.val == ":" and c is not None and c.kind == "ident"
                 and d is not None and d.val == "[")
                or (b is not None and b.val == "[")))
        elif t.val in ("guard", "lgc", "quality", "discharge", "generation", "retire",
                       "revoke"):
            hit = nxt is not None and nxt.kind == "ident"
        elif t.val == "tick":
            hit = nxt is not None and nxt.kind == "punct" and nxt.val == ";"
        else:
            hit = nxt is not None and nxt.kind == "punct" and nxt.val == "("
        if hit:
            out.append((_RUNTIME_SITES[t.val], t.line))
    return out

def _calls_named(mods, names) -> bool:
    """这些单元里有没有**用**这几个名字（`名字 (` 且不是 `fn` 后面的声明）。

    与 `_runtime_sites` 同一条位置判据 —— 自举侧要在**函数体发射之前**决定发不发
    某段 helper（`docs/341`），它只看得见 token，看不见实参类型。
    """
    for m in mods:
        toks = getattr(m, "toks", None) or []
        for i, t in enumerate(toks):
            if t.kind != "ident" or t.val not in names:
                continue
            if i > 0 and toks[i - 1].val == "fn":
                continue
            nxt = toks[i + 1] if i + 1 < len(toks) else None
            if nxt is not None and nxt.kind == "punct" and nxt.val == "(":
                return True
    return False


def _manifest_fields(text: str) -> tuple[str, list[str], str]:
    """从清单源码里读 `(name, choose 词表, requires 串)`。

    清单是**一份 Loment 源码**（`docs/168` §3.2），所以用词法器读，不引第二种格式。
    `choose()` 返回空格分隔的核心词（`"std runtime gc_manual"`），`requires()` 返回
    逗号分隔的构造名（`"alloc,free"`）。两者都是**包级前置条件**（`docs/325`）。
    词表为空时退回旧的 `runtime()`（一个词）—— 老清单照样读得懂。
    """
    toks = lomc.lex(text)
    name = ""
    words: list[str] = []
    req = ""
    i = 0
    while i < len(toks):
        t = toks[i]
        if t.kind == "ident" and i + 1 < len(toks) and toks[i + 1].val == "(":
            if t.val in ("name", "choose", "requires", "runtime"):
                j = i + 2
                val = None
                while j < len(toks):
                    if toks[j].kind == "string":
                        val = toks[j].val
                        break
                    if j > i + 2 and toks[j].kind == "ident" and toks[j].val == "fn":
                        break
                    j += 1
                if val is None:
                    i += 1
                    continue
                if t.val == "name" and name == "":
                    name = val
                elif t.val == "requires" and req == "":
                    req = val
                elif t.val == "choose" and not words:
                    words = [w for w in val.split() if w]
                elif t.val == "runtime" and not words:
                    if val in ("runtime", "no_runtime"):
                        words = [val]
        i += 1
    return name, words, req


def _pkg_manifest(src: Path | None) -> tuple[str, list[str], str]:
    """同目录 `pkg.lomp` 的 `(包名, choose 词表, requires 串)`；没有清单返回空。"""
    if src is None:
        return "", [], ""
    mf = src.parent / "pkg.lomp"
    if not mf.is_file():
        return "", [], ""
    try:
        return _manifest_fields(mf.read_text(encoding="utf-8"))
    except OSError:
        return "", [], ""


def _env_truthy(name: str) -> bool:
    """环境开关：`1` / `on` / `yes` / `true`（不分大小写）算开。"""
    return os.environ.get(name, "").strip().lower() in ("1", "on", "yes", "true")


def _manifest_origin(text: str) -> str:
    """清单里的 `origin()` 标记（`docs/331`）：`LomentItem` = 工具链自带的标准库。

    **不是一个密码学签名** —— 它是"这个包由工具链发布"的声明；解析器拿它当闸，
    没有标记的包不进入内置库的解析面。
    """
    toks = lomc.lex(text)
    i = 0
    while i < len(toks):
        t = toks[i]
        if t.kind == "ident" and t.val == "origin" and i + 1 < len(toks) \
                and toks[i + 1].val == "(":
            j = i + 2
            while j < len(toks):
                if toks[j].kind == "string":
                    return toks[j].val
                if j > i + 2 and toks[j].kind == "ident" and toks[j].val == "fn":
                    break
                j += 1
            return ""
        i += 1
    return ""


def _pkg_origin(src: Path | None) -> str:
    """模块所属包的 `origin()`；没有清单返回空串。"""
    if src is None:
        return ""
    mf = src.parent / "pkg.lomp"
    if not mf.is_file():
        return ""
    try:
        return _manifest_origin(mf.read_text(encoding="utf-8"))
    except OSError:
        return ""


def _store_package_names(stores: list[Path]) -> set[str]:
    """自带 store 里现有的**包名** —— 它们全部是保留名，社区包不能同名顶替。"""
    out: set[str] = set()
    for s in stores:
        for p in s.glob("*/*"):
            if p.is_dir():
                out.add(p.parent.name)
    return out


def _require_builtin_origin(f: Path, name: str) -> None:
    """从自带 store 解析到的模块，所属包必须带 `LomentItem` 标记。"""
    if _pkg_origin(f) == LOMENT_ITEM:
        return
    pkg = f.parent.parent.name
    raise LomError(1, 1, f"自带的库里 {name} 所属的包 {pkg} 没有 `{LOMENT_ITEM}` 标记 —— "
                         f"它不是工具链发布的标准库。社区包请改名安装；标准库文件被替换时"
                         f"这条就是那道闸（docs/331）。")


#: 包里"用了哪些构造"的词汇表（`docs/325` 的前置条件）。键 = 触发它的 token 写法，
#: 值 = 清单里写的名字。检测与 `_RUNTIME_SITES` 同一条位置判据（`fn` 后面的名字不算），
#: 另加三种结构性的：`syscall4/6/7`、`extern fn`、`f64`。
_PKG_FEATURES: dict[str, str] = {
    "alloc": "alloc",
    "free": "free",
    "str_concat": "str_concat",
    "str_num": "str_num",
    "str_show": "str_show",
    "str_repr": "str_repr",
    "str_pad": "str_pad",
    "str_eq": "str_eq",
    "panic": "panic",
    "print_num": "print_num",
    "guard": "guard",
    "tick": "tick",
    "quality": "quality",
    "domain": "domain",
    "discharge": "discharge",
    "thread_spawn": "thread_spawn",
    "lgc": "lgc",
}


def package_features(mod: Module) -> list[str]:
    """一个单元**实际用到**的包级构造（排序去重）。清单的 `requires()` 必须与它相等。"""
    found: set[str] = set()
    toks = mod.toks
    n = len(toks)
    for i, t in enumerate(toks):
        if t.kind != "ident":
            continue
        if i > 0 and toks[i - 1].val == "fn":
            continue
        nxt = toks[i + 1] if i + 1 < n else None
        if t.val in ("syscall4", "syscall6", "syscall7"):
            if nxt is not None and nxt.val == "(":
                found.add("syscall")
            continue
        if t.val == "extern":
            if nxt is not None and nxt.val == "fn":
                found.add("extern")
            continue
        if t.val == "f64":
            found.add("float")
            continue
        if t.val in _PKG_FEATURES:
            if t.val in ("guard", "lgc", "quality", "discharge"):
                if nxt is not None and nxt.kind == "ident":
                    found.add(_PKG_FEATURES[t.val])
            elif t.val == "tick":
                if nxt is not None and nxt.val == ";":
                    found.add("tick")
            elif t.val == "domain":
                if nxt is not None and nxt.kind == "ident":
                    found.add("domain")
            elif t.val == "print_num" and getattr(mod, "profile", "") not in TUR2_PLUS:
                continue
            else:
                if nxt is not None and nxt.val == "(":
                    found.add(_PKG_FEATURES[t.val])
    return sorted(found)


def _unit_id(m: Module) -> object:
    """单元的**身份** —— 判"两份文件是不是同一个单元"用它, **不用名字** (`#139`)。

    同一个文件被 `load()` 两次会得到**两个对象**, 但仍是同一个单元 —— 所以有源文件
    路径就取**规范化后的路径**; 没有路径 (`translated` 那种) 退回模块名。
    """
    if m.src is not None:
        try:
            return m.src.resolve()
        except OSError:
            return str(m.src)
    return m.name


def _unit_where(m: Module) -> str:
    """诊断里指一个单元指到**文件**上 —— 名字相同的两份文件, 只报名字分不开。"""
    return f"`{m.src.as_posix()}`" if m.src is not None else f"`{m.name}`"


#: `#226`：一个约 250 项的**扁平表达式**会让 `check` 死在 Python 的 `RecursionError` 上 ——
#: 三千行 traceback，一个字都不是诊断。两件事一起做：
#:
#: * 上限抬到 8000：普通程序（含这一档）本来就不该撞上；
#: * 真撞上了转成 **E023**（消息里有"嵌套超过"，分类器按修法归到那一码），而不是把
#:   traceback 甩给用户 —— 与 `#369` 那条不变量同源：**Python 的 traceback 不是诊断**。
#:
#: 抬上限不会变成段错误：CPython 3.11 起自己也会在 C 栈见底前抛 `RecursionError`。
_RECURSION_FLOOR = 8000


# ---------------------------------------------------------------- 生命周期（docs/299）
#
# 规则只有一句：**借用的区域不能比来源长**。落地成一个**逃逸分析**：
#
#   * 每个表达式带一个**来源集合**（`("p", 形参名)` 或 `("l", 局部名)`）；
#   * `return` 的表达式若来源里有**局部** ⇒ 悬垂（E012，与今天那条同码同文）；
#   * 函数摘要（返回值的借用来自哪些形参）按 `docs/299` §3.2 的省略规则算：
#     一个引用入参 → 全是它；多个 → 取所有入参（"最短"）；显式标记 `&a T` → 它；
#   * `free(p)` 之后 p 仍被借 ⇒ 编译期诊断（E041）；
#   * `&mut` 的独占按**存下来的**借用算（行内的 `f(&mut a, &a)` 仍由 E007 那条管）。
#
# 这里刻意**不做** NLL：存下来的借用活到函数末尾。代价写在 `docs/299` §7；
# 好处是规则能在**两套实现**上逐字节镜像（自举侧只有 token 流）。

def _borrow_leaf_types(t: str | None, structs: dict) -> list[str]:
    """类型里**每一个借用叶子**（顺序 = 字段顺序）。"""
    if t is None:
        return []
    if _is_ref(t) or _is_slice(t):
        return [t]
    st = structs.get(t)
    if st is not None:
        out: list[str] = []
        for _, ft in st.fields:
            out.extend(_borrow_leaf_types(ft, structs))
        return out
    return []


def _is_borrowish(t: str | None, structs: dict) -> bool:
    return bool(_borrow_leaf_types(t, structs))


def _place_root(e) -> Ident | None:
    """借用/字段链的**根变量**（`&a.b[0]` → `a`）。"""
    if isinstance(e, Ident):
        return e
    if isinstance(e, (FieldAccess, Index)):
        return _place_root(e.obj)
    if isinstance(e, Un) and e.op == "*":
        return None          # `*p` 的根是一个值，不是一个名字
    return None


def _place_key(e) -> str | None:
    """借用/字段链的**路径键**：`a` / `a.x` / `a[0]` / `a[*]`。

    路径只用于**判重叠**：`a.x` 与 `a.y` 不相交（Rust 允许各借各的字段），
    `a` 与 `a.x` 相交。`*p` 没有名字，回 `None`（裸指针是逃生舱，不参与借用判据）。
    """
    if isinstance(e, Ident):
        return e.name
    if isinstance(e, FieldAccess):
        base = _place_key(e.obj)
        return f"{base}.{e.name}" if base else None
    if isinstance(e, Index):
        base = _place_key(e.obj)
        if not base:
            return None
        if isinstance(e.idx, IntLit):
            return f"{base}[{e.idx.value}]"
        return f"{base}[*]"
    return None


def _place_overlap(a: str, b: str) -> bool:
    """两个路径键指向的**地方**是否重叠（相等，或一个是另一个的前缀）。"""
    if a == b:
        return True
    return (a.startswith(b + ".") or a.startswith(b + "[")
            or b.startswith(a + ".") or b.startswith(a + "["))


def _place_name(key: str) -> str:
    """路径键的根名字（报错时说人话用）。"""
    return key.split(".", 1)[0].split("[", 1)[0]


def _borrow_key(e) -> str | None:
    """借用操作数的路径键；`&*p` 归到 `p`（指向的那块）。"""
    k = _place_key(e)
    if k is None and isinstance(e, Un) and e.op == "*":
        k = _place_key(e.expr)
    return k


def _stored_borrows(e) -> list[tuple[str, str]]:
    """值里**存下来**的借用：(路径键, `&`/`&mut`)。

    字面量字段里的借用跟着值一起活（`R { p: &mut a }`）；调用实参里的不算 ——
    它们只活这一次调用（`f(&x)`）。
    """
    if e is None:
        return []
    if isinstance(e, Un) and e.op in ("&", "&mut"):
        k = _borrow_key(e.expr)
        return [(k, e.op)] if k is not None else []
    out: list[tuple[str, str]] = []
    if isinstance(e, StructLit):
        for _, v in e.inits:
            out.extend(_stored_borrows(v))
    elif isinstance(e, ArrayLit):
        for it in e.items:
            out.extend(_stored_borrows(it))
    return out


def _lifetime_marker_errs(t: str | None, params: list[tuple[str, str]], lifetime: str,
                          line: int, errs: list[str], where: str,
                          region: str = "") -> None:
    """显式区域标记 `&a T` 的检查（`docs/299` §3.3）。

    `region` 是切片借用上的标记（`&a [T]` 规范化之后类型串里放不下，见 `Param.region`）。
    """
    if t is None:
        return
    if _is_ref(t) or region:
        reg = _ref_region(t) if _is_ref(t) else region
        if reg:
            ptypes = dict(params)
            if lifetime != "lifetime_manual":
                errs.append(
                    f"{line}: `lifetime_auto` 下不写区域标记（`&{reg} {_ref_elem(t) if _is_ref(t) else t}`）—— "
                    f"自动档要求零标注；要显式绑定请 `choose lifetime_manual`")
            elif reg not in ptypes:
                errs.append(
                    f"{line}: 区域标记 `&{reg} …` 指向不存在的形参（{where}）—— "
                    f"它必须是签名里的一个引用形参名")
            elif not (_is_ref(ptypes[reg]) or _is_slice(ptypes[reg])):
                errs.append(
                    f"{line}: 区域标记 `&{reg} …` 指向的不是引用形参（{where}）—— "
                    f"`{reg}` 的类型是 `{ptypes[reg]}`，标记只能绑到 `&T` / `&mut T` / 切片形参")
        return
    if _is_array(t):
        _lifetime_marker_errs(_array_elem(t), params, lifetime, line, errs, where)
    elif _is_slice(t):
        _lifetime_marker_errs(_slice_elem(t), params, lifetime, line, errs, where)


def _lifetime_summary(f: Func, structs: dict, lifetime: str,
                      errs: list[str]) -> frozenset[int]:
    """`f` 的返回值可能借自哪些形参（下标集合）。"""
    leaves = _borrow_leaf_types(f.ret, structs)
    if not leaves:
        return frozenset()
    pnames = [p.name for p in f.params]
    # 切片返回上的标记（`-> &a [u32]`）：类型串是 `[u32]`，标记在 `ret_region` 里。
    # 它直接给出摘要，不再走省略规则。
    if f.ret_region and _is_slice(f.ret):
        return frozenset({pnames.index(f.ret_region)}) if f.ret_region in pnames \
            else frozenset()
    refs = [i for i, p in enumerate(f.params) if _is_borrowish(p.type, structs)]
    src: set[int] = set()
    for leaf in leaves:
        reg = _ref_region(leaf) if _is_ref(leaf) else ""
        if reg:
            if reg in pnames:
                src.add(pnames.index(reg))
            continue                      # 坏标记已由 marker 检查报过
        if len(refs) == 1:
            src.add(refs[0])
        elif len(refs) > 1:
            src.update(refs)              # "最短者" = 所有入参的交集
        # 没有引用形参 ⇒ 摘要为空；**错误在函数体那一趟报**（`_lifetime_fn_errs`），
        # 因为那时才知道返回值是不是一个局部借用 —— 是的话 E012 已经把根因说清楚了，
        # 再来一条 E041 只是同一处报两遍（`loment_rule_parity` 的 dangling-return
        # 探针就是这么抓到的）。
    return frozenset(src)


def _lifetime_expr_prov(e, scope: dict[str, str], prov: dict[str, frozenset],
                        funcs: dict, structs: dict, structs_with_borrow: set[str],
                        sums: dict[str, frozenset]) -> frozenset:
    """表达式值的**来源集合**（只对借用有意义）。"""
    if e is None:
        return frozenset()
    if isinstance(e, Ident):
        return prov.get(e.name, frozenset())
    if isinstance(e, Un):
        if e.op in ("&", "&mut"):
            root = _place_root(e.expr)
            if root is None and isinstance(e.expr, Un) and e.expr.op == "*":
                # `&*p`：来源是 p 这个变量（p 是局部 ⇒ 借出函数就悬垂）。
                root = _place_root(e.expr.expr)
            if root is None:
                return frozenset()
            if root.name in prov and _is_borrowish(scope.get(root.name), structs):
                # `&r`（r 自己是一个借用）→ 借的是 r 这块地方，来源仍是 r 的来源
                return prov.get(root.name, frozenset())
            return frozenset({("p", root.name)}) if root.name in _param_names(scope) \
                else frozenset({("l", root.name)})
        if e.op == "*":
            # `*r` 解出来的是**值**：只有当它本身还是借用（`*r` 的类型是 `&T`）时，
            # 来源才跟着 r 走。`return *r;`（u32）不是"返回 a 的借用"—— 从前这一格
            # 一律往下传，于是把"拷出一个值"误报成悬垂。
            rt = expr_type(e, scope, funcs, structs)
            if _is_borrowish(rt, structs):
                return _lifetime_expr_prov(e.expr, scope, prov, funcs, structs,
                                           structs_with_borrow, sums)
            return frozenset()
        return frozenset()
    if isinstance(e, Call):
        t = expr_type(e, scope, funcs, structs)
        if not _is_borrowish(t, structs):
            return frozenset()
        idx = sums.get(e.name)
        if idx is None:
            return frozenset({("e", e.name)})
        out: set = set()
        for i in idx:
            if i < len(e.args):
                out |= _lifetime_expr_prov(e.args[i], scope, prov, funcs, structs,
                                           structs_with_borrow, sums)
        return frozenset(out)
    if isinstance(e, MethodCall):
        return frozenset({("e", e.name)})
    if isinstance(e, FieldAccess):
        ot = _deref_type(expr_type(e.obj, scope, funcs, structs))
        if ot in structs_with_borrow:
            return _lifetime_expr_prov(e.obj, scope, prov, funcs, structs,
                                       structs_with_borrow, sums)
        return frozenset()
    if isinstance(e, StructLit):
        out = set()
        st = structs.get(e.name)
        if st is not None:
            for fn, ft in st.fields:
                if _is_borrowish(ft, structs):
                    v = next((x for n, x in e.inits if n == fn), None)
                    out |= _lifetime_expr_prov(v, scope, prov, funcs, structs,
                                               structs_with_borrow, sums)
        return frozenset(out)
    if isinstance(e, ArrayLit):
        out = set()
        for it in e.items:
            out |= _lifetime_expr_prov(it, scope, prov, funcs, structs,
                                       structs_with_borrow, sums)
        return frozenset(out)
    if isinstance(e, Cast):
        return _lifetime_expr_prov(e.expr, scope, prov, funcs, structs,
                                   structs_with_borrow, sums)
    if isinstance(e, Fallback):
        return (_lifetime_expr_prov(e.value, scope, prov, funcs, structs,
                                    structs_with_borrow, sums)
                | _lifetime_expr_prov(e.default, scope, prov, funcs, structs,
                                      structs_with_borrow, sums))
    if isinstance(e, Try):
        return _lifetime_expr_prov(e.expr, scope, prov, funcs, structs,
                                   structs_with_borrow, sums)
    if isinstance(e, Index):
        return _lifetime_expr_prov(e.obj, scope, prov, funcs, structs,
                                   structs_with_borrow, sums)
    return frozenset()


def _param_names(scope: dict[str, str]) -> set[str]:
    return set(_LIFETIME_PARAM_NAMES.get(id(scope), ()))


#: `_lifetime_expr_prov` 要在不看签名的前提下判"这个名字是不是形参" —— 由调用方
#: 在每个函数开始前挂上（键是 `id(scope)`，函数结束就摘）。这是本模块唯一的**作用域
#: 旁路**：`scope` 是普通 dict，塞一个特殊键会污染类型查询。
_LIFETIME_PARAM_NAMES: dict[int, set[str]] = {}


def _lifetime_fn_errs(f: Func, funcs: dict, structs: dict, enums: dict,
                      sums: dict[str, frozenset], lifetime: str) -> list[str]:
    """一个函数体的生命周期检查（`docs/299` §3.4 / §3.5）。"""
    errs: list[str] = []
    params = {p.name for p in f.params}
    scope: dict[str, str] = {p.name: p.type for p in f.params}
    _LIFETIME_PARAM_NAMES[id(scope)] = params
    prov: dict[str, frozenset] = {p.name: frozenset({("p", p.name)}) for p in f.params}
    # 切片形参上的标记（`b: &a [u32]`）：b 的来源就是 a 的来源。
    for _p in f.params:
        if _p.region and _p.region in params:
            prov[_p.name] = prov[_p.region]
    ret_is_borrow = bool(_borrow_leaf_types(f.ret, structs))
    has_ref = any(_is_borrowish(p.type, structs) for p in f.params)
    borrowed: set[str] = set()       # 被借过的根变量名（`free` 那条用）
    stored_mut: dict[str, int] = {}
    stored_shared: set[str] = set()
    #: 已经**用掉**的 `&mut` 局部（`#1543`）：`&mut` 不是 Copy，一次只能用出去一次。
    mut_used: dict[str, int] = {}
    swb = {n for n, s in structs.items()
           if any(_is_borrowish(ft, structs) for _, ft in s.fields)}

    def use_mut_local(e, line: int, how: str) -> None:
        """`&mut` 局部被当**值**用掉（传参 / 赋给别人 / 返回）。

        解引用 `*r`、字段访问 `r.f`、显式重借 `&mut *r` 都不算 —— 它们用的是借用
        指向的东西。形参不算：每用一次就是一次自动重借（Rust 同一条）。
        """
        if not isinstance(e, Ident):
            return
        t = scope.get(e.name, "")
        if not (_is_ref(t) and _ref_mut(t)) or e.name in params:
            return
        if e.name in mut_used:
            errs.append(f"{line}: 变量 {e.name} 的 `&mut` 已经用掉一次 —— {how}"
                        f" 是第二把独占借用；要再用一次请显式重借 `&mut *{e.name}`")
            return
        mut_used[e.name] = line

    def err_local(origins: frozenset, line: int) -> None:
        loc = sorted(name for kind, name in origins if kind == "l")
        if loc:
            errs.append(f"{line}: 返回局部变量 {loc[0]} 的借用（悬垂）")

    def prov_of(e):
        return _lifetime_expr_prov(e, scope, prov, funcs, structs, swb, sums)

    def note_borrows(e) -> None:
        """收集“谁被借了”，并让**任何**借用（存下来的或行内的）与存下来的借用对账。

        v1 的规则：存下来的借用活到函数末尾；所以只要曾经 `let r = &mut x`，
        之后任何一次 `&x` / `&mut x`（哪怕只是当实参传一下）都算重叠。
        路径键让 `v.x` 与 `v.y` 互不干扰。
        """
        if e is None:
            return
        if isinstance(e, Un) and e.op in ("&", "&mut"):
            key = _borrow_key(e.expr)
            if key is not None:
                borrowed.add(_place_name(key))
                mut_hit = [k for k in stored_mut if _place_overlap(key, k)]
                sh_hit = [k for k in stored_shared if _place_overlap(key, k)]
                if e.op == "&mut":
                    if sh_hit:
                        errs.append(f"{e.line}: 变量 {_place_name(key)} 既被可变借用又被借用")
                    elif mut_hit:
                        errs.append(f"{e.line}: 变量 {_place_name(key)} 被可变借用两次 (不允许别名)")
                elif mut_hit:
                    errs.append(f"{e.line}: 变量 {_place_name(key)} 既被可变借用又被借用")
            note_borrows(e.expr)
            return
        if isinstance(e, Call):
            if e.name == "free" and e.args and isinstance(e.args[0], Ident):
                if e.args[0].name in borrowed:
                    errs.append(
                        f"{e.line}: 在 {e.args[0].name} 仍被借用时释放它 —— "
                        f"借用的区域必须包在释放点之内（`docs/299` §3.5）")
            for a in e.args:
                use_mut_local(a, e.line, "把它当实参传走")
                note_borrows(a)
            return
        for attr in ("expr", "obj", "left", "right", "value", "default", "idx"):
            note_borrows(getattr(e, attr, None))
        if isinstance(e, ArrayLit):
            for it in e.items:
                note_borrows(it)
        if isinstance(e, StructLit):
            for _, v in e.inits:
                note_borrows(v)

    def bind(name: str, ty: str, expr, line: int) -> None:
        if _is_borrowish(ty, structs):
            prov[name] = prov_of(expr)
        else:
            prov.pop(name, None)
        # 存下来的借用：只**记录**；与既有借用的冲突已经在 `note_borrows` 那一趟判过
        # （同一处只报一次）。字段里的借用（`R { p: &mut a }`）同样存下来。
        for key, op in _stored_borrows(expr):
            if op == "&mut":
                stored_mut[key] = line
            else:
                stored_shared.add(key)
        # **调用返回的借用**（`#1542`）：`let r = get(&mut a);` 存下来的是一把借自 a
        # 的借用 —— 来源由函数摘要给出（出参借自哪些形参），实参的位置键就是被借的地方。
        if isinstance(expr, Call) and _is_borrowish(ty, structs):
            mut = _is_ref(ty) and _ref_mut(ty)
            for i in sorted(sums.get(expr.name, frozenset())):
                if i >= len(expr.args):
                    continue
                a = expr.args[i]
                key = _borrow_key(a) if not (isinstance(a, Un) and a.op in ("&", "&mut")) \
                    else _borrow_key(a.expr)
                if key is None:
                    continue
                if mut:
                    stored_mut[key] = line
                else:
                    stored_shared.add(key)

    def walk(stmts) -> None:
        for s in stmts:
            if isinstance(s, Let):
                scope[s.name] = s.type
                note_borrows(s.expr)
                use_mut_local(s.expr, s.line, "赋给另一个绑定")   # `#1543`
                bind(s.name, s.type, s.expr, s.line)
            elif isinstance(s, Assign):
                note_borrows(s.expr)
                use_mut_local(s.expr, s.line, "赋给另一个变量")
                if isinstance(s.target, Ident):
                    bind(s.target.name, scope.get(s.target.name, ""), s.expr, s.line)
                else:
                    note_borrows(s.target)
            elif isinstance(s, Return):
                note_borrows(s.expr)
                use_mut_local(s.expr, s.line, "作为返回值交出去")
                # `return &x;` 那一格由 M17 报（`_move_check`，E012）；这里只补
                # 别名/字段/经调用传回来那些它看不见的形状，免得同一处报两遍。
                _prov = prov_of(s.expr)
                if not (isinstance(s.expr, Un) and s.expr.op in ("&", "&mut")
                        and isinstance(s.expr.expr, Ident)):
                    err_local(_prov, s.line)
                # **没有引用形参却返回借用**（E041）：局部来源由 E012 说清，不再叠一遍；
                # 外部来源（例如一个返回借用的 extern 调用）没有别的诊断，在这里点名。
                if ret_is_borrow and not has_ref \
                        and not any(kind == "l" for kind, _ in _prov):
                    errs.append(
                        f"{s.line}: 函数 {f.name} 返回借用，但签名里没有引用形参 —— "
                        f"区域无法推断。加一个引用形参，或用 `choose lifetime_manual` "
                        f"写 `&a T`")
            elif isinstance(s, ExprStmt):
                note_borrows(s.expr)
            elif isinstance(s, If):
                note_borrows(s.cond)
                walk(s.then)
                walk(s.otherwise)
            elif isinstance(s, Block):
                walk(s.body)
            elif isinstance(s, While):
                note_borrows(s.cond)
                walk(s.body)
            elif isinstance(s, For):
                note_borrows(s.lo)
                note_borrows(s.hi)
                scope[s.var] = "u32"
                walk(s.body)
            elif isinstance(s, Match):
                note_borrows(s.subject)
                for _, body in s.arms:
                    walk(body)
            elif isinstance(s, DomainBlock):
                walk(s.body)
            elif isinstance(s, Defer):
                note_borrows(s.call)
            else:
                for attr in ("expr", "aux", "target", "cond", "call"):
                    note_borrows(getattr(s, attr, None))
                body = getattr(s, "body", None)
                if isinstance(body, list):
                    walk(body)

    walk(f.body)
    _LIFETIME_PARAM_NAMES.pop(id(scope), None)
    return errs


def check(mod: Module, ext_funcs: dict[str, Func] | None = None,
          deps: list[Module] | None = None, _dep_pass: bool = False,
          lspe_mode: str = "full") -> list[str]:
    if sys.getrecursionlimit() < _RECURSION_FLOOR:
        sys.setrecursionlimit(_RECURSION_FLOOR)
    try:
        return _check(mod, ext_funcs=ext_funcs, deps=deps, _dep_pass=_dep_pass,
                      lspe_mode=lspe_mode)
    except RecursionError:
        raise LomError(0, 0, "嵌套超过编译器的递归上限 —— 把这段拆成几个函数，或把表达式拆开") from None


def _effect_front_errors(mod: Module, deps: list[Module] | None = None) -> list[str]:
    """效应语法面的前端判据（`docs/341` 的 A2）。

    A2 的边界：**声明与行接受并擦除，运行期构造给 E023**。这里不重复 LSPE 的 E11
    分析（行是否盖得住由 `lspe effects` 报），只做前端必须有的三件事：
    重名、行里的未声明效应、以及"解析到了但这一版发射器还不实现"。
    """
    errs: list[str] = []
    known: set[str] = set()
    for m in [*(deps or []), mod]:
        for e in getattr(m, "effects", []) or []:
            if m is mod and e.name in known:
                errs.append(f"{e.line}: 效应 `{e.name}` 重复定义")
            known.add(e.name)
    for e in getattr(mod, "effects", []) or []:
        seen: set[str] = set()
        for op in e.ops:
            if op.name in seen:
                errs.append(f"{op.line}: 效应 `{e.name}` 的操作 `{op.name}` 重复定义")
            seen.add(op.name)
    for f in [*mod.funcs, *mod.externs]:
        row = getattr(f, "effects", None)
        if not row:
            continue
        for nm in row:
            if nm not in known:
                errs.append(f"{f.line}: 函数 `{f.name}` 的 `effects` 行里，效应 `{nm}` 未声明")
        if f.extern:
            errs.append(f"{f.line}: 这个后端还没有实现 extern 上的效应行"
                        f"（`extern fn {f.name}`，docs/341 §6 R7）")
    return errs


#: C2 的对象头：vtable 指针固定在偏移 0（`docs/345` §3.1）。
CLASS_VTABLE_FIELD = "__vtable"


def _class_user_fields(st: Struct) -> list[tuple[str, str]]:
    """用户在类字面量里写的字段；vtable 头由编译器填。"""
    if not getattr(st, "is_class", False):
        return list(st.fields)
    return [(n, t) for n, t in st.fields if n != CLASS_VTABLE_FIELD]


def _class_vtable_sym(name: str) -> str:
    return f"{name}__vtable"


def _class_vtable_value(st: Struct) -> str:
    if not getattr(st, "is_class", False) or not getattr(st, "class_vtable", []):
        return "null"
    return f"@{_class_vtable_sym(st.name)}"


def _class_vt_sym(name: str) -> str:
    return f"{name}__vt"


def _class_vtable_globals(structs: dict) -> list[str]:
    """vtable 的**缓存槽**。表本身在首次构造时由 `@Class__vt()` 填。

    不放静态数组是因为两个链接器都要为 `ptr @fn` 初值加一条重定位；运行期填
    `ptrtoint @fn` 与函数值/c 闭包记录走同一条既有路（`docs/348`）。
    """
    out: list[str] = []
    for st in structs.values():
        slots = getattr(st, "class_vtable", None)
        if (not getattr(st, "is_class", False) or not slots
                or getattr(st, "class_abstract", False)):
            continue
        out.append(f"@{_class_vt_sym(st.name)}_cache = internal global ptr null")
    return out


def _class_vtable_helpers(structs: dict) -> list[str]:
    out: list[str] = []
    for st in structs.values():
        slots = getattr(st, "class_vtable", None)
        if (not getattr(st, "is_class", False) or not slots
                or getattr(st, "class_abstract", False)):
            continue
        sym = _class_vt_sym(st.name)
        lines = [f"define internal ptr @{sym}() {{", "entry:",
                 f"  %c = load ptr, ptr @{sym}_cache",
                 "  %n = icmp eq ptr %c, null",
                 "  br i1 %n, label %make, label %done", "make:",
                 f"  %p = call ptr @__loment_alloc(i32 {8 * len(slots)})"]
        for i, fn in enumerate(slots):
            lines.append(f"  %f{i} = ptrtoint ptr @{fn} to i64")
            lines.append(f"  %g{i} = getelementptr i64, ptr %p, i32 {i}")
            lines.append(f"  store i64 %f{i}, ptr %g{i}")
        lines += [f"  store ptr %p, ptr @{sym}_cache",
                  "  br label %done", "done:",
                  f"  %v = load ptr, ptr @{sym}_cache", "  ret ptr %v", "}"]
        out.append("\n".join(lines))
    return out


def _class_sig(f: Func) -> tuple:
    """类方法的签名（不含接收者）：`override` 只比这一截。"""
    return ([p.type for p in f.params[1:]], f.ret)


def _rewrite_super(node, cls: str, parent: str, has_self: bool,
                   abstract_names=frozenset()):
    """把 `super.m(...)` 落成父类实现的静态调用（`docs/345` §1.1）。"""
    if isinstance(node, list):
        for k, x in enumerate(node):
            node[k] = _rewrite_super(x, cls, parent, has_self, abstract_names)
        return node
    if isinstance(node, tuple):
        return tuple(_rewrite_super(x, cls, parent, has_self, abstract_names)
                     for x in node)
    if not is_dataclass(node):
        return node
    if (isinstance(node, MethodCall) and isinstance(node.obj, Ident)
            and node.obj.name == "super"):
        if not parent:
            raise LomError(node.line, 1, f"{cls} 没有父类，不能用 super")
        if not has_self:
            raise LomError(node.line, 1, f"{cls} 的关联函数里不能用 super")
        if node.name in abstract_names:
            raise LomError(node.line, 1,
                           f"super.{node.name} 指向抽象方法，没有实现可调")
        args = [Ident("self", node.line)]
        args += [_rewrite_super(a, cls, parent, has_self, abstract_names)
                 for a in node.args]
        return Call(f"{parent}_{node.name}", args, node.line)
    for f_ in fields(node):
        setattr(node, f_.name, _rewrite_super(
            getattr(node, f_.name), cls, parent, has_self, abstract_names))
    return node


def _assoc_replace(node, classes: set[str], enums: set[str]):
    """把 `EnumCtor`（类名）与 `AssocCall` 落成 `Call`；枚举变体保持 `EnumCtor`。"""
    if isinstance(node, list):
        for k, x in enumerate(node):
            node[k] = _assoc_replace(x, classes, enums)
        return node
    if isinstance(node, tuple):
        return tuple(_assoc_replace(x, classes, enums) for x in node)
    if not is_dataclass(node):
        return node
    if isinstance(node, EnumCtor) and node.enum in classes:
        return _assoc_replace(Call(f"{node.enum}_{node.variant}", [node.arg], node.line),
                              classes, enums)
    if isinstance(node, AssocCall):
        if node.ty in enums:
            raise LomError(node.line, 1,
                           f"枚举 {node.ty}::{node.name} 的载荷只能有一个实参"
                           f"（`docs/143`；多个字段用结构体/类）")
        if node.ty not in classes:
            raise LomError(node.line, 1,
                           f"未知类型 {node.ty}（`{node.ty}::{node.name}` 的关联调用）")
        return _assoc_replace(Call(f"{node.ty}_{node.name}", node.args, node.line),
                              classes, enums)
    for f_ in fields(node):
        setattr(node, f_.name, _assoc_replace(getattr(node, f_.name), classes, enums))
    return node


def _lower_classes(mod: Module) -> None:
    """`docs/345` C2：单继承布局、vtable、虚方法、`super`、抽象类（参考侧）。

    类仍降成“结构体 + 普通函数”：有虚方法/抽象方法的类层次在偏移 0 放一个
    `__vtable: ptr` 头，字段布局仍是父类前缀 + 自己的字段。非虚方法按子类名复制
    （静态派发）；虚方法进 vtable，槽位按“父类槽 + 新槽”固定。`super.m()` 落成
    父类实现的直接调用；抽象方法只保留签名桩，发射器不发定义。
    """
    import copy as _copy

    if not mod.classes:
        return
    _CLASS_PARENTS.clear()
    by_name: dict[str, ClassDecl] = {}
    for c in mod.classes:
        if c.name in by_name:
            raise LomError(c.line, 1, f"类 {c.name} 重复定义")
        if c.name in {s.name for s in mod.structs} or c.name in {e.name for e in mod.enums}:
            raise LomError(c.line, 1, f"类 {c.name} 与同名的结构体/枚举冲突")
        by_name[c.name] = c

    # 拓扑序：父类先降，子类才能拿到组合后的字段表。
    order: list[ClassDecl] = []
    state: dict[str, int] = {}

    def visit(c: ClassDecl, stack: list[str]) -> None:
        st = state.get(c.name, 0)
        if st == 1:
            raise LomError(c.line, 1, "类的继承成环：" + " -> ".join(stack + [c.name]))
        if st == 2:
            return
        state[c.name] = 1
        if c.parent:
            p = by_name.get(c.parent)
            if p is None:
                raise LomError(c.line, 1,
                               f"父类 {c.parent} 不在本模块（C2 仍只收同模块的单继承；"
                               f"跨模块类层次留给 C4）")
            visit(p, stack + [c.name])
        state[c.name] = 2
        order.append(c)

    for c in mod.classes:
        visit(c, [])

    # 有虚方法/抽象方法的类层次，**整条祖先链**都要有 vtable 头；否则父类字段
    # 偏移会在子类引入虚方法时整体平移。
    raw_v = {c.name: any(cm.virtual or cm.abstract for cm in c.methods)
             for c in mod.classes}
    for c in reversed(order):
        if raw_v[c.name] and c.parent:
            raw_v[c.parent] = True

    structs_by_name: dict[str, Struct] = {s.name: s for s in mod.structs}
    effective: dict[str, dict[str, ClassMethod]] = {}
    class_funcs: list[Func] = []
    for c in order:
        ps = structs_by_name.get(c.parent) if c.parent else None
        fields = list(ps.fields) if ps else []
        field_lines = list(ps.field_lines) if ps else []
        header = bool(raw_v[c.name] or (ps and any(n == CLASS_VTABLE_FIELD
                                                    for n, _ in fields)))
        if header and CLASS_VTABLE_FIELD not in {n for n, _ in fields}:
            fields.insert(0, (CLASS_VTABLE_FIELD, "ptr"))
            field_lines.insert(0, c.line)
        seen_parent = {fn for fn, _ in fields}
        seen_own: set[str] = set()
        for fn, ft, ln in c.fields:
            if fn == CLASS_VTABLE_FIELD:
                raise LomError(ln, 1, f"{CLASS_VTABLE_FIELD} 是编译器保留字段")
            if fn in seen_own:
                raise LomError(ln, 1, f"类 {c.name} 的字段 {fn} 重复定义")
            if fn in seen_parent:
                raise LomError(ln, 1, f"类 {c.name} 的字段 {fn} 与父类重复")
            seen_own.add(fn)
            fields.append((fn, ft))
            field_lines.append(ln)
        st = Struct(c.name, fields, c.line, c.pub, [], field_lines=field_lines)
        st.is_class = True
        st.class_parent = c.parent
        st.class_abstract = c.abstract
        mod.structs.append(st)
        structs_by_name[c.name] = st
        _CLASS_PARENTS[c.name] = c.parent

        parent_eff = effective.get(c.parent, {}) if c.parent else {}
        parent_slots = list(getattr(ps, "class_slots", [])) if ps else []
        parent_virtual = dict(getattr(ps, "class_virtual", {})) if ps else {}
        slots = list(parent_slots)
        vtable: list[str | None] = [None] * len(slots)
        st.class_slots = slots
        st.class_virtual = {name: i for i, name in enumerate(slots)}
        abstract_names = {m for m, cm in parent_eff.items()
                          if getattr(cm.func, "abstract", False)}

        own_any: dict[str, ClassMethod] = {}
        own_inst: dict[str, ClassMethod] = {}
        own_virtual: dict[str, tuple[int, ClassMethod]] = {}
        for cm in c.methods:
            f = cm.func
            mname = f.name
            if mname in own_any:
                raise LomError(f.line, 1, f"类 {c.name} 的方法 {mname} 重复定义")
            has_self = bool(f.params) and f.params[0].name == "self"
            if any(p.name == "self" for p in f.params[1:]):
                raise LomError(f.line, 1, f"类方法 {c.name}.{mname} 的 self 必须是第一个参数")
            if has_self:
                if not f.params[0].type:
                    f.params[0].type = f"&{c.name}"
                if not _is_ref(f.params[0].type) or _deref_type(f.params[0].type) != c.name:
                    raise LomError(f.line, 1,
                                   f"类方法 {c.name}.{mname} 的 self 必须是 "
                                   f"&{c.name} / &mut {c.name}")
                own_inst[mname] = cm
            elif mname in parent_eff:
                raise LomError(f.line, 1,
                               f"{c.name}.{mname} 与父类实例方法同名，但第一个参数不是 self")
            if cm.override:
                pm = parent_eff.get(mname)
                if pm is None:
                    raise LomError(f.line, 1,
                                   f"{c.name}.{mname} 标了 override，但父类 {c.parent} "
                                   f"没有同名方法")
                if _class_sig(pm.func) != _class_sig(f):
                    raise LomError(f.line, 1,
                                   f"{c.name}.{mname} 的 override 签名与父类不一致")
            parent_virtual_here = mname in parent_virtual
            is_virtual = bool(cm.virtual or cm.abstract or parent_virtual_here)
            if parent_virtual_here and not (cm.override or cm.virtual or cm.abstract):
                raise LomError(f.line, 1,
                               f"{c.name}.{mname} 覆盖父类虚方法要写 override/virtual")
            if is_virtual:
                if not has_self:
                    raise LomError(f.line, 1,
                                   f"{c.name}.{mname} 是虚方法/抽象方法，必须有 self")
                slot = parent_virtual.get(mname)
                if slot is None:
                    slot = len(slots)
                    slots.append(mname)
                    vtable.append(None)
                own_virtual[mname] = (slot, cm)
                if cm.abstract and not c.abstract:
                    raise LomError(f.line, 1,
                                   f"{c.name}.{mname} 是抽象方法，但类不是 abstract")
            own_any[mname] = cm

        st.class_slots = slots
        st.class_virtual = {name: i for i, name in enumerate(slots)}
        eff = dict(parent_eff)
        eff.update(own_inst)
        effective[c.name] = eff

        for mname, cm in own_any.items():
            f = cm.func
            if not cm.abstract and c.parent:
                _rewrite_super(f.body, c.name, c.parent,
                               bool(f.params) and f.params[0].name == "self",
                               abstract_names)
            f.name = f"{c.name}_{mname}"
            f.pub = c.pub
            if cm.abstract:
                f.abstract = True
            class_funcs.append(f)
            if mname in own_virtual:
                slot, _ = own_virtual[mname]
                vtable[slot] = None if cm.abstract else f.name

        # 继承来的实例方法按子类名复制；虚槽位指向子类副本，非虚方法保持静态派发。
        for mname, cm in eff.items():
            if mname in own_inst:
                continue
            f = _copy.deepcopy(cm.func)
            f.name = f"{c.name}_{mname}"
            f.pub = c.pub
            if getattr(cm.func, "abstract", False):
                f.abstract = True
            class_funcs.append(f)
            if mname in st.class_virtual:
                slot = st.class_virtual[mname]
                vtable[slot] = None if getattr(f, "abstract", False) else f.name

        if not c.abstract and any(x is None for x in vtable):
            missing = [slots[i] for i, x in enumerate(vtable) if x is None]
            raise LomError(c.line, 1,
                           f"具体类 {c.name} 没有实现抽象方法："
                           + ", ".join(missing))
        st.class_vtable = vtable

    mod.funcs.extend(class_funcs)
    _vt_cls = next((s for s in mod.structs if getattr(s, "class_vtable", None)), None)
    mod.class_needs_runtime = _vt_cls is not None
    if _vt_cls is not None:
        mod.class_line = _vt_cls.line
    # 关联调用要在类/枚举都落定之后分派（单实参的 `EnumCtor` 也可能是类的构造器）。
    classes = set(by_name)
    enums = {e.name for e in mod.enums}
    for f in mod.funcs:
        f.body = _assoc_replace(f.body, classes, enums)
    mod.classes = []
    mod.has_class_methods = True


def _check(mod: Module, ext_funcs: dict[str, Func] | None = None,
           deps: list[Module] | None = None, _dep_pass: bool = False,
           lspe_mode: str = "full") -> list[str]:
    # **依赖的正文也查** (`#149`, 2026-10-09 补)。原先只把 `deps` 的**导出符号**入表
    # (M12: 仅 pub 可见), 正文不验 —— 于是 `pub fn f(p: ptr) -> u32 { return p; }` 这样的库
    # **当依赖时一路绿**, 只有当**入口**查才报。后果: 一个库可以带着正文类型错发布, 而每一个
    # 使用它的程序 check 都是绿的。做法见本函数末尾: 把每个依赖**当成入口**再查一遍
    # (`_dep_pass` 挡住递归)。
    # **A3a 的效应面**（`docs/341` §7.3 / §10.7）：`perform` / `handle` / `resume`
    # 在 `prepare` 之前降级成普通语句 —— 检查、单态化、发射都看不见它们。
    # 降级前的验证只收 A3a 那一小片（闭臂、尾续、语句位置）；其余点名报错。
    if not _dep_pass:
        _FP_TARGETS.clear()
        _FP_CALLS.clear()
    _eff_errs = _effect_front_errors(mod, deps)
    if any(getattr(m, "effect_runtime", None) for m in [mod, *(deps or [])]):
        _eff_errs = _eff_errs + _lower_effects(mod, deps)
        if _eff_errs:
            return _eff_errs
    mod, deps = prepare(mod, deps)  # M6 单态化
    errs: list[str] = list(_eff_errs)
    # **LMS（`docs/253`）**：第 1 级检查器开不开。⚠ **只取根单元**的取值 —— 与 Potato 里
    # 那个 `lms` 字段、以及自举侧扫 token 的那一支 **同一个来源**。
    # 它管**合法性**（外向许可），与 `gc_*`（生命周期、内向可达）**正交**（`docs/210` §6.2）。
    # ⚠ 这一条**长在检查器里，不长在发射器里**：自举侧的 `codegen.lomt` **根本没有报错
    #   通道**（那边所有编译错误都出自 `checker.lomt`）—— 放到发射器里两边就不同构了。
    lms = _lms_level(mod, "lms_check")
    funcs = dict(ext_funcs or {})
    deps = deps or []
    unit_caps = {c.name: c for m in [*deps, mod] for c in m.caps}

    # 依赖模块的导出符号: 先入符号表, 再检查本模块是否重名 (M12: 仅 pub 可见)
    structs: dict[str, Struct] = {}
    enums: dict[str, EnumDecl] = {}
    const_scope: dict[str, str] = {}
    dep_names: set[str] = set()
    dep_private: set[str] = set()
    for d in deps:
        for f in d.funcs:
            (dep_names if f.pub else dep_private).add(f.name)
            if f.pub:
                funcs.setdefault(f.name, f)
        for s in d.structs:
            (dep_names if s.pub else dep_private).add(s.name)
            if s.pub:
                structs.setdefault(s.name, s)
        for e in d.enums:
            (dep_names if e.pub else dep_private).add(e.name)
            if e.pub:
                enums.setdefault(e.name, e)
        for c in d.consts:
            (dep_names if c.pub else dep_private).add(c.name)
            if c.pub:
                const_scope.setdefault(c.name, c.type)

    # ---- 核心模式 `choose` 与**开关** (docs/143 §3.2 + docs/182 §1 + docs/175 §3.4)。
    # 全部规则在这里 —— 语法层只收集, 两个实现要对齐的判断就只有这一处。
    #
    # **核心模式与开关是两类东西**（`docs/182` §1.3）: 核心模式是核心语法的硬写法,
    # 开关是 `set choose …` 那套可定义机制。`_apply_switches` 按名字分好, 这里只判规则。
    #
    # 用户 2026-09-17 改: **`choose` 可以出现至少 500 次**（开关天然是几百个）——
    # 原先那条"`choose` 只能出现一次"**删掉**。它要防的"声明的是整个程序"这件事
    # 现在由**核心模式**那条管。
    # 删掉之后留下的空档由 **同名只许一次** 补上 —— 否则"这个开关到底开没开"没有答案。
    #
    # **按维**判"恰好一次"（`docs/175` §3.0）：从 2026-09-23 起核心模式**不止一维**
    # （`mode` + `gc`），所以"只能声明一次"这条要**逐维**说 —— 两维各一份是合法的，
    # 同一维写两次（不管是同一个值还是两个值）都没有答案，都要报。
    per_dim: dict[str, list[tuple[str, int]]] = {}
    for dim, word, line in mod.choose_lines:
        per_dim.setdefault(dim, []).append((word, line))
    # **版次闸**（`docs/305` / `docs/299`）：生命周期三维是 tur2026.3 的新语义。
    # 旧版次的源里写它们 → 点名拒（不是"未知取值"那种泛泛的报错），而且**不**让
    # 2026.2 的默认被动地变成 auto。2026.1 / 2026.2 的产物一个字节都不变。
    _prof = getattr(mod, "profile", "") or ""
    if _prof and _prof < LIFETIME_DEFAULT_EDITION:
        for _dim, _w, _l in mod.choose_lines:
            if _dim == "lifetime":
                errs.append(
                    f"{_l}: 生命周期控制从 `{LIFETIME_DEFAULT_EDITION}` 开始 —— "
                    f"`{_w}` 在 `{_prof}` 里不存在。这份源要么改写"
                    f"`choose write grammar {LIFETIME_DEFAULT_EDITION}`，要么删掉这一行"
                    f"（旧版次按 `lifetime_no` 读）")
                break
    for dim, ws in sorted(per_dim.items()):
        if len(ws) > 1:
            (w0, l0), (w1, l1) = ws[0], ws[1]
            errs.append(f"{l1}: 核心模式这一维只能声明一次 —— "
                        f"{CORE_DIM_ZH[dim]}（第一次在第 {l0} 行，写的是 `{w0}`；"
                        f"这一行写的是 `{w1}`）。它声明的是**整个程序**的这一维。"
                        f"要开关请用 `set choose <名字> {{ … }}`")
    # **槽位**（维度之后的第二位置）同样"每格一次"（`docs/262` §10.7）。它和主取值
    # 是两条串，所以 `choose lspe_open_admin` + `choose lspe_aicheck_true` 合法。
    per_slot: dict[str, list[tuple[str, int]]] = {}
    for slot, word, line in mod.slot_lines:
        per_slot.setdefault(slot, []).append((word, line))
    for slot, ws in sorted(per_slot.items()):
        if len(ws) > 1:
            (w0, l0), (w1, l1) = ws[0], ws[1]
            errs.append(f"{l1}: `choose {slot}` 这一格只能声明一次 —— "
                        f"第一次在第 {l0} 行（`{w0}`），这一行是 `{w1}`")
    # **互相冲突的取值**（`docs/175` §3.4 ⚠）：`no_std` + `gc_auto` **暂时**报错。
    # 看的是**生效值**（显式写的，或那一维的默认档）—— 因为冲突说的是"这个程序最后
    # 是哪两档"，不是"源码里写了哪两行"。报错要**点名为什么冲突**，泛泛的"非法组合"
    # 正是判据点名的反面（`docs/188` 的"宁拒勿猜"）。
    _eff = effective_dims(mod)
    if getattr(mod, "class_needs_runtime", False) and _eff.get("runtime") != "runtime":
        errs.append(f"{mod.class_line if hasattr(mod, 'class_line') else 1}: "
                    f"虚方法/vtable 需要 `choose runtime`（vtable 走运行期的分配器）")
    # 函数值 / 闭包 / 间接调用只在 `choose fp` 下成立（`docs/348`）。
    _FP_ALLOWED[0] = _eff.get("fp") == "fp"
    # 槽的生效值（依赖要核"根满足了吗"，与 `_eff` 同一趟落定）。
    _slot_eff = dict(CORE_SLOT_DEFAULTS)
    _slot_eff.update(mod.slots)
    # **两两查**（不是写死 `(mode, gc)` 那一对）：加一维时这一段一行都不用动。
    # 先后由 `CORE_DIM_ORDER` 定 —— 报错文本要比字节，不能靠 dict/set 的迭代顺序。
    _vals = [_eff[d] for d in CORE_DIM_ORDER]
    # 表是**算出来的**（#1019）：`CORE_NEEDS` / `CORE_FORBIDS` 相交即冲突，
    # `CORE_OPENINGS` 把 narrowing 与 contradiction 分开。诊断正文一字不改。
    _conf = core_conflicts()
    for _i in range(len(_vals)):
        for _j in range(_i + 1, len(_vals)):
            _pair = (_vals[_i], _vals[_j])
            _entry = _conf.get(_pair)
            if _entry:
                _verdict, _why = _entry
                _ln = next((l for _d, _w, l in reversed(mod.choose_lines)
                            if _w in _pair), 1)
                errs.append(f"{_ln}: `{_pair[0]}` 与 `{_pair[1]}` 不能同时选 —— {_why}")

    # ---- **LMS 的运行期预算**（`docs/253` §11.2.1，#1023）。
    # 每一级在 `LMS_LEVEL_BUDGETS` 里声明自己要不要运行期状态。今天七级恰好都是
    # `none` / `instructions` / `outside`，所以 `no_runtime` + `lms_full` **合法** ——
    # 但那是**被检查的性质**，不是"碰巧能编过"：把某一级改成 `state`，这里当场点名。
    if _eff["runtime"] == "no_runtime":
        for _lvl in LMS_TOGGLES:
            if not _lms_level(mod, _lvl):
                continue
            _budget = LMS_LEVEL_BUDGETS[_lvl]
            if _budget == "state":
                _ln = next((l for _d, _w, l in reversed(mod.choose_lines)
                            if _d == "lms"), 1)
                errs.append(
                    f"{_ln}: LMS 的 `{_lvl}` 的预算写的是 `state` —— 它需要一份"
                    f"**运行期状态**，而这份程序声明了 `no_runtime`。"
                    f"`no_runtime` 是**保证**：产物里不许出现那段运行期。"
                    f"要这一级就写 `choose runtime`；不要就把它关掉"
                    f"（`docs/253` §11.2.1 的预算表）")

    # ---- **运行期维是一条保证，不是一句期望**（`docs/217` / `docs/175` §3.6）。
    # `no_runtime`（默认）说的不是"我们希望产物里没有运行期"，而是"**产物里没有运行期**"
    # —— 于是凡是会把它拖进去的构造，**编译期点名拒**（用户 2026-10-09 裁决：按字面做，
    # 规格让路）。这不是"顺手加一条检查"：没有它，`no_runtime` 与 `runtime` 在产物上
    # 没有任何可分辨的差别，"不读源码可判"（`docs/147`）那句就是空的。
    #
    # **默认档也拒**：这一维不写就是 `no_runtime`。所以"老程序一行不改照编"这条从
    # 2026-10-09 起**不再成立** —— 凡用到除法/分配/字符串拼接的程序都要在根单元写一行
    # `choose runtime`。这是**明写的代价**，不是漏掉的一格（`docs/217` §3）。
    if _eff["runtime"] == "no_runtime":
        _sites = mod.rt_sites
        if _sites:
            _name, _line = _sites[0]
            _rest = len(_sites) - 1
            errs.append(
                f"{_line}: 声明了 `no_runtime`，但它会让产物带上运行期 —— {_name}"
                f"（`no_runtime` 是**保证**：产物里不许出现那段运行期）。"
                + (f"这一类构造本单元另有 {_rest} 处。" if _rest else "")
                + "要运行期就在根单元写 `choose runtime`；不要就把这个构造换掉")

    # **渠道闸**（`docs/231` §2）—— **历史**：`vm` 当年只是声明（没有字节码、没有解释器），
    # 所以被关在**发行版**外面（用户 2026-10-11 的话：「不要在发行版 Loment 里被调用…」）。
    # 那条闸与它的理由都在 2026-10-17 用户裁决后拆掉了（见下）。
    #
    # **为什么它当年是一条"闸"而不是一句提醒**：`choose vm` 若在发行版里编得过，它就是
    # **一句用户写得出、却什么也拿不到的承诺** —— 而承诺落空比拒绝更坏。
    #
    # **它不看冲突表**：`vm` 与 `no_runtime` 今天确实合不来（VM 要用运行期），但那是
    # 上面那条**既有的**检查接住的（"声明了 `no_runtime` 但它会让产物带上运行期"），
    # 不是一条新写的冲突 —— 少写一条冲突、多复用一条既有规则，与那条自己的口径一致。
    #
    # **次序**：排在运行期那条**之后** —— 自举侧的合并结果就是这个次序
    # （`checker.lomt` 的强保证块在 `eff_lvm` 那块之前），两边报文次序才对得上。
    # **`vm` 那条闸 2026-10-17 放开**（用户裁决，LVM 完成一大半）：发行版接受 `choose vm`。
    # 放开之后这个维**今天仍是声明**，不是保证 —— 解释器是仓侧的 `tools/lvm.py` 那一族
    # （Python），发行包里没有它，产物也不走字节码。这一句是这一维的**明写边界**，
    # 与 `no_runtime` 那类维同一个口径：声明先于兑现，但承诺的字面意思不许含糊。

    # **对外端口那一维 2026-10-17 放开**（`#406`）：V1（静态 `.a`，`#359`）与 V2（运行期
    # `.so`，`#360`）两半都落齐了，所以发行版里 `choose hosted` 不再是"一句拿不到的承诺"，
    # 这条闸拆掉。用户 2026-10-12 那句「锁掉 LibC … 因为这尚未完工」的前提已经不成立。
    # **`vm` 那条同日也放开了**（用户裁决；当年写的是"引擎还没写"，`docs/264` 之后再说
    # 它凭什么算可用）—— 两扇门今天都开着，读渠道常量的只剩 `.lls`（`docs/231` §2.6）。
    #
    # 棘轮：`loment_channel_test` 里那条探针**留着**、期望**反转**（发行版必须收它），
    # 与 `use libl` 放开时（`#358`）同一个做法。

    _pkg_reported: set[str] = set()
    for d in deps:
        if d.from_addin:
            # `addin` 拉的是**开关设定** —— `choose` 正是它存在的理由，所以那两条
            # "库不许"对它**不适用**（`chooseset.lomt` 还常常以 `addin <自己>` 开头）。
            # 但**核心模式**仍然只有根单元能定：它声明的是**整个程序**的取值，
            # addin 单元里写了就是**静默无效**，必须报出来（静默才是敌人）。
            if d.chooses:
                dim0, word0, _line0 = d.choose_lines[0]
                # **行号不写**（`#702`）：这是**依赖文件**里的一行，而诊断记录整体挂在
                # **入口文件**上 —— 把它当入口的行号发出去，就是一个越过入口 EOF 的
                # 位置（`#31` 那个形状）。指不出正确文件就别编一个：消息里点名文件。
                errs.append(f"`addin` 单元不许声明核心模式"
                            f"（在 {_unit_where(d)} / `{d.name}` 里，`{word0}`）—— "
                            f"{CORE_DIM_ZH[dim0]}是整个程序的，只有根单元能定")
            if d.slots:
                # **槽同一条**（`#1505` 之后补）：`choose lspe_aicheck_true` 写在 addin 里
                # 同样**静默无效** —— 它决定的是整个程序的台账，不是这个单元的。
                # 与上一段共用前缀，所以诊断码照旧是 E022。
                _s0, _sv0, _ = d.slot_lines[0]
                errs.append(f"`addin` 单元不许声明核心模式"
                            f"（在 {_unit_where(d)} / `{d.name}` 里，`{_s0}`=`{_sv0}`）—— "
                            f"槽也是整个程序的，只有根单元能定")
            continue
        # **库要声明它的运行期需求**（`docs/217`）：上面那条"根必须满足依赖"只对
        # **声明了**的依赖有效 —— 一个用了除法却什么都不写的库，会在根写着 `no_runtime`
        # 的时候**静默**把运行期带进产物。那句老报错本来就写着"库该声明**能力需求**，
        # 由项目决定"：这一条就是把它兑现。
        if d.rt_sites and d.chooses.get("runtime") != "runtime":
            _n0, _l0 = d.rt_sites[0]
            # 同上（`#702`）：`_l0` 是**依赖**的行号，不是入口的。
            errs.append(
                f"依赖 `{d.name}`（{_unit_where(d)}）用了会把运行期拖进产物的构造"
                f"（{_n0}），却没有声明 —— 库该声明它的**需求**。在 `{d.name}` 里写一行 "
                f"`choose runtime`")
        if d.chooses:
            # **依赖可以声明它的需求**（`docs/217`，用户 2026-10-09 裁决）。从前这里一律
            # "库不许 `choose`" —— 那让一个要除法的库**两面堵死**：当根编要 `choose runtime`，
            # 当依赖又不许写（`loment/lib/proc.lomt` 实测就卡在这儿）。新规矩：依赖的声明
            # **是需求**，根单元的取值**必须满足它**（一致）；不一致才报，报的时候两边都点名。
            #
            # **读 `chooses` 而不是 `choose_lines`**（`docs/324`）：包清单（`pkg.lomp`
            # 的 `runtime()`）注入的需求没有源码行 —— 它照样是需求，漏读它会让
            # `no_runtime` 的根静默用上要运行期的包。
            _seen: set[str] = set()
            for dim0, word0 in d.chooses.items():
                if dim0 in _seen:
                    continue        # 同一维写两次是**依赖自己**的错，不在这儿重复报
                _seen.add(dim0)
                # 同一个包只报一次（`docs/324`）：一张 `use` 图里 calendar 会带进 mem，
                # 而两条说的是同一件事 —— 包级需求报包级一次就够。
                if d.rt_from_pkg and dim0 == "runtime":
                    if d.rt_from_pkg in _pkg_reported:
                        continue
                    _pkg_reported.add(d.rt_from_pkg)
                if _eff[dim0] != word0:
                    # 位置见上面 `#702`：`_line0` 是依赖文件里的行号，不是入口的。
                    # 措辞保住 `依赖 \`X\` 要求 ` 这个前缀 —— `loment_diag.RULES` 的
                    # E022 按它锚（`test_every_message_the_compiler_can_print_has_a_code`）。
                    _pkg = (f"（需求来自包 `{d.rt_from_pkg}` 的 `pkg.lomp`）"
                            if dim0 == "runtime" and d.rt_from_pkg else "")
                    errs.append(
                        f"依赖 `{d.name}` 要求 {CORE_DIM_ZH[dim0]}=`{word0}`{_pkg}，"
                        f"而根单元这一维是 `{_eff[dim0]}` —— 依赖的声明是**需求**，"
                        f"根必须满足它（在 {_unit_where(d)} 里）。"
                        f"在根单元写一行 `choose {word0}`")
        if d.slots:
            # **槽也按"需求"办**：它决定整个程序的台账，所以库声明的是"我希望
            # 这个程序开着/关着"，根必须满足 —— 与上面那条同一形状。静默忽略会
            # 让 `choose lspe_aicheck_true` 在库里变成一行没人读的注释。
            _sseen: set[str] = set()
            for _s0, _sv0, _line0 in d.slot_lines:
                if _s0 in _sseen:
                    continue
                _sseen.add(_s0)
                if _slot_eff[_s0] != _sv0:
                    errs.append(
                        f"依赖 `{d.name}` 要求 核心模式的槽 `{_s0}`=`{_sv0}`，"
                        f"而根单元这一格是 `{_slot_eff[_s0]}` —— 依赖的声明是**需求**，"
                        f"根必须满足它（在 {_unit_where(d)} 里）。"
                        f"在根单元写一行 `choose lspe_{_s0}_{_sv0}`")
        if d.addin_lines:
            _nm, _ln = d.addin_lines[0]
            errs.append(f"库不许 `addin`（在 {_unit_where(d)} / `{d.name}` 里，"
                        f"`addin {_nm}`）—— `addin` 是**根单元**专属的开关设定，"
                        f"装载器只走「根 + 根 `addin` 到的单元」那张图，所以库里的 "
                        f"`addin` **不会生效**。库要装代码请用 `use`")

    # ---- 命令声明（`docs/223` 形态 B）：`pub fn loment_command() -> str { return "名字"; }`
    #
    # 一个单元要么是**一条命令**（声明 + `command_main`），要么是普通程序（`_start`）。
    # 三条判断都在这一处 —— 与 `choose` / `addin` 同一层，两个实现要对齐的只有这里。
    for d in deps:
        if d.command_line:
            errs.append(f"库不许声明命令（在 {_unit_where(d)} / `{d.name}` 里）—— 命令是"
                        f"**可执行产物**的身份，而库是给别人 `use` 的代码。"
                        f"把它挪进入口单元")
    if mod.command_line:
        _cline, _cname = mod.command_line, mod.command
        if mod.command_bad:
            errs.append(f"{_cline}: 命令声明的形状不对（{mod.command_bad}）—— 写成块那种"
                        f"`register 名字 {{ … }}`，或者写成**返回一个字面量**的函数："
                        f'`pub fn loment_command() -> str {{ return "名字"; }}`')
        elif _cname in RESERVED_COMMANDS:
            errs.append(f"{_cline}: `{_cname}` 是 loment 的官方命令 —— 启动器**官方优先**"
                        f"（`loment {_cname}` 永远走官方那份，PATH 上的同名文件顶不掉），"
                        f"所以这个名字注册上去**永远跑不到**。换一个名字")
        elif not valid_command_name(_cname):
            errs.append(f"{_cline}: 命令名 `{_cname}` 不合法 —— 启动器按**文件名**找命令"
                        f"（`loment <名>` -> `loment-<名>`），所以名字只能是 "
                        f"`[A-Za-z0-9_-]`、长度 1..64")
    _cm = next((f for f in mod.funcs if f.name == "command_main"), None)
    if mod.command_line and _cm is None:
        # 两半少了一半。这一向是**链接期**才炸的（生成的 `_start` 去调一个不存在的符号），
        # 所以拦在检查这一步 —— 码与"有体没声明"同一个：修法都是把两半凑齐。
        errs.append(f"{mod.command_line}: 声明了命令却没有 `command_main` —— 工具链生成的"
                    f"入口要调它，没有它就得等到**链接**才报错。补上 "
                    f"`fn command_main(argv: ptr, argc: u32) -> u32`，或者删掉那条声明")
    if _cm is not None:
        if not mod.command_line:
            errs.append(f"{_cm.line}: 写了 `command_main` 却没有命令声明 —— 它**不会被"
                        f"调用**（静默失效）。补上 "
                        f'`pub fn loment_command() -> str {{ return "名字"; }}`，'
                        f"或者把入口改回 `_start`")
        _st = next((f for f in mod.funcs if f.name == "_start"), None)
        if _st is not None:
            errs.append(f"{_cm.line}: `_start` 与 `command_main` 同时存在 —— 进程入口只能"
                        f"有一个。声明了命令就由工具链生成入口，删掉 `_start`；"
                        f"不想要命令就删掉那条声明")
        elif [p.type for p in _cm.params] != ["ptr", "u32"] or _cm.ret != "u32":
            errs.append(f"{_cm.line}: `command_main` 的签名不对 —— 入口是 "
                        f"`fn command_main(argv: ptr, argc: u32) -> u32`（拿到的整块缓冲就是"
                        f"`/proc/self/cmdline`，`argv[0]` 是命令自己的路径）")
    sw = mod.switches
    if sw is not None:
        n = len(sw.defs) + len(sw.vals) + sw.ndup
        if n > MAX_CHOOSE:
            errs.append(f"1: `choose` 有 {n} 条, 超过上限 {MAX_CHOOSE} —— 开关太多会把"
                        f"编译期的状态表撑爆; 拆成几个模块, 或改用 `addin`")
        for name, line, first in sorted(sw.dup):
            errs.append(f"{line}: 开关 `{name}` 写了两次（第一次在第 {first} 行）—— "
                        f"同一件事写两遍就没有答案了; 删掉一条")
        for name, (_on, line) in sorted(sw.vals.items()):
            # **LMS 的七个细开关由编译器定义**（`docs/253` §11.4）：它们是这一维的
            # 细分，不需要用户再写一遍 `set choose lms_check { … }`。
            if (name not in sw.defs and name not in sw.seeded
                    and name not in LMS_TOGGLES and name not in DOMAIN_SWITCHES):
                errs.append(f"{line}: 未定义的开关 `{name}` —— 先写 "
                            f"`set choose {name} {{ … }}` 定义它")
        for d in deps:
            if d.from_addin:
                continue        # `addin` 拉的是开关设定 —— 它的 choose 正是用途
            if d.own_switches is not None and (d.own_switches.defs or d.own_switches.vals):
                errs.append(f"1: 库不许 `choose`（在 `{d.name}` 里）")

    # ---- 单元级唯一性 (2026-09-11 补): 发射出来的符号名是**平的**。
    # 内核线按名字找入口 (`_start` / `timer_isr` / syscall 包装, 见 docs/155 §3), 所以
    # 私有符号不能靠 mangling 变成模块限定名 —— 平的名字就是 ABI。代价: 同一单元里两个
    # 模块声明同名顶层符号时, 后端会发出**两条 `define @helper`** (非法 IR), 调用点还会
    # 解析到同一个函数 (静默错编)。以前只有"入口模块 vs 依赖的 pub"会报, 依赖之间的私有
    # 重名一路静默 —— 这里补齐。预置枚举 (Option/Result) 由 load() 注入每个模块, 排除。
    # 同一模块内部的重名由下面各自的规则报, 这里只管跨模块。
    # 闸立在这条**上面**: 单元的**名字**先得唯一。两份文件都写 `module same` 时,
    # 下面那把按名字去重的闸会把它们当成同一个模块 —— 闸不响, 产物里两条
    # `define @f` (非法 IR), 一直拖到链接器才炸成内部异常 (`#139`)。
    seen_unit: dict[object, Module] = {}
    for m0 in [*deps, mod]:
        seen_unit.setdefault(_unit_id(m0), m0)
    seen_name: dict[str, Module] = {}
    dup_unit = False
    for m0 in seen_unit.values():
        prev = seen_name.get(m0.name)
        if prev is None:
            seen_name[m0.name] = m0
        else:
            dup_unit = True
            # 措辞里带"重名" —— 与既有的 E-DUP 口径一致（`loment_diag.RULES` 的 E013
            # 就是按这几个词锚的；换一种说法会让这条消息掉出分类表，
            # `loment_tools_test::test_m64_all_reference_messages_are_classified` 当场红）。
            errs.append(f"1: 单元名 `{m0.name}` 重名 —— {_unit_where(prev)} 与 "
                        f"{_unit_where(m0)} 两份文件都声明了它；单元的发射符号是平的 "
                        f"(ABI)，两份同名单元会把同一个符号定义两遍。改掉其中一个 `module` 名")

    # 名字已经撞了的话下面这条**不再报** —— 那些"同名符号"全是上面那条的症状,
    # 一起倒出来只会把根因埋掉 (第一个错才是根因)。
    if not dup_unit:
        seen_decl: dict[str, Module] = {}   # name -> 先声明它的那个**单元**
        for m0 in [*deps, mod]:
            decls = [(f.name, f.line, "函数") for f in m0.funcs]
            decls += [(s.name, s.line, "结构体") for s in m0.structs]
            decls += [(e.name, e.line, "枚举") for e in m0.enums if not e.from_prelude]
            decls += [(c.name, c.line, "常量") for c in m0.consts]
            for nm, ln, kind in decls:
                prev = seen_decl.get(nm)
                if prev is None:
                    seen_decl[nm] = m0
                elif _unit_id(prev) != _unit_id(m0):
                    # **两边都点名**（`#141`）：原先写"与模块 {prev} 重名", 而那是
                    # **模块名**、不是撞车的那个符号 —— `函数 f 与模块 ma 重名` 让用户
                    # 去调解一个 `f` 与 `ma` 之间的冲突, 而这两个名字不撞车。真正撞车的
                    # 是**两份单元都发射 `f`**, 所以两份模块名与两份文件都写出来,
                    # 而不是只说其中一份。措辞仍留"重名"二字 —— `loment_diag.RULES` 的
                    # E013 按这几个词锚, 换一种说法这条消息会掉出分类表。
                    errs.append(
                        f"{ln}: {kind} `{nm}` 重名 —— {_unit_where(prev)}（模块 "
                        f"`{prev.name}`）与 {_unit_where(m0)}（模块 `{m0.name}`）两个"
                        f"单元都会发射 `{nm}`；单元的发射符号是平的 (ABI)，调用点也解析"
                        f"到同一个函数。改掉其中一个")


    # 结构体: 名字/字段唯一, 类型已声明
    for s in mod.structs:
        if s.name in structs:
            errs.append(f"{s.line}: 结构体 {s.name} 重复定义")
        if s.name in TYPES:
            errs.append(f"{s.line}: 结构体 {s.name} 与基类型同名")
        seen_f: set[str] = set()
        for fn, _ft in s.fields:
            if fn in seen_f:
                errs.append(f"{s.line}: 结构体 {s.name} 字段 {fn} 重复")
            seen_f.add(fn)
        if not s.fields:
            errs.append(f"{s.line}: 结构体 {s.name} 为空")
        structs[s.name] = s
    # 枚举: 名字/变体唯一
    for e in mod.enums:
        if e.name in enums or e.name in structs:
            errs.append(f"{e.line}: 枚举 {e.name} 重复定义")
        if e.name in TYPES:
            errs.append(f"{e.line}: 枚举 {e.name} 与基类型同名")
        seen_v: set[str] = set()
        for v in e.variants:
            if v in seen_v:
                errs.append(f"{e.line}: 枚举 {e.name} 变体 {v} 重复")
            seen_v.add(v)
        if not e.variants:
            errs.append(f"{e.line}: 枚举 {e.name} 为空")
        enums[e.name] = e
    known = set(TYPES) | set(structs) | set(enums)

    for s in mod.structs:
        for fn, ft in s.fields:
            if not _type_ok(ft, known):
                errs.append(f"{s.line}: 未知类型 {ft}（结构体 {s.name}.{fn} 的字段类型）")
    for e in mod.enums:
        for v, pt in e.payloads.items():
            if not _type_ok(pt, known):
                errs.append(f"{e.line}: 未知类型 {pt}（枚举 {e.name}::{v} 的载荷类型）")

    # 常量 (仅整型)
    seen_const: set[str] = set()
    fnames = {f.name for f in mod.funcs} | {x.name for x in mod.externs}
    for c in mod.consts:
        if c.name in seen_const or c.name in structs or c.name in enums or c.name in fnames \
                or c.name in dep_names:
            errs.append(f"{c.line}: 常量 {c.name} 与既有声明重名")
        seen_const.add(c.name)
        if c.type == "str":
            if getattr(mod, "profile", "") not in TUR3_PLUS or not isinstance(c.value, str):
                errs.append(f"{c.line}: 常量 {c.name} 类型必须是整型，得到 {c.type}")
        elif c.type not in INT_TYPES:
            errs.append(f"{c.line}: 常量 {c.name} 类型必须是整型，得到 {c.type}")
        const_scope[c.name] = c.type

    for f in mod.funcs:
        if f.name in funcs:
            errs.append(f"{f.line}: 函数 {f.name} 重复定义")
        funcs[f.name] = f
    # ---- 外部函数声明 (docs/173)。三条与普通函数不同的口径:
    #   ① **彼此可以重名**: 两个模块各自 `extern fn malloc` 指的是**同一个外部符号**
    #      (等于 C 里重复包一个头文件), 不该报重名。所以用 setdefault, 不覆盖。
    #   ② 与**普通函数**（含依赖的 pub）撞名则报错: 那是两条不同的实现绑到同一个名字上。
    #   ③ 签名只收标量与 ptr —— 聚合/str/变参都会改变调用点形状, 出现就报 E021, 不静默错编。
    for m0 in [*deps, mod]:
        for x in m0.externs:
            if m0 is not mod and not x.pub:
                continue
            prev = funcs.get(x.name)
            if prev is not None and not prev.extern:
                errs.append(f"{x.line}: 外部函数 {x.name} 与既有函数重名 —— "
                            f"两个不同的实现不能绑到同一个名字上")
                continue
            funcs.setdefault(x.name, x)
    for x in mod.externs:
        if x.ret not in ("()",) and not _extern_ty_ok(x.ret):
            errs.append(f"{x.line}: 外部函数 {x.name} 的返回类型 {x.ret} 不支持 —— "
                        f"第 1 阶段只收标量与 ptr (docs/173 §3)")
        for p in x.params:
            if not _extern_ty_ok(p.type):
                errs.append(f"{x.line}: 外部函数 {x.name} 的参数 {p.name} 类型 {p.type} "
                            f"不支持 —— 第 1 阶段只收标量与 ptr (docs/173 §3)")
    seen_caps: set[str] = set()
    for c in mod.caps:
        if c.name in seen_caps:
            errs.append(f"{c.line}: 能力 {c.name} 重复声明")
        seen_caps.add(c.name)
        if not (c.lo_inf or c.hi_inf) and c.lo > c.hi:
            errs.append(f"{c.line}: 能力 {c.name} 域下界 {c.lo} > 上界 {c.hi}")
        if not c.lo_inf and c.lo < 0:
            errs.append(f"{c.line}: 能力 {c.name} 域下界为负")
        # 时律的参数与容量（`docs/306` §5）：参数必须为正；`consumed` 还要放得下计数器。
        errs += _cap_constraint_errors("能力", c.name, c.lo, c.hi, c.lo_inf, c.hi_inf,
                                       c.kind, c.param, c.line)
        for ex in mod.excluded:  # M41: 出界声明的空间不得被能力使用
            space = ex.split(":")[0].strip()
            if space and space == c.space:
                errs.append(f"{c.line}: 能力 {c.name} 使用了 excluded 的空间 {space}")

    # 能力名在**单元**里唯一（与自举侧的 ctab 同一口径）。同一模块内的重复由上面
    # 那条 `seen_caps` 报；这里只报**跨文件**的重复 —— 依赖先、入口后，位置写在
    # 后面那一条声明的文件里（#1175：从前参考实现让入口的范围静默覆盖依赖）。
    if not _dep_pass:
        unit_seen: dict[str, Module] = {}
        for m0 in [*deps, mod]:
            for c in m0.caps:
                prev = unit_seen.get(c.name)
                if prev is not None and prev is not m0:
                    errs.append(f"{_unit_where(m0)}: {c.line}: 能力 {c.name} 与 "
                                f"{_unit_where(prev)} 中的同名声明重复")
                else:
                    unit_seen[c.name] = m0

    # **行为轴**（`docs/218` §7 第 2 件，2026-10-11）：上面那条 M41 比的是**名字**
    # （`excluded "usb"` 对 `capability … : usb[…]`）—— 它**从不看行为**，所以
    # "声明了不碰网络、代码里却在调 `socket`"是它看不见的。补上的就是这一条。
    #
    # **两轴必须分开**（`docs/218` §8 最后两行）：这条是**权威**读法（"这个门不开"），
    # 与 `docs/208` 那条**保密**读法（"我不会把数据送出去"，由 M41 那一族管）不是一件事 ——
    # 拿一条冒充两条，正是那次更正重演的路径。所以这里只判"**开了没有**"，
    # 不判"外发的字节里有没有本域的数据"。
    for site_line, num in _machine_call_sites(mod):
        if SURFACE_NUMBERS.get(num) != "net":
            continue
        for ex in mod.excluded:
            space = ex.split(":")[0].strip()
            if space in EXCLUDED_NET_SPACES:
                errs.append(f"{site_line}: 机调用号 {num} 使用了 excluded 的空间 {space}")
                break                      # 一个站点只报一次（两个写法都写了也还是一次）

    lifetime = _eff["lifetime"]
    _lt_sums: dict[str, frozenset[int]] = {}
    if lifetime != "lifetime_no":
        for _n, _fn in funcs.items():
            _lt_sums.setdefault(_n, _lifetime_summary(_fn, structs, lifetime, errs))
        for _s in mod.structs:
            for _fnm, _ft in _s.fields:
                _lifetime_marker_errs(_ft, [], lifetime,
                                      _s.line, errs, f"结构体 {_s.name}.{_fnm}")
    for f in mod.funcs:
        if not _type_ok(f.ret, known):
            errs.append(f"{f.line}: 未知类型 {f.ret}（函数 {f.name} 的返回类型）")
        scope: dict[str, str] = dict(const_scope)  # 模块级常量在函数体内可见
        # **形参之间**重名才算 E013（`#217`）：`scope` 一开始装着模块级常量，拿它判重
        # 会把"形参与常量同名"（合法，形参遮蔽常量）报成"参数重复" —— 两次误报一次也没挡住。
        _pnames: set[str] = set()
        for p in f.params:
            if p.name in _pnames:
                errs.append(f"{f.line}: 函数 {f.name} 参数 {p.name} 重复")
            _pnames.add(p.name)
            if not _type_ok(p.type, known):
                errs.append(f"{f.line}: 未知类型 {p.type}（参数 {p.name} 的类型）")
            if p.space and not (_is_array(p.type) or _is_slice(p.type) or p.type == "ptr"):
                errs.append(f"{f.line}: 参数 {p.name} 的类型 {p.type} 不能带空间 "
                            f"（只有数组 / 切片 / ptr 可以）")
            scope[p.name] = p.type

        dstack: list = []  # docs/313：当前生效的块级域（外→内）
        _bs = block_scope_on(getattr(mod, "profile", "") or "")

        def walk(stmts: list, fscope: dict[str, str],
                 declared: dict[str, int] | None = None) -> None:
            # `declared` 只在块作用域版次里非空：它记**本块**声明过的名字 -> 首次行号。
            # 外层同名不算重复（遮蔽允许）；同一个块里第二次 `let` 才是 E013。
            if _bs and declared is None:
                declared = {}
            for s in stmts:
                if isinstance(s, Let):
                    _bind_lambda(s.expr, s.type)      # 闭包形参类型从 let 的标注推
                    _walk_expr(s.expr, fscope, funcs, structs, errs, enums, lifetime)
                    _fbq = _find_node(s.expr, Fallback)
                    if _fbq is not None and _fbq.kind == "catch_return":
                        _stq = expr_type(_fbq.value, fscope, funcs, structs)
                        if _stq is not None and _stq != f.ret:
                            errs.append(
                                f"{s.line}: `catch return` 要求函数 {f.name} 返回 {_stq}"
                                f"（同一个枚举），声明的是 {f.ret}")
                    _auto_bad = False
                    if s.type == "auto":
                        # `let x: auto = e;` / `let x := e;`（`docs/347`）：推断写回
                        # `s.type`，下游（发射、局部收集、Rust 后端）照常读它。
                        _it = (None if s.expr is None
                               else _auto_type(s.expr, fscope, funcs, structs, const_scope))
                        if _it is None:
                            errs.append(
                                f"{s.line}: `auto` 推断不出 {s.name} 的类型 —— 初值必须"
                                f"把类型写在源里（变量、字段、`as T` 转换或 `true`/`false`）")
                            s.type = "u32"     # 占位：别让同一句再报一次"未知类型 auto"
                            _auto_bad = True
                        else:
                            s.type = _it
                    if not _type_ok(s.type, known):
                        errs.append(f"{s.line}: 未知类型 {s.type}（let {s.name} 的类型）")
                    if _is_array(s.type) and isinstance(s.expr, ArrayLit):
                        want = _array_len(s.type)
                        if want != len(s.expr.items):
                            errs.append(
                                f"{s.line}: 数组长度不符: 声明 {want}，字面量 {len(s.expr.items)}"
                            )
                    t = expr_type(s.expr, fscope, funcs, structs)
                    if t is not None and not _auto_bad and not _type_compat(t, s.type):
                        errs.append(f"{s.line}: let {s.name}: {s.type} = 表达式类型 {t}")
                    if s.space and not _auto_bad and not (
                            _is_array(s.type) or _is_slice(s.type) or s.type == "ptr"):
                        errs.append(f"{s.line}: {s.name} 的类型 {s.type} 不能带空间 "
                                    f"（只有数组 / 切片 / ptr 可以）")
                    if declared is not None:
                        _prev = declared.get(s.name)
                        if _prev is not None:
                            errs.append(
                                f"{s.line}: 变量 {s.name} 在这个块里已经声明过"
                                f"（第一次在第 {_prev} 行）")
                        else:
                            declared[s.name] = s.line
                    fscope[s.name] = s.type
                elif isinstance(s, DomainBlock):  # docs/313 §2
                    errs.extend(_cap_constraint_errors(
                        "域", s.name or s.space, s.lo, s.hi, s.lo_inf, s.hi_inf,
                        s.kind, s.param, s.line))
                    for outer in dstack:
                        if s.name and outer.name == s.name:
                            errs.append(f"{s.line}: 域 {s.name} 与外层同名（块内不许遮蔽）")
                        if outer.space == s.space:
                            # C1：同空间的内层必须落在（或等于）外层形状里。
                            inside = (
                                (outer.lo_inf or (not s.lo_inf and s.lo >= outer.lo))
                                and (outer.hi_inf or (not s.hi_inf and s.hi <= outer.hi))
                            )
                            if not inside:
                                errs.append(
                                    f"{s.line}: 域 {s.name or s.space} 的形状不在外层 "
                                    f"{outer.name or outer.space} 之内")
                    for ex in mod.excluded:
                        space = ex.split(":")[0].strip()
                        if space and space == s.space:
                            errs.append(f"{s.line}: 域 {s.name or s.space} 使用了 "
                                        f"excluded 的空间 {space}")
                    dstack.append(s)
                    walk(s.body, dict(fscope), {} if _bs else None)
                    dstack.pop()
                elif isinstance(s, Assign):
                    _walk_expr(s.target, fscope, funcs, structs, errs, enums, lifetime)
                    _walk_expr(s.expr, fscope, funcs, structs, errs, enums, lifetime)
                    tt = expr_type(s.target, fscope, funcs, structs)
                    et = expr_type(s.expr, fscope, funcs, structs)
                    if isinstance(s.target, Index):
                        ot = expr_type(s.target.obj, fscope, funcs, structs)
                        if ot and _is_slice(ot) and not _is_mut_slice(ot):
                            errs.append(f"{s.line}: 只读切片不能写 (形参需声明 mut [T])")
                    if isinstance(s.target, Ident) and s.target.name not in fscope:
                        errs.append(f"{s.line}: 赋值未声明的变量 {s.target.name}")
                    else:
                        _lv = isinstance(s.target, (Ident, Index))
                        if lifetime != "lifetime_no" and (
                                isinstance(s.target, FieldAccess)
                                or (isinstance(s.target, Un) and s.target.op == "*")):
                            _lv = True          # 写穿字段 / `*r = v`（`docs/299`）
                        if not _lv:
                            errs.append(f"{s.line}: 赋值目标不是左值")
                    if tt is not None and et is not None and not _type_compat(tt, et):
                        errs.append(f"{s.line}: 赋值 {tt} = 表达式类型 {et}")
                elif isinstance(s, Block):
                    walk(s.body, dict(fscope), {} if _bs else None)
                elif isinstance(s, If):
                    _walk_expr(s.cond, fscope, funcs, structs, errs, enums, lifetime)
                    ct = expr_type(s.cond, fscope, funcs, structs)
                    if ct is not None and ct != "bool":
                        errs.append(f"{s.line}: if 条件类型 {ct}，应为 bool")
                    if _bs:
                        walk(s.then, dict(fscope), {})
                        walk(s.otherwise, dict(fscope), {})
                    else:
                        walk(s.then, fscope)
                        walk(s.otherwise, fscope)
                elif isinstance(s, While):
                    _walk_expr(s.cond, fscope, funcs, structs, errs, enums, lifetime)
                    ct = expr_type(s.cond, fscope, funcs, structs)
                    if ct is not None and ct != "bool":
                        errs.append(f"{s.line}: while 条件类型 {ct}，应为 bool")
                    walk(s.body, dict(fscope), {} if _bs else None)
                elif isinstance(s, Guard):  # P4: 能力域检查
                    _walk_expr(s.expr, fscope, funcs, structs, errs, enums, lifetime)
                    if s.aux is not None:
                        _walk_expr(s.aux, fscope, funcs, structs, errs, enums, lifetime)
                    if s.is_block:  # docs/313：块级域，名字只在这个 {} 里
                        k = s.kind_id
                        if (k in _AUX_KIND_IDS) != (s.aux is not None):
                            errs.append(
                                f"{s.line}: 域 {s.cap} 是 {CAP_KIND_NAME[k]} 域，guard "
                                f"{'需要' if k in _AUX_KIND_IDS else '不接受'}第二个实参")
                        elif isinstance(s.expr, IntLit) and k in (0, 1, 8):
                            v = s.expr.value
                            if k == 8 and s.param > 0:
                                v = v % s.param
                            inside = ((s.flags & 1 != 0 or v >= s.lo)
                                      and (s.flags & 2 != 0 or v <= s.hi))
                            if k in (0, 8) and not inside:
                                errs.append(
                                    f"{s.line}: 域 {s.cap} 索引 {v} 越界"
                                    f"（形状 [{s.lo}..{s.hi}]）")
                            if k == 1 and inside:
                                errs.append(
                                    f"{s.line}: 域 {s.cap} 是危险域，索引 {v} 落在禁止区内")
                        continue
                    cap = unit_caps.get(s.cap)
                    if cap is None:
                        errs.append(f"{s.line}: guard 引用了未声明的能力 {s.cap}")
                    elif (cap.kind in CAP_AUX_KINDS) != (s.aux is not None):
                        # 语境类的三支（subject / witnessed / flow）**必须**带第二个实参；
                        # 其余一律不带 —— 少给或多给都是把语义写错，不静默降级。
                        errs.append(
                            f"{s.line}: 能力 {s.cap} 是 {cap.kind} 域，guard "
                            f"{'需要' if cap.kind in CAP_AUX_KINDS else '不接受'}第二个实参")
                    elif isinstance(s.expr, IntLit) and cap.kind in ("regular", "danger", "cyclic"):
                        # 静态可判的只有不依赖钟、也不依赖第二实参的那几种：
                        # 字面量直接判；`cyclic(P)` 判的是**回绕后**的位置。
                        v = s.expr.value
                        if cap.kind == "cyclic" and cap.param > 0:
                            v = v % cap.param
                        inside = ((cap.lo_inf or v >= cap.lo)
                                  and (cap.hi_inf or v <= cap.hi))
                        if cap.kind in ("regular", "cyclic") and not inside:
                            errs.append(
                                f"{s.line}: 能力 {s.cap} 域 {_cap_shape(cap)}，索引 {v} 越界")
                        if cap.kind == "danger" and inside:
                            errs.append(
                                f"{s.line}: 能力 {s.cap} 是危险域，索引 {v} 落在禁止区内")
                elif isinstance(s, Quality):  # docs/306 §5.2 第 7 条
                    dom = next((d for d in reversed(dstack) if d.name == s.cap), None)
                    cap = unit_caps.get(s.cap) if dom is None else None
                    _walk_expr(s.expr, fscope, funcs, structs, errs, enums, lifetime)
                    if dom is not None:
                        if dom.kind != "adaptive":
                            errs.append(f"{s.line}: quality 只用于自适应域，"
                                        f"域 {s.cap} 是 {dom.kind}")
                    elif cap is None:
                        errs.append(f"{s.line}: quality 引用了未声明的能力 {s.cap}")
                    elif cap.kind != "adaptive":
                        errs.append(f"{s.line}: quality 只用于自适应域，"
                                    f"能力 {s.cap} 是 {cap.kind}")
                    qt = expr_type(s.expr, fscope, funcs, structs)
                    if qt is not None and qt not in INT_TYPES:
                        errs.append(f"{s.line}: quality 的值类型 {qt}，应为整型")
                elif isinstance(s, Discharge):  # docs/307 §5
                    dom = next((d for d in reversed(dstack) if d.name == s.cap), None)
                    cap = unit_caps.get(s.cap) if dom is None else None
                    _walk_expr(s.expr, fscope, funcs, structs, errs, enums, lifetime)
                    if dom is not None:
                        if dom.kind != "reachable":
                            errs.append(f"{s.line}: discharge 只用于可达域，"
                                        f"域 {s.cap} 是 {dom.kind}")
                    elif cap is None:
                        errs.append(f"{s.line}: discharge 引用了未声明的能力 {s.cap}")
                    elif cap.kind != "reachable":
                        errs.append(f"{s.line}: discharge 只用于可达域，"
                                    f"能力 {s.cap} 是 {cap.kind}")
                    dt = expr_type(s.expr, fscope, funcs, structs)
                    if dt is not None and dt not in INT_TYPES:
                        errs.append(f"{s.line}: discharge 的索引类型 {dt}，应为整型")
                elif isinstance(s, Retire):  # docs/320 S1
                    dom = next((d for d in reversed(dstack) if d.name == s.cap), None)
                    cap = unit_caps.get(s.cap) if dom is None else None
                    _walk_expr(s.expr, fscope, funcs, structs, errs, enums, lifetime)
                    if dom is not None:
                        if dom.kind != "revision":
                            errs.append(f"{s.line}: retire 只用于 revision 域，"
                                        f"域 {s.cap} 是 {dom.kind}")
                    elif cap is None:
                        errs.append(f"{s.line}: retire 引用了未声明的能力 {s.cap}")
                    elif cap.kind != "revision":
                        errs.append(f"{s.line}: retire 只用于 revision 域，"
                                    f"能力 {s.cap} 是 {cap.kind}")
                    rt = expr_type(s.expr, fscope, funcs, structs)
                    if rt is not None and rt not in INT_TYPES:
                        errs.append(f"{s.line}: retire 的索引类型 {rt}，应为整型")
                elif isinstance(s, Revoke):  # docs/306 §6.1 C2
                    # 目标与 `revocable` 在 `_resolve_domains` 里已经核过（与 `couple`
                    # 同一条路：解析期就报）；这里只管位置表达式的类型。
                    if s.expr is not None:
                        _walk_expr(s.expr, fscope, funcs, structs, errs, enums)
                        rt = expr_type(s.expr, fscope, funcs, structs)
                        if rt is not None and rt not in INT_TYPES:
                            errs.append(f"{s.line}: revoke 的位置类型 {rt}，应为整型")
                elif isinstance(s, For):
                    _walk_expr(s.lo, fscope, funcs, structs, errs, enums, lifetime)
                    _walk_expr(s.hi, fscope, funcs, structs, errs, enums, lifetime)
                    lt = expr_type(s.lo, fscope, funcs, structs)
                    ht = expr_type(s.hi, fscope, funcs, structs)
                    for bt, bw in ((lt, "下界"), (ht, "上界")):
                        if bt is not None and bt not in INT_TYPES:
                            errs.append(f"{s.line}: for {bw}类型 {bt}，应为整型")
                    body_scope = dict(fscope)
                    body_scope[s.var] = lt or ht or "u32"
                    walk(s.body, body_scope, {} if _bs else None)
                elif isinstance(s, Match):
                    _walk_expr(s.subject, fscope, funcs, structs, errs, enums, lifetime)
                    st = expr_type(s.subject, fscope, funcs, structs)
                    ed = enums.get(st) if st else None
                    if ed is None:
                        errs.append(f"{s.line}: match 主体类型 {st} 不是枚举")
                    seen_pat: set = set()
                    has_wild = False
                    for pat, body in s.arms:
                        arm_scope = dict(fscope)
                        if pat is None:
                            has_wild = True
                        else:
                            if ed is not None:
                                if pat.enum != ed.name:
                                    errs.append(
                                        f"{pat.line}: 模式 {pat.enum}::{pat.variant} 与主体枚举 {ed.name} 不符"
                                    )
                                elif pat.variant not in ed.variants:
                                    errs.append(f"{pat.line}: 枚举 {ed.name} 无变体 {pat.variant}")
                                elif pat.variant in ed.payloads and not pat.bind:
                                    errs.append(
                                        f"{pat.line}: 变体 {pat.enum}::{pat.variant} 有载荷，模式需绑定变量"
                                    )
                                elif pat.variant not in ed.payloads and pat.bind:
                                    errs.append(
                                        f"{pat.line}: 变体 {pat.enum}::{pat.variant} 无载荷，不能绑定"
                                    )
                                elif pat.bind:
                                    arm_scope[pat.bind] = ed.payloads[pat.variant]
                            key = (pat.enum, pat.variant)
                            if key in seen_pat:
                                errs.append(f"{pat.line}: 重复模式 {pat.enum}::{pat.variant}")
                            seen_pat.add(key)
                        walk(body, arm_scope, {} if _bs else None)
                    if ed is not None and not has_wild:
                        missing = [v for v in ed.variants if (ed.name, v) not in seen_pat]
                        if missing:
                            errs.append(
                                f"{s.line}: match 不穷尽，缺 {', '.join(missing)}（或加 _ 通配）"
                            )
                elif isinstance(s, Return):
                    if s.expr is None:
                        # 裸 `return;`（`docs/296` §2.6）：只在没有返回类型的函数里成立。
                        if f.ret != "()":
                            errs.append(f"{s.line}: `return;` 不带值，函数 {f.name} 声明 {f.ret}")
                    else:
                        _walk_expr(s.expr, fscope, funcs, structs, errs, enums, lifetime)
                        # 带**按借捕获**的闭包不能返回（`docs/348`）：它借的东西活不过
                        # 这个函数。按值捕获的可以逃逸（捕获的是一份拷贝）。
                        if isinstance(s.expr, Lambda) and any(b for _, _, b in s.expr.captures):
                            errs.append(f"{s.line}: 带按借捕获的闭包不能返回 —— "
                                        f"它借的东西活不过这个函数")
                        t = expr_type(s.expr, fscope, funcs, structs)
                        if t is not None and not _type_compat(t, f.ret):
                            errs.append(f"{s.line}: return 类型 {t}，函数 {f.name} 声明 {f.ret}")
                elif isinstance(s, ExprStmt):
                    _walk_expr(s.expr, fscope, funcs, structs, errs, enums, lifetime)
                elif isinstance(s, Lgc):
                    # `docs/309`：预算必须是 u64 纳秒；整数字面量按 u64 收（`10ms` 的糖
                    # 已经在解析期折成 IntLit）。窗口体已经摊平成兄弟语句。
                    if s.budget is not None and not isinstance(s.budget, IntLit):
                        errs.append(
                            f"{s.line}: `lgc` 的预算要是编译期时长（`10ms` / `500us`）")
                elif isinstance(s, Defer):
                    # `docs/296` §2.3：参数在声明处求值（类型在这里查），调用在块出口重放。
                    if not isinstance(s.call, Call):
                        errs.append(f"{s.line}: defer 只收函数调用（`defer f(a, b);`）")
                    else:
                        _walk_expr(s.call, fscope, funcs, structs, errs, enums, lifetime)

        walk(f.body, scope)
        errs.extend(_move_check(
            f, funcs, structs, enums, lms,
            block_scope_on(getattr(mod, "profile", "") or "")))  # M13 移动检查 + E029
        errs.extend(_borrow_domain_errs(f, funcs))  # docs/318：借用生命周期域
        if lifetime != "lifetime_no":
            _pn = [(p.name, p.type) for p in f.params]
            for _p in f.params:
                _lifetime_marker_errs(_p.type, _pn, lifetime, f.line, errs,
                                      f"形参 {_p.name}", region=_p.region)
            _lifetime_marker_errs(f.ret, _pn, lifetime, f.line, errs,
                                  f"函数 {f.name} 的返回类型", region=f.ret_region)
            errs.extend(_lifetime_fn_errs(f, funcs, structs, enums, _lt_sums, lifetime))
        # **非 `()` 的函数不许从末尾掉出去**（`#22`）。`check` 通过 = "这份程序不会 trap"
        # 是这条命令给人的唯一保证，而"掉出末尾"在发射之后是一条**非法指令**
        # （`SIGILL`）—— 只在**真走到那一支**时才发生，所以静态检查是唯一能在事前说这句
        # 话的地方。SKILL.md §6.14 原先把它写成一条**写作纪律**（"check 放行，跑到就是
        # Illegal instruction"）：一条静态检查的通过不意味着"不会 trap"，那正是这里的洞。
        if f.ret != "()" and _falls_through(f.body):
            errs.append(
                f"{f.line}: 函数 {f.name} 声明返回 {f.ret}，但**可能从末尾掉出去** —— "
                f"那条路上没有 `return`。走到那里是非法指令（SIGILL），不是返回一个默认值；"
                f"让每条路径都 `return`，或在最后补一个")

    # ---- 依赖的**正文**也要查 (`#149`, 2026-10-09 补)。
    #
    # 上面走完的是**入口单元**的正文; `deps` 的正文一个字都没验 —— 一个库可以带着
    # 正文类型错发布, 而每个使用它的程序 check 都是绿的 (`docs/198` §4)。
    #
    # 做法: 把每个依赖**当成入口**再查一遍。它的 `use` 图这次**不用重解** —— 把
    # 其余依赖整份当符号表递下去就够了(`resolve_deps` 给的就是整个闭包, 而被依赖者
    # 在前的顺序意味着一个依赖的符号在这次调用里**已经看见了**)。传整份闭包只会让
    # 可见面**更宽**, 于是漏报的可能有、误报没有 —— 宁可少报也不冤枉。
    #
    # `_dep_pass` 挡住递归: 依赖再审一遍它的依赖会转成环。
    #
    # 入口**已经有错**就不往下走了 —— 那些错多半就是下游症状的原因, 一起倒出来只会
    # 把根因埋掉 (与 `pytrans` 的 `pp_uns`、`check` 里那条 `dup_unit` 同一条纪律)。
    # 改完入口再跑一次, 依赖那层的错自然浮上来。
    if not _dep_pass and deps and not errs:
        _by_id = {_unit_id(x): x for x in deps}
        for d in deps:
            # **只给它自己的闭包**（#726）。从前这里传的是**整份** `deps` 减自己 ——
            # 于是兄弟单元被当成它的依赖：`f64bits` 没有一条 `use`，却因为闭包里
            # 还有 `mem`/`wide`/`f64`（都声明了 `choose runtime`）而被报"依赖要求
            # runtime，而根是 no_runtime"。被体检的单元**不是根**，它的"根"是它自己 ——
            # 而"依赖的声明是需求"这条只该对着**真正的依赖图**说。
            _reach: set = set()
            _todo = list(d.dep_ids)
            while _todo:
                _k = _todo.pop()
                if _k in _reach or _k == _unit_id(d):
                    continue
                _reach.add(_k)
                _u = _by_id.get(_k)
                if _u is not None:
                    _todo.extend(_u.dep_ids)
            others = [x for x in deps if _unit_id(x) in _reach]
            sub = check(d, ext_funcs=ext_funcs, deps=others, _dep_pass=True)
            if sub:
                # 消息前面点出**哪个单元**的错 —— 不然用户不知道去改哪个文件。
                where = _unit_where(d)
                errs.extend(f"{where}: {e}" for e in sub)
    # ---- LSPE（`docs/262`）：Q1 来源问与站点对账。
    # ⚠ **只在根单元、只在审计开**。默认档只把无来源站点记进台账的 `undecided`；
    # 只有 `lspe_mode == "strict"` 才把它们升级成 E034 —— 这是"温柔"那条的落点。
    if (not _dep_pass
            and mod.chooses.get("lspe", CORE_DEFAULTS["lspe"]) == "lspe_open_admin"):
        for s in getattr(mod, "lspe_sites", []):
            if s.get("kind") not in lspe.LSPE_SITE_KINDS:
                errs.append(f"{s.get('line', 0)}: LSPE 台账里有未登记的站点种类"
                            f" {s.get('kind')!r}")
        if lspe_mode == "strict":
            for line in getattr(mod, "lspe_unsourced_lines", []):
                errs.append(f"{line}: LSPE 未能为这次放行给出来源（未标注的放行）")
    # ---- `lgc`（`docs/309`）：`no_gc` 的产物**没有收集器**，开窗无从谈起。
    # 这里判在**检查器**里（与 LMS 同一条纪律）：自举侧的发射器没有报错通道，
    # 放在那边两边就不同构了。
    if not _dep_pass and mod.chooses.get("gc", CORE_DEFAULTS["gc"]) == "no_gc":
        _sites = _lgc_sites(mod)
        if _sites:
            errs.append(
                f"{_sites[0].line}: `lgc` 需要一个收集器，而这份单元选择了 `no_gc` —— "
                f"`no_gc` 的定义就是「产物里没有收集器」（docs/272）；"
                f"要控制 GC 请改用 `gc_manual` / `gc_auto` / `gc_auto_alpha`")
    if not _dep_pass:
        # `docs/345` C3：函数指针是封闭世界。每个间接调用点的目标集必须非空；
        # 取址集合按**函数类型**分桶，调用图边就是这张表。
        for _ty, _ln in _FP_CALLS:
            if not _FP_TARGETS.get(_ty):
                errs.append(
                    f"{_ln}: 函数指针类型 {_ty} 没有封闭目标集 —— 在 `choose fp` 下，"
                    f"每个间接调用点都要有至少一个被取址的同型函数")
        mod.fp_targets = {k: sorted(v) for k, v in _FP_TARGETS.items()}
    return errs


#: `dataclasses.fields()` 的**类型级**缓存。通用 AST 遍历在每个结点上都问一次"这个
#: 类型有哪些字段"，而字段表只随类型变 —— 五趟全树遍历里这一笔占大头（`docs/350` §12.5）。
#: 输出无关：与逐次 `fields()` 的结果完全相同。
_AST_FIELDS: dict[type, tuple[str, ...]] = {}


def _ast_children(x) -> tuple:
    """通用 AST 遍历的子结点（跳过 `line` / `col` / `off` / `len` 这类位置字段）。"""
    import dataclasses as _dc
    t = type(x)
    names = _AST_FIELDS.get(t)
    if names is None:
        if not _dc.is_dataclass(t):
            names = ()
        else:
            names = tuple(fd.name for fd in _dc.fields(t)
                          if fd.name not in ("line", "col", "off", "len"))
        _AST_FIELDS[t] = names
    return tuple(getattr(x, n) for n in names)


def _call_facts(mod) -> tuple[list, list, int, list]:
    """**一趟**走完整棵树，收齐 `boundary` / `surfaces` / `net_ladder` / `gc_control` /
    `gc_ladder` 要的五样东西：`(被调用的名字, 机调用站点, alloc 数, lgc 语句)`。

    这五处原先各走一遍（`docs/350` §12.5 把它们并成一遍）；口径与各自的旧遍历
    逐条相同 —— `print` 的号是 1，`syscall4/6/7` 只在首参是字面量时给号。
    """
    names: list[str] = []
    sites: list[tuple[int, int | None]] = []
    lgc: list = []
    allocs = 0

    def walk(x) -> None:
        nonlocal allocs
        if isinstance(x, (Call, MethodCall)):
            names.append(x.name)
            if x.name == "print":
                sites.append((getattr(x, "line", 0), 1))
            elif x.name in SYSCALL_BUILTINS:
                args = getattr(x, "args", [])
                first = args[0] if args else None
                sites.append((getattr(x, "line", 0),
                              first.value if isinstance(first, IntLit) else None))
        if isinstance(x, Call) and x.name == "alloc":
            allocs += 1
        if isinstance(x, Lgc):
            lgc.append(x)
        kids = _ast_children(x)
        if kids:
            for y in kids:
                walk(y)
        elif isinstance(x, (list, tuple)):
            for y in x:
                walk(y)

    walk(mod)
    return names, sites, allocs, lgc


def _lgc_sites(x) -> list:
    """这份单元里所有 `lgc` 语句（按源码序）。`no_gc` 拒绝与 Potato 计数共用。"""
    out: list = []

    def reap(v) -> None:
        if isinstance(v, Lgc):
            out.append(v)
        kids = _ast_children(v)
        if kids:
            for y in kids:
                reap(y)
        elif isinstance(v, (list, tuple)):
            for y in v:
                reap(y)

    reap(x)
    return out


def _falls_through(body: list) -> bool:
    """这个体**可能**从末尾掉出去吗？（`#22`）

    只认三种**结构上**说得清的收尾 —— 末尾是 `return`；末尾是带 `else` 的 `if` 且两支
    都不掉；末尾是 `match` 且**每条臂**都不掉（穷尽性由既有的那条判据单独管，这里不重复
    判）。**别的形状一律算会掉** —— `while` / `for` 会正常结束，末尾一个表达式语句当然
    也掉。宁可让作者补一个 `return`，也不要让"check 过了却 trap"。

    跑遍本仓 184 份 `.lomt` 的语料，这条规则**一条都不误报**（0 个非 `()` 函数掉末尾）——
    所以它只会抓**新**写出来的漏。
    """
    if not body:
        return False
    s = body[-1]
    if isinstance(s, Return):
        return False
    if isinstance(s, If):
        if not s.otherwise:
            return True
        return _falls_through(s.then) or _falls_through(s.otherwise)
    if isinstance(s, Match):
        if not s.arms:
            return True
        return any(_falls_through(b) for _p, b in s.arms)
    if isinstance(s, (DomainBlock, Block)):
        # `docs/313` / `docs/353`：块的末尾就是函数的末尾 —— 块里不掉，函数就不掉。
        return _falls_through(s.body)
    return True


def _is_copy_type(t: str, structs: dict, enums: dict) -> bool:
    """M13: 标量/枚举/切片/str 为 Copy; struct 与数组为非 Copy (移动语义)。"""
    return not (t in structs or _is_array(t))


def _move_check_scoped(f: Func, funcs: dict, structs: dict, enums: dict,
                       lms: bool) -> list[str]:
    """块作用域版次的 M13/E006/E012/E029：`moved` / `freed` 按**声明身份**记账。

    旧版次按名字记账（同名声明就是同一个变量）；alpha 里内层 `x` 与外层 `x` 是
    两个声明，内层被移走/释放不能让外层报错。id 在进入分支时**复制**，在离开块时
    自然丢弃；外层变量在分支里被移走则保留（保守，分支汇合后仍算移走）。
    """
    errs: list[str] = []
    scope: dict[str, str] = {p.name: p.type for p in f.params}
    im: dict[str, object] = {p.name: ("param", p.name) for p in f.params}
    param_keys = set(im.values())
    moved: set = set()
    freed: set = set()
    nid = [0]

    def newid():
        nid[0] += 1
        return ("loc", nid[0])

    def key(name: str, ids: dict):
        return ids.get(name, ("param", name))

    def use(e, sc: dict, ids: dict) -> None:
        if isinstance(e, Ident):
            k = key(e.name, ids)
            if k in moved:
                errs.append(f"{e.line}: 变量 {e.name} 已被移动, 不能再用")
            elif lms and k in freed:
                errs.append(f"{e.line}: 变量 {e.name} 指向的块已经被 `free`，不能再用")
        elif isinstance(e, Bin):
            use(e.left, sc, ids)
            use(e.right, sc, ids)
        elif isinstance(e, Un):
            if e.op not in ("&", "&mut"):
                use(e.expr, sc, ids)
        elif isinstance(e, Cast):
            use(e.expr, sc, ids)
        elif isinstance(e, MethodCall):
            use(e.obj, sc, ids)
            for a in e.args:
                use(a, sc, ids)
        elif isinstance(e, Call):
            gf = funcs.get(e.name)
            for i, a in enumerate(e.args):
                pt = gf.params[i].type if gf and i < len(gf.params) else None
                if pt and _is_slice(pt):
                    use(a, sc, ids)
                elif isinstance(a, Ident) and a.name in sc \
                        and not _is_copy_type(sc[a.name], structs, enums):
                    use(a, sc, ids)
                    moved.add(key(a.name, ids))
                else:
                    use(a, sc, ids)
            if lms and e.name == "free" and e.args and isinstance(e.args[0], Ident):
                freed.add(key(e.args[0].name, ids))
        elif isinstance(e, Index):
            use(e.obj, sc, ids)
            use(e.idx, sc, ids)
        elif isinstance(e, FieldAccess):
            use(e.obj, sc, ids)
        elif isinstance(e, ArrayLit):
            for it in e.items:
                use(it, sc, ids)
        elif isinstance(e, StructLit):
            for _, fe in e.inits:
                use(fe, sc, ids)
        elif isinstance(e, EnumCtor):
            use(e.arg, sc, ids)
        elif isinstance(e, Fallback):
            use(e.value, sc, ids)
            use(e.default, sc, ids)

    def walk(stmts, sc: dict, ids: dict) -> None:
        for s in stmts:
            if isinstance(s, Let):
                if s.expr is not None:
                    use(s.expr, sc, ids)
                if isinstance(s.expr, Ident) and s.expr.name in sc \
                        and not _is_copy_type(sc[s.expr.name], structs, enums):
                    moved.add(key(s.expr.name, ids))
                k = newid()
                ids[s.name] = k
                sc[s.name] = s.type
                freed.discard(k)
            elif isinstance(s, Assign):
                use(s.expr, sc, ids)
                if isinstance(s.target, Ident):
                    k = key(s.target.name, ids)
                    if k in moved:
                        errs.append(f"{s.line}: 变量 {s.target.name} 已被移动, 不能赋值")
                    freed.discard(k)
                    if isinstance(s.expr, Ident) and s.expr.name in sc \
                            and not _is_copy_type(sc[s.expr.name], structs, enums):
                        moved.add(key(s.expr.name, ids))
                else:
                    use(s.target, sc, ids)
            elif isinstance(s, If):
                use(s.cond, sc, ids)
                walk(s.then, dict(sc), dict(ids))
                walk(s.otherwise, dict(sc), dict(ids))
            elif isinstance(s, (Block, While, DomainBlock)):
                if isinstance(s, While):
                    use(s.cond, sc, ids)
                walk(s.body, dict(sc), dict(ids))
            elif isinstance(s, For):
                use(s.lo, sc, ids)
                use(s.hi, sc, ids)
                bs, bi = dict(sc), dict(ids)
                bi[s.var] = newid()
                bs[s.var] = "u32"
                walk(s.body, bs, bi)
            elif isinstance(s, Match):
                use(s.subject, sc, ids)
                for pat, b in s.arms:
                    ai = dict(ids)
                    if pat is not None and pat.bind:
                        ai[pat.bind] = newid()
                    walk(b, dict(sc), ai)
            elif isinstance(s, Return):
                use(s.expr, sc, ids)
                if isinstance(s.expr, Un) and s.expr.op in ("&", "&mut") \
                        and isinstance(s.expr.expr, Ident) \
                        and key(s.expr.expr.name, ids) not in param_keys:
                    errs.append(f"{s.line}: 返回局部变量 {s.expr.expr.name} 的借用（悬垂）")
            elif isinstance(s, ExprStmt):
                use(s.expr, sc, ids)
            elif isinstance(s, (Guard, Quality, Discharge, Revoke)):
                if s.expr is not None:
                    use(s.expr, sc, ids)
                if isinstance(s, Guard) and s.aux is not None:
                    use(s.aux, sc, ids)

    walk(f.body, scope, im)
    return errs


def _move_check(f: Func, funcs: dict, structs: dict, enums: dict,
                lms: bool = False, block_scope: bool = False) -> list[str]:
    if block_scope:
        return _move_check_scoped(f, funcs, structs, enums, lms)
    errs: list[str] = []
    scope: dict[str, str] = {p.name: p.type for p in f.params}
    params = {p.name for p in f.params}
    moved: set[str] = set()
    #: **已经 `free` 过的块**（`docs/253` §5.1 的 E029）。**与 `moved` 分开两张表**：
    #: 移走是**所有权**的事（E006），释放是**合法性**的事（E029）—— 两回事。
    #: ⚠ 这一格今天**没有任何东西管**：`docs/210` §2.8 给 `free` 加的那五条检查管的是
    #: **`free` 自己那一端**（这块是不是真块、有没有重复释放），管不了"**之后再用**"——
    #: 那正是 use-after-free 的经典形状。
    freed: set[str] = set()
    #: **字段级移动**（`#1552`）：路径键（`v.a`）-> 行。整变量的 `moved` 管不到
    #: "把一个非 Copy 字段移出来"：同一个字段能移两次，整体也照样能用。
    moved_places: dict[str, int] = {}

    def gone_at(key: str) -> str | None:
        """`key` 这个位置（或它的祖先）是不是已经被移走；返回那个被移走的键。"""
        for k in moved_places:
            if key == k or key.startswith(k + ".") or key.startswith(k + "["):
                return k
        return None

    def partial_of(name: str) -> str | None:
        """整变量 `name` 有字段被移走过没有（那几个字段之外还能用）。"""
        for k in moved_places:
            if k.startswith(name + ".") or k.startswith(name + "["):
                return k
        return None

    def use_place_base(e) -> None:
        """字段/下标访问的**基址**不是一次"取用整个值"。

        `v.a` 被移走之后 `v.b` 仍然合法，所以"部分字段已移动"这一条在基址上跳过；
        **整变量**被移走（或释放）时，`v[0]` / `v.a` 照样不合法。"""
        if isinstance(e, Ident):
            if e.name in moved:
                errs.append(f"{e.line}: 变量 {e.name} 已被移动, 不能再用")
            elif lms and e.name in freed:
                errs.append(f"{e.line}: 变量 {e.name} 指向的块已经被 `free`，不能再用")
            return
        use(e)

    def use(e) -> None:
        if isinstance(e, Ident):
            if e.name in moved:
                errs.append(f"{e.line}: 变量 {e.name} 已被移动, 不能再用")
            elif partial_of(e.name) is not None:
                errs.append(
                    f"{e.line}: 变量 {e.name} 的部分字段已被移动（{partial_of(e.name)}），"
                    f"不能把它当整体用")
            elif lms and e.name in freed:
                # 同上（`#486`）：码在头一行，正文不再重复。
                errs.append(f"{e.line}: 变量 {e.name} 指向的块已经被 `free`，不能再用")
        elif isinstance(e, Bin):
            use(e.left)
            use(e.right)
        elif isinstance(e, Un):
            if e.op not in ("&", "&mut"):
                use(e.expr)
            else:
                # 借一个已经被移走的位置同样是 E006（`#1552`）
                k = _place_key(e.expr)
                if k is not None and gone_at(k) is not None:
                    errs.append(f"{e.line}: 字段 {gone_at(k)} 已被移动，不能再借它")
        elif isinstance(e, Cast):
            use(e.expr)
        elif isinstance(e, MethodCall):
            use(e.obj)
            for a in e.args:
                use(a)
        elif isinstance(e, Call):
            gf = funcs.get(e.name)
            for i, a in enumerate(e.args):
                pt = gf.params[i].type if gf and i < len(gf.params) else None
                if pt and _is_slice(pt):
                    use(a)  # 切片参数是借用
                elif isinstance(a, Ident) and a.name in scope \
                        and not _is_copy_type(scope[a.name], structs, enums):
                    use(a)
                    moved.add(a.name)  # 非 Copy 传参 = 移动
                else:
                    use(a)
                    # 非 Copy 的**字段**当实参传走 = 把它移出来（`#1552`）
                    if isinstance(a, (FieldAccess, Index)):
                        ak = _place_key(a)
                        at = expr_type(a, scope, funcs, structs)
                        if ak is not None and at is not None \
                                and not _is_copy_type(at, structs, enums):
                            moved_places[ak] = a.line
            # **E029**：`free(p)` 之后 `p` 指向的块没了 —— 记下来，之后再用到 `p` 就报。
            # ⚠ **登记放在循环之后**：`use(a)` 在上面已经把 `free` 自己那个实参走过一遍了，
            # 而**那一次是合法的**（清掉再报就成了"`free` 自己都不能调"）。
            if lms and e.name == "free" and e.args and isinstance(e.args[0], Ident):
                freed.add(e.args[0].name)
        elif isinstance(e, Index):
            k = _place_key(e)
            if k is not None and gone_at(k) is not None:
                errs.append(f"{e.line}: 字段 {gone_at(k)} 已被移动, 不能再用")
                return
            use_place_base(e.obj)
            use(e.idx)
        elif isinstance(e, FieldAccess):
            k = _place_key(e)
            if k is not None and gone_at(k) is not None:
                errs.append(f"{e.line}: 字段 {gone_at(k)} 已被移动, 不能再用")
                return
            use_place_base(e.obj)
        elif isinstance(e, ArrayLit):
            for it in e.items:
                use(it)
        elif isinstance(e, StructLit):
            for _, fe in e.inits:
                use(fe)
        elif isinstance(e, EnumCtor):
            use(e.arg)
        elif isinstance(e, Fallback):
            use(e.value)
            use(e.default)

    def walk(stmts, sc: dict) -> None:
        for s in stmts:
            if isinstance(s, Let):
                if s.expr is not None:
                    use(s.expr)
                if isinstance(s.expr, Ident) and s.expr.name in sc \
                        and not _is_copy_type(sc[s.expr.name], structs, enums):
                    moved.add(s.expr.name)
                elif isinstance(s.expr, (FieldAccess, Index)):
                    # 把非 Copy 的**字段**移进一个新绑定（`#1552`）
                    fk = _place_key(s.expr)
                    ft = expr_type(s.expr, sc, funcs, structs)
                    if fk is not None and ft is not None \
                            and not _is_copy_type(ft, structs, enums):
                        moved_places[fk] = s.line
                sc[s.name] = s.type
                freed.discard(s.name)      # 重新绑定 = 这个名字不再指那块死掉的块
            elif isinstance(s, Assign):
                use(s.expr)
                if isinstance(s.target, Ident):
                    if s.target.name in moved:
                        errs.append(f"{s.line}: 变量 {s.target.name} 已被移动, 不能赋值")
                    freed.discard(s.target.name)   # 重新赋值同理
                    if isinstance(s.expr, Ident) and s.expr.name in sc \
                            and not _is_copy_type(sc[s.expr.name], structs, enums):
                        moved.add(s.expr.name)
                else:
                    use(s.target)
            elif isinstance(s, If):
                use(s.cond)
                walk(s.then, dict(sc))
                walk(s.otherwise, dict(sc))
            elif isinstance(s, Block):
                walk(s.body, dict(sc))
            elif isinstance(s, While):
                use(s.cond)
                walk(s.body, dict(sc))
            elif isinstance(s, DomainBlock):
                walk(s.body, dict(sc))
            elif isinstance(s, Block):
                walk(s.body, dict(sc))
            elif isinstance(s, For):
                use(s.lo)
                use(s.hi)
                bs = dict(sc)
                bs[s.var] = "u32"
                walk(s.body, bs)
            elif isinstance(s, Match):
                use(s.subject)
                for _, b in s.arms:
                    walk(b, dict(sc))
            elif isinstance(s, Return):
                use(s.expr)
                # M17: 不得返回局部变量的借用 (悬垂)
                if isinstance(s.expr, Un) and s.expr.op in ("&", "&mut") \
                        and isinstance(s.expr.expr, Ident) and s.expr.expr.name not in params:
                    errs.append(f"{s.line}: 返回局部变量 {s.expr.expr.name} 的借用（悬垂）")
            elif isinstance(s, ExprStmt):
                use(s.expr)
            elif isinstance(s, (Guard, Quality, Discharge, Revoke)):
                if s.expr is not None:
                    use(s.expr)
                if isinstance(s, Guard) and s.aux is not None:
                    use(s.aux)

    walk(f.body, scope)
    return errs


# ---------------------------------------------------------------- 借用生命周期域（docs/318）
#
# 期 1：`domain x : borrow(v) { … }` / `borrow_mut(v)` 两种**区域形状**，三条规则：
#   R1 寿命 —— 源必须是本函数可见的名字（形参或 `let`）；
#   R2 权威 —— 共享域里不许写 v；独占域里不许再借 v（别名）；
#   R3 逃逸 —— 域里借出去的值不能 `return` 出去；v 在仍被借用时不能 `free`。
#
# 三条都只是**检查器**的事：块本身进 IR 与普通 `{ }` 同形（`kind=regular`），
# 所以接受这份程序的两个实现产物逐字节不变。

_STORE_BUILTINS = ("store8", "store16", "store32", "store64", "store128")
#: 区域形状的五个带括号拼法（`docs/318`）。`epoch` 那个不带括号，单独认。
_REGION_SHAPES = ("borrow", "borrow_mut", "window", "split", "cursor",
                  "loan", "session", "seal")


def _nodes(x):
    """深度遍历一个 AST 片段，逐个产出节点（期 3 的小工具）。"""
    import dataclasses as _dc
    if _dc.is_dataclass(x) and not isinstance(x, type):
        yield x
        for fd in _dc.fields(x):
            if fd.name in ("line", "col", "off", "len"):
                continue
            yield from _nodes(getattr(x, fd.name))
    elif isinstance(x, (list, tuple)):
        for y in x:
            yield from _nodes(y)


def _has_borrow(e) -> bool:
    """这个表达式里有没有借用（`&` / `&mut`）。"""
    return any(isinstance(n, Un) and n.op in ("&", "&mut") for n in _nodes(e))


def _child_lists(s) -> list[list]:
    """一条语句里的**子语句表**（期 3 的"块之后"只走同一层 + 这些子层）。"""
    if isinstance(s, If):
        return [s.then, s.otherwise]
    if isinstance(s, (While, For, Block)):
        return [s.body]
    if isinstance(s, Match):
        return [b for _p, b in s.arms]
    if isinstance(s, DomainBlock):
        return [s.body]
    return []


def _after_in(body: list, block: DomainBlock, name: str,
              external: bool = False, funcs: dict | None = None) -> list:
    """`block` **之后**在同一层（以及同层语句的子层）里用到 `name` 的节点。

    `external=True` 时只收"交给外部"的用法：`syscall*` 内建，或 `extern fn` 的实参里。
    """
    out: list = []

    def hit(s) -> list:
        ns = [n for n in _nodes(s) if isinstance(n, Ident) and n.name == name]
        if not external:
            return ns
        res = []
        # 只看调用实参：`syscall*(… name …)` 或 `extern fn(… name …)`
        for n in _nodes(s):
            if isinstance(n, Call) and n.args:
                is_ext = n.name.startswith("syscall") or bool(
                    funcs and funcs.get(n.name) is not None and funcs[n.name].extern)
                if is_ext:
                    for a in n.args:
                        if any(isinstance(x, Ident) and x.name == name for x in _nodes(a)):
                            res.append(n)
        return res

    found = False

    def walk(ss: list) -> None:
        nonlocal found
        for s in ss:
            if s is block:
                found = True
                continue
            if found:
                out.extend(hit(s))
            else:
                for cl in _child_lists(s):
                    walk(cl)

    walk(body)
    return out


def _borrow_domain_errs(f: Func, funcs: dict | None = None) -> list[str]:
    """`docs/318` 的三条规则 + 期 2/3 的形状规则。每条都点名**域 / 名字 / 行号**。"""
    funcs = funcs or {}
    import dataclasses as _dc

    def reap(v, fn) -> None:
        if _dc.is_dataclass(v) and not isinstance(v, type):
            fn(v)
            for fd in _dc.fields(v):
                if fd.name in ("line", "col", "off", "len"):
                    continue
                reap(getattr(v, fd.name), fn)
        elif isinstance(v, (list, tuple)):
            for y in v:
                reap(y, fn)

    def reap_shallow(v, fn) -> None:
        """同 `reap`，但**不进嵌套的 `DomainBlock`** —— 嵌套域有自己的形状，
        外层窗口的下标规则不能管到它身上。"""
        if isinstance(v, DomainBlock):
            return
        if _dc.is_dataclass(v) and not isinstance(v, type):
            fn(v)
            for fd in _dc.fields(v):
                if fd.name in ("line", "col", "off", "len"):
                    continue
                reap_shallow(getattr(v, fd.name), fn)
        elif isinstance(v, (list, tuple)):
            for y in v:
                reap_shallow(y, fn)

    visible = {p.name for p in f.params}

    def note(v) -> None:
        if isinstance(v, Let):
            visible.add(v.name)

    reap(f.body, note)

    blocks: list[DomainBlock] = []

    def pick(v) -> None:
        # `epoch` 没有源（形状是"本块"），也要进表 —— 它的规则在下面单独判。
        if isinstance(v, DomainBlock) and (v.borrow_src or v.dom_mode == "epoch"):
            blocks.append(v)

    reap(f.body, pick)
    errs: list[str] = []
    for b in blocks:
        src = b.borrow_src
        if src and src not in visible:
            errs.append(f"{b.line}: 域 {b.name} 要借用的 {src} 不在作用域里 —— "
                        "区域形状只能绑到一个可见的名字")
            continue

        def scan(v, _b=b, _src=src) -> None:
            ln = getattr(v, "line", _b.line)
            # R2（写 / 再借）只对期 1 的两种形状有意义：window / split / cursor 的
            # 权威来自来源自己的可变性，写是被允许的（窗口/半区只约束**下标**）。
            if not _b.dom_mode and isinstance(v, Assign):
                r = _place_root(v.target)
                if r is not None and r.name == _src and not _b.borrow_mut:
                    errs.append(f"{ln}: borrow 域 {_b.name} 里只能读 {_src}，不能写")
            elif not _b.dom_mode and isinstance(v, Call) and v.name in _STORE_BUILTINS \
                    and v.args:
                r = _place_root(v.args[0])
                if r is not None and r.name == _src and not _b.borrow_mut:
                    errs.append(f"{ln}: borrow 域 {_b.name} 里只能读 {_src}，不能写")
            elif isinstance(v, Call) and v.name == "free" and v.args:
                a0 = v.args[0]
                if isinstance(a0, Ident) and a0.name == _src:
                    errs.append(f"{ln}: {_src} 还在域 {_b.name} 里被借用，不能 free")
            elif not _b.dom_mode and isinstance(v, Un) and v.op in ("&", "&mut"):
                r = _place_root(v.expr)
                if r is not None and r.name == _src:
                    if _b.borrow_mut:
                        errs.append(f"{ln}: 独占域 {_b.name} 里不能再借 {_src}（别名）")
                    elif v.op == "&mut":
                        errs.append(f"{ln}: 共享域 {_b.name} 里不能再借 &mut {_src}")
            elif isinstance(v, Return) and v.expr is not None:
                hit = []

                def find(x) -> None:
                    # 只有**借出去**的形状才算逃逸：`return xs[0]` 读的是值，不是借用。
                    if isinstance(x, Un) and x.op in ("&", "&mut"):
                        r = _place_root(x.expr)
                        if r is not None and r.name == _src:
                            hit.append(x)

                reap(v.expr, find)
                if hit:
                    errs.append(f"{ln}: 域 {_b.name} 里的借用不能带出（来源 {_src}）")

        reap(b.body, scan)

        # ---- 期 2（`docs/318` §2.3–§2.5）：window / split / cursor
        if b.dom_mode in ("window", "split"):
            wlo, whi = b.win_lo, b.win_lo + b.win_n

            def win_scan(v, _b=b, _src=src, _lo=wlo, _hi=whi) -> None:
                # 只判**字面量**下标：动态下标要运行期检查，那是期 3。
                if (isinstance(v, Index) and isinstance(v.obj, Ident)
                        and v.obj.name == _src and isinstance(v.idx, IntLit)):
                    k = v.idx.value
                    if not (_lo <= k < _hi):
                        errs.append(f"{v.line}: 域 {_b.name} 的窗口是 [{_lo}, {_hi})，"
                                    f"下标 {k} 越窗")

            reap_shallow(b.body, win_scan)
        elif b.dom_mode == "cursor":

            def cur_scan(v, _b=b, _src=src) -> None:
                if isinstance(v, Let) and isinstance(v.expr, Un) \
                        and v.expr.op in ("&", "&mut"):
                    r = _place_root(v.expr.expr)
                    if r is not None and r.name == _src:
                        errs.append(
                            f"{v.line}: 游标域 {_b.name} 里不能把 {_src} 的元素借用存进局部"
                            " —— 直接写 `xs[下标]`，借用只活一轮")

            reap_shallow(b.body, cur_scan)

        # ---- 期 3（`docs/318` §2.7–§2.10）：loan / epoch / session / seal
        if b.dom_mode == "loan":

            def loan_scan(v, _b=b, _src=src) -> None:
                if isinstance(v, Ident) and v.name == _src:
                    errs.append(f"{getattr(v, 'line', _b.line)}: {_src} 已经借给域 "
                                f"{_b.name}，块内不能再用")

            reap(b.body, loan_scan)
        elif b.dom_mode == "epoch":

            def ep_scan(v, _b=b) -> None:
                if isinstance(v, Return) and v.expr is not None and _has_borrow(v.expr):
                    errs.append(f"{v.line}: epoch 域 {_b.name} 里的借用不能带出")

            reap(b.body, ep_scan)
        elif b.dom_mode == "session":
            uses = [v for v in _nodes(b.body)
                    if isinstance(v, Ident) and v.name == src]
            if len(uses) > 1:
                errs.append(f"{uses[1].line}: session 域 {b.name} 里 {src} 已经移交过 —— "
                            "一次会话只交一次手")
            for t in _after_in(f.body, b, src):
                errs.append(f"{t.line}: {src} 的所有权已经随 session 域 {b.name} 走了，"
                            "不能再用")
        elif b.dom_mode == "seal":
            for t in _after_in(f.body, b, src, external=True, funcs=funcs):
                errs.append(f"{t.line}: 封印域 {b.name} 之外不能把 {src} 交给外部 —— "
                            f"先开一个 `seal({src})` 域")

    # `split` 的互斥（`docs/315` 的 `mutex` 边）：同一来源上两段**重叠**的 split 域
    # 不能同时开着 —— 那正是"两半"这个说法要排除的形状。
    splits = [(b.borrow_src, b.win_lo, b.win_lo + b.win_n, b)
              for b in blocks if b.dom_mode == "split"]
    for i in range(len(splits)):
        for j in range(i + 1, len(splits)):
            s1, lo1, hi1, b1 = splits[i]
            s2, lo2, hi2, b2 = splits[j]
            if s1 == s2 and max(lo1, lo2) < min(hi1, hi2):
                errs.append(f"{b2.line}: split 域 {b1.name} 与 {b2.name} 在 {s1} 上重叠"
                            f"（[{lo1}, {hi1}) 与 [{lo2}, {hi2})）—— 两半必须互斥")
    return errs


# ---------------------------------------------------------------- 无分配审计 (M14)

ALLOC_BUILTINS: tuple = ()  # 语言当前无堆分配; 未来引入时在此登记


def alloc_audit(mod: Module, deps: list[Module] | None = None) -> list[str]:
    """M14: 列出分配点。当前语言按构造即 no-alloc, 恒为空。"""
    hits: list[str] = []
    for m in list(deps or []) + [mod]:
        for f in m.funcs:
            def scan(e) -> None:
                if isinstance(e, Call) and e.name in ALLOC_BUILTINS:
                    hits.append(f"{f.name}:{e.line} {e.name}")
                for child in (
                    getattr(e, "left", None), getattr(e, "right", None), getattr(e, "expr", None),
                    getattr(e, "obj", None), getattr(e, "idx", None), getattr(e, "arg", None),
                ):
                    if child is not None:
                        scan(child)
                for a in getattr(e, "args", []) or []:
                    scan(a)
                for it in getattr(e, "items", []) or []:
                    scan(it)
                for _, fe in getattr(e, "inits", []) or []:
                    scan(fe)

            def scan_stmts(stmts) -> None:
                for s in stmts:
                    for e in (getattr(s, "expr", None), getattr(s, "cond", None),
                              getattr(s, "subject", None), getattr(s, "lo", None),
                              getattr(s, "hi", None), getattr(s, "target", None)):
                        if e is not None:
                            scan(e)
                    for key in ("then", "otherwise", "body"):
                        sub = getattr(s, key, None)
                        if sub:
                            scan_stmts(sub)
                    for _, b in getattr(s, "arms", []) or []:
                        scan_stmts(b)

            scan_stmts(f.body)
    return hits


# ---------------------------------------------------------------- Rust 转译

BANNER = "// 由 tools/lomentc.py 从 .lomt 转译 —— 请勿手改。"


#: `docs/313`：块级域在 Rust 后端里的栈数组名（审计槽号 -> 名字）。
_RS_DOM: dict[int, str] = {}
_RS_TMP = [0]


def _rs_state(kind_id: int, is_block: bool, cap_id: int) -> str:
    """Rust 侧的状态切片（与 IR 的 `ptr %st` 同一个东西）。"""
    k = kind_id & 127
    if k not in _STATEFUL_KINDS:
        return "&mut []"
    if is_block:
        return f"&mut {_RS_DOM.get(cap_id, '__dom_missing')}"
    # ⚠ 必须借**那一行本身**：`unsafe { __LOMENT_USED[cap] }` 会把整行**拷贝**成一个
    # 临时值，写进临时值等于没写（consumed 第二轮照样通过 —— 实测就是这么抓到的）。
    if k == 7:
        return f"unsafe {{ &mut __LOMENT_USED[{cap_id}] }}"
    if k == 12:
        return f"unsafe {{ &mut __LOMENT_WIT[{cap_id}] }}"
    if k == 14:
        return f"unsafe {{ &mut __LOMENT_OBL[{cap_id}] }}"
    if k == 15:
        return f"unsafe {{ &mut __LOMENT_GEN[{cap_id}] }}"
    return f"unsafe {{ &mut __LOMENT_QUAL[{cap_id}..] }}"


def _rs_guard_calls(doms, g: str) -> str:
    calls = ""
    n = len(doms)
    for i, (aid, lo, hi, kid, param, flags, blk) in enumerate(doms):
        leaf = i == n - 1
        k = kid if leaf else (kid | 128)
        st = _rs_state(kid, blk, aid) if leaf else "&mut []"
        calls += (f"__loment_guard2({st}, {aid}, {g}, 0, {lo}, {hi}, {k}, {param}, {flags}); ")
    return calls


def _rs_auto_guards(e, obj: str, idx: str) -> str:
    """带域链的下标访问：先判决，再取下标。"""
    if not getattr(e, "doms", None):
        return f"{obj}[({idx}) as usize]"
    _RS_TMP[0] += 1
    g = f"__g{_RS_TMP[0]}"
    calls = _rs_guard_calls(e.doms, g)
    return f"{{ let {g}: u64 = ({idx}) as u64; {calls}{obj}[{g} as usize] }}"


def _expr_rs(e) -> str:
    if isinstance(e, (Perform, Handle, Resume)):
        raise LomError(getattr(e, "line", 1), 1,
                       "这个后端还没有实现效应处理器的运行期（docs/341 的 A3）")
    if isinstance(e, GenOf):  # docs/320 S1
        st = _rs_state(CAP_KIND_ID["revision"], e.is_block, e.cap_id)
        return (f"__loment_gen_read({st}, ({_expr_rs(e.expr)}) as u64, "
                f"{e.lo}u64, {e.hi}u64, {e.flags}u64)")
    if isinstance(e, IntLit):
        return str(e.value)
    if isinstance(e, BoolLit):
        return "true" if e.value else "false"
    if isinstance(e, Ident):
        return _rs_name(e.name)
    if isinstance(e, StrLit):
        return json.dumps(e.value, ensure_ascii=False)  # Rust 字面量与 JSON 转义兼容
    if isinstance(e, Call) and (_builtin_sig(e) is not None or e.name == "slice_len"):
        a = [_expr_rs(x) for x in e.args]
        if e.name == "slice_len":
            return f"({a[0]}.len() as u32)"
        if e.name == "panic":  # M19: no_std 友好 (宿主路径用 panic!)
            return f'panic!("loment panic {{}}", {a[0]})'
        if e.name == "alloc":  # M15
            return f"__loment_alloc({a[0]})"
        if e.name == "free":
            # Rust 后端**兑现不了** `free`：那边的运行期（`_RUST_RUNTIME`）只有一个 bump
            # 分配器，**没有空闲链表** —— 原生/IR 后端有 `@__loment_free`（bump + 地址序
            # 空闲链表 + 拆分 + 前沿回退），这里没有对应物。原先这句降级成
            # `{ let _ = p; 0u32 }`，于是**同一份源**在原生后端真回收、在 Rust 后端
            # **静默泄漏**（issue #165）。承诺落空比拒绝更坏，所以在这里点名拒。
            raise LomError(getattr(e, "line", 1), 1,
                           "rust 后端不支持 `free`：那边的运行期只有一个 bump 分配器，"
                           "`free` 在那里什么都不会释放。要真回收就用原生/IR 后端")
        if e.name == "load8":
            return f"(__loment_load8({a[0]}, {a[1]}) as u32)"
        if e.name == "store8":
            return "{ __loment_store8(" + ", ".join(a) + "); 0u32 }"
        if e.name == "atomic_add":  # M21
            return ("unsafe { (*((" + a[0] + ") as *const core::sync::atomic::AtomicU32))"
                    ".fetch_add(" + a[1] + ", core::sync::atomic::Ordering::SeqCst) }")
        if e.name == "get_bits":  # M22
            return f"((({a[0]}) >> ({a[1]})) & (((1u16 << ({a[2]})) - 1) as u8))"
        if e.name == "set_bits":
            return ("{ let __m: u8 = ((1u16 << (" + a[2] + ")) - 1) as u8; "
                    "(((" + a[0] + ") & !(__m << (" + a[1] + ")))"
                    " | ((((" + a[3] + ") & __m) << (" + a[1] + ")))) }")
        if e.name == "inb":  # M20: 端口 I/O (x86, 仅 Rust 路径)
            return ('{ let mut __v: u8 = 0; unsafe { core::arch::asm!("in al, dx", '
                    'in("dx") (' + a[0] + ') as u16, out("al") __v); } __v as u32 }')
        if e.name == "outb":
            return ('{ unsafe { core::arch::asm!("out dx, al", '
                    'in("dx") (' + a[0] + ') as u16, in("al") (' + a[1] + ') as u8); } 0u32 }')
        if e.name == "str_ptr":  # M67
            return f"(({a[0]}).as_ptr() as *mut u8)"
        if e.name == "ptr_add":  # M73
            return f"(({a[0]}) as *mut u8).add(({a[1]}) as usize)"
        if e.name == "ptr_sub":
            return f"(({a[0]}) as *mut u8).sub(({a[1]}) as usize)"
        if e.name == "tur_edition":  # 本程序读的是哪一版 Tur（`docs/296` §1.1）
            return "__LOMENT_TUR"
        if e.name == "print":  # 写 stdout (no_std 友好: 直接 syscall)
            return ("{ let __s: &str = " + a[0] + "; let mut __r: i64; "
                    "unsafe { core::arch::asm!(\"syscall\", "
                    "inlateout(\"rax\") 1i64 => __r, in(\"rdi\") 1i64, "
                    "in(\"rsi\") __s.as_ptr() as i64, in(\"rdx\") __s.len() as i64, "
                    "lateout(\"rcx\") _, lateout(\"r11\") _); } (__r as u32) }")
        if e.name == "syscall4":  # M67: Linux 系统调用 (rax/rdi/rsi/rdx)
            return ("{ let mut __r: i64; unsafe { core::arch::asm!(\"syscall\", "
                    "inlateout(\"rax\") (" + a[0] + ") as i64 => __r, "
                    "in(\"rdi\") (" + a[1] + ") as i64, "
                    "in(\"rsi\") (" + a[2] + ") as i64, "
                    "in(\"rdx\") (" + a[3] + ") as i64, "
                    "lateout(\"rcx\") _, lateout(\"r11\") _); } __r }")
        if e.name == "syscall4p":  # docs/375：第三槽是 ptr（Rust 这一档只做语义等价）
            return ("{ let mut __r: i64; unsafe { core::arch::asm!(\"syscall\", "
                    "inlateout(\"rax\") (" + a[0] + ") as i64 => __r, "
                    "in(\"rdi\") (" + a[1] + ") as i64, "
                    "in(\"rsi\") (" + a[2] + ") as i64, "
                    "in(\"rdx\") (" + a[3] + ") as i64, "
                    "lateout(\"rcx\") _, lateout(\"r11\") _); } __r }")
        if e.name == "syscall6p":
            return ("{ let mut __r: i64; unsafe { core::arch::asm!(\"syscall\", "
                    "inlateout(\"rax\") (" + a[0] + ") as i64 => __r, "
                    "in(\"rdi\") (" + a[1] + ") as i64, "
                    "in(\"rsi\") (" + a[2] + ") as i64, "
                    "in(\"rdx\") (" + a[3] + ") as i64, "
                    "in(\"r10\") (" + a[4] + ") as i64, "
                    "in(\"r8\") (" + a[5] + ") as i64, "
                    "lateout(\"rcx\") _, lateout(\"r11\") _); } __r }")
        if e.name == "syscall6":  # M72: nr + a0..a4
            return ("{ let mut __r: i64; unsafe { core::arch::asm!(\"syscall\", "
                    "inlateout(\"rax\") (" + a[0] + ") as i64 => __r, "
                    "in(\"rdi\") (" + a[1] + ") as i64, "
                    "in(\"rsi\") (" + a[2] + ") as i64, "
                    "in(\"rdx\") (" + a[3] + ") as i64, "
                    "in(\"r10\") (" + a[4] + ") as i64, "
                    "in(\"r8\") (" + a[5] + ") as i64, "
                    "lateout(\"rcx\") _, lateout(\"r11\") _); } __r }")
        if e.name == "syscall7":  # M72+: 六个实参寄存器用满
            return ("{ let mut __r: i64; unsafe { core::arch::asm!(\"syscall\", "
                    "inlateout(\"rax\") (" + a[0] + ") as i64 => __r, "
                    "in(\"rdi\") (" + a[1] + ") as i64, "
                    "in(\"rsi\") (" + a[2] + ") as i64, "
                    "in(\"rdx\") (" + a[3] + ") as i64, "
                    "in(\"r10\") (" + a[4] + ") as i64, "
                    "in(\"r8\") (" + a[5] + ") as i64, "
                    "in(\"r9\") (" + a[6] + ") as i64, "
                    "lateout(\"rcx\") _, lateout(\"r11\") _); } __r }")
        if e.name == "str_len":
            return f"({a[0]}.len() as u32)"
        if e.name == "str_eq":
            return f"({a[0]} == {a[1]})"
        if e.name == "str_num":  # docs/337: 无符号十进制 -> str
            return f"(Box::leak(format!(\"{{}}\", {a[0]}).into_boxed_str()) as &'static str)"
        if e.name == "str_show":  # docs/341: 插值的取值
            return f"(Box::leak(format!(\"{{}}\", {a[0]}).into_boxed_str()) as &'static str)"
        if e.name == "str_repr":  # docs/341: 调试表示
            return f"(Box::leak(format!(\"{{:?}}\", {a[0]}).into_boxed_str()) as &'static str)"
        if e.name == "str_pad":  # docs/341 §7: 宽度 / 补零
            # 前端只发**字面量**的 fill / align（`str_pad(v, 5, 32, 1)`），所以这里能直接
            # 拼出 Rust 的格式说明。别的形状在 Rust 后端里报一句，不静默丢掉对齐。
            if not (isinstance(e.args[2], IntLit) and isinstance(e.args[3], IntLit)):
                raise LomError(e.line, 1,
                               "rust 后端: str_pad 的 fill / align 必须是整数字面量")
            fill = chr(e.args[2].value & 0xFF)
            al = {0: "<", 1: ">", 2: "^"}.get(e.args[3].value, ">")
            spec = fill + al
            return (f"(Box::leak(format!(\"{{{spec}width$}}\", {a[0]}, "
                    f"width = ({a[1]}) as usize).into_boxed_str()) as &'static str)")
        if e.name == "str_concat":  # M2: v0 的 str 是 &'static str -> 只能漏内存
            return (f"(Box::leak(format!(\"{{}}{{}}\", {a[0]}, {a[1]}).into_boxed_str()) "
                    f"as &'static str)")
        if e.name == "print_num":  # `docs/296` §2.7
            return f"__loment_print_num({a[0]})"
        return f"({a[0]}.as_bytes()[({a[1]}) as usize] as u32)"
    if isinstance(e, Fallback):
        # Rust 侧只是一条 `match`：成功变体取载荷，其余取兜底值（`docs/296` §2.4）。
        pat = "Some" if e.kind == "orelse" else "Ok"
        if e.kind == "catch_return":
            # `docs/343`：错误支把错误原样返回。
            return (f"match {_expr_rs(e.value)} {{ {pat}(__v) => __v, "
                    f"Err(__e) => return Err(__e) }}")
        if e.kind == "catch_block":
            return (f"match {_expr_rs(e.value)} {{ {pat}(__v) => __v, "
                    f"Err({e.bind}) => {{ {_expr_rs(e.default)} }} }}")
        return (f"match {_expr_rs(e.value)} {{ {pat}(__v) => __v, "
                f"_ => {_expr_rs(e.default)} }}")
    if isinstance(e, Cast):
        return f"(({_expr_rs(e.expr)}) as {_rust_t(e.type)})"
    if isinstance(e, MethodCall):
        args = [_expr_rs(e.obj)] + [_expr_rs(a) for a in e.args]
        return f"{e.mangled}({', '.join(args)})"
    if isinstance(e, Call):
        return f"{e.name}({', '.join(_expr_rs(a) for a in e.args)})"
    if isinstance(e, Un):
        if e.op == "&mut":
            return f"(&mut {_expr_rs(e.expr)})"
        return f"({e.op}{_expr_rs(e.expr)})"
    if isinstance(e, Bin):
        op = e.op
        if op in ("&&", "||"):
            op = op[0] * 2  # && / ||
        return f"({_expr_rs(e.left)} {op} {_expr_rs(e.right)})"
    if isinstance(e, EnumPath):
        return f"{e.enum}::{e.variant}"
    if isinstance(e, EnumCtor):
        return f"{e.enum}::{e.variant}({_expr_rs(e.arg)})"
    if isinstance(e, StructLit):
        inner = ", ".join(f"{k}: {_expr_rs(v)}" for k, v in e.inits)
        return f"{e.name} {{ {inner} }}"
    if isinstance(e, FieldAccess):
        return f"{_expr_rs(e.obj)}.{e.name}"
    if isinstance(e, ArrayLit):
        return "[" + ", ".join(_expr_rs(x) for x in e.items) + "]"
    if isinstance(e, Index):
        # Rust 要求下标为 usize; Loment 允许任意整型, 转译时显式降级。
        return _rs_auto_guards(e, _expr_rs(e.obj), _expr_rs(e.idx))
    if isinstance(e, Lambda):
        # `docs/348`：闭包还没有 Rust 写法（捕获要运行期表示，而这一条链是"照抄语义"）。
        # **点名拒**，别掉进最后那句 `AssertionError` —— 那是崩溃，不是诊断。
        raise LomError(e.line, 1,
                       "rust 后端不支持闭包（`(x) => …`）：那边没有捕获的运行期表示。"
                       "把它写成具名函数，或走原生后端（`loment build`，`docs/348`）")
    raise AssertionError(f"未知表达式 {e!r}")


def _rs_name(name: str) -> str:
    """合成名（`docs/296` §2.2 的 `__tur2_i$N`）要有合法的 Rust 拼法。

    `.` 是 LLVM 与两只链接器都收的字符、源码里却写不出来 —— IR 用它保证不与用户变量
    撞面；Rust 后端只把点换成 `_`（那条路不参与逐字节判据）。
    """
    return name.replace(".", "_")


def _stmts_rs(stmts: list, indent: int) -> list[str]:
    pad = "    " * indent
    out: list[str] = []
    for s in stmts:
        if isinstance(s, Let):
            if s.expr is None:  # M9: 未初始化声明
                out.append(f"{pad}let mut {_rs_name(s.name)}: {_rust_t(s.type)};")
            else:
                out.append(f"{pad}let mut {_rs_name(s.name)}: {_rust_t(s.type)} = {_expr_rs(s.expr)};")
        elif isinstance(s, Assign):
            if isinstance(s.target, Index) and getattr(s.target, "doms", None):
                _RS_TMP[0] += 1
                g = f"__g{_RS_TMP[0]}"
                calls = _rs_guard_calls(s.target.doms, g)
                out.append(
                    f"{pad}{{ let {g}: u64 = ({_expr_rs(s.target.idx)}) as u64; {calls}"
                    f"{_expr_rs(s.target.obj)}[{g} as usize] = {_expr_rs(s.expr)}; }}")
            else:
                out.append(f"{pad}{_expr_rs(s.target)} = {_expr_rs(s.expr)};")
        elif isinstance(s, If):
            out.append(f"{pad}if {_expr_rs(s.cond)} {{")
            out += _stmts_rs(s.then, indent + 1)
            if s.otherwise:
                out.append(f"{pad}}} else {{")
                out += _stmts_rs(s.otherwise, indent + 1)
            out.append(f"{pad}}}")
        elif isinstance(s, Block):
            out.append(f"{pad}{{")
            out += _stmts_rs(s.body, indent + 1)
            out.append(f"{pad}}}")
        elif isinstance(s, While):
            out.append(f"{pad}while {_expr_rs(s.cond)} {{")
            out += _stmts_rs(s.body, indent + 1)
            out.append(f"{pad}}}")
        elif isinstance(s, For):
            out.append(f"{pad}for {_rs_name(s.var)} in {_expr_rs(s.lo)}..{_expr_rs(s.hi)} {{")
            out += _stmts_rs(s.body, indent + 1)
            out.append(f"{pad}}}")
        elif isinstance(s, Match):
            out.append(f"{pad}match {_expr_rs(s.subject)} {{")
            for pat, body in s.arms:
                head = "_" if pat is None else (
                    f"{pat.enum}::{pat.variant}({pat.bind})" if pat.bind
                    else f"{pat.enum}::{pat.variant}"
                )
                out.append(f"{pad}    {head} => {{")
                out += _stmts_rs(body, indent + 2)
                out.append(f"{pad}    }}")
            out.append(f"{pad}}}")
        elif isinstance(s, Return):
            out.append(f"{pad}return {_expr_rs(s.expr)};" if s.expr is not None
                       else f"{pad}return;")
        elif isinstance(s, Lgc):
            # `lgc` 控制的是**本运行时**的收集器；Rust 侧没有那个收集器，也没有对应的
            # 承诺。点名拒（与 `free` / `defer` 同一条纪律：承诺落空比拒绝更坏）。
            raise LomError(s.line, 1,
                           "rust 后端不支持 `lgc`：那边的 GC 不是这套收集器。"
                           "要控制 GC 就用原生/IR 后端")
        elif isinstance(s, Defer):
            # Rust 侧没有块退出钩子 —— 这条转译兑现不了，点名拒（与 `free` 同一条纪律：
            # 承诺落空比拒绝更坏）。
            raise LomError(s.line, 1,
                           "rust 后端不支持 defer：那边没有块退出钩子。"
                           "要 defer 就用原生/IR 后端")
        elif isinstance(s, (Break, Continue)):
            out.append(f"{pad}{'break' if isinstance(s, Break) else 'continue'};")
        elif isinstance(s, ExprStmt):
            out.append(f"{pad}{_expr_rs(s.expr)};")
        elif isinstance(s, DomainBlock):  # docs/313 §2：块 = 域实例，状态在栈上
            k = CAP_KIND_ID[s.kind]
            out.append(f"{pad}{{")
            if k in _STATEFUL_KINDS:
                nm = f"__dom{s.audit_id}"
                out.append(f"{pad}    let mut {nm}: [u64; 64] = [0; 64];")
                if k == 10:
                    out.append(f"{pad}    {nm}[0] = 255;")
                _RS_DOM[s.audit_id] = nm
            out += _stmts_rs(s.body, indent + 1)
            out.append(f"{pad}}}")
        elif isinstance(s, Guard):  # P4: 能力域守卫
            # 审计仍在**放行那一支**（`#162`）：`__loment_guard2` 判过之后才加一，
            # 越界路径只 trap。所有域共用这一个判决点（`docs/306`–`docs/315`）。
            aux = f"({_expr_rs(s.aux)}) as u64" if s.aux is not None else "0u64"
            calls = ""
            chain = ([(cid, lo, hi, k, param, flags, leaf, True)
                      for cid, lo, hi, k, param, flags, leaf in s.chain]
                     or [(s.cap_id, s.lo, s.hi, s.kind_id, s.param, s.flags, 1,
                          s.is_block)])
            for cid, lo, hi, k, param, flags, leaf, blk in chain:
                kk = k if leaf else (k | 128)
                st = _rs_state(k, blk, cid) if leaf else "&mut []"
                calls += (f"__loment_guard2({st}, {cid}, __i, {aux}, {lo}, {hi}, "
                          f"{kk}, {param}, {flags}); ")
            for cid, lo, hi, k, param, flags, is_block in s.partners:
                st = _rs_state(k, is_block, cid)
                calls += (f"__loment_guard2({st}, {cid}, __i, {aux}, {lo}, {hi}, "
                          f"{k | 128}, {param}, {flags}); ")
            out.append(f"{pad}{{ let __i: u64 = ({_expr_rs(s.expr)}) as u64; "
                       f"{calls}}}")
        elif isinstance(s, (Couple, Mutex, Solid, Sibling)):
            pass
        elif isinstance(s, Revoke):
            # Rust 后端是自检 / `loment.py test` 的路径，不是交付产物（与"不做回边
            # tick"同一条）：撤销在这里是空操作，交付路径（IR → ELF/PE）两个实现都做。
            pass
        elif isinstance(s, Quality):
            st = _rs_state(10, s.is_block, s.cap_id)
            out.append(f"{pad}__loment_qual_store({st}, "
                       f"({_expr_rs(s.expr)}) as u64);")
            for cid, lo, hi, k, param, flags, is_block in s.partners:
                st = _rs_state(10, is_block, cid)
                out.append(f"{pad}__loment_qual_store({st}, "
                           f"({_expr_rs(s.expr)}) as u64);")
        elif isinstance(s, Discharge):
            st = _rs_state(14, s.is_block, s.cap_id)
            out.append(f"{pad}__loment_discharge({st}, {s.cap_id}, "
                       f"({_expr_rs(s.expr)}) as u64);")
        elif isinstance(s, Retire):  # docs/320 S1
            st = _rs_state(CAP_KIND_ID["revision"], s.is_block, s.cap_id)
            out.append(f"{pad}__loment_gen_bump({st}, ({_expr_rs(s.expr)}) as u64, "
                       f"{s.lo}u64, {s.hi}u64, {s.flags}u64);")
        elif isinstance(s, Tick):
            out.append(f"{pad}__loment_tick();")
        else:
            raise AssertionError(f"未知语句 {s!r}")
    return out


def _rust_peq(ty: str) -> bool:
    """这个类型在**生成的 Rust 里**到底有没有 `PartialEq`。

    用在枚举的 derive 上: Rust 为枚举生成的 `impl PartialEq` 会要求载荷类型也可比较,
    而我们对 struct 只发 `Clone, Copy`(见下面 struct 那一段) —— 于是载荷是 struct 时,
    Rust 会把源码里根本没写过的 `Span == Span` 编出来, 报 E0369 (2026-09-15 用户实测)。

    **判据必须和"实际发了什么 derive"一致**, 不能是"理论上能不能派生" —— 我第一版就
    写成了后者(拿 struct 的字段递归算), 结果说"Span 可以", 于是一边发 PartialEq 一边
    不发, 照旧 E0369。这里只认我们真的会发 PartialEq 的那些类型。
    """
    if ty in ("u8", "u16", "u32", "u64", "i8", "i16", "i32", "i64", "bool", "str"):
        return True           # str 在 Rust 侧是 &'static str, 有 PartialEq
    if _is_slice(ty):
        return _rust_peq(_slice_elem(ty))
    if ty.startswith("[") and ty.endswith("]"):
        return _rust_peq(ty[1:ty.rindex(";")].strip())
    return False              # ptr / struct / 未知 —— 我们都不发 PartialEq


def _rust_body(mod: Module, lom_root: Path) -> list[str]:
    out: list[str] = []
    for u in mod.uses:
        p = (lom_root / u) if not Path(u).is_absolute() else Path(u)
        if not p.exists():
            raise LomError(1, 1, f"use 的 .lom 不存在: {u}")
        sub = lomc.load(p)
        errs = lomc.check(sub)
        if errs:
            raise LomError(1, 1, f"use 的 {u} 有语义错误: {errs[0]}")
        out.append(f"// ---- 来自 {u} (L0 布局单源) ----")
        out.append(lomc.emit_rust(sub).rstrip())
        out.append("")
    for c in mod.caps:
        up = c.name.upper()
        # 无界侧在描述表里用 0 / u64::MAX 表示（表仍是四元组，`docs/306` §10 的边界）。
        lo_e = 0 if c.lo_inf else c.lo
        hi_e = (1 << 64) - 1 if c.hi_inf else c.hi
        out.append(f"// capability {c.name}: {c.space}{_cap_shape(c)}" + (" revocable" if c.revocable else ""))
        out.append(f'pub const CAP_{up}_SPACE: &str = "{c.space}";')
        out.append(f"pub const CAP_{up}_LO: u64 = {lo_e};")
        out.append(f"pub const CAP_{up}_HI: u64 = {hi_e};")
        out.append(f"pub const CAP_{up}_REVOCABLE: bool = {'true' if c.revocable else 'false'};")
        if c.kind != "regular":  # 时律/极性：只在真用时发，旧程序逐字节不变
            out.append(f"pub const CAP_{up}_KIND: u64 = {CAP_KIND_ID[c.kind]};")
            out.append(f"pub const CAP_{up}_PARAM: u64 = {c.param};")
        out.append("")
    if mod.caps:  # P4/M35: 域描述表 (内核可迭代)
        out.append("#[derive(Clone, Copy)]")
        out.append("pub struct CapDomain { pub space: &'static str, pub lo: u64, pub hi: u64, pub revocable: bool }")
        out.append("pub static CAP_DOMAINS: &[CapDomain] = &[")
        for c in mod.caps:
            rev = "true" if c.revocable else "false"
            lo_e = 0 if c.lo_inf else c.lo
            hi_e = (1 << 64) - 1 if c.hi_inf else c.hi
            out.append(f'    CapDomain {{ space: "{c.space}", lo: {lo_e}, hi: {hi_e}, revocable: {rev} }},')
        out.append("];")
        out.append("")
    for c in mod.consts:
        if isinstance(c.value, str):
            import json as _json
            out.append(f"pub const {c.name}: &'static str = "
                       f"{_json.dumps(c.value, ensure_ascii=False)};")
        else:
            out.append(f"pub const {c.name}: {c.type} = {c.value};")
    if mod.consts:
        out.append("")
    for e in mod.enums:
        # `PartialEq` 不能无条件发: Rust 为枚举生成的 `impl PartialEq` 会**要求载荷类型也
        # PartialEq** —— 载荷是 struct 时, 而 struct 只有 `Clone, Copy`(见下), 于是报
        # E0369 `&Span` 不能比较, 可源码里根本没写过那次比较 (2026-09-15 用户实测)。
        # 所以先算"载荷全都能派生吗", 能才发 —— 对现有程序零变化。
        peq = all(_rust_peq(p) for p in e.payloads.values())
        out.append(f"#[derive(Clone, Copy{', PartialEq' if peq else ''})]")
        out.append(f"pub enum {e.name} {{")
        for v in e.variants:
            p = e.payloads.get(v)
            out.append(f"    {v}({p})," if p else f"    {v},")
        out.append("}")
        out.append("")
    drop_types = {im.type for im in mod.impls if im.trait == "Drop"}  # M16
    for s in mod.structs:
        if s.name not in drop_types:
            out.append("#[derive(Clone, Copy)]")
        out.append(f"pub struct {s.name} {{")
        for fn, ft in s.fields:
            out.append(f"    pub {fn}: {ft},")
        out.append("}")
        out.append("")
    # M16: Drop 走 Rust 原生 impl (不按普通函数发射)
    drop_names: set[str] = set()
    for im in mod.impls:
        if im.trait != "Drop":
            continue
        df = next((x for x in im.funcs if x.name.endswith("_drop")), None)
        if df is None:
            continue
        drop_names.add(df.name)
        out.append(f"impl Drop for {im.type} {{")
        out.append("    fn drop(&mut self) {")
        out += [ln.replace("__self", "self") for ln in _stmts_rs(df.body, 2)]
        out.append("    }")
        out.append("}")
        out.append("")
    for f in mod.funcs:
        if f.name in drop_names:
            continue
        if f.interrupt:  # M33: Rust 稳定版无 x86-interrupt, 仅注释标记
            out.append(f"// M33: {f.name} 是中断处理函数 (IR 路径用 x86_intrcc; Rust 路径需 nightly)")
        args = ", ".join(f"{p.name}: {_rust_t(p.type)}" for p in f.params)
        out.append(f"pub fn {f.name}({args}) -> {_rust_t(f.ret)} {{")
        out += _stmts_rs(f.body, 1)
        out.append("}")
        out.append("")
    return out


def emit_rust(mod: Module, lom_root: Path, deps: list[Module] | None = None) -> str:
    """依赖模块先出 (每个一次), 本模块在后 —— 单文件 Rust 产物。"""
    mod, deps = prepare(mod, deps)  # M6
    out = [BANNER, f"// module {mod.name} (loment v0 -> rust)",
           # 版次是**整程序**属性：一份 Rust 产物只定义一次，取入口模块的规范名。
           f'const __LOMENT_TUR: &str = "{getattr(mod, "profile", potato_from.DEFAULT_EDITION)}";',
           _RUST_RUNTIME]
    for d in deps or []:
        out.append("")
        out.append(f"// ==== 导入模块 {d.name} ====")
        out += _rust_body(d, lom_root)
    out.append("")
    out.append(f"// ==== 本模块 {mod.name} ====")
    out += _rust_body(mod, lom_root)
    return "\n".join(out).rstrip() + "\n"


def _count_guards(mod: Module) -> int:
    """M50: 审计站点数 —— 形式对象必须自描述 guard 数量 (不读源码即可断言 A2)。"""
    def walk(stmts: list) -> int:
        n = 0
        for s in stmts:
            if isinstance(s, Guard):
                if not getattr(s, "synthetic", False):
                    n += 1
            elif isinstance(s, Block):
                n += walk(s.body)
            elif isinstance(s, If):
                n += walk(s.then) + walk(s.otherwise)
            elif isinstance(s, (While, For)):
                n += walk(s.body)
            elif isinstance(s, Match):
                n += sum(walk(b) for _, b in s.arms)
            elif isinstance(s, DomainBlock):
                # 块里的 `guard` 也是审计站点（`docs/313`）；少了这一支，形式对象会
                # 少报块内的守卫数 —— 自举侧数 token，一对就现形。
                n += walk(s.body)
            elif isinstance(s, Block):
                n += walk(s.body)
        return n

    return sum(walk(f.body) for f in mod.funcs)


def _count_boundary(mod: Module, names: list[str] | None = None) -> dict:
    """`docs/205` R5: 一份单元里的**边界操作**有几个 —— 形式对象自描述, 不读源码就能答。

    数的是"越过语言保证的每一步": 机调用 (`syscall4`/`syscall6`)、裸指针变换
    (`ptr_add`/`ptr_sub`/`str_ptr`)、以及调用本单元 `extern fn` 声明过的名字。

    **口径是词法的** —— `docs/204` R5 那一格要的正是"可 grep、可计数、可审计"。
    所以只看"这个名字被调用了没有", 不看类型, 也不判断它是不是真的危险
    （**边界可见 ≠ 边界正确**, 后半句是人的事）。两条细节:

    * `fn NAME(` 是**声明**不是调用 —— 谁定义了一个叫 `ptr_add` 的函数, 不该凭空
      多出一次"越界";
    * 方法调用 `x.NAME(...)` **算**（词法上它与 `NAME(...)` 同形）, 所以一并收。

    它和 `loment stat` 报的是**同一组数**（`loment_cli_test` 拿 `lomc.lex` 独立对过）,
    所以那份清单 `potato.BOUNDARY_BUILTINS` 是两边的**单一真源**。
    """
    import potato as _potato

    #: 走过的每一个"被调用的名字"。用**通用** dataclass 遍历, 而不是手写一张节点表 ——
    #: 手写的那种漏一个节点类型就少算几个, 而要等自举侧逐字节比对才看得出来。
    #: 快路径会把这趟与另外四趟并成一遍（`_call_facts`），把名单直接递进来。
    if names is None:
        names = _call_facts(mod)[0]
    ext = [f.name for f in mod.externs]
    n_extc = sum(names.count(nm) for nm in ext)
    # **按显式的两张表分，不按名字前缀猜**：`print` 是机调用但不以 `syscall` 开头，
    # 前缀口径会把它错记成裸指针变换（`potato.BOUNDARY_SYSCALLS` 是那份真源）。
    n_sys = sum(names.count(b) for b in _potato.BOUNDARY_SYSCALLS)
    n_ptr = sum(names.count(b) for b in _potato.BOUNDARY_PTR_TRANSFORMS)
    return {"extern_declared": len(ext), "extern_calls": n_extc, "syscalls": n_sys,
            "ptr_transforms": n_ptr, "total_sites": n_extc + n_sys + n_ptr}


#: **号 → 面**（`docs/222`）：只有这张表里点过名的号才有"面"，其余一律落在 `other`。
#:
#: **这份表照 `lomelf.PE_SYSCALLS` 抄**（那份是运行时的真话：这个仓自己实现了哪些号、
#: 各属哪一面），两边**逐条一致**由判据钉住（`loment_pe_test::test_surface_table_matches_the_runtime`）。
#: 抄第二份的理由与 `potato.BOUNDARY_BUILTINS` 那条子集判据同一个：两边分处两个模块，
#: 而判据能钉住它们不漂 —— 比"跨模块 import"更诚实（谁都不许偷偷多认一个号）。
SURFACE_NUMBERS = {
    60: "proc", 1: "file", 0: "file", 3: "file", 257: "file", 12: "mem",
    217: "file", 262: "file", 7: "net", 23: "net", 41: "net", 42: "net", 43: "net",
    46: "net", 47: "net", 53: "net", 232: "net", 233: "net", 291: "net",
    288: "net", 44: "net", 45: "net", 48: "net", 49: "net", 50: "net",
    51: "net", 52: "net", 54: "net", 55: "net",
    # P0（`docs/311` §4.1）：时间与进程身份。PE shim 已实现（39/63/201/228）。
    39: "proc", 63: "proc", 201: "proc", 228: "proc",
    # 文件/内存/管道一批。
    2: "file", 8: "file", 87: "file", 33: "file", 293: "file",
    9: "mem", 10: "mem", 11: "mem",
    82: "file", 83: "file", 84: "file", 79: "file", 80: "file", 21: "file",
    74: "file", 75: "file", 77: "file",
    96: "proc", 229: "proc", 35: "proc", 102: "proc", 104: "proc", 107: "proc",
    108: "proc", 110: "proc", 186: "proc", 24: "proc",
    22: "file", 32: "file", 292: "file", 231: "proc", 230: "proc",
    263: "file", 258: "file", 264: "file", 269: "file", 76: "file",
    90: "file", 95: "file", 26: "mem", 28: "mem",
    4: "file", 5: "file", 6: "file", 332: "file",
    # 位置读写、链接/锁/属性、预分配、散列聚集一批（PE shim 已实现）。
    17: "file", 18: "file", 19: "file", 20: "file", 72: "file",
    73: "file", 86: "file", 88: "file", 89: "file",
    91: "file", 268: "file", 92: "file", 93: "file", 94: "file",
    132: "file", 235: "file", 280: "file",
    285: "file", 221: "file", 40: "file",
    162: "file", 306: "file", 277: "file",
    25: "mem", 204: "proc", 203: "proc", 202: "proc", 318: "proc", 16: "proc",
    270: "net", 271: "net", 281: "net", 441: "net", 452: "file", 316: "file",
    85: "file", 133: "file", 259: "file", 260: "file", 261: "file",
    265: "file", 266: "file", 267: "file", 436: "file", 437: "file", 439: "file",
    213: "net", 218: "proc", 251: "proc", 252: "proc", 309: "proc",
    105: "proc", 106: "proc", 109: "proc", 111: "proc", 112: "proc",
    113: "proc", 114: "proc", 115: "proc", 116: "proc", 117: "proc",
    118: "proc", 119: "proc", 120: "proc", 121: "proc", 122: "proc",
    123: "proc", 124: "proc",
    # lmgr 的性能计数器（私有段）。归 `proc` 面：面是粗分桶，新开一面会改 Potato 的
    # `surfaces` 键与全部孪生夹具。
    4096: "proc",
    4097: "proc",
}
#: 表里查不到的号落在这一面：**不猜**（`docs/188` 那条"不猜，报错"的同一条纪律 ——
#: 只是这里没有可报的错，因为"用了本仓运行时没实现的号"在语言里是合法的）。
SURFACE_OTHER = "other"

#: **联网站点 → 宽度档**（`docs/237`）：每处联网站点按"它要求多少宽度"归到一档。
#:
#: 这是**策略**，不是从运行时抄来的事实 —— 所以它**没有**"与运行时逐条判等"那条判据
#: （`SURFACE_NUMBERS` 有，因为它抄的是 `lomelf.PE_SYSCALLS`）。这里能判的是两条自洽：
#: ① **覆盖且不多余** —— 对 `SURFACE_NUMBERS` 的 net 集恰好一一对应（少一个号是多出来的
#: 一道"没归类的联网站点"，多一个号是给不是网络的号配了宽度）；
#: ② 各档之和 == `surfaces.net`（校验器判得了 —— 它读不到源码，但判得了两处自相矛盾）。
#:
#: 四档**从窄到宽**，对齐 `docs/218` §2 那三个刻度与 §11 的"宽度从 0 起"：
#:   `w0` 只够验证对端字节 —— 同机上的一对端点，**没有陌生对端可以进来**；
#:   `w1` 一条有界连接 —— 客户端与数据面：对端是它自己挑的**一个**；
#:   `w2` 多条并发 —— 多路复用本身不搬字节，要的宽度是"同时盯着很多条"；
#:   `w3` 接受任意对端 —— 对端**由别人挑**，宽度是"谁都能来"。
#:
#: **数的是站点，不是能力**：一个单元写了两处 `connect` 就是 `w1: 2` ——
#: 与 `gc_ladder` 数的是 `alloc` 站点同一条口径。宽度**本身**（同时能持几条、能传多少字节、
#: 能活多久）不在这里，它是这份组成 + 台账喂出来的**判定**（`docs/218` §2/§11）。
NET_WIDTH_RUNGS = {
    53: "w0",                                            # socketpair：同机
    41: "w1", 42: "w1", 44: "w1", 45: "w1", 46: "w1",    # socket/connect/收发
    47: "w1", 48: "w1", 51: "w1", 52: "w1", 54: "w1", 55: "w1",
    7: "w2", 23: "w2", 232: "w2", 233: "w2", 291: "w2",  # poll/select/epoll_*
    213: "w2", 270: "w2", 271: "w2", 281: "w2", 441: "w2",  # 旧拼法 / 带 sigmask 的同义号
    49: "w3", 50: "w3", 43: "w3", 288: "w3",             # bind/listen/accept*
}
#: `net_ladder` 的四个**分量**键 = 四档的名字，**从窄到宽**（`docs/237`）。
#: **自洽的那条**：`w0 + w1 + w2 + w3` 必须等于 `total_net`，且 `total_net` 必须等于
#: `surfaces.net` —— 两处数的是同一批站点，只是分的粗细不同。
NET_WIDTH_RUNG_KEYS = ("w0", "w1", "w2", "w3")
#: 机调用内建。与 `potato.BOUNDARY_BUILTINS` 里 `syscall` 开头那几个一致（那条子集判据钉着）。
SYSCALL_BUILTINS = ("syscall4", "syscall6", "syscall7", "syscall4p", "syscall6p")


def _machine_call_sites(mod: Module) -> list[tuple[int, int | None]]:
    """**每一个机调用站点** `(行号, 号或 None)` —— 号只在首参写成整数字面量时给得出。

    三处共用这一遍（`_count_surfaces` 与 `excluded` 的行为轴那一条）—— 走两遍就会漂：
    一处按 `IntLit` 认、另一处顺手也认了常量名，两份口径差一个号，判据各自绿着。
    """
    out: list[tuple[int, int | None]] = []

    def walk(x) -> None:
        if isinstance(x, (Call, MethodCall)) and getattr(x, "name", "") == "print":
            # `print` 落地是 `write(1, …)`：号是固定的 1，没有"首参写成字面量"这回事。
            out.append((getattr(x, "line", 0), 1))
        if isinstance(x, (Call, MethodCall)) and getattr(x, "name", "") in SYSCALL_BUILTINS:
            args = getattr(x, "args", [])
            first = args[0] if args else None
            out.append((getattr(x, "line", 0),
                        first.value if isinstance(first, IntLit) else None))
        kids = _ast_children(x)
        if kids:
            for y in kids:
                walk(y)
        elif isinstance(x, (list, tuple)):
            for y in x:
                walk(y)

    walk(mod)
    return out


#: `excluded` 里**指网络空间**的那几个名字（`docs/218` §7 第 2 件）。
#: 面名本身由用的人定（`docs/224`），这里只认仓库自己的两个写法：
#: `net` 是**面**的叫法（`SURFACE_NUMBERS` 里那个），`network` 是**空间**的叫法
#: （`loment/examples/demo.lomt:18` 与 `docs/218` §1 用的就是它）。
EXCLUDED_NET_SPACES = ("net", "network")


def _count_surfaces(mod: Module, sites: list | None = None) -> dict:
    """`docs/222`：把**机调用站点**按"面"分一分 —— 与 `boundary` / `gc_ladder` 同形的一份自描述。

    口径与 `_count_boundary` 一样是**词法的**：只看 `syscall4/6/7` 的**第一个实参**写没写成
    字面量 —— 是字面量就查 `SURFACE_NUMBERS` 得面名（查不到落 `other`），不是字面量也落
    `other`。于是"这个单元碰了哪个面、各几次"是**不读源码可判**的。

    **它多一条别的字段没有的交叉不变量**：`total_sites` 必然等于 `boundary.syscalls` ——
    每一个机调用站点都落在**恰好一个**面里，两处数的是同一批东西。那条由**校验器**独立判
    （它读不到源码，但判得了两处自相矛盾）。

    **为什么是"哪个面"而不是"哪个号"**：号是运行时的实现细节（`docs/217`），
    面才是读者要问的问题（"这份程序碰了网络没有"）。**号写成了变量就落 `other`** ——
    那是词法口径的诚实边界，不是漏数。
    """
    counts: dict = {}
    if sites is None:
        sites = _machine_call_sites(mod)
    for _line, num in sites:
        key = SURFACE_NUMBERS.get(num, SURFACE_OTHER)
        counts[key] = counts.get(key, 0) + 1
    out = {k: counts[k] for k in sorted(counts)}   # 键**按名字排序**：确定性是判据
    out["total_sites"] = sum(counts.values())
    return out


def _count_net_ladder(mod: Module, sites: list | None = None) -> dict:
    """`docs/237`：把**联网站点的宽度组成**写进产物 —— 四档各领走几个站点。

    形状照 `gc_ladder`（四个非负整数 + `total_net`，各档之和必须等于总数），**多一条交叉**：
    `total_net` 必须等于 `surfaces.net` —— 两处数的是同一批站点，只是分的粗细不同。
    两条都由**校验器**独立判（它读不到源码，但判得了自相矛盾）。

    口径与 `_count_surfaces` **共用同一遍遍历**（`_machine_call_sites`）：非字面量的号
    两处都不认 —— 于是"梯子上的站点"与"面上的 net"**同集**，那条交叉不变量才成立。
    非 net 号不在这条梯上（`NET_WIDTH_RUNGS` 查不到就跳过），**不设 `other` 档**：
    `other` 是面那一层的兜底，梯子只回答"联网的部分按宽度怎么分"。

    **四档恒在**（哪怕为 0），与 `gc_ladder` 同 —— 键的集合固定，校验器与读者都不用猜。
    """
    counts: dict = {}
    if sites is None:
        sites = _machine_call_sites(mod)
    for _line, num in sites:
        rung = NET_WIDTH_RUNGS.get(num)
        if rung is None:
            continue
        counts[rung] = counts.get(rung, 0) + 1
    out = {k: counts.get(k, 0) for k in NET_WIDTH_RUNG_KEYS}
    out["total_net"] = sum(out[k] for k in NET_WIDTH_RUNG_KEYS)
    return out


def _count_gc_ladder(mod: Module, total: int | None = None) -> dict:
    """`docs/210` §5 第一条：把 **GC 的组成**写进产物 —— 每一层各领走几个 `alloc` 站点。

    形状**照 `boundary`**（§5 R5 那条自洽规则的同形）：五个非负整数 + `total_sites`
    （v19 起多了 L0.5），而且 **`l0 + l0_5 + l1 + l2 + l3` 必须等于 `total_sites`**。这一条是**校验器独立判得了的**：
    它读不到源码，所以判不了"这几个数数得对不对"，但判得了"它们自相矛盾" —— 这正是
    `docs/210` §3 那句"GC 的组成是一个不读源码可判的数"要的那件事。

    口径：本单元**每一处 `alloc`** 从强到弱、先到先得，正好分到一层：

      * **L0.5** —— 被函数级栈区接走的 L0 站点（`Func.l05_static`；`docs/210` §2.10）；
      * **L0** —— `let NAME: ptr = alloc(<字面量>)` 且 `NAME` 只被解引用透过（`Func.l0` 那张表）；
      * **L2** —— 落在某个**开着纪元**的循环体里（那个 `while`/`for` 的 `l2` 为真）；
      * **L1** —— 剩下的里、`NAME` 在 `Func.l1` 上的（定活，插 `free`）；
      * **L3** —— 其余（送给收集器）。

    **非 alpha 档**：`f.l0` / `f.l1` 恒空、`s.l2` 恒假 ⇒ L0=L1=L2=0、L3=total。这与
    "默认档一行都不动"（`docs/175` §3.4）是同一条事实，不是巧合。

    三个分层表都由**规则**在 token 流上填（`_l0_promotable` / `_l2_loop_epochs` /
    `_l1_place`），这里只是把它们的**决定**数出来 —— 于是自举侧
    （`loment/selfhost/potato.lomt`）数的是同一套谓词的同一个结果。

    在 **`raw_mod`（单态化之前）** 上数：自举侧看到的是**源 token**，也只有单态化前的
    那份视图与它对齐（单态化会造出实例的副本，那些副本两边都不数）。
    """
    #: 全部 `alloc` 调用点（**不看形状**）：凡是一个 `alloc` 就是一处站点，形状不合的
    #: （落不到 `let NAME: ptr = ...` 那种）自然落在 L3。快路径由 `_call_facts`
    #: 一遍走完把数递进来（`total`），别的调用者走同一张通用遍历。
    if total is None:
        total = _call_facts(mod)[2]

    l0 = l0_5 = l1 = l2 = 0

    def walk(ss: list, in_l2: bool, l0n: set, l05n: set, l1n: set) -> None:
        """可分层站点**只可能是语句级的** `let`（表达式里不嵌语句），所以这里只走语句
        列表：`if` 的两支、`while`/`for` 的体（带上 `l2` 这个"落在纪元里"的标记）、
        `match` 各臂。"""
        nonlocal l0, l0_5, l1, l2
        for s in ss:
            if (isinstance(s, Let) and s.type == "ptr"
                    and isinstance(s.expr, Call) and s.expr.name == "alloc"):
                if s.name in l05n:
                    l0_5 += 1
                elif s.name in l0n:
                    l0 += 1
                elif in_l2:
                    l2 += 1
                elif s.name in l1n:
                    l1 += 1
                # 其余落 L3（在 `l3` 那一格用 total 减出来）
            if isinstance(s, Block):
                walk(s.body, in_l2, l0n, l05n, l1n)
            elif isinstance(s, If):
                walk(s.then, in_l2 or s.then_l2, l0n, l05n, l1n)
                walk(s.otherwise, in_l2 or s.else_l2, l0n, l05n, l1n)
            elif isinstance(s, While):
                walk(s.body, in_l2 or s.l2, l0n, l05n, l1n)
            elif isinstance(s, For):
                walk(s.body, in_l2 or s.l2, l0n, l05n, l1n)
            elif isinstance(s, Match):
                for _pat, body in s.arms:
                    walk(body, in_l2, l0n, l05n, l1n)

    def ret_l1(ss: list, out: set) -> None:
        """收本函数体里被 L1 认领的名字 —— `_l1_place` 把 `free` 挂在**最早那条够得着的
        `return` 之前**（`Return.l1`），够不着就挂**函数末尾**（`Func.l1`）。两边合起来才是
        本函数的 L1 名单，只数 `f.l1` 会**漏掉最常见的那一格**（用处落在 `return` 之前）。"""
        for s in ss:
            if isinstance(s, Return):
                out.update(s.l1)
            elif isinstance(s, Block):
                ret_l1(s.body, out)
            elif isinstance(s, If):
                ret_l1(s.then, out)
                ret_l1(s.otherwise, out)
            elif isinstance(s, (While, For)):
                ret_l1(s.body, out)
            elif isinstance(s, Match):
                for _pat, body in s.arms:
                    ret_l1(body, out)

    for f in list(mod.funcs) + [g for im in mod.impls for g in im.funcs]:
        l1n = set(f.l1)
        ret_l1(f.body, l1n)
        l05n = set(f.l05_static)
        walk(f.body, False, set(f.l0), l05n, l1n)
    return {"l0": l0, "l0_5": l0_5, "l1": l1, "l2": l2,
            "l3": total - l0 - l0_5 - l1 - l2, "total_sites": total}


def _count_gc_control(mod: Module, lgc: list | None = None) -> dict:
    """`lgc` 的站点统计（`docs/309`，Potato v21）。

    只数**根单元**的语句（与 `guards` / `boundary` 同一个视图）。`manual_collector`
    是**交叉**那条：`gc_manual` 且至少一处 `lgc` 时，产物里确实带了收集器 ——
    这是 `gc_manual` 的旧承诺之外唯一被允许的例外，必须能不看源码读出来。
    """
    n = {"pauses": 0, "resumes": 0, "windows": 0, "timed_windows": 0}
    if lgc is None:
        lgc = _lgc_sites(mod)
    for s in lgc:
        if s.action == "pause":
            n["pauses"] += 1
        elif s.action == "resume":
            n["resumes"] += 1
        elif s.action == "begin":
            n["windows"] += 1
            if s.budget is not None:
                n["timed_windows"] += 1
        elif s.action == "off_begin":
            # 短暂暂停也是"暂停 + 一个窗口"：读者要能看出这份程序有它。
            n["pauses"] += 1
            n["windows"] += 1
    total = n["pauses"] + n["resumes"] + n["windows"]
    n["manual_collector"] = (mod.chooses.get("gc", CORE_DEFAULTS["gc"]) == "gc_manual"
                             and total > 0)
    return n


def _lspe_facts(mod: Module, deps: list[Module]) -> dict[str, int]:
    """LSPC 预检单要的**在场事实**（`docs/262` §7.2 / `#757`）。

    只数 token 层面的东西：这些格没有自己的语义，是"这一族在不在场"的判据。
    `runtime_sites` / `hosted_calls` 今天没有表示（E031 与 `sealed` 在检查器里
    就已经拒了），恒 0 —— 写成 0 而不是不写：缺项会被读成"没检查"。
    """
    toks = getattr(mod, "toks", []) or []
    n = len(toks)
    revocable = sum(1 for t in toks if t.kind == "ident" and t.val == "revocable")
    extern = sum(1 for i, t in enumerate(toks)
                 if t.kind == "ident" and t.val == "extern"
                 and i + 1 < n and toks[i + 1].kind == "ident"
                 and toks[i + 1].val == "fn")
    allocs = sum(1 for i, t in enumerate(toks)
                 if t.kind == "ident" and t.val == "alloc"
                 and i + 1 < n and toks[i + 1].kind == "punct"
                 and toks[i + 1].val == "(")
    nonliteral_guard = sum(1 for i, t in enumerate(toks)
                           if t.kind == "ident" and t.val == "guard"
                           and i + 2 < n
                           and not (toks[i + 2].kind == "punct"
                                    and toks[i + 2].val == "["))
    return {"revocable": revocable, "extern": extern, "allocs": allocs,
            "nonliteral_guard": nonliteral_guard, "runtime_sites": 0,
            "hosted_calls": 0, "cross_unit": len(deps)}


def emit_potato(mod: Module, lom_root: Path, deps: list[Module] | None = None,
                sidecar: bool = False,
                sidecar_out: dict | None = None,
                diag_out: dict | None = None,
                cache=None) -> str:
    """M45: 形式对象 v1 —— 覆盖泛型/切片/字符串, 并由独立校验器自检 (M46)。"""
    _flomtc = mod.chooses.get("flomtc", CORE_DEFAULTS["flomtc"]) == "flomtc_true"
    _gc_alpha_pass(mod, deps)       # L0/L1/L2 —— 必须在单态化之前

    if _flomtc:
        # 快路径（`choose flomtc_true`）：不再整模块 deepcopy；只按使用调用 prepare。
        generics = [{"kind": "fn", "name": f.name, "params": list(f.tparams)}
                    for f in mod.funcs if f.tparams]
        generics += [{"kind": "type", "name": s.name, "params": list(s.tparams)}
                     for s in mod.structs if s.tparams]
        generics += [{"kind": "type", "name": e.name, "params": list(e.tparams)}
                     for e in mod.enums if e.tparams]
        _raw_traits = [{"name": t.name, "methods": [m[0] for m in t.methods]}
                       for t in mod.traits]
        _raw_impls = [{"trait": i.trait, "for": i.type,
                       "methods": [f.name[len(i.type) + 1:]
                                   if f.name.startswith(i.type + "_") else f.name
                                   for f in i.funcs]}
                      for i in mod.impls]
        _gc_ladder = _count_gc_ladder(mod, total=_call_facts(mod)[2])
        _allmods = list(deps or []) + [mod]
        if _needs_full_prepare(_allmods):
            mod, deps = prepare(mod, deps)  # M6
        else:
            # 只有泛型声明、没有泛型使用：过滤声明即可，不深拷贝整个模块。
            mod, deps = _strip_unused_generic_decls(mod, deps or [])
    else:
        # 默认路径（`flomtc_false`）：与 flomtc 之前逐字节相同。
        import copy as _c
        raw_mod, raw_deps = _c.deepcopy(mod), _c.deepcopy(list(deps or []))
        mod, deps = prepare(mod, deps)  # M6
        generics = [{"kind": "fn", "name": f.name, "params": list(f.tparams)}
                    for f in raw_mod.funcs if f.tparams]
        generics += [{"kind": "type", "name": s.name, "params": list(s.tparams)}
                     for s in raw_mod.structs if s.tparams]
        generics += [{"kind": "type", "name": e.name, "params": list(e.tparams)}
                     for e in raw_mod.enums if e.tparams]
        _raw_traits = [{"name": t.name, "methods": [m[0] for m in t.methods]}
                       for t in raw_mod.traits]
        _raw_impls = [{"trait": i.trait, "for": i.type,
                       "methods": [f.name[len(i.type) + 1:]
                                   if f.name.startswith(i.type + "_") else f.name
                                   for f in i.funcs]}
                      for i in raw_mod.impls]
        _gc_ladder = _count_gc_ladder(raw_mod)
    # 快路径：五处计数并成**一趟**全树遍历（`docs/350` §12.5）；默认路径各自现走。
    _names = _sites = _lgc = None
    if _flomtc:
        _names, _sites, _allocs, _lgc = _call_facts(mod)
    all_caps = [c for m in (deps or []) + [mod] for c in m.caps]
    layouts = []
    for u in mod.uses:
        p = (lom_root / u) if not Path(u).is_absolute() else Path(u)
        if not p.exists():
            continue
        sub = lomc.load(p)
        for r in sub.records:
            layouts.append(
                {
                    "name": r.name,
                    "size": r.size,
                    "endian": r.endian,
                    "packed": r.packed,
                    "fields": [
                        {"name": f.name, "type": f.type, "offset": f.offset}
                        for f in sorted(r.fields, key=lambda x: x.offset)
                    ],
                }
            )
    # 单态化实例 (prepare 标记)
    instances = [{"kind": "fn", "name": f.name, "of": f.from_generic,
                  "args": list(f.generic_args)} for f in mod.funcs if f.from_generic]
    instances += [{"kind": "type", "name": s.name, "of": s.from_generic,
                   "args": list(s.generic_args)} for s in mod.structs if s.from_generic]
    instances += [{"kind": "type", "name": e.name, "of": e.from_generic,
                   "args": list(e.generic_args)} for e in mod.enums if e.from_generic]
    # 实例名必须是**标识符**（`docs/147` §2「命名层」）。命名规则覆盖不到的形状 ——
    # 数组/切片/指针当泛型实参（`Box<[u32]>` 会拼成 `Box_[u32]`）—— 在这里**点名拒**。
    #
    # ⚠ **为什么不在 `prepare` 里拒**：`check()` 内部也调 `prepare()`（M6 单态化那一步），
    # 在那儿抛会把**检查器**也变成拒绝方 —— 那是**语言面**的改动（冻结面四条：改规范 +
    # 加一致性套件负例 + 两个实现同一次提交 + 过门禁），而这一格还没到那一步。
    # 放在**发射器**里，检查器的行为一个字节都不动（`Box<[u32]>` 仍旧 check 得过 ——
    # 它出界的是**形式对象**那一层）。
    for it in instances:
        if not it["name"].isidentifier():
            _disp = f"{it['of']}<{', '.join(it['args'])}>"
            raise LomError(1, 1,
                           f"泛型实参的形状这一格不收: `{_disp}` —— 收的是基类型名与嵌套泛型。"
                           "数组/切片/指针当泛型实参"
                           "（`Box<[u8; 4]>` / `Box<[u32]>` / `Box<*mut u8>`）**没有名字规则**，"
                           "而且这个后端先把它们挡住了（结构体的字段类型目前只支持标量）"
                           "—— 所以现在没有东西需要那个名字。见 `docs/147` §2「命名层」")
    # **系统索引的原料**（v20，#1022）：索引里的 `state` / `cost` 必须与这三个字段
    # **字面相同**，所以先算一次、两处引用 —— 索引不复制字节，只指过去。
    # 表的唯一真源是校验器那个模块（它不许反过来 import 编译器，所以方向只有这一边）。
    import potato as _potato
    _lms_levels = {_n: _lms_level(mod, _n) for _n in LMS_TOGGLES}
    _dims = effective_dims(mod)
    _facts = _lspe_facts(mod, deps or [])
    _lspe_ledger = lspe.build_ledger(
        sites=getattr(mod, "lspe_sites", []),
        state=mod.chooses.get("lspe", CORE_DEFAULTS["lspe"]),
        set_by=("source" if "lspe" in mod.chooses else "default"),
        level=int(getattr(mod, "lspe_level", 3)),
        toks=getattr(mod, "toks", []),
        unit=mod.name,
        deps=[getattr(d, "toks", []) for d in (deps or [])],
        passes=getattr(mod, "lspe_passes", []),
        # 单态化实例 = 一次替换（`#745`）；LSPE v2 用它算 `TypeWellFormed`。
        instances=instances,
        mode=str(getattr(mod, "lspe_mode", "full")),
        answers=getattr(mod, "lspe_answers", None),
        dims=_dims, facts=_facts,
        budget=getattr(mod, "lspe_budget", None),
        depth=getattr(mod, "lspe_depth", None),
        aicheck=(getattr(mod, "slots", {}) or {}).get("aicheck") == "true",
        plan=getattr(mod, "lspe_plan", None),
        sidecar=sidecar,
        cache=cache,
    )
    if sidecar and sidecar_out is not None:
        sidecar_out.update(lspe.sidecar(mod.name, int(getattr(mod, "lspe_level", 3)),
                                        _lspe_ledger.get("_trees", {})))
    # 台账自检（`docs/262` §8 / #763）：E035/E036 是**审计器自己的**错误，
    # 不是用户代码的错误 —— 但它们不能静默地随产物出去。E034 走 strict 的检查器那条。
    # E034（无来源放行）只在 strict 下阻断 —— 默认档是"温柔"的（`docs/262` §6）。
    _codes = {"E035", "E036"}
    if str(getattr(mod, "lspe_mode", "full")) == "strict":
        _codes.add("E034")
    _bad = [p for p in _lspe_ledger.get("_problems", [])
            if p.get("code") in _codes]
    if _bad:
        # 消息模板的首段必须是**常量**：`loment_diag` 的分类表按前缀认码
        # （`test_m64_all_reference_messages_are_classified` 逐条钉住）。
        if _bad[0]["code"] == "E034":
            raise LomError(0, 0, f"LSPE 未能为这次放行给出来源: {_bad[0]['message']}")
        if _bad[0]["code"] == "E035":
            raise LomError(0, 0, f"LSPE 台账矛盾: {_bad[0]['message']}")
        raise LomError(0, 0, f"LSPE 自检失败: {_bad[0]['message']}")
    if diag_out is not None:
        diag_out.update({
            "questions": _lspe_ledger.get("_questions", []),
            "deferred": _lspe_ledger.get("_deferred", []),
            "refused": _lspe_ledger.get("_refused", []),
            "assumed": _lspe_ledger.get("_assumed", []),
            "problems": _lspe_ledger.get("_problems", []),
            "invariants": _lspe_ledger.get("invariants"),
        })
    doc = {
        # v3 = v2 + **开关取值** (docs/182 §1)。**升版本而不是往 v2 加字段**, 与 v1->v2
        # 那条同一个理由: 新字段是必填的 (删掉它校验器必须红), 而往旧版加必填字段会让
        # 既有的对象全变非法 —— 旧版是承诺过能回放的 (docs/147 §5)。
        # v2 的新字段是 `mode`, **v3 的新字段是 `switches`**。
        # v4 = v3 + **方言**（`docs/184` §9 S4.3）。与 `mode`/`switches` 同一条纪律：
        # **必填、可为空数组** —— 不存在"缺这项"的形态。带上 `body` 是为了让产物
        # **自解释**：只记名字的话，读的人知道"用了方言 `def`"却不知道 `def` 是什么。
        # v5 = v4 + **外部代码块**（`docs/185` §7 ①）；
        # v6 = v5 + **表层语法声明** `grammar`（`docs/188` §2）；
        # v7 = v6 + **边界操作计数** `boundary`（`docs/205` R5）: 一份单元越过语言保证的
        # 那些调用点有几个。**与 `guards` 同级同形**（一个自描述的对象），理由也一样 ——
        # 审计要能**不读源码**就回答"这个单元的信任边界有多大"。
        #
        # ⚠ **v6 挂在 v7 之前从没被主编译器发过**：`grammar` 原先只有 `tools/potato_from.py`
        # 发（那一档的产出方是它）。加 `boundary` 时才发现 —— v7 让 v6 的 `grammar` 一起
        # 变成必填, 而这里没发它, 编译器的**自检当场就红**。所以这一版把 v6 也接了上来:
        # 前门早就知道答案（`FrontUnit.grammar`），只是没人把它带进来。
        # v8 = v7 + **回收档** `gc`（`docs/175` §3.4）：`gc_manual` / `gc_auto`。
        # v9 = v8 + **运行期** `runtime`（`docs/175` §3.6）：`runtime` / `no_runtime`。
        # 与 `mode` 同级同形 —— 一个字符串取值、**必填**、只有根单元能定，所以
        # "这个产物是在哪一档下编的"是**不读源码可判**的。
        # v10 = v9 + **GC 的组成** `gc_ladder`（`docs/210` §3 / §5）：四层梯各领走几个
        # `alloc` 站点。**与 `boundary` 同级同形**（一个自描述的对象 + 一条自洽的和）——
        # 于是"这份程序的 GC 由哪几层组成"是**不读源码可判**的（这正是 `docs/210` §3 那句
        # "GC 的组成是一个不读源码可判的数"）。
        # v11 = v10 + **对外端口** `port`（`docs/222` §4）：`sealed` / `hosted`。
        # v12 = v11 + **面的组成** `surfaces`（`docs/224`）：机调用站点按面分一分
        # （`net`/`file`/`mem`/`proc`/`other`）。与 `gc_ladder` 同形，但多一条**交叉**：
        # `total_sites` 必然等于 `boundary.syscalls`。
        # v13 = v12 + **执行模型** `vm`（`docs/231`）：`vm` / `no_vm`。与 `mode`/`gc`/
        # `runtime`/`port` 同级同形 —— 一个字符串取值、**必填**、只有根单元能定，所以
        # "这份产物是给 VM 的还是原生的"是**不读源码可判**的。
        # 渠道闸 2026-10-17 放开（`docs/231` 页首）：发行版也收 `choose vm`，发的对象里
        # `vm` 如实抄源码那一格（不写仍是 `no_vm`）。
        # v14 = v13 + **联网站点的宽度组成** `net_ladder`（`docs/237`）：四档各领走几个站点。
        # 与 `gc_ladder` 同形，多一条交叉：`total_net` 必须等于 `surfaces.net`。
        # v16 = v15 + **LSPE 台账** `lspe`（`docs/262`）：审计状态 + 站点/义务计数 +
        # 地板明细 + 不变量。它是**另一个字段**，按 `gc_ladder` 的先例单独升一版。
        # v18 = v17 + **七级的运行期预算** `lms_budgets`（`docs/253` §11.2.1，#1023）：
        # 每一级是 `none` / `instructions` / `state` / `outside`。于是
        # "这份产物承诺没有运行期"是**不读源码可判**的 —— 不是靠七级实现碰巧都轻。
        # v19 = v18 + `gc_ladder` 的第五格 `l0_5`（`docs/210` §2.10）：函数级栈区接走的
        # 站点。加一格会让 v10–v18 的四数和失效，所以**必须升版**而不是改旧格
        # （`docs/147` 的台阶只往上加）。
        # v20 = v19 + **系统索引** `systems`（`docs/147` §5.4 / #1022）：六个系统各一条
        # `{state, detail, cost}`，`detail` **指向**已有的明细字段、不复制数字。
        # 于是"这份产物有哪些系统、各自的状态与成本"是**一次查表**读完的。
        # v22 = v21 + **生命周期档** `lifetime`（`docs/299`）：`lifetime_no` /
        # `lifetime_auto` / `lifetime_manual`。与 `gc` / `lms` 同级同形、**必填**，
        # 于是"这份产物有没有静态借用证明"是**不读源码可判的**。
        # v24 = v23 + **第五维改名**（用户 2026-11-21）：`vm` → `lvm`，取值
        # `lvm` / `no_lvm`；键序不变（仍在 `port` 之后）。旧版对象按旧拼写回放。
        "potato": "v24",
        "unit": mod.name,
        "language": "loment",
        # **表层语法**（`docs/188` §2）—— 与 `language` 分工不同, 别混:
        # `language` 说"这份东西**是**什么"（用别的写法写的, **它仍然是 `loment`**）,
        # `grammar` 说"用什么**写法**写的"。原生写法（含 `rust` 拼法、含没写声明）
        # 一律是 `loment`。
        "grammar": getattr(mod, "grammar", "loment"),
        # 整个程序的运行模式 (docs/143 §3.2)。**默认 std** —— 没写 `choose` 就是它,
        # 所以对象里永远是显式的两值之一, 不存在"缺这项"的形态。
        # 一个编译单元产出一个对象 (deps 走 `imports`), 所以这里没有"依赖的模式"
        # 那种歧义: 根单元自己声明的那一个就是它。
        "mode": mod.chooses.get("mode", CORE_DEFAULTS["mode"]),
        # **回收档**（`docs/175` §3.4）：`gc_manual` / `gc_auto`。与 `mode` 同一条纪律 ——
        # **必填**（删掉它校验器必须红），所以"这个产物放弃了确定性没有"是**可判**的。
        "gc": mod.chooses.get("gc", CORE_DEFAULTS["gc"]),
        # **运行期在不在**（`docs/175` §3.6）。取值只说"有没有"、不说"里面装了什么"——
        # 装的东西会随年份长（今天是收集器，明天可能是线程、宿主服务），钉进值名里
        # 就等于两年后加一项能力要回头改这一维的定义。
        "runtime": mod.chooses.get("runtime", CORE_DEFAULTS["runtime"]),
        # **对外端口在不在**（`docs/222` §4）：`sealed` / `hosted`。与上面三维同一条纪律 ——
        # **必填**，所以"这份产物通不通着世界"是**不读源码可判的**，而不是"看源码里有没有
        # `choose hosted`"。这正是 `docs/219` §7 那句"测量强于声明"在这一维的落法。
        "port": mod.chooses.get("port", CORE_DEFAULTS["port"]),
        # **执行模型**（`docs/231`，v24 起叫 `lvm`）：`lvm` / `no_lvm`。与上面四维同一条
        # 纪律 —— **必填**，所以"这份产物是给 LVM 的还是原生的"是**不读源码可判的**
        # （`docs/229` §4.1 那处空白的第一格）。发行版里也如实抄（渠道闸 2026-10-17 放开）。
        # **它今天不承诺性能**：`choose lvm` 的产物与 `no_lvm` **逐字节相同**
        # （这一维是声明，引擎是另一个读者）。
        "lvm": _dims["lvm"],
        # **内存安全档**（`docs/253` §11.3，用户 2026-10-15 定第六维）。
        # 与 `gc` **正交** —— 同一张图上相反的两个方向（`docs/210` §6.2）。同一条纪律：
        # **必填**，于是"这份产物在哪一档上"是**不读源码可判的**。
        # ⚠ 取值是**档名**，不是"开没开"：`lms_full` 是默认，**写了档是降级**。
        "lms": mod.chooses.get("lms", CORE_DEFAULTS["lms"]),
        # **实际开着哪几级**（v17）。档名说"想要哪一档"，显式开关可以覆盖它 ——
        # 于是两者**可以不一致**，而这一格记的是**最后**的结果。
        # 这也是 `docs/253` §9 判据 9/11 唯一能"不读源码可判"的落点。
        "lms_levels": _lms_levels,
        # **七级的运行期预算**（v18，#1023）。键序与 `LMS_TOGGLES` 同一张；值是上面
        # 那张表的四个取值之一。产物里带着它，读者不必知道"今天的实现碰巧没有表"。
        "lms_budgets": {_n: LMS_LEVEL_BUDGETS[_n] for _n in LMS_TOGGLES},
        # **安全审计**（`docs/262`，用户 2026-10-18 定第七维）：台账是 LSPE 的第四件。
        # 计数、`per_kind`、不变量与 `lspe_close_admin` 的归零都在 `lspe/ledger.py`；
        # 编译器只把这个映射写进产物。
        "lspe": lspe.public(_lspe_ledger),
        # **生命周期档**（v22，`docs/299`，用户 2026-11-08 定第八维）。与 `gc` / `lms`
        # 同级同形：**必填**，于是"这份产物有没有静态借用证明、以及要不要手写区域标记"
        # 是**不读源码可判的**。默认值随版次走（`core_default`）—— 2026.3 起
        # `lifetime_auto`，旧版次 `lifetime_no`。
        "lifetime": _dims["lifetime"],
        # **间接分派**（v23，`docs/348`，用户 2026-11-12 定第九维）：`no_fp` / `fp`。
        # 与 `gc` / `lifetime` 同级同形：**必填**，于是"这份产物里有没有间接调用边"
        # 是**不读源码可判的** —— 而它正是 `docs/208` §4 那条静态调用图前提的边界：
        # `no_fp` 只含直接调用边，`fp` 的图里有间接边，那一族主张在这一档不能用。
        "fp": _dims["fp"],
        # **系统索引**（v20，`docs/147` §5.4 / #1022）。六个系统各一条，次序写死；
        # `state` 与顶层字段（`lspe` 取台账自己的 `state`）、`detail` 与明细字段名、
        # `cost` 与明细的总数**逐条相同** —— 校验器不读源码也判得了它们打架。
        # 没有明细字段的三个（`runtime` / `port` / `lvm`）detail/cost 是 `null`。
        "systems": {
            _sk: {
                "state": (_lspe_ledger["state"] if _sk == "lspe"
                          else mod.chooses.get(_sk, CORE_DEFAULTS[_sk])),
                "detail": _potato.SYSTEM_DETAIL.get(_sk),
                "cost": (None if _sk not in _potato.SYSTEM_DETAIL else {
                    _potato.SYSTEM_COST_KEY[_sk]: (
                        _gc_ladder["total_sites"] if _sk == "gc"
                        else sum(1 for _v in _lms_levels.values() if _v)
                        if _sk == "lms" else _lspe_ledger["sites"])}),
            }
            for _sk in _potato.SYSTEM_KEYS_V24
        },
        # 开关取值 (用户 2026-09-17: **"开关的取值是要进 Potato 的"**, docs/182 §1)。
        # **永远是显式的数组**（可为空）—— 与 `mode` 同一条纪律: 不存在"缺这项"的形态,
        # 所以"这台机器上这个开关开没开"是**可回放**的, 不是"看当时的源码猜"。
        # **按名字排序**(见 `SwitchTable.dump`) —— 确定性是判据。
        "switches": (mod.switches.dump() if mod.switches is not None else []),
        "dialects": (getattr(mod, "dialects", None) or []),
        # 外部代码块（`docs/185` S1）：语言名 + 正文原文。**按源里的顺序**（序列，
        # 与 `dialects` 那个集合不同）。正文是 `{` 与 `}` 之间的原始字节。
        "bodies": [{"lang": b.lang, "body": b.body} for b in mod.ext_blocks],
        "imports": [d.name for d in (deps or [])],
        "capabilities": [
            {
                "name": c.name,
                # 无界侧在形式对象里用 0 / 4294967295 表示（schema 要求 lo <= hi）。
                "domain": {"space": c.space,
                           "lo": 0 if c.lo_inf else c.lo,
                           "hi": 4294967295 if c.hi_inf else c.hi},
                "revocable": c.revocable,
                # **只在非默认时加键**：旧程序的 Potato 产物逐字节不变。
                **({"shape": {"lo_inf": c.lo_inf, "hi_inf": c.hi_inf}}
                   if (c.lo_inf or c.hi_inf) else {}),
                **({"law": c.kind, "param": c.param} if c.kind != "regular" else {}),
            }
            for c in all_caps
        ],
        "functions": [
            {
                "name": f.name,
                "params": [{"name": p.name, "type": p.type} for p in f.params],
                "ret": f.ret,
            }
            for f in mod.funcs
        ],
        "layouts": layouts,
        "consts": [{"name": c.name, "type": c.type, "value": c.value} for c in mod.consts],
        "enums": [
            {
                "name": e.name,
                "variants": list(e.variants),
                **({"payloads": dict(e.payloads)} if e.payloads else {}),
            }
            for e in mod.enums
        ],
        "types": [
            {"name": s.name, "fields": [{"name": fn, "type": ft} for fn, ft in s.fields]}
            for s in mod.structs
        ],
        "traits": _raw_traits,
        "impls": _raw_impls,
        "generics": generics,
        "instances": instances,
        "guards": _count_guards(mod),
        "boundary": _count_boundary(mod, names=_names),
        # **GC 的组成**（`docs/210` §3/§5, v10）—— 在 `raw_mod`（单态化之前）上数，理由
        # 见 `_count_gc_ladder`：自举侧看到的是**源 token**，只有单态化前那份视图与它对齐。
        "gc_ladder": _gc_ladder,
        # **GC 的时间控制**（v21，`docs/309`）：`lgc` 的暂停/恢复/窗口计数，外加
        # `manual_collector` —— 手动档下用了 `lgc` 就会带收集器，这条让例外可判。
        "gc_control": _count_gc_control(mod, lgc=_lgc),
        # **面的组成**（`docs/222`, v11）—— 与 `boundary` **同一个视图**（`mod`），
        # 因为那条交叉不变量（`total_sites == boundary.syscalls`）要求两处数的是同一批站点。
        "surfaces": _count_surfaces(mod, sites=_sites),
        # **联网站点的宽度组成**（`docs/237`, v14）—— 与 `surfaces` 同一个视图、**同一遍
        # 遍历**：那条交叉不变量（`total_net == surfaces.net`）要求两处数的是同一批站点。
        "net_ladder": _count_net_ladder(mod, sites=_sites),
        "excluded": list(mod.excluded),
    }
    text = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
    # M46: 编译器强制导出 —— 形式对象必须通过独立校验器, 否则编译失败。
    import potato as _potato
    errs = _potato.validate(doc)
    if errs:
        raise LomError(1, 1, "形式对象自检失败 (Potato v2): " + "; ".join(errs[:5]))
    return text


#: **自动回收**（`choose gc_auto`）那一段运行期 —— 与 `_IR_HEAP` **分开一段**，
#: 因为它只在 `gc_auto` 档追加，于是另外两档的产物**逐字节不变**（`docs/175` §3.4 之一）。
#:
#: 三条设计，每条对着市面自动 GC 的一个优点（"优点的集合"该抄哪几条、不抄哪几条，
#: 逐条写在 `docs/210` §2.4；**沉默不是理由**）：
#:
#: * **精确根**：根不是"把整个栈当字节扫"猜出来的，而是**编译器发的槽表** ——
#:   `@__loment_roots` 里存的是**槽的地址**，值在槽里。类型静态 ⇒ 编译器知道哪些
#:   局部/形参里有指针（`ptr`、`str`（`{ptr,i64}`，第一格是指针）、切片（同形）；
#:   struct 与枚举的字段在本后端**只装标量**，所以不必递归进聚合）。代价是每个
#:   "持有指针的函数"在入口 push、在每个 `return` 前 pop。
#: * **标记-清扫**（不搬移）：块无类型（`alloc(N)`），所以块内**保守**扫 ——
#:   每个 8 字节字当候选指针；**根是精确的**。
#: * **标记位另开一张表**（`@__loment_mark`，**位图**：每 8 字节一位 ⇒ **arena / 64 字节**）。
#:   索引仍是「块头偏移 `>> 3`」（那给出**位号**），字节下标再 `>> 3`、掩码取低三位 ——
#:   所以 **arena 的大小只体现在表的行数上**，口径不变（`docs/228` §1 第四行那个要害）。
#:   以前是"每 8 字节一个 `i32`"（arena / 2 字节），1 MiB 的 arena 要带 512 KiB 的 `.bss`
#:   —— `docs/231` 把它换成位图（1 MiB ⇒ 16 KiB）。
#:   曾经想借块头的 `next` 那一格（分配出去的块 `next` 恒为 0），**实测踩坑**：清标记那一趟
#:   会把空闲链表的 `next` 全抹掉 —— 链断了，`free` 过的块再也取不回来。
#: * **四趟遍历一律从偏移 8 起**：`@__loment_off` 的初值就是 8，偏移 0..7 不是块。
#:   从 0 起会读到 `size = 0`，而 `i += 0` 是个**死循环**（实测：那次的探针直接超时）。
#: * **清扫前先清空 `@__loment_freehead`**：不然"本来就在链上的块"会被再 `free` 一次
#:   （双重插入，链就毁了）。
#:
#: 触发：编译器在**每个 `alloc` 调用点**先喊一声 `@__loment_maybe_collect(请求字节数)`，
#: 它按**累计请求量**记 —— 过了 32 KiB 就收一次并清零。**不是按前沿**：前沿在有活块的
#: 时候根本不会回落（`free` 只在"释放的块顶到前沿"时退），按它判会让每次分配都收一次
#: （实测：40000 次循环跑成超时）。按分配量记是 O(1)、可预期，也是主流那几家的做法。
#: **根表那两个全局** —— 与收集器**分开一段**：`gc_any`（`gc_auto` / `gc_auto_alpha`）档
#: 只要函数里有指针槽就往根表写（`roots_push`），而**根表定义在收集器那一段里** ——
#: 一份"有根没堆"的单元（典型的：alpha 把 `alloc` 全 L0 提走、只剩下指针局部）会发出
#: **引用未定义全局**的产物（实测：`gc_auto` 只带一个 `fn f(p: ptr)` 也会）。所以根表
#: **跟着 `gc_any` 发**，收集器**跟着堆发** —— 两件事不再绑死。
# ---------------------------------------------------------------- LMS 第 3 级入口 A
#
# `docs/253` §5.3 的**入口 A**（内存用尽）：「`alloc` 真的分配不出时，**先试着拉回**，
# 拉不回来才死」。今天 `_IR_HEAP` 的 `boom` 是**直接 `abort`** —— 那是"运行期灾难"；
# 本文要的是"**先收一次再试**"。
#
# **为什么是变换、不是另抄一份**：那 200 行分配器在两处实现里必须同源。`hosted` 那一份
# 就是这么来的（`_arena_indirect`，见 `_IR_GC_HOSTED`）—— 手抄必漂。
# 三处**局部**改写，每一处都先 `assert` 命中：改不动就**当场炸**，不静默漂。
def _heap_with_lms_rescue(text: str, ctl: bool = False) -> str:
    lines = text.split("\n")
    i = next(k for k, l in enumerate(lines)
             if l.startswith("define internal ptr @__loment_alloc"))
    j = next(k for k in range(i + 1, len(lines)) if lines[k] == "}")
    body = lines[i:j + 1]
    # (0) 重试标记是**本帧的一个 alloca**，不是全局（2026-10-18，LMS 0.1.5.1）：
    #   * `docs/253` §13.2 那条约束 —— **默认档不许带 `@__loment_` 符号** ——
    #     在默认 = 满档之后就成了这一级的硬边界；全局标记会让每一个 `gc_auto`
    #     产物的默认 IR 里多出一个符号，`lomentc_test` 那条"默认档一点痕迹都没有"
    #     就当场反了；
    #   * 顺带修掉一个真缺陷：全局标记在**重入**时串味（一次 alloc 期间的收集器
    #     回调里再 alloc，第二次会白拿一次重试）。alloca 是每帧一份，天然不串。
    k = body.index("entry:")
    body[k + 1:k + 1] = ["  %lmsretry = alloca i1", "  store i1 false, ptr %lmsretry"]
    # (1) `floop` 的两个 phi 各加一条入边（从 `rescue` 回来）。**只改这一个函数体**
    # —— 同一个文件里的 `__loment_free` 也有一个同名形状的 phi 循环，碰不得。
    k = body.index("floop:")
    assert body[k + 1] == "  %cur = phi i32 [ %head, %entry ], [ %nxt, %fnext ]"
    assert body[k + 2] == "  %prev = phi i32 [ 0, %entry ], [ %cur, %fnext ]"
    body[k + 1] = "  %cur = phi i32 [ %head, %entry ], [ %nxt, %fnext ], [ %head2, %rescue ]"
    body[k + 2] = "  %prev = phi i32 [ 0, %entry ], [ %cur, %fnext ], [ 0, %rescue ]"
    # (2) `boom` 不再直接 abort。**只许重来一次** —— 否则一份没有垃圾的程序会
    # 收了又收、永远出不去。
    k = body.index("boom:")
    assert body[k + 1] == "  call void @__loment_abort()"
    assert body[k + 2] == "  unreachable"
    head = [
        "  ; ---- LMS 第 3 级入口 A（docs/253 §5.3）：先拉回，拉不回来才死 ----",
        "  %lmsdone = load i1, ptr %lmsretry",
        "  br i1 %lmsdone, label %dead, label %rescue",
        "rescue:",
    ]
    collect = ("  call void @__loment_collect_now()" if ctl
               else "  call void @__loment_collect()")
    body[k + 1:k + 3] = head + [
        "  store i1 true, ptr %lmsretry",
        collect,
        "  %head2 = load i32, ptr @__loment_freehead",
        "  br label %floop",
        "dead:",
        "  call void @__loment_abort()",
        "  unreachable",
    ]
    # (3) **每一条成功返回**前清掉重试标记（`_IR_HEAP` 两条、`_IR_HEAP_HOSTED` 三条）。
    # 不清的话，"这一次"用掉的那一次重试会留给下一次分配 —— 那是**假的能力**。
    idx = [k for k, l in enumerate(body) if l.startswith("  ret ptr ")]
    assert len(idx) >= 2, idx
    for k in reversed(idx):
        body.insert(k, "  store i1 false, ptr %lmsretry")
    return "\n".join(lines[:i] + body + lines[j + 1:])


_IR_HEAP_LMS = _heap_with_lms_rescue(_IR_HEAP)
_IR_HEAP_LMS_CTL = _heap_with_lms_rescue(_IR_HEAP, ctl=True)
_IR_HEAP_LMS_HOSTED = _heap_with_lms_rescue(_IR_HEAP_HOSTED)
_IR_HEAP_LMS_HOSTED_CTL = _heap_with_lms_rescue(_IR_HEAP_HOSTED, ctl=True)
#: **`extern fn` 那一份也要救**（`docs/253` §5.3）。`_ffi_grown` 只是"**不是** alpha"，
#: 所以它可以与 `gc_auto` 同时成立 —— 那一档下产物里有收集器，第 3 级入口 A 就有东西
#: 可拉。漏掉这一份，`extern fn` + `gc_auto` + `lms_open` 会**静默没有**先拉回这一步。
_IR_HEAP_LMS_FFI = _heap_with_lms_rescue(_IR_HEAP_FFI)
_IR_HEAP_LMS_FFI_CTL = _heap_with_lms_rescue(_IR_HEAP_FFI, ctl=True)

_IR_ROOTS = '''; ---- 自动回收（`choose gc_auto`）---------------------------------------------------
@__loment_roots = internal global [1024 x i64] zeroinitializer
@__loment_rootn = internal global i32 0
; **栈区表**：L0 提升的缓冲（和 L0.5 的栈区）整块登记成「起点 + 字数」一条，而不是每个
; 8 字节字占一格根表 —— 后者让一块 8 KiB 的缓冲就把 1024 格根表占满（#1655）。
@__loment_regions = internal global [256 x i64] zeroinitializer
@__loment_regionl = internal global [256 x i64] zeroinitializer
@__loment_regionn = internal global i32 0'''

_IR_GC_SHARED = '''@__loment_gcbytes = internal global i32 0
@__loment_mark = internal global [1024 x i8] zeroinitializer

; **四个遍历一律从偏移 8 起** —— `@__loment_off` 的初值就是 8，偏移 0..7 不是块
; （分配器那句注释：偏移 0 永远不是块）。从 0 起会读到 size=0，`i += 0` 就是死循环
; —— 实测：那次 40000 圈的探针直接跑到超时，成因就在这一行。
define internal i32 @__loment_markp(i32 %p) {
entry:
  %o0 = load i32, ptr @__loment_off
  %lo = icmp ult i32 %p, 8
  %hi = icmp uge i32 %p, %o0
  %bad = or i1 %lo, %hi
  br i1 %bad, label %no, label %scan
scan:
  %i = phi i32 [ 8, %entry ], [ %ex, %cont ]
  %o1 = load i32, ptr @__loment_off
  %done = icmp uge i32 %i, %o1
  br i1 %done, label %no, label %blk
blk:
  %szp = getelementptr [65536 x i8], ptr @__loment_heap, i32 0, i32 %i
  %sz = load i32, ptr %szp
  %ex = add i32 %i, %sz
  %ge = icmp uge i32 %p, %i
  %lt = icmp ult i32 %p, %ex
  %hit = and i1 %ge, %lt
  br i1 %hit, label %found, label %cont
cont:
  br label %scan
found:
  %midx = lshr i32 %i, 3
  %mby = lshr i32 %midx, 3
  %mp = getelementptr [1024 x i8], ptr @__loment_mark, i32 0, i32 %mby
  %mcur = load i8, ptr %mp
  %mbit = and i32 %midx, 7
  %msh = shl i32 1, %mbit
  %mmsk = trunc i32 %msh to i8
  %mold = and i8 %mcur, %mmsk
  %was = icmp ne i8 %mold, 0
  %mnew = or i8 %mcur, %mmsk
  store i8 %mnew, ptr %mp
  br i1 %was, label %no, label %yes
yes:
  ret i32 1
no:
  ret i32 0
}

; **根那一趟单独成函数** —— 分代那一档的「小回收」要**同一趟**（§2.7），抽出来比复制一份好。
; 代价是 `gc_auto` 的产物里这一段从内联变成一次调用；两个实现同时变，逐字节判据照旧守着。
define internal void @__loment_markroots() {
entry:
  br label %rl
rl:
  %rk = phi i32 [ 0, %entry ], [ %rk2, %rlc ]
  %rn = load i32, ptr @__loment_rootn
  %rd = icmp uge i32 %rk, %rn
  br i1 %rd, label %done, label %rb
rb:
  %rs = getelementptr [1024 x i64], ptr @__loment_roots, i32 0, i32 %rk
  %rsv = load i64, ptr %rs
  %rsp = inttoptr i64 %rsv to ptr
  %rval = load i64, ptr %rsp
  %rbase = ptrtoint ptr @__loment_heap to i64
  %rdo = sub i64 %rval, %rbase
  %rin = icmp ult i64 %rdo, 65536
  br i1 %rin, label %rmk, label %rlc
rmk:
  %rd32 = trunc i64 %rdo to i32
  %rr = call i32 @__loment_markp(i32 %rd32)
  br label %rlc
rlc:
  %rk2 = add i32 %rk, 1
  br label %rl
done:
  br label %gl
; **栈区那一趟**：一块 L0 缓冲（L0.5 的栈区同理）在根表里只占**一条**（起点 + 字数），
; 扫的时候逐字读、口径与根表那一趟完全相同 —— 一个字看着像堆内地址就去标记它。
gl:
  %gi = phi i32 [ 0, %done ], [ %gi2, %glc ]
  %gn = load i32, ptr @__loment_regionn
  %gd = icmp uge i32 %gi, %gn
  br i1 %gd, label %wend, label %gb
gb:
  %gs = getelementptr [256 x i64], ptr @__loment_regions, i32 0, i32 %gi
  %gsv = load i64, ptr %gs
  %glp = getelementptr [256 x i64], ptr @__loment_regionl, i32 0, i32 %gi
  %gln = load i64, ptr %glp
  br label %wl
wl:
  %wi = phi i64 [ 0, %gb ], [ %wi2, %wlc ]
  %wd = icmp uge i64 %wi, %gln
  br i1 %wd, label %glc, label %wb
wb:
  %wo = shl i64 %wi, 3
  %wa = add i64 %gsv, %wo
  %wp = inttoptr i64 %wa to ptr
  %wv = load i64, ptr %wp
  %wbase = ptrtoint ptr @__loment_heap to i64
  %wdo = sub i64 %wv, %wbase
  %win = icmp ult i64 %wdo, 65536
  br i1 %win, label %wmk, label %wlc
wmk:
  %wd32 = trunc i64 %wdo to i32
  %wr = call i32 @__loment_markp(i32 %wd32)
  br label %wlc
wlc:
  %wi2 = add i64 %wi, 1
  br label %wl
glc:
  %gi2 = add i32 %gi, 1
  br label %gl
wend:
  ret void
}

; **传播**：从 `%from` 起扫块，把块里**长得像堆内地址**的字递归标记上，直到不动点。
; 起点参数化是给分代那一档用的（小回收只扫年轻代）—— 全量那一趟传 8。
;
; **块内精确**（`docs/210` §2.9）：借出块头上那个字**就是掩码本身** —— 精确站点写
; `-(mask + 2)`，保守（以及空闲块）留在 `-1`。于是这里算出来：`1` ⇒ **整块扫**
; （也就是这一层加进来之前的行为），`≥ 2` ⇒ 掩码 = 那个数减 2，**只扫置了位的那些字**
; （位 0 = 载荷第一个 8 字节）。掩码由编译器在**分配站点**上推出来，规则与 L0/L1/L2 同一条
; 纪律（非逃逸 + 直接定偏移写，见 §2.9）。
; **没有槽表**：早先的稿子把掩码放在一张 per-program 的表里、头上只存下标 —— 那是多余的，
; 掩码本来就是**每个站点一个常数**，头上那个字有 32 位，装得下（`_SLOT_WORDS` 因此是 30）。
; 少一张表就少一处两套实现要同时改的东西。
; **空闲块一律保守**：`next ≥ 0` 说明它挂在空闲链表上（或 0 = 链尾）。那种块本来不该被扫，
; 但既然有指针指进来了就照老样子扫一遍 —— **宁可多留，不可漏**。
define internal void @__loment_propagate(i32 %from) {
entry:
  br label %pl
pl:
  %ch = phi i32 [ 1, %entry ], [ %acc, %pw ]
  %zero = icmp eq i32 %ch, 0
  br i1 %zero, label %done, label %pw
pw:
  %wi = phi i32 [ %from, %pl ], [ %we, %wlc ]
  %acc = phi i32 [ 0, %pl ], [ %acc2, %wlc ]
  %wo = load i32, ptr @__loment_off
  %wd = icmp uge i32 %wi, %wo
  br i1 %wd, label %pl, label %wb
wb:
  %wp = getelementptr [65536 x i8], ptr @__loment_heap, i32 0, i32 %wi
  %wsz = load i32, ptr %wp
  %widx = lshr i32 %wi, 3
  %wby = lshr i32 %widx, 3
  %wmp = getelementptr [1024 x i8], ptr @__loment_mark, i32 0, i32 %wby
  %wmk = load i8, ptr %wmp
  %wbit = and i32 %widx, 7
  %wsh = shl i32 1, %wbit
  %wmsk = trunc i32 %wsh to i8
  %wold = and i8 %wmk, %wmsk
  %wsm = icmp ne i8 %wold, 0
  br i1 %wsm, label %ws, label %wn2
ws:
  %wsstart = add i32 %wi, 8
  %wsend = add i32 %wi, %wsz
  %w4 = add i32 %wi, 4
  %w4p = getelementptr [65536 x i8], ptr @__loment_heap, i32 0, i32 %w4
  %wnx = load i32, ptr %w4p
  %wlv = icmp slt i32 %wnx, 0
  br i1 %wlv, label %wk, label %wall
wk:
  %wneg = sub i32 0, %wnx
  %wz0 = icmp ule i32 %wneg, 1
  br i1 %wz0, label %wall, label %wm
wm:
  %wsub = sub i32 %wneg, 2
  %wm64 = zext i32 %wsub to i64
  br label %wl0
wall:
  br label %wl0
wl0:
  %wmask = phi i64 [ -1, %wall ], [ %wm64, %wm ]
  br label %wl
wl:
  %wj = phi i32 [ %wsstart, %wl0 ], [ %wj2, %wlc2 ]
  %wacc = phi i32 [ %acc, %wl0 ], [ %wacc2, %wlc2 ]
  %wjd = icmp uge i32 %wj, %wsend
  br i1 %wjd, label %wn, label %wx
wx:
  %wdif = sub i32 %wj, %wsstart
  %wshr = lshr i32 %wdif, 3
  %wsh64 = zext i32 %wshr to i64
  %wone = shl i64 1, %wsh64
  %wbs = and i64 %wmask, %wone
  %wnzs = icmp ne i64 %wbs, 0
  br i1 %wnzs, label %wscan, label %wlc2
wscan:
  %wjp = getelementptr [65536 x i8], ptr @__loment_heap, i32 0, i32 %wj
  %wv = load i64, ptr %wjp
  %wb2 = ptrtoint ptr @__loment_heap to i64
  %wdo = sub i64 %wv, %wb2
  %win = icmp ult i64 %wdo, 65536
  br i1 %win, label %wmk2, label %wlc2
wmk2:
  %wd32 = trunc i64 %wdo to i32
  %wr = call i32 @__loment_markp(i32 %wd32)
  ; **累加器只增不减**（`#1444`）：`markp` 对**已标记**的块回 0，直接把它当这一趟的结果
  ; 会把同一趟里先前找到的新标记**抹掉** —— 于是「这一趟没有新东西」误报，不动点提前停，
  ; 更深的可达链被当成垃圾扫掉（use-after-free）。
  %wacc3 = or i32 %wacc, %wr
  br label %wlc2
wlc2:
  %wacc2 = phi i32 [ %wacc, %wx ], [ %wacc, %wscan ], [ %wacc3, %wmk2 ]
  %wj2 = add i32 %wj, 8
  br label %wl
wn:
  %wex = add i32 %wi, %wsz
  br label %wlc
wn2:
  %wey = add i32 %wi, %wsz
  br label %wlc
wlc:
  %we = phi i32 [ %wex, %wn ], [ %wey, %wn2 ]
  %acc2 = phi i32 [ %wacc, %wn ], [ %acc, %wn2 ]
  br label %pw
done:
  ret void
}

; **清扫**：从 `%from` 起把没标记的块**交回分配器**。**起点参数化**同 `propagate`
; （小回收只清扫年轻代）。
; **这里不重置空闲链表**（`@__loment_freehead`）—— 全量那一趟由**调用方**在进这里之前重置。
; 理由见 `__loment_collect` 里那段：重置是「防止同一块被挂两次」的手段，而**小回收不能重置**
; —— 老年代里那些**已经挂在链上的空闲块**不属于这次清扫的范围，重置一次就把它们从链上
; 丢了（不是不安全，是白漏内存）。
define internal void @__loment_sweep(i32 %from) {
entry:
  br label %sl
sl:
  %si = phi i32 [ %from, %entry ], [ %sex, %slc ]
  %so = load i32, ptr @__loment_off
  %sd = icmp uge i32 %si, %so
  br i1 %sd, label %done, label %sb
sb:
  %sszp = getelementptr [65536 x i8], ptr @__loment_heap, i32 0, i32 %si
  %ssz = load i32, ptr %sszp
  %sidx = lshr i32 %si, 3
  %sby = lshr i32 %sidx, 3
  %smp = getelementptr [1024 x i8], ptr @__loment_mark, i32 0, i32 %sby
  %smk = load i8, ptr %smp
  %sbit = and i32 %sidx, 7
  %ssh = shl i32 1, %sbit
  %smsk = trunc i32 %ssh to i8
  %sold = and i8 %smk, %smsk
  %smsm = icmp ne i8 %sold, 0
  br i1 %smsm, label %keep, label %kill
keep:
  br label %slc
kill:
  ; **这里的「清标记」什么都不做**（曾经写的是 `store i32 0, ptr %smp`）—— 那不是清一格，
  ; 是**越界清**：`%smp` 指向位图里的**一格字节**（`@__loment_mark` 每 8 字节堆一位），
  ; `store i32` 一次抹掉 **4 格 = 256 字节堆里的全部块**；就算写成 `store i8 0`，也照样
  ; 抹掉同一 64 字节里另外 7 个块的位。被顺带抹掉的块**可能是活的**，而**分代那一档的
  ; 旧块标记一旦被抹就再也标不回来**（`propagate` 只从 `oldtop` 起走，整个老年代不扫）
  ; —— 于是它们在同一趟清扫里被当垃圾交回分配器，程序随后读到的是复用后的字节。
  ; 而清零**本来就不需要**：走到这一格的**前提**就是「这一位是 0」（`%smsm` 为假）。
  ; 判据：`loment_elf_test::test_sweep_*` 两条同形语料（同源只差 `choose` 档位）。
  %k8 = add i32 %si, 8
  %kp = getelementptr [65536 x i8], ptr @__loment_heap, i32 0, i32 %k8
  call void @__loment_free(ptr %kp)
  br label %slc
slc:
  %sex = add i32 %si, %ssz
  br label %sl
done:
  ret void
}

; **全量回收的四趟**：清标记 → 扫根 → 传播到定点 → 清扫，一趟不少（`docs/210` §2.4）。
define internal void @__loment_collect() {
entry:
  br label %cl
cl:
  %ci = phi i32 [ 8, %entry ], [ %cex, %clc ]
  %co = load i32, ptr @__loment_off
  %cd = icmp uge i32 %ci, %co
  br i1 %cd, label %roots, label %clb
clb:
  %cidx = lshr i32 %ci, 3
  %cby = lshr i32 %cidx, 3
  %cmp = getelementptr [1024 x i8], ptr @__loment_mark, i32 0, i32 %cby
  store i8 0, ptr %cmp
  %csp = getelementptr [65536 x i8], ptr @__loment_heap, i32 0, i32 %ci
  %csz = load i32, ptr %csp
  %cex = add i32 %ci, %csz
  br label %clc
clc:
  br label %cl
roots:
  call void @__loment_markroots()
  call void @__loment_propagate(i32 8)
  ; **清扫前**不清空**空闲链表**（`#366`）—— 原先这里有一行 `store i32 0, ptr
  ; @__loment_freehead`，理由是「本来就在链上的块会被再 free 一次（双重插入，链就毁了）」。
  ; 那条理由站在 `#164` **之前**：当时 `free` 不验所有权，谁调都往里挂。
  ; `#164` 之后 `__loment_free` 只认**借出中**的块（`next == -1`），已在链上的块**惰性返回**
  ; —— 于是重置不再防住什么，却把**当前所有空闲块**从分配器手里**永久**丢掉：
  ; 清扫撞上它们时那道守卫拒绝重挂，而清扫**不会**把它们放回去。字节还在 arena 里、
  ; 还在前沿之下，`alloc` 再也摸不到。判据见 `loment_elf_test::test_a_collection_keeps_the_free_list`。
  call void @__loment_sweep(i32 8)
  ret void
}

'''
#: `gc_auto` 的触发：**按累计请求量**记 —— 过了 32 KiB 就收一次并清零。
_IR_GC_TRIGGER_FIXED = '''define internal void @__loment_maybe_collect(i32 %sz) {
entry:
  ; **有线程活着就不收**（`FujoJTOP/loment#778`）：收集器今天没有 stop-the-world
  ; 协议 —— 它会去扫别的线程的根槽，而那要求全世界的 mutator 都停在安全点上。
  ; 本版把这一条**换成推迟**：`@__loment_rt_threads` 是「这台进程起过线程」的标志
  ; （`thread_spawn` 的调用点在 `clone` 之前把它置 1），非零时直接返回。于是收集只在
  ; 起过线程之前发生 —— 不需要停任何人，也就不会与任何人交错。
  %lv = load i32, ptr @__loment_rt_threads
  %defer = icmp ne i32 %lv, 0
  br i1 %defer, label %out, label %count
count:
  ; **时钟 = 分配器真正吃掉多少字节**（`__loment_alloc` 自己那两行 `(sz + 23) & -16`），
  ; 不是「载荷请求多少」—— 少了块头那 8 字节，小块程序的时钟就比消耗慢：8 字节载荷的
  ; 块消耗 32、时钟只走 8，慢一倍 ⇒ 计数越过阈值的那一刻，arena 已经装满了（实测：
  ; 纯拼接 3000 轮、计数 24000 < 32768，**一次都没收**，到 4096 轮 arena 满而 abort）。
  ; （16 而不是 8：载荷要 16 对齐，见 `#620` —— 这块时钟必须跟着分配器的步长走。）
  %r0 = add i32 %sz, 23
  %need = and i32 %r0, -16
  %b = load i32, ptr @__loment_gcbytes
  %b2 = add i32 %b, %need
  store i32 %b2, ptr @__loment_gcbytes
  %big = icmp ugt i32 %b2, 32768
  br i1 %big, label %go, label %out
go:
  store i32 0, ptr @__loment_gcbytes
  call void @__loment_collect()
  br label %out
out:
  ret void
}
'''

#: `gc_auto_alpha` 的**自适应**触发（`docs/210` §2.4 的"自适应策略池"那一半）—— 两处与
#: `gc_auto` **不同**，都是"让阈值跟着程序自己走"：
#:
#:   * **阈值跟着活集走**（`@__loment_thresh`）：每收一次，量出**活集字节数**（清扫后标记还在，
#:     扫一遍把标记块的 size 加总），把下次的触发阈值设成 `活集 × 2`（下限 32 KiB）。活集小
#:     ⇒ 收得勤而便宜；活集大 ⇒ 收得稀，让 arena 装得下。
#:   * **空间触发**（前沿 + 本次 + 头 > 65536 − 余量）：分配快把 arena 填满时**也收一次**。
#:     这一条正对着 `gc_auto` 那条明写的上限 —— 固定 32 KiB 触发时，"活集 + 至多 32 KiB 垃圾
#:     ≤ 64 KiB"，所以**活集 ≳ 32 KB 必耗尽**；空间触发把这一条抬到"活集接近整个 arena"。
#:
#: **不用 `select`**（下限那一格走分支）—— 自举镜像链接器 `lomelf` 的 `lower` 里没有 `select`。
#:
#: **再往上的一格：分代（`docs/210` §2.7）** —— 这一档的收集器**不止一种策略**：
#:
#:   * `__loment_major()` = 全量（`__loment_collect` + 把 `@__loment_oldtop` 推到前沿 + 清卡表）；
#:   * `__loment_minor()` = **只收年轻代**（地址 ≥ `@__loment_oldtop`）：清年轻代的标记、
#:     扫根、扫**脏卡**、**只传播年轻代**、**只清扫年轻代**。老年代一个字节都不扫。
#:
#: 年轻代 = **上次全量之后分配出来的那一截**。这一刀切在哪儿是**地址**，不是"对象的岁数"：
#: 分配器是 bump + 地址序空闲链表，于是"复用一块老空闲块"会落在老年代里（按地址算老）——
#: 那是**保守**的一侧（老年代不被小回收扫），不是不安全的一侧。
#:
#: **写屏障**（`__loment_wb`）是小回收能成立的前提：小回收不扫老年代，而**老块里可能存着
#: 指向年轻代的指针**（`p as u64` + `store64` 就写得出一个真指针，见 §4.2）—— 不记下来就会
#: 把活块当垃圾扫掉。所以**每一次写堆**（每个 `store8` 站点前、以及 `atomic_add` 前）落一条
#: 屏障调用：地址落在**老年代**就把它所在的 64 B **卡**置脏。小回收扫脏卡找年轻代指针，
#: 扫完清脏。卡表 1024 格 × 64 B = 整个 arena。
#:
#: **这是这一档的价钱，写明了**：屏障挂在**每一个 `store8` 站点**上（`gc_auto` 那一档**不带**，
#: 它老实做全量）。一次写一条间接调用，是这一档用"写多"换"收得少"的交换 —— 值不值要看
#: 写的次数与收的次数之比，这一版**没有量过**（§7 最后一条）。
_IR_GC_TRIGGER_ADAPT = '''@__loment_thresh = internal global i32 32768
@__loment_oldtop = internal global i32 8
@__loment_cards = internal global [1024 x i32] zeroinitializer

; **写屏障**：地址落在老年代 ⇒ 它所在的卡置脏。落在堆外（栈、只读段）或年轻代 ⇒ 什么都不做。
; 堆外那一条靠 `ptrtoint` 相减：栈地址与堆基址的差是一个**巨大的无符号数**，`ult 65536` 自然为假。
define internal void @__loment_wb(ptr %g) {
entry:
  %a64 = ptrtoint ptr %g to i64
  %b64 = ptrtoint ptr @__loment_heap to i64
  %d = sub i64 %a64, %b64
  %in = icmp ult i64 %d, 65536
  br i1 %in, label %heap, label %out
heap:
  %a = trunc i64 %d to i32
  %ge8 = icmp uge i32 %a, 8
  %ot = load i32, ptr @__loment_oldtop
  %lt = icmp ult i32 %a, %ot
  %yes = and i1 %ge8, %lt
  br i1 %yes, label %mark, label %out
mark:
  %ci = lshr i32 %a, 6
  %cp = getelementptr [1024 x i32], ptr @__loment_cards, i32 0, i32 %ci
  store i32 1, ptr %cp
  br label %out
out:
  ret void
}

; **小回收**：清标记与传播只动年轻代（地址 ≥ `@__loment_oldtop`）；清扫那一趟是整堆。五步 ——
;   ① 清**年轻代**的标记位（老年代的标记位不动：它们不参与这次清扫）；
;   ② 扫根（与全量同一趟）；
;   ③ 扫**脏卡**：老年代里被写过的那 64 B 块，逐个 8 字节窗口找落在堆里的值，标记其所在块；
;   ④ **只传播年轻代**（起点 `oldtop`）—— 年轻代内部互相指的那些；老→年轻由③兜住；
;   ⑤ **清扫整堆**（从堆底起走），**不重置空闲链表**（理由见 `__loment_sweep`）。
;      这一趟**覆盖老年代**，是有意的取舍（`docs/210` §2.7）：重置空闲链表要把整堆走一遍，
;      省下来的只是①与④那两趟（贵的正是它们）。原先这行注释写的是「只清扫年轻代」——
;      与下面对 `sweep` 的调用不符（`#1450`）。
define internal void @__loment_minor() {
entry:
  %ot = load i32, ptr @__loment_oldtop
  br label %cl
cl:
  %ci = phi i32 [ %ot, %entry ], [ %cex, %clc ]
  %co = load i32, ptr @__loment_off
  %cd = icmp uge i32 %ci, %co
  br i1 %cd, label %roots, label %clb
clb:
  ; **只清这一格自己的那一位** —— 这里曾经写 `store i8 0`（清**一整格字节**），而
  ; `@__loment_mark` 是**每 8 字节堆一位**的位图：一格字节覆盖**连续的 64 字节堆**，
  ; 里面很可能挤着 2~3 个块。本趟从 `%ot`（`oldtop`）起走，而 `oldtop` **不保证 64 字节
  ; 对齐** —— 于是第一趟就把 `oldtop` **下面**那几个**旧块**的位一起抹掉；而 `propagate`
  ; 只从 `oldtop` 起走、旧块整段不扫，抹掉就**再也标不回来** ⇒ 它们在同一趟清扫里被当
  ; 垃圾交回分配器，程序随后读到的是复用后的字节。
  ; **这一半没有最小复现**：它是读代码读出来的，改动方向是**单向**的（新写法清的是旧写法
  ; 所清位的一个子集），只会**少收**、不会多收。
  %cidx = lshr i32 %ci, 3
  %cby = lshr i32 %cidx, 3
  %cmp = getelementptr [1024 x i8], ptr @__loment_mark, i32 0, i32 %cby
  %cmk = load i8, ptr %cmp
  %cbit = and i32 %cidx, 7
  %csh = shl i32 1, %cbit
  %cmsk = trunc i32 %csh to i8
  %cclr = xor i8 %cmsk, -1
  %cnew = and i8 %cmk, %cclr
  store i8 %cnew, ptr %cmp
  %csp = getelementptr [65536 x i8], ptr @__loment_heap, i32 0, i32 %ci
  %csz = load i32, ptr %csp
  %cex = add i32 %ci, %csz
  br label %clc
clc:
  br label %cl
roots:
  call void @__loment_markroots()
  br label %cr
cr:
  %ri = phi i32 [ 0, %roots ], [ %ri2, %rc ]
  %rcd = icmp uge i32 %ri, 1024
  br i1 %rcd, label %prop, label %rcb
rcb:
  %rcp = getelementptr [1024 x i32], ptr @__loment_cards, i32 0, i32 %ri
  %rcv = load i32, ptr %rcp
  %rset = icmp eq i32 %rcv, 1
  br i1 %rset, label %cscan, label %rc
cscan:
  %rbase = ptrtoint ptr @__loment_heap to i64
  %cstart = shl i32 %ri, 6
  %cend = add i32 %cstart, 64
  br label %cs
cs:
  %sj = phi i32 [ %cstart, %cscan ], [ %sj2, %csc ]
  %sjd = icmp uge i32 %sj, %cend
  br i1 %sjd, label %cdone, label %csb
csb:
  %sp = getelementptr [65536 x i8], ptr @__loment_heap, i32 0, i32 %sj
  %sv = load i64, ptr %sp
  %sdo = sub i64 %sv, %rbase
  %sin = icmp ult i64 %sdo, 65536
  br i1 %sin, label %smk, label %csc
smk:
  %sd32 = trunc i64 %sdo to i32
  %sr = call i32 @__loment_markp(i32 %sd32)
  br label %csc
csc:
  %sj2 = add i32 %sj, 8
  br label %cs
cdone:
  store i32 0, ptr %rcp
  br label %rc
rc:
  %ri2 = add i32 %ri, 1
  br label %cr
prop:
  call void @__loment_propagate(i32 %ot)
  ; **清扫整堆，但不清空空闲链表**（`#366`，与 `__loment_collect` 同一条）。
  ; 原先这里也有那一行，理由两条（① 双重插入、② 既然重置就得能重复跑）；**两条都站在
  ; `#164` 之前**：今天 `__loment_free` 只认借出中的块，已在链上的一律**惰性返回**，
  ; 所以「同一块被挂两次」不会发生，而重置只会把那些**已经挂在链上**的空闲块
  ; （`docs/210` §2.7 自己点名的「不是不安全，是白漏内存」）永久丢掉。不做。
  call void @__loment_sweep(i32 8)
  ; **晋升**（不搬移的那一种）：这次小回收的**幸存者从此算老的** —— 把切成处推到前沿。
  ; 少了这一条，「年轻代」就永远是整个堆（`oldtop` 只有全量才动，而全量在小回收够用的
  ; 时候根本不会跑）—— 那样小回收 ≡ 全量、卡表永不生效。**实测**：少了这一条，
  ; `loment_elf_test` 那条分代判据在「拆掉卡扫描」之后照样通过（判据失去证伪力）。
  ; `off` 可能已经**退回**到 `oldtop` 之下（前沿回退），那就不动它（`max`，走分支不用 `select`）。
  %o2 = load i32, ptr @__loment_off
  %up = icmp ugt i32 %o2, %ot
  br i1 %up, label %prom, label %out
prom:
  store i32 %o2, ptr @__loment_oldtop
  br label %out
out:
  ret void
}

; **全量**：`__loment_collect` 那一套，外加「这一刀切在这儿」——把 `oldtop` 推到前沿、
; 把卡表清空（老年代整个换了一遍，旧卡不再代表任何东西）。
define internal void @__loment_major() {
entry:
  call void @__loment_collect()
  %o = load i32, ptr @__loment_off
  store i32 %o, ptr @__loment_oldtop
  br label %cc
cc:
  %i = phi i32 [ 0, %entry ], [ %i2, %ccc ]
  %cd = icmp uge i32 %i, 1024
  br i1 %cd, label %out, label %ccb
ccb:
  %cp = getelementptr [1024 x i32], ptr @__loment_cards, i32 0, i32 %i
  store i32 0, ptr %cp
  br label %ccc
ccc:
  %i2 = add i32 %i, 1
  br label %cc
out:
  ret void
}

; **策略选择**：该收的时候**先小回收**；小回收之后前沿**还是顶在装满那一档**就跟一次
; **全量**兜底 —— 于是「要么收够、要么确实装不下」，不留「收了但没用」那条路。
; **不做「年轻代太大就直接全量」那种优化**：前沿能不能退回去才是「这次小回收有没有用」的
; 判据（退回去了就说明死块都在顶端，正是小回收该干的事），而年轻代的**大小**不是。
define internal void @__loment_maybe_collect(i32 %sz) {
entry:
  ; **有线程活着就不收** —— 与固定档同一条（`FujoJTOP/loment#778`，见那边整段理由）。
  %lv = load i32, ptr @__loment_rt_threads
  %defer = icmp ne i32 %lv, 0
  br i1 %defer, label %out, label %count
count:
  ; **时钟 = 分配器真正吃掉多少字节**（`(sz + 23) & -16`），不是载荷请求 —— 与固定档同一条
  ; 理由（见 `_IR_GC_TRIGGER_FIXED`）。空间触发那一格原先写成 `off + sz + 8`：**多算了那
  ; 个 8**（块头早被 `& -16` 那条并进去了），于是它报的「下一块落在哪儿」比实际偏后。
  %r0 = add i32 %sz, 23
  %need = and i32 %r0, -16
  %b = load i32, ptr @__loment_gcbytes
  %b2 = add i32 %b, %need
  store i32 %b2, ptr @__loment_gcbytes
  %t = load i32, ptr @__loment_thresh
  %big = icmp ugt i32 %b2, %t
  %off = load i32, ptr @__loment_off
  %n1 = add i32 %off, %need
  %near = icmp ugt i32 %n1, 64512
  %go = or i1 %big, %near
  br i1 %go, label %do, label %out
do:
  store i32 0, ptr @__loment_gcbytes
  call void @__loment_minor()
  %of2 = load i32, ptr @__loment_off
  %m1 = add i32 %of2, %need
  %still = icmp ugt i32 %m1, 64512
  br i1 %still, label %maj, label %tune
maj:
  call void @__loment_major()
  br label %tune
tune:
  %live = call i32 @__loment_livebytes()
  %dbl = mul i32 %live, 2
  %lo = icmp ult i32 %dbl, 32768
  br i1 %lo, label %floor, label %set
floor:
  store i32 32768, ptr @__loment_thresh
  br label %out
set:
  store i32 %dbl, ptr @__loment_thresh
  br label %out
out:
  ret void
}

define internal i32 @__loment_livebytes() {
entry:
  br label %l
l:
  %li = phi i32 [ 8, %entry ], [ %lex, %lc ]
  %acc = phi i32 [ 0, %entry ], [ %acc2, %lc ]
  %lof = load i32, ptr @__loment_off
  %ld = icmp uge i32 %li, %lof
  br i1 %ld, label %done, label %b
b:
  %idx = lshr i32 %li, 3
  %bby = lshr i32 %idx, 3
  %mp = getelementptr [1024 x i8], ptr @__loment_mark, i32 0, i32 %bby
  %mk = load i8, ptr %mp
  %bbit = and i32 %idx, 7
  %bsh = shl i32 1, %bbit
  %bmsk = trunc i32 %bsh to i8
  %band = and i8 %mk, %bmsk
  %sm = icmp ne i8 %band, 0
  %sp = getelementptr [65536 x i8], ptr @__loment_heap, i32 0, i32 %li
  %sz = load i32, ptr %sp
  br i1 %sm, label %hit, label %miss
hit:
  %acc1 = add i32 %acc, %sz
  br label %lc
miss:
  br label %lc
lc:
  %acc2 = phi i32 [ %acc1, %hit ], [ %acc, %miss ]
  %lex = add i32 %li, %sz
  br label %l
done:
  ret i32 %acc
}
'''

_IR_GC = _IR_GC_SHARED + _IR_GC_TRIGGER_FIXED
_IR_GC_ALPHA = _IR_GC_SHARED + _IR_GC_TRIGGER_ADAPT


def _arena_indirect(ir: str, nbytes: int) -> str:
    """把一段**直接寻址 arena** 的 IR 换成**经基址指针**的间接寻址（`docs/230`）。

    `hosted` 的 arena 是宿主给的一块（`@__loment_heap` 是 `ptr`，不是 `[65536 x i8]`），
    所以收集器里**三件事**都得跟着换：

    * **基址** —— `getelementptr [65536 x i8], ptr @__loment_heap, …` → `getelementptr i8, ptr %hb, …`，
      以及 `ptrtoint ptr @__loment_heap` → `ptrtoint ptr %hb`；
    * **标记表的行数** —— 位图下它是 `arena / 64`（每 8 字节一位；`docs/228` §1 第四行那个
      要害），所以换 arena 就是换这个数，**口径一个字节没动**：位号仍是 `偏移 >> 3`，
      字节下标与掩码由它推出来；
    * **两处根扫的边界**（`icmp ult i64 %rdo / %wdo, 65536`）。

    `%hb` 插在**每个 `entry:` 之后**：这两个函数的入口块都叫 `entry`，而入口块**支配**
    其余每一块 —— 所以 `%hb` 在哪儿都可用。这是 LLVM 的支配关系保证的，不是"觉得够用"。

    **为什么是"换"而不是"再抄一份"**：`_IR_GC_SHARED` 是一条会继续长的文本，抄一份就是
    两份要同时改的东西（`docs/158` §5 那条孪生纪律）。判据反过来钉：两边的**非 arena 行
    必须逐字相同**（`lomentc_test` 里那条）。
    """
    out: list[str] = []
    for line in ir.split("\n"):
        if line == "entry:":
            out.append(line)
            out.append("  %hb = call ptr @__loment_arena()")
            continue
        line = line.replace("getelementptr [65536 x i8], ptr @__loment_heap, i32 0,",
                            "getelementptr i8, ptr %hb,")
        line = line.replace("ptrtoint ptr @__loment_heap to i64", "ptrtoint ptr %hb to i64")
        line = line.replace("icmp ult i64 %rdo, 65536", f"icmp ult i64 %rdo, {nbytes}")
        line = line.replace("icmp ult i64 %wdo, 65536", f"icmp ult i64 %wdo, {nbytes}")
        line = line.replace("[1024 x i8]", f"[{nbytes // 64} x i8]")
        out.append(line)
    return "\n".join(out)


#: **`hosted` 那一份收集器**（`docs/230`，`docs/228` §4 的 B1）—— 与 `_IR_GC_SHARED`
#: **同源**：机器从它换出来的，不手抄（换法与理由见 `_arena_indirect`）。
#:
#: 触发那一段**一个字节都不用换**：`_IR_GC_TRIGGER_FIXED` 按**字节数**触发（32768），
#: 不看 arena 大小 —— 所以两个端口共用它。`gc_auto_alpha` 不需要第二份 hosted：
#: `hosted` 与它本来就是**定义上冲突**的（`core_conflicts()`）。
_IR_GC_SHARED_HOSTED = _arena_indirect(_IR_GC_SHARED, HOSTED_ARENA_BYTES)
_IR_GC_HOSTED = _IR_GC_SHARED_HOSTED + _IR_GC_TRIGGER_FIXED

#: **GC 时间控制**（`docs/309`，Tur 2026.3 的 `lgc`）。只在源里出现 `lgc` 时发。
#: 与收集器正文**分开**：没写 `lgc` 的程序产物一个字节都不变。
#:
#:   * `@__loment_gc_on` —— 收集器总开关（`gc_manual` 初值 0：手动档的承诺不变，
#:     只有显式开窗才收集；`gc_auto*` 初值 1）；
#:   * `@__loment_gc_deadline` —— 窗口的协作式预算（单调时钟纳秒，0 = 不限时）；
#:   * `__loment_now_ns` —— Linux x86-64 的 `clock_gettime(CLOCK_MONOTONIC)`。
#:     读不到时钟（syscall 返回负）时回 0：预算因此不会收紧 —— 这是**明写的边界**。
#:   * `__loment_maybe_collect_ctl` —— 分配点的钩子：先看开关与预算，再调原来的
#:     `__loment_maybe_collect`。原函数一行不改。
_IR_GC_CTL_GLOBALS = '''
@__loment_gc_on = internal global i32 __LGC_ON__
@__loment_gc_deadline = internal global i64 0
'''

_IR_LGC_NOW = '''
define internal i64 @__loment_now_ns() {
entry:
  %ts = alloca [2 x i64]
  %tp = ptrtoint ptr %ts to i64
  %r = call i64 asm sideeffect "syscall", "={ax},{ax},{di},{si},{dx},~{cx},~{r11},~{memory}"(i64 228, i64 1, i64 %tp, i64 0)
  %bad = icmp slt i64 %r, 0
  br i1 %bad, label %fail, label %ok
fail:
  ret i64 0
ok:
  %sp = getelementptr [2 x i64], ptr %ts, i32 0, i32 0
  %s = load i64, ptr %sp
  %np = getelementptr [2 x i64], ptr %ts, i32 0, i32 1
  %n = load i64, ptr %np
  %m = mul i64 %s, 1000000000
  %v = add i64 %m, %n
  ret i64 %v
}

define internal i1 @__loment_gc_allow() {
entry:
  %on = load i32, ptr @__loment_gc_on
  %off = icmp eq i32 %on, 0
  br i1 %off, label %no, label %chk
chk:
  %dl = load i64, ptr @__loment_gc_deadline
  %timed = icmp ne i64 %dl, 0
  br i1 %timed, label %time, label %yes
time:
  %now = call i64 @__loment_now_ns()
  %late = icmp uge i64 %now, %dl
  br i1 %late, label %no, label %yes
no:
  ret i1 false
yes:
  ret i1 true
}

define internal void @__loment_collect_now() {
entry:
  %ok = call i1 @__loment_gc_allow()
  br i1 %ok, label %go, label %out
go:
  call void @__loment_collect()
  br label %out
out:
  ret void
}

define internal void @__loment_maybe_collect_ctl(i32 %sz) {
entry:
  %ok = call i1 @__loment_gc_allow()
  br i1 %ok, label %go, label %out
go:
  call void @__loment_maybe_collect(i32 %sz)
  br label %out
out:
  ret void
}
'''


# ---------------------------------------------------------------- LLVM IR 后端 (M0: 标量子集, docs/144)

IR_TYPES = {
    "u8": "i8", "u16": "i16", "u32": "i32", "u64": "i64",
    "i8": "i8", "i16": "i16", "i32": "i32", "i64": "i64", "bool": "i1",
}


def _wrap_int(v: int, ty: str) -> int:
    """把整型字面量按 `ty` 的位宽环绕, 负值取补码。

    发射器必须印**装得下这个类型**的值: `store i8 300` 不是合法 LLVM (i8 常量装不下
    300), 包内链接器自己截断才让它"碰巧"跑对, clang 会拒。所以 `let v: u8 = 300;`
    要印成 44 —— 也就是运行时真正取到的那个值, 不做 Rust 那种编译期拒收 (那不符合
    本语言的语义; `docs/144` §"除零/溢出语义" 记着这层规则由 M2 定)。
    """
    n = 1 if ty == "bool" else int(ty[1:])
    v &= (1 << n) - 1
    if ty[:1] == "i" and v >> (n - 1):
        v -= 1 << n
    return v


_SIGNED = ("i8", "i16", "i32", "i64")

#: 整型的**值域**：位宽 + 有没有符号。下面那条规则只用这两样。
_WIDTHS = {"u8": 8, "u16": 16, "u32": 32, "u64": 64,
           "i8": 8, "i16": 16, "i32": 32, "i64": 64}


def _common_type(a: str, b: str) -> str | None:
    """两个整型的**公共类型**：一个两个值都装得下、且**不改变任何一个值**的类型。

    ## 这条规则（`docs/233`）

    **不会改变值的转换自动发生；会改变值的转换必须写 `as`。** 就这一句。

    * 同符号：取宽的那个（`u32` 与 `u64` ⇒ `u64`；`i32` 与 `i64` ⇒ `i64`）。
    * 一宽一窄、一有符号一无符号：**只有窄的那个是无符号**才有解
      （`u32` 与 `i64` ⇒ `i64`，因为 `i64` 装得下 0..2³²-1）；
      反过来（`u64` 与 `i32`、`u32` 与 `i32`）**没有公共类型** ——
      `u64` 装不下 -1，`i32` 装不下 2³²-1，两边谁都不肯，于是要写 `as`。

    取这个形状的理由（用户 2026-10-16 的裁定："简单，安全，方便，快捷，吸取
    Rust/C 和 py 的优势"）：

    * **安全**（Rust 那一半）：隐式转换**永远不会改变一个值**，所以不存在"编得过、
      跑得出、数不对"。C 在这里恰恰相反 —— 它的"无符号赢"会把 `-1` 变成一个
      极大的正数，那条坑这条规则进不来。
    * **方便**（C 那一半）：常见的混宽写法（`v >> (8 * i)`、`len + 1`）不用加 `as`。
    * **简单**（Python 那一半）：一句话，一张两行的表；不是 C 那张十几行的
      "寻常算术转换"，也没有"先提升到 int"那一步。
    * **快捷**：纯粹是编译期的定型；运行时那一步是 `zext`/`sext`，没有成本。

    没有公共类型就是**编译期错误**（E001），不是"挑一个"—— 挑不出来的时候，
    任何选择都是在替用户改数（这正是 `#133`：原先取**左操作数**的类型，
    `x:i32 + y:i64` 于是在 32 位里算，同一个子表达式一处等于 2³¹、一处为负）。
    """
    if a not in _WIDTHS or b not in _WIDTHS:
        return None
    sa, sb = a in _SIGNED, b in _SIGNED
    if sa == sb:
        return a if _WIDTHS[a] >= _WIDTHS[b] else b
    u, s = (a, b) if not sa else (b, a)
    return s if _WIDTHS[u] < _WIDTHS[s] else None


def _ir_t(t: str) -> str:
    if t not in IR_TYPES:
        raise LomError(1, 1, f"这个后端只支持标量类型，遇到 {_display_ty(t)}")
    return IR_TYPES[t]


def _ll_type(t: str, structs: dict, enums: dict) -> str:
    """Loment 类型 -> LLVM 类型 (M23–M25: 标量 / struct / 定长数组 / 枚举; M1: str)。"""
    if t in IR_TYPES:
        return IR_TYPES[t]
    if t == "str":
        return "{ ptr, i64 }"  # 字节指针 + 长度 (UTF-8 视图)
    if t == "ptr":  # M15: 不透明指针
        return "ptr"
    if t == "()":  # M16: unit
        return "void"
    if _fn_ty_split(t) is not None:
        # 函数值 = 指向**闭包记录**的指针（`docs/348`）。
        return "ptr"
    if _is_ref(t):
        # 借用值就是一个指针（`docs/299`）。切片借用已经在解析时规范化回 `[T]` /
        # `mut [T]`，所以走不到这里。
        return "ptr"
    if _is_slice(t):
        et = _slice_elem(t)
        if et not in IR_TYPES:
            raise LomError(1, 1, f"切片的元素类型 {_display_ty(et)} 目前只支持标量")
        return "{ ptr, i64 }"  # 元素指针 + 元素个数
    if t in structs:
        s = structs[t]
        for _, ft in s.fields:
            # 借用字段是一个指针；**切片借用**（规范化后的 `[T]` / `mut [T]`）是
            # `{ptr, i64}` —— 零拷贝视图结构（`Cursor { data: &[u32] }`）靠这两格。
            if ft not in IR_TYPES and ft != "ptr" and not _is_ref(ft) and not _is_slice(ft):
                raise LomError(s.line, 1, f"结构体 {_display_ty(t)} 的字段类型 {_display_ty(ft)} 目前只支持标量")
        return "{ " + ", ".join(
            (IR_TYPES[ft] if ft in IR_TYPES
             else "{ ptr, i64 }" if _is_slice(ft) else "ptr")
            for _, ft in s.fields) + " }"
    if t in enums:
        e = enums[t]
        if not e.payloads:
            return "i32"
        for pt in e.payloads.values():
            if pt not in IR_TYPES:
                raise LomError(e.line, 1, f"枚举 {_display_ty(t)} 的载荷类型 {_display_ty(pt)} 目前只支持标量")
        return "{ i32, i64 }"
    if _is_array(t):
        et = _array_elem(t)
        if et not in IR_TYPES:
            raise LomError(1, 1, f"数组的元素类型 {_display_ty(et)} 目前只支持标量")
        return f"[{_array_len(t)} x {IR_TYPES[et]}]"
    raise LomError(1, 1, f"native 后端不支持类型 {t!r}")


#: **L0**（`docs/210` §2）里唯一允许"碰到指针"的方式：把指针作为**整个第一个实参**
#: 交给一个**只解引用它**的内建。
#:
#: **这份名单只有一个来源：`BUILTINS` 里 `ptr` 出现在首参的那几个。** 逐个说清为什么：
#:
#: | 首参是 `ptr` 的内建 | 算不算 | 为什么 |
#: |---|---|---|
#: | `load8` / `store8` / `atomic_add` | **算** | 内联降级，**只解引用** —— 不把指针存到别处、不产生派生的指针值 |
#: | `free` | 不算 | 它把块**还回去**；栈上的缓冲还给分配器是灾难 |
#: | `ptr_add` / `ptr_sub` | 不算 | 它们**产生一个派生的指针值**，而那个值会流到哪儿这里看不见 |
#:
#: **`load16/32/64`、`store16/32/64` 不在名单里 —— 它们根本不是内建**（在
#: `loment/examples/bytes.lomt` 里，用 `load8`/`store8` 拼出来的 pub 函数）。把它们当"安全的"
#: 是**不成立的**：那是一次**跨函数调用**，`p` 进了别人的栈帧，而"那个函数不会把 p 存起来"
#: 编译器并不知道（用户自己写一个同名函数就能推翻它）。**这是 L0 今天最窄的一处**，
#: 见 `docs/210` §7：要放宽就得做**跨函数的 deref-only 参数分析**。
#:
#: `loment_genesis_test` 有一条判据钉住"这张表 == 上表"：内建表里**新加一个首参是 ptr 的
#: 内建**时，那条判据会红，逼你在这里表态（而不是让它悄悄漏掉一个新内建）。
_L0_SAFE_BUILTINS = frozenset(("load8", "store8", "atomic_add"))

#: 上表**故意排除**的首参为 `ptr` 的内建（每条都要有理由，见上）。判据拿它做完整性检查。
_L0_PTR_ARG0_UNSAFE = frozenset(("free", "ptr_add", "ptr_sub"))

#: 内建的安全实参位：名字 → 位掩码（第 j 位 = 第 j 个实参可以安全地传指针）。
#:
#: 三个内建只解引用**首参**，所以掩码恒为 `1`。用户函数的安全位由 `_gc_alpha_pass`
#: 的**逐形参**不动点算出来（见 `_deref_summary`）—— 从 2026-10-21 起不再是"只有首参"。
_BUILTIN_SAFE_MASK: dict[str, int] = {b: 1 for b in _L0_SAFE_BUILTINS}


def _call_arg_pos(toks: list, k: int) -> "tuple[str, int] | None":
    """token `k` 是不是某个**裸标识符被调**的**整个第 pos 个实参**？是则回 `(名字, pos)`。

    这是 L0/L1/L2 安全判据的**唯一**位置解码器（`docs/210` §2.2.1 的 2026-10-21 放宽）：
    以前只认第一个实参，现在任意位置都认，但那个位置必须在被调的形参摘要里也是安全的。

    `k` 前面必须是 `(`（第一个实参）或 `,`（其余），后面必须是 `,` 或 `)`；然后向前找
    本次调用的 `(`，路上按嵌套跳过括号/方括号/花括号，深度 0 的 `,` 每见一个就把位置 +1。
    找不到"紧跟标识符的 `(`"就回 `None` —— 调用者把它当**逃逸**。
    """
    n = len(toks)

    def word(i: int, text: str) -> bool:
        return 0 <= i < n and toks[i].kind != "string" and toks[i].val == text

    def ident(i: int) -> bool:
        return 0 <= i < n and toks[i].kind == "ident"

    if not ((word(k - 1, "(") or word(k - 1, ","))
            and (word(k + 1, ",") or word(k + 1, ")"))):
        return None
    depth, pos, i = 0, 0, k - 1
    while i >= 0:
        if word(i, ")") or word(i, "]") or word(i, "}"):
            depth += 1
        elif word(i, "(") or word(i, "[") or word(i, "{"):
            if depth == 0:
                if word(i, "[") or word(i, "{"):
                    return None                  # 数组/结构字面量不是调用
                if not (ident(i - 1) and not word(i - 2, ".")
                        and not word(i - 2, ":")):
                    return None                  # 不是裸标识符被调
                return (toks[i - 1].val, pos)
            depth -= 1
        elif word(i, ",") and depth == 0:
            pos += 1
        i -= 1
    return None


def _safe_use(toks: list, k: int, safe: dict[str, int]) -> bool:
    """token `k` 是**某个安全位置上的整个实参**吗（`docs/210` §2.2.1 的逐形参判据）。

    `safe` 是**名字 → 位掩码**：第 j 位为 1 表示"这个函数的第 j 个形参不外逃"。
    内建的掩码在 `_BUILTIN_SAFE_MASK`；用户函数的掩码由不动点算。
    """
    t = _call_arg_pos(toks, k)
    if t is None:
        return False
    name, pos = t
    return bool((safe.get(name, 0) >> pos) & 1)


def _reset_l1(stmts: list) -> None:
    """清空一棵语句树的 `Return.l1` —— `_gc_alpha_pass` 要能**幂等**重跑（同一份 mod 被
    `emit_*` 两次不会把 `free` 叠两遍）。`f.l1` / `f.l0` 是赋值，`s.l2` 是赋值，只有
    `Return.l1` 是 `append`，所以要单独清。"""
    for s in stmts:
        if isinstance(s, Return):
            s.l1 = []
        elif isinstance(s, Block):
            _reset_l1(s.body)
        elif isinstance(s, If):
            _reset_l1(s.then)
            _reset_l1(s.otherwise)
        elif isinstance(s, (While, For)):
            _reset_l1(s.body)
        elif isinstance(s, Match):
            for _pat, b in s.arms:
                _reset_l1(b)


def _deref_summary(f: Func, toks: list):
    """`f` 的**每个形参**流进哪些（被调, 实参位）—— `docs/210` §2.2.1 的逐形参摘要。

    回 `None`（没有形参）或一张**与形参等长的表**：非 `ptr` 形参是 `None`；`ptr` 形参是
    `(escapes, targets)` —— `escapes` 表示这个形参**有没有**逃逸的用法；`targets` 是它
    作为"整个第 j 个实参"流进去的 `(被调名, j)` 集合。

    **2026-10-21 的放宽**：以前只给首参做摘要，于是"指针传在第二个实参"一律落 L3。
    实测 std 库里 82.9% 的 L3 站点只因为这一点被挡（`docs/210` §7），所以摘要改成
    **逐形参**：第 j 个形参只在"每个调用点的第 j 个实参也安全"时才安全。

    规则仍定义在 token 流上（理由见 `_l0_promotable`）：形参名 `P` 在函数体内每一处出现
    都必须**恰好是某个被调的整个实参**（位置由 `_call_arg_pos` 解码）。任何别的用法 ——
    重新赋值、遮蔽（`let P`）、进算术、当返回值 —— 即 **escape**。

    **"安全"不在这一步判**：这里只记"流进了谁、在第几位"。那些位置是否安全，由
    `_gc_alpha_pass` 的**全局不动点**定 —— 于是 `load32 -> load16 -> load8` 一层层解开。
    """
    if not f.params:
        return None
    at, end = f.tok_at, f.tok_end
    n = len(toks)

    def word(i: int, text: str) -> bool:
        return 0 <= i < n and toks[i].kind != "string" and toks[i].val == text

    def ident(i: int) -> bool:
        return 0 <= i < n and toks[i].kind == "ident"

    per = []
    for p in f.params:
        if p.type != "ptr":
            per.append(None)
            continue
        escapes = False
        targets: set[tuple[str, int]] = set()
        k = at
        while k < end:
            if ident(k) and toks[k].val == p.name:
                if word(k - 1, "let") or word(k + 1, "="):
                    escapes = True                          # 遮蔽 / 重新赋值
                    break
                t = _call_arg_pos(toks, k)
                if t is None:
                    escapes = True                          # 其余任何用法：逃逸
                    break
                targets.add(t)
            k += 1
        per.append((escapes, frozenset(targets)))
    return per


def _clear_l2(stmts: list) -> None:
    """清掉一棵语句树的 L2 标记（块作用域版次的保守退出用）。"""
    for s in stmts:
        if isinstance(s, (While, For)):
            s.l2 = False
            _clear_l2(s.body)
        elif isinstance(s, If):
            s.then_l2 = False
            s.else_l2 = False
            _clear_l2(s.then)
            _clear_l2(s.otherwise)
        elif isinstance(s, Block):
            _clear_l2(s.body)
        elif isinstance(s, Match):
            for _p, b in s.arms:
                _clear_l2(b)
        elif isinstance(s, DomainBlock):
            _clear_l2(s.body)


def _drop_l1_names(stmts: list, names: frozenset[str]) -> None:
    """把 `names` 从 `Return.l1` 的落点里去掉（块作用域 + 阴影的保守过滤）。"""
    for s in stmts:
        if isinstance(s, Return):
            s.l1 = [n for n in s.l1 if n not in names]
        elif isinstance(s, If):
            _drop_l1_names(s.then, names)
            _drop_l1_names(s.otherwise, names)
        elif isinstance(s, (While, For, Block, DomainBlock)):
            _drop_l1_names(s.body, names)
        elif isinstance(s, Match):
            for _p, b in s.arms:
                _drop_l1_names(b, names)


def _shadowed_names_of(f: Func) -> frozenset[str]:
    """函数里**出现两次以上**的声明名（含形参）—— 块作用域版次的 GC 判据。

    这是**过近似**：两个兄弟块各写一个 `let x` 也算。代价只是这个名字的
    L0/L1/L2 不生效（站点落 L3），不会 free 错对象。返回的是**名字集合**，
    不是布尔 —— E12 的证据按名字给，不用整函数一刀切。
    """
    seen = {p.name for p in f.params}
    dup: set[str] = set()

    def hit(name: str) -> None:
        if name in seen:
            dup.add(name)
        else:
            seen.add(name)

    def walk(stmts: list) -> None:
        for s in stmts:
            if isinstance(s, (Let, Assign)):
                if isinstance(s, Let):
                    hit(s.name)
                for fb in _nodes(s.expr):
                    if isinstance(fb, Fallback) and fb.kind == "catch_block" and fb.bind:
                        hit(fb.bind)
            elif isinstance(s, If):
                walk(s.then)
                walk(s.otherwise)
            elif isinstance(s, (Block, DomainBlock)):
                walk(s.body)
            elif isinstance(s, While):
                walk(s.body)
            elif isinstance(s, For):
                hit(s.var)
                walk(s.body)
            elif isinstance(s, ForEach):   # 反糖前（`load` 那一趟）的 for-in
                hit(s.var)
                if getattr(s, "idx", None):
                    hit(s.idx)
                walk(s.body)
            elif isinstance(s, Match):
                for pat, body in s.arms:
                    if pat is not None and pat.bind:
                        hit(pat.bind)
                    walk(body)

    walk(f.body)
    return frozenset(dup)


def _has_shadowing(f: Func) -> bool:
    return bool(_shadowed_names_of(f))


def _shadowed_names(mod: Module) -> dict[str, frozenset[str]]:
    """本单元里**含重复声明名**的函数 -> 那些名字（E12 的证据面用）。"""
    out: dict[str, frozenset[str]] = {}
    for f in list(mod.funcs) + [g for im in mod.impls for g in im.funcs]:
        names = _shadowed_names_of(f)
        if names:
            out[f.name] = names
    return out


def _gc_alpha_pass(mod: Module, deps: list[Module] | None = None) -> None:
    """`docs/210` 的 L0/L1/L2 分析 —— **发射前跑**，因为它要一张**跨模块**的安全表。

    **为什么从 `parse()` 搬出来**：那次"最该先做的放宽"（`docs/210` §7）把 L0/L1/L2 的
    安全名单从三个内建放宽到"**首参不外逃的用户函数**"。而旗舰证据 `load32(p, off)`
    的那个 `load32` **常常在依赖里**（`bytes.lomt`），解析器手上只有本模块的 token ——
    安全表要 root + deps 一起才算得出，那只有 `emit_*` 这一层够得着。

    两半：

    1. **全局不动点**：`safe` 是**名字 → 位掩码**（第 j 位 = 第 j 个形参不外逃），起点是
       三个内建（掩码 `1`）；反复把"其中一些位不外逃、且它们流进的每个 (被调, 实参位) 也
       安全"的位加进去，直到不动。于是 `load8`（内建）⇒ `load16`（首参只进 `load8`）⇒
       `load32`（首参只进 `load16`）一层层解开。
    2. **跑分析**：对每个**自己选了 `gc_auto_alpha`** 的模块，用这张 `safe` 重算 L0/L1/L2。
       **幂等**（先清空三张表再算），所以同一份 mod 被 emit 两次也不会叠。

    只有**自选 alpha 的模块**才重算 —— 依赖没写 `choose`，照旧不分析（与"只有根单元能定
    `choose`"一致：默认档一行都不动）。
    """
    mods = list(deps or []) + [mod]
    safe: dict[str, int] = dict(_BUILTIN_SAFE_MASK)
    changed = True
    while changed:
        changed = False
        for m in mods:
            for f in list(m.funcs) + [g for im in m.impls for g in im.funcs]:
                if f.deref is None:
                    continue
                mask = 0
                for i, s in enumerate(f.deref):
                    if s is None:
                        continue
                    escapes, targets = s
                    if escapes:
                        continue
                    if all(((safe.get(c, 0) >> pos) & 1) for c, pos in targets):
                        mask |= 1 << i
                if mask and (safe.get(f.name, 0) | mask) != safe.get(f.name, 0):
                    safe[f.name] = safe.get(f.name, 0) | mask
                    changed = True
    frozen = dict(safe)
    for m in mods:
        if m.chooses.get("gc") != "gc_auto_alpha":
            continue
        toks = m.toks
        #: **按 token 位置排序** —— 槽表的次序必须与自举侧那趟**线性 token 走法**一致，
        #: 而 `list(m.funcs) + impls` 会把 impl 里的函数排到所有顶层函数**之后**（源码里
        #: 它们可能夹在中间）。排序之后两边数的是同一个次序。
        funcs = sorted(list(m.funcs) + [g for im in m.impls for g in im.funcs],
                       key=lambda g: g.tok_at)
        # **块内槽掩码**（`docs/210` §2.9）每次都从头算 —— 这一趟要**幂等**（同一份 mod
        # 被 emit 两次不会把表叠两遍）。掩码直接编进块头，所以这里只是"站点名 -> 掩码"。
        for f in funcs:
            f.slots = {}
        _bs = block_scope_on(getattr(m, "profile", "") or "")
        for f in funcs:
            f.l0 = _l0_promotable(f, toks, frozen)
            f.l1 = []
            _reset_l1(f.body)
            _l2_loop_epochs(f, toks, frozen)   # L2 在 L0 之后（它要读 f.l0）
            _l05_plan(f)                       # L0.5 只重新布局 L0 的静态站点
            _l1_place(f, toks, frozen)         # L1 在最后（它要读 f.l0 / s.l2 / L0.5）
            if _bs:
                # **块作用域 + 阴影**：这些梯子是按**源码名字**记账的。一个名字在
                # 同一函数里有两个声明时，**那个名字**整格退出（其余名字照常优化）——
                # 与自举侧"token 扫描遇到第二处同名声明就停"同一条边界。少回收安全，
                # free 错一格不是。真正的按声明记账是 E12 的证据面（`ReclaimScoped`）。
                _sh = _shadowed_names_of(f)
                if _sh:
                    f.l0 = {n: v for n, v in f.l0.items() if n not in _sh}
                    f.l1 = [n for n in f.l1 if n not in _sh]
                    f.l05_static = {n: v for n, v in f.l05_static.items()
                                    if n not in _sh}
                    _drop_l1_names(f.body, _sh)
        # 层梯走完再算掩码：被 L0/L1/L2 接走的站点根本不落到分配器上，也就不需要它。
        for f in funcs:
            for name, mask in _slot_plan(f, toks, frozen):
                if not (_bs and name in _shadowed_names_of(f)):
                    f.slots[name] = mask



#: 块内精确（`docs/210` §2.9）能看穿的**写/读**内建。内建表里只有这两个 ——
#: `store16/32/64` 在 `bytes.lomt` 里是**用户函数**（`w64` 那样按字节拼），编译器看不进去，
#: 所以带它们的站点一律退回保守。这也解释了为什么这一格在真语料上"点得着的少"：
#: 真代码写堆结构都走辅助函数。
_SLOT_STORE = "store8"
_SLOT_LOAD = "load8"

#: 掩码**直接编在块头那个 32 位字里**（`-(mask + 2)`），所以一个站点最多认前 30 个载荷字
#: （240 字节）—— 留出符号位与"`1` = 保守"那一格。超出的站点**取消资格**：截断成
#: "只扫前 240 字节"是**不安全**的（后面的字会被漏掉），所以只能退回保守。
_SLOT_WORDS = 30


def _slot_plan(f: Func, toks: list, safe: "frozenset[str] | set[str]") -> list:
    """`f` 的**块内精确**站点 —— `[(变量名, 槽掩码), ...]`，按站点在源里出现的次序。

    规则（`docs/210` §2.9；与 L0/L1/L2 同一条纪律：**定义在 token 流上**）：

    1. 候选只能是 `let P: ptr = alloc(<任意>);` —— 尺寸可以是变量（所以 L0 接不到）；
    2. `P` 的**别名集** `A`（`let Q: ptr = R;` 且 `R` 已在 `A` 里）里每个名字，在函数体内
       **每一处**都只能是：那条声明本身、一条别名声明、`store8(N, <整数字面量>, V)` 或
       `load8(N, <偏移>)` 里**第一个实参**的那一次出现。**别的任何用法一律取消资格** ——
       交给函数、`as u64`、`ptr_add`、`free`、被赋给别的变量、被重新赋值、被遮蔽。
    3. 掩码：`store8(N, <off>, V)` 写的那个**字**（`off >> 3`）置位，**除非** `V` 可证非指针
       （一个整数字面量，或 `_ptr_free_names` 收进来的名字）。其余一切算"可能是指针"。
       一个**没有**被写过的字不是槽：程序从没往那儿放过东西，留着的是上一任住户的字节。

    **为什么安全**：第 2 条保证这块内存只有一个入口，而且**写进来的每一处编译器都看得见** ——
    于是没被置位的字**确实**收不到指针。这是 L0/L1 那条"不外逃"证明的第三次使用
    （`docs/210` §9：GC 是一次分类，不是更好的算法）。

    **只对 L3 站点可能成立**：不外逃的块早被 L0（字面量尺寸）或 L1 接走了，落不到分配器上。
    """
    n = len(toks)

    def word(i: int, text: str) -> bool:
        return 0 <= i < n and toks[i].kind != "string" and toks[i].val == text

    def ident(i: int) -> bool:
        return 0 <= i < n and toks[i].kind == "ident"

    at, end = f.tok_at, f.tok_end
    params = {p.name for p in f.params}

    def close_paren(i: int) -> int:
        d = 0
        while i < end:
            if toks[i].kind != "string":
                if toks[i].val == "(":
                    d += 1
                elif toks[i].val == ")":
                    d -= 1
                    if d == 0:
                        return i
            i += 1
        return -1

    # ---- 候选与别名：先扫一遍，把 `let N : ptr = ...` 全收下来
    decl: dict[str, int] = {}            # 名字 -> 那次 `let` 的下标
    aliases: dict[str, str] = {}         # 别名 -> 它指向的名字
    cands: list[str] = []                # 候选（是 `alloc(...)` 的那些），按出现次序
    k = at
    while k < end:
        if word(k, "let") and ident(k + 1):
            nm = k + 1
            if word(nm + 1, ":") and word(nm + 2, "ptr") and word(nm + 3, "="):
                name = toks[nm].val
                if name in decl or name in params or word(nm - 1, "if"):
                    k += 1
                    continue
                if word(nm + 4, "alloc") and word(nm + 5, "("):
                    decl[name] = nm
                    cands.append(name)
                elif ident(nm + 4) and word(nm + 5, ";"):
                    decl[name] = nm
                    aliases[name] = toks[nm + 4].val
        k += 1

    out: list[tuple[str, int]] = []
    for root in cands:
        # **L0 / L1 接走的站点不要掩码**：`_ptr_only_uses` 过得去就说明这块不外逃，
        # 于是它要么被提到栈上（L0，根本不调分配器）、要么被定活插了 `free`（L1）——
        # 两条路都到不了收集器。于是这一格**只对 L3 可能成立**（`docs/210` §2.9）。
        decl_nm = decl[root]
        esc_ok, ndecl, _last = _ptr_only_uses(toks, at, end, root, decl_nm, safe)
        if esc_ok and ndecl == 1:
            continue
        # 别名闭包
        group = {root}
        changed = True
        while changed:
            changed = False
            for q, r in aliases.items():
                if r in group and q not in group:
                    group.add(q)
                    changed = True
        mask, ok = 0, True
        for nm in group:
            k = at
            while k < end:
                if ident(k) and toks[k].val == nm:
                    if k == decl[nm]:
                        k += 1
                        continue
                    # 别名声明 `let Q : ptr = nm ;`
                    if (word(k + 1, ";") and word(k - 1, "=") and word(k - 2, "ptr")
                            and word(k - 3, ":") and ident(k - 4) and word(k - 5, "let")
                            and toks[k - 4].val in group):
                        k += 1
                        continue
                    # `store8(nm, <字面量>, V)`
                    if (word(k - 2, _SLOT_STORE) and word(k - 1, "(") and word(k + 1, ",")
                            and toks[k + 2].kind == "number" and word(k + 3, ",")):
                        close = close_paren(k - 1)
                        if close < 0:
                            ok = False
                            break
                        off = _int_lit(toks[k + 2].val) & 0xFFFFFFFF
                        vs, ve = k + 4, close
                        if not _provably_free(toks, vs, ve):
                            w = off >> 3
                            if w >= _SLOT_WORDS:
                                ok = False
                                break
                            mask |= 1 << w
                        k = close + 1
                        continue
                    # `load8(nm, ...)` —— 只读，不写字
                    if word(k - 2, _SLOT_LOAD) and word(k - 1, "(") and word(k + 1, ","):
                        close = close_paren(k - 1)
                        if close < 0:
                            ok = False
                            break
                        k = close + 1
                        continue
                    ok = False
                    break
                k += 1
            if not ok:
                break
        if ok:
            out.append((root, mask))
    return out


def _provably_free(toks: list, s: int, e: int) -> bool:
    """这段右式**可证非指针**？—— 这里只认**整数字面量**（`-1` 这种带号的也算）。

    名字、表达式、调用、转型**一律**算"可能是指针"。**宁严勿宽**：多算一个槽只是少了一格
    精度，漏算一个槽就是**把活着的指针当成垃圾**。

    **为什么连名字都不认**：认名字要一层"这个名字的每一次赋值都是字面量"的不动点
    （与 `compute_safe` 同形），而它要在自举侧再养一张名字表 —— 为那几个字省下的精度
    不值那张表的钱。**这一条写明了**：`store8(p, 8, x)` 无论 `x` 是什么，第 1 个字都是槽。
    """
    if e - s == 1:
        return toks[s].kind == "number"
    return (e - s == 2 and toks[s].kind != "string" and toks[s].val == "-"
            and toks[e - 1].kind == "number")


#: L0.5 的栈区上限。**同时受根表约束**（`[1024 x i64]`）：整块缓冲的每个 8 字节字
#: 都要进根表，所以这块不能随手放大。
L05_MAX = 2048


def _l05_plan(f: Func) -> None:
    """`docs/210` §2.10 的 **L0.5**：**一个函数共用一块栈区**（静态段）。

    它**不另立判据**，只重新布局 L0 已经证住的东西：`f.l0` 里的站点字面量尺寸、
    不外逃、各自要一条 `alloca`；这里把它们按声明序摆进**一条** `[K x i64]`，
    偏移在编译期算死 —— 于是每个站点的成本从"一条 alloca + 一处根登记"降到
    "一条 GEP + 共用一次根登记"，而**证明面一个字节都没变**（`f.l0` 不删）。

    **少于两处站点就不开区**：一条 `alloca` 换一条 `alloca`，收益为零。于是 L0 保留
    "函数里只有一处提升"的那一格 —— 一层不该靠吞掉另一层来显得有用。

    放不下（合计 > `L05_MAX`）时**只收放得下的**，其余照旧各自 `alloca`（仍在 L0）。
    """
    f.l05_static = {}
    f.l05_cap = 0
    if not f.l0:
        return
    budget = L05_MAX
    static: dict[str, tuple[int, int]] = {}
    total = 0
    for name, size in f.l0.items():           # 插入序 = token 里的声明序
        pad = (size + 7) & ~7
        if total + pad > budget:
            continue                          # 放不下：留给 L0 自己的 alloca
        static[name] = (total, size)
        total += pad
    if len(static) < 2:
        return
    f.l05_static = static
    f.l05_cap = total


def _l0_promotable(f: Func, toks: list,
                   safe: "dict[str, int] | None" = None) -> dict[str, int]:
    """`gc_auto_alpha` 的 **L0**：哪些 `alloc(<常量>)` 可以**提升到栈**。回 `{变量名: 字节数}`。

    **规则定义在 token 流上，不在 AST 上 —— 这是有意的**，也是它与自举侧
    （`loment/selfhost/codegen.lomt` 的 `l0_size`）能逐字节一致的原因：token 流是两边
    **唯一都完整持有的**表示。AST 走法有两个自举侧补不平的洞：

    * 有几处"名字"**不在表达式位置上** —— `for x in …` 的 `x`、`match P::V(x)` 里的 `V`/`x`、
      被调函数名、struct 字面量的字段名。在 AST 里它们是**字符串**，递归遍历看不见它们，
      于是 AST 侧会**多**提升；而自举侧扫 token，看见的是一个无法归类的名字；
    * 反过来，AST 里有些节点根本不递归下去（例如以字段名为键的 dict），
      于是 AST 侧会**少**看见使用 —— "漏列一处就是静默放宽"。

    规则（候选形状只有一个：`let NAME: ptr = alloc(<整数字面量>);`）：

    1. `NAME` 不是形参；
    2. 在本函数体内，`NAME` 这个**标识符 token** 只出现在两种位置 ——
       (a) **恰好一处**紧跟 `let` 之后（就是那条声明本身）；
       (b) 其余每一处都紧跟 `(`，而那个 `(` 紧跟 `_L0_SAFE_BUILTINS` 里的名字，
           且 `NAME` 后面紧跟 `,` 或 `)`（即**恰好是整个第一个实参**）；
    3. 尺寸字面量（按 u32 回绕）> 0。

    (b) 等价于"只被读/写透过、从不外逃"：没被存进别处、没被传参、没被返回、没被重新赋值。
    提升后的缓冲是**入口块的一条 alloca**，活满整个函数调用，所以**不需要**"引用不出块"
    那条约束（先前的稿子多要了它，而它买不到任何东西，只是让规则更难镜像）。

    `if let` 已被解析器反糖成 `match`，所以它的绑定名在这里既不是声明、也不是使用 ——
    它落在 (b) 之外，**取消资格**（自举侧看见的是 `(` 后面一个不认识的调用名，同判）。
    """
    n = len(toks)

    def word(i: int, text: str) -> bool:
        return 0 <= i < n and toks[i].kind != "string" and toks[i].val == text

    def ident(i: int) -> bool:
        return 0 <= i < n and toks[i].kind == "ident"

    at, end = f.tok_at, f.tok_end
    params = {p.name for p in f.params}
    out: dict[str, int] = {}

    d = at
    while d < end:
        nm = d + 1                                  # 候选只能长成 `let NAME : ptr = alloc ( <num> ) ;`
        if not (word(d, "let") and not word(d - 1, "if") and nm + 8 < end
                and ident(nm) and word(nm + 1, ":") and word(nm + 2, "ptr")
                and word(nm + 3, "=") and word(nm + 4, "alloc") and word(nm + 5, "(")
                and toks[nm + 6].kind == "number" and word(nm + 7, ")") and word(nm + 8, ";")):
            d += 1
            continue
        name = toks[nm].val
        size = _int_lit(toks[nm + 6].val) & 0xFFFFFFFF     # 与自举侧的 u32 回绕同值
        d += 1
        if name in params or size == 0 or name in out:
            continue
        ok, ndecl, _last = _ptr_only_uses(toks, at, end, name, nm, safe)
        if ok and ndecl == 1:
            out[name] = size
    return out


#: **系统调用的实参是"借"**（`docs/246` §5.3）：这批系统调用**在调用期间**就把用户缓冲区
#: 拷完 / 写完，**不留存那个用户指针** —— 所以把指针（或它的整数转换值）交给它们是"外借"，
#: 不是外逃；那些站点因此可以走 L0/L1，不必因为一句话整格落收集器。
#:
#: **号抄自内核头文件**（`/usr/include/x86_64-linux-gnu/asm/unistd_64.h`）—— 不凭记忆写：
#: 一个错的号就是**静默的悬垂指针**。入表的判据只有一条：**调用期间消费掉**。
#:
#: **故意不入表的**（它们才是这张表真正的内容）：
#:
#:   * `clone`(56) / `clone3`(435) —— 子进程**继续用**那个栈指针，调用返回后还留着；
#:   * `sendto`(44) / `sendmsg`(46) —— 带 `MSG_ZEROCOPY` 时内核持有那些页到发完；
#:   * `io_setup`(206) / `io_submit`(209) / `io_uring_setup`(425) / `io_uring_enter`(426) ——
#:     **登记**语义：内核留的就是那个地址；
#:   * `perf_event_open`(298) / `bpf`(321) —— 同理（attr / 指令流被长期持有）；
#:   * `ioctl`(16) —— 万能口，接什么都可能，整条不入；
#:   * `set_robust_list`(273) —— 登记一个"到进程结束都在"的链头。
_SYSCALL_BORROWS = frozenset((
    0, 1, 2, 4, 5, 6, 7,                       # read write open stat fstat lstat poll
    17, 18, 19, 20, 21, 23,                    # pread64 pwrite64 readv writev access select
    35, 42, 49, 51, 52, 54, 55,                # nanosleep connect bind getsockname getpeername setsockopt getsockopt
    59, 63, 72, 78, 79, 80, 81,                # execve uname fcntl getdents getcwd chdir fchdir
    82, 83, 84, 86, 87, 88, 89, 90, 91,        # rename mkdir rmdir link unlink symlink readlink chmod fchmod
    96, 202, 217, 228, 233,                    # gettimeofday futex getdents64 clock_gettime epoll_ctl
    257, 258, 260, 262, 263, 264, 265, 266, 267, 268, 269, 270, 271,
    280, 316, 318, 332,                        # 各种 …at 族 + utimensat renameat2 getrandom statx
))

#: **只认这三个名字**（不是"以 syscall 开头"）：自举侧只能逐名比（没有前缀比较），
#: 两边必须**同判** —— 放宽成前缀就可能在某个用户函数名上与自举侧分道扬镳。
_SYSCALL_BUILTINS = ("syscall4", "syscall6", "syscall7", "syscall4p", "syscall6p")


def _syscall_borrow_ok(toks: list, i: int) -> bool:
    """`NAME`（下标 `i`）是 `NAME as <类型>`、**整个实参就是这次 cast**，而且它所在的那个调用
    是 `syscall4/6/7` 之一、第一个实参是**白名单里的字面量号**？（`docs/246` §5.3 的落地形态。）

    **为什么要求 cast**：交出去的必须是"一个整数"，那一句正是程序在说"这个地址现在是个数"。
    **它是不是外逃由接收方决定**：白名单里的系统调用在调用期间消费掉它；不在名单里的一律
    按外逃算 —— **保守只能往一个方向错**（把借当逃只是错过一次提升，反过来是不安全）。
    """
    n = len(toks)
    if not (i + 3 < n and toks[i + 1].kind != "string" and toks[i + 1].val == "as"
            and toks[i + 2].kind == "ident" and toks[i + 3].kind != "string"
            and toks[i + 3].val in (",", ")")):
        return False                            # 形状不是"整个实参就是这次 cast"
    depth, j = 0, i - 1
    while j >= 0:                               # 往前找**未闭合**的那个 `(`
        tok = toks[j]
        if tok.kind == "string":
            j -= 1
            continue
        if tok.val == ")":
            depth += 1
        elif tok.val == "(":
            if depth == 0:
                break
            depth -= 1
        j -= 1
    if j < 1:
        return False
    callee, nr = toks[j - 1], toks[j + 1]
    if not (callee.kind == "ident" and callee.val in _SYSCALL_BUILTINS):
        return False
    if nr.kind != "number":
        return False                            # 号不是字面量 ⇒ 不知道是哪个 ⇒ 不入
    return (_int_lit(nr.val) & 0xFFFFFFFF) in _SYSCALL_BORROWS


def _syscall_ptr_borrow_ok(toks: list, i: int) -> bool:
    """`docs/375` §3：`NAME` 是 `syscall4p/6p` 的**第三个实参**（类型化指针槽）。

    与 `_syscall_borrow_ok` 同一套"借"的判据，只是形状不同：这里没有 `as`，指针本身就是
    该槽的值（dismemory 下是令牌）。号仍必须在白名单里，否则按外逃算。
    """
    n = len(toks)
    if not (i + 1 < n and toks[i].kind != "string" and toks[i + 1].val in (",", ")")):
        return False
    depth, j, commas = 0, i - 1, 0
    while j >= 0:
        tok = toks[j]
        if tok.kind == "string":
            j -= 1
            continue
        if tok.val == ")":
            depth += 1
        elif tok.val == "(":
            if depth == 0:
                break
            depth -= 1
        elif tok.val == "," and depth == 0:
            commas += 1
        j -= 1
    if j < 1 or commas != 2:
        return False
    callee, nr = toks[j - 1], toks[j + 1]
    if not (callee.kind == "ident" and callee.val in ("syscall4p", "syscall6p")):
        return False
    if nr.kind != "number":
        return False
    return (_int_lit(nr.val) & 0xFFFFFFFF) in _SYSCALL_BORROWS


def _ptr_only_uses(toks: list, at: int, end: int, name: str, nm: int,
                   safe: "dict[str, int] | None" = None) -> tuple[bool, int, int]:
    """`name` 在 `[at, end)` 里**只被解引用透过、从不外逃**？回 `(ok, 声明次数, 最后出现下标)`。

    **L0 与 L1 共用这一条**（它们的差别只在"尺寸要不要字面量"与"插不插 `free`"）——
    抽出来是因为它俩的**安全性判据是同一个**：只要 `name` 不外逃，块就只有它这一个入口，
    于是"在最后一次用处之后还掉"就是安全的（L1 靠的就是这一句）。
    规则原文见 `_l0_promotable` 的 1–3 条；`last` 是**任意**出现的最大值（含声明处），
    一次都不出现时回 `-1`。
    """
    n = len(toks)

    def word(i: int, text: str) -> bool:
        return 0 <= i < n and toks[i].kind != "string" and toks[i].val == text

    def ident(i: int) -> bool:
        return 0 <= i < n and toks[i].kind == "ident"

    if safe is None:
        safe = _BUILTIN_SAFE_MASK

    ok, ndecl, last = True, 0, -1
    k = at
    while k < end:
        if ident(k) and toks[k].val == name:
            last = k
            if k == nm:
                ndecl += 1
            elif word(k - 1, "let"):
                ok = False                          # 第二处声明（遮蔽）
                break
            elif word(k + 1, "="):
                ok = False                          # 重新赋值
                break
            elif not (_safe_use(toks, k, safe) or _syscall_borrow_ok(toks, k)
                          or _syscall_ptr_borrow_ok(toks, k)):
                ok = False                          # 其余任何用法：外逃
                break
        k += 1
    return ok, ndecl, last


def _l1_place(f: Func, toks: list, safe: "dict[str, int] | None" = None) -> None:
    """`gc_auto_alpha` 的 **L1（定活）**：把 `free` 挂到 AST 上（`s.l1` / `f.l1`）。

    **这一层证的是什么**：某个 `alloc` 出来的块，在**它最后一次被用到之后**立刻还掉。
    资格与 L0 **同一条**（`_ptr_only_uses`）—— 只被 `load8`/`store8`/`atomic_add`
    当整个首参透过、从不外逃 ⇒ **块只有这一个入口** ⇒ 还掉它不可能被别处再摸到。

    **声明必须在函数体的顶层**（不在任何 `{` 里）。这一条是**安全**要的：局部槽在入口块
    统一 alloca，而**赋值只发生在声明那一处**；声明若在条件里、那一支又没走，槽里是
    **未初始化**的值 —— 在函数末尾 `free` 它就是在 free 一个垃圾指针。顶层声明 ⇒
    每次调用**恰好执行一次、无条件** ⇒ 那个槽一定已经存好了块。**代价是明写的**：
    循环体内分配的那一类（L2 的地盘）L1 一律不接。

    **落点**（两个，按序取第一个成立的）：
      1. **最后一次用处之后、最早那条 `return` 之前**（在它求值之后、`ret` 之前 ——
         返回的那个值就是从块里读出来的，得先读到）；
      2. 都不成立 → **函数末尾**（在 `ret`/`unreachable` 之前、`roots_pop` 之前）。

    两处的共同点是：**都落在"最后一次用处之后"** —— 最后一次用处按 token 序取，
    而 token 序是**动态序的超集**（文本上更靠后的用处必然更晚执行），所以"所有用处都在这
    个位置之前"在两种序下都成立。落点 1 的 `tok_end > last` 是它的判据（结束在用处之后的
    `return` 才作数）。落点 2 之所以有用：块是**每次调用**新分配的，在函数返回前还掉就足以
    让**调用方**的循环不涨 —— 而调用方那一格 L2 管不到（它的体里只有调用、没有分配）。

    **原本还有第三个落点**（"含最后一次用处的最外层循环之后"），**撤掉了**：它要求知道
    外层循环的跨度，而自举侧的发射器手上的只有**当前**这一层的跨度（它不维护循环栈）
    —— 为了那一点更早的回收，两边要多一处容易写歪的推理。换掉的代价是明写的：
    用处落在循环里、函数又往下写了不少语句时，块要活到函数末尾（或者那条 `return`）
    才还 —— **晚一点还，不是不还**。

    **与 L2 不重叠**（不成立就会 double free）：L2 认领的是"**循环体内**分配、且名字不出体"
    的块；而这里要求声明在**顶层**（不在任何循环里）⇒ 两者**不可能指同一块** ——
    这是"声明必须顶层"这条限制白送的一个性质，所以这里不用再单独判 `s.l2`。

    **为什么不靠 `docs/206`**：那条路的证据是 E006（移出之后不许再用），而
    `_is_copy_type` 把 `ptr` 算作 **Copy** ⇒ 传一个 `ptr` 根本不算"移出" ⇒ E006 对 `ptr`
    一句话也说不了。所以 L1 与 L0/L2 一样，**长在 token 流上**（`docs/210` §2.5 记这条更正）。
    """
    cands: list[tuple[str, int, int]] = []      # (名字, 声明处, 最后一次用处)
    params = {p.name for p in f.params}
    at, end = f.tok_at, f.tok_end
    n = len(toks)

    def word(i: int, text: str) -> bool:
        return 0 <= i < n and toks[i].kind != "string" and toks[i].val == text

    def ident(i: int) -> bool:
        return 0 <= i < n and toks[i].kind == "ident"

    d = at
    while d < end:
        nm = d + 1
        if not (word(d, "let") and not word(d - 1, "if")
                and ident(nm) and word(nm + 1, ":") and word(nm + 2, "ptr")
                and word(nm + 3, "=") and word(nm + 4, "alloc") and word(nm + 5, "(")):
            d += 1
            continue
        # `alloc(...)` 的右括号（尺寸**不限** —— 那是 L0 的事），紧跟一个 `;`
        j, depth = nm + 5, 0
        while j < end:
            if word(j, "("):
                depth += 1
            elif word(j, ")"):
                depth -= 1
                if depth == 0:
                    break
            j += 1
        d += 1
        if j >= end or not word(j + 1, ";"):
            continue
        name = toks[nm].val
        if name in params or name in f.l0:
            continue            # 形参没有"这次分配"；L0 已经提到栈上的根本不碰 arena
        # **声明必须在函数体的顶层**（不在任何 `{` 里 —— 也就是不在 if / match / 循环 / 裸块里）。
        # 这一条是**安全**要的，不是洁癖：局部槽在入口块统一 alloca，**赋值只发生在声明那一处**；
        # 声明若在条件里而那一支没走，槽里是**未初始化**的值 —— 在函数末尾 free 它就是在
        # free 一个垃圾指针。顶层声明 ⇒ 每次调用**恰好执行一次、无条件** ⇒ 那个槽一定已赋值。
        depth0 = 0
        for k in range(at, nm):
            if word(k, "{"):
                depth0 += 1
            elif word(k, "}"):
                depth0 -= 1
        if depth0 != 0:
            continue
        ok, ndecl, last = _ptr_only_uses(toks, at, end, name, nm, safe)
        if ok and ndecl == 1 and last >= 0 and last != nm:
            cands.append((name, nm, last))
    if not cands:
        return

    rets: list[tuple[int, int, object]] = []

    def walk(stmts: list, cur: int) -> int:
        """收所有 `return` 的跨度。**AST 序 == token 序**，所以跨度可以顺着游标在 token 流里
        找（`Return` 没有自己的跨度字段；这一招省掉一次解析器改动 —— 而解析器改动要两个
        实现 + 种子一起动）。"""
        for s in stmts:
            if isinstance(s, Block):
                cur = walk(s.body, cur)
            elif isinstance(s, (While, For)):
                cur = walk(s.body, cur)
            elif isinstance(s, If):
                cur = walk(s.then, cur)
                cur = walk(s.otherwise, cur)
            elif isinstance(s, Match):
                for _, b in s.arms:
                    cur = walk(b, cur)
            elif isinstance(s, Return):
                k = cur
                while k < end and not (ident(k) and toks[k].val == "return"):
                    k += 1
                j, d = k + 1, 0
                while j < end:
                    if word(j, "("):
                        d += 1
                    elif word(j, ")"):
                        d -= 1
                    elif d == 0 and word(j, ";"):
                        break
                    j += 1
                rets.append((k, j, s))
                cur = j + 1
        return cur

    walk(f.body, at)
    for name, _decl, last in cands:
        # 落点一：**最后一次用处之后最早的那条 `return` 之前**（求值完、`ret` 之前）。
        # 判据是 `tok_end > last` —— 这条 `return` 的**结束**在用处之后 ⇒ 它肯定在用处之后
        # 跑（`return load8(p, 0);` 那一格正是靠这条选中的，也是最常见的那一格）。
        # 为什么安全：`return` 是**终结**语句，每次调用至多执行一次 —— 哪怕它本身在某个
        # 循环体内（走到它就出函数了，不会再来一遍），插在它前面也不会多跑一次。
        after = [r for r in rets if r[1] > last]
        if after:
            min(after, key=lambda r: r[1])[2].l1.append(name)
            continue
        # 落点二：函数末尾（在 `ret`/`unreachable` 之前、`roots_pop` 之前）。
        # void 函数常常落在这儿（它没有 `return` 语句）。
        f.l1.append(name)


def _int_lit(v: str) -> int:
    """token 原文 -> 整数（`0x`/`0X` 前缀十六进制，否则十进制）。**与自举侧 `tok_int` 同表。**"""
    try:
        return int(v, 16) if v[:2].lower() == "0x" else int(v)
    except ValueError:
        return 0


def _l2_ok(toks: list, at: int, end: int, fend: int, l0: dict[str, int],
           safe: "dict[str, int] | None" = None) -> bool:
    """循环体能不能在末尾**批量归还**（`docs/210` §2 的 **L2**）。**规则也定义在 token 流上。**

    这是"回收时间而不是对象"今天能落地的那一半：**体的末尾把分配器的前沿退回去**，
    整段一次性不存在 —— 不扫描、不逐个释放、不用链表。代价写在规则里：

    1. 体内**至少有一个** `alloc`（否则没什么可归还的，发了只是白费两条指令）；
    2. 体内**不许有 `str_concat`** —— 它的落点也是堆，而 `str` 的逃逸在这里看不见
       （`str_ptr` 会把里面的指针变成一个整数交出去）。这是这一层今天的边界；
    3. 体内**每一个** `alloc` 都必须长成 `let NAME: ptr = alloc(...)`（尺寸随便 ——
       这一层不要求常量，那是 L0 的事）。**不满足就整格取消**：认不出来的分配无从证明它不出体；
    4. 那些 `NAME` 在**本函数体内、循环体之外**一处都不许出现（出现即当作"出体了"）；
    5. 在体内，`NAME` 只许出现在它的声明处，或**恰好作为** `load8`/`store8`/`atomic_add`
       的整个第一个实参。**被重新赋值、被返回、被存进别处、被传参 —— 一律取消。**

    **`L0` 已经提到栈上的名字豁免第 4、5 条**：它根本不碰 arena，既不需要这次归还，
    也不该因为它挡掉旁边那些真在堆上的分配（`l0` 就是本函数那张表）。

    **这条规则的价钱是"整体取消"**：体内**一个**分配出体，整个体这一格就不能归还 ——
    不是只废掉那一个。这是**用表达力换零成本**（`docs/210` §4.4），不是缺陷：
    要更细的粒度就得看生命周期，那是 L1/L3 的活。
    """
    n = len(toks)

    def word(i: int, text: str) -> bool:
        return 0 <= i < n and toks[i].kind != "string" and toks[i].val == text

    def ident(i: int) -> bool:
        return 0 <= i < n and toks[i].kind == "ident"

    if safe is None:
        safe = _BUILTIN_SAFE_MASK

    nalloc = 0
    for k in range(at, end):
        if word(k, "str_concat") or word(k, "str_num") or word(k, "str_show") \
                or word(k, "str_repr") or word(k, "str_pad"):
            return False
        if word(k, "free"):
            # 体内不许 `free`：**前沿在体内只增不减**，末尾那一条无条件写回才对。
            # **这件事要证明，因为它管的范围比体内那一层调用大**（被调函数里也能 `free`）：
            #   ① 能把前沿往**下**的只有 `__loment_free`，而它**只在"释放的那块正好顶到
            #      前沿"时才往下**；
            #   ② 顶到前沿的那块，要么是**体内分配的** —— 那要把它**交给**别人（被调函数 /
            #      另一个变量 / 返回 / 派生指针），第 4 条已经把它挡掉了；要么是**体外分配的**
            #      —— 而它**不可能跨过 `sv`**（跨过就与体内那些块重叠了，而分配器不给出
            #      重叠的块）。
            #   于是体末尾 `off` 必然 >= `sv`，写回 `sv` 就是回退。
            # **而 `min` 要 `select`，自举镜像链接器 `lomelf.py` 的 `lower` 里没有 `select`**
            # （而包内链接器就是它）—— 所以这一条既是设计，也是那道硬约束逼出来的形态。
            return False
        if word(k, "alloc"):
            nalloc += 1
    if nalloc == 0:
        return False

    ncand = 0
    nlive = 0                              # 真在 arena 上的那几个（L0 提到栈上的不算）
    for d in range(at, end):
        nm = d + 1
        if not (word(d, "let") and not word(d - 1, "if") and nm + 5 < end
                and ident(nm) and word(nm + 1, ":") and word(nm + 2, "ptr")
                and word(nm + 3, "=") and word(nm + 4, "alloc") and word(nm + 5, "(")):
            continue
        ncand += 1
        name = toks[nm].val
        if name in l0:
            continue                       # 已经在栈上：既不欠这次归还，也不挡别人
        nlive += 1
        ndecl = 0
        for k in range(at, end):
            if ident(k) and toks[k].val == name:
                if k == nm:
                    ndecl += 1
                elif word(k - 1, "let"):
                    return False           # 体内第二处声明（遮蔽）：认不清哪个是哪个
                elif word(k + 1, "="):
                    return False           # 重新赋值
                elif not (_safe_use(toks, k, safe) or _syscall_borrow_ok(toks, k)
                          or _syscall_ptr_borrow_ok(toks, k)):
                    return False
        if ndecl != 1:
            return False
        # **只查体之后** [end, fend)：体**之前**不可能用到体里声明的那个名字（作用域），
        # 所以那里出现同名不构成逃逸。
        #
        # **扫到同一层下一次同名 `let` 就停**（`#364` 的第三条边界）。语言**没有块作用
        # 域**（`docs/228` 的根），所以一个名字被**新的** `let` 重新声明之后，后面那些出现
        # 就属于**新的**那个变量，不再证明这一块出体了。停下是 **sound** 的：在那一处之前
        # 的每一次出现都还指这一块。
        #
        # **另一个块里的同名 `let` 不能当成"换了主人"**（#714）：它可能藏在一条**没跑**
        # 的分支里（体后面一个不成立的 `if { let NAME = … }`），那之后名字**没有**换主人，
        # 后面的出体使用仍然指这一块。静态上认不出那条路跑没跑 ⇒ 整格取消（保守）。
        # 深度用 `{`/`}` 数：`end` 是体自己的 `}`，扫过它之后**同一层**是 -1，嵌进一个块
        # 是 0，落回外层是 <= -2。
        #
        # 只认 `let` 这一种重声明形状（这个语言里也只有它）：认不出来的形状一律**按没重
        # 声明处理**（照旧取消），所以这条规则只可能**少**放宽、不会多放宽。
        depth = 0
        for k in range(end, fend):
            if ident(k) and toks[k].val == name:
                if word(k - 1, "let"):
                    if depth != -1:
                        return False       # 另一个块里的重声明: 那条路可能没跑
                    break                  # 同一层的重声明: 换了主人
                return False               # 出体了
            if word(k, "{"):
                depth += 1
            elif word(k, "}"):
                depth -= 1
    if nlive == 0:
        return False                       # 体内的分配都提到栈上了 -> 没什么可归还的
    return nalloc == ncand                 # 有认不出来的分配 -> 整格取消


def _l2_loop_epochs(f: Func, toks: list,
                    safe: "frozenset[str] | set[str]" = _L0_SAFE_BUILTINS) -> None:
    """把 `f` 里每个 `while`/`for` **以及 `if` 的两支**的 `l2` 填上（`docs/210` §2.3 的 L2）。

    `if` 的两支与循环体是**同一个形状的块**（`docs/210` §7 原先把它列在"没做"里），规则也
    是同一条（`_l2_ok`）—— 只是"体"换成了那一支的 token 跨度。`else` 支为空时
    `else_end == 0`，`else_end > else_at` 天然不成立，不用再加一个"有没有 else"的判断。
    """
    def walk(stmts: list) -> None:
        for s in stmts:
            if isinstance(s, While):
                s.l2 = _l2_ok(toks, s.tok_at, s.tok_end, f.tok_end, f.l0, safe)
                walk(s.body)
            elif isinstance(s, Block):
                walk(s.body)
            elif isinstance(s, For):
                s.l2 = _l2_ok(toks, s.tok_at, s.tok_end, f.tok_end, f.l0, safe)
                walk(s.body)
            elif isinstance(s, If):
                if s.then_end > s.then_at:
                    s.then_l2 = _l2_ok(toks, s.then_at, s.then_end, f.tok_end, f.l0, safe)
                if s.else_end > s.else_at:
                    s.else_l2 = _l2_ok(toks, s.else_at, s.else_end, f.tok_end, f.l0, safe)
                walk(s.then)
                walk(s.otherwise)
            elif isinstance(s, Match):
                for _, b in s.arms:
                    walk(b)

    walk(f.body)


def _collect_locals(f: Func, enums: dict | None = None,
                    funcs: dict | None = None,
                    structs: dict | None = None,
                    block_scope: bool = False) -> list[tuple[str, str, int]]:
    """按序收集需 alloca 的局部 (不含参数) 与它们的**声明行**。

    返回值是 `[(槽名, 类型, 行)]`。旧版次里槽名就是源码名、同名去重（今天的形状）；
    `block_scope=True`（`tur2027.1Alpha`）里**每个声明各占一格**：第一个叫 `x`，
    第二个叫 `x.1`，第三个 `x.2` —— 参数先占 0 号，所以体内 `let x` 从 `x.1` 起。
    同一份声明表同时写进 `f.decl_slot`（`id(AST 结点) -> 槽名`），发射器按它找槽。

    行号是 M59 的变量信息要的 (`DILocalVariable.line`); For 变量与 match 绑定按上下文推断。

    **funcs / structs 必须传进来**(2026-09-15 修): 这里要推 `match` 主体与 `for` 上下界的
    类型, 而被匹配值可能是**函数调用**、上下界可能是**字段访问** —— 给 `expr_type` 传空字典
    会让它推不出类型, 于是枚举查不到、绑定变量根本不会被收集, 后面发射期 `self.vars[bind]`
    直接 KeyError 崩掉(Python 栈回溯, 不是诊断)。当时只有 `use g()` 这种"主体是内联调用"
    的写法会踩到, 所以 `let r = g(); if let ... = r` 看着没事。
    """
    enums = enums or {}
    funcs = funcs or {}
    structs = structs or {}
    out: list[tuple[str, str, int]] = []
    f.decl_slot = {}

    if not block_scope:
        seen = {p.name for p in f.params}
        scope: dict[str, str] = {p.name: p.type for p in f.params}

        def walk(stmts: list) -> None:
            for s in stmts:
                if isinstance(s, (Let, Assign)):
                    if isinstance(s, Let):
                        if s.type == "auto" and s.expr is not None:
                            # `let x: auto = e;`（`docs/347`）：检查跑在 `prepare` 的**副本**
                            # 上，这里拿到的是原件 —— 所以推断要在发射这一侧再做一遍。
                            # 推断不出时落 `u32`：能走到这里的程序已经过了检查，那一步会先报。
                            s.type = (_auto_type(s.expr, scope, funcs, structs, {}) or "u32")
                        f.decl_slot[id(s)] = s.name
                        if s.name not in seen:
                            out.append((s.name, s.type, s.line))
                            seen.add(s.name)
                        scope[s.name] = s.type
                    # `docs/343`：`catch |e| { … }` 的错误绑定也要一格 alloca。
                    _fb = _find_node(getattr(s, "expr", None), Fallback)
                    if _fb is not None and _fb.kind == "catch_block" and _fb.bind:
                        f.decl_slot[id(_fb)] = _fb.bind
                        if _fb.bind not in seen:
                            _st = expr_type(_fb.value, scope, funcs, structs)
                            _ed = enums.get(_st) if _st else None
                            _evt = (_ed.payloads.get(_ed.variants[1])
                                    if _ed is not None and len(_ed.variants) == 2 else None)
                            if _evt:
                                out.append((_fb.bind, _evt, _fb.line))
                                seen.add(_fb.bind)
                                scope[_fb.bind] = _evt
                elif isinstance(s, If):
                    walk(s.then)
                    walk(s.otherwise)
                elif isinstance(s, While):
                    walk(s.body)
                elif isinstance(s, Block):
                    walk(s.body)
                elif isinstance(s, DomainBlock):   # docs/313：块里的 `let` 也是这一帧的
                    walk(s.body)
                elif isinstance(s, For):
                    vt = (expr_type(s.lo, scope, funcs, structs)
                          or expr_type(s.hi, scope, funcs, structs) or "u32")
                    f.decl_slot[id(s)] = s.var
                    if s.var not in seen:
                        out.append((s.var, vt, s.line))
                        seen.add(s.var)
                    scope[s.var] = vt
                    walk(s.body)
                elif isinstance(s, Match):
                    sty = expr_type(s.subject, scope, funcs, structs)
                    ed = enums.get(sty) if sty else None
                    for pat, body in s.arms:
                        if pat is not None and pat.bind and ed is not None:
                            pt = ed.payloads.get(pat.variant)
                            f.decl_slot[id(pat)] = pat.bind
                            if pt and pat.bind not in seen:
                                out.append((pat.bind, pt, pat.line))
                                seen.add(pat.bind)
                            if pt:
                                scope[pat.bind] = pt
                        walk(body)

        walk(f.body)
        return out

    # ---- 块作用域版次：每声明一格，名字带序号后缀 ----
    counts: dict[str, int] = {p.name: 0 for p in f.params}   # 参数先占 0 号
    env: list[dict[str, str]] = [{p.name: p.type for p in f.params}]

    def slot_for(name: str) -> str:
        o = counts.get(name, 0)
        counts[name] = o + 1
        return name if o == 0 else f"{name}.{o}"

    def add(node, name: str, ty: str, line: int) -> str:
        slot = slot_for(name)
        out.append((slot, ty, line))
        f.decl_slot[id(node)] = slot
        return slot

    def child() -> None:
        env.append(dict(env[-1]))

    def walk(stmts: list) -> None:
        for s in stmts:
            if isinstance(s, (Let, Assign)):
                if isinstance(s, Let):
                    if s.type == "auto" and s.expr is not None:
                        s.type = (_auto_type(s.expr, env[-1], funcs, structs, {}) or "u32")
                    # 初值在**外层**作用域里求类型；新名字声明之后才可见。
                    slot = add(s, s.name, s.type, s.line)
                    env[-1][s.name] = s.type
                _fb = _find_node(getattr(s, "expr", None), Fallback)
                if _fb is not None and _fb.kind == "catch_block" and _fb.bind:
                    _st = expr_type(_fb.value, env[-1], funcs, structs)
                    _ed = enums.get(_st) if _st else None
                    _evt = (_ed.payloads.get(_ed.variants[1])
                            if _ed is not None and len(_ed.variants) == 2 else None)
                    if _evt:
                        # `|e|` 只活在 catch 块里；槽要开，但**不进外层 env**。
                        add(_fb, _fb.bind, _evt, _fb.line)
            elif isinstance(s, If):
                child(); walk(s.then); env.pop()
                child(); walk(s.otherwise); env.pop()
            elif isinstance(s, While):
                child(); walk(s.body); env.pop()
            elif isinstance(s, Block):
                child(); walk(s.body); env.pop()
            elif isinstance(s, DomainBlock):
                child(); walk(s.body); env.pop()
            elif isinstance(s, For):
                vt = (expr_type(s.lo, env[-1], funcs, structs)
                      or expr_type(s.hi, env[-1], funcs, structs) or "u32")
                child()
                slot = add(s, s.var, vt, s.line)
                env[-1][s.var] = vt
                walk(s.body)
                env.pop()
            elif isinstance(s, Match):
                sty = expr_type(s.subject, env[-1], funcs, structs)
                ed = enums.get(sty) if sty else None
                for pat, body in s.arms:
                    child()
                    if pat is not None and pat.bind and ed is not None:
                        pt = ed.payloads.get(pat.variant)
                        if pt:
                            slot = add(pat, pat.bind, pt, pat.line)
                            env[-1][pat.bind] = pt
                    walk(body)
                    env.pop()

    walk(f.body)
    return out


def _alloc_site_map(body: list) -> dict[int, int]:
    """本函数体里**分配站点** → 序号（**源码序**），入口块按它开 spill 槽（`#1465`）。

    站点 = `alloc(…)` / `str_concat(…)` / `str_num(…)` / `str_show(…)` / `str_repr(…)`
    的 `Call` —— 与 `alloc_ir` 的各调用点一一对应。自举侧的 `alloc_sites`（token 扫）
    数的是同一批：方法调用走 `MethodCall`，不是 `Call`，所以 `p.alloc(x)` 两边都不算。

    **按源码序而不是发射序**：`defer` 会把同一个调用在每条退出路径上各发一次，按发射序
    编号会越界；按源码序则同一站点复用同一格 —— 两次发射的值本来也不会同时活着。

    为什么要它：根表登记的是**具名槽**的地址，表达式里的 SSA 临时值从来不是根 ——
    `f(tag(alloc(sz)), alloc(sz))` 的第一块活不过第二次分配里的那次收集。给每个站点
    一个槽、分配完立刻存进去，收集器就看得见它。
    """
    import dataclasses as _dc
    m: dict[int, int] = {}

    def reap(v) -> None:
        if isinstance(v, Call) and v.name in ("alloc", "str_concat", "str_num",
                                              "str_show", "str_repr", "str_pad"):
            m[id(v)] = len(m)
        if _dc.is_dataclass(v) and not isinstance(v, type):
            for fd in _dc.fields(v):
                if fd.name in ("line", "col", "off", "len"):
                    continue
                reap(getattr(v, fd.name))
        elif isinstance(v, (list, tuple)):
            for y in v:
                reap(y)

    reap(body)
    return m


def _count_lgc_windows(body: list) -> int:
    """这个函数里有多少个 `lgc start { … }` 窗口（`begin` 节点数）。入口块按它开槽。"""
    n = 0

    def walk(ss: list) -> None:
        nonlocal n
        for s in ss:
            if isinstance(s, Block):
                walk(s.body)
            elif isinstance(s, Lgc) and s.action in ("begin", "off_begin"):
                n += 1
            elif isinstance(s, If):
                walk(s.then)
                walk(s.otherwise)
            elif isinstance(s, (While, For)):
                walk(s.body)
            elif isinstance(s, Match):
                for _pat, b in s.arms:
                    walk(b)

    walk(body)
    return n


class _Ir:
    """结构化发射: alloca/load/store + 基本块; 优化交给 clang (docs/144 §3)。"""

    def __init__(self, funcs: dict, consts: dict, f: Func,
                 structs: dict | None = None, enums: dict | None = None,
                 coverage: bool = False, cov_counter: list | None = None,
                 dbg_scope: int | None = None, dbg_lines: dict | None = None,
                 dbg_meta: list | None = None, dbg_types: dict | None = None,
                 gc_alpha: bool = False, gc_auto: bool = False,
                 gc_barrier: bool = True, threads: bool = False,
                 lms_guard: bool = False, lms_reject: bool = False,
                 lms_crash: bool = False, lms_fault: bool = False,
                 tur_edition: str = potato_from.DEFAULT_EDITION,
                 gc_ctl: bool = False, tick_auto: bool = False,
                 caps: list | None = None, fn_clos: set | None = None,
                 dismemory: bool = False):
        self.funcs, self.consts, self.f = funcs, consts, f
        #: `docs/375` §3：这一档下 `print` / `syscall4p` 的指针实参**不做 ptrtoint**。
        self.dismemory = dismemory
        #: 顶层能力表（撤销位的查找要用；块域的撤销位在 `dom_rev` 里）。
        self.caps = caps or []
        #: **回边即 tick**（`docs/315` §2）：整个单元用了虚拟钟（守卫 / `tick;` / 域块）
        #: 时，每条循环回边推进一次钟。都没用的单元一个字节不发 —— 旧产物逐字节不变。
        self.tick_auto = tick_auto
        #: 本程序读的是 Tur 的哪一版（`docs/296` §1.1）。`tur_edition()` 内建取它。
        self.tur_edition = tur_edition
        #: 循环栈（Tur 2 的 `break`/`continue`）：`brk` 落点、`cond` 条件、`step` 更新步、
        #: `fstep` 区间 for 的自增三元组、`epoch` 体入口的分配器前沿。
        self.loops: list[dict] = []
        #: `defer` 的作用域栈（`docs/296` §2.3）：每层语句表一帧，元素是捕获后的 `Call`。
        self.defers: list[list] = []
        self.structs = structs or {}
        self.enums = enums or {}
        self.out: list[str] = []
        self.tmp = 0
        self.lbl = 0
        self.vars: dict[str, tuple[str, str]] = {}  # 槽名 -> (loment 类型, alloca)
        #: **块作用域版次**（`docs/353`）：`True` 时 `vars` 的键是**声明槽名**
        #: （`x` / `x.1` / `x.2`…），发射器用 `env` 把源码名解析到当前可见的那一格。
        #: 旧版次保持今天的名字即槽名，`env` 为 `None`。
        self.block_scope = block_scope_on(tur_edition)
        self.env: list[dict[str, str]] | None = (
            [{p.name: p.name for p in f.params}] if self.block_scope else None)
        #: `docs/313`：块级域实例的状态指针（审计槽号 -> SSA 名）。块入口登记、出口注销；
        #: 无状态的律不登记（守卫传 null）。
        self.dom_state: dict[int, str] = {}
        self.globals: list[str] = []                # 字符串常量等模块级声明
        #: 闭包与函数值包装的**函数体**（`docs/348`）。**不放进 `globals`** —— 那是数据
        #: 声明区；更要紧的是 `len(self.globals)` 决定 `@.str.<fn>.<n>` 的编号，把函数体
        #: 混进去会让字符串常量的名字随闭包数量漂移。单独一列，最后统一追加在**全部函数体
        #: 之后** —— 两个实现走同一条次序，逐字节判据才有一致的对照面。
        self.fn_defs: list[str] = []
        #: 本函数里生成过的闭包函数数（名字 `{f}.$lamN` 的唯一来源）。
        self.lam_n = 0
        #: 已经发过 `@__fp_<名字>` 包装的函数名（`docs/348`）。**按模块共享** —— 包装是
        #: 一条 `define`，两个函数各取一次同一个函数值就会发两条同名定义（非法 IR）。
        self.fn_clos: set[str] = fn_clos if fn_clos is not None else set()
        self.terminated = False
        self.coverage = coverage                    # M63: IR 级块覆盖
        self.cov_counter = cov_counter if cov_counter is not None else [0]
        self.cov_ids: list[int] = []
        #: 块域实例的撤销位对（审计槽号 -> `[2 x i64]` 的 SSA 名）；块入口登记、出口注销。
        #: 只有 `revocable` 的块才登记 —— 其余在调用点指向共享零格。
        self.dom_rev: dict[int, str] = {}
        self.dbg_scope = dbg_scope                  # M59: 本函数的 DISubprogram
        self.dbg_lines = dbg_lines if dbg_lines is not None else {}
        self.dbg_meta = dbg_meta                    # M59: 共享元数据行
        #: **L0 提升表**（`docs/210` §2，只在 `gc_auto_alpha` 下非空）：`{局部名: 字节数}`。
        #: 其余档**一行都不动** —— 默认档不许改变任何现有程序的产物（`docs/175` §3.4 五条之一）。
        # **L0.5 的静态站点从 `self.l0` 里拿掉**（`f.l0` 不动 —— 那是分析结果）：
        # 它们不再各自 `alloca` 一条缓冲，也不按名字登记根，整块区域由 `%l05.buf` 一次登记。
        self.l0: dict[str, int] = ({n: sz for n, sz in f.l0.items()
                                    if n not in getattr(f, "l05_static", {})}
                                   if gc_alpha else {})
        self.l05_static: dict = getattr(f, "l05_static", {}) if gc_alpha else {}
        self.l05_cap: int = getattr(f, "l05_cap", 0) if gc_alpha else 0
        #: **块内槽掩码**（`docs/210` §2.9，同样只在 alpha 档非空）：`{局部名: 掩码}`。
        #: 命中就在那条 `alloc` 之后把块头的借出标记改写成 `-(mask + 2)` —— 收集器因此
        #: 知道**这一块哪几个字要扫**。保守站点一个字节都不变（标记还是那个 `-1`）。
        self.slots: dict[str, int] = getattr(f, "slots", {}) if gc_alpha else {}
        #: **`gc_auto`**（`docs/210` §2.1 的"自动"那一档）：本帧要不要 push 根表、多少格。
        #: 与 `gc_alpha` **互斥**（两档不同时成立），所以下面那些挂点不会互相打架。
        self.gc_auto = gc_auto
        #: **`gc_auto_alpha`**（`docs/210` §2.4 的"自适应"那一档）：它**也有收集器**了 ——
        #: 此前 alpha 的 L3 残差没人收（只有分配器）。`gc_any` = 要根表/收集器的任意一档。
        self.gc_alpha = gc_alpha
        self.gc_any = gc_auto or gc_alpha
        #: **`lgc` 的 GC 时间控制**（`docs/309`）：源里出现 `lgc` 才为真。收集器、根表、
        #: 分配钩子都按 `gc_hook` 走 —— `gc_manual` 因此也能开窗收集（默认关）。
        self.gc_ctl = gc_ctl
        self.gc_hook = self.gc_any or gc_ctl
        #: **分配站点的 spill 槽**（`#1465`）：根表只登记具名槽，表达式里的 SSA 临时值
        #: 不是根 —— `f(tag(alloc(sz)), alloc(sz))` 的第一块活不过第二次分配里的收集。
        #: 每个站点一个 `ptr` 槽，分配完立刻存进去；槽本身按**具名槽**登记。
        #: 编号按**源码序**（`defer` 会把同一次调用发多次，发射序会越界；自举侧按 token
        #: 位置数，两边得到同一个序号）。
        self.gc_site_map = _alloc_site_map(f.body) if self.gc_hook else {}
        self.gc_sites = len(self.gc_site_map)
        #: 本语句已经写过的最大的槽号 + 1（0 = 本语句没分配过）。语句边界清零，
        #: 见 `stmt()` 顶上那次 `_gc_flush` —— 槽只活一条语句，不活到帧尾。
        self.gc_dirty = 0
        #: 当前打开的窗口（`begin` 的编号栈）。`return` 提前离开时按它逆序恢复。
        self.lgc_open: list[int] = []
        self.lgc_next = 0
        #: **写屏障要不要挂**：alpha 档**且这份单元真的要那块 arena**。一份把 `alloc` 全
        #: L0 提走的单元**没有堆**（`docs/210` §2.2 那句"连分配器都不剩"），而屏障引用堆
        #: —— 挂上去就是未定义符号（实测：`FujoJTOP/loment#239` 一修好，这条立刻露出来）。
        #: 与自举侧同一个判据（那边是 `heap_needed` 预扫描出来的 `s+516`）。
        self.gc_barrier = gc_barrier
        #: **这份产物起不起线程**（`#778`）：true 才在 alloc/free/根表站点发 acquire/release。
        #: false 时那些站点**一个字节都不多**（默认档的产物逐字节不变）。
        self.threads = threads
        #: **LMS 第 3/4/5 级在访存点上的三档回答**（`docs/253` §5.3/§5.4/§5.5）：
        #:   * `lms_guard`  —— 发不发那条内联界检查（g1 格：界是编译期常量）；
        #:   * `lms_reject` —— 越界的**那一条**访存跳过，程序继续（第 4 级）；
        #:   * `lms_crash`  —— 不能跳过时退出进程（第 5 级）。
        #: 三个都不开就**一条检查都不发** —— 一条没有回答的检查比没有检查更坏。
        self.lms_guard = lms_guard
        self.lms_reject = lms_reject
        self.lms_crash = lms_crash
        #: `choose lms_pangu_true`：把 g1 的越界出口从 `__loment_abort`（SIGILL=132）
        #: 换成 `__loment_fault(1)`（退出码 101）。默认关，产物逐字节不变。
        self.lms_fault = lms_fault
        #: **指针的来源**（`docs/253` §5.3 入口 B 的第一步）：`let p: ptr = alloc(N)`
        #: 且 `N` 是编译期常量 ⇒ `{p: N}`。只收**直接来自 `alloc`** 的指针：
        #: 过了 `ptr_add` / 切片 / 结构体字段的，这里是**没有**记录的 —— 保守地不发，
        #: 比"对派生指针乱发"安全（后者会把块里的数据当成块长读，后果比不检查更坏）。
        self.lms_size: dict[str, int] = {}
        self.rootk = 0
        self.regk = 0
        self.dbg_types = dbg_types if dbg_types is not None else {}  # M59: 类型 -> DIBasicType
        self.dbg_loc: int | None = None             # 当前语句的 DILocation
        self.cur_label: str | None = None           # 当前基本块标签 (phi 前驱用)

    def locals_prologue(self, f: Func, enums: dict, funcs: dict, structs: dict) -> None:
        """入口块的局部 alloca。**L0 提升的缓冲也在这一遍里发**（`docs/210` §2）。

        （两处调用点原先各抄了一遍这段循环 —— 加 L0 之后它要动两处，收成一个方法。）
        """
        for name, ty, ln in _collect_locals(f, enums, funcs, structs,
                                            self.block_scope):
            self.w(f"%{name}.addr = alloca {self.ll(ty)}")
            self.vars[name] = (ty, f"%{name}.addr")
            # DWARF 里写**源码名**（槽名带 `.N` 后缀只是 IR 内部的身份）。
            self.dbg_declare(name.split(".", 1)[0] if self.block_scope else name,
                             ty, f"%{name}.addr", ln)
            n = self.l0.get(name)
            if n:
                # 缓冲的类型是 **`[K x i64]`**，不是 `[N x i8]`：单条数组类型两个链接器都吃
                # （`ty_size` 认 `[...]`），而且**天然 8 字节对齐** —— 与 `__loment_alloc`
                # 返回的地址同对齐，于是 `store64` 那条默认对齐假设成立（`[N x i8]` 只对齐 1）。
                self.w(f"%{name}.buf = alloca [{(n + 7) // 8} x i64]")
        if self.l05_cap:
            self.w(f"%l05.buf = alloca [{self.l05_cap // 8} x i64]")
        if self.gc_ctl:
            # `lgc` 的窗口在入口块各开两个槽（保存进入前的 on / deadline）。
            for i in range(_count_lgc_windows(f.body)):
                self.w(f"%lgc.on.{i} = alloca i32")
                self.w(f"%lgc.dl.{i} = alloca i64")
        for i in range(self.gc_sites):
            # **分配站点的 spill 槽**（`#1465`）：入口清零，之后每次分配把结果写回来。
            # 清零是必需的 —— 根扫会把槽里的字当候选指针读，栈上的旧值不是指针也得像
            # 一个"不像"的值（0 让那次比较直接落空）。
            self.w(f"%gc.sp.{i} = alloca ptr")
            self.w(f"store ptr null, ptr %gc.sp.{i}")

    def _gc_flush(self) -> None:
        """语句边界：把本语句用过的 spill 槽写回 `null`（`#1465`）。

        只清 `0 .. gc_dirty-1`：那之外的槽本语句没碰过，内容在上一条语句结束时已经清过。
        """
        if not self.gc_sites or self.gc_dirty <= 0:
            return
        for k in range(self.gc_dirty):
            self.w(f"store ptr null, ptr %gc.sp.{k}")
        self.gc_dirty = 0

    def dbg_for(self, line: int) -> int | None:
        """M59: 行号 -> DILocation id (每函数一份, 由 emit_llvm 分配)。"""
        if self.dbg_scope is None or self.dbg_meta is None:
            return None
        if line not in self.dbg_lines:
            i = len(self.dbg_meta)
            self.dbg_meta.append(
                f"!{i} = !DILocation(line: {line}, column: 1, scope: !{self.dbg_scope})")
            self.dbg_lines[line] = i
        return self.dbg_lines[line]

    def dbg_ty(self, ty: str) -> int:
        """M59: 局部变量类型 -> DIBasicType (每类型一份, 跨函数共享)。"""
        if ty in self.dbg_types:
            return self.dbg_types[ty]
        if ty == "bool":
            size, enc = 8, "DW_ATE_boolean"
        elif ty == "ptr":
            size, enc = 64, "DW_ATE_address"
        elif ty in ("u8", "u16", "u32", "u64", "i8", "i16", "i32", "i64"):
            size = int(ty[1:])
            enc = "DW_ATE_signed" if ty[0] == "i" else "DW_ATE_unsigned"
        else:  # str / 切片 / 数组 / 结构体 / 枚举: 只记名字, 尺寸交给 LLVM (size: 0)
            size, enc = 0, "DW_ATE_unsigned"
        i = len(self.dbg_meta)
        self.dbg_meta.append(
            f'!{i} = !DIBasicType(name: "{ty}", size: {size}, encoding: {enc})')
        self.dbg_types[ty] = i
        return i

    def dbg_declare(self, name: str, ty: str, ptr: str, line: int, arg: int = 0) -> None:
        """M59: 变量声明点 —— DILocalVariable 元数据 + 一条 `#dbg_declare` 记录。

        用**新式调试记录**而不是旧内建 `llvm.dbg.declare`: 本工具链的 clang 22 自己发射的
        就是记录形态 (探针实测), 记录不需内建声明, 且附着于**下一条指令** —— 序言里每个
        alloca 后面总还有指令 (至少函数体或收尾的 ret), 所以位置安全。
        记录**不能**带 `!dbg` 后缀 (`self.w` 会加), 所以直接写进 self.out。
        """
        if self.dbg_scope is None or self.dbg_meta is None:
            return
        loc = self.dbg_for(line)
        if loc is None:
            return
        vt = self.dbg_ty(ty)
        i = len(self.dbg_meta)
        a = f", arg: {arg}" if arg > 0 else ""
        self.dbg_meta.append(
            f'!{i} = !DILocalVariable(name: "{name}"{a}, scope: !{self.dbg_scope}, '
            f'file: !1, line: {line}, type: !{vt})')
        self.out.append(f"  #dbg_declare(ptr {ptr}, !{i}, !DIExpression(), !{loc})")

    def cov_hit(self) -> None:
        """M63: 在每个基本块开头对 @__loment_cov[块号] 加一。"""
        if not self.coverage:
            return
        idx = self.cov_counter[0]
        self.cov_counter[0] += 1
        self.cov_ids.append(idx)
        if idx >= 256:
            raise LomError(self.f.line, 1, "覆盖计数块数超过 256 (M63 上限)")
        g, v, n = self.t(), self.t(), self.t()
        self.w(f"{g} = getelementptr inbounds [256 x i64], ptr @__loment_cov, i32 0, i32 {idx}")
        self.w(f"{v} = load i64, ptr {g}")
        self.w(f"{n} = add i64 {v}, 1")
        self.w(f"store i64 {n}, ptr {g}")

    def ll(self, t: str) -> str:
        return _ll_type(t, self.structs, self.enums)

    def t(self) -> str:
        self.tmp += 1
        return f"%t{self.tmp}"

    def l(self, tag: str) -> str:
        self.lbl += 1
        return f"L{self.lbl}_{tag}"

    def w(self, s: str) -> None:
        if self.dbg_loc is not None:
            s += f", !dbg !{self.dbg_loc}"
        self.out.append("  " + s)

    def w_raw(self, s: str) -> None:
        """追加一行**不加** `!dbg` 后缀的文本 —— 给**多行指令的续行**用。

        `!dbg` 必须挂在整条指令的末尾 (对 `switch` 就是 `]` 那一行); 逐行都挂会写出
        `switch i32 %x, label %L [, !dbg !7` 这种非法 IR —— 这是 M59 收口时抓到的既有 bug
        (旧用例只喂没有 `match` 的语料, 从未触发)。
        """
        self.out.append("  " + s)

    def label(self, name: str) -> None:
        self.out.append(f"{name}:")
        self.terminated = False
        self.cur_label = name
        self.cov_hit()

    def jump(self, name: str) -> None:
        if not self.terminated:
            self.w(f"br label %{name}")
        self.terminated = True

    # -- L2：块纪元的开与关（`docs/210` §2）
    def epoch_open(self, s) -> str | None:
        """循环体入口记下**分配器前沿**（`@__loment_off`）。回 None = 这一格没通过认证。

        值就是一条 SSA 指令，不需要 alloca —— 循环体那块标签**支配**体内的一切，
        自然也支配回边之前那个位置。
        """
        return self.epoch_open_flag(s.l2)

    def epoch_open_flag(self, ok: bool) -> str | None:
        """同上，但"这一格开不开"由**调用方算好的布尔**给 —— `if` 的两支没有语句对象可读。
        """
        if not ok:
            return None
        v = self.t()
        self.w(f"{v} = load i32, ptr @__loment_off")
        return v

    def epoch_close(self, s, sv: str | None) -> None:
        """循环体末尾**批量归还**：把前沿写回入口那一刻的值。整段一次性不存在，不扫描。

        **一条 `store` 就够**，因为规则（`_l2_ok`）要求体内**没有 `free`** —— 于是前沿在体内
        **只增不减**，末尾那个值必然 `>= sv`，写回即回退。（若体内能 `free`，这里就得取
        `min` —— 而 `min` 要 `select`，**自举镜像链接器不支持 `select`**（`lomelf.py` 的
        `lower` 里没有它），而包内链接器就是它。所以这一条既是设计也是**约束**。）

        体已经终止（`return`/`break`）时不发：那条路少归还一次，**不错**。
        """
        if sv is None or self.terminated:
            return
        self.w(f"store i32 {sv}, ptr @__loment_off")

    def type_scope(self) -> dict[str, str]:
        return {k: v[0] for k, v in self.vars.items()}

    # -- gc_auto：精确根（`docs/210` §4.2）+ 自动收集的挂点
    @staticmethod
    def _root_ty(t: str) -> bool:
        """哪些类型算"槽里有指针"：`ptr` / `str`（`{ptr,i64}`）/ 切片（同形）。

        **`struct` 与枚举的字段在本后端只装标量**（`_ll_type` 拒绝别的），所以不必递归进聚合 ——
        那条限制在这里变成一条好处。
        """
        return (t == "ptr" or t == "str" or _is_slice(t)
                or _fn_ty_split(t) is not None)

    def roots_push(self, f: Func) -> None:
        """`gc_auto`：把本帧"持有指针的槽"登记进根表。

        **槽的顺序必须与自举侧同序**（形参在前、局部按声明序）—— 那是逐字节判据的一部分。
        表满（1024 格，递归深了才可能）**点名拒**，不静默写穿。
        """
        if not self.gc_hook:
            return

        #: **栈区表**（`#1655`）：L0 提升的缓冲与 L0.5 的栈区整块登记成一条
        #: **(起点, 字数)**，不再逐字占根表格 —— 后者让一块 8 KiB 的缓冲（1024 个字）
        #: 就把 1024 格根表占满：`alloc(8192)` 在 alpha 下静默 SIGILL，16 KiB 更糟，
        #: 写穿表之后 SIGSEGV；而且每进一次函数就要写 `字数` 条根，调用热点上
        #: 是 O(缓冲大小) 的开销（`#1655` 的实测表）。
        #:
        #: 块里的字**仍然要逐字扫**（`wr64` 那种安全被调可以把任意 u64 写进去），
        #: 只是扫描点从"每次进函数"挪到"每次收集" —— 那才是该付这笔钱的地方。
        self.regk = (sum(1 for nm, (ty, _) in self.vars.items()
                         if self._root_ty(ty) and self.l0.get(nm))
                     + (1 if self.l05_cap else 0))
        #: 根表只收**具名槽**（L0 缓冲的槽里是栈地址，扫了也没用）与分配站点的 spill 槽。
        self.rootk = (sum(1 for nm, (ty, _) in self.vars.items()
                          if self._root_ty(ty) and not self.l0.get(nm))
                      + self.gc_sites)
        if self.rootk == 0 and self.regk == 0:
            return
        # `#778`：根表的游标与槽是**线程间共享**的。push/pop 各自是一段很短的
        # 临界区（不是整个调用帧）—— 线程体之间因此不会互相等，收集器也不会
        # 在两个 push 之间看到半张表。
        if self.threads:
            self.w("call void @__loment_rt_acquire()")
        if self.rootk:
            n0 = self.t()
            self.w(f"{n0} = load i32, ptr @__loment_rootn")
            i = 0
            for name, (ty, slot) in self.vars.items():
                if not self._root_ty(ty) or self.l0.get(name):
                    continue
                idx = self.t()
                self.w(f"{idx} = add i32 {n0}, {i}")
                gp = self.t()
                self.w(f"{gp} = getelementptr [1024 x i64], ptr @__loment_roots, i32 0, i32 {idx}")
                v = self.t()
                self.w(f"{v} = ptrtoint ptr {slot} to i64")
                self.w(f"store i64 {v}, ptr {gp}")
                i += 1
            # **分配站点的 spill 槽**（`#1465`）：一格一个槽的地址，与具名槽同口径 ——
            # 收集器读那一格、看它像不像堆内地址。放在最后，两边的次序才一致。
            for j in range(self.gc_sites):
                idx = self.t()
                self.w(f"{idx} = add i32 {n0}, {i}")
                gp = self.t()
                self.w(f"{gp} = getelementptr [1024 x i64], ptr @__loment_roots,"
                       f" i32 0, i32 {idx}")
                v = self.t()
                self.w(f"{v} = ptrtoint ptr %gc.sp.{j} to i64")
                self.w(f"store i64 {v}, ptr {gp}")
                i += 1
            n1 = self.t()
            self.w(f"{n1} = add i32 {n0}, {self.rootk}")
            self.w(f"store i32 {n1}, ptr @__loment_rootn")
            ov = self.t()
            self.w(f"{ov} = icmp ugt i32 {n1}, 1024")
            ok, bad = self.l("rok"), self.l("rovf")
            self.w(f"br i1 {ov}, label %{bad}, label %{ok}")
            self.terminated = True
            self.label(bad)
            self.w("call void @__loment_abort()")
            self.w("unreachable")
            self.terminated = True
            self.label(ok)
        if self.regk:
            # 越界检查**写在存之前**：`#1433` 那条"先写后查"在这里不能重演 ——
            # 一条区落在表外，写的就是隔壁的全局变量。
            g0 = self.t()
            self.w(f"{g0} = load i32, ptr @__loment_regionn")
            g1 = self.t()
            self.w(f"{g1} = add i32 {g0}, {self.regk}")
            gov = self.t()
            self.w(f"{gov} = icmp ugt i32 {g1}, 256")
            gok, gbad = self.l("gok"), self.l("gtrap")
            self.w(f"br i1 {gov}, label %{gbad}, label %{gok}")
            self.terminated = True
            self.label(gbad)
            self.w("call void @__loment_abort()")
            self.w("unreachable")
            self.terminated = True
            self.label(gok)
            r = 0
            for name, (ty, _slot) in self.vars.items():
                if not self._root_ty(ty):
                    continue
                sz = self.l0.get(name)
                if not sz:
                    continue
                k = (sz + 7) // 8
                idx = self.t()
                self.w(f"{idx} = add i32 {g0}, {r}")
                gp = self.t()
                self.w(f"{gp} = getelementptr [256 x i64], ptr @__loment_regions,"
                       f" i32 0, i32 {idx}")
                bp = self.t()
                self.w(f"{bp} = getelementptr [{k} x i64], ptr %{name}.buf, i32 0, i32 0")
                v = self.t()
                self.w(f"{v} = ptrtoint ptr {bp} to i64")
                self.w(f"store i64 {v}, ptr {gp}")
                lp = self.t()
                self.w(f"{lp} = getelementptr [256 x i64], ptr @__loment_regionl,"
                       f" i32 0, i32 {idx}")
                self.w(f"store i64 {k}, ptr {lp}")
                r += 1
            if self.l05_cap:
                k = self.l05_cap // 8
                idx = self.t()
                self.w(f"{idx} = add i32 {g0}, {r}")
                gp = self.t()
                self.w(f"{gp} = getelementptr [256 x i64], ptr @__loment_regions,"
                       f" i32 0, i32 {idx}")
                bp = self.t()
                self.w(f"{bp} = getelementptr [{k} x i64], ptr %l05.buf, i32 0, i32 0")
                v = self.t()
                self.w(f"{v} = ptrtoint ptr {bp} to i64")
                self.w(f"store i64 {v}, ptr {gp}")
                lp = self.t()
                self.w(f"{lp} = getelementptr [256 x i64], ptr @__loment_regionl,"
                       f" i32 0, i32 {idx}")
                self.w(f"store i64 {k}, ptr {lp}")
            self.w(f"store i32 {g1}, ptr @__loment_regionn")
        if self.threads:
            self.w("call void @__loment_rt_release()")

    def _lgc_stmt(self, s: Lgc) -> None:
        """`lgc` 的一条语句（`docs/309`）。窗口是 `begin` / `close` 两个兄弟节点。"""
        if s.action == "pause":
            if not self.terminated:
                self.w("store i32 0, ptr @__loment_gc_on")
            return
        if s.action == "resume":
            if not self.terminated:
                self.w("store i32 1, ptr @__loment_gc_on")
            return
        if s.action == "close":
            if not self.terminated and self.lgc_open:
                self._lgc_restore_one(self.lgc_open.pop())
            return
        if s.action == "off_begin":
            # `lgc end { … }`：与 `lgc start { … }` 对称的**短暂暂停**（`docs/309`）。
            # 保存 on/deadline，块内置 0，`close` 恢复 —— 自动档里"这一段先别收"。
            if self.terminated:
                return
            idx = self.lgc_next
            self.lgc_next += 1
            on = self.t()
            self.w(f"{on} = load i32, ptr @__loment_gc_on")
            self.w(f"store i32 {on}, ptr %lgc.on.{idx}")
            dl = self.t()
            self.w(f"{dl} = load i64, ptr @__loment_gc_deadline")
            self.w(f"store i64 {dl}, ptr %lgc.dl.{idx}")
            self.w("store i32 0, ptr @__loment_gc_on")
            self.lgc_open.append(idx)
            return
        if self.terminated:
            return
        idx = self.lgc_next
        self.lgc_next += 1
        on = self.t()
        self.w(f"{on} = load i32, ptr @__loment_gc_on")
        self.w(f"store i32 {on}, ptr %lgc.on.{idx}")
        dl = self.t()
        self.w(f"{dl} = load i64, ptr @__loment_gc_deadline")
        self.w(f"store i64 {dl}, ptr %lgc.dl.{idx}")
        self.w("store i32 1, ptr @__loment_gc_on")
        if s.budget is not None:
            val = int(s.budget.value)
            if val == 0:
                # 0 = 不限时：不读时钟，也不留预算。
                self.w("store i64 0, ptr @__loment_gc_deadline")
            else:
                bv = str(val & 0xFFFFFFFFFFFFFFFF)
                now = self.t()
                self.w(f"{now} = call i64 @__loment_now_ns()")
                add = self.t()
                self.w(f"{add} = add i64 {now}, {bv}")
                self.w(f"store i64 {add}, ptr @__loment_gc_deadline")
        self.lgc_open.append(idx)

    def _lgc_restore_one(self, idx: int) -> None:
        on = self.t()
        self.w(f"{on} = load i32, ptr %lgc.on.{idx}")
        self.w(f"store i32 {on}, ptr @__loment_gc_on")
        dl = self.t()
        self.w(f"{dl} = load i64, ptr %lgc.dl.{idx}")
        self.w(f"store i64 {dl}, ptr @__loment_gc_deadline")

    def lgc_restore_all(self) -> None:
        """`return` / 函数末尾：所有打开的窗口按逆序恢复（`docs/309`）。"""
        while self.lgc_open:
            self._lgc_restore_one(self.lgc_open.pop())

    def l1_free(self, names) -> None:
        """`gc_auto_alpha` 的 **L1**：把这些名字的块还掉（`docs/210` §2.5）。

        发的 IR 与用户手写 `free(NAME);` **逐字节同形**（先一条 `load ptr`，再 `call
        void @__loment_free(ptr %t)`）—— 参考侧那句在 `builtin` 的 `free` 分支里，
        这里照抄同一形状，两个实现才对得上。
        """
        for name in names or ():
            _, slot = self.vars[name]
            t = self.t()
            self.w(f"{t} = load ptr, ptr {slot}")
            if self.threads:
                self.w("call void @__loment_rt_acquire()")
            self.w(f"call void @__loment_free(ptr {t})")
            if self.threads:
                self.w("call void @__loment_rt_release()")

    def roots_pop(self) -> None:
        """离开本帧：把根表与栈区表的游标都退回去（与 `roots_push` 成对）。"""
        if not self.gc_hook or (self.rootk == 0 and self.regk == 0):
            return
        if self.threads:
            self.w("call void @__loment_rt_acquire()")
        if self.rootk:
            n = self.t()
            self.w(f"{n} = load i32, ptr @__loment_rootn")
            m = self.t()
            self.w(f"{m} = sub i32 {n}, {self.rootk}")
            self.w(f"store i32 {m}, ptr @__loment_rootn")
        if self.regk:
            gn = self.t()
            self.w(f"{gn} = load i32, ptr @__loment_regionn")
            gm = self.t()
            self.w(f"{gm} = sub i32 {gn}, {self.regk}")
            self.w(f"store i32 {gm}, ptr @__loment_regionn")
        if self.threads:
            self.w("call void @__loment_rt_release()")

    # -- 表达式 -> (loment 类型, 值)
    def _addr_of(self, e, line: int, auto_deref: bool = True) -> tuple[str, str]:
        """一个**有地址的表达式**的 `(类型, 指针)`（`docs/299` 的借用与写穿用）。

        v1 收三种：变量、字段、带 `*` 的解引用。字段上的借用先要拿到那块字段的
        地址 —— 这与 `Assign` / `FieldAccess` 走同一个 GEP。

        `auto_deref`：字段访问要（`r.field` / `&r.field` 里 `r: &Foo` 自动解一层），
        而 `&r` **不能**解 —— 否则 `&r` 与 `r` 是同一个值，`&&T` 就消失了。
        """
        if isinstance(e, Ident):
            ty, ptr = self.vars[self.slot_of(e.name)]
            if auto_deref and _is_ref(ty):
                v = self.t()
                self.w(f"{v} = load ptr, ptr {ptr}")
                return _ref_elem(ty), v
            return ty, ptr
        if isinstance(e, Un) and e.op == "*":
            # `&*p`：p 已经是那个地址。`ptr` 按字节（`u8`）算。
            ty, v = self.expr(e.expr)
            et = "u8" if ty == "ptr" else (_ref_elem(ty) if _is_ref(ty) else ty)
            return et, v
        if isinstance(e, FieldAccess):
            aty, aptr = self._addr_of(e.obj, e.line, True)
            st = self.structs.get(aty)
            if st is None:
                raise LomError(e.line, 1, f"{_display_ty(aty)} 不是结构体")
            idx = next((i for i, (fn, _) in enumerate(st.fields) if fn == e.name), None)
            if idx is None:
                raise LomError(e.line, 1, f"结构体 {_display_ty(aty)} 没有字段 {e.name}")
            ft = st.fields[idx][1]
            gp = self.t()
            self.w(f"{gp} = getelementptr inbounds {self.ll(aty)}, ptr {aptr}, i32 0, i32 {idx}")
            return ft, gp
        raise LomError(line, 1, "借用的目标必须是变量、字段或 `*p`")

    def expr(self, e, want: str | None = None) -> tuple[str, str]:
        if isinstance(e, (Perform, Handle, Resume)):
            raise LomError(getattr(e, "line", 1), 1,
                           "这个后端还没有实现效应处理器的运行期（docs/341 的 A3）")
        if isinstance(e, Raw):
            return e.ty, e.val
        if isinstance(e, Fallback):
            return self._fallback_expr(e)
        if isinstance(e, GenOf):  # docs/320 S1：读对象代
            _, iv = self.expr(e.expr, "u32")
            v64 = self.t()
            self.w(f"{v64} = zext i32 {iv} to i64")
            st = self.state_ptr(CAP_KIND_ID["revision"], e.is_block, e.cap_id)
            r = self.t()
            self.w(f"{r} = call i64 @__loment_gen_read(ptr {st}, i64 {v64}, "
                   f"i64 {e.lo}, i64 {e.hi}, i64 {e.flags})")
            return "u64", r
        if isinstance(e, IntLit):
            if want == "ptr":  # M73: 空指针字面量
                return "ptr", "null"
            ty = want or "i32"
            if ty in INT_TYPES or ty == "bool":
                return ty, str(_wrap_int(e.value, ty))
            return ty, str(e.value)
        if isinstance(e, BoolLit):
            return "i1", ("1" if e.value else "0")
        if isinstance(e, Ident):
            if e.name not in self.vars and e.name in self.funcs:
                # 函数名在值位置（`docs/348`）：值 = 指向它的**闭包记录全局**的指针。
                return self._fn_value(e.name, e.line)
            if e.name in self.consts:  # 常量在生成期内联
                ty, val = self.consts[e.name]
                if ty == "str":
                    # 字符串常量（`docs/342`）：与字面量**同一段**发 —— 每个使用点一个
                    # `.str.<fn>.<n>` 常量，编号按出现顺序，与自举侧的准备扫描对齐。
                    return "str", self._str_lit_ir(val)
                if ty in INT_TYPES or ty == "bool":
                    val = _wrap_int(val, ty)
                return ty, str(val)
            _slot = self.slot_of(e.name)
            if _slot not in self.vars:
                raise LomError(e.line, 1, f"未解析的变量 {e.name} —— 后端拿到的单元不完整")
            ty, ptr = self.vars[_slot]
            r = self.t()
            self.w(f"{r} = load {self.ll(ty)}, ptr {ptr}")
            return ty, r
        if isinstance(e, Un):
            if e.op == "*":  # `docs/299`：解引用一层（`ptr` 按字节读）
                ty, v = self.expr(e.expr)
                et = "u8" if ty == "ptr" else (_ref_elem(ty) if _is_ref(ty) else ty)
                r = self.t()
                self.w(f"{r} = load {self.ll(et)}, ptr {v}")
                return et, r
            if e.op in ("&", "&mut") and isinstance(e.expr, Ident) \
                    and e.expr.name not in self.vars and e.expr.name in self.funcs:
                return self._fn_value(e.expr.name, e.line)
            if e.op in ("&", "&mut"):  # M3/M4: 数组 -> 切片值；其余 -> 借用指针
                # `docs/299`：非数组的借用是一个**指针**（指向那块地方）。切片的形状
                # 不变（ptr + len），因为切片本来就是借用视图。
                aty, aptr = self._addr_of(e.expr, e.line, False)
                if _is_array(aty):
                    p0 = self.t()
                    self.w(f"{p0} = getelementptr inbounds {self.ll(aty)}, ptr {aptr}, i32 0, i32 0")
                    v1 = self.t()
                    self.w(f"{v1} = insertvalue {{ ptr, i64 }} undef, ptr {p0}, 0")
                    v2 = self.t()
                    self.w(f"{v2} = insertvalue {{ ptr, i64 }} {v1}, i64 {_array_len(aty)}, 1")
                    st = f"mut [{_array_elem(aty)}]" if e.op == "&mut" else f"[{_array_elem(aty)}]"
                    return st, v2
                st = f"&mut {aty}" if e.op == "&mut" else f"&{aty}"
                return st, aptr
            ty, v = self.expr(e.expr, want)
            it = _ir_t(ty)
            r = self.t()
            if e.op == "-":
                self.w(f"{r} = sub {it} 0, {v}")
            elif it == "i1":
                self.w(f"{r} = xor i1 {v}, true")
            else:
                self.w(f"{r} = xor {it} {v}, -1")
            return ty, r
        if isinstance(e, Bin):
            return self.binop(e, want)
        if isinstance(e, StrLit):
            return "str", self._str_lit_ir(e.value)
        if isinstance(e, Cast):  # 整数/布尔转换
            # **整数字面量 `as iN`：字面量的值就是值**（#694）。不能再走下面
            # `self.expr(e.expr, None)` 那条"无期望类型 ⇒ 按 i32 定宽"的路：
            # `253402300800 as i64` 会先被截成 32 位（-769664）再 zext，得到
            # 4294197632。按目标宽度直接发，值才是原文写的那个。自举侧
            # `expr_atom` 的整数字面量分支同一处一起改，IR 要保持逐字节相同。
            if isinstance(e.expr, IntLit) and e.type in INT_TYPES:
                return e.type, str(_wrap_int(e.expr.value, e.type))
            st = expr_type(e.expr, self.type_scope(), self.funcs, {})
            _, v = self.expr(e.expr, None)
            if st == e.type:
                return e.type, v
            if st == "ptr" and e.type in ("u64", "i64"):  # M67: 指针转整数
                r = self.t()
                self.w(f"{r} = ptrtoint ptr {v} to {self.ll(e.type)}")
                return e.type, r
            # M83: 整数 -> 指针 (brk/mmap 取内存)。**整型字面量也算** —— 它的类型是 None,
            # 不特判就会落到下面那条通用分支发成 `zext i32 0 to ptr`, 而 zext 产不出指针,
            # 那是**非法 LLVM**。镜发的是 `inttoptr i32 0 to ptr` (字面量按默认宽度 u32),
            # 这条对齐它。2026-09-15 由 lompi 的 `0 as ptr` 实测抓到。
            if e.type == "ptr" and (st in INT_TYPES or (st is None and isinstance(e.expr, IntLit))):
                r = self.t()
                self.w(f"{r} = inttoptr {self.ll(st or 'u32')} {v} to ptr")
                return "ptr", r
            si, di = self.ll(st or "u32"), self.ll(e.type)
            if si == di:  # 同宽异名 (u64 <-> i64): LLVM 里是同一个类型, 再 cast 是非法 IR
                return e.type, v
            sw, dw = _bit_width(st or "u32"), _bit_width(e.type)
            op = "trunc" if dw < sw else ("sext" if (st in _SIGNED) else "zext")
            r = self.t()
            self.w(f"{r} = {op} {si} {v} to {di}")
            return e.type, r
        if isinstance(e, Lambda):
            return self._lambda_expr(e, want)
        if isinstance(e, MethodCall):  # M8: 静态派发 / C2 虚派发
            fn = self.funcs.get(e.mangled)
            if fn is None:
                raise LomError(e.line, 1, f"native: 未解析的方法 {e.name}")
            slot = getattr(e, "virtual_slot", None)
            if slot is not None:
                oty = expr_type(e.obj, self.type_scope(), self.funcs, self.structs)
                if oty and _is_ref(oty):
                    _, ov = self.expr(e.obj, oty)
                else:
                    _, ov = self._addr_of(e.obj, e.line, True)
                cls = e.virtual_class
                vtp = self.t()
                self.w(f"{vtp} = getelementptr inbounds {self.ll(cls)}, ptr {ov}, i32 0, i32 0")
                vt = self.t()
                self.w(f"{vt} = load ptr, ptr {vtp}")
                fpp = self.t()
                self.w(f"{fpp} = getelementptr i64, ptr {vt}, i32 {slot}")
                raw = self.t()
                self.w(f"{raw} = load i64, ptr {fpp}")
                fp = self.t()
                self.w(f"{fp} = inttoptr i64 {raw} to ptr")
                args = [f"ptr {ov}"]
                for a, p in zip(e.args, fn.params[1:]):
                    _, av = self.expr(a, p.type)
                    args.append(f"{self.ll(p.type)} {av}")
                if fn.ret == "()":
                    self.w(f"call void {fp}({', '.join(args)})")
                    return "()", ""
                r = self.t()
                self.w(f"{r} = call {self.ll(fn.ret)} {fp}({', '.join(args)})")
                return fn.ret, r
            rty = fn.params[0].type
            oty = expr_type(e.obj, self.type_scope(), self.funcs, self.structs)
            if _is_ref(rty) and not (oty and _is_ref(oty)):
                # 类方法的接收者是 `self: &T`：调用点传的是一个**值**，取它的地址
                # （`docs/345` §1.1 的 `self` 规则 —— 与字段访问的自动解引用同一条）。
                _, ov = self._addr_of(e.obj, e.line, True)
            elif not _is_ref(rty) and oty and _is_ref(oty) and _deref_type(oty) == rty:
                # 反过来：值是 `&T`、方法按值收 `T`（impl 的旧约定）—— 解一层再传。
                _, p = self.expr(e.obj, oty)
                ov = self.t()
                self.w(f"{ov} = load {self.ll(rty)}, ptr {p}")
            else:
                _, ov = self.expr(e.obj, rty)
            args = [f"{self.ll(rty)} {ov}"]
            for a, p in zip(e.args, fn.params[1:]):
                _, av = self.expr(a, p.type)
                args.append(f"{self.ll(p.type)} {av}")
            if fn.ret == "()":
                self.w(f"call void @{fn.name}({', '.join(args)})")
                return "()", ""
            r = self.t()
            self.w(f"{r} = call {self.ll(fn.ret)} @{fn.name}({', '.join(args)})")
            return fn.ret, r
        if isinstance(e, Call) and self.slot_of(e.name) in self.vars:
            _vt = self.vars[self.slot_of(e.name)][0]
            _vtf = _fn_ty_split(_vt)
            if _vtf is not None:
                # 间接调用（`docs/348`）：值 = 指向闭包记录的指针；记录第 0 字是代码地址，
                # 第 1 字起是捕获。被调函数的约定是 `(ptr env, 实参…)`。
                _fargs, _fret = _vtf
                _rec = self.t()
                self.w(f"{_rec} = load ptr, ptr {self.vars[self.slot_of(e.name)][1]}")
                _ci = self.t()
                self.w(f"{_ci} = load i64, ptr {_rec}")
                _code = self.t()
                self.w(f"{_code} = inttoptr i64 {_ci} to ptr")
                _env = self.t()
                self.w(f"{_env} = getelementptr i8, ptr {_rec}, i64 8")
                _as = [f"ptr {_env}"]
                for a, wt in zip(e.args, _fargs):
                    _, av = self.expr(a, wt)
                    _as.append(f"{self.ll(wt)} {av}")
                if _fret == "()":
                    self.w(f"call void {_code}({', '.join(_as)})")
                    return "()", ""
                _r = self.t()
                self.w(f"{_r} = call {self.ll(_fret)} {_code}({', '.join(_as)})")
                return _fret, _r
        if isinstance(e, Call) and (_builtin_sig(e) is not None or e.name == "slice_len"):
            return self.builtin(e)
        if isinstance(e, Call):
            fn = self.funcs.get(e.name)
            if fn is None:
                raise LomError(e.line, 1, f"未知函数 {e.name} —— 后端拿到的单元不完整")
            if len(e.args) != len(fn.params):
                raise LomError(e.line, 1, f"{e.name} 的实参个数不符")
            args = []
            for a, p in zip(e.args, fn.params):
                _, av = self.expr(a, p.type)
                args.append(f"{self.ll(p.type)} {av}")
            if fn.ret == "()":  # void 调用不能带名字
                self.w(f"call void @{fn.name}({', '.join(args)})")
                return "()", ""
            r = self.t()
            self.w(f"{r} = call {self.ll(fn.ret)} @{fn.name}({', '.join(args)})")
            return fn.ret, r
        if isinstance(e, StructLit):
            # 非 `let` 位置的结构体字面量（构造器里 `return S { … }`）：按**聚合值**
            # 逐字段 `insertvalue`。`let` 那一支仍走内存（`stmt()` 里的特例），
            # 因为它要地址来写字段/取借用。
            st = self.structs.get(e.name)
            if st is None:
                raise LomError(e.line, 1, f"{_display_ty(e.name)} 不是结构体")
            inits = dict(e.inits)
            agg = "undef"
            sty = self.ll(e.name)
            if getattr(st, "is_class", False) and st.fields and \
                    st.fields[0][0] == CLASS_VTABLE_FIELD:
                if getattr(st, "class_vtable", None) and not getattr(st, "class_abstract", False):
                    vt = self.t()
                    self.w(f"{vt} = call ptr @{_class_vt_sym(st.name)}()")
                else:
                    vt = "null"
                r = self.t()
                self.w(f"{r} = insertvalue {sty} {agg}, ptr {vt}, 0")
                agg = r
            for i, (fn, ft) in enumerate(st.fields):
                if getattr(st, "is_class", False) and fn == CLASS_VTABLE_FIELD:
                    continue
                if fn not in inits:
                    raise LomError(e.line, 1, f"结构体 {e.name} 缺字段 {fn}")
                _, fv = self.expr(inits[fn], ft)
                r = self.t()
                self.w(f"{r} = insertvalue {sty} {agg}, {self.ll(ft)} {fv}, {i}")
                agg = r
            return e.name, agg
        if isinstance(e, FieldAccess):
            # `r.field`：`r` 是 `&Foo` 时自动解一层（`docs/299` §3.4）。
            ft, gp = self._addr_of(e, e.line, True)
            r = self.t()
            self.w(f"{r} = load {self.ll(ft)}, ptr {gp}")
            return ft, r
        if isinstance(e, Index):
            if isinstance(e.obj, FieldAccess):
                # `c.data[0]`：切片/数组**字段**取下标（零拷贝视图的读法）。
                fty, faddr = self._addr_of(e.obj, e.line, True)
                if _is_slice(fty):
                    sv = self.t()
                    self.w(f"{sv} = load {{ ptr, i64 }}, ptr {faddr}")
                    p = self.t()
                    self.w(f"{p} = extractvalue {{ ptr, i64 }} {sv}, 0")
                    et = _slice_elem(fty)
                    it, iv = self.expr(e.idx)
                    self.auto_guards(e, it, iv)
                    g = self.t()
                    self.w(f"{g} = getelementptr inbounds {self.ll(et)}, ptr {p}, {self.ll(it)} {iv}")
                    r = self.t()
                    self.w(f"{r} = load {self.ll(et)}, ptr {g}")
                    return et, r
                if _is_array(fty):
                    et = _array_elem(fty)
                    it, iv = self.expr(e.idx)
                    self.auto_guards(e, it, iv)
                    gp = self.t()
                    self.w(f"{gp} = getelementptr inbounds {self.ll(fty)}, ptr {faddr}, i32 0, {self.ll(it)} {iv}")
                    r = self.t()
                    self.w(f"{r} = load {self.ll(et)}, ptr {gp}")
                    return et, r
                raise LomError(e.line, 1, "对非数组/切片类型取下标")
            if not isinstance(e.obj, Ident):
                raise LomError(e.line, 1, "native: 只支持变量取下标")
            ty, ptr = self.vars[self.slot_of(e.obj.name)]
            # `p: &[u32; 2]` 的 `p[0]`：先解一层借用，再按数组取下标（`docs/299`）。
            if _is_ref(ty) and (_is_array(_ref_elem(ty)) or _is_slice(_ref_elem(ty))):
                pv = self.t()
                self.w(f"{pv} = load ptr, ptr {ptr}")
                ty, ptr = _ref_elem(ty), pv
            if _is_slice(ty):
                et = _slice_elem(ty)
                _, sv = self.expr(e.obj, ty)
                p = self.t()
                self.w(f"{p} = extractvalue {{ ptr, i64 }} {sv}, 0")
                it, iv = self.expr(e.idx)          # 下标**自己的类型**（见下面那处注释）
                self.auto_guards(e, it, iv)
                g = self.t()
                self.w(f"{g} = getelementptr inbounds {self.ll(et)}, ptr {p}, {self.ll(it)} {iv}")
                r = self.t()
                self.w(f"{r} = load {self.ll(et)}, ptr {g}")
                return et, r
            if not _is_array(ty):
                raise LomError(e.line, 1, f"{_display_ty(ty)} 不是数组")
            et = _array_elem(ty)
            # **下标按它自己的类型发**，不写死 `i32`。`self.expr` 对 `Ident` 返回的是变量
            # **自己的**类型（`want` 只管字面量），所以 `i: u64` 的 `a[i]` 拿到的是一个
            # **i64 值** —— 塞进写死 `i32` 的 GEP 就是**不合法的 LLVM IR**。
            # `lomelf` 按 GEP 里写的类型去读下标（`tools/lomelf.py:799`），于是**悄悄截成
            # 32 位**照跑，所以这个 bug 一直没露；clang 不宽容，当场拒（见 `docs/212` §4）。
            it, iv = self.expr(e.idx)
            self.auto_guards(e, it, iv)
            gp = self.t()
            self.w(f"{gp} = getelementptr inbounds {self.ll(ty)}, ptr {ptr}, i32 0, {self.ll(it)} {iv}")
            r = self.t()
            self.w(f"{r} = load {self.ll(et)}, ptr {gp}")
            return et, r
        if isinstance(e, EnumPath):
            ed = self.enums.get(e.enum)
            if ed is None or e.variant not in ed.variants:
                raise LomError(e.line, 1, f"未知枚举变体 {e.enum}::{e.variant}")
            idx = ed.variants.index(e.variant)
            if not ed.payloads:
                return e.enum, str(idx)
            et = self.ll(e.enum)  # 带载荷枚举的无载荷变体: 只写 tag
            a = self.t()
            self.w(f"{a} = insertvalue {et} undef, i32 {idx}, 0")
            return e.enum, a
        if isinstance(e, EnumCtor):
            ed = self.enums.get(e.enum)
            if ed is None or e.variant not in ed.variants:
                raise LomError(e.line, 1, f"未知枚举变体 {e.enum}::{e.variant}")
            pt = ed.payloads.get(e.variant)
            if pt is None:
                raise LomError(e.line, 1, f"{e.enum}::{e.variant} 没有载荷")
            et = self.ll(e.enum)
            _, pv = self.expr(e.arg, pt)
            a = self.t()
            self.w(f"{a} = insertvalue {et} undef, i32 {ed.variants.index(e.variant)}, 0")
            if self.ll(pt) == "i64":
                b = self.t()
                self.w(f"{b} = insertvalue {et} {a}, i64 {pv}, 1")
            else:
                ext = "sext" if pt in _SIGNED else "zext"
                c = self.t()
                self.w(f"{c} = {ext} {self.ll(pt)} {pv} to i64")
                b = self.t()
                self.w(f"{b} = insertvalue {et} {a}, i64 {c}, 1")
            return e.enum, b
        raise LomError(getattr(e, "line", 1), 1, f"native 后端不支持该表达式: {type(e).__name__}")

    def _fn_value(self, name: str, line: int) -> tuple[str, str]:
        """函数名当值（`docs/348`）：全局闭包记录 `@{name}.clo` + 一个内部包装。

        包装把统一的 `(ptr env, 实参…)` 约定接回直接调用 —— 这样**函数值与闭包在
        运行期是同一种东西**，调用点只有一条路。
        """
        f = self.funcs[name]
        fnty = _fn_ty_make([p.type for p in f.params], f.ret)
        if name not in self.fn_clos:
            self.fn_clos.add(name)
            ps = "".join(f", {self.ll(p.type)} %a{i}"
                         for i, p in enumerate(f.params))
            aa = ", ".join(f"{self.ll(p.type)} %a{i}"
                           for i, p in enumerate(f.params))
            if f.ret == "()":
                body = (f"define internal void @__fp_{name}(ptr %env{ps}) {{\n"
                        f"entry:\n  call void @{name}({aa})\n  ret void\n}}")
            else:
                body = (f"define internal {self.ll(f.ret)} @__fp_{name}(ptr %env{ps}) {{\n"
                        f"entry:\n  %r = call {self.ll(f.ret)} @{name}({aa})\n"
                        f"  ret {self.ll(f.ret)} %r\n}}")
            self.fn_defs.append(body)
        # 值 = 一条 8 字节记录（只有代码地址）。用分配器而不是全局常量：全局常量要
        # `ptrtoint` 初值，两只链接器都得为它加一条初值形式；分配器这条路运行期与
        # 闭包**完全同形**，链接器一行都不用动。
        rec = self.t()
        self.w(f"{rec} = call ptr @__loment_alloc(i32 8)")
        ci = self.t()
        self.w(f"{ci} = ptrtoint ptr @__fp_{name} to i64")
        self.w(f"store i64 {ci}, ptr {rec}")
        return fnty, rec

    def _lambda_fn(self, lam, args: list[str], ret: str) -> str:
        """为一个闭包发一条 `(ptr env, 形参…)` 的内部函数；返回函数名。"""
        self.lam_n += 1
        name = f"__lam_{self.f.name}_{self.lam_n}"
        # 形参与捕获都按**源里的名字**绑定（`%x.addr`），不用 `%p0` 这类序号名。
        # 理由是同一条 IR 两个实现都要发得出来：自举侧的变量模型是**按名字的**
        # （`load <T>, ptr %x.addr`），序号名要它在每个取值点做一次"这个名字的地址是哪个
        # 临时值"的查表 —— 那是个到处都得改的耦合。按名字绑定之后，闭包体与普通函数体
        # **同形**，两边各自用自己现成的那一套就够了。
        ps = "".join(f", {self.ll(t)} %{n}" for n, t in lam.params)
        fake = Func(name, [Param(n, t) for n, t in lam.params], ret, [], lam.line)
        ir = _Ir(self.funcs, self.consts, fake, self.structs, self.enums,
                 self.coverage, self.cov_counter, None, None, None, None,
                 self.gc_alpha, self.gc_auto, self.gc_barrier, self.threads,
                 self.lms_guard, self.lms_reject, self.lms_crash, self.lms_fault,
                 self.tur_edition,
                 self.gc_ctl, self.tick_auto, self.caps, self.fn_clos,
                 self.dismemory)
        ir.out.append(f"; {name} -> {ret}")
        ir.out.append(f"define internal {ir.ll(ret)} @{name}(ptr %__env{ps}) {{")
        ir.out.append("entry:")
        ir.cur_label = "entry"
        for n, t in lam.params:
            slot = f"%{n}.addr"
            ir.w(f"{slot} = alloca {ir.ll(t)}")
            ir.w(f"store {ir.ll(t)} %{n}, ptr {slot}")
            ir.vars[n] = (t, slot)
        for k, (n, t, by_ref) in enumerate(lam.captures):
            cp = ir.t()
            ir.w(f"{cp} = getelementptr i8, ptr %__env, i64 {8 * k}")
            if by_ref:
                # 按借捕获：那个名字的**地址**就是捕获值本身 —— 直接用同形的名字绑定。
                ap = f"%{n}.addr"
                ir.w(f"{ap} = load ptr, ptr {cp}")
                ir.vars[n] = (t, ap)
            else:
                v = ir.t()
                ir.w(f"{v} = load {ir.ll(t)}, ptr {cp}")
                slot = f"%{n}.addr"
                ir.w(f"{slot} = alloca {ir.ll(t)}")
                ir.w(f"store {ir.ll(t)} {v}, ptr {slot}")
                ir.vars[n] = (t, slot)
            # 闭包体内按**源名**绑定（`%n.addr`）：块作用域版次里 `slot_of` 也要能解到它。
            if ir.env is not None:
                ir.env[0][n] = n
        ir.roots_push(fake)
        _, v = ir.expr(lam.body, ret)
        if not ir.terminated:
            ir.roots_pop()
            ir.w("ret void" if ret == "()" else f"ret {ir.ll(ret)} {v}")
        ir.out.append("}")
        self.fn_defs.append("\n".join(ir.out))
        self.fn_defs += ir.fn_defs          # 嵌套闭包: 内层先发射, 跟着外层一起走
        return name

    def _lambda_expr(self, lam, want: str | None = None) -> tuple[str, str]:
        """闭包值（`docs/348`）：堆上一条 `{code, 捕获…}` 记录，值就是它的指针。

        **捕获集在这里重算**：`check()` 走的是 `prepare()` 之后的**副本**，它写下的
        `captures` 到不了发射器（同一条流水线上 `Fallback.ty` 这类字段也一样）。
        发射器的 `self.vars` 才是"此刻真的有哪些变量"的事实来源。
        """
        # 形参类型也可能只在**期望类型**里（`apply((x) => …)`）：与检查器同一条规则，
        # 但要在发射器里重做一遍 —— `check()` 写的是 `prepare()` 之后的副本。
        if any(t is None for _, t in lam.params):
            wf = _fn_ty_split(want) if want is not None else None
            if wf is not None and len(wf[0]) == len(lam.params):
                lam.params = [(n, t if t is not None else wf[0][k])
                              for k, (n, t) in enumerate(lam.params)]
        free: set[str] = set()
        _free_idents(lam.body, free)
        refs: set[str] = set()
        _ref_idents(lam.body, refs)
        pnames = {n for n, _ in lam.params}
        lam.captures = [(n, self.vars[self.slot_of(n)][0], n in refs)
                        for n in sorted(free)
                        if n not in pnames and self.slot_of(n) in self.vars]
        fnty = expr_type(lam, self.type_scope(), self.funcs, self.structs)
        if fnty is None and want is not None:
            # 体是**整数字面量**时 `expr_type` 给不出返回类型（字面量按上下文定宽）：
            # 期望类型就是答案，前提是形参表对得上。
            wf = _fn_ty_split(want)
            if wf is not None and len(wf[0]) == len(lam.params):
                fnty = want
        if fnty is None:
            raise LomError(lam.line, 1, "闭包的类型定不出来 —— 后端拿到的单元不完整")
        args, ret = _fn_ty_split(fnty)
        name = self._lambda_fn(lam, args, ret)
        n = len(lam.captures) + 1
        rec = self.t()
        self.w(f"{rec} = call ptr @__loment_alloc(i32 {8 * n})")
        code = self.t()
        self.w(f"{code} = ptrtoint ptr @{name} to i64")
        self.w(f"store i64 {code}, ptr {rec}")
        for k, (nm, t, by_ref) in enumerate(lam.captures):
            cp = self.t()
            self.w(f"{cp} = getelementptr i8, ptr {rec}, i64 {8 * (k + 1)}")
            if by_ref:
                _, addr = self._addr_of(Ident(nm, lam.line), lam.line, False)
                self.w(f"store ptr {addr}, ptr {cp}")
            else:
                _, val = self.expr(Ident(nm, lam.line), t)
                self.w(f"store {self.ll(t)} {val}, ptr {cp}")
        return fnty, rec

    def upcast(self, v: str, frm: str | None, to: str) -> str:
        """把 `v`（类型 `frm`）抬到公共类型 `to`；已经同型就原样返回。

        **只会是 `zext`/`sext`，永远不会 `trunc`** —— 公共类型按定义装得下两个值
        （`_common_type`），收窄的那一侧轮不到：真没有公共类型时，checker 已经
        报 E001 了，发射器走不到这儿。

        与 `expr()` 里 `Cast` 那一支同一套算法（`si == di` 那条短路也在那儿）：
        `u64` 与 `i64` 在 LLVM 里是**同一个类型**，再 cast 一次是非法 IR。"""
        if frm not in INT_TYPES or to not in INT_TYPES or frm == to:
            return v
        si, di = self.ll(frm), self.ll(to)
        if si == di:
            return v
        r = self.t()
        self.w(f"{r} = {'sext' if frm in _SIGNED else 'zext'} {si} {v} to {di}")
        return r

    def binop(self, e: Bin, want: str | None) -> tuple[str, str]:
        scope = self.type_scope()
        lt = expr_type(e.left, scope, self.funcs, {})
        rt = expr_type(e.right, scope, self.funcs, {})
        if e.op in ("==", "!=") and (lt == "ptr" or rt == "ptr"):  # M73: 指针比较
            _, a = self.expr(e.left, "ptr")
            _, b = self.expr(e.right, "ptr")
            r = self.t()
            self.w(f"{r} = icmp {e.op} ptr {a}, {b}")
            return "bool", r
        if lt == "ptr" and e.op in ("+", "-") and rt != "ptr":  # M73: 指针算术 (字节)
            _, a = self.expr(e.left, "ptr")
            _, n = self.expr(e.right, "u64")
            if e.op == "-":
                nn = self.t()
                self.w(f"{nn} = sub i64 0, {n}")
                n = nn
            r = self.t()
            self.w(f"{r} = getelementptr inbounds i8, ptr {a}, i64 {n}")
            return "ptr", r
        # 结果的宽度 = 两侧的**公共类型**（`_common_type`），**不是左操作数** ——
        # `#133` 就是这一处：`x:i32 + y:i64` 原先按左边的 i32 定型，右边那个 i64 值
        # 没转就塞进 `add i32`，于是同一个子表达式一处等于 2³¹、一处为负。
        # 有一侧是字面量（类型 None）时维持原样：它按上下文定宽，公共类型取另一侧。
        # **移位除外**：`<<`/`>>` 的右操作数是移位量，任何整型都收，结果类型只看左边
        # （与 `expr_type` 那一支同一条）。
        ct = None
        if lt in INT_TYPES and rt in INT_TYPES and e.op not in ("<<", ">>"):
            ct = _common_type(lt, rt)
        # `want` 只在**是整数类型**时才算定宽期望：bool/str/ptr 上下文里的字面量算术
        # 落 1 位或 {ptr,i64} 运算是灾难（自举侧 `want_is_int` 的注释记着同一条）。
        w = want if want in INT_TYPES else None
        ty = (ct or lt or rt or w)
        if ty is None:
            # 两侧都没有类型：常量算术里出现**负值**时按有符号定宽。
            # `if -1 < 0 {…}` 以前落 `icmp ult i32 -1, 0`（假），而 C/Go/Python/Rust
            # 都说真 —— #237 的第二处根。字面量本身是负的就该按 i32 读。
            lv, rv = _const_int(e.left), _const_int(e.right)
            ty = "i32" if ((lv is not None and lv < 0) or (rv is not None and rv < 0)) else "u32"
        it = _ir_t(ty)
        signed = ty in _SIGNED
        op = e.op
        if op in ("&&", "||"):
            # M27: 短路 (phi) —— 右操作数仅在需要时求值
            _, a = self.expr(e.left, "bool")
            rhs_l, short_l, end_l = self.l("sc_rhs"), self.l("sc_short"), self.l("sc_end")
            if op == "&&":
                self.w(f"br i1 {a}, label %{rhs_l}, label %{short_l}")
            else:
                self.w(f"br i1 {a}, label %{short_l}, label %{rhs_l}")
            self.terminated = True
            self.label(rhs_l)
            _, b = self.expr(e.right, "bool")
            rhs_pred = self.cur_label or "entry"
            self.jump(end_l)
            self.label(short_l)
            self.jump(end_l)
            self.label(end_l)
            short_v = "false" if op == "&&" else "true"
            r = self.t()
            self.w(f"{r} = phi i1 [ {b}, %{rhs_pred} ], [ {short_v}, %{short_l} ]")
            return "bool", r
        la, a = self.expr(e.left, ty)
        a = self.upcast(a, la, ty)
        rb, b = self.expr(e.right, ty)
        b = self.upcast(b, rb, ty)
        r = self.t()
        if op in ("==", "!="):
            self.w(f"{r} = icmp {'eq' if op == '==' else 'ne'} {it} {a}, {b}")
            return "bool", r
        if op in ("<", "<=", ">", ">="):
            m = {("<", False): "ult", ("<=", False): "ule", (">", False): "ugt", (">=", False): "uge",
                 ("<", True): "slt", ("<=", True): "sle", (">", True): "sgt", (">=", True): "sge"}[op, signed]
            self.w(f"{r} = icmp {m} {it} {a}, {b}")
            return "bool", r
        ins = {"+": "add", "-": "sub", "*": "mul", "&": "and", "|": "or", "^": "xor"}.get(op)
        if ins:
            self.w(f"{r} = {ins} {it} {a}, {b}")
            return ty, r
        if op in ("/", "%"):
            ins = ("sdiv" if signed else "udiv") if op == "/" else ("srem" if signed else "urem")
            # M18: 除零 = 运行时 trap (与 Rust 路径的 panic 对齐)
            z = self.t()
            self.w(f"{z} = icmp eq {it} {b}, 0")
            ok_l, trap_l, end_l = self.l("dok"), self.l("dtrap"), self.l("dend")
            self.w(f"br i1 {z}, label %{trap_l}, label %{ok_l}")
            self.terminated = True
            self.label(trap_l)
            self.w("call void @__loment_abort()")
            self.w("unreachable")
            self.terminated = True
            self.label(ok_l)
            self.w(f"{r} = {ins} {it} {a}, {b}")
            self.jump(end_l)
            self.label(end_l)
            return ty, r
        if op in ("<<", ">>"):
            ins = "shl" if op == "<<" else ("ashr" if signed else "lshr")
            self.w(f"{r} = {ins} {it} {a}, {b}")
            return ty, r
        raise LomError(e.line, 1, f"这个后端不支持运算符 {op}")

    # -- 内建 (M1/M2)
    def alloc_ir(self, size_var: str, site: object) -> str:
        """分配 `size_var` 字节, 返回指针 (alloc 与 str_concat 共用, M15/M2)。

        走运行期的 `__loment_alloc`（bump + 地址序空闲链表 + 拆分 + 前沿回退）——
        **不再是内联的纯 bump**：`free` 兑现之后，分配与回收必须是同一份状态的读写者，
        而"只涨不落的前沿 + 什么都不做的 free"正是 `docs/175` §3.4 点名的那个形状
        （**允诺却不兑现**）。

        **触发也发在这里**（`#367`）：它原先在 `alloc` 的**调用点**上，而 `str_concat`
        走的是这个函数、不经过那一处 —— 于是拼接分配的字节**不计入**那个计数器，
        只拼字符串的程序**一次收集都不跑**（`gc_auto_alpha` 也救不了：它的自适应阈值与
        空间触发都住在 `__loment_maybe_collect` 里，而那个函数一次都不会被调用）。
        挪到这儿之后**每一次**分配都计数；发的是同一段文本、同一顺序、同一个实参，
        所以只含 `alloc` 的程序产物字节**完全不变**。
        """
        if self.threads:
            # `#778`：分配器与收集器是**线程间共享**的状态。线程程序里整段
            # （计数 + 可能发生的收集 + 分配）都在同一把运行期锁里 —— 收集因此
            # 不可能与另一次 `alloc`/`free` 交错。非线程程序的产物逐字节不变。
            self.w("call void @__loment_rt_acquire()")
        if self.gc_ctl:
            # `lgc` 档：先过开关与预算，再问原来的钩子（原函数一行不改）。
            self.w(f"call void @__loment_maybe_collect_ctl(i32 {size_var})")
        elif self.gc_any:
            # 先问一句"该收了没有"—— 收在**分配之前**，所以不需要"分配失败再重试"那条路，
            # 也就不必动 `__loment_alloc` 一个字节（另外两档的产物因此逐字节不变）。
            self.w(f"call void @__loment_maybe_collect(i32 {size_var})")
        p = self.t()
        self.w(f"{p} = call ptr @__loment_alloc(i32 {size_var})")
        if self.gc_sites:
            # **先把结果存进本帧的 spill 槽**（`#1465`）：这个值接下来可能在寄存器里
            # 活过下一次分配，而根表只看得见槽 —— 不存就等于把一块活着的内存交给收集器。
            # 槽按**源码序**编号（与自举侧按 token 位置数出来的那个号一致），
            # 并在本语句结束时清掉（`_gc_flush`）。
            k = self.gc_site_map[id(site)]
            self.w(f"store ptr {p}, ptr %gc.sp.{k}")
            self.gc_dirty = max(self.gc_dirty, k + 1)
        if self.threads:
            self.w("call void @__loment_rt_release()")
        return p

    def _lms_fixed_size(self, e) -> int | None:
        """`alloc(<常量>)` 的那个常量 —— 字面量或模块常量；别的形状返回 `None`。

        **只认这两种**：界必须是**编译期常量**才落得进 g1 格（`docs/253` §5.3 那张表）；
        运行期算出来的尺寸落 g2（要一条动态比较），这一轮不做。
        """
        if isinstance(e, IntLit):
            return e.value
        if isinstance(e, Ident):
            c = self.consts.get(e.name)
            if c is not None and isinstance(c[1], int):
                return c[1]
        return None

    def _lms_guard_site(self, e: Call) -> int | None:
        """这一处访存要不要发 g1 检查；要的话返回块的**载荷字节数**。

        三个条件缺一不可：第 3 级开着、至少有一级能对它作出回答（拒/崩）、
        而且这个指针**直接来自** `alloc(<常量>)`。过了 `ptr_add` 的、切片的、
        结构体字段的指针这里**没有记录** —— 保守地不发，比把块里的数据当块长读安全。
        """
        if not self.lms_guard or not (self.lms_reject or self.lms_crash):
            return None
        a0 = e.args[0] if e.args else None
        if not isinstance(a0, Ident):
            return None
        return self.lms_size.get(self.slot_of(a0.name))

    def _lms_fatal(self, kind: int) -> str:
        """越界出口：盘古档换成带 kind 的 fault（退出码 100+kind），否则保持 132。"""
        if self.lms_fault:
            return f"call void @__loment_fault(i32 {kind})"
        return "call void @__loment_abort()"

    def _str_lit_ir(self, text: str) -> str:
        """一个字符串常量的 IR：注册 `.str.<fn>.<n>` + 造 `{ ptr, i64 }` 值。

        普通字面量与**字符串常量**（`docs/342`）共用它 —— 两边的 `.str` 编号因此
        与出现顺序一一对应（自举侧的准备扫描数的是同一批）。
        """
        b = text.encode("utf-8")
        name = f"@.str.{self.f.name}.{len(self.globals)}"
        esc = "".join(f"\\{x:02X}" for x in b)
        self.globals.append(
            f'{name} = private unnamed_addr constant [{len(b)} x i8] c"{esc}"'
        )
        p = self.t()
        self.w(f"{p} = getelementptr inbounds [{len(b)} x i8], ptr {name}, i64 0, i64 0")
        v = self.t()
        self.w(f"{v} = insertvalue {{ ptr, i64 }} undef, ptr {p}, 0")
        v2 = self.t()
        self.w(f"{v2} = insertvalue {{ ptr, i64 }} {v}, i64 {len(b)}, 1")
        return v2

    def _str_num_ir(self, av: str, ty: str | None, e: Call) -> str:
        """整型 → 十进制 `str`（`docs/337`）。`str_show` / `str_repr` 的整型分支共用它。"""
        signed = 1 if ty is not None and ty.startswith("i") else 0
        bits = {"u8": 8, "i8": 8, "u16": 16, "i16": 16,
                "u32": 32, "i32": 32, "u64": 64, "i64": 64}.get(ty or "", 32)
        if bits == 64:
            wv = av
        else:
            wv = self.t()
            irm = {"u8": "i8", "i8": "i8", "u16": "i16", "i16": "i16",
                   "u32": "i32", "i32": "i32", "u64": "i64", "i64": "i64"}
            self.w(f"{wv} = {'sext' if signed else 'zext'} "
                   f"{irm.get(ty or '', 'i32')} {av} to i64")
        p = self.alloc_ir("24", e)
        ln = self.t()
        self.w(f"{ln} = call i32 @__loment_num_to_dec(ptr {p}, i64 {wv}, i32 {signed})")
        ln64 = self.t()
        self.w(f"{ln64} = sext i32 {ln} to i64")
        v1 = self.t()
        self.w(f"{v1} = insertvalue {{ ptr, i64 }} undef, ptr {p}, 0")
        v2 = self.t()
        self.w(f"{v2} = insertvalue {{ ptr, i64 }} {v1}, i64 {ln64}, 1")
        return v2

    def _str_repr_ir(self, sv: str, e: Call) -> str:
        """`str` 的调试表示：`"` + 转义 + `"`（`docs/341`）。"""
        p, n = self.t(), self.t()
        self.w(f"{p} = extractvalue {{ ptr, i64 }} {sv}, 0")
        self.w(f"{n} = extractvalue {{ ptr, i64 }} {sv}, 1")
        cap = self.t()
        self.w(f"{cap} = shl i64 {n}, 1")
        cap2 = self.t()
        self.w(f"{cap2} = add i64 {cap}, 2")
        cap32 = self.t()
        self.w(f"{cap32} = trunc i64 {cap2} to i32")
        b = self.alloc_ir(cap32, e)
        ln = self.t()
        self.w(f"{ln} = call i64 @__loment_str_repr(ptr {b}, ptr {p}, i64 {n})")
        v1 = self.t()
        self.w(f"{v1} = insertvalue {{ ptr, i64 }} undef, ptr {b}, 0")
        v2 = self.t()
        self.w(f"{v2} = insertvalue {{ ptr, i64 }} {v1}, i64 {ln}, 1")
        return v2

    def builtin(self, e: Call) -> tuple[str, str]:
        """str_len / str_eq / str_concat / str_byte / slice_len 的 IR 降级。"""
        if e.name == "alloc":  # M15: bump 分配器
            _, sz = self.expr(e.args[0], "u32")
            return "ptr", self.alloc_ir(sz, e)
        if e.name == "free":
            _, p = self.expr(e.args[0], "ptr")
            if self.threads:
                self.w("call void @__loment_rt_acquire()")
            self.w(f"call void @__loment_free(ptr {p})")
            if self.threads:
                self.w("call void @__loment_rt_release()")
            return "u32", "0"
        if e.name == "load8":
            n = self._lms_guard_site(e)
            _, pv = self.expr(e.args[0], "ptr")
            _, ov = self.expr(e.args[1], "u32")
            if n is not None:
                ok, bad = self.l("lmsok"), self.l("lmsbad")
                c = self.t()
                self.w(f"{c} = icmp ult i32 {ov}, {n}")
                self.w(f"br i1 {c}, label %{ok}, label %{bad}")
                self.terminated = True
                self.label(bad)
                join = None
                if self.lms_reject and not self.lms_fault:
                    # **第 4 级**（`docs/253` §5.4）：这一条 `load` 被拒，值取 0，
                    # 控制流**从它继续** —— 赔进去的是这一条指令，不是这个进程。
                    join = self.l("lmsjoin")
                    self.w(f"br label %{join}")
                else:
                    # **第 5 级**：拒不了就崩。盘古档带 kind（`docs/363`）。
                    self.w(self._lms_fatal(1))
                    self.w("unreachable")
                self.terminated = True
                self.label(ok)
                g = self.t()
                self.w(f"{g} = getelementptr i8, ptr {pv}, i32 {ov}")
                b8 = self.t()
                self.w(f"{b8} = load i8, ptr {g}")
                z = self.t()
                self.w(f"{z} = zext i8 {b8} to i32")
                if join is None:
                    return "u32", z
                self.w(f"br label %{join}")
                self.terminated = True
                self.label(join)
                r = self.t()
                self.w(f"{r} = phi i32 [ 0, %{bad} ], [ {z}, %{ok} ]")
                return "u32", r
            g = self.t()
            self.w(f"{g} = getelementptr i8, ptr {pv}, i32 {ov}")
            b8 = self.t()
            self.w(f"{b8} = load i8, ptr {g}")
            r = self.t()
            self.w(f"{r} = zext i8 {b8} to i32")
            return "u32", r
        if e.name == "store8":
            n = self._lms_guard_site(e)
            _, pv = self.expr(e.args[0], "ptr")
            _, ov = self.expr(e.args[1], "u32")
            _, vv = self.expr(e.args[2], "u8")
            join = None
            if n is not None:
                ok, bad = self.l("lmsok"), self.l("lmsbad")
                c = self.t()
                self.w(f"{c} = icmp ult i32 {ov}, {n}")
                self.w(f"br i1 {c}, label %{ok}, label %{bad}")
                self.terminated = True
                self.label(bad)
                if self.lms_reject and not self.lms_fault:
                    join = self.l("lmsjoin")
                    self.w(f"br label %{join}")
                else:
                    self.w(self._lms_fatal(1))
                    self.w("unreachable")
                self.terminated = True
                self.label(ok)
            g = self.t()
            self.w(f"{g} = getelementptr i8, ptr {pv}, i32 {ov}")
            if self.gc_barrier:
                # **写屏障**（`docs/210` §2.7）：分代那一档的小回收不扫老年代，而老块里可能
                # 存着指向年轻代的指针 —— 写一次就记一次卡。**只在 alpha 档发**：`gc_auto`
                # 老实做全量，不带这条税（两档的差别因此仍然是一个可测的事实）。
                # 挂在这里而不是 `__loment_alloc` 上，是因为**指针是这么写进堆里的**：
                # 一个 8 字节值由 8 条 `store8` 拼出来（`store64` 在 `bytes.lomt` 里就是这么
                # 写的），所以"字节级"就是这道屏障唯一能看见的粒度 —— 好在**卡是 64 B**，
                # 8 条 `store8` 无论怎么跨都落在同一张或相邻两三张卡里，一张都不会漏。
                self.w(f"call void @__loment_wb(ptr {g})")
            self.w(f"store i8 {vv}, ptr {g}")
            if join is not None:
                self.w(f"br label %{join}")
                self.terminated = True
                self.label(join)
            return "u32", "0"
        if e.name == "atomic_add":  # M21
            _, pv = self.expr(e.args[0], "ptr")
            _, vv = self.expr(e.args[1], "u32")
            r = self.t()
            if self.gc_barrier:
                self.w(f"call void @__loment_wb(ptr {pv})")   # 同上：它也是一次写堆
            self.w(f"{r} = atomicrmw add ptr {pv}, i32 {vv} seq_cst")
            return "u32", r
        if e.name in ("get_bits", "set_bits"):  # M22: 位域
            _, bv = self.expr(e.args[0], "u8")
            _, sv = self.expr(e.args[1], "u32")
            _, wv = self.expr(e.args[2], "u32")
            one = self.t()
            self.w(f"{one} = zext i8 1 to i16")
            w16 = self.t()
            self.w(f"{w16} = trunc i32 {wv} to i16")
            shl = self.t()
            self.w(f"{shl} = shl i16 {one}, {w16}")
            sub = self.t()
            self.w(f"{sub} = sub i16 {shl}, 1")
            mask = self.t()
            self.w(f"{mask} = trunc i16 {sub} to i8")
            if e.name == "get_bits":
                s8 = self.t()
                self.w(f"{s8} = trunc i32 {sv} to i8")
                shr = self.t()
                self.w(f"{shr} = lshr i8 {bv}, {s8}")
                r = self.t()
                self.w(f"{r} = and i8 {shr}, {mask}")
                return "u8", r
            _, vv = self.expr(e.args[3], "u8")
            nsh = self.t()
            self.w(f"{nsh} = trunc i32 {sv} to i8")
            shm = self.t()
            self.w(f"{shm} = shl i8 {mask}, {nsh}")
            nm = self.t()
            self.w(f"{nm} = xor i8 {shm}, -1")
            cleared = self.t()
            self.w(f"{cleared} = and i8 {bv}, {nm}")
            masked = self.t()
            self.w(f"{masked} = and i8 {vv}, {mask}")
            shifted = self.t()
            self.w(f"{shifted} = shl i8 {masked}, {nsh}")
            r = self.t()
            self.w(f"{r} = or i8 {cleared}, {shifted}")
            return "u8", r
        if e.name in ("inb", "outb"):  # M20: 仅 Rust 路径
            raise LomError(e.line, 1, f"native: {e.name} 暂未在 IR 后端实现 (M20 仅 Rust 路径)")
        if e.name == "str_ptr":  # M67
            _, sv = self.expr(e.args[0], "str")
            p = self.t()
            self.w(f"{p} = extractvalue {{ ptr, i64 }} {sv}, 0")
            return "ptr", p
        if e.name in ("ptr_add", "ptr_sub"):  # M73
            _, pv = self.expr(e.args[0], "ptr")
            _, nv = self.expr(e.args[1], "u32")
            n64 = self.t()
            self.w(f"{n64} = zext i32 {nv} to i64")
            if e.name == "ptr_sub":
                nn = self.t()
                self.w(f"{nn} = sub i64 0, {n64}")
                n64 = nn
            r = self.t()
            self.w(f"{r} = getelementptr inbounds i8, ptr {pv}, i64 {n64}")
            return "ptr", r
        if e.name == "print_num" and getattr(e, "tur2", False):
            # `docs/296` §2.7：十进制、无堆（运行期函数里 24 字节栈缓冲）、一次 write。
            # 进位/符号/回绕都在 `__loment_print_num` 里，调用点只有一条 `call`。
            # 实参是**任意整型**：按它自己的类型求值，再按符号扩到 i64。没有类型的两半
            # 与语言里别处同侧 —— **单个字面量**落 i32（有符号，`expr(IntLit, None)` 那条），
            # **其余无类型表达式**落 u32（参考实现 `Bin` 的 `want or "u32"` 那条）。
            a0 = e.args[0]
            lit = isinstance(a0, IntLit) or (
                isinstance(a0, Un) and a0.op == "-" and isinstance(a0.expr, IntLit))
            at, v = self.expr(a0, "i32" if lit else "u32")
            if at in ("u8", "u16", "u32"):
                r0 = self.t()
                self.w(f"{r0} = zext {self.ll(at)} {v} to i64")
                v = r0
            elif at in ("i8", "i16", "i32"):
                r0 = self.t()
                self.w(f"{r0} = sext {self.ll(at)} {v} to i64")
                v = r0
            r = self.t()
            self.w(f"{r} = call i32 @__loment_print_num(i64 {v})")
            return "u32", r
        if e.name == "print":  # 写 stdout: write(1, ptr, len)
            _, sv = self.expr(e.args[0], "str")
            p = self.t()
            self.w(f"{p} = extractvalue {{ ptr, i64 }} {sv}, 0")
            ln = self.t()
            self.w(f"{ln} = extractvalue {{ ptr, i64 }} {sv}, 1")
            if self.dismemory:
                # `docs/375` §3：dismemory 下令牌不能 ptrtoint —— 直接把 `ptr` 交给 asm。
                r = self.t()
                self.w(f'{r} = call i64 asm sideeffect "syscall", '
                       f'"={{ax}},{{ax}},{{di}},{{si}},{{dx}},~{{cx}},~{{r11}},~{{memory}}"'
                       f"(i64 1, i64 1, ptr {p}, i64 {ln})")
            else:
                pi = self.t()
                self.w(f"{pi} = ptrtoint ptr {p} to i64")
                r = self.t()
                self.w(f'{r} = call i64 asm sideeffect "syscall", '
                       f'"={{ax}},{{ax}},{{di}},{{si}},{{dx}},~{{cx}},~{{r11}},~{{memory}}"'
                       f"(i64 1, i64 1, i64 {pi}, i64 {ln})")
            t = self.t()
            self.w(f"{t} = trunc i64 {r} to i32")
            return "u32", t
        if e.name == "tur_edition":  # 本程序读的是哪一版 Tur（`docs/296` §1.1）
            # 元数据全局由 `emit_llvm` 每份产物发一次；值在 `LOMENT-TUR:` 之后。
            n = len(self.tur_edition)
            p = self.t()
            self.w(f'{p} = getelementptr inbounds [{_TUR_MAGIC_LEN + n + 1} x i8], '
                   f'ptr @{_TUR_SYM}, i64 0, i64 {_TUR_MAGIC_LEN}')
            v = self.t()
            self.w(f"{v} = insertvalue {{ ptr, i64 }} undef, ptr {p}, 0")
            v2 = self.t()
            self.w(f"{v2} = insertvalue {{ ptr, i64 }} {v}, i64 {n}, 1")
            return "str", v2
        if e.name == "syscall4":  # M67: Linux 系统调用
            vals = [self.expr(a, "u64")[1] for a in e.args]
            r = self.t()
            self.w(f'{r} = call i64 asm sideeffect "syscall", '
                   f'"={{ax}},{{ax}},{{di}},{{si}},{{dx}},~{{cx}},~{{r11}},~{{memory}}"'
                   f"(i64 {vals[0]}, i64 {vals[1]}, i64 {vals[2]}, i64 {vals[3]})")
            return "i64", r
        if e.name == "syscall4p":  # docs/375：第三槽是 ptr，**没有 ptrtoint**
            v0 = self.expr(e.args[0], "u64")[1]
            v1 = self.expr(e.args[1], "u64")[1]
            _pt, vp = self.expr(e.args[2], "ptr")
            v3 = self.expr(e.args[3], "u64")[1]
            r = self.t()
            self.w(f'{r} = call i64 asm sideeffect "syscall", '
                   f'"={{ax}},{{ax}},{{di}},{{si}},{{dx}},~{{cx}},~{{r11}},~{{memory}}"'
                   f"(i64 {v0}, i64 {v1}, ptr {vp}, i64 {v3})")
            return "i64", r
        if e.name == "syscall6p":
            v0 = self.expr(e.args[0], "u64")[1]
            v1 = self.expr(e.args[1], "u64")[1]
            _pt, vp = self.expr(e.args[2], "ptr")
            v3 = self.expr(e.args[3], "u64")[1]
            v4 = self.expr(e.args[4], "u64")[1]
            v5 = self.expr(e.args[5], "u64")[1]
            r = self.t()
            self.w(f'{r} = call i64 asm sideeffect "syscall", '
                   f'"={{ax}},{{ax}},{{di}},{{si}},{{dx}},{{r10}},{{r8}},~{{cx}},~{{r11}},'
                   f'~{{memory}}"'
                   f"(i64 {v0}, i64 {v1}, ptr {vp}, i64 {v3}, i64 {v4}, i64 {v5})")
            return "i64", r
        if e.name == "syscall6":  # M72: nr + a0..a4 (r10/r8)
            vals = [self.expr(a, "u64")[1] for a in e.args]
            r = self.t()
            self.w(f'{r} = call i64 asm sideeffect "syscall", '
                   f'"={{ax}},{{ax}},{{di}},{{si}},{{dx}},{{r10}},{{r8}},~{{cx}},~{{r11}},'
                   f'~{{memory}}"'
                   f"(i64 {vals[0]}, i64 {vals[1]}, i64 {vals[2]}, i64 {vals[3]}, "
                   f"i64 {vals[4]}, i64 {vals[5]})")
            return "i64", r
        if e.name == "syscall7":  # M72+: 六个实参寄存器用满（多一个 r9）
            vals = [self.expr(a, "u64")[1] for a in e.args]
            r = self.t()
            self.w(f'{r} = call i64 asm sideeffect "syscall", '
                   f'"={{ax}},{{ax}},{{di}},{{si}},{{dx}},{{r10}},{{r8}},{{r9}},~{{cx}},~{{r11}},'
                   f'~{{memory}}"'
                   f"(i64 {vals[0]}, i64 {vals[1]}, i64 {vals[2]}, i64 {vals[3]}, "
                   f"i64 {vals[4]}, i64 {vals[5]}, i64 {vals[6]})")
            return "i64", r
        if e.name == "thread_spawn":  # M84: 真线程 —— 入口是**编译期的名字**
            # **入口名不求值**（它不是表达式，是编译期的名字）：只走它后面那三个实参。
            # 顺序是**从左到右**（栈顶、实参、完成通知地址）—— 自举侧 `arg1` 只能按 token
            # 顺序求值，两边要产生同一套临时值编号就得同序。
            a_stk = self.expr(e.args[1], "u64")[1]
            a_arg = self.expr(e.args[2], "u64")[1]
            a_done = self.expr(e.args[3], "u64")[1]
            ent = e.args[0].value
            # `#778`：**在 `clone` 之前**把"这台进程起过线程"记下来。从这一刻起
            # `maybe_collect` 不再收（`_IR_RT_THREADS` 的注释里写了为什么是单调的）。
            self.w("store i32 1, ptr @__loment_rt_threads")
            r = self.t()
            # 这条 asm 的名字是**两个词**（`thread_spawn @入口`）：链接器按第一个词分派、
            # 从第二个词里取符号。约束里的 `{r9}` / `{si}` / `{r12}` 不是 Linux 的系统调用
            # 约定 —— 它只是"哪个操作数先算进哪个寄存器"的声明，`lomelf` 照它取参、自己发
            # 机器码。`r12` 存完成通知地址：它是**唯一**能把一个值安全带过 `clone` 又不与
            # `clone` 自己那五个实参寄存器（rdi/rsi/rdx/r10/r8）冲突的位置。
            self.w(f'{r} = call i64 asm sideeffect "thread_spawn @{ent}", '
                   f'"={{ax}},{{si}},{{r9}},{{r12}},'
                   f'~{{di}},~{{dx}},~{{r10}},~{{r8}},~{{cx}},~{{r11}},~{{memory}}"'
                   f"(i64 {a_stk}, i64 {a_arg}, i64 {a_done})")
            return "i64", r
        if e.name == "panic":  # M19
            self.expr(e.args[0], "u32")
            self.w("call void @__loment_abort()")
            self.w("unreachable")
            self.terminated = True
            self.label(self.l("dead"))
            return "u32", "0"
        if e.name == "slice_len":
            # 结构体表**要带上**：`slice_len(c.data)` 的类型要从字段表里查出来，
            # 传空表会把它当成"不知道"并发出一个常量 0（2026-11-09 实测：游标程序
            # 的 `slice_len(c.data) + c.data[0]` 跑出 1 而不是 3）。
            at = expr_type(e.args[0], self.type_scope(), self.funcs, self.structs)
            # `p: &[T; N]` 的长度就是 N：解一层借用后按数组取常量（`docs/299` §3.4）。
            at = _deref_type(at)
            if at and _is_slice(at):
                _, sv = self.expr(e.args[0], at)
                p = self.t()
                self.w(f"{p} = extractvalue {{ ptr, i64 }} {sv}, 1")
            else:
                p = str(_array_len(at)) if at and _is_array(at) else "0"
            r = self.t()
            self.w(f"{r} = trunc i64 {p} to i32")
            return "u32", r
        if e.name == "str_len":
            _, sv = self.expr(e.args[0], "str")
            p = self.t()
            self.w(f"{p} = extractvalue {{ ptr, i64 }} {sv}, 1")
            r = self.t()
            self.w(f"{r} = trunc i64 {p} to i32")
            return "u32", r
        if e.name == "str_eq":
            _, a = self.expr(e.args[0], "str")
            _, b = self.expr(e.args[1], "str")
            ap, al = self.t(), self.t()
            self.w(f"{ap} = extractvalue {{ ptr, i64 }} {a}, 0")
            self.w(f"{al} = extractvalue {{ ptr, i64 }} {a}, 1")
            bp, bl = self.t(), self.t()
            self.w(f"{bp} = extractvalue {{ ptr, i64 }} {b}, 0")
            self.w(f"{bl} = extractvalue {{ ptr, i64 }} {b}, 1")
            le = self.t()
            self.w(f"{le} = icmp eq i64 {al}, {bl}")
            chk, neq, end = self.l("seq"), self.l("sneq"), self.l("send")
            self.w(f"br i1 {le}, label %{chk}, label %{neq}")
            self.terminated = True
            self.label(chk)
            c = self.t()
            self.w(f"{c} = call i32 @__loment_memcmp(ptr {ap}, ptr {bp}, i64 {al})")
            z = self.t()
            self.w(f"{z} = icmp eq i32 {c}, 0")
            self.jump(end)
            self.label(neq)
            self.jump(end)
            self.label(end)
            r = self.t()
            self.w(f"{r} = phi i1 [ {z}, %{chk} ], [ false, %{neq} ]")
            return "bool", r
        # M2: str_concat —— 拼到 bump 堆上 (v0 不做回收, 与 Rust 路径的 leak 同语义)
        if e.name == "str_concat":
            _, a = self.expr(e.args[0], "str")
            _, b = self.expr(e.args[1], "str")
            ap, al = self.t(), self.t()
            self.w(f"{ap} = extractvalue {{ ptr, i64 }} {a}, 0")
            self.w(f"{al} = extractvalue {{ ptr, i64 }} {a}, 1")
            bp, bl = self.t(), self.t()
            self.w(f"{bp} = extractvalue {{ ptr, i64 }} {b}, 0")
            self.w(f"{bl} = extractvalue {{ ptr, i64 }} {b}, 1")
            n = self.t()
            self.w(f"{n} = add i64 {al}, {bl}")
            nu = self.t()
            self.w(f"{nu} = trunc i64 {n} to i32")   # 堆计数是 u32
            p = self.alloc_ir(nu, e)
            self.w(f"call void @__loment_memcpy(ptr {p}, ptr {ap}, i64 {al})")
            g = self.t()
            self.w(f"{g} = getelementptr i8, ptr {p}, i64 {al}")
            self.w(f"call void @__loment_memcpy(ptr {g}, ptr {bp}, i64 {bl})")
            v1 = self.t()
            self.w(f"{v1} = insertvalue {{ ptr, i64 }} undef, ptr {p}, 0")
            v2 = self.t()
            self.w(f"{v2} = insertvalue {{ ptr, i64 }} {v1}, i64 {n}, 1")
            return "str", v2
        # 2026.3: str_num —— 十进制写进一块 24 字节的堆块，返回 str（`docs/337`）
        if e.name == "str_num":
            ty, av = self.expr(e.args[0])
            return "str", self._str_num_ir(av, ty, e)
        # 2026.3: 插值的宽度 / 补零（`docs/341` §7）：`n < w` 才分配 `w` 字节并填充，
        # 否则原样返回 —— 与 Python 的 `{x:>5}` 同义（不截断）。
        if e.name == "str_pad":
            _, sv = self.expr(e.args[0], "str")
            _, wv = self.expr(e.args[1], "u32")
            _, fv = self.expr(e.args[2], "u8")
            _, av = self.expr(e.args[3], "u32")
            p, n = self.t(), self.t()
            self.w(f"{p} = extractvalue {{ ptr, i64 }} {sv}, 0")
            self.w(f"{n} = extractvalue {{ ptr, i64 }} {sv}, 1")
            w64 = self.t()
            self.w(f"{w64} = zext i32 {wv} to i64")
            lt = self.t()
            self.w(f"{lt} = icmp ult i64 {n}, {w64}")
            pad, keep, join = self.l("spad"), self.l("spin"), self.l("spout")
            self.w(f"br i1 {lt}, label %{pad}, label %{keep}")
            self.terminated = True
            self.label(pad)
            b = self.alloc_ir(wv, e)
            self.w(f"call void @__loment_pad(ptr {b}, ptr {p}, i64 {n}, i64 {w64}, "
                   f"i8 {fv}, i32 {av})")
            v1 = self.t()
            self.w(f"{v1} = insertvalue {{ ptr, i64 }} undef, ptr {b}, 0")
            v2 = self.t()
            self.w(f"{v2} = insertvalue {{ ptr, i64 }} {v1}, i64 {w64}, 1")
            self.jump(join)
            self.label(keep)
            self.jump(join)
            self.label(join)
            r = self.t()
            self.w(f"{r} = phi {{ ptr, i64 }} [ {v2}, %{pad} ], [ {sv}, %{keep} ]")
            return "str", r
        # 2026.3: 插值的取值（`docs/341`）—— `str` 恒等、整型同 `str_num`、
        # `bool` 走一个 8 字节的堆块；`str_repr` 与非串实参的 `str_show` 相同。
        if e.name in ("str_show", "str_repr"):
            ty, av = self.expr(e.args[0])
            if ty == "str":
                if e.name == "str_show":
                    return "str", av
                return "str", self._str_repr_ir(av, e)
            if ty == "bool":
                p = self.alloc_ir("8", e)
                ln = self.t()
                self.w(f"{ln} = call i32 @__loment_bool_to_str(ptr {p}, i1 {av})")
                ln64 = self.t()
                self.w(f"{ln64} = sext i32 {ln} to i64")
                v1 = self.t()
                self.w(f"{v1} = insertvalue {{ ptr, i64 }} undef, ptr {p}, 0")
                v2 = self.t()
                self.w(f"{v2} = insertvalue {{ ptr, i64 }} {v1}, i64 {ln64}, 1")
                return "str", v2
            return "str", self._str_num_ir(av, ty, e)
        # str_byte
        _, sv = self.expr(e.args[0], "str")
        p = self.t()
        self.w(f"{p} = extractvalue {{ ptr, i64 }} {sv}, 0")
        _, iv = self.expr(e.args[1], "u32")
        g = self.t()
        self.w(f"{g} = getelementptr inbounds i8, ptr {p}, i32 {iv}")
        b8 = self.t()
        self.w(f"{b8} = load i8, ptr {g}")
        r = self.t()
        self.w(f"{r} = zext i8 {b8} to i32")
        return "u32", r

    # -- 语句
    def auto_guards(self, e, it: str, iv: str) -> None:
        """`docs/313` §3：下标访问的自动守卫链（外→内）。

        只有最内层那一层记账 / 做转移；外层带 silent 位（kind | 128），
        只判成员关系（`docs/308` §1.2 / §1.5）。
        """
        if not getattr(e, "doms", None):
            return
        if it in ("i64", "u64"):
            v64 = iv
        else:
            v64 = self.t()
            self.w(f"{v64} = zext {self.ll(it)} {iv} to i64")
        n = len(e.doms)
        for i, (aid, lo, hi, kid, param, flags, blk) in enumerate(e.doms):
            leaf = i == n - 1
            k = kid if leaf else (kid | 128)
            st = self.state_ptr(kid, blk, aid) if leaf else "@__loment_qual"
            rv = self.rev_ptr(blk, aid)
            self.w(f"call void @__loment_guard2(ptr {st}, i64 {aid}, i64 {v64}, i64 0, "
                   f"i64 {lo}, i64 {hi}, i64 {k}, i64 {param}, i64 {flags}, ptr {rv})")

    def rev_ptr(self, is_block: bool, cap_id: int) -> str:
        """撤销位对的指针（`docs/306` §6.1 C2）。

        块域 → 它自己那帧那一对（不可撤的传共享零格）；顶层能力 → 全局表里它那一格。
        """
        if is_block:
            return self.dom_rev.get(cap_id, "@__loment_revfree")
        if 0 <= cap_id < len(self.caps) and self.caps[cap_id].revocable:
            p = self.t()
            self.w(f"{p} = getelementptr [64 x [2 x i64]], ptr @__loment_rev, i64 0, "
                   f"i64 {cap_id}")
            return p
        return "@__loment_revfree"

    def state_ptr(self, kind_id: int, is_block: bool, cap_id: int) -> str:
        """`docs/313` §4：域实例的状态指针。

        块级域 → 块入口分的那块栈（无状态律传 null）；顶层能力 → 全局表里它那一行
        （同样是"一行 64 槽"，两种来源在运行时里没有区别）。
        """
        k = kind_id & 127
        if k not in _STATEFUL_KINDS:
            # 无状态的律不读状态，但运行期的实现是**一条直线**（`%adq = load ptr %st`
            # 无条件执行），所以不能传 null —— 传一个有效全局当占位。
            return "@__loment_qual"
        if is_block:
            return self.dom_state.get(cap_id, "@__loment_qual")
        if k == 7:
            p = self.t()
            self.w(f"{p} = getelementptr [64 x i64], ptr @__loment_used, i64 {cap_id}")
            return p
        if k == 12:
            p = self.t()
            self.w(f"{p} = getelementptr [64 x i64], ptr @__loment_wit, i64 {cap_id}")
            return p
        if k == 14:
            p = self.t()
            self.w(f"{p} = getelementptr [64 x i64], ptr @__loment_obl, i64 {cap_id}")
            return p
        if k == 15:
            p = self.t()
            self.w(f"{p} = getelementptr [64 x i64], ptr @__loment_gen, i64 {cap_id}")
            return p
        # adaptive：质量表按声明点一格
        p = self.t()
        self.w(f"{p} = getelementptr i64, ptr @__loment_qual, i64 {cap_id}")
        return p

    def slot_of(self, name: str) -> str:
        """源码名 -> 当前可见的**声明槽名**（`docs/353`）。

        旧版次没有槽名这回事：名字就是槽名。块作用域版次里 `env` 是一叠按块复制的
        `名字 -> 槽名` 表，最内层命中者胜 —— 与 checker 的作用域规则同一条。
        """
        if self.env is None:
            return name
        for sc in reversed(self.env):
            if name in sc:
                return sc[name]
        # 不是局部/形参：可能是函数名（间接调用那条判据先问一次）。原样返回，
        # 真要是未声明的变量，`expr` 的 `Ident` 分支会点名。
        return name

    def decl_slot(self, node, name: str) -> str:
        """某个**声明结点**的槽名（`_collect_locals` 填的 `f.decl_slot`）。"""
        return getattr(self.f, "decl_slot", {}).get(id(node), name)

    def bind_decl(self, node, name: str) -> str:
        """声明生效：返回槽名，并把它登记进**当前**块。初值必须在调用前发完。"""
        slot = self.decl_slot(node, name)
        if self.env is not None:
            self.env[-1][name] = slot
        return slot

    def block(self, stmts: list) -> None:
        # `defer`（`docs/296` §2.3）：每层语句表就是一个作用域，帧在块尾按 LIFO 执行。
        # 块以 `return`/`break`/`continue` 收尾时那几条已经跑过（见 `stmt`），这里只补
        # 正常走到块尾的那一支。
        # **块作用域版次**：每层语句表同时是一层词法作用域（`docs/353`）。
        if self.env is not None:
            self.env.append(dict(self.env[-1]))
        self.defers.append([])
        for s in stmts:
            self.stmt(s)
        if not self.terminated:
            self._run_defers(len(self.defers) - 1)
        self.defers.pop()
        if self.env is not None:
            self.env.pop()

    def _run_defers(self, min_depth: int) -> None:
        """从最内层帧跑到 `min_depth`（含）为止，帧内 LIFO。捕获值做成 `Raw` 重放调用。"""
        for i in range(len(self.defers) - 1, min_depth - 1, -1):
            for call in reversed(self.defers[i]):
                self.expr(call, None)

    def _defer_wants(self, call) -> list:
        """`defer` 捕获时每个实参的期望类型 —— 与被延迟那次调用同一条规则。"""
        sig = _builtin_sig(call)
        if sig is not None:
            # `print_num` 的实参按它**自己的**类型求值（`docs/296` §2.7），别硬套 i64
            if call.name == "print_num":
                return [None] * len(call.args)
            return list(sig[0])
        fn = self.funcs.get(call.name)
        if fn is not None:
            return [p.type for p in fn.params]
        return [None] * len(call.args)

    def _fallback_expr(self, e) -> tuple[str, str]:
        """`x orelse d` / `x catch d`（`docs/296` §2.4）：成功支取载荷、另一支取 `d`。

        形状与 `match` 同一条：`switch` 落在成功/兜底两块上，值在两个前驱里各算一次，
        合流块用 `phi`。载荷在枚举里存成 i64（构造时已按符号扩过），取出来要按载荷类型截。
        """
        sty, sv = self.expr(e.value, None)
        ed = self.enums.get(sty)
        succ = ed.variants[0] if ed is not None and ed.variants else ""
        if ed is None or len(ed.variants) != 2 or succ not in ed.payloads:
            raise LomError(e.line, 1,
                           f"`{e.kind}` 只接 Option/Result 形状的枚举"
                           f"（恰好两个变体、第一个带载荷）")
        pty = ed.payloads[succ]
        et = self.ll(sty)
        tag = self.t()
        self.w(f"{tag} = extractvalue {et} {sv}, 0")
        succ_l, fail_l, end_l = self.l("fbok"), self.l("fbbad"), self.l("fbend")
        self.w_raw(f"switch i32 {tag}, label %{fail_l} [")
        self.w_raw(f"    i32 {ed.variants.index(succ)}, label %{succ_l}")
        self.w("  ]")
        self.terminated = True
        self.label(succ_l)
        raw = self.t()
        self.w(f"{raw} = extractvalue {et} {sv}, 1")
        if self.ll(pty) == "i64":
            v1 = raw
        else:
            v1 = self.t()
            self.w(f"{v1} = trunc i64 {raw} to {self.ll(pty)}")
        self.jump(end_l)
        self.label(fail_l)
        if e.kind == "catch_return":
            # `docs/343`：错误支把载荷原样装回 `Err(…)` 再从函数返回（返回类型由
            # checker 钉住 —— 必须是同一个枚举）。
            raw2 = self.t()
            self.w(f"{raw2} = extractvalue {et} {sv}, 1")
            e0 = self.t()
            self.w(f"{e0} = insertvalue {et} undef, i32 1, 0")
            e1 = self.t()
            self.w(f"{e1} = insertvalue {et} {e0}, i64 {raw2}, 1")
            self.w(f"ret {et} {e1}")
            self.terminated = True
            self.label(end_l)
            r = self.t()
            self.w(f"{r} = phi {self.ll(pty)} [ {v1}, %{succ_l} ]")
            return pty, r
        if e.kind == "catch_block":
            # `catch |e| { 表达式 }`：载荷存进绑定变量的槽，再求块里那一个表达式。
            errp = ed.payloads[ed.variants[1]]
            raw2 = self.t()
            self.w(f"{raw2} = extractvalue {et} {sv}, 1")
            bptr = self.vars[self.decl_slot(e, e.bind)][1]
            if self.ll(errp) == "i64":
                self.w(f"store i64 {raw2}, ptr {bptr}")
            else:
                c2 = self.t()
                self.w(f"{c2} = trunc i64 {raw2} to {self.ll(errp)}")
                self.w(f"store {self.ll(errp)} {c2}, ptr {bptr}")
            _, v2 = self.expr(e.default, pty)
            self.jump(end_l)
        else:
            _, v2 = self.expr(e.default, pty)
            self.jump(end_l)
        self.label(end_l)
        r = self.t()
        self.w(f"{r} = phi {self.ll(pty)} [ {v1}, %{succ_l} ], [ {v2}, %{fail_l} ]")
        return pty, r

    def _for_step(self, var: str, ty: str, ptr: str, line: int) -> None:
        """区间 `for` 的自增（体尾与 `continue` 各发一次，指令必须同一份）。"""
        it = _ir_t(ty)
        _, cur = self.expr(Ident(var, line), ty)
        nxt = self.t()
        self.w(f"{nxt} = add {it} {cur}, 1")
        self.w(f"store {it} {nxt}, ptr {ptr}")

    def stmt(self, s) -> None:
        # **语句边界清 spill 槽**（`#1465`）：一个分配结果只要活得比本条语句长，
        # 就是**泄漏**（`docs/210` §2 的 L3 残差本来就该没人认领才能收回）。根扫看得见
        # 槽是为了"同一表达式里的下一次分配别把它当垃圾"，不是为了把它钉死到函数末尾。
        if not self.terminated:
            self._gc_flush()
        line = getattr(s, "line", None)
        if line:
            loc = self.dbg_for(line)
            if loc is not None:
                self.dbg_loc = loc
        if isinstance(s, Block):   # `tur2027.1Alpha`：独立块
            self.block(s.body)
            return
        if isinstance(s, Let) and isinstance(s.expr, StructLit):
            st = self.structs.get(s.type)
            if st is None:
                raise LomError(s.line, 1, f"{_display_ty(s.type)} 不是结构体")
            ptr = self.vars[self.decl_slot(s, s.name)][1]
            inits = dict(s.expr.inits)
            if getattr(st, "is_class", False) and st.fields and \
                    st.fields[0][0] == CLASS_VTABLE_FIELD:
                gp = self.t()
                self.w(f"{gp} = getelementptr inbounds {self.ll(s.type)}, ptr {ptr}, i32 0, i32 0")
                if getattr(st, "class_vtable", None) and not getattr(st, "class_abstract", False):
                    vt = self.t()
                    self.w(f"{vt} = call ptr @{_class_vt_sym(st.name)}()")
                    self.w(f"store ptr {vt}, ptr {gp}")
                else:
                    self.w(f"store ptr null, ptr {gp}")
            for i, (fn, ft) in enumerate(st.fields):
                if getattr(st, "is_class", False) and fn == CLASS_VTABLE_FIELD:
                    continue
                gp = self.t()
                self.w(f"{gp} = getelementptr inbounds {self.ll(s.type)}, ptr {ptr}, i32 0, i32 {i}")
                _, v = self.expr(inits[fn], ft)
                self.w(f"store {self.ll(ft)} {v}, ptr {gp}")
            self.bind_decl(s, s.name)   # 初值发完才生效（`let x = x` 读外层）
            return
        if isinstance(s, Let) and isinstance(s.expr, ArrayLit):
            if not _is_array(s.type):
                raise LomError(s.line, 1, f"{_display_ty(s.type)} 不是数组")
            et = _array_elem(s.type)
            ptr = self.vars[self.decl_slot(s, s.name)][1]
            for i, it in enumerate(s.expr.items):
                gp = self.t()
                self.w(f"{gp} = getelementptr inbounds {self.ll(s.type)}, ptr {ptr}, i32 0, i32 {i}")
                _, v = self.expr(it, et)
                self.w(f"store {self.ll(et)} {v}, ptr {gp}")
            self.bind_decl(s, s.name)
            return
        if isinstance(s, Assign) and isinstance(s.target, Index):
            base = s.target.obj
            if isinstance(base, FieldAccess):
                # `c.data[0] = v`：切片/数组**字段**取下标写。
                fty, faddr = self._addr_of(base, s.line, True)
                if _is_slice(fty):
                    if not _is_mut_slice(fty):
                        raise LomError(s.line, 1, f"{_display_ty(fty)} 是只读切片，不能写")
                    et = _slice_elem(fty)
                    sv = self.t()
                    self.w(f"{sv} = load {{ ptr, i64 }}, ptr {faddr}")
                    p = self.t()
                    self.w(f"{p} = extractvalue {{ ptr, i64 }} {sv}, 0")
                    it, iv = self.expr(s.target.idx)
                    self.auto_guards(s.target, it, iv)
                    gp = self.t()
                    self.w(f"{gp} = getelementptr inbounds {self.ll(et)}, ptr {p}, {self.ll(it)} {iv}")
                    _, v = self.expr(s.expr, et)
                    self.w(f"store {self.ll(et)} {v}, ptr {gp}")
                    return
                if _is_array(fty):
                    et = _array_elem(fty)
                    it, iv = self.expr(s.target.idx)
                    self.auto_guards(s.target, it, iv)
                    gp = self.t()
                    self.w(f"{gp} = getelementptr inbounds {self.ll(fty)}, ptr {faddr}, i32 0, {self.ll(it)} {iv}")
                    _, v = self.expr(s.expr, et)
                    self.w(f"store {self.ll(et)} {v}, ptr {gp}")
                    return
                raise LomError(s.line, 1, "对非数组/切片类型取下标")
            if not isinstance(base, Ident):
                raise LomError(s.line, 1, "native: 只支持数组/切片变量取下标赋值")
            ty, ptr = self.vars[self.slot_of(base.name)]
            # `p: &mut [u32; 2]` 的 `p[0] = v`：先解一层借用。
            if _is_ref(ty) and _is_array(_ref_elem(ty)):
                pv = self.t()
                self.w(f"{pv} = load ptr, ptr {ptr}")
                ty, ptr = _ref_elem(ty), pv
            if _is_slice(ty):
                if not _is_mut_slice(ty):
                    raise LomError(s.line, 1, f"{_display_ty(ty)} 是只读切片，不能写")
                et = _slice_elem(ty)
                _, sv = self.expr(base, ty)
                p = self.t()
                self.w(f"{p} = extractvalue {{ ptr, i64 }} {sv}, 0")
                it, iv = self.expr(s.target.idx)   # 下标**自己的类型**（见 `Index` 读处那段注释）
                self.auto_guards(s.target, it, iv)
                gp = self.t()
                self.w(f"{gp} = getelementptr inbounds {self.ll(et)}, ptr {p}, {self.ll(it)} {iv}")
                _, v = self.expr(s.expr, et)
                self.w(f"store {self.ll(et)} {v}, ptr {gp}")
                return
            if not _is_array(ty):
                raise LomError(s.line, 1, f"{_display_ty(ty)} 不是数组")
            et = _array_elem(ty)
            it, iv = self.expr(s.target.idx)       # 同上：下标按它自己的类型发
            self.auto_guards(s.target, it, iv)
            gp = self.t()
            self.w(f"{gp} = getelementptr inbounds {self.ll(ty)}, ptr {ptr}, i32 0, {self.ll(it)} {iv}")
            _, v = self.expr(s.expr, et)
            self.w(f"store {self.ll(et)} {v}, ptr {gp}")
            return
        if isinstance(s, Match):
            sty, sv = self.expr(s.subject, None)
            ed = self.enums.get(sty)
            if ed is None:
                raise LomError(s.line, 1, f"match 的主体 {_display_ty(sty)} 不是枚举")
            if ed.payloads:
                tag = self.t()
                self.w(f"{tag} = extractvalue {self.ll(sty)} {sv}, 0")
            else:
                tag = sv
            end_l = self.l("mend")
            wild_l = end_l
            cases = []
            for pat, _ in s.arms:
                if pat is None:
                    wild_l = self.l("mwild")
                else:
                    cases.append((ed.variants.index(pat.variant), self.l(f"m{pat.variant}")))
            self.w_raw(f"switch i32 {tag}, label %{wild_l} [")
            for idx, lbl in cases:
                self.w_raw(f"    i32 {idx}, label %{lbl}")
            self.w("  ]")   # !dbg 挂整条指令末尾 (多行 switch 的最后一行)
            self.terminated = True
            for (pat, body), (_idx, lbl) in zip([a for a in s.arms if a[0] is not None], cases):
                self.label(lbl)
                if pat.bind:
                    pt = ed.payloads[pat.variant]
                    raw = self.t()
                    self.w(f"{raw} = extractvalue {self.ll(sty)} {sv}, 1")
                    _bslot = self.decl_slot(pat, pat.bind)
                    bptr = self.vars[_bslot][1]
                    if self.ll(pt) == "i64":
                        self.w(f"store i64 {raw}, ptr {bptr}")
                    else:
                        c = self.t()
                        self.w(f"{c} = trunc i64 {raw} to {self.ll(pt)}")
                        self.w(f"store {self.ll(pt)} {c}, ptr {bptr}")
                if self.env is not None and pat.bind:
                    self.env.append(dict(self.env[-1]))
                    self.env[-1][pat.bind] = _bslot
                self.block(body)
                if self.env is not None and pat.bind:
                    self.env.pop()
                self.jump(end_l)
            if wild_l != end_l:
                self.label(wild_l)
                self.block(next(b for p, b in s.arms if p is None))
                self.jump(end_l)
            self.label(end_l)
            return
        if isinstance(s, Let):
            _slot = self.decl_slot(s, s.name)
            if s.expr is None:  # M9: 未初始化 (alloca 已在入口块)
                self.bind_decl(s, s.name)
                return
            if s.type == "auto":
                # 兜底：`_collect_locals` 那一趟已经把它定死了（`docs/347`），这里只为
                # "万一"留一条路 —— 走到这句时类型必须是真的，否则 `ll("auto")` 抛。
                if self.env is not None:
                    _aty = {n: self.vars[sl][0]
                            for sc in self.env for n, sl in sc.items()
                            if sl in self.vars}
                else:
                    _aty = {n: t for n, (t, _) in self.vars.items()}
                s.type = _auto_type(s.expr, _aty,
                                    self.funcs, self.structs, {}) or "u32"
            if s.name in self.l05_static:
                # **L0.5 静态段**（`docs/210` §2.10）：整函数一块栈区里的一个**编译期偏移**。
                off, size = self.l05_static[s.name]
                k = self.l05_cap // 8
                q = self.t()
                self.w(f"{q} = getelementptr [{k} x i64], ptr %l05.buf, i32 0, i32 {off // 8}")
                self.w(f"store ptr {q}, ptr {self.vars[_slot][1]}")
                self.lms_size[_slot] = size
                self.bind_decl(s, s.name)
                return
            if s.name in self.l0:
                # **L0**（`docs/210` §2 / `gc_auto_alpha`）：这条 `alloc` 已经**提到栈上**了 ——
                # 不调分配器，只把那条 alloca 的地址存进局部槽。
                # 这里不必再看右式的形状：`_l0_promotable` 只把 `let NAME: ptr = alloc(<常量>)`
                # 收进表里，所以进到这里就一定是那个形状。
                self.w(f"store ptr %{_slot}.buf, ptr {self.vars[_slot][1]}")
                # **L0 的缓冲也是定长的**：它只是从堆上提到了栈上，界没有变。
                # 不记这一格，自举侧（按 token 流的形状认，与档无关）会比参考多发一条
                # g1 检查 —— `gc_l0_alpha` 那三格判据就是这么红的。
                self.lms_size[_slot] = self.l0[s.name]
                self.bind_decl(s, s.name)
                return
            _, v = self.expr(s.expr, s.type)
            self.w(f"store {self.ll(s.type)} {v}, ptr {self.vars[_slot][1]}")
            # **来源**（`docs/253` §5.3 入口 B 的第一步）：只有 `let p: ptr = alloc(<常量>)`
            # 这个形状记进表里；别的形状（派生指针、切片、结构体字段）**不记** ——
            # 保守地不发检查，比把块里的数据当块长读安全。
            if s.type == "ptr":
                n = (self._lms_fixed_size(s.expr.args[0])
                     if isinstance(s.expr, Call) and s.expr.name == "alloc"
                     and s.expr.args else None)
                if n is not None:
                    self.lms_size[_slot] = n
                else:
                    self.lms_size.pop(_slot, None)
            mask = self.slots.get(s.name)
            if mask is not None:
                # **块内精确**（`docs/210` §2.9）：把块头的借出标记从 `-1` 改成
                # `-(mask + 2)`，收集器于是只扫掩码里置了位的那些字（`-1` = 保守）。
                # 进得了这张表的，右式一定是那条 `let NAME: ptr = alloc(...)`
                # （`_slot_plan` 只收这个形状），所以 `%v` 就是块载荷首地址。
                #
                # **头在 `%v - 4`，但这里不走 `getelementptr ... i32 -4`** —— 包内镜像
                # 链接器把 `i32` 立即数**零扩展**进 64 位再相加（`lomelf` 的 `Emitter.get`
                # 发的是 32 位 `mov`），于是 `-4` 变成 **+4294967292**，产物直接段错误
                # （实测：不带 `--link` 的 `clang` 路没事，正是这条差别暴露了它）。
                # 那一道"指令子集"是**硬约束**（`docs/210` §8 —— L2 那条"体内不许 `free`"
                # 就是被它逼出来的），所以这里**绕开负立即数**：指针减 4 用 `ptrtoint` /
                # `sub i64` / `inttoptr` 三步走。链接器那一侧的缺陷另开 issue，不在这里顺手修。
                h32 = self.t()
                self.w(f"{h32} = ptrtoint ptr {v} to i64")
                hs = self.t()
                self.w(f"{hs} = sub i64 {h32}, 4")
                h = self.t()
                self.w(f"{h} = inttoptr i64 {hs} to ptr")
                self.w(f"store i32 {-(mask + 2)}, ptr {h}")
            self.bind_decl(s, s.name)
            return
        if isinstance(s, Assign) and (isinstance(s.target, FieldAccess)
                                      or (isinstance(s.target, Un)
                                          and s.target.op == "*")):
            # 写穿字段 / `*r = v`（`docs/299` 的 `&mut` 用途）。
            ty, gp = self._addr_of(s.target, s.line, True)
            _, v = self.expr(s.expr, ty)
            self.w(f"store {self.ll(ty)} {v}, ptr {gp}")
            return
        if isinstance(s, Assign):
            if not isinstance(s.target, Ident):
                raise LomError(s.line, 1, "这个后端只支持给变量赋值（数组元素暂不支持）")
            ty, ptr = self.vars[self.slot_of(s.target.name)]
            _, v = self.expr(s.expr, ty)
            self.w(f"store {self.ll(ty)} {v}, ptr {ptr}")
            # 重新赋值 = 这个名字**不再指那块块** —— 来源记录当场作废
            # （与 E029 那条"`free` 之后重新赋值就不算用完再放"同口径）。
            if ty == "ptr":
                self.lms_size.pop(self.slot_of(s.target.name), None)
            return
        if isinstance(s, If):
            _, c = self.expr(s.cond, "bool")
            then_l, else_l, end_l = self.l("then"), self.l("else"), self.l("end")
            self.w(f"br i1 {c}, label %{then_l}, label %{else_l}")
            self.terminated = True
            self.label(then_l)
            # **L2 也认 `if` 的两支**（`docs/210` §7 点名的"只认 while/for 的体"）：
            # 两支各是一个块，规则与循环体同一条 —— 入口记前沿、末尾退回。
            tv = self.epoch_open_flag(s.then_l2)
            self.block(s.then)
            self.epoch_close(s, tv)
            self.jump(end_l)
            self.label(else_l)
            ev = self.epoch_open_flag(s.else_l2)
            self.block(s.otherwise)
            self.epoch_close(s, ev)
            self.jump(end_l)
            self.label(end_l)
            return
        if isinstance(s, While):
            cond_l, body_l, end_l = self.l("wcond"), self.l("wbody"), self.l("wend")
            self.jump(cond_l)
            self.label(cond_l)
            _, c = self.expr(s.cond, "bool")
            self.w(f"br i1 {c}, label %{body_l}, label %{end_l}")
            self.terminated = True
            self.label(body_l)
            sv = self.epoch_open(s)
            self.loops.append({"node": s, "brk": end_l, "cond": cond_l, "step": s.step,
                               "fstep": None, "epoch": sv, "depth": len(self.defers)})
            self.block(s.body)
            self.loops.pop()
            # 体尾顺序：**先关纪元、再走更新步** —— 与自举侧 `fi_step` 的那一行同序
            # （`continue` 那条才是"先跑更新步再关纪元"）。
            self.epoch_close(s, sv)
            if not self.terminated:     # 体以 `break`/`continue`/`return` 收尾时这一格到不了
                for st in s.step:       # for-in 的下标自增（脱糖时放进 `While.step`）
                    self.stmt(st)
                if self.tick_auto:      # `docs/315` §2：回边即 tick
                    self.w("call void @__loment_tick()")
            self.jump(cond_l)
            self.label(end_l)
            self.l1_free(s.l1)          # L1：落点就在**循环之后**（体内那次是最后一次用）
            return
        if isinstance(s, For):
            _vslot = self.decl_slot(s, s.var)
            if self.env is not None:
                self.env.append(dict(self.env[-1]))
                self.env[-1][s.var] = _vslot
            ty, ptr = self.vars[_vslot]
            it = _ir_t(ty)
            _, lo = self.expr(s.lo, ty)
            self.w(f"store {it} {lo}, ptr {ptr}")
            cond_l, body_l, end_l = self.l("fcond"), self.l("fbody"), self.l("fend")
            self.jump(cond_l)
            self.label(cond_l)
            _, cv = self.expr(Ident(s.var, s.line), ty)
            _, hv = self.expr(s.hi, ty)
            r = self.t()
            self.w(f"{r} = icmp {'slt' if ty in _SIGNED else 'ult'} {it} {cv}, {hv}")
            self.w(f"br i1 {r}, label %{body_l}, label %{end_l}")
            self.terminated = True
            self.label(body_l)
            sv = self.epoch_open(s)
            self.loops.append({"node": s, "brk": end_l, "cond": cond_l, "step": [],
                               "fstep": (s.var, ty, ptr, s.line), "epoch": sv,
                               "depth": len(self.defers)})
            self.block(s.body)
            self.loops.pop()
            # 体尾的顺序与 `While` 一致：**先关纪元再走更新步**（自举侧同一份顺序）。
            # `continue` 那条路才是"先跑更新步再关纪元"（`docs/296` §2.5）—— 它走的是
            # 循环上下文里那份 `fstep`，不经过这里。
            self.epoch_close(s, sv)
            if not self.terminated:     # 同上：体已经 `break`/`continue` 时这格到不了
                self._for_step(s.var, ty, ptr, s.line)
                if self.tick_auto:      # `docs/315` §2：回边即 tick
                    self.w("call void @__loment_tick()")
            self.jump(cond_l)
            self.label(end_l)
            self.l1_free(s.l1)          # L1：落点就在**循环之后**（体内那次是最后一次用）
            if self.env is not None:
                self.env.pop()
            return
        if isinstance(s, DomainBlock):  # docs/313 §2：块级域实例
            k = CAP_KIND_ID[s.kind]
            # 撤销位对（`docs/306` §6.1 C2）：块入口清零 = **新实例**。有状态律那块
            # 64 槽保持原样 —— 撤销位单独一对，不挤占任何一格。
            rprev = None
            if s.revocable:
                rp = self.t()
                self.w(f"{rp} = alloca [2 x i64]")
                self.w(f"store i64 0, ptr {rp}")
                rmp = self.t()
                self.w(f"{rmp} = getelementptr [2 x i64], ptr {rp}, i64 0, i64 1")
                self.w(f"store i64 0, ptr {rmp}")
                rprev = self.dom_rev.get(s.audit_id)
                self.dom_rev[s.audit_id] = rp
            prev = None
            if k in _STATEFUL_KINDS:
                p = self.t()
                self.w(f"{p} = alloca [64 x i64]")
                i = self.t()
                self.w(f"{i} = alloca i64")
                self.w(f"store i64 0, ptr {i}")
                cl, bl, dl = self.l("dzc"), self.l("dzb"), self.l("dzd")
                self.jump(cl)
                self.label(cl)
                iv = self.t()
                self.w(f"{iv} = load i64, ptr {i}")
                c = self.t()
                self.w(f"{c} = icmp ult i64 {iv}, 64")
                self.w(f"br i1 {c}, label %{bl}, label %{dl}")
                self.label(bl)
                gp = self.t()
                self.w(f"{gp} = getelementptr [64 x i64], ptr {p}, i64 0, i64 {iv}")
                self.w(f"store i64 0, ptr {gp}")
                iv1 = self.t()
                self.w(f"{iv1} = add i64 {iv}, 1")
                self.w(f"store i64 {iv1}, ptr {i}")
                self.jump(cl)
                self.label(dl)
                if k == 10:  # adaptive：质量默认满宽
                    self.w(f"store i64 255, ptr {p}")
                prev = self.dom_state.get(s.audit_id)
                self.dom_state[s.audit_id] = p
            self.block(s.body)
            if k in _STATEFUL_KINDS:
                if prev is None:
                    self.dom_state.pop(s.audit_id, None)
                else:
                    self.dom_state[s.audit_id] = prev
            if s.revocable:
                if rprev is None:
                    self.dom_rev.pop(s.audit_id, None)
                else:
                    self.dom_rev[s.audit_id] = rprev
            return
        if isinstance(s, Guard):  # P4/M36+M38: 十五种域的统一判决
            _, iv = self.expr(s.expr, "u32")
            v64 = self.t()
            self.w(f"{v64} = zext i32 {iv} to i64")
            if s.aux is None:
                a64 = "0"
            else:
                _, av = self.expr(s.aux, "u32")
                a64 = self.t()
                self.w(f"{a64} = zext i32 {av} to i64")
            if s.chain:
                # `docs/315` §4.1：外→内逐层判；祖先带 silent 位（只判成员，不记账 / 不转移）。
                for cid, lo, hi, k, param, flags, leaf in s.chain:
                    kk = k if leaf else (k | 128)
                    st = self.state_ptr(k, True, cid)
                    rv = self.rev_ptr(True, cid)
                    self.w(
                        f"call void @__loment_guard2(ptr {st}, i64 {cid}, i64 {v64}, "
                        f"i64 {a64}, i64 {lo}, i64 {hi}, i64 {kk}, i64 {param}, i64 {flags}, "
                        f"ptr {rv})"
                    )
            else:
                st = self.state_ptr(s.kind_id, s.is_block, s.cap_id)
                rv = self.rev_ptr(s.is_block, s.cap_id)
                self.w(
                    f"call void @__loment_guard2(ptr {st}, i64 {s.cap_id}, i64 {v64}, i64 {a64}, "
                    f"i64 {s.lo}, i64 {s.hi}, i64 {s.kind_id}, i64 {s.param}, i64 {s.flags}, "
                    f"ptr {rv})"
                )
            # 联动边 `⇄`（`docs/315` §5）：伙伴也要在同一位置上有效 —— silent，不记账。
            for cid, lo, hi, k, param, flags, is_block in s.partners:
                st = self.state_ptr(k, is_block, cid)
                rv = self.rev_ptr(is_block, cid)
                self.w(
                    f"call void @__loment_guard2(ptr {st}, i64 {cid}, i64 {v64}, i64 {a64}, "
                    f"i64 {lo}, i64 {hi}, i64 {k | 128}, i64 {param}, i64 {flags}, ptr {rv})"
                )
            return
        if isinstance(s, Quality):  # docs/306 §5.2 第 7 条：喂质量
            _, qv = self.expr(s.expr, "u32")
            q64 = self.t()
            self.w(f"{q64} = zext i32 {qv} to i64")
            st = self.state_ptr(10, s.is_block, s.cap_id)
            self.w(f"call void @__loment_qual_store(ptr {st}, i64 {q64})")
            # 联动组共享质量（`docs/315` §5.2）：整组一起写。
            for cid, lo, hi, k, param, flags, is_block in s.partners:
                st = self.state_ptr(10, is_block, cid)
                self.w(f"call void @__loment_qual_store(ptr {st}, i64 {q64})")
            return
        if isinstance(s, Discharge):  # docs/307 §5：结清义务
            _, dv = self.expr(s.expr, "u32")
            d64 = self.t()
            self.w(f"{d64} = zext i32 {dv} to i64")
            st = self.state_ptr(14, s.is_block, s.cap_id)
            self.w(f"call void @__loment_discharge(ptr {st}, i64 {s.cap_id}, i64 {d64})")
            return
        if isinstance(s, Retire):  # docs/320 S1：对象代翻页
            _, rv = self.expr(s.expr, "u32")
            r64 = self.t()
            self.w(f"{r64} = zext i32 {rv} to i64")
            st = self.state_ptr(CAP_KIND_ID["revision"], s.is_block, s.cap_id)
            self.w(f"call void @__loment_gen_bump(ptr {st}, i64 {r64}, "
                   f"i64 {s.lo}, i64 {s.hi}, i64 {s.flags})")
            return
        if isinstance(s, Revoke):  # docs/306 §6.1 C2：撤销（体名 = 全组成员）
            v64 = "0"
            if s.expr is not None:
                _, iv = self.expr(s.expr, "u32")
                v64 = self.t()
                self.w(f"{v64} = zext i32 {iv} to i64")
            for is_block, aid in s.targets:
                rv = self.rev_ptr(is_block, aid)
                if s.expr is None:
                    self.w(f"call void @__loment_revoke(ptr {rv}, i64 0, i64 1)")
                else:
                    self.w(f"call void @__loment_revoke(ptr {rv}, i64 {v64}, i64 0)")
            return
        if isinstance(s, (Couple, Mutex, Solid, Sibling)):
            # `docs/315` §5：联动 / 互斥 / 体都是**声明** —— 判决点已经长在 guard 里。
            return
        if isinstance(s, Tick):  # docs/308 §2.1: 回边/显式推进虚拟钟
            self.w("call void @__loment_tick()")
            return
        if isinstance(s, Defer):
            # `docs/296` §2.3：参数**现在**求值并捕获；调用等块出口（`_run_defers`）。
            if not self.defers:
                raise LomError(s.line, 1, "defer 只在函数体里成立")
            call = s.call
            args = []
            for a, w in zip(call.args, self._defer_wants(call)):
                ty, v = self.expr(a, w)
                args.append(Raw(ty, v))
            self.defers[-1].append(
                Call(call.name, args, call.line, tur2=getattr(call, "tur2", False)))
            return
        if isinstance(s, Lgc):
            self._lgc_stmt(s)
            return
        if isinstance(s, Return):
            if s.expr is None:
                # 裸 `return;`（`docs/296` §2.6）：函数没有返回类型，退出路径与带值的
                # 那条一样（L1 该还的还、gc_auto 的根表该退的退），只是 `ret void`。
                self.lgc_restore_all()
                self.l1_free(s.l1)
                self.roots_pop()
                self.w("ret void")
                self.terminated = True
                return
            _, v = self.expr(s.expr, self.f.ret)
            self._run_defers(0)  # `defer`：离开函数就是离开所有块（由内向外、帧内 LIFO）
            self.lgc_restore_all()
            self.l1_free(s.l1)   # L1：返回值**已经读出来**了，现在可以还那块
            self.roots_pop()   # gc_auto：离开本帧前把根表游标退回去
            self.w(f"ret {self.ll(self.f.ret)} {v}")
            self.terminated = True
            return
        if isinstance(s, ExprStmt):
            self.expr(s.expr, None)
            return
        if isinstance(s, (Break, Continue)):
            ctx = self.loops[-1]        # 解析器保证只在循环里
            self._run_defers(ctx["depth"])   # 离开循环体块：体内帧的 defer 先跑
            if isinstance(s, Continue):
                for st in ctx["step"]:  # for-in：先自增（与体尾同一份指令）
                    self.stmt(st)
                if ctx["fstep"] is not None:
                    self._for_step(*ctx["fstep"])
                if self.tick_auto:      # `docs/315` §2：`continue` 也是回边
                    self.w("call void @__loment_tick()")
            self.epoch_close(ctx["node"], ctx["epoch"])
            self.jump(ctx["brk"] if isinstance(s, Break) else ctx["cond"])
            return
        raise LomError(getattr(s, "line", 1), 1, f"这个后端不支持这条语句: {type(s).__name__}")


#: 程序入口（`docs/189` §3：入口是 `fn _start()`，不是 `main`）。ELF 那条路靠
#: `-Wl,-e,_start` 把它点成**进程入口**（`loment/bootstrap.sh`、`tools/loment_genesis.py`、
#: `tools/loment_elf_test.py::_link_clang`、`tools/loment_dist.py::_link_opt` 都是这么做的）。
ENTRY_FN = "_start"

#: 进程入口**不是一次 `call`**：内核进来时 `rsp` 是 16 对齐的，比 System V 的函数入口
#: 约定（`rsp % 16 == 8`，`call` 压了返回地址）**少 8**。不声明这一条，`_start` 与它下面
#: 的每一帧就整体偏 8 —— `lomelf` 是一台不碰对齐的栈机，所以一直看不出来；clang `-O1/-O2`
#: 会把局部数组的清零改写成 `movaps`（16 字节对齐的写），一跑就 `#GP`。实测：自举驱动
#: 3.2 MB 的 IR 在 `-O0` 编出来一切正常，`-O1/-O2` 编出来一跑就 SIGSEGV（`docs/212` §5.2）。
#: `stackrealign` 让后端在序言里补一句 `and rsp, -16`，那 8 个字节就回来了。
ENTRY_ATTR = ' "stackrealign"'


def _emit_ir_func(f: Func, funcs: dict, consts: dict,
                  structs: dict | None = None, enums: dict | None = None,
                  coverage: bool = False, cov_counter: list | None = None,
                  dbg_scope: int | None = None, dbg_lines: dict | None = None,
                  dbg_meta: list | None = None, dbg_types: dict | None = None,
                  gc_alpha: bool = False, gc_auto: bool = False,
                  gc_barrier: bool = True, threads: bool = False,
                  lms_guard: bool = False, lms_reject: bool = False,
                  lms_crash: bool = False, lms_fault: bool = False,
                 tur_edition: str = potato_from.DEFAULT_EDITION,
                  gc_ctl: bool = False, tick_auto: bool = False, caps: list | None = None,
                  fn_clos: set | None = None, dismemory: bool = False
                  ) -> tuple[list[str], list[str], str]:
    ir = _Ir(funcs, consts, f, structs, enums, coverage, cov_counter,
             dbg_scope, dbg_lines, dbg_meta, dbg_types, gc_alpha, gc_auto, gc_barrier,
             threads, lms_guard, lms_reject, lms_crash, lms_fault, tur_edition, gc_ctl, tick_auto,
             caps, fn_clos, dismemory)
    if f.interrupt:  # M33: x86_intrcc 需要中断帧指针
        ir.out.append(f"; {f.name} -> interrupt (x86_intrcc)")
        ir.out.append(f"define x86_intrcc void @{f.name}(ptr byval([8 x i8]) %__frame)"
                      f"{f' !dbg !{dbg_scope}' if dbg_scope is not None else ''} {{")
        ir.out.append("entry:")
        ir.cur_label = "entry"
        ir.cov_hit()
        ir.locals_prologue(f, enums, funcs, structs)
        ir.roots_push(f)
        ir.block(f.body)
        if not ir.terminated:
            ir.lgc_restore_all()
            ir.l1_free(f.l1)            # L1：函数末尾（落点选这儿的理由见 `_l1_place`）
            ir.roots_pop()
            ir.w("ret void")
        ir.out.append("}")
        return ir.globals, ir.fn_defs, "\n".join(ir.out)
    args = ", ".join(f"{ir.ll(p.type)} %{p.name}" for p in f.params)
    ir.out.append(f"; {f.name} -> {f.ret}")
    ir.out.append(f"define {ir.ll(f.ret)} @{f.name}({args})"
                  f"{ENTRY_ATTR if f.name == ENTRY_FN else ''}"
                  f"{f' !dbg !{dbg_scope}' if dbg_scope is not None else ''} {{")
    ir.out.append("entry:")
    ir.cur_label = "entry"
    ir.cov_hit()
    for p in f.params:  # 参数与局部统一提升到入口块, 避免循环内反复分配
        ir.w(f"%{p.name}.addr = alloca {ir.ll(p.type)}")
        ir.vars[p.name] = (p.type, f"%{p.name}.addr")
    for j, p in enumerate(f.params):  # M59: 形参也声明, arg 从 1 起 (DWARF 约定)
        ir.dbg_declare(p.name, p.type, f"%{p.name}.addr", f.line, j + 1)
    ir.locals_prologue(f, enums, funcs, structs)
    for p in f.params:
        ir.w(f"store {ir.ll(p.type)} %{p.name}, ptr %{p.name}.addr")
    ir.roots_push(f)
    ir.block(f.body)
    if not ir.terminated:
        ir.lgc_restore_all()
        ir.l1_free(f.l1)            # L1：函数末尾（落点选这儿的理由见 `_l1_place`）
        if f.ret == "()":
            ir.roots_pop()
            ir.w("ret void")
        else:
            ir.w("unreachable")  # ponytail: 语言不强制全路径 return (docs/144 §3)
    ir.out.append("}")
    return ir.globals, ir.fn_defs, "\n".join(ir.out)


#: **命令入口**（`docs/223` §3.2）：单元声明了命令、又没写 `_start` 时，工具链替它生成进程
#: 入口 —— 读 `/proc/self/cmdline`、数出字段数、调 `command_main(argv, argc)`、把返回值交给
#: `exit`。**生成而不是让每个命令自己抄**：一整段 `_start` + cmdline 解析 + `exit` 会在每一条
#: 命令里各写一遍（`loment/tools/lompicheck.lomt` 的引擎就是这么写的，四十行）。
#:
#: 局部名一律 `%lc.*` 前缀，与单元自己生成的 `%tN` 不会撞。辅助函数叫 `@.lc.argc`
#: **故意不带 `__loment_` 前缀** —— 那串名字是**运行期前奏的发不发的开关**
#: （`emit_llvm` 里 `"@__loment_" in text_all` 那一句），带了它就会给一条只调用
#: 这个桩的命令白发出整段 freestanding 运行时，而自举那边按需扫描不会发 —— 实测
#: 两边就这么差出 75 行。桩自带 argc 的计数，不欠运行期任何东西。**自举镜**（`loment/selfhost/codegen.lomt` 的 `emit_cmd_entry`）是同一段
#: 文本，两处的产物必须逐字节相同（`loment_p8_test` 那道闸）。
_IR_CMD_ENTRY = '''; ---- 命令入口 (docs/223: 工具链生成, 不是用户写的) ----
define void @_start() {
entry:
  %lc.o = call i64 asm sideeffect "syscall", "={ax},{ax},{di},{si},{dx},~{cx},~{r11},~{memory}"(i64 12, i64 0, i64 0, i64 0)
  %lc.w = add i64 %lc.o, 65536
  %lc.g = call i64 asm sideeffect "syscall", "={ax},{ax},{di},{si},{dx},~{cx},~{r11},~{memory}"(i64 12, i64 %lc.w, i64 0, i64 0)
  %lc.b = inttoptr i64 %lc.o to ptr
  %lc.p = getelementptr inbounds [19 x i8], ptr @.lc.cmdline, i64 0, i64 0
  %lc.pi = ptrtoint ptr %lc.p to i64
  %lc.fd = call i64 asm sideeffect "syscall", "={ax},{ax},{di},{si},{dx},~{cx},~{r11},~{memory}"(i64 257, i64 18446744073709551516, i64 %lc.pi, i64 0)
  %lc.bi = ptrtoint ptr %lc.b to i64
  %lc.n = call i64 asm sideeffect "syscall", "={ax},{ax},{di},{si},{dx},~{cx},~{r11},~{memory}"(i64 0, i64 %lc.fd, i64 %lc.bi, i64 65536)
  %lc.c = call i32 @.lc.argc(ptr %lc.b, i64 %lc.n)
  %lc.r = call i32 @command_main(ptr %lc.b, i32 %lc.c)
  %lc.re = zext i32 %lc.r to i64
  %lc.x = call i64 asm sideeffect "syscall", "={ax},{ax},{di},{si},{dx},~{cx},~{r11},~{memory}"(i64 60, i64 %lc.re, i64 0, i64 0)
  ret void
}

define internal i32 @.lc.argc(ptr %b, i64 %n) {
entry:
  br label %loop
loop:
  %i = phi i64 [ 0, %entry ], [ %i1, %cont ]
  %f = phi i64 [ 0, %entry ], [ %f1, %cont ]
  %done = icmp uge i64 %i, %n
  br i1 %done, label %out, label %body
body:
  %bp = getelementptr i8, ptr %b, i64 %i
  %bc = load i8, ptr %bp
  %bz = icmp eq i8 %bc, 0
  br i1 %bz, label %zero, label %cont
zero:
  %f0 = add i64 %f, 1
  br label %cont
cont:
  %f1 = phi i64 [ %f, %body ], [ %f0, %zero ]
  %i1 = add i64 %i, 1
  br label %loop
out:
  %r = trunc i64 %f to i32
  ret i32 %r
}
'''


def _cmd_entry_ir() -> tuple[list[str], list[str]]:
    """(全局, 函数体) —— 路径那个字符串常量按本文件里 `StrLit` 的老写法转义。

    **这个常量带 NUL**（19 字节），而别处的字符串字面量不带（`StrLit` 只按内容长度发）。
    `openat` 要的是 NUL 结尾的路径 —— 别处能跑是因为 `.rodata` 里后面恰好还有零字节，
    那不是一条能靠的规矩，所以这里自己写全。
    """
    b = b"/proc/self/cmdline\x00"
    esc = "".join(f"\\{x:02X}" for x in b)
    return ([f'@.lc.cmdline = private unnamed_addr constant [{len(b)} x i8] c"{esc}"'],
            [_IR_CMD_ENTRY])


def _alloc_promoted(toks: list, a: int, funcs: list) -> bool:
    """`alloc` 那一格（token `a`）是不是**已经落到 L0**（提到栈上了）—— 与自举侧
    `codegen.lomt` 的 `alloc_is_promoted` 同一条规则（同一份源 ⇒ 两边同一个答案）。

    形状就是 L0 认的那一个：`let NAME : ptr = alloc` —— `alloc` 往前四格是那个名字。
    """
    if a < 5:
        return False
    if not (toks[a - 1].val == "=" and toks[a - 2].val == "ptr"
            and toks[a - 3].val == ":" and toks[a - 5].val == "let"):
        return False
    name = toks[a - 4]
    if name.kind != "ident":
        return False
    for f in funcs:
        if f.tok_at <= a < f.tok_end:
            return name.val in f.l0
    return False


def _declares_extern(mods: list) -> bool:
    """这份单元（**连同依赖**）声明了 `extern fn` 吗 —— 也就是"它要链一份外面的东西"。

    **为什么要问这个**（`docs/219` S2 / `FujoJTOP/loment#359`）：真 C 库总是要 `malloc`
    （zlib 的 `zutil.o` 就要），而收编面那两条薄壳（`malloc`/`free`）**只在堆在时才发**
    —— 堆不在，链接期就是"引用了未定义的符号 malloc"。所以"要调外部库"这件事本身
    就该把堆带上。判据放宽到"有 `extern fn` 就发堆"，是 `docs/219` §8b 里写下的修法。
    """
    for m in mods:
        toks = getattr(m, "toks", None) or []
        for i, tk in enumerate(toks):
            if tk.kind == "ident" and tk.val == "extern":
                nxt = toks[i + 1] if i + 1 < len(toks) else None
                if nxt is not None and nxt.kind == "ident" and nxt.val == "fn":
                    return True
    return False


def _heap_needed(mods: list, rt_on: bool = True) -> bool:
    """这份单元（**连同依赖**）要不要那块 arena —— 与自举侧 `heap_needed` 同一条规则：

    * 三个**运行期构造**之一出现即算：`alloc`（**没被 L0 提到栈上的那些**）/ `str_concat`
      / `free`；
    * **多一条（2026-10-15）**：根开了运行期、而这份单元**声明了 `extern fn`** ——
      见 `_declares_extern` 的说明（真 C 库要 `malloc`，堆不在就发不出那两条薄壳）。
      `no_runtime` 那一档**不跟**：那一维是**保证**（`docs/217`）——产物里不带运行期，
      于是那样一个单元链一个要 `malloc` 的库时，报的是**未定义的符号**（响亮，且是它选的）。

    **必须在发射函数体之前算出来**：`gc_auto_alpha` 的写屏障挂在每个 `store8` 站点上，
    而屏障**引用堆** —— 一份把 `alloc` 全 L0 提走的单元没有堆，那儿的屏障就成了未定义符号
    （实测：`FujoJTOP/loment#239` 一修好，这条立刻露出来）。

    它与 `emit_llvm` 里那条**文本判据**（`"@__loment_alloc" in text_all`）说的必须是同一件事
    —— 自举侧两侧同源（`heap_needed` 预扫描 + 同一份发堆门），逐字节判据一直钉着这一点。
    """
    if rt_on and _declares_extern(mods):
        return True
    for m in mods:
        toks = getattr(m, "toks", None) or []
        funcs = getattr(m, "funcs", None) or []
        for i, tk in enumerate(toks):
            # `thread_spawn`（`#778`）：线程要带上运行期锁与 `@__loment_rt_threads` ——
            # 它们和分配器同一段文本，所以起线程就发堆（即便这个程序自己一次 `alloc`
            # 都不写）。与自举侧 `heap_needed` 同一个集合。
            if tk.kind != "ident" or tk.val not in ("alloc", "str_concat", "str_num",
                                                    "str_show", "str_repr", "str_pad",
                                                    "free", "thread_spawn"):
                continue
            if tk.val == "alloc" and _alloc_promoted(toks, i, funcs):
                continue
            return True
    return False


def _uses_threads(mods: list) -> bool:
    """这份产物起不起真线程（`thread_spawn`，`docs/245`）。

    只在这一个地方决定"要不要发那把运行期锁、要不要给 alloc/free/根表加锁":
    没有线程的程序**产物逐字节不变**（锁的全局、函数、调用点一个都不发）。
    与自举侧同一个判据（那边是 `contains_ident(src, toks, "thread_spawn")`）——
    合并后的 token 流里出现过这个词就算，**保守**（多发型一份不存在的线程只是慢）。
    """
    for m in mods:
        for tk in (getattr(m, "toks", None) or []):
            if tk.kind == "ident" and tk.val == "thread_spawn":
                return True
    return False


def _uses_clock(mods: list) -> bool:
    """这个单元用不用虚拟钟（`docs/306` §4 / `docs/315` §2）。

    **回边即 tick 的门**：用了域的单元才让循环回边推钟；一个守卫都没有的单元
    产物逐字节不变（那条"默认档不改现有产物"的纪律）。判据与"要不要发域运行时"
    同一件事，所以扫描的就是那四类语句 —— 保守一点（多扫到只用 `tick;` 的单元也无妨）。
    """
    from dataclasses import fields, is_dataclass
    seen: set[int] = set()
    #: 只看函数体：`module.toks` 是整份 token 流（驱动那 5 MB 走一遍就白花几秒），
    #: 而守卫 / `tick;` / 域块只可能出现在语句里。
    todo = [f for m in mods for f in getattr(m, "funcs", [])]
    while todo:
        o = todo.pop()
        if o is None or isinstance(o, (str, bytes, int, float, bool)):
            continue
        if id(o) in seen:
            continue
        seen.add(id(o))
        if isinstance(o, (Guard, Tick, DomainBlock, Quality, Discharge)):
            return True
        if is_dataclass(o):
            todo.extend(getattr(o, f.name) for f in fields(o))
        elif isinstance(o, (list, tuple)):
            todo.extend(o)
        elif isinstance(o, dict):
            todo.extend(o.values())
    return False


def emit_llvm(mod: Module, lom_root: Path, deps: list[Module] | None = None,
              coverage: bool = False, debug: bool = False) -> str:
    """原生后端: LLVM IR。M0 标量 + M23–M26 聚合 + M1/M2 str + M3/M4 切片。"""
    # **IR 缓存**（`docs/325`）：键覆盖根 + 全部依赖的**字节**、生效维、版次、发射开关
    # 与编译器自身摘要。任何一个变了就重算 —— 缓存只省时间，不改变输出字节。
    import loment_cache                      # noqa: PLC0415
    _ck = loment_cache.key_for(mod, deps, flags={
        "coverage": coverage,
        "debug": debug,
        "lspe_level": getattr(mod, "lspe_level", 0),
        "lspe_mode": getattr(mod, "lspe_mode", ""),
        "answers": ";".join(f"{k}={v}" for k, v in
                            sorted(getattr(mod, "lspe_answers", {}).items())),
    })
    if _ck is not None:
        _hit = loment_cache.get(_ck)
        if _hit is not None:
            return _hit
    _gc_alpha_pass(mod, deps)       # L0/L1/L2（`docs/210`）—— **在 prepare 之前**，要跨模块
    mod, deps = prepare(mod, deps)  # M6
    mods = list(deps or []) + [mod]
    # 实例名必须是**标识符**（`docs/147` §2）。基类型 / 嵌套泛型 / 借用（`ref_` /
    # `refmut_`）都有规则；**数组与切片当泛型实参没有** ——
    # 在这里**按写出来的类型**点名拒，别让下游的布局/取下标报出一条假理由。
    for _m in mods:
        for _x in list(_m.funcs) + list(_m.structs) + list(_m.enums):
            _fg = getattr(_x, "from_generic", "")
            if _fg and not _x.name.isidentifier():
                _disp = f"{_fg}<{', '.join(_x.generic_args)}>"
                raise LomError(getattr(_x, "line", 1), 1,
                               f"泛型实参的形状这一格不收: `{_disp}` —— "
                               f"数组/切片当泛型实参没有名字规则（`docs/147` §2）；"
                               f"用一个具名类型包一层")
    funcs: dict[str, Func] = {}
    consts: dict[str, tuple[str, int]] = {}
    structs: dict[str, Struct] = {}
    enums: dict[str, EnumDecl] = {}
    for m in mods:
        for s in m.structs:
            structs[s.name] = s
        for e in m.enums:
            enums[e.name] = e
        for c in m.consts:
            consts[c.name] = (c.type, c.value)
        for f in m.funcs:
            funcs[f.name] = f
        # 外部函数进**解析表**(调用点要能找到它), 但不进"发 define"那条路 —— 它们发 declare。
        # setdefault: 两个模块声明同一个外部符号是同一件事, 先来的那份留着。
        for x in m.externs:
            funcs.setdefault(x.name, x)
    for m in mods:
        for f in m.funcs + m.externs:
            # 聚合参数/返回值在原生路径可用 (LLVM 结构体按值), 但不保证 C ABI — 勿从 C 直接调用
            _ll_type(f.ret, structs, enums)
            for p in f.params:
                _ll_type(p.type, structs, enums)
            for _, ty, _ln in _collect_locals(
                    f, enums, funcs, structs,
                    block_scope_on(getattr(m, "profile", "") or "")):
                _ll_type(ty, structs, enums)
    out = [
        "; 由 tools/lomentc.py 生成 (native: LLVM IR, docs/144/145)",
        "; clang -O1 driver.c this.ll -o exe",
    ]
    # `choose hosted`（`docs/222` §4.4）：构建那一侧要知道这份产物是**对外**的 ——
    # 它决定链接交给谁（C 工具链还是自举 lomelf）。**写进 IR 而不是让启动器去读源码**：
    # 读源码要启动器懂 Loment 的词法，而这份 IR 本来就是构建的输入。
    # **只有 hosted 才多发这一行** —— sealed 是默认档，于是现存每一份单元的 IR
    # 一个字节都不变（孪生判据逐字节比的那 46 份）。
    _hosted_port = mod.chooses.get("port", CORE_DEFAULTS["port"]) == "hosted"
    if _hosted_port:
        out.append("; loment-port: hosted")
    # `choose no_std`（`#941` / #539）：产物**自己声明**"只用核那一层"。与 `no_gc`
    # 同一条纪律（`docs/227` 判据 B 的形状）：链接器核它真的没把宿主层拉进来。
    # 只有 `no_std` 才多发这一行 —— 默认 `std` 的 IR 一个字节都不变。
    if mod.chooses.get("mode", CORE_DEFAULTS["mode"]) == "no_std":
        out.append("; loment-mode: no_std")
    # `choose no_gc`（`#538`）：产物**自己声明**"我不带收集器"。与 `loment-port` 同一条
    # 理由 —— 构建那一侧（链接器）要能核这句话是真的：声明了 `no_gc` 而 IR 里出现
    # `@__loment_collect` / `@__loment_roots`，链接期点名拒（`docs/227` 判据 B 的镜像）。
    # 只有 `no_gc` 才多发这一行，其余档的 IR 一个字节都不变。
    if mod.chooses.get("gc", CORE_DEFAULTS["gc"]) == "no_gc":
        out.append("; loment-gc: no_gc")
    # `choose lvm_dismemory_true`（`docs/373`）：产物**自己声明**"我按没有地址的那一档跑"。
    # 与 `no_gc` 同一条纪律：只有这一档才多发一行，默认 `no_lvm` / `lvm` 的 IR 一个字节
    # 都不变。**原生链接器读到这行就拒**（原生有地址，链出来只会静默错编）。
    if mod.chooses.get("lvm", CORE_DEFAULTS["lvm"]) == "lvm_dismemory_true":
        out.append("; loment-memory: dismemory")
    out.append("")
    globals_: list[str] = []
    #: 闭包 / 函数值包装的函数体（`docs/348`）：**全部函数体之后**统一发，两个实现同序。
    fn_defs_: list[str] = []
    #: `@__fp_<名字>` 包装的**模块级**去重集（`docs/348`）：包装是一条 `define`，两个函数
    #: 各取一次同一个函数值不能发两条同名定义。每条包装只发一次，位置取**首次使用**处。
    _fn_clos: set[str] = set()
    body: list[str] = []
    # 外部函数声明: 每个外部符号**一条 `declare`**, 按名字去重 (两个模块声明同一个外部
    # 符号是同一件事)。LLVM 自己会按平台 C ABI 给 `declare` 的函数传参 —— 所以调用点
    # **一个字符都不用改**, C ABI 这件事在原生 LLVM 路径上是白拿的 (docs/173 §2)。
    # 真正要自己实现 C ABI 的是**自举那条路**(codegen.lomt / lomelf), 见 docs/173 §4。
    seen_ext: set[str] = set()
    for m in mods:
        for x in m.externs:
            if x.name in seen_ext:
                continue
            seen_ext.add(x.name)
            ps = ", ".join(_ll_type(p.type, structs, enums) for p in x.params)
            globals_.append(f"declare {_ll_type(x.ret, structs, enums)} @{x.name}({ps})")
    cov_counter = [0] if coverage else None
    # **L0 只在这一档下开**（`docs/210` §2）：`gc_manual`（默认）与 `gc_auto` 都**一行不动**。
    # 取的是**根单元**的取值 —— 与 Potato 里那个 `gc` 字段同一个来源。
    #: **`lgc` 时间控制**（`docs/309`）：**任何依赖**里出现都算 —— 它们编进同一份产物。
    _gc_ctl = any(_lgc_sites(m) for m in mods)
    gc_alpha = mod.chooses.get("gc", CORE_DEFAULTS["gc"]) == "gc_auto_alpha"
    # **`gc_auto`**：自动那一档（`docs/210` §2.1 / §2.4）—— 编译器发精确根表 + 在每个分配点
    # 问一句"该收了没有"，收集器在运行期里。与 `gc_alpha` **互斥**（两档不同时成立）。
    gc_auto = mod.chooses.get("gc", CORE_DEFAULTS["gc"]) == "gc_auto"
    # **LMS 第 3 级入口 A**（`docs/253` §5.3）：`alloc` 分配不出时**先收一次再试**，
    # 而不是直接 abort。⚠ **两个条件缺一不可**：
    #   * `lms` 开着 —— 它属于 LMS 第 3 级，不是回收档的事；
    #   * **这份产物里真的有收集器**（`gc_auto` / `gc_auto_alpha` / **`lgc`**）——
    #     `gc_manual` 单独不满足（没有东西可收）；但 `lgc` 落地之后 manual 档**也有**
    #     收集器（`gc_control`），窗口里那句"开"就是它被允许收的时刻。漏掉这一支，
    #     manual 档的窗口一撞 OOM 就直接 abort，而窗口的语义是"这一段可以收"。
    _lms_rescue = _lms_level(mod, "lms_guard") and (gc_auto or gc_alpha or _gc_ctl)
    # **第 3/4/5 级在访存点上的三档**（`docs/253` §5.3–§5.5）：检查 / 跳过 / 退出。
    # 三个都不开就一条检查都不发 —— 没有回答的检查比没有检查更坏。
    _lms_guard = _lms_level(mod, "lms_guard")
    _lms_reject = _lms_level(mod, "lms_reject")
    _lms_crash = _lms_level(mod, "lms_crash")
    _lms_fault = _switch_on(mod, "lms_pangu_true")
    # **运行期维**（`docs/217` / `docs/175` §3.6）。两个方向各一句话：
    #   * `runtime`    ⇒ 产物里**一定**有那段运行期 —— 这里的 `rt_on` 无条件发 `_IR_RUNTIME`；
    #   * `no_runtime` ⇒ 产物里**一定没有** —— 那条**不在这里**：它在 `check()` 里拒
    #     （编译期点名，而不是发射到一半才发现）。两半合起来才是这一维。
    #
    # **`_IR_HEAP` 不跟着 `rt_on` 强发**：那是 64 KiB 的零初全局 + 分配器，程序不 `alloc`
    # 就不该装它（一个只会除法的裸机引导程序不该凭空多 64 KiB 的 .bss）。它仍旧按需 ——
    # 而"用得到 `alloc`"这一半由 `check()` 管着：`no_runtime` 下写 `alloc` 是拒的，
    # 所以"产物里有分配器"必然意味着"根写过 `choose runtime`"。
    # **多一条按需**（2026-10-15）：根开了运行期、而这份单元声明了 `extern fn` ——
    # 真要链外部库了，堆就带上（`_declares_extern` 的说明）。这个判断要用到 `rt_on`，
    # 所以 `rt_on` 在这里先算（它只是一次字典读取，没有副作用）。
    rt_on = mod.chooses.get("runtime", CORE_DEFAULTS["runtime"]) == "runtime"
    # **写屏障要不要挂**（`docs/210` §2.7 / `FujoJTOP/loment#239`）：alpha 档**且**这份
    # 单元真的要那块 arena。判据得在**发射函数体之前**算好 —— 屏障是在 `store8` 站点上
    # 发的，而它引用堆。与自举侧同一条规则（那边预扫描成 `s+516`）。
    _has_heap_pre = _heap_needed([mod, *deps], rt_on)
    #: **这份产物起不起线程**（`#778`）：true 才发运行期锁、才给 alloc/free/根表加锁。
    #: 与 `_heap_needed` 同一个地方算 —— 两者都要在**发射函数体之前**定下来。
    _has_threads = _uses_threads([mod, *deps])
    #: **回边即 tick**（`docs/315` §2）：单元用了虚拟钟才让回边推钟；`domain_clock`
    #: 的 `explicit` 档把它关掉（`docs/308` 里"只有显式 `tick;` 推进时间"的旧语义）。
    _sw = getattr(mod, "switches", None)
    _tick_explicit = bool(_sw is not None and _sw.state("domain_clock_explicit"))
    _tick_auto = _uses_clock([mod, *deps]) and not _tick_explicit
    meta: list[str] = []
    dbg_types: dict = {}  # M59: 局部变量类型 -> DIBasicType (全模块共享一份)

    def _difile(m) -> str:
        """这个模块的源文件**真实路径** -> DWARF 的 `(filename, directory)`。

        **不能拿 `m.name` 当文件名**（那是模块名）：`loment/examples/user_hello.lomt`
        的模块名是 `user_hello`，拼出来的路径指到一个不存在的文件 —— 断点/单步就全错。
        `m.src` 没有（手写的 Module、或从字符串 parse 出来的）时退回旧行为。
        """
        p = getattr(m, "src", None)
        if p is None:
            return f'"{m.name}.lomt"', f'"{lom_root.as_posix()}"'
        # **绝对路径**：相对路径要靠消费方猜基准（编译时的 cwd），而读行表的是**调试器**，
        # 它那边的基准是编辑器的文档 URI —— 猜错就是"断点落不上、栈帧指不到源"。
        ap = Path(p).resolve()
        return f'"{ap.name}"', f'"{ap.parent.as_posix()}"'

    if debug:  # M59: DWARF 最小元数据 (编译单元 + 文件 + 签名类型)
        fn0, dir0 = _difile(mod)            # 编译单元挂**根模块**的文件
        meta += [
            '!0 = distinct !DICompileUnit(language: DW_LANG_C99, file: !1, '
            'producer: "lomentc", isOptimized: false, runtimeVersion: 0, '
            'emissionKind: FullDebug)',
            f'!1 = !DIFile(filename: {fn0}, directory: {dir0})',
            "!2 = !DISubroutineType(types: !3)",
            "!3 = !{}",
        ]
    #: 模块名 -> 它的 `!DIFile` 编号。**每模块一个** —— 一份程序可以 `use` 好几个
    #: `.lomt`，共用一个文件的话，跳进库里的函数会显示根文件，断点也就落错了地方。
    #: 根模块先占上 `!1`（编译单元那句已经引用它了），免得给它发第二份。
    dbg_file: dict = {mod.name: 1} if debug else {}
    globals_ += _class_vtable_globals(structs)
    body += _class_vtable_helpers(structs)
    for m in mods:
        for f in m.funcs:
            if getattr(f, "abstract", False):
                continue  # 抽象方法只有签名桩，给检查器看，不发 define
            scope, lines = None, {}
            if debug:
                fid = dbg_file.get(m.name)
                if fid is None:
                    fn_m, dir_m = _difile(m)
                    fid = dbg_file[m.name] = len(meta)
                    meta.append(f'!{fid} = !DIFile(filename: {fn_m}, directory: {dir_m})')
                scope = len(meta)
                meta.append(
                    f'!{scope} = distinct !DISubprogram(name: "{f.name}", scope: !1, '
                    f'file: !{fid}, line: {f.line}, type: !2, unit: !0, '
                    f'spFlags: DISPFlagDefinition, retainedNodes: !3)')
            g, fd, text = _emit_ir_func(f, funcs, consts, structs, enums, coverage,
                                        cov_counter, scope, lines, meta if debug else None,
                                        dbg_types if debug else None, gc_alpha, gc_auto,
                                        gc_alpha and _has_heap_pre, _has_threads,
                                        _lms_guard, _lms_reject, _lms_crash, _lms_fault,
                                        getattr(mod, "profile", potato_from.DEFAULT_EDITION),
                                        _gc_ctl, _tick_auto, mod.caps, _fn_clos,
                                        mod.chooses.get("lvm", CORE_DEFAULTS["lvm"])
                                        == "lvm_dismemory_true")
            globals_ += g
            fn_defs_ += fd
            body.append(text)
    # **命令入口**（`docs/223`）：声明了命令、又没写 `_start` -> 工具链替它发一个。
    # 条件是三条一起看：有声明、名字取出来了、**没有** `_start`。三种"半截"状态
    # （形状不对 / 双入口 / 没声明却写了 `command_main`）在 `check()` 里就报掉了，
    # 走到这里必然干净 —— 这里再判一次只是不让 `emit_*` 单独被调用时发出畸形 IR。
    if mod.command_line and mod.command and not mod.command_bad \
            and not any(f.name == "_start" for f in mod.funcs):
        _g, _b = _cmd_entry_ir()
        globals_ += _g
        body += _b
    text_all = "\n".join(body)
    if debug:  # M59: 具名元数据 + 编号元数据
        out.append("!llvm.dbg.cu = !{!0}")
        base = len(meta)
        meta.append(f'!{base} = !{{i32 2, !"Dwarf Version", i32 4}}')
        meta.append(f'!{base + 1} = !{{i32 2, !"Debug Info Version", i32 3}}')
        out.append(f"!llvm.module.flags = !{{!{base}, !{base + 1}}}")
        out.append("")
    if coverage:  # M63: 块覆盖计数数组 + 块总数
        out.append("@__loment_cov = global [256 x i64] zeroinitializer")
        out.append(f"@__loment_cov_n = constant i64 {cov_counter[0]}")
        out.append("")
    if rt_on or "@__loment_" in text_all:  # M31: 自带运行时 (无 libc)
        out.append(_IR_RUNTIME)
    if _lms_fault:
        out.append(_IR_FAULT)
    # `print_num` 的那段**单独发**（`docs/296` §2.7）：它与 `_IR_RUNTIME` 同处运行时区、
    # 但只在真的调用了它时才出现 —— 它带一句 x86 的 `syscall` asm。
    if "@__loment_print_num" in text_all:
        out.append(_IR_PRINT_NUM_DIS if mod.chooses.get("lvm", CORE_DEFAULTS["lvm"]) == "lvm_dismemory_true" else _IR_PRINT_NUM)
    # `str_num` 与插值里的整型取值（`str_show` / `str_repr` 的整型分支）共用同一段
    # 十进制转换。判据同样是**源里的名字**（`docs/341`）—— 自举侧要在函数体之前
    # 决定发不发，它那时不知道实参类型。多发的代价是一段没人调用的 internal 函数。
    if _calls_named(mods, ("str_num", "str_show", "str_repr")):
        out.append(_IR_NUM_TO_DEC_DIS if mod.chooses.get("lvm", CORE_DEFAULTS["lvm"]) == "lvm_dismemory_true" else _IR_NUM_TO_DEC)
    # 插值的两个 helper（`docs/341`）。判据是**源里有没有这两个调用**，不是产物文本里
    # 有没有那两条 call —— 自举侧的运行期块写在函数体**之前**，它那时还不知道实参类型；
    # 两边用同一条 token 判据（名字 + 紧跟 `(`、且不是 `fn` 后面的声明），产物才逐字节同。
    _show_used = _calls_named(mods, ("str_show", "str_repr"))
    if _show_used:
        out.append(_IR_BOOL_TO_STR)
    if _calls_named(mods, ("str_repr",)):
        out.append(_IR_STR_REPR)
    if _calls_named(mods, ("str_pad",)):
        out.append(_IR_PAD)
    # 能力域运行时：`guard` 发 `@__loment_guard2`，`tick;` 发 `@__loment_tick`。
    # **两者都不用时一个字节不发** —— 旧程序的产物逐字节不变。
    _guard_rt = ("@__loment_guard2" in text_all or "@__loment_tick" in text_all
                 or "@__loment_qual_store" in text_all
                 or "@__loment_discharge" in text_all
                 or "@__loment_gen_read" in text_all
                 or "@__loment_gen_bump" in text_all
                 or "@__loment_revoke" in text_all)
    if _guard_rt:
        out.append(_IR_GUARD_RUNTIME)
    if "@__loment_audit" in text_all or "@__loment_guard2" in text_all \
            or _guard_rt:  # P4/M38
        # 审计槽 = 顶层能力 + 块级域（`docs/313` §5），所以长度按声明点数来。
        _slots = max(16, getattr(mod, "domain_slots", 0))
        out.append(f"@__loment_audit = internal global [{_slots} x i64] zeroinitializer")
        out.append("")
    all_caps = [c for m in (deps or []) + [mod] for c in m.caps]
    if all_caps:  # P4/M35: 域描述表 (space 名取 FNV-1a 32 位哈希)
        rows = ", ".join(
            "{ i64, i64, i64, i64 } { i64 %d, i64 %d, i64 %d, i64 %d }"
            % (_fnv1a32(c.space),
               0 if c.lo_inf else c.lo,
               -1 if c.hi_inf else c.hi,
               1 if c.revocable else 0)
            for c in all_caps
        )
        out.append(
            f"@__loment_caps = internal constant [{len(all_caps)} x {{ i64, i64, i64, i64 }}] [{rows}]"
        )
        out.append("")
    # **分配器与它的全局同进同出**（`docs/175` §3.4）：`alloc`/`free` 现在是对运行期的
    # **调用**，堆全局不再出现在**单元体**里 —— 判据必须落在"分配器被引用了没有"上，
    # 而不是"堆那个符号出现过没有"。两者分开判会漏发（实测：`free` 一用就报
    # "未定义的标签"；而只用整数除法、不用 alloc 的单元会反过来——发出分配器却没有全局）。
    _needs_heap = ("@__loment_alloc" in text_all or "@__loment_free" in text_all
                   or _has_heap_pre or _gc_ctl)
    # **`hosted` 的堆从宿主来**（`docs/228` 的 A = `docs/219` §8b 的 **S1e**）。
    # 闸门是 `choose port hosted`，因为"堆封在这份产物里"是 `sealed` 的一半含义 ——
    # 一次 `malloc` 是**运行期**对外面的依赖，给 `sealed` 加上它就等于把那条保证改掉
    # （`docs/228` §2）。`sealed` 因此走原来那段文本，**一个字节没动**。
    # **收集器那一档也在这支里**（`docs/230`，= `docs/228` §4 的 B1）：标记表的**行数
    # 就是 arena/8**，所以换 arena 必须**同时**换表 —— 那就是 `_IR_GC_HOSTED`。此前
    # 这一档留在静态 64 KiB 并靠 `; loment-heap: static 65536` 说出来；现在它也吃平台
    # 那一块，那条"不静默"的记号因此**没有再出现的场合**（判据从"它说了"改成"它涨了"）。
    # `gc_auto_alpha` 不用管 —— `hosted` 与它**定义上冲突**（`core_conflicts()`），走不到这儿。
    _hosted_grown = _hosted_port
    # **`extern fn` 那一档的 arena**（`docs/219` §8b 的 **S2**，2026-10-15）：根开了运行期、
    # 这份单元声明了 `extern fn`（于是堆按需带上，见 `_heap_needed`）、而且**不是** `hosted`
    # （那一档本来就吃平台那一块，比这块还大）—— 这一档的 arena 换成**封在产物里、但给够**
    # 的那一种（`_IR_HEAP_FFI`）。真 C 库要 256–512 KiB（zlib 的 `deflateInit`），
    # `_IR_HEAP` 那 64 KiB 装不下 —— 这是 V1（`docs/183` §4）实测剩下的最后一件。
    #
    # **`gc_auto_alpha` 除外，而且是明写的边界**：那一档的收集器
    # （`_IR_GC_TRIGGER_ADAPT`）是**直接寻址** arena 的（`getelementptr [65536 x i8], ptr
    # @__loment_heap, …`），换 arena 就得连它一起换、也就是**再抄一份那段文本**；而 `hosted`
    # 与 alpha **定义上冲突**（`core_conflicts()`），仓库里根本没有"间接寻址的 alpha"这份先例。
    # 所以这一档**留在直接寻址的 64 KiB** —— 与改之前**逐字节相同**，并且**说出来**
    # （`; loment-heap: static 65536`，"不静默"）。留这一格不是因为难：见 `_IR_ARENA_STATIC`
    # 的说明，这是"再抄一份"要不要付的问题，`docs/158` §5 那条孪生纪律要挡的正是它。
    _ffi_heap = rt_on and _declares_extern([mod, *deps]) and not _hosted_port
    _ffi_grown = _ffi_heap and not gc_alpha
    #: arena 是不是**从外面来**的（于是分配器与收集器都得走基址指针 `%hb`）
    _indirect = _hosted_grown or _ffi_grown
    if _needs_heap:
        if _hosted_grown:
            out.append(f"; loment-heap: platform {HOSTED_ARENA_BYTES}")
            if "malloc" not in seen_ext:  # 用户自己 `declare` 过就让他那份说了算
                out.append("declare ptr @malloc(i64)")
            out.append(_IR_HEAP_LMS_HOSTED_CTL if (_lms_rescue and _gc_ctl)
                       else _IR_HEAP_LMS_HOSTED if _lms_rescue else _IR_HEAP_HOSTED)
        elif _ffi_grown:
            out.append(f"; loment-heap: ffi {FFI_ARENA_BYTES}")
            out.append(_IR_HEAP_LMS_FFI_CTL if (_lms_rescue and _gc_ctl)
                       else _IR_HEAP_LMS_FFI if _lms_rescue else _IR_HEAP_FFI)
        else:
            if _ffi_heap:
                # 上面那个例外：说了才不是静默。
                out.append("; loment-heap: static 65536")
            out.append(_IR_HEAP_LMS_CTL if (_lms_rescue and _gc_ctl)
                       else _IR_HEAP_LMS if _lms_rescue else _IR_HEAP)
    # **线程标志**（`#778`）：收集器的触发读它（起过线程就整个不跑），`thread_spawn`
    # 的调用点把它置 1。所以"发收集器"或"发线程锁"任一成立就得有它；两件事都不成立时
    # 一个字节不发（非线程程序的产物因此逐字节不变）。
    if _has_threads or ((gc_auto or gc_alpha or _gc_ctl) and _needs_heap):
        out.append(_IR_RT_THREADS)
    # **运行期锁**（`#778`）：只有真起线程的产物才发 —— 非线程程序的产物逐字节不变。
    if _has_threads:
        out.append(_IR_RT_LOCK)
    # **根表跟着 `gc_any` 发**（见 `_IR_ROOTS`）：`gc_auto` / `gc_auto_alpha` 只要函数里有
    # 指针槽就会往根表写 —— 而收集器**跟着堆发**。两件事解绑，才能让"有根没堆"的单元
    # （alpha 把 alloc 全 L0 提走那种）不至于发出引用未定义全局的产物。**次序是 HEAP→ROOTS→GC**。
    if gc_auto or gc_alpha or _gc_ctl:
        out.append(_IR_ROOTS)
        if _needs_heap:
            if gc_alpha:
                # `gc_auto_alpha` 的**自适应**收集器（`docs/210` §2.4 的"策略池"那一半）：
                # 与 `gc_auto` 同一段 mark-sweep 本体，**触发**换成自适应的那一支。此前
                # alpha 根本不发收集器（L3 残差没人收）—— 这一步让它有。
                out.append(_IR_GC_ALPHA)
            else:
                # `gc_auto` 与"`gc_manual` + `lgc`"共用固定触发这一份；后者默认开关是关的
                # （`@__loment_gc_on = 0`），只有窗口里才收 —— `gc_manual` 的承诺不变。
                # **只在自动档追加**（`docs/210` §2.4）—— 另外两档的产物因此逐字节不变。
                # 它引用 `@__loment_heap`/`@__loment_off`/`@__loment_free`，所以必须排在堆之后。
                # `hosted` 那一份与它**同源**（`_arena_indirect` 机器换的，见 `_IR_GC_HOSTED`）：
                # 收集器要认的是**同一块 arena**，所以 arena 换了它也得换。
                # **FFI 那一档共用同一份**：`_IR_GC_HOSTED` 里的表是 `arena/8` 行，而
                # `FFI_ARENA_BYTES` 与 `HOSTED_ARENA_BYTES` **同数**（1 MiB ⇒ 16384 行）——
                # 这两个数是绑在一起的，不是各挑各的（改一个就得改另一个，见那条常量）。
                out.append(_IR_GC_HOSTED if _indirect else _IR_GC)
    if _gc_ctl:
        # **只在源里出现 `lgc` 时发**（`docs/309`）：没写的程序产物一个字节都不变。
        # 手工档初值 0（默认不收集），自动两档初值 1（`lgc end` 才是暂停）。
        out.append(_IR_GC_CTL_GLOBALS.replace(
            "__LGC_ON__", "1" if (gc_auto or gc_alpha) else "0"))
        out.append(_IR_LGC_NOW)
    # **版次元数据**（`docs/296` §1.1）：每份产物一条，放在全局区**最后**。
    # 外部可见（`global`，不是 `private constant`）—— clang `-O2` 会丢掉没人引用的
    # 私有常量，而这一条正是给 `loment version <exe>` 与 `tur_edition()` 用的。
    _blob = (_TUR_MAGIC + getattr(mod, "profile", potato_from.DEFAULT_EDITION)).encode("utf-8")
    _esc = "".join(f"\\{x:02X}" for x in _blob)
    globals_.append(f'@{_TUR_SYM} = global [{len(_blob) + 1} x i8] c"{_esc}\\00"')
    out += globals_
    if globals_:
        out.append("")
    out.append(text_all)
    # 闭包 / 函数值包装的函数体（`docs/348`）：**在全部函数体之后**。次序 = 函数顺序，
    # 同一函数内 = 发现顺序（嵌套闭包内层先发）。自举镜在 `emit_module` 末尾发同一批。
    if fn_defs_:
        out.append("")
        out += fn_defs_
    if debug:
        out.append("")
        out += meta
    _text = "\n".join(out).rstrip() + "\n"
    if _ck is not None:
        loment_cache.put(_ck, _text)
    return _text


# ---------------------------------------------------------------- CLI

_PRELUDE = """
module __prelude
pub enum Option<T> { Some(T), None }
pub enum Result<T, E> { Ok(T), Err(E) }
"""


def _split_seq_type(ty: str) -> tuple[str, int | None] | None:
    """`[T; N]` -> `(T, N)`；`[T]` -> `(T, None)`；不是这两种返回 None。"""
    if not ty.startswith("[") or ty.startswith("mut [") or not ty.endswith("]"):
        return None
    inner = ty[1:-1]
    depth = 0
    for k, ch in enumerate(inner):
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
        elif ch == ";" and depth == 0:
            elem, num = inner[:k].strip(), inner[k + 1:].strip()
            return (elem, int(num)) if elem and num.isdigit() else None
    return inner.strip(), None


def _lower_ifexpr(name: str, ie: IfExpr) -> list:
    """把 `if` 表达式降成一条 `If` 语句，两支各给 `name` 赋一次值。"""
    def arm(e) -> list:
        if isinstance(e, IfExpr):
            return _lower_ifexpr(name, e)
        ln = getattr(e, "line", ie.line)
        return [Assign(Ident(name, ln), e, ln)]

    return [If(ie.cond, arm(ie.then), arm(ie.otherwise), ie.line,
               then_at=ie.then_at, then_end=ie.then_end,
               else_at=ie.else_at, else_end=ie.else_end)]


def _desugar_ifexpr(mod: Module) -> None:
    """`let x: T = if c { a } else { b };` -> `let x: T; if c { x = a } else { x = b }`。

    2026.3（`docs/335`）。v1 只处理 `let` 的初值；解析期已经保证它不在别的位置。
    降完的节点都是普通语句 —— 检查、发射、L0/L1/L2、Rust 后端一行都不用认识 `IfExpr`。
    """
    def walk(stmts: list) -> list:
        out: list = []
        for s in stmts:
            if isinstance(s, Let) and isinstance(s.expr, IfExpr):
                out.append(Let(s.name, s.type, None, s.line, s.space))
                out += _lower_ifexpr(s.name, s.expr)
            elif isinstance(s, If):
                s.then = walk(s.then)
                s.otherwise = walk(s.otherwise)
                out.append(s)
            elif isinstance(s, While):
                s.body = walk(s.body)
                out.append(s)
            elif isinstance(s, For):
                s.body = walk(s.body)
                out.append(s)
            elif isinstance(s, ForEach):
                s.body = walk(s.body)
                out.append(s)
            elif isinstance(s, Match):
                for _, b in s.arms:
                    b[:] = walk(b)
                out.append(s)
            else:
                out.append(s)
        return out

    for f in mod.funcs:
        f.body = walk(f.body)


def _desugar_matchexpr(mod: Module) -> None:
    """`let x: T = match e { P => a, _ => b };` -> `let x: T; match e { P => { x = a } _ => { x = b } }`。

    2026.3（`docs/336`）。v1 只处理 `let` 的初值；降完的节点都是普通语句。
    """
    def walk(stmts: list) -> list:
        out: list = []
        for s in stmts:
            if isinstance(s, Let) and isinstance(s.expr, MatchExpr):
                if not isinstance(s.expr.subject, Ident):
                    raise LomError(s.line, 1,
                                   "`match` 表达式的 v1 只收**名字**作被匹配值（docs/336）")
                out.append(Let(s.name, s.type, None, s.line, s.space))
                arms = []
                for pat, e in s.expr.arms:
                    ln = getattr(e, "line", s.line)
                    arms.append((pat, [Assign(Ident(s.name, ln), e, ln)]))
                out.append(Match(s.expr.subject, arms, s.expr.line))
            elif isinstance(s, If):
                s.then = walk(s.then)
                s.otherwise = walk(s.otherwise)
                out.append(s)
            elif isinstance(s, While):
                s.body = walk(s.body)
                out.append(s)
            elif isinstance(s, For):
                s.body = walk(s.body)
                out.append(s)
            elif isinstance(s, ForEach):
                s.body = walk(s.body)
                out.append(s)
            elif isinstance(s, Match):
                for _, b in s.arms:
                    b[:] = walk(b)
                out.append(s)
            else:
                out.append(s)
        return out

    for f in mod.funcs:
        f.body = walk(f.body)


# ---------------------------------------------------------------- A3a：尾续处理器
#
# `docs/341` §7.3 / §10.7。A3a 是**参考侧**的一刀，语义故意压得很小：
#
#   * `handle` 只作 `let` 的初值；`perform` 只作**整条语句**或 `let` 的初值；
#     两者都只出现在**函数体或 handle 体的顶层**（不钻进 if/while/match）。
#   * 臂必须是**每个操作一条、恰好一次 `resume`、且在块尾**；臂里不许有
#     `return` / 循环 / 嵌套的效应构造。
#   * 臂是**闭的**：只能引用自己的形参和模块级名字（常量），不许捕获处理器外的局部。
#   * 处理器是**词法**的：`perform` 必须被同一个函数里外层的 `handle` 覆盖。
#
# 降级就是内联（§7.3 的"零续延对象"）：`perform E.op(a…)` 变成
# `let <臂形参> = 实参…; <臂体>`（resume 的值直接落到目标上），`handle` 变成它的体。
# **不造合成名**（§7.8）：自举侧是 token 驱动的，只能用源里已有的标识符。降完
# 检查器/发射器/L0/L1/L2 一行都不用认识效应节点 —— 与 `IfExpr` 同一条路数。


def _eff_contains_effect(o) -> bool:
    return any(_contains_node(o, c) for c in (Perform, Handle, Resume))


def _eff_idents(o, out: set[str] | None = None) -> set[str]:
    out = set() if out is None else out
    if isinstance(o, Ident):
        out.add(o.name)
        return out
    if isinstance(o, (list, tuple)):
        for x in o:
            _eff_idents(x, out)
        return out
    if is_dataclass(o) and not isinstance(o, type):
        for fd in fields(o):
            if fd.name in ("line", "col", "off", "len"):
                continue
            _eff_idents(getattr(o, fd.name), out)
    return out


def _eff_flat_ok(stmts: list) -> bool:
    return all(isinstance(s, (Let, Assign, ExprStmt, Return)) for s in stmts)


def _eff_arm_free(arm: HandlerArm) -> list[str]:
    """臂里**要捕获**的名字：不是形参、也不是臂内 `let` 绑定的标识符。排序给确定性。"""
    local = set(arm.params)
    for s in arm.body[:-1]:
        if isinstance(s, Let):
            local.add(s.name)
    return sorted(_eff_idents(arm.body) - local)


def _eff_declared(stmts, out: set[str] | None = None) -> set[str]:
    """函数 / handle 体里声明过的局部名（含循环与模式绑定）——新鲜性约束用。"""
    out = set() if out is None else out

    def walk(o):
        if isinstance(o, list):
            for x in o:
                walk(x)
        elif is_dataclass(o) and not isinstance(o, type):
            if isinstance(o, Let):
                out.add(o.name)
            elif isinstance(o, For):
                out.add(o.var)
            elif isinstance(o, ForEach):
                out.add(o.var)
                if o.idx:
                    out.add(o.idx)
            b = getattr(o, "bind", None)
            if isinstance(b, str) and b:
                out.add(b)
            for fd in fields(o):
                if fd.name in ("line", "col", "off", "len", "name", "var", "idx"):
                    continue
                if isinstance(o, Handle) and fd.name == "arms":
                    # 臂的形参 / 局部属于**内联点**，不是外层函数的局部。
                    continue
                walk(getattr(o, fd.name))

    walk(list(stmts))
    return out


def _eff_check_arm(arm: HandlerArm, op: EffectOp, errs: list[str],
                   outer: set[str], body_locals: set[str]) -> str | None:
    """校验一条臂；返回 `"resume"` / `"abort"`（出错返回 None）。"""
    if not _eff_flat_ok(arm.body):
        errs.append(f"{arm.line}: 效应臂 `{arm.op}` 里只许平铺语句（A3a："
                    f"`let` / 赋值 / 表达式；收尾只能是 `resume(e);` 或 `return e;`）")
        return None
    resumes = [s for s in arm.body
               if isinstance(s, ExprStmt) and isinstance(s.expr, Resume)]
    returns = [s for s in arm.body if isinstance(s, Return)]
    last = arm.body[-1]
    if len(resumes) == 1 and resumes[0] is last and not returns:
        kind = "resume"
    elif len(returns) == 1 and returns[0] is last and not resumes \
            and last.expr is not None:
        kind = "abort"
    else:
        errs.append(f"{arm.line}: 效应臂 `{arm.op}` 必须以**恰好一次** `resume(e);` "
                    f"或 `return e;` 结尾，且中间没有别的 `resume` / `return`"
                    f"（A3a/A3b 只做尾续与 abort）")
        return None
    for s in arm.body[:-1]:
        if _eff_contains_effect(s):
            errs.append(f"{arm.line}: 效应臂 `{arm.op}` 里不许再嵌 `perform` / `handle` / "
                        f"`resume`（A3a）")
            return None
    # 捕获是**只读**的（A3b）：臂在进入处理器时按值拷一份，写回原变量没有意义。
    free = set(_eff_arm_free(arm))
    for s in arm.body:
        if isinstance(s, Assign):
            t = s.target
            if isinstance(t, Ident) and t.name in free:
                errs.append(f"{s.line}: 效应臂 `{arm.op}` 给捕获的 `{t.name}` 赋值 —— "
                            f"捕获只读（A3b）")
            elif isinstance(t, Index) and isinstance(t.obj, Ident) \
                    and t.obj.name in free:
                errs.append(f"{s.line}: 效应臂 `{arm.op}` 写捕获的 `{t.obj.name}[…]` —— "
                            f"捕获只读（A3b）")
    # 新鲜性（§7.8）：内联不造合成名，所以臂引入的名字不能与函数里的局部撞，
    # 臂引用的外层局部也不能被 handle 体里的同名局部遮住。
    names = list(arm.params)
    for s in arm.body[:-1]:
        if isinstance(s, Let):
            if s.name in names:
                errs.append(f"{s.line}: 效应臂 `{arm.op}` 的局部 `{s.name}` 重复声明")
                continue
            names.append(s.name)
    for nm in names:
        if nm in outer:
            errs.append(f"{s.line}: 效应臂 `{arm.op}` 的形参/局部 `{nm}` 与函数里的"
                        f"局部同名 —— 降级不造合成名（docs/341 §7.8）")
    for nm in sorted(free):
        if nm in body_locals:
            errs.append(f"{s.line}: 效应臂 `{arm.op}` 引用的 `{nm}` 被 handle 体里"
                        f"的同名局部遮住 —— 降级不造合成名（docs/341 §7.8）")
    return kind


def _eff_arm_inline(p: Perform, op: EffectOp, arm: HandlerArm,
                    nname: str | None) -> tuple[list, object, str]:
    """把一次 `perform` 内联成语句：`let <形参> = 实参…; <臂体>`（无合成名，§7.8）。"""
    # 臂可能被同一个处理器里的多个 perform 用：每处内联一份副本，免得共享节点。
    src_body = copy.deepcopy(arm.body)
    out: list = []
    for (_opn, pt), apn, arg in zip(op.params, arm.params, p.args):
        out.append(Let(apn, pt, arg, p.line))
    out += src_body[:-1]
    tail = src_body[-1]
    if isinstance(tail, ExprStmt) and isinstance(tail.expr, Resume):
        value = tail.expr.arg
        if op.ret == "()":
            # 单位返回：`resume(())` 求值后丢弃，没有值可交。
            out.append(ExprStmt(value, p.line))
            return out, None, "resume"
        return out, value, "resume"
    # abort（A3b）：臂给出整个 `handle` 的值，然后跳出包装它的 `while true`。
    assert isinstance(tail, Return) and tail.expr is not None
    assert nname is not None
    out.append(Assign(Ident(nname, p.line), tail.expr, p.line))
    out.append(Break(p.line))
    return out, None, "abort"


def _eff_lower_handle(name: str, ty: str, space: str, h: Handle,
                      env: dict[str, tuple[dict[str, HandlerArm],
                                          frozenset[str], str]],
                      decls: dict[str, EffectDecl],
                      owners: dict[str, list[str]],
                      outer: set[str], errs: list[str]) -> list:
    spec = decls.get(h.effect)
    if spec is None:
        errs.append(f"{h.line}: 处理器处理的效应 `{h.effect}` 没有声明")
        return []
    ops = {o.name: o for o in spec.ops}
    arms: dict[str, HandlerArm] = {}
    abort_ops: set[str] = set()
    body_locals = _eff_declared(h.body[:-1])
    bad = 0
    for a in h.arms:
        if a.op in arms:
            errs.append(f"{a.line}: 效应 `{h.effect}` 的 `{a.op}` 有重复的臂")
            bad = 1
            continue
        op = ops.get(a.op)
        if op is None:
            errs.append(f"{a.line}: 臂 `{a.op}` 不属于效应 `{h.effect}`")
            bad = 1
            continue
        if len(a.params) != len(op.params):
            errs.append(f"{a.line}: 臂 `{a.op}` 有 {len(a.params)} 个参数，"
                        f"声明是 {len(op.params)} 个")
            bad = 1
            continue
        kind = _eff_check_arm(a, op, errs, outer, body_locals)
        if kind is None:
            bad = 1
            continue
        if kind == "abort":
            abort_ops.add(a.op)
        arms[a.op] = a
    missing = [o for o in ops if o not in arms]
    if missing:
        errs.append(f"{h.line}: 效应 `{h.effect}` 少臂：{', '.join(missing)}")
    if bad:
        # 臂里已经点了名：不要再拿一条半懂的臂去内联。
        return []
    if not isinstance(h.body[-1], ExprStmt):
        errs.append(f"{h.line}: A3a 要求 `handle` 体以表达式结尾（它是 `let` 的值）")
        return []
    tail = h.body[-1]
    if _eff_contains_effect(tail.expr):
        errs.append(f"{h.line}: A3a 不支持把 `perform` 嵌在表达式中 —— "
                    f"把它拆成单独一条语句")
        return []
    out: list = [Let(name, ty, None, h.line, space)]
    inner = dict(env)
    inner[h.effect] = (arms, frozenset(abort_ops), name)
    body = _eff_lower_stmts(h.body[:-1], inner, decls, owners, outer, errs)
    if abort_ops:
        # abort 的非局部退出：整个 handle 体包一层 `while true`，abort 臂
        # 写完 `n` 就 `break` —— 体里剩下的语句被跳过。体是平铺的（嵌套的
        # 效应构造已在上面的走查里拒掉），所以这个 `break` 只会命中这层包装。
        body.append(Assign(Ident(name, h.line), tail.expr, h.line))
        body.append(Break(h.line))
        out.append(While(BoolLit(True, h.line), body, h.line))
    else:
        out += body
        out.append(Assign(Ident(name, h.line), tail.expr, h.line))
    return out


def _eff_lower_perform(p: Perform,
                       env: dict[str, tuple[dict[str, HandlerArm],
                                           frozenset[str], str]],
                       decls: dict[str, EffectDecl], owners: dict[str, list[str]],
                       errs: list[str],
                       line: int) -> tuple[list, object | None, str | None]:
    eff = p.effect
    if not eff:
        cand = owners.get(p.op, [])
        if len(cand) != 1:
            errs.append(f"{p.line}: `perform {p.op}` 无法唯一归到某个效应 "
                        f"（候选：{', '.join(cand) or '无'}）")
            return [], None, None
        eff = cand[0]
    spec = decls.get(eff)
    if spec is None:
        errs.append(f"{p.line}: `perform {eff}.{p.op}` 的效应没有声明")
        return [], None, None
    op = next((o for o in spec.ops if o.name == p.op), None)
    if op is None:
        errs.append(f"{p.line}: 效应 `{eff}` 没有操作 `{p.op}`")
        return [], None, None
    if len(p.args) != len(op.params):
        errs.append(f"{p.line}: `perform {eff}.{p.op}` 要 {len(op.params)} 个实参，"
                    f"给了 {len(p.args)} 个")
        return [], None, None
    if any(_eff_contains_effect(a) for a in p.args):
        errs.append(f"{p.line}: A3a 不支持把 `perform` 放在实参里 —— 先拆成一条语句")
        return [], None, None
    entry = env.get(eff)
    arm = entry[0].get(p.op) if entry is not None else None
    if arm is None:
        errs.append(f"{p.line}: `perform {eff}.{p.op}` 没有被同一函数里词法上的 "
                    f"`handle {eff}` 覆盖（A3a 的处理器是词法的）")
        return [], None, None
    return _eff_arm_inline(p, op, arm, entry[2])


def _eff_lower_stmts(stmts: list,
                     env: dict[str, tuple[dict[str, HandlerArm],
                                          frozenset[str], str]],
                     decls: dict[str, EffectDecl], owners: dict[str, list[str]],
                     outer: set[str], errs: list[str]) -> list:
    out: list = []
    for s in stmts:
        if isinstance(s, Let) and isinstance(s.expr, Handle):
            out += _eff_lower_handle(s.name, s.type, s.space, s.expr,
                                     env, decls, owners, outer, errs)
            continue
        if isinstance(s, Let) and isinstance(s.expr, Perform):
            before = len(errs)
            stmts, value, kind = _eff_lower_perform(s.expr, env, decls, owners,
                                                    errs, s.line)
            out.append(Let(s.name, s.type, None, s.line, s.space))
            out += stmts
            if value is not None:
                out.append(Assign(Ident(s.name, s.line), value, s.line))
            elif kind is None and len(errs) == before:
                errs.append(f"{s.line}: `perform` 的值是 `()`，不能绑给 `{s.name}`")
            continue
        if isinstance(s, ExprStmt) and isinstance(s.expr, Perform):
            stmts, value, _kind = _eff_lower_perform(s.expr, env, decls, owners,
                                                     errs, s.line)
            out += stmts
            if value is not None:
                # 语句位置的 perform：resume 的值要求值后丢弃（可能有副作用）。
                out.append(ExprStmt(value, s.line))
            continue
        if _eff_contains_effect(s):
            errs.append(f"{getattr(s, 'line', 1)}: A3a 只支持**语句位置**的 "
                        f"`perform` 与 `let` 初值位置的 `handle`（docs/341 §10.7）")
            continue
        out.append(s)
    return out


def _lower_effects(mod: Module, deps: list[Module] | None = None) -> list[str]:
    """A3a/A3b：验证 + 降级（`docs/341` §7.3 / §10.7）。返回错误列表；有错时可能已半降。"""
    errs: list[str] = []
    mods = [*(deps or []), mod]
    decls: dict[str, EffectDecl] = {}
    for m in mods:
        for e in getattr(m, "effects", []) or []:
            decls.setdefault(e.name, e)
    owners: dict[str, list[str]] = {}
    for en, e in decls.items():
        for op in e.ops:
            owners.setdefault(op.name, []).append(en)
    for m in mods:
        for f in m.funcs:
            outer = {p.name for p in f.params} | _eff_declared(f.body)
            f.body = _eff_lower_stmts(f.body, {}, decls, owners, outer, errs)
        m.effect_runtime = []
    return errs


def _desugar_foreach(mod: Module) -> None:
    """把 `ForEach` 反糖成 `let __tur2_i.N: u32 = 0; while __tur2_i.N < len { ... }`。

    **只给 Tur 2+**（调用方按 profile 决定）。元素类型与长度在**声明文本**上定下来：
    具名变量查作用域；2026.3 的调用源用 `expr_type` 取返回类型，并先插一条
    `let __tur2_s.N = <call>`（`docs/334`，v1 只收调用）。循环变量 `x` 与下标都是
    普通局部：代码生成、L0/L1/L2、Rust 后端都不必认识 for-in。
    """
    funcs = {f.name: f for f in mod.funcs}
    structs = {s.name: s for s in mod.structs}

    def walk_seq(stmts: list, env: dict[str, str], cnt: list[int]) -> list:
        out: list = []
        env = dict(env)
        for s in stmts:
            if isinstance(s, Let):
                out.append(s)
                env[s.name] = s.type
            elif isinstance(s, ForEach):
                src_name = s.src
                src_ty = None
                if s.src_expr is not None:
                    # 2026.3 `for x in <call> {`（`docs/334`）：源是一个调用，类型取
                    # 它的返回类型；v1 只收调用 —— 自举侧只有 `fn_ret` 能给出类型 token。
                    if not isinstance(s.src_expr, Call):
                        raise LomError(s.line, 1,
                                       f"`for {s.var} in <expression>`: v1 takes a function "
                                       f"call returning an array or slice (`docs/334`)")
                    src_ty = expr_type(s.src_expr, env, funcs, structs)
                    seq = _split_seq_type(src_ty or "")
                    if seq is None:
                        raise LomError(s.line, 1,
                                       f"`for {s.var} in <expression>`: the call's return "
                                       f"type is not an array or slice (`docs/334`)")
                else:
                    seq = _split_seq_type(env.get(s.src, ""))
                    if seq is None:
                        raise LomError(s.line, 1,
                                       f"`for {s.var} in {s.src}`: `{s.src}` is not a named "
                                       f"array or slice -- v1 takes `[T; N]` / `[T]` variables "
                                       f"(docs/296 s2.2)")
                elem, n = seq
                cnt[0] += 1
                idx = f"__tur2_i.{cnt[0]}"
                if s.src_expr is not None:
                    # 源先落一个临时局部：调用只求值一次，循环体里的下标都读它。
                    src_name = f"__tur2_s.{cnt[0]}"
                    out.append(Let(src_name, src_ty, s.src_expr, s.line))
                ln = s.line
                cond = Bin("<", Ident(idx, ln),
                           IntLit(n, ln) if n is not None
                           else Call("slice_len", [Ident(src_name, ln)], ln), ln)
                inner = dict(env)
                if s.idx is not None:
                    inner[s.idx] = "u32"
                inner[s.var] = elem
                body = []
                if s.idx is not None:
                    # 下标是 `__tur2_i.N` 的**副本**：体内改 `i` 不影响循环推进。
                    body.append(Let(s.idx, "u32", Ident(idx, ln), ln))
                body.append(Let(s.var, elem,
                                Index(Ident(src_name, ln), Ident(idx, ln), ln), ln))
                body += walk_seq(s.body, inner, cnt)
                # 自增放进 `step`，不放进体：`continue` 必须先自增再回条件，否则跳过
                # 自增就是死循环（`Step` 由 While 发射器在体后与 continue 处各发一次）。
                step = Assign(Ident(idx, ln),
                              Bin("+", Ident(idx, ln), IntLit(1, ln), ln), ln)
                out.append(Let(idx, "u32", IntLit(0, ln), ln))
                w = While(cond, body, ln, tok_at=s.tok_at, tok_end=s.tok_end)
                w.step = [step]
                out.append(w)
            elif isinstance(s, If):
                s.then = walk_seq(s.then, env, cnt)
                s.otherwise = walk_seq(s.otherwise, env, cnt)
                out.append(s)
            elif isinstance(s, While):
                s.body = walk_seq(s.body, env, cnt)
                out.append(s)
            elif isinstance(s, For):
                s.body = walk_seq(s.body, env, cnt)
                out.append(s)
            elif isinstance(s, Match):
                for _, b in s.arms:
                    b[:] = walk_seq(b, env, cnt)
                out.append(s)
            else:
                out.append(s)
        return out

    for f in mod.funcs:
        env = {p.name: p.type for p in f.params}
        f.body = walk_seq(f.body, env, [0])


def load(path: Path, sw: SwitchTable | None = None, lspe_level: int = 3,
         profile: str | None = None, lspe_mode: str = "full",
         answers: dict[str, str] | None = None) -> Module:
    # **发行版锁**（用户 2026-11-17，`docs/349` §10）：`.lls` 是**规范/语义源**，
    # **发行版工具链永不编译它**。锁与 `choose vm` 那把同源（同一个渠道常量，
    # `docs/231` §2），但这一次是**锁死** —— 不随版本解锁：`.lls` 里的"执行规则"是
    # 判据的尺子（`semantics/loment_sem.lls`），不是用户程序。发行版打包时只翻
    # `loment_channel.RELEASE` 那一行，于是这条闸在包里自动生效。
    #
    # 闸在**装载**这一层而不是 `check()`：自举侧的检查器只有 token 流、看不见文件名，
    # 而两边的拒绝必须落在同一个位置概念上（"这份文件不被读"）。
    import loment_channel                      # noqa: PLC0415
    if loment_channel.RELEASE and path.suffix == ".lls":
        raise LomError(0, 0,
                       f"发行版不编译 `.lls` 文件（{path.name}）：它是规范/语义源，"
                       "只随开发工具链使用（渠道锁，`docs/349` §10）")
    # **前门**（`docs/188` §7.2）：读法由**声明**决定，不由后缀或嗅探。
    # 一份 `choose write grammar python` 的 `.lomt` 按 `docs/188` §0 **仍然是 Loment**，
    # 只是拼法不同 —— 所以这里先把它**翻成 Loment 源码**再往下走。
    # **全程在本进程里算，不拉起 python / java / …**（用户定死的那条）。
    # 写明了 `grammar loment` 的那一行也在这里被抹成等长空白 —— **parser 不参与**，
    # 所以语言面两个实现、种子，这一格都不用动。
    #
    # import 放函数里：`potato_from` 会把各门翻译器按需拉进来，而**绝大多数文件是 Loment**。
    from potato_from import front_door          # noqa: PLC0415

    _fu = front_door(path)
    # **版次是整程序属性**（`docs/296` §1.1）：依赖按根单元那一档读。根没声明时用它
    # 自己的 —— 前门已经把它解成**默认版次**（最新那一版，`DEFAULT_EDITION`）。
    # 自举侧一直是这个口径（`PROF_OFF` 只由根写）。
    _eff = profile or _fu.profile
    text = _fu.source
    if _eff in TUR2_PLUS and _fu.profile not in TUR2_PLUS:
        # 依赖自己没有 tur2 声明，但程序是 tur2：纯糖照样要抹（与自举侧同一个口径）。
        from potato_from import _tur2_sugar      # noqa: PLC0415
        text = _tur2_sugar(text)
    # **字符串插值**（`docs/341`）：`f"…"` 也不是语法构造，是读法 —— 在 parse 之前
    # 改写成 `str_concat` / `str_show` 链，于是 lexer / parser / checker / codegen
    # 一行都不动。与 `_tur2_sugar` 一样按**生效版次**算（整程序属性）。
    _cmap = None
    if _eff in TUR3_PLUS:
        import loment_fstr                        # noqa: PLC0415
        text, _cmap = loment_fstr.rewrite(text)
    # 开关**在词法流上**落定（`docs/182` §2）：`set choose X {…}` 开着就把体摊到顶层、
    # 关着就整段抹掉, 那两行本身不进 AST。**这一步必须在 parse 之前** —— 顺序问题
    # （取值可能写在体的后面）在 token 流上就消失了。
    #
    # **两张表，别混**（`docs/182` §1.10）：
    #   * `sw`  = **整个程序**的表，来自预扫（`prescan_switches`），可能含**别的单元**
    #     定义的开关 —— 裁减要用它，否则 `addin` 进来的开关管不到这里。
    #   * `own` = **本模块自己**声明了哪些 —— 只有"库不许 `choose`"用它。
    #
    # 混成一张表的话，每个被 `use` 进来的库都会"因为全局表里有定义"而被误判成**库写了
    # choose** —— 那会把 E022 第三条变成对所有库开火。
    try:
        toks = lomc.lex(text)
    except LomError as _lexe:
        # 改写之后的列号要**映射回用户写的那一行**（`loment_fstr.ColMap`）。
        if _cmap is not None and _lexe.line > 0:
            raise LomError(_lexe.line, _cmap.map(_lexe.line, _lexe.col),
                           _lexe.msg) from None
        raise
    # **版次不静默**（`potato_from.DEFAULT_EDITION` 的注）：无声明单元里**声明**了
    # 新版次的关键字（`break` / `continue` / `defer` / `print_num` / `lgc`）时，
    # 旧读法会把它当标识符、新读法会把它当语法 —— 同一份源**静默改义**。
    # 这里响亮地拒：改名，或在文件头写 `choose write grammar <旧版次>` 钉住读法。
    # 只在**生效版次比这份源自己写的更新**时触发；显式写了当前版次的人已经选过了。
    if _eff in TUR2_PLUS and (_fu.spelling == "" or _fu.profile != _eff):
        _hits = potato_from.edition_collision_hits(
            toks, potato_from.collision_names_through(_eff))
        if _hits:
            _ln, _col, _nm = _hits[0]
            raise potato_from.FrontDoorRefused(
                f"第 {_ln} 行: `{_nm}` 在新版次里是语法关键字，而这份源没有把读法"
                f"钉在它上面 —— 旧读法把它当标识符，默认读法把它当语法，"
                f"两者含义不同。改个名，或在文件头写 `choose write grammar tur2026.1`"
                f"（或 `tur2026.2`）钉住旧读法。")
    own = SwitchTable()
    _collect_switches(toks, own)
    tbl = sw if sw is not None else own
    tt = _apply_switches(toks, tbl, collect=False)
    # `comefor` 的展开（`docs/184` §9 S4.1）：**也在 token 层，也在 parse 之前**。
    #
    # **必须在开关之后**，理由与"关着就解析跳过"是同一条：一个关着的 `set choose` 体里
    # 写的 `comefor` 该连 token 都不剩。反过来先展开的话，那段体里的方言词会先被认成
    # **一次使用**（而它本该整段消失）—— 顺序错一步，症状是"关着的语法仍然生效"。
    import loment_comefor

    tt, _dias = loment_comefor.expand(tt, text)
    try:
        mod = Parser(tt, text, profile=_eff).parse()
    except LomError as _pe:
        if _cmap is not None and _pe.line > 0:
            raise LomError(_pe.line, _cmap.map(_pe.line, _pe.col), _pe.msg) from None
        raise
    # **开关表先挂上**（原先在下面几条之后）：LSPE 的 `bounds` 普查要读 LMS 的档位，
    # 而档位既可能来自档名、也可能来自 `choose close lms_guard` 这种显式覆盖 ——
    # 后者只在表里。挂晚了，普查会退回档名，于是"关着 guard 却记了 g1 站点"（#1021）。
    mod.switches = tbl          # **整个程序**的表（单文件装载时就是 `own`）
    # LSPE 的站点普查（`docs/262` §5.1）：在**最终 token 流**上算一次。
    # 与自举侧 `potato.lomt` 的 `pt_lspe` 同一条规则 —— twin 的计数不能漂。
    # LMS 的 g1 内联界检查也是站点（`#1021`）：档位从**开关表**读（预扫已按档铺过
    # 初值），与发射器同一个读法。
    _lms_on = frozenset(n for n in LMS_TOGGLES if _lms_level(mod, n))
    # `docs/361` SDK 1.0：编译器只有一条 LSPE 入口 —— SDK 的 `audit()`。调度器
    # 属于 SDK，不在检查器里：SDK 先算计划，再交给主检查器跑域/借用/效应/GC 等
    # 子检查器，并把 E11 的站点追加在普查之后（顺序与旧路径逐字节相同）。计划仍以
    # `_plan` 进台账内部字段（`public()` 会剥掉），所以 Potato 产物逐字节不变。
    _scoped = block_scope_on(_eff)
    _lspe_audit = lspe.audit(
        tt, mod.name, dims=effective_dims(mod), level=lspe_level,
        lms=_lms_on, slots=getattr(mod, "slots", {}),
        scoped=_scoped,
        shadowed=(_shadowed_names(mod) if _scoped else {}))
    mod.lspe_plan = _lspe_audit.plan
    mod.lspe_sites = _lspe_audit.sites
    mod.lspe_unsourced_lines = _lspe_audit.unsourced
    mod.lspe_passes = _lspe_audit.passes
    mod.lspe_level = lspe_level
    mod.lspe_mode = lspe_mode
    # 回答通道（`docs/262` §6 / `#755`）：同目录的 `lspe.answers` 是团队共享、可评审、
    # 进版本库的那一份；显式传入的（`--answer`）优先。
    if answers is None:
        _ap = path.parent / "lspe.answers"
        if _ap.is_file():
            import lspe as _lspe_q
            answers = _lspe_q.parse_answers(_ap.read_text(encoding="utf-8"))
        else:
            answers = {}
    mod.lspe_answers = answers
    # 方言清单挂在模块上，供 Potato v4 用（`docs/184` §9 S4.3）。**定义那一段已经被
    # 抹掉了**，所以这是唯一还记得"这份源用了哪些自定义语法"的地方。
    mod.dialects = _dias
    # **表层语法**（`docs/188` §2）挂在模块上，供 Potato v6 用。前门已经算出来了
    # （`front_door` 的 `FrontUnit.grammar`：原生写法一律是 `loment`，`rust` 也是
    # 基础语法的一种拼法、归到 `loment`；别的写法给的是那一门的规范名）。
    # 与 `dialects` 同一个做法：不是 dataclass 字段，是装载时挂上去的。
    mod.grammar = _fu.grammar
    # **版次**（`docs/296` §1.1）：规范名 `tur2026.1` / `tur2026.2` / `tur2026.3`。与 `grammar` 不同 ——
    # 后者说的是"哪一门写法"，前者说的是"这一门写法的哪一版"。Tur 1 的文件永远读作
    # `tur2026.1`，行为不变。
    mod.profile = _eff
    mod.spelling = _fu.spelling    # 源里写的拼法（空 = 没写）；编译期提示用
    if _eff in TUR2_PLUS:
        # Tur 2 的 `for x in xs`（`docs/296` §2.2）：反糖成普通 While，下游不必认识它。
        # 2026.3 继承（版次累积）。
        _desugar_ifexpr(mod)     # 先降 if 表达式（它可能出现在 for 体里）
        _desugar_matchexpr(mod)
        _desugar_foreach(mod)
    mod.own_switches = own      # 本模块**自己**写的 —— 只有"库不许 choose"用它
    # **包清单的前置条件**（`docs/325`）：模块自己没写某一维时，取同包 `pkg.lomp`
    # 的 `choose()`。它同时是**根单元的默认档**（店里的模块当根编时照旧编得过）与
    # **依赖的需求**（根不满足就报 —— 由 `check()` 那条既有规则发）。
    # 逐维注入：模块显式写的那一维优先，`choose_lines` / `own_switches` 都不动它，
    # 所以"这一维写了两次"不会因为清单而误报。
    mod.pkg_requires = ""
    _pn, _pwords, _preq = _pkg_manifest(path)
    if _pwords:
        for _w in _pwords:
            _dim = CORE_DIM_OF.get(_w)
            if _dim is None or _dim in mod.chooses:
                continue
            mod.chooses[_dim] = _w
            if _dim == "runtime":
                mod.rt_from_pkg = _pn or path.parent.parent.name
    mod.pkg_requires = _preq
    # `addin` 的行单独记一份 —— 它被抹掉了，而"库里写了 `addin` 却没生效"要能报出来。
    _d = 0
    for _i, _t in enumerate(toks):
        if _t.kind == "punct" and _t.val in "{[(":
            _d += 1
        elif _t.kind == "punct" and _t.val in "}])":
            _d -= 1
        elif _d == 0 and _t.kind == "ident" and _t.val == "addin" \
                and _i + 1 < len(toks) and toks[_i + 1].kind == "ident":
            mod.addin_lines.append((toks[_i + 1].val, _t.line))
    # 命令声明（`docs/223` 形态 B）。**在 token 流上读**，与 `addin` / `source_ext` 同一层
    # 理由：它是标签、不是语法 —— 让它进 AST 就要动 lexer/parser/checker/codegen 两套实现。
    mod.command_line, mod.command, mod.command_bad = command_label_from_tokens(toks)
    # 命令体入口。与 `_start` 互斥，两个都是进程入口（`check()` 里报）。
    mod.command_main = any(f.name == "command_main" for f in mod.funcs)
    names = {e.name for e in mod.enums}  # M10: 预置 Option/Result
    if "Option" not in names or "Result" not in names:
        pre = Parser(lomc.lex(_PRELUDE), _PRELUDE).parse()
        for e in pre.enums:
            if e.name not in names:
                e.from_prelude = True
                # line 归零: 注入项的行号来自 **prelude 文件**, 原样留着的话文档生成器会
                # 拿它去查**目标文件**的行 —— 实测 Result 会抄到上文某条 capability 的注释。
                # 注入项在目标文件里没有行, 就该是 0 (Loment 版 lomdoc 也是这么做的)。
                e.line = 0
                # 变体行号同理：它们指向 **prelude 文件**，拿它们去查目标文件会抄到
                # 无关的注释。空表 = 没有可用的行号。
                e.variant_lines = []
                mod.enums.append(e)
    # 记住源文件在哪 —— 调试信息（DWARF 的 `!DIFile`）要它。见 `Module.src` 的注释。
    #
    # **翻译出来的单元不声称源文件是那一份 `.lomt`**：`!DIFile` 说的是"行号属于哪个文件"，
    # 而这份的行号来自**翻译后的正文** —— 声称了就成了一句把调试器**引向错行**的话
    # （`docs/179` §6.5 那一类）。`m.src` 缺席时下游退回旧行为，**比说错话好**。
    mod.src = None if _fu.translated else path
    return mod


# ---------------------------------------------------- 结构化诊断 (docs/182 §5)
#
# 报错器 `lomenterr` 的输入前提：编译器要能吐**机器可读**的诊断，而不是只有人看的文本。
#
# **为什么另给一条路径，不混进 stderr**：stderr 上同时存在两种格式，解析方就得"嗅"；
# 本仓一贯反对嗅 —— `docs/179` §6 那个 `clang` 按后缀认语言的坑，症状正是"rc=0 却什么
# 都不产出"。另开 fd 在 PE/POSIX 上语义不一致（Windows 上 fd 3 不是继承来的），路径最稳。
#
# **`title`/`hint` 不在这里**（`docs/182` §5.3）：编译器只报"是什么、在哪" ——
# `code` + 位置 + 原文片段，**不解释**。标题与修复建议由**报错器** `lomenterr` 拿 `code`
# 去查 `surface_data` 补。
#
# 为什么这么切：两个实现的**消息文本本来就不同**（参考吐整句中文，自举手里只有
# 码 + token 索引），`docs/158` §4 记着这类分叉。硬凑"两侧 JSONL 逐字节一致"只会造出
# 一堆假一致；诚实的靶子是**码一致 + 形状一致**。切干净之后，自举驱动**根本不需要那张表**，
# 第三份手抄从设计上就不存在 —— 渲染本来就是报错器该干的事。
#
# **一行一条 JSON（JSONL）而不是一个数组**：边报边写，崩在半路也已经落盘。
DIAG_FIELDS = ("file", "line", "col", "code", "message")


def _leading_line(msg: str) -> int:
    """`check()` 的消息形如 `"12: 文本"`（**只有行，没有列**）。取不出行号就是 0。

    不引 `re`：这个文件一直没用过正则，为切一个冒号引进来不值。
    """
    head, sep, _ = msg.partition(":")
    head = head.strip()
    return int(head) if sep and head.isdigit() else 0


#: 不是"消息点名的那个名字"的词：关键字、内建类型、以及消息里常见的动词。
#: 推断列号时一律跳过 —— 少给一列比给一列**错的**好（与渲染器"只印确实知道的那部分"同一条）。
_COL_STOP = frozenset("""
fn let mut return if else while for match use module pub const struct enum impl trait
capability guard as true false and or not
u8 u16 u32 u64 i8 i16 i32 i64 bool ptr str void
syscall4 syscall6 syscall7
""".split())


def _col_from_msg(text: str, line: int, msg: str) -> int:
    """语义错只带行号（`check()` 的约定）；**能从消息里无歧义地定出列**时补上（`#5`）。

    规则保守：消息里出现的标识符，必须**恰好一个**不是关键字、且在那一行里**恰好出现
    一次** —— 才用它的列。`使用未声明的变量 nosuchv` 定得出；`函数 f 参数 K 重复`
    定不出（`f` 与 `K` 都在行里），那就回 0，让调用方沿用"整行"的旧行为。
    """
    if line <= 0 or not msg:
        return 0
    rows = text.split(chr(10))
    if line > len(rows):
        return 0
    row = rows[line - 1]
    hits: list[int] = []
    seen: set[str] = set()
    for name in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", msg):
        if name in _COL_STOP or name in seen:
            continue
        seen.add(name)
        if len(re.findall(r"(?<![A-Za-z0-9_])" + re.escape(name) + r"(?![A-Za-z0-9_])", row)) == 1:
            hits.append(row.index(name) + 1)
    return hits[0] if len(hits) == 1 else 0


def diag_record(src: Path, line: int, col: int, msg: str) -> dict:
    """一条裸消息 -> 一条结构化诊断。**分类复用 `loment_diag.RULES`，不新造一份**
    （两份分类表必然漂，见 `docs/179` §8.1 第 4 条那个"同一批字段被查两遍"的教训）。

    取的是 `classify()` 的**第一个返回值**（码）；标题/建议不在这里出（见上）。
    """
    # 延迟 import：`loment_diag` 顶部就 `import lomentc`，模块级 import 会成环。
    import loment_diag
    code = loment_diag.classify(msg)[0]
    return {"file": str(src), "line": line, "col": col, "code": code, "message": msg}


def write_diags(out: str | None, records: list[dict]) -> None:
    """把诊断按一行一条 JSON 写到调用方给的路径。没给路径就什么都不做。"""
    if not out or not records:
        return
    p = Path(out)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8", newline="\n") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"[DIAG] {len(records)} 条 -> {out}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="lomentc", description="L1 Loment 编译器 v0")
    ap.add_argument("file", help=".lomt 源文件")
    ap.add_argument("--diag-out", metavar="PATH",
                    help="把诊断按一行一条 JSON 写到这里（供外部报错器渲染，docs/182 §5）")
    ap.add_argument("--emit-rust", metavar="PATH")
    ap.add_argument("--emit-potato", metavar="PATH")
    ap.add_argument("--emit-llvm", metavar="PATH", help="LLVM IR (native M0: 标量子集, docs/144)")
    ap.add_argument("--lms-report", metavar="PATH",
                    help="LMS 第 2 级（管理器）：把这份单元的内存图写到 PATH（docs/253 §5.2）")
    ap.add_argument("--coverage", action="store_true", help="M63: IR 块覆盖计数 (配合 --emit-llvm)")
    ap.add_argument("--debug", action="store_true", help="M59: DWARF 行表元数据 (配合 --emit-llvm)")
    ap.add_argument("--print", dest="print_target", choices=("rust", "potato", "llvm"))
    ap.add_argument("--check", action="store_true")
    #: **这个单元注册的命令名**（`docs/223`）。给构建前端用的：它们要拿它去命名产物
    #: （`loment-<名字>`）。没声明就打印一个空行 —— 调用方按"空 = 不是命令"处理。
    #: 单独一趟而不是从 IR 里读：声明读在**装载**那一层，链接器那边看不到它。
    ap.add_argument("--print-command", action="store_true",
                    help="打印本单元注册的命令名 (没声明就打空行), docs/223")
    ap.add_argument("--lom-root", default=None, help="use 的 .lom 搜索根 (默认仓库根)")
    ap.add_argument("--lspe-level", type=int, default=3, choices=(0, 1, 2, 3, 4),
                    help="LSPE 上下文级别（默认 3；只缩不放）")
    args = ap.parse_args(argv)

    # `--diag-out`: **现在就建/清空**, 不是等出错了再建 —— 与自举驱动同一口径 (docs/182 §5)。
    # 这样上一次跑剩的旧文件不会被这一次误读 (空文件 = "这一次没有诊断"), 而路径写错
    # 会**立刻**炸出来, 不是"编译通过所以没写文件"看不出来。
    if args.diag_out:
        Path(args.diag_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.diag_out).write_text("", encoding="utf-8", newline="\n")

    # M46: 形式对象不可关闭 —— 产出任何后端工件必须同时导出 Potato 形式对象。
    if (args.emit_rust or args.emit_llvm) and not args.emit_potato:
        print("[ERR] M46: 编译器强制导出形式对象 —— 需同时给出 --emit-potato PATH",
              file=sys.stderr)
        return 2

    root = Path(args.lom_root) if args.lom_root else Path(__file__).resolve().parent.parent
    path = Path(args.file)
    try:
        # 预扫 → 装载 → 解析依赖，**一个入口**（`docs/182` §1.10）。
        mod, deps = load_unit(path, root, lspe_level=args.lspe_level)
    except LomError as e:
        print(f"[ERR] {path}: {e}", file=sys.stderr)
        # 位置指不出来的那一档（`line == 0`，例如"前门拒了这份源"）**不写**结构化诊断 ——
        # 写进去就等于给它编了一个行号，而那个行号会被渲染器当真。
        #
        # **`E028`..`E030` 那几条不受这条管**（`issue #8`）：它们说的就是"这条诊断不属于
        # 某一行"（文件读不到、产物写不出去、单元太大），所以它们**写**，`line` 明写 **0**。
        # 渲染器那边认得 0 = 没有位置，既不印 `:0`、也不去源里切那两行。
        if e.line > 0:
            write_diags(args.diag_out, [diag_record(path, e.line, e.col, e.msg)])
        return 1
    except OSError as e:
        # **文件这一层的失败**（`issue #8`）：路径不存在、给的是目录、没有读权限。
        # 这一路原先**一句话都没有** —— `Path.read_text` 抛 `FileNotFoundError` /
        # `PermissionError` / `IsADirectoryError`，用户拿到的是 Python 栈。它与"源码写错了"
        # 是两件事（源码一个字符都还没看），所以它有自己的码，`line` 是 0。
        msg = f"读不了输入文件 {path}: {e.strerror or e}"
        print(f"[ERR] {path}: {msg}", file=sys.stderr)
        write_diags(args.diag_out, [diag_record(path, 0, 0, msg)])
        return 1


    try:
        errs = check(mod, deps=deps)
    except LomError as e:
        # `#655`：`check()` **自己会抛**（`RecursionError` 就被它转成一条 `LomError`，
        # 见 `_RECURSION_FLOOR` 上面那段），而 `main` 只护住了 `load_unit` 与 `emit_*` ——
        # 于是编译器为这种情况写好的那句话被 Python 栈盖掉，`--diag-out` 还是空的：
        # 编辑器与 CI 看到的是"编译失败、零条诊断"。
        #
        # 位置确实不知道（消息本身就是"太深了"），所以照 `E028` 那一档的口径写 `line` 0，
        # 而不是不写 —— 不写就是上面那个空文件。
        print(f"[ERR] {path}: {e}", file=sys.stderr)
        write_diags(args.diag_out, [diag_record(path, e.line, e.col, e.msg)])
        return 1
    if errs:
        print(f"[ERR] {path}: {len(errs)} 项语义错误:", file=sys.stderr)
        for e in errs:
            print("  " + e, file=sys.stderr)
        # `check()` 的消息带行不带列，所以要切一次前缀（见 `_leading_line`）。
        # `check()` 只给行；能无歧义定出列时补上（`_col_from_msg`，`#5`）。
        _text = path.read_text(encoding="utf-8", errors="replace")
        write_diags(args.diag_out,
                    [diag_record(path, _l, _col_from_msg(_text, _l, e), e)
                     for e in errs for _l in (_leading_line(e),)])
        return 1

    if args.print_command:
        # 只回答"这个单元注册了哪条命令"。**放在 check 之后**：声明不合法时先报错，
        # 不能把一个非法名字当成构建前端要的那个名字（那样构建器会照着写一个畸形产物名）。
        print(mod.command or "")
        return 0

    try:
        rust = emit_rust(mod, root, deps)
        potato = emit_potato(mod, root, deps)
        llvm = emit_llvm(mod, root, deps, coverage=args.coverage, debug=args.debug) \
            if (args.emit_llvm or args.print_target == "llvm") else ""
        if args.lms_report:
            rep = lms_report(mod, deps)
            rp = Path(args.lms_report)
            rp.parent.mkdir(parents=True, exist_ok=True)
            rp.write_text(rep, encoding="utf-8", newline="\n")
            print(f"[OK] {path} -> {args.lms_report} ({len(rep)}B)")
    except LomError as e:
        print(f"[ERR] {path}: {e}", file=sys.stderr)
        write_diags(args.diag_out, [diag_record(path, e.line, e.col, e.msg)])
        return 1

    if args.print_target:
        sys.stdout.write({"rust": rust, "potato": potato, "llvm": llvm}[args.print_target])
        return 0

    targets = {
        "rust": (args.emit_rust, rust),
        "potato": (args.emit_potato, potato),
        "llvm": (args.emit_llvm, llvm),
    }
    if not any(dest for dest, _ in targets.values()) and not args.check \
            and not args.lms_report:
        print("[ERR] 未指定输出 (--emit-rust / --emit-potato / --print / --check)", file=sys.stderr)
        return 2

    diffs: list[str] = []
    for kind, (dest, want) in targets.items():
        if not dest:
            continue
        p = Path(dest)
        if args.check:
            if not p.exists():
                diffs.append(f"{dest}: 缺失")
            elif p.read_text(encoding="utf-8") != want:
                diffs.append(f"{dest}: 与转译结果不一致")
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(want, encoding="utf-8", newline="\n")
            print(f"[OK] {path} -> {dest} ({len(want)}B)")
    if args.check:
        if diffs:
            print(f"[DIFF] {path}: {len(diffs)} 项漂移:", file=sys.stderr)
            for d in diffs:
                print("  " + d, file=sys.stderr)
            return 1
        print(f"[OK] {path}: 生成物与磁盘一致")
    return 0


if __name__ == "__main__":
    sys.exit(main())
