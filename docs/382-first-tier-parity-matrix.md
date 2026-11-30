# 382 · 第一梯队对位矩阵（Rust / C++ / Zig / Go / Swift）

> 状态: **主矩阵合齐**（2026-11-29）：§2–§7 语言侧 15 行已核；§8 平台 6 行；§9 工具链并入
> `docs/384` 的 13 行；§10 标准库并入 `docs/383` 的 12 行；§12 出 P0 认领单 5 条。
> 基点: `origin/main` `a4600046`（#2151 自举链接器 chmod 0755；上一档 `20f7dc28` = #2154 把 `379-trust-quorum` 改名 `381`）。分支 `dept/ideas`。
> 每次升基点，§13 的 64 个 `文件:行` 锚点必须对**新基点**复跑（脚本见 §13.8）。
> 上游: `docs/379`（银行收银系统标尺的五层缺口）· `docs/158`（冻结面）· `docs/210`（GC/arena）·
> `docs/241`（internet）· `docs/245`（线程）· `docs/173`（FFI）· `docs/348`（函数指针与闭包）·
> `docs/356`（Dissigsegv）
> 一句话: **这张表回答"这一格今天是否真的成立"与"它是不是 0.1.6 这条线的骨干"**；不回答工期。

---

## 0. 读法（先读本节，再看任何一行）

### 0.1 证据列只允许一种写法：`路径:行`

一格里只写**一个**定位串，最多两个用 ` + ` 连接：

- `tools/lomentc.py:13597`
- `docs/245-loment-threads.md:274`
- `tools/lomentc.py:1097` + `tools/lomentc.py:1188`

四条规则：

1. **1-based 行号，相对仓根，且对 `origin/main` `a4600046` 成立。** 本仓检出常态落后，
   行号会漂；漂了就重核，不许沿用旧行号。实例：`docs/379` 写的 `tools/lomentc.py:1011`
   指 `alloc` 的 64 KiB arena，在今天已经是 `@__loment_free` 的中间 —— arena 在 `:1097`。
   这不是谁写错了，是**行号必须跟着基点重核**。
2. **判"缺"时，证据行必须是"说出缺席"的那一行**：封闭的顶层关键字表（`:4847-4848`）、
   内建函数表（`:56-72`）、只收标识符的类型参数表（`:4653-4654`）、文件头边界声明。
   **不许**写"我 grep 了整个仓没有"。
3. **一条也指不到 ⇒ 写 `未核`。** `未核` 不是 `缺`，它是"没人核过"。判 `未核` 的行，
   Loment 列里不许同时出现"缺"字。
4. 禁止：裸文件名、GitHub URL、`见 docs/xxx`（无行号）、"大概是"、"应该"、"差不多"。

### 0.2 判定四档（`判定` 列）

| 判定 | 含义 | 这一格的证据长什么样 |
|---|---|---|
| `有` | 默认档可用，且已有一条**绿**判据 | 代码行 + 判据名 |
| `半` | 能用，但有明写的边界 / 开关 / 未互通 | **写出那条边界的那一行** |
| `缺` | 能力面没有，且有行证明没有 | 说出缺席的那一行 |
| `未核` | 没人核过 | `未核` |

### 0.3 外语言列（Rust / C++ / Zig / Go / Swift）

只写**对位物的名字**，不评分、不比优劣。每格 ≤ 40 字；写不下说明这一格切粗了，拆行。

### 0.4 成本

人日，指"一个熟悉本仓的人"：`S` ≤2 · `M` 3–10 · `L` 11–30 · `XL` >30。
只算"把这一格从今天的判定推到 `有`"，**不含**认证、生态与文档。`—` = 已在，无新工。

### 0.5 本表不声称跑过判据

`判定` 来自代码行；`证伪判据` 列是"怎么把它变成红/绿"的命令。
**真跑过的行单独记在 §13**（今天 6 条，命令与输出都在）。

### 0.6 `0.1.6 定位` 列：三档，一个判据

唯一判据 —— **它是不是 0.1.6 这条线的骨干**。

| 取值 | 判据（写成反问句，能被反驳） |
|---|---|
| `必须` | 不发这一条，0.1.6 的对外说法就是假话 / 会被"这也叫系统语言"一句话击穿 |
| `0.1.7+` | 缺口真实，但**它不是这条线的骨干**；必须在 §12 写一行"为什么不进 0.1.6" |
| `观望` | 证据不足以判定做不做；**必须同时是 `未核`**，或写明还差哪一块证据 |

两条纪律（用户 2026-11-29 定）：

1. **判定与工期无关。** 不许因为"32 天做不完"把骨干降成 `0.1.7+`；排期是排期，
   分类是分类。
2. **判定与野心无关。** 不许把可用可不用的东西写成 `必须`。判 `必须` 时能回答：
   "0.1.6 的哪一句对外说法会因为缺它变成假话？" 答不上来就不是 `必须`。

`有` 的行也标 `必须` 时，意思是 **已在，且不许回退**（棘轮）。

---

## 1. 表头：唯一形状

列序固定，不许换序、不许加列、不许删列：

| 能力 | 判定 | 0.1.6 定位 | Loment 今天 | Rust | C++ | Zig | Go | Swift | 证据 | 证伪判据 | 成本 |
|---|---|---|---|---|---|---|---|---|---|---|---|

（12 列。`判定` 与 `0.1.6 定位` 是本文加在 `docs/379` 口径上的两列。）

**每层一张表**，表头照抄 §1；层与层之间不共享行号。

---

## 2. 语言核心

| 能力 | 判定 | 0.1.6 定位 | Loment 今天 | Rust | C++ | Zig | Go | Swift | 证据 | 证伪判据 | 成本 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 模式匹配（穷尽性 + 载荷绑定） | `有` | `必须` | `match` 覆盖枚举变体、`_` 通配、载荷绑定；**不穷尽会报出缺哪个变体**。`Kind::Sized(w)` 这种带载荷的臂在原生档能发射（`switch` 默认目标分 `mend` / `mwild` 两种）。 | `match` + 穷尽性检查 | `switch` / `std::variant` + `visit` | `switch` / `inline else` | `switch`（无穷尽性要求） | `switch` + 穷尽性（5.9） | `tools/lomentc.py:10524` | `native_match_full.lomt` 编译绿；删掉 `Kind::Sized` 臂后必须报 `match 不穷尽，缺 Sized`。两条都跑过（§13.3） | — |
| 泛型与单态化 | `半` | `0.1.7+` | 泛型函数 / 结构体 / 枚举与单态化都在，实例名按嵌套深度分隔（`Outer<Inner<u32>>` → `Outer_Inner__u32`）。**原生后端拒"字段类型是单态化结构体"**：`字段类型 Inner_u32 目前只支持标量`；同一份源 `--emit-potato` 是绿的。 | generics + monomorphization（`dyn Trait` 另算） | templates | `comptime` 类型参数 | type params + GC-shape stenciling | generics + `-O` specialization | `tools/lomentc.py:6811` + `tools/lomentc.py:13597` | `python tools/lomentc.py loment/examples/nested_gen/main.lomt --emit-llvm X.ll --emit-potato X.json` 退出 0，且 IR 里 `Outer_Inner__u32` 有一份具体定义。今天红（§13.1） | M |
| 泛型约束 / trait bound | `缺` | `0.1.7+` | 类型参数表**只收标识符**：`<T, U>` 行，`<T: Eq2>` 不是语法。于是"这个 T 必须能比较 / 必须可哈希"写不出来，泛型只能在单态化后靠具体类型撞对错。 | `<T: Trait>` + where | concepts / `requires` | `comptime` 断言 | `<T Constraint>` | `<T: Protocol>` | `tools/lomentc.py:4653-4654` | `fn pick<T: Eq2>(a: T, b: T) -> T` 进 `--check`：今天报 `7:10: 期望 >，得到 ':'`（§13.4）。哪天退出 0，改判 `半` | L |
| trait 与分派 | `半` | `0.1.7+` | `trait` / `impl` 是顶层声明，方法按接收者类型**改名混淆**后进普通函数表 —— 也就是**只有静态派发**；没有 `dyn Trait` / 虚表 / 对象安全那一层。 | trait + `impl` + `dyn` | 虚函数 / concepts | 无（`comptime` 接口） | 接口（隐式满足） | protocol + witness table | `tools/lomentc.py:4766` + `tools/lomentc.py:4772` | 同一个 trait 两个 `impl`，通过同一函数签名各调一次：产物里必须出现两个按类型改名的符号，且没有间接调用边。 | M |
| 闭包 / 函数值 | `半` | `0.1.7+` | 函数可以当值（赋给局部、传参、装进闭包记录），但整条路包在 `choose fp` 后面，**默认 `no_fp` 一个字节不发** —— 因为默认档的静态调用图是若干分析（栈提升 / 逃逸 / 热更新槽表）的承重前提。 | 闭包（三种 `Fn`）+ 函数指针 | lambda / `std::function` | 无闭包值（comptime 展开） | 一等函数值 | 闭包 + `@escaping` | `docs/348-fn-pointers-and-closures.md:10-12` | 默认档：`let f = inc;` 必须拒；`choose fp` 档：能赋、能传、能间接调用，且两条产物只在那一段上有差。 | M |
| 原子操作面 | `半` | `必须` | 内建里原子只有 `atomic_add`（seq_cst）。没有 CAS / xchg / load-store / fence 内建；`cas(...)` 实测报 `调用未定义的函数 cas`。线程已在 0.1.6 的对外说法里，缺 CAS ⇒ 引用计数、一次性初始化、无锁队列这三类样板一条都写不出来。 | `core::sync::atomic` + `Ordering` | `<atomic>` | `@atomicRmw` / `@cmpxchg` | `sync/atomic` | `Synchronization.Atomic` | `tools/lomentc.py:60` + `docs/245-loment-threads.md:243` | 用 CAS 写的无锁栈 `--check` 退出 0，2 线程 × 100k 压测后计数 = 200000。今天第一步就红（§13.2） | S |
| 顶层宏 / 声明式宏 | `缺` | `0.1.7+` | 没有 `macro` 这一类声明：顶层关键字是**封闭集合**，集合外一律 `未知顶层关键字`。发 Rust 时的 `#[derive]` 是发射细节，不是语言机制。 | `macro_rules!` / proc-macro | 预处理器 + 模板元编程 | `comptime`（无独立宏层） | 无宏（`go:generate`） | 宏（5.9 `#macro`） | `tools/lomentc.py:4847-4848` | 一份 `macro m() { }` 进 `--check` 必须非 0 退出且诊断落在"未知顶层关键字"。哪天它退出 0，这一格从 `缺` 变 `半` 并重估成本。 | XL |

## 3. 类型系统

| 能力 | 判定 | 0.1.6 定位 | Loment 今天 | Rust | C++ | Zig | Go | Swift | 证据 | 证伪判据 | 成本 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 枚举载荷 | `半` | `0.1.7+` | 带载荷的变体是有的（`Kind::Sized(u32)`），但**载荷类型只支持标量**，数组 / 结构体 / 切片 / 借用都进不去；枚举字段与之同一条限制。 | 任意类型载荷 | `std::variant` / union | tagged union（任意类型） | 无（接口 + 类型断言） | associated value（任意类型） | `tools/lomentc.py:13608` | 一个 `enum E { Boxed(Foo) }`（`Foo` 是结构体）能编译并取载荷；今天必红。 | M |
| 类型推断 | `未核` | `观望` | **未核** —— 字面量、空容器、闭包参数、`match` 臂的推断边界都没核过；"推断到哪停"没有一条判据。 | 局部推断 + 函数签名必写 | 模板实参推导 + `auto` | 无推断（`comptime`） | 局部推断（不允许循环） | 局部推断 | `未核` | 先写三行探针：`let x = 1;` / `let v: [u32; 0] = [];` / 闭包参数省略。答案落定前不判。 | M |

## 4. 内存模型

| 能力 | 判定 | 0.1.6 定位 | Loment 今天 | Rust | C++ | Zig | Go | Swift | 证据 | 证伪判据 | 成本 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 借用与生命周期 | `半` | `必须` | 借用 `&T` / `&mut T`、别名冲突（E007）、悬垂返回（E012）、区域形状 `domain x : borrow(v)` 都在；**刻意不做 NLL**：存下来的借用活到函数末尾，保守判。 | 借用检查 + NLL | 无（UB 自担） | 无 | 无 | 无（ARC） | `tools/lomentc.py:8860` + `tools/lomentc.py:8869` | 一条"借用存下来、函数末尾才还"的程序必须红（E007）；显式重借 `&mut *r` 的必须绿 —— 两条都在同一份语料上跑。 | M |
| 堆与 GC 分档 | `半` | `0.1.7+` | 四档（`gc_manual` / `gc_auto` / `gc_auto_alpha` / `no_gc`）都在；但**静态档 arena 是 `[65536 x i8]`**，`gc_auto` 按 32 KiB 触发 ⇒ 活集 ≳ 32 KB 必耗尽；hosted 档把 arena 抬到 1 MiB，仍是封顶。 | 无 GC（`Box`/`Vec` + `alloc`） | `new/delete` + 可接 GC | 调用方给分配器，无 GC | 并发 GC | ARC | `tools/lomentc.py:1097` + `tools/lomentc.py:1188` | `choose gc_manual` 的程序在 1 GiB 活集上分配/释放不耗尽（`docs/379` §2.4.1）；今天静态档封顶，必红。 | L |

## 5. 并发

| 能力 | 判定 | 0.1.6 定位 | Loment 今天 | Rust | C++ | Zig | Go | Swift | 证据 | 证伪判据 | 成本 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 线程 | `半` | `必须` | `thread_spawn` 是真线程（`clone` + futex 完成通知），入口是**编译期函数名**所以静态调用图不动。**明写的边界**：起过线程之后，自动收集在本进程剩余生命里不再运行 —— `gc_auto` + 线程是"能跑，别指望回收"。 | `std::thread` | `std::thread` | `std.Thread` | `go` 语句 + GMP 调度 | `Thread` / `Task` | `tools/lomentc.py:93` + `docs/245-loment-threads.md:274` | 2 线程各 `atomic_add` 100k 次后计数 = 200000，且起过线程后 `gc_auto` 不再回收（边界本身就是判据，反着测才算过）。 | M |
| channel | `半` | `0.1.7+` | `std/channel` 是有界 MPMC **字节消息**环形缓冲（futex 等待/唤醒，锁用 `atomic_add` 票锁）；PE 目标没有 futex，退化成有界自旋、拿不到返回 `-11`。**不做**：无锁实现、优先级、广播、零拷贝、跨进程。 | `std::sync::mpsc` / crossbeam | 无（自己搭） | 无 | `chan T`（带 select） | `AsyncStream` / actor | `lompi/store/std/0.1.0/channel.lomt:1` + `lompi/store/std/0.1.0/channel.lomt:37` | 2 线程经 `ch_send`/`ch_recv` 传 10k 条消息，顺序与长度逐条可核；PE 目标必须在无 futex 时返回 `-11` 而不是挂死。 | M |
| 内存序 | `半` | `0.1.7+` | 只有 seq_cst 一档（`atomic_add` 就是 `atomicrmw add … seq_cst`），没有 acquire / release / fence；线程间 happens-before 只有 `clone` 继承与 joiner 那一对。 | `Ordering::{Relaxed,Acquire,Release,SeqCst}` | `memory_order_*` | `@atomicLoad(.Acquire)` | `sync/atomic`（seq_cst 语义） | `Atomic`（文档化的顺序） | `docs/245-loment-threads.md:243-244` | 有没有 acquire/release 形参；今天没有，所以"relaxed 计数 + release 发布"这种写法只能在 seq_cst 下硬跑。 | M |
| async 运行时 | `未核` | `观望` | **未核** —— `system/epoll` 与 `os/eventloop` 是**事件循环**，不是 async 运行时；语言层有没有 `async`/`await`、有没有调度器与唤醒，没人核过。 | `async`/`await` + tokio | 协程 TS / `std::execution` | 无内置（自己写状态机） | goroutine（隐式） | `async`/`await` + actors | `未核` | 先核两件事：语法面有没有 `async` 关键字；`os/eventloop` 能不能驱动一个"挂起再唤醒"的 future。答不上就留 `未核`。 | L |

## 6. 元编程

| 能力 | 判定 | 0.1.6 定位 | Loment 今天 | Rust | C++ | Zig | Go | Swift | 证据 | 证伪判据 | 成本 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 编译期求值（const eval） | `未核` | `观望` | **未核** —— 顶层有 `const` 声明（`:4749`），但"能算到什么程度"没人核过：常量表达式求值 / 泛型实参算值 / 编译期分支，三件事都没有判定依据。 | `const fn` + const generics | `constexpr` / `consteval` | `comptime` | 无（`const` 只是常量） | `const let`（有限） | `未核` | 探针：`const N: u32 = 1 + 2 * 3;` 能否当数组长度与循环上界；答案落定前不下判定。 | M |
| 反射 / 类型内省 | `未核` | `观望` | **未核** —— 有没有 `type_name` / 字段遍历 / 按名字取字段，没人核过。 | 无（`Any` 有限） | RTTI / 反射 TS | `@typeInfo`（编译期） | `reflect` | `Mirror` | `未核` | 探针：能不能在运行期从一个值拿到它的字段名；能不能在编译期遍历结构体字段。 | L |
| 宏 / 派生 | `缺` | `0.1.7+` | 见 §2「顶层宏」；`#[derive]` 只在**发 Rust 时**出现，是发射细节，不是语言机制。 | `macro_rules!` / proc-macro / `derive` | 预处理器 + 模板 | `comptime` | `go:generate` | 宏 5.9 | `tools/lomentc.py:4847-4848` | 同 §2 那一行，不重复记账。 | XL |

## 7. FFI 与链接

| 能力 | 判定 | 0.1.6 定位 | Loment 今天 | Rust | C++ | Zig | Go | Swift | 证据 | 证伪判据 | 成本 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `extern fn` 与 `--link` | `半` | `必须` | Linux 侧是**完整**的：`extern fn` 声明、`.o` 与 `.a` 链接、**动态库/libc**（`ET_DYN` 导出表、`PT_INTERP`/`PT_DYNAMIC`/PLT-GOT，链的是系统 `libz.so`，参考与自举逐字节相同）；**PE 侧未开始**：`--link` 配 `--target pe` 明确拒绝。 | `extern "C"` + `#[link]` | 头文件 + 链接器 | `@cImport` | cgo | `@_silgen_name` / modulemap | `docs/173-loment-ffi.md:120-121` + `tools/lomentc.py:4827` | Linux：`extern fn` 调 libc `write(2)` 跑出预期字节（`loment_ffi_test` 那一路）；PE：同一份源必须**明确报错**，不许静默错编。 | M |
| C ABI 细节（结构体按值 / 回调） | `未核` | `观望` | **未核** —— 结构体按值传参、变参、`char*` 所有权、C 回调进 Loment（`no_fp` 档下）都没核过。 | `#[repr(C)]` | 原生 | `extern struct` | cgo | `@convention(c)` | `未核` | 探针：一个两字段 C 结构体按值传入并按值返回；一个 C 回调进 Loment（默认档必须拒，`choose fp` 档必须能过）。 | M |

## 8. 平台

`lomelf --target` 是**封闭二选一**（`elf|pe`，`:11248`），所以下面每个"缺"都能指到同一行；
"有"的格子另有实测。

| 能力 | 判定 | 0.1.6 定位 | Loment 今天 | Rust | C++ | Zig | Go | Swift | 证据 | 证伪判据 | 成本 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| x86-64（Linux ELF / Windows PE） | `有` | `必须` | 两个容器都出。本机实测：`user_hello` → `.ll` → `lomelf --target pe` → 35840 B PE，直接运行输出 `M67 RESULT: PASS loment-user`，退出码 0。 | 两目标一等公民 | 原生 | 原生 | 原生 | 原生 | `tools/lomelf.py:11248` | `lomentc --emit-llvm` → `lomelf --target pe` → 直接运行，期望 `M67 RESULT: PASS`（§13.6 跑过） | — |
| 裸机（x86_64-unknown-none） | `半` | `0.1.7+` | freestanding **只有 `loment dbg` 这条路径**用（`--target=x86_64-unknown-none -ffreestanding -g -c`）；`loment build` 没有裸机目标，`--target` 只在 `lomelf` 的 `elf\|pe` 里。`loment/build/loment.ld` 在，但没有任何"无 OS 启动"的判据 —— `tools/loment_boot.py` 头注写明它是**FujoOS 用户态**运行，`bootprobe` 的实测也是 Linux 上的 `uname` 探针（`docs/167:69`）。 | `#![no_std]` + `x86_64-unknown-none` + `bootimage` | `-ffreestanding -nostdlib` + 链接脚本 | `-target x86_64-freestanding` | 需 TinyGo | 无 | `tools/loment.py:388` + `tools/loment_boot.py:2` | qemu-system-x86_64 加载 bootprobe 的 ELF、串口出第一行；今天**没有这条判据**（执行面 `未核`） | M |
| aarch64 | `半` | `0.1.7+` | 发射通：同一份 IR 经 LLVM 出 `elf64-littleaarch64`（本机反汇编 `d65f03c0 ret`），判据 `tools/loment_p9_test.py:66`；但**自家链接器没有架构开关**，aarch64 只能走 clang 链，执行还要 qemu-aarch64（本机无）。 | 一等公民 | 交叉工具链 | 原生交叉 | `GOARCH=arm64` | 交叉工具链 | `tools/lomelf.py:11248` + `tools/loment_p9_test.py:66` | 判据改名：`loment build` 直接出 aarch64 ELF 并在 qemu 上跑出同一行 `M67 RESULT: PASS`；今天只能靠 clang 那一路 | M |
| riscv | `缺` | `0.1.7+` | 全仓无 riscv 后端（`lomelf.py` 里 0 处匹配），目标表里也没有。 | tier2 目标 | 交叉工具链 | `riscv64-freestanding` | `GOARCH=riscv64` | 无官方 | `tools/lomelf.py:11250` | 出 riscv64 产物并在 qemu-riscv64 跑出同一行；今天必红 | L |
| WASM | `缺` | `0.1.7+` | 全仓无 wasm 目标、无 wasm ABI/运行时。 | `wasm32-unknown-unknown` | emscripten | `wasm32-freestanding` | `GOOS=js GOARCH=wasm` | 实验性 | `tools/lomelf.py:11250` | 出 `.wasm` 并在 node 里跑出同一行；今天必红 | L |
| macOS | `缺` | `0.1.7+` | 没有目标三元组、没有 Mach-O 发射器（`lomelf` 只写 ELF / PE 两种容器）。 | 一等公民 | clang 原生 | 原生 | 原生 | 原生 | `tools/lomelf.py:11248` | 出 Mach-O 并在 macOS 上跑出同一行；今天必红 | L |

**与 384 的一条冲突（我判 `半`，384 判 `有`）**：384 的裸机行依据是
`tools/ci.py:1144` 的 qemu 通道；读那条通道可知它起的是 **FujoOS 内核**（`-kernel` + `-initrd`），
`tools/loment_boot.py` 也是把 Loment 程序放进 FujoOS 用户态跑，两者都不是"无 OS 启动"。
所以裸机的**产物面**（freestanding 编译 + 链接脚本）算有，**启动面**没有任何判据 ⇒ `半`，
执行面写 `未核`。这条冲突不改 384，等工具链主管复核。

## 9. 工具链

> 合并自 `docs/384-toolchain-alignment.md`（源表在 `dept/toolchain`，只作源表，不再另起矩阵）。
> 多目标那五行已拆进 §8。发货面按本机 `0.1.5.1`（`~/.local/Loment/bin`，`loment commands` 39 条）核过；
> 开发树 `tools/loment.py` 是另一套入口，两者不是一回事。

| 能力 | 判定 | 0.1.6 定位 | Loment 今天 | Rust | C++ | Zig | Go | Swift | 证据 | 证伪判据 | 成本 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 包管理 | `半` | `0.1.7+` | `lompi 0.2.0` 随包发货：install/fetch/check/list/show/tree/resolve/verify/plan/obj，sha256 锁；registry 只走明文 http，无 TLS、无 publish、版本精确匹配 | cargo | vcpkg/Conan | `zig fetch` + 哈希 | go mod（proxy+sumdb） | SwiftPM | `lompi/lpi_cli.lomt:998-1023` + `docs/236:5` | 假 registry 走 http 拉包（`test_fetch_pulls_the_registry_over_http_itself`）；TLS 与 publish 无判据 = `未核` | M |
| 构建系统 | `有` | `必须` | `loment build` 增量 + 内容哈希缓存；自带链接器 `loment-lomelf`，包内不需要 clang；Linux tar.gz / Windows zip / setup.exe | cargo | cmake/ninja | `zig build` | `go build` | SwiftPM | `tools/loment_build.py:1-20` + `tools/loment_dist.py:5-7` | `loment_build_test`；`loment_dist_test`（装出来的编译器产物与参考逐字节相同） | — |
| 增量编译 | `有` | `必须` | 内容哈希寻址的 IR 缓存（编译器身份 + 源 + 依赖进键），单元级跳过；冷 0/2 命中 72.2ms → 热 2/2 命中 4.6ms | rustc 查询级增量 | ninja/ccache 文件级 | 无（每次全编） | 包级缓存 | 模块级 | `tools/loment_cache.py:1-30` + `tools/loment_build.py:1-12` | `python tools/loment_build.py <dir> --report` 两次，看 `[COLD]/[HOT]` 命中数 | — |
| 交叉编译 | `半` | `0.1.7+` | 后端交 clang/LLVM：同一份 IR 可发 aarch64（`elf64-littleaarch64` + `d65f03c0 ret`）；自家链接器只认 `EM_X86_64`，交叉产物只能走 clang 链，无 qemu 执行通路 | `--target` + rust-lld | 工具链文件 | `-target` + 自带链接器 | `GOOS/GOARCH` | `--triple` | `tools/lomelf.py:9376` + `tools/loment_p9_test.py:66` | clang 交叉命令 + `llvm-objdump -f`；自家链接器对 aarch64 目标报错 | L |
| 调试信息（DWARF） | `半` | **`0.1.6 必须`** | IR 层齐全（M59：`!DICompileUnit`/`!DIFile`/`!DISubprogram`/`!DILocalVariable` + `#dbg_declare` + 逐指令 `!dbg`），clang `-g` 能落 6 个 `.debug_*`；**发货链路一个调试节都不带**：ELF 过 `loment-lomelf` 只剩 `.text/.data/.bss`，PE 只剩 `.text/.idata/.data` | DWARF5 | DWARF/CodeView | DWARF4 | DWARF | DWARF | `tools/lomentc.py:17830` + `tools/lomelf.py:8948` | 同一份 `--debug` IR：clang `-g` 出 6 个 `.debug_*`，`lomelf` 出 0 个（本机实测） | M |
| 调试器接入 | `半` | `0.1.7+` | DAP：按行断点 / continue / next / stepIn / stepOut / stackTrace / scopes / registers；只跑 WSL ptrace，无局部变量、无多帧、**不在安装包** | rust-gdb/lldb | gdb/lldb | gdb/lldb | delve | lldb | `tools/loment_dap.py:13` + `tools/loment_dap.py:40-46` | `loment_dap_test`；Windows 原生调试无判据 = `未核` | L |
| 性能剖析 | `缺` | `0.1.7+` | 只有 `loment bench`（函数级计时）与 `loment cov`（IR 块覆盖）；lvm 边剖面是 JIT 反馈输入，不是用户剖析器；无采样、无火焰图 | perf/flamegraph | perf/VTune | 无自带（用 perf） | pprof 内建 | Instruments | `tools/loment.py:247` + `tools/loment.py:326` | `grep -rn "flamegraph\|sampler" tools/` → 空；无采样入口 | M |
| 模糊测试 | `缺` | `0.1.7+` | 无 fuzz 目标、无插桩；只有固定种子 120 例的性质测试 | cargo-fuzz | libFuzzer/AFL | 无自带 | `go test -fuzz` | 走 libFuzzer | `tools/lomentc_test.py:2022` | `grep -rn "libFuzzer\|afl" tools/` → 空；唯一 hit 是性质测试 | M |
| 文档生成 | `有` | `必须` | `loment doc`：枚举/结构/函数签名出 Markdown；另有 book 站点生成器 | rustdoc | doxygen | `zig doc` | `go doc` | DocC | `tools/lomdoc.py` | `loment doc <file> --out x.md` → `[OK]`，产物含 `# API:`（`loment_doc_test`） | — |
| 格式化 | `有` | `必须` | `loment fmt`，Python 与 Loment 两个实现**逐字节相同**（42 语料 + 幂等） | rustfmt | clang-format | `zig fmt` | gofmt | swift-format | `tools/lomfmt.py` | `loment_fmt_test` 比两实现逐字节 | — |
| lint | `半` | `0.1.7+` | 错误级 E001–E038 + `loment diag` 修复建议 + 仓库级 `loment slop`；**没有编译通过后的告警级规则** | clippy | clang-tidy | 无自带 | `go vet` | SwiftLint（第三方） | `tools/loment_diag.py:1-8` + `tools/loment_slop.py:1` | `grep -n "W0[0-9][0-9]" tools/lomentc.py` → 空（无告警码） | M |
| LSP | `有` | `必须` | completion / definition / formatting / publishDiagnostics；VS Code 宿主 + 6 条命令 + debugger 贡献点；无 hover/rename/引用 | rust-analyzer | clangd | zls | gopls | SourceKit-LSP | `tools/loment_lsp.py:360-376` + `editors/vscode/package.json` | C8/C11（`tools/loment_audit.py:51,63`）**本轮未复跑**，这一格是 code-level 不是测过的 | — |
| 单测与基准 | `半` | `0.1.7+` | 开发树有 `loment test`（`test_*() -> bool`）与 `loment bench`；**发货 39 条命令里没有**；harness 走 `emit_rust` + rustc，不是自带后端 | cargo test/bench | ctest/google-bench | `zig test` | `go test -bench` | XCTest | `tools/loment.py:214` + `tools/loment.py:247` | `loment test loment/examples/native_concat.lomt` → 5/5 PASS；`loment bench … --n 1000` 出两条路径 ns 表 | S（装包）/ L（去 rustc） |

## 10. 标准库

> 合并自 `docs/383-stdlib-alignment.md`（源表在 `dept/stdlib`，只作源表）。383 判 `有 6 / 半 6 / 缺 0`；
> 合并时把它的"判据名"证据挪进**证伪判据**列，**证据**列只留 `路径:行` —— 3 条只剩判据名的格子因此降 `未核`
> （见每行末）。

| 能力 | 判定 | 0.1.6 定位 | Loment 今天 | Rust | C++ | Zig | Go | Swift | 证据 | 证伪判据 | 成本 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 容器 | `半` | `0.1.7+` | `vec` 是 u32 动态数组、`map` 是 u64→u64 开放寻址，**都靠调用方持有缓冲**；无泛型容器、无自动扩容（满时原样返回） | `Vec<T>`/`HashMap` | `std::vector`/`unordered_map` | `ArrayList`/`AutoHashMap` | slice/map | `Array`/`Dictionary` | `lompi/store/std/0.1.0/vec.lomt:1` + `lompi/store/std/0.1.0/map.lomt:6-7` | `loment test …/vec.lomt` → 12/12；`map.lomt` → 14/14。红法：写 `Vec<u8>` 必须被语言面拒（无泛型约束时只能靠具体类型） | M |
| 字符串 | `半` | `0.1.7+` | `str` 只承载编译期字面量；运行期文本是 `(ptr, off, len)`（`text.lomt`）；**无 owned string** | `String`/`&str` | `std::string`/`string_view` | `[]u8`/`[]const u8` | `string` | `String`/`Substring` | `lompi/store/std/0.1.0/string.lomt:1-8` + `lompi/store/std/0.1.0/text.lomt:4` | `loment test …/trim.lomt` → 7/7；`utf8` → 12/12；`string.lomt` 走 Rust emit 报 16×E0133（测试通路缺口，不是库算错） | M |
| IO | `有` | `必须` | `fdio`：EINTR 重试、短写补完、pread/pwrite、readv/writev；`stdio` 只做格式化那半（`FILE*` 刻意划到 world 面） | `std::io` | `<cstdio>`/iostream | `std.fs.File` | `os`/`bufio` | `FileHandle` | `lompi/store/os/0.1.0/fdio.lomt:1-10` + `lompi/store/std/0.1.0/stdio.lomt:6-8` | 核心 fd 路径的独立判据 `未核`（模块自检只覆盖 `io_iov_*` / `io_short_write` 辅助函数） | — |
| 文件系统 | `有` | `必须` | tmp+fsync+rename 原子写、复制/删树、遍历、mmap、lockfile、watcher | `std::fs` | `<filesystem>` | `std.fs` | `os`/`io/fs` | `FileManager` | `lompi/store/os/0.1.0/fsops.lomt:1-12` | 原子写的崩溃一致性没有独立判据（`fsops.lomt` 自检只覆盖纯辅助函数）⇒ 一致性面 `未核` | — |
| 网络 | `半` | **`0.1.6 必须`** | tcp/udp/sock/ip/uri 在；**无 resolver**（主机名→IP），因此只能对 IPv4 字面量；无退避重试；HTTP/2、重定向、gzip 未做 | `std::net` + 第三方 resolver | asio/Beast | `std.net` | `net` | `Network` | `lompi/store/internet/0.1.0/dns.lomt:9-10` + `lompi/store/internet/0.1.0/httpsrv.lomt:16-18` | `loment_internet_test::test_http_client_against_real_server`（真起 Python `http.server`，明文）；resolver 今天无判据 = 红（P0-1 在建） | M |
| TLS | `半` | **`0.1.6 必须`** | 套件只有 `TLS_CHACHA20_POLY1305_SHA256`、密钥交换只有 x25519、证书只有 Ed25519 叶证书，文件头明写"不声称与真实服务器互通" | rustls/openssl | OpenSSL | `std.crypto.tls` | crypto/tls | Network.framework | `lompi/store/internet/0.1.0/tls.lomt:9-13` | `loment test …/tls.lomt` → 7/7；对一个 RSA/ECDSA 证书的真 HTTPS 站握手必红（`loment_internet_test` 的 `MODULES` 不含 tls） | L |
| JSON | `有` | `必须` | 游标读取、零分配、不建 DOM；`jsonw` 写出；刻意不解析 double（用 `jsn_num_parts` 精确拆） | serde_json | nlohmann | `std.json` | encoding/json | Codable | `lompi/store/std/0.1.0/jsn.lomt:1-10` | `loment_json_test::test_json_library_matches_python`；`jsn.lomt` → 34/34 | — |
| 正则 | `有` | `必须` | 编译成字节码 + 显式回溯栈 + UTF-8；语句边界以文件头为准 | regex | `<regex>` | 无自带 | regexp | NSRegularExpression | `lompi/store/std/0.1.0/regex.lomt:1-20` | `loment_regex_test::test_the_loment_engine_agrees_with_cpython_re`（对 CPython `re`）；`regex.lomt` → 1/1 | — |
| 时间 | `半` | `0.1.7+` | `clock_gettime`/`nanosleep` + 排版/时长 + 固定偏移；**无 IANA tzdata**：`Asia/Shanghai` 不能解析、不能换算 DST | chrono/time | `<chrono>` + tzdb | `std.time` | time | Foundation | `lompi/store/os/0.1.0/time.lomt:1-8` + `lompi/store/world/0.1.0/tzoff.lomt:3-6` | `loment test …/clock.lomt` → 21/21；tzdata 判据无 ⇒ 时区名解析面 `未核` | L |
| 测试 | `有` | `必须` | `loment test FILE` 发现 `test_*() -> bool`；store 里 316 文件、2601 条 `fn test_`；无"一条命令跑全 store"的聚合门禁 | cargo test | ctest | `zig test` | `go test` | XCTest | `tools/loment.py:9` + `tools/loment.py:214` | `loment_tools_test::test_m61_test_framework` | — |
| 并发原语 | `半` | **`0.1.6 必须`** | 全部原子原语只有 `atomic_add`；没有 CAS/xchg/fence，无锁栈与引用计数写不出来；`os/thread` 有 futex/mutex/cond/join；`thread_spawn` 之后自动 GC 不再运行、堆只增不减 | `std::sync`/`Atomic*` | `<atomic>`/`<thread>` | `std.Thread`/`std.atomic` | `sync`/`sync/atomic` | `Synchronization` | `lompi/store/std/0.1.0/atomics.lomt:8-11` + `lompi/store/std/0.1.0/atomics.lomt:21-26` | 无锁栈 2 线程 × 100k 后计数 = 200000；今天编译就红（无 `cas`） | S |
| 数学 | `有` | `必须` | `mathf` 归约+级数，~1 ULP，**不承诺正确舍入**；`bigint`/`linalg`/`complex` 在 | `std::f64`/num | `<cmath>` | `std.math` | `math`/`math/big` | Foundation | `lompi/store/std/0.1.0/mathf.lomt:1-24` | `loment test …/mathf.lomt` → 25/25；`bigint.lomt` → 27/27 | — |

**降 `未核` 的三条**（383 只给了判据名/模块自检，指不到 `路径:行`）：IO 的 fd 主路径判据、
文件系统的崩溃一致性判据、时间的时间名解析判据。它们的**模块存在性**有行可指，所以判定不是 `缺`；
但"这条判据真的跑过"没有行可指 ⇒ 该面写 `未核`。

## 11. 生态与治理

（待填）RFC 流程 · 语义版本承诺 · LTS 窗口 · registry 的传输与认证（今天明文 HTTP +
IPv4 字面量，`docs/236:8`）· 第三方生态规模（13 个随包包、332+ 模块全为自产，`docs/329:103`）。

## 12. 批次闸门：从矩阵筛 `必须`

### 12.1 P0 认领单（阶段 2 起点）

每一行都要能回答 §0.6 的反问："缺它，0.1.6 的哪句对外说法变假？"答不上来的已剔除。

| 编号 | P0 行 | 归属 | PR | 判据 | 依赖 | 状态 |
|---|---|---|---|---|---|---|
| P0-1 | DNS resolver + 退避重试（`dns_resolve_at` + `std/netretry` 纯函数退避表） | 标准库主管 | **#2158**（`feat/p0-dns-resolver`） | `loment_internet_test::test_dns_resolver_and_retry`：本机假 resolver 返回 A/NXDOMAIN；首包丢弃 → 重试 2 次成功；退避表逐项相等；不依赖外网 | 无 | **判据绿**（`#2158` 14 pass / 0 fail，`mergeState=CLEAN`）；已 rebase 到 `a4600046`，待合并 |
| P0-2 | TLS 真实服务器互通（RSA/ECDSA 证书链 + SNI + ALPN + 主机名校验） | 标准库主管 | 无 | 对 RSA/ECDSA 证书的真 HTTPS 站握手并取回 200；主机名不匹配必须拒 | P0-1 | 只登记 |
| P0-3 | DWARF 进 `loment-lomelf`（ELF 侧先通） | 工具链主管 | **#2157**（`feat/p0-dwarf-lomelf`） | 同一份 `--debug` IR 经 lomelf 出 ELF：`llvm-objdump -h` 有 `.debug_line`/`.debug_info`，`-d -l` 把地址映回 `.lomt:行`；双实现逐字节相同 | 无 | **实现与镜像判据绿**（`loment_elf_test` 95/95；双实现 `21624B` 逐字节相同）；**CI 全绿**（run `46520979062`，10/10 `success`）；PR #2157 `CLEAN`，待合并 |
| P0-4 | 原子操作面：CAS / xchg / fence 内建 | 语言线（LMS·LVM·LNotary 群） | — | 用 CAS 写的无锁栈编译通过，2 线程 × 100k 后计数 = 200000 | 内建表（`:60`）+ lowering + 自举侧同步 | 只登记，不派工 |
| P0-5 | 并发原语：线程 + 自动回收 | 运行时线（LMS·LVM·LNotary 群） | — | 同一份 `gc_auto` 程序，单线程版与 `thread_spawn` 版固定轮数后堆占用相同，且 join 点后回收真的发生 | safepoint 协议（`docs/245:287`） | 只登记，不派工 |

**为什么这五条是骨干（一句一句可反驳）**

- P0-1：不发它，"能联网"只等于"能连 IPv4 字面量"——0.1.6 的"网络可用"就是假话。
- P0-2：模块对外叫 TLS，文件头自己写"不与真实服务器互通"；不发它，"能接真实世界"是假话。
- P0-3：P0-3 之前，安装包编出来的程序零调试节；不发它，VS Code F5 调 `.lomt` 这个卖点没有事实基础。
- P0-4：0.1.6 把线程当卖点；缺 CAS，引用计数 / once / 无锁队列一条都写不出来。
- P0-5：`gc_auto` + 线程只增不减；不发它，"多线程可长跑"是假话。

### 12.2 棘轮：`必须` 但**不需要新动工**

这些格子今天已成立，`必须` 的意思是**不许回退**；判据见各行"证伪判据"。共 **16 行**
（语言 4 · 平台 1 · 标准库 6 · 工具链 5）。

- 语言侧：借用与生命周期（§4）· 线程（§5）· `extern fn`/`--link` Linux 侧（§7）· 模式匹配（§2）。
- 平台：x86-64 ELF/PE（§8）—— 0.1.6 只能靠它交付。
- 标准库：IO（§10）· 文件系统 · JSON · 正则 · 测试 · 数学。
- 工具链：构建系统（§9）· 增量编译 · 文档生成 · 格式化 · LSP。

### 12.3 判定理由：`必须` 哪句变假 / `0.1.7+` 为什么不是骨干

规则：**只有 `0.1.6 定位 = 必须` 的行进 0.1.6 批次**；`0.1.7+` 每行必须跟一句
"为什么不进 0.1.6"，否则视为没写完；`观望` 必须先补证据再判。

| 定位 | 行 | 为什么（`必须`：哪句对外说法会变假 · `0.1.7+`：为什么不是骨干） |
|---|---|---|
| `必须` | 原子操作面（CAS / xchg / fence） | 0.1.6 把线程当卖点，缺 CAS 就写不出引用计数 / once / 无锁队列 —— "能写并发"这句话变假 |
| `必须` | 借用与生命周期 | 整个语言的可判定叙事挂在借用证明上；没有它，`docs/370`/`docs/358` 那条线没有落地对象 |
| `必须` | 线程 | 已在；`gc_auto` + 线程的边界必须**明写进发布说明**，不许让用户自己撞 |
| `必须` | `extern fn` / `--link`（Linux） | 一行 libc 都调不了就不是系统语言；已在，棘轮不许回退 |
| `必须` | 模式匹配 | 已在，棘轮不许回退 |
| `0.1.7+` | 泛型与单态化（原生吃嵌套泛型结构体） | 不是骨干：0.1.6 的对外说法靠能力域与可判定；默认档泛型函数、标量字段结构体都可用，洞在原生发射的窄格 |
| `0.1.7+` | 泛型约束 / trait bound | 不是骨干：约束层没有独立价值，它服务的是"写库的人"；0.1.6 的语料里没有一个库靠它成立 |
| `0.1.7+` | trait 与分派（静态） | 不是骨干：静态派发今天够用；`dyn` 那一层是库作者的事 |
| `0.1.7+` | 闭包 / 函数值 | 不是骨干，且**不能为它动骨干**：默认档静态调用图是栈提升/逃逸/热更新槽表的承重墙（反想法 #1：通用语言功能不塞进编译器线当投注） |
| `0.1.7+` | 枚举载荷（非标量） | 不是骨干：0.1.6 没有 `Result` 型错误处理的对外承诺，ADT 深度不在这条线上 |
| `0.1.7+` | 堆与 GC 分档 | 不是骨干：大堆是 `docs/379` 的收银系统 P0，已按反想法 #1 判为"绑定与运行时工程，不占语言线投注位" |
| `0.1.7+` | channel | 不是骨干：有界 MPMC 够写工作队列；阻塞/无界/广播是自己能补的层 |
| `0.1.7+` | 内存序（acquire/release） | 不是骨干：seq_cst 已经**正确**，缺的是性能序 |
| `0.1.7+` | 顶层宏 | 不是骨干：Go 无宏也是第一梯队语言；XL 的机制不该在发布前动语言面 |
| `观望` | 编译期求值 · 类型推断 · async 运行时 · 反射 · C ABI 细节 | 证据不足，先出探针再判 |

### 12.4 P1 / P2 批次：剩下的 25 行落哪边

`P1` = 高杠杆且近端可做；`P2` = 杠杆低 / 成本高 / 依赖 P1。**批次是杠杆顺序，不是版本号**——
标了 `0.1.7+` 的行照样落 P1 或 P2。账目：P0 5 + 棘轮 16 + `未核` 5 + 本表 25 = **51 行**。

| 行（节） | 成本 | 杠杆（一句，能反驳） | 批次 | 依赖 / 为什么不更早 |
|---|---|---|---|---|
| 枚举载荷（§3） | M | 载荷只吃标量 ⇒ `Result` 型错误处理与"带值的 ADT"都写不出来；这是错误处理那一层的唯一入口 | P1 | 无；纯发射面，改 `:13608` 一处 |
| 泛型单态化：原生吃嵌套泛型结构体字段（§2） | M | 它挡着容器与字符串两行——库形状（`Vec<Box<T>>` 一类）今天编译不过 | P1 | 无；前端与 Potato 已绿，只差原生发射 |
| 堆与 GC 分档（§4） | L | 决定"任何大程序能不能在默认运行时上跑"（`docs/379` 的 P0） | P1 | 依赖运行时线（P0-5 safepoint）；排在 P0 之后、其余之前 |
| 交叉编译 / 自家链接器吃 aarch64（§9） | L | 第二个架构是"系统语言"的门槛；发射已经通，断点只在链接器的架构开关 | P1 | 与 aarch64 平台行同一刀 |
| aarch64 平台（§8） | M | 同上；没有第二个架构，"跨平台"只是文案 | P1 | 与上一行同批，一个 PR 两行 |
| 单测与基准进发货 CLI（§9） | S（装包）/ L（去 rustc） | 发货 39 条命令里没有 `test`/`bench` —— 用户装了包却跑不了自己的测试 | P1 | 装包那半无依赖；去 rustc 那半依赖自带后端 |
| 泛型约束 / trait bound（§2） | L | 它服务"写库的人"：没有它，泛型只能靠单态化后撞具体类型 | P2 | 依赖泛型单态化（P1）先吃掉后端限制；约束是它的下一个台阶 |
| trait 与分派（`dyn` 那一层）（§2） | M | 静态派发今天够用；`dyn` 是库作者的事 | P2 | 依赖泛型约束（P2） |
| 闭包 / 函数值（`choose fp`）（§2） | M | 高杠杆但**风险最高**：动默认档静态调用图（栈提升 / 逃逸 / 热更新槽表） | P2 | 按反想法 #1，通用语言功能不当编译器线投注；必须排在 P1 之后 |
| 顶层宏 / 声明式宏（§2） | XL | Go 无宏也是第一梯队；机制成本最高、杠杆最低 | P2 | 无依赖，纯粹不值得早做 |
| 宏 / 派生（§6） | XL | 与上一行同一件事，不重复排期 | P2 | 同上（引用行） |
| channel（§5） | M | 有界 MPMC 已够写工作队列；缺的是阻塞 / 无界 / 广播 | P2 | 依赖 P0-4（CAS）才有无锁版本，否则只能锁版 |
| 内存序（§5） | M | seq_cst 已经**正确**，缺的是性能序 | P2 | 依赖 P0-4 的 CAS / fence 内建 |
| 裸机（§8） | M | 0.1.6 不承诺裸机；缺的是启动判据，不是编译器 | P2 | 依赖一条 qemu 启动通道（今天没有） |
| riscv（§8） | L | 无后端、无 qemu，投入产出比最低的一档 | P2 | 无依赖 |
| WASM（§8） | L | 有浏览器入口，但 ABI 与运行时都要新造 | P2 | 无依赖；排 macOS 之后 |
| macOS（§8） | L | 每加一个平台 = 一个垫片，0.1.6 不承诺 | P2 | 无依赖；优先于 WASM 只因 Mach-O 比 wasm ABI 近 |
| 包管理（§9） | M | registry 明文 http 是供应链硬伤，且无 publish | P2 | 依赖 P0-2（TLS）；publish 那半可独立早做 |
| 调试器接入（§9） | L | DAP 骨架已有，但数据先要进产物 | P2 | 依赖 P0-3；调 P0-3 之前做等于空转 |
| 性能剖析（§9） | M | `bench` + `cov` 能顶一阵，采样/火焰图是体验层 | P2 | 无依赖 |
| 模糊测试（§9） | M | 性质测试已有 120 例，fuzz 是加固层 | P2 | 无依赖 |
| lint 告警级（§9） | M | 错误级诊断已齐，告警是体验层 | P2 | 无依赖 |
| 容器（§10） | M | 杠杆最高的一格，但**被语言泛型卡住** | P2 | 依赖泛型约束（P2）；落 P2 是依赖，不是杠杆 |
| 字符串（§10） | M | owned string 与容器同源，卡在同一处 | P2 | 依赖聚合体 / alloc 语言面 |
| 时间（§10） | L | tzdata 是数据管道，不是这条线的骨干 | P2 | 无依赖 |

## 13. 已跑判据（命令与输出）

### 13.1 嵌套泛型：前端绿、原生红

```
$ python tools/lomentc.py loment/examples/nested_gen/main.lomt --emit-llvm <TEMP>\nested_gen.ll --emit-potato <TEMP>\nested_gen.potato.json
[ERR] loment\examples\nested_gen\main.lomt: 23:1: 结构体 Outer_Inner__u32 的字段类型 Inner_u32 目前只支持标量

$ python tools/lomentc.py loment/examples/nested_gen/main.lomt --emit-potato <TEMP>\nested_gen.potato.json
[OK] loment\examples\nested_gen\main.lomt -> ...\nested_gen.potato.json (3931B)
   "name": "Inner_u32"
   "name": "Outer_Inner__u32"
```

结论：单态化本身成立（实例名按嵌套深度分隔），**挡的是原生后端**（`:13597`）。

### 13.2 `cas` 不是内建

探针源（`cas_probe.lomt`，不进仓）：

```rust
module cas_probe

fn bump(p: ptr) -> u32 {
    let old: u32 = cas(p, 0, 1);
    return old;
}
```

```
$ python tools/lomentc.py cas_probe.lomt --check
[ERR] ...cas_probe.lomt: 1 项语义错误:
  4: 调用未定义的函数 cas（跨模块调用需要 pub）
```

结论：`atomic_add` 之外没有原子面（`:60` 的内建表是全集）。

### 13.3 模式匹配：穷尽性一红一绿

```
$ python tools/lomentc.py loment/examples/native_match_full.lomt --emit-llvm <TEMP>\m.ll --emit-potato <TEMP>\m.json
[OK] ... -> <TEMP>\m.json (4121B)
[OK] ... -> <TEMP>\m.ll (18525B)

$ （把 `Kind::Sized(w) => { return w; }` 那一臂删掉，落 <TEMP>\match_inexh.lomt）
$ python tools/lomentc.py <TEMP>\match_inexh.lomt --check
[ERR] ...match_inexh.lomt: 1 项语义错误:
  48: match 不穷尽，缺 Sized（或加 _ 通配）
```

结论：`有` —— 穷尽性诊断报出**具体缺哪个变体**，不是笼统的"不穷尽"。

### 13.4 泛型约束不是语法

```
$ python tools/lomentc.py bound_probe.lomt --check   # fn pick<T: Eq2>(a: T, b: T) -> T
[ERR] ...bound_probe.lomt: 7:10: 期望 >，得到 ':'
```

结论：类型参数表在 `:4653-4654` 只收标识符，`<T: Trait>` 被语法挡住 —— 这就是"缺"的证据行。

### 13.5 行号重核

`docs/379` 的 `tools/lomentc.py:1011`（alloc 64 KiB）在 `2a4f0768` 上已漂成 `@__loment_free`
的中间；arena 在 `:1097`，hosted 档 1 MiB 在 `:1188`。**引用旧文档的行号前必须重核。**

### 13.6 x86-64：PE 产物本机跑通

```
$ python tools/lomentc.py loment/examples/user_hello.lomt --emit-llvm <TEMP>\u.ll --emit-potato <TEMP>\u.json
[OK] loment\examples\user_hello.lomt -> ...\u.json (3350B)
[OK] loment\examples\user_hello.lomt -> ...\u.ll (1220B)

$ python tools/lomelf.py <TEMP>\u.ll --target pe -o <TEMP>\u.exe
[OK] ...\u.ll -> ...\u.exe (35840 B, text 29854 B, data 56 B)

$ <TEMP>\u.exe
M67 RESULT: PASS loment-user
exit=0
```

结论：`有` —— PE 这条链路（编译器 → 自带链接器 → 运行）今天在本机闭合。

### 13.7 裸机：为什么判 `半` 而不是 `有`

```
$ git grep -n "Loment 程序在 FujoOS" -- tools/loment_boot.py
tools/loment_boot.py:2: # loment_boot.py — Loment 程序在 FujoOS 用户态运行 (M67/M76/M77/M78, docs/149)

$ git grep -n "bootprobe" -- docs/167-loment-native-elf.md
docs/167-loment-native-elf.md:69: bootprobe    M76 sysname=Linux / M76 RESULT: PASS bootprobe      rc=0
```

结论：`bootprobe` 的实测是 **Linux 用户态**的 `uname` 探针，`loment_boot.py` 把它放进
**FujoOS 用户态**；`tools/ci.py:1144` 那条 qemu 是 FujoOS **内核**启动台（`-kernel` + `-initrd`）。
三者都不是"无 OS 启动"。freestanding 参数只在 `loment dbg`（`tools/loment.py:388`）——
所以产物面算有、启动面没有判据 ⇒ `半`，执行面 `未核`。

### 13.8 锚点复跑（升基点必做）

把本文所有 `路径:行` 抠出来，逐个对 `origin/main` 验证"文件在、行号在范围内"：

```python
import re, subprocess
text = open("docs/382-first-tier-parity-matrix.md", encoding="utf-8").read()
pat = re.compile(r"`([A-Za-z0-9_./-]+\.(?:py|lomt|lom|md)):(\d+)(?:-(\d+))?`")
seen = {}
for m in pat.finditer(text):
    seen.setdefault(m.group(1), set()).add((int(m.group(2)),
                                            int(m.group(3) or m.group(2))))
bad = []
for path, spans in sorted(seen.items()):
    r = subprocess.run(["git", "show", f"origin/main:{path}"],
                       capture_output=True, text=True, encoding="utf-8")
    if r.returncode:
        bad.append((path, "MISSING")); continue
    n = len(r.stdout.splitlines())
    bad += [(path, f"{a}-{b} > {n}") for a, b in sorted(spans) if a < 1 or b > n]
print(len(seen), "files", sum(map(len, seen.values())), "spans")
print("BAD:", bad) if bad else print("all anchors resolve")
```

对 `a4600046` 跑（2026-11-30）：

```
checked 35 files / 64 spans
all evidence anchors resolve on origin/main
```
