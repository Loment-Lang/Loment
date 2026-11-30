# 382 · 第一梯队对位矩阵（Rust / C++ / Zig / Go / Swift）

> 状态: **骨架已定 + 语言核心 / 类型系统 / 内存模型 / 并发 / 元编程 / FFI 首批已核**（2026-11-29）。
> 基点: `origin/main` `2a4f0768`（2026-11-22）。分支 `dept/ideas`。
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

1. **1-based 行号，相对仓根，且对 `origin/main` `2a4f0768` 成立。** 本仓检出常态落后，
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
**真跑过的行单独记在 §13**（今天 4 条，命令与输出都在）。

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

（待填；归属：本文档与工具链主管共同核。表头照抄 §1）

- x86-64：Linux ELF / Windows PE（今天唯一跑过的组合）
- aarch64：有没有产物、有没有执行过（`docs/162:253`）
- riscv / WASM / 裸机：`no_std` 档能到哪一步
- macOS：有没有目标、链接器是什么
- 目标三元组与交叉编译：`--target` 的接受面

## 9. 工具链（归属：工具链主管）

表头照抄 §1，填完把行名同步到本文，不另起一份表。

待核：包管理 · 构建 · 交叉编译 · LSP · 调试器（DAP，局部变量读不出，`tools/loment_dap.py:40`）·
profiler · fuzz · 增量编译 · doc / fmt / lint · 测试 harness（`loment test` 只跑纯逻辑，`docs/148` §7）。

## 10. 标准库（归属：标准库主管）

表头照抄 §1，填完把行名同步到本文，不另起一份表。

待核：TLS（边界写在 `lompi/store/internet/0.1.0/tls.lomt:9-13`）· DNS 解析器（只有 RFC 1035 报文）·
HTTP/2 · keep-alive · 容器与字符串 · 序列化 · 加密原语 · 时间/时区 · 正则 · unicode · 错误类型。

## 11. 生态与治理

（待填）RFC 流程 · 语义版本承诺 · LTS 窗口 · registry 的传输与认证（今天明文 HTTP +
IPv4 字面量，`docs/236:8`）· 第三方生态规模（13 个随包包、332+ 模块全为自产，`docs/329:103`）。

## 12. 批次闸门：从矩阵筛 `必须`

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
