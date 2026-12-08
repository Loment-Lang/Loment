# 384 · 运行收据：事件流是第二实现的判据

> 状态: **S1–S4 已落**（2026-11-30 S1/S2，2026-12-01 S3/S4）：解释器侧事件流 + v1/v2 收据 +
> 零 import 验证器 + 静态封印锚定 + `loment receipt` 前门（含 `--substrate hw_cap` /
> `--as-substrate` 双向跨基质重放 / `--seal`）+ 独立 `hw_cap` 完整能力路径机（`tools/lvm_hw.py`）+
> 8 种常驻降级必红判据 + S4 文档对账
> 上游: `docs/360`（时间桥梁：`sw_cap` 第一实现 / `hw_cap` 第二实现）·
> `docs/371`（封印、独立验证器、派生衰减）· `docs/373` §3.5（观察代数 O）·
> `docs/375` §6（双模拟声明）· `docs/377`（引用 = 路径）· `docs/264`（跨档同答）
> 判据: `tools/lvm_receipt_test.py`（19 条）· `tools/lvm_hw_test.py`（14 条）·
> `tools/lvm_twin_test.py::test_hw_cap_matches_reference_event_by_event`
> 一句话: **第二实现的意义是"同一条指令在两边落同一个事件"，不是"rc 和 stdout 碰巧一样"。
> 把事件流折成哈希链，就成了可交给第三方的收据。**
> 编号: `docs/382` 是对位矩阵（#2155）、`docs/383` 是发布清单（#2159）、
> `docs/385` 是公证的站点表 schema 范围（#2162），本笔取 384。

---

## 0. 先核账：`hw_cap` 今天有几行？

**运行期零行。**

| 面 | 今天有什么 | 证据 |
|---|---|---|
| 封印档位 | `lvm_seal.SUBSTRATES["hw_cap"]` 一个字典项（4 行：guarantees / assumptions） | `tools/lvm_seal.py:46` |
| 降级判据 | 本机没有 CHERI ⇒ guarantees 空、规律全 floored；伪造硬件保证则红 | `lvm_seal_test::test_hw_cap_degrades_or_refuses` 绿 |
| 时间桥梁 | 同一产物的 `sw_cap` / `hw_cap` 封印 `artifact.sha256` 相同 | `lvm_seal_test::test_time_bridge_keeps_artifact_hash` 绿 |
| 运行期 | **没有**。解释器只有 `none` / `sw_cap` / `sw_tag` 三档，`hw_cap` 不在命令行选项里 | `tools/lvm.py:3434`（`只有 none / sw_cap / sw_tag`） |
| 宿主声明 | `DEFAULT_HOST = ("sw_cap", "sw_tag")` ⇒ 在本机 `hw_cap` **永远降级** | `tools/lvm_seal.py` |
| 原文按住 | "非概率的对象代要求指针本身携带代（胖指针 / 槽表），那是 `docs/360` §3.3 的 `hw_cap` 与 `docs/320` S1 的事，不在本档" | `tools/lvm.py:506` |

所以"跨代成立"今天只有一岸：`hw_cap` 是一个**声明档 + 降级路径**，不是第二实现。
按 `docs/370` §7.2 的口径，一个实现自己跟自己的封印一致，不构成证据。

---

## 1. 为什么判据不是 `rc + stdout`

`docs/264` 的四档同答是**产物级**粗对拍：给它一份程序，看最后答得对不对。它对
"两个基质给了同一个答案"是够的，对"两个基质**走的是同一条路**"不够：

* 一个把检查放宽的实现，只要答案碰巧一样，照样绿 —— 而这正是 `hw_cap` 最容易
  滑过去的地方（硬件保证在模拟器里不存在，最省事的写法就是"降级成 sw_cap 的子集"）；
* 反过来，一个实现可能在答案上相同、在**哪一条指令上做了什么检查**上完全不同。

事件流补的就是这一格：**站点 + 操作 + 结局**。两边逐事件同，才叫"同一条指令在两边
落下同一个事件"。判据因此能因**降级**而红：降级会改事件（少一条 guard 的结果、
在别的站点上 fault、或者根本不停）。

---

## 2. 事件契约

一条指令事件：

```json
{"seq": 1, "site": "_start:entry#1", "op": "getelementptr"}
{"seq": 2, "site": "_start:entry#2", "op": "load", "ty": "i8"}
```

终局事件（唯一，且必须最后一条）：

```json
{"seq": 3, "site": "_start:entry#2", "fault": "F01"}
{"seq": 3, "exit": 7}
{"seq": 3, "site": "...", "trap": true}
```

**事件里没有的东西**（这是硬约束，不是风格）：地址、对象号、令牌值、体号、
三维坐标、物理格号、字节偏移、墙钟。它们全是 `docs/373` §3.5 的 O 之外，
也全是 `docs/377` 刚从引用里拿掉的那一层。收据能跨基质比较，正是因为它只记
**语义**（站点/操作/宽度/结局），不记**表示**。

`ty` 只在 `load`/`store` 上出现：宽度是这两条指令语义的一半；但取的是**类型词**
（`i8` / `i32`），不是指针值。

---

## 3. 收据 = 链 + 封印

```
LRC\x01 + canonical JSON
{ schema, substrate, argv, program {sha256, bytes, lines},
  step_cap, count, events [...], head, sum }
```

**v1** 是自包含的一份 JSON，一次写完，便于交换；**v2** 是流式（CLI 默认）：

```
LRC\x02
{"schema":2,"substrate":…,"argv":[…],"program":{…},"step_cap":…}
{"seq":1,"site":"…","op":"…","h":"<这一条之后的链头>"}
{"seq":2,"site":"…","op":"…","h":"…"}
{"seal":{"count":2,"head":"…","sum":"…"}}
```

v2 的每一条**自带当时的链头**，所以进程写到一半被杀时，前面的行仍然逐条可核：
`verify` 能说"**已证实到第 N 条**"。这也把两种失败分开了 —— 断点之后还有封印行
= **被改过**（`REFUSED`）；断点之后什么都没有 = **写到一半**（`partial`）。

* **链**：`h0 = sha256("loment/receipt/1")`，`h_i = sha256(h_{i-1} ‖ "\n" ‖ canonical(e_i))`；
* **外哈希**：`sum = sha256(canonical(除 sum 外全部字段))`；
* **规范序列化**：`json.dumps(sort_keys=True, separators=(",",":"), ensure_ascii=False)`
  —— 与 `lvm_seal.canonical` / `trust_kernel._canon` 同一形状（`docs/370` 的 lawspace
  也是这一份）。收据的**两个独立生产者**（S2 的 `sw_cap` 与 `hw_cap`）各写各的编码器，
  两边字节相同本身是一条判据，不是共享代码。

三层各抓一类篡改：

| 改了什么 | 谁抓 | 判据 |
|---|---|---|
| 改事件、不改 `sum` | `sum` 重算 | C |
| 改事件、把 `sum` 也重算 | **链**（每节的输入含前节头） | C |
| 删事件、把 `count` 和 `sum` 都补齐 | 链 + 序号 | E |
| 改 fault 码（F01→F02） | 链 | D |
| 改成一个不存在的码（F99） | 语义白名单 | D |
| 换一份产物来核 | `program.sha256` 绑定 | F |
| 拿收据去重放，事件对不上 | 逐事件比较 | G |

---

## 4. S1 已落（本笔）

| 落点 | 内容 |
|---|---|
| `tools/lvm.py` | `Vm.journal` 事件钩子：**关掉时不在快路径上**（`if self.journal is not None`，与剖面/计数同一条纪律）；`run_ir` / `run_source` 新增 `journal=`；终局在 `except _Exit/_Trap/_Fault` 里补；`t2`/`t3` 带 journal 点名拒 |
| `tools/lvm_receipt.py` | `Journal`（带 `sink`，一条事件一落盘）/ `canonical` / `step` / `chain` / v1 `build`·`dumps`·`loads` / v2 `encode_stream`·`read_stream`·`verify_stream` / `verify_any` / `emit`·`emit_stream`·`replay`；CLI `emit` / `verify` / `replay` / `show` |
| `tools/lvm_receipt_test.py` | 15 条：A 往返、B 确定性、C 改事件、D 改 fault 码、E 删事件、F 产物绑定、G 空目录新进程重放、H 零 import、I 关掉不改行为、J 无终局、K v2 往返、L v2 删事件、M v2 改结局、N 半写定位、O `loment receipt verify` 前门 |
| `tools/loment.py` | `loment receipt emit/verify/replay/show` —— 与 `lnotary` 同一侧（Python 工具面） |

`verify` **不 import 解释器**（`emit` / `replay` 的 import 在函数体内），与
`lvm_seal.verify` 同一条纪律；判据 H 在子进程里挡住 `lvm` / `lomelf` / `lomentc`
之后仍然给判决。

### 4.1 这条判据不是空转（两次变异）

| 变异 | 期望 | 实测（2026-11-30） |
|---|---|---|
| `chain()` 改成恒等返回（`return GENESIS`） | C / D / E 红 | **7/10**：C、D 的篡改收据变成 `ok: True`，E 靠序号变化红 |
| 拿掉 `self.journal.event(...)` | A 红（事件流来自真解释器） | **6/10**：A 事件只剩 1 条终局；C / E / J 连带红 |

两次都还原后回到 **15/15**。第一条证明"链"不是装饰，第二条证明事件流不是验证器
自己编出来的 —— 也顺便暴露了 §7 第 6 条那个边界（漏记对两侧同时发生）。

### 4.2 崩溃回放 demo（可复现）

夹具：`prog.ll` 是一份 `; loment-memory: dismemory` 的程序，第 3 条指令（GEP）
越界 ⇒ `F01`。它跑完有 3 条事件（`add`、`getelementptr`、终局 `F01`）。

```
$ loment receipt emit --ir prog.ll --out half.rct --substrate dismemory --crash-after 2
$ echo $?          # 7：进程在第 2 条事件落盘后被硬杀（没有封印行）
$ loment receipt verify half.rct
[RCT] partial: 已证实到第 2 条；其后未证实（写到一半断了 / 缺少封印行）
  - event 3: 没有封印行（写到一半就断了）; proven up to event 2
  - last event is not terminal (no exit/fault/trap)
[RCT] 已证实到第 2 条。
# rc=1
```

篡改两种（同一条 `verify` 前门，`REFUSED` 并给断点）：

```
# 删掉第 2 条事件
[RCT] REFUSED:
  - event 2: 这一条的链头对不上（事件被改过，或中间少了一条）; proven up to event 1
[RCT] 已证实到第 1 条。

# 把终局 F01 改成 F02
[RCT] REFUSED:
  - event 2: 这一条的链头对不上（事件被改过，或中间少了一条）; proven up to event 1
[RCT] 已证实到第 1 条。
```

完整收据 + 产物绑定：

```
$ loment receipt emit --ir prog.ll --out full.rct --substrate dismemory
[RCT] wrote full.rct: stream v2, rc=101
$ loment receipt verify full.rct --ir prog.ll
[RCT] ok: 3 events, checked schema, substrate, program.sha256, artifact, count, chain, seal, seq, terminal
```

---

## 5. `hw_cap` 第二实现的两条不能破的线

### 5.1 不许与 `sw_cap` 共享实现代码

"第二实现"成立的前提是**两条独立的推理路径给出同一个事件流**。共享了就退化成
"同一个 bug 被数了两遍"（`docs/360` §3.3 的整段意思）。

落法：新模块 `tools/lvm_hw.py`，

* **不 import** `lvm` 的运行期（连 `SwCap` / `Mem` / `Executor` 都不 import）；
* 输入面只有 IR 文本与命令行 —— 那是**约定**，不是实现；
* `tools/lvm_receipt.py` 只被两边**调用**（`Journal`），不被任何一边 import 回来；
* 判据里加一条：`lvm_hw` 的模块依赖表不含 `lvm` / `lvm_t2` / `lvm_t3` / `lvm_seal`。

共享的只有**格式**（canonical JSON + sha256），而格式的共用靠"两边各自编码、字节相同"
来证，不靠 import。

**S2 实现后要点名的那一层**：两台机器都往 `lvm_receipt.Journal` 里写事件、都用
`canonical` / `sha256` 落盘。这是**量具**——观察面 O 的编码，不含内存模型、能力检查
或故障判定；把它也各写一份，只会让"逐事件同答"退化成"两种编码碰巧兼容"，反而更弱。
判据 E 把 `lvm_receipt` 也一起挡住，证明 `lvm_hw` 只依赖它的**鸭子类型接口**，
不依赖它的任何实现。若用户判定"格式也算共享实现"，S3 就把编码器也拆成两份。

### 5.2 guest 可见状态里不许出现地址代数

沿用 `docs/373` / `docs/377`：`hw_cap` 的指针是**胖指针/槽表**
（`(slot, gen, tag)` 一类的不可加值），不是 `base + offset`。

* `ptrtoint` / `inttoptr` → F04；句柄算术 → F04；跨体相减/排序 → F05；
* 事件里同样不记槽号与坐标（§2 的硬约束）；
* 深度 4 刚把"体内字节偏移"从引用里拿掉，第二实现不许把它放回来 ——
  要寻址就沿**路径**，不要沿加法。

---

## 6. 分阶段

| 阶段 | 内容 | 验收 |
|---|---|---|
| **S1** ✅ | 事件流 + 哈希链 + 零 import 验证器 + 第三方重放 | `lvm_receipt_test` 15/15 |
| **S2** ✅ | `tools/lvm_hw.py`：独立的最小基质（不 import `lvm`），落 `alloca`/`load`/`store`/`add`/`sub`/`icmp`/`br`/`ret`，句柄 = `(slot, gen)` | 合法 + 空指针故障上 `hw_cap` 与 `sw_cap` **逐事件同**；`lvm_hw_test` 6/6（PR #2167） |
| **S3** ✅ | 完整能力路径机（GEP 路径、聚合逐叶、全局/多函数与帧退休、堆 `alloc`/`free`、`brk` 与虚拟系统调用、标签能力格防洗白）、`lvm_receipt` 接通 `hw_cap` + 双向跨基质重放 + 静态封印锚定、以及 8 种常驻降级必红判据 | `lvm_hw_test` 14/14（含 11 份深度 4 形状/示例 + `ELF.CORPUS` 10/10 共 86,272 事件 + 8 种降级必红）；`lvm_receipt_test` 19/19；`lvm_twin_test` 逐事件同 |
| **S4** ✅ | CLI 收口（`loment receipt emit --substrate hw_cap` / `verify --seal` / `replay --as-substrate`）+ 文档对账（`docs/371` 价格表与条数、`docs/375` 判据名、`docs/377` 状态行、`docs/383` §2 `hw_cap` 状态） | `loment_docs_test` 7/7；`loment_tools_test` 66/66；`lvm` 套件全绿 |

### 6.2 S3/S4 的 checkpoint（已落，2026-12-01）

* **`tools/lvm_hw.py`（1,379 行 / 53,597 字节，纯标准库）**：独立 IR 解析器、类型系统、
  稀疏路径槽表（`Slot.cells`，无平坦 `bytearray`）、能力句柄 `Handle(slot, gen, path, leaf)`、
  标签能力防经内存洗白（`store ptr` 后 `load i64` ⇒ `F04`）、多函数栈帧返回即退休（跨函数逃逸
  ⇒ `F02`）、`__loment_alloc`/`__loment_free` 堆对象、`brk` 只认堆根（非根 `F05`）、
  `write`/`read`/`openat`/`close`/`getpid`/`uname`/虚拟钟 `201`/`228`/`exit` 与 `command_main` / `llvm.trap`。
* **语料逐事件同答**：11 份深度 4 形状与示例（788 条事件）、`ELF.CORPUS` 10/10（含 `lumtui_demo`
  等共 86,272 条事件）、6 份无 `ptrtoint` 的共享 `sw_cap` IR 均与参考实现 `rc + stdout +` 规范事件流逐字节同。
* **常驻降级必红（`lvm_hw_test::test_m_downgrades_are_caught_by_per_event_twin`）**：
  8 种降级子类（吞 `F01`/`F02`/`F03`/`F04`/`F05`、偏移故障站点 `idx+1`、吞停机伪装 `exit(0)`、
  漏记一条指令事件）在基线健康机全绿的前提下，8/8 被逐事件对拍抓红。
* **时间桥梁收据闭环（`lvm_receipt_test` P–S）**：`dismemory <-> hw_cap` 双向跨基质流式重放通过；
  静态封印 `--seal` 零 import 锚定动态收据；重算了链头与外哈希的伪造收据（`F01 -> F02`）
  能骗过无密钥静态 `verify`，但交给独立 `hw_cap` 跨基质重放即红。

### 6.1 S2 的 checkpoint（已落，2026-11-30）

**第一个可执行形状**：`tools/lvm_hw.py` 是一台独立的机器 —— 自己读 IR 子集、
自己的对象表与句柄、自己的故障路径；**不 import** `lvm` / `lomelf` / `lvm_receipt`
（判据 E 在子进程里把三者都挡住，它照样跑）。两份夹具（合法 + 空指针故障）
在 `sw_cap` 与 `hw_cap` 上给出**逐字节相同的事件流**：

```
legal : alloca add store load icmp br ret + exit   rc 0 / 0
null  : load + F03（同一站点）                       rc 103 / 103
```

**篡改必红的实跑记录**（把 `_live` 里的 F03 检查改成"静默返回一颗新槽"）：

```
python tools/lvm_hw_test.py      -> 5/6 红：test_b_null_is_f03（rc=0，本该 103）
python tools/lvm_twin_test.py    -> 16/17 红：test_hw_cap_matches_reference_event_by_event
                                    AssertionError: ('null', 103, 0)
还原后：6/6、17/17。
```

即：**降级（吞掉一条故障检查）会被孪生判据按"事件流不同"抓住**，不是靠
`rc + stdout` 碰巧不同。

---

## 7. 我不主张

1. **不主张单靠无密钥静态 `verify` 能抓"重封过的篡改"**。链与外哈希都是**无密钥**的：
   攻击者把事件、链、外哈希全部重算，仍能得到一份对无密钥 `verify` 自洽的新收据。
   抓重封伪造靠两条正交手段：① `verify --seal` 把收据锚定到静态封印（`lvm_receipt_test` R）；
   ② `replay --as-substrate hw_cap` 交由独立第二实现重跑并逐事件对拍（`lvm_receipt_test` S）。
2. **不主张 `hw_cap` 等于真硅。** S3 已补齐深度 4 形状语料与 `ELF.CORPUS` 所需的完整指令与能力路径机，
   但它仍是本世代软件模拟器里的第二实现，`W6.cheri_silicon` 仍是假设 —— 封印里 `hw_cap` 在本机仍然**降级**。
3. **不主张 t2 / t3 有收据。** 带 journal 的 `run_ir` 对这两档点名拒；
   它们的事件语义还没定义。
4. **不主张跨实现 dismemory 快照。** 与 `docs/375` §2.5 同一条边界。
5. **不主张事件是"完整的程序语义"**。它记的是**已执行指令的站点与操作**；
   值不在里面（值要进就是另一条通道，且会把地址代数带回来）。
6. **不主张事件流完整**（这一条是自证时学到的）。`verify` 的零 import 证明它不依赖
   解释器；但**重放**只证明"两次记录一致"：如果记录侧本身漏记（例如把
   `journal.event` 拿掉），收据与重放会**同时**少记，逐事件比较照样通过。
   完整性的独立对照面是 S2 的**第二实现**（两套独立记录器），不是重放本身 ——
   这也是 `hw_cap` 必须独立实现的一条理由。
7. **不主张"半写收据"能被用完**。截断的收据只能是 `partial`（`ok` 为假）；
   它证明的是"到第 N 条为止没被改过"，不是"这次运行成功了"。截断与篡改的区分
   靠"断点之后还有没有封印行"，所以攻击者可以**删掉后半段**把收据变成 `partial` ——
   那只能让证据变少，不能让假证据变真。

---

## 8. 下游影响

* **无 `lom/*.lom` 变更**：这一笔只动 `tools/`；L0 契约一个字节没动。
* **CLI**：Python 工具面已有 `loment receipt emit / verify / replay / show`
  （与 `loment lnotary …` 同一侧）。**原生零 Python 验证器已于 2026-12-05 落成独立工具
  `loment/tools/lomreceipt.lomt`**（只依赖 `mem` + `sha256`，支持文件与 `--inline` 两种入口，
  已在 `pangu_hw_test::test_native_lomreceipt_zero_python_verifier_twin` 与 `lvm_receipt.py` 孪生对拍通过）；
  `lomcli.lomt` 子命令集成仍按需排期。
* **`loment run --receipt`** 仍未接：`run` 在原生 CLI 里（`lomcli.lomt`），
  在 Python 面由 `lvm_receipt.py emit` 代偿。要不要把 `--receipt` 接到 `run` 上，
  取决于原生 CLI 是否先有 sha256 —— 这一条写在 S3 的决定点里，不假装已经做了。
* **自举镜像**：`loment/tools/lvm.lomt` 没有 journal；S3 之前收据只属于参考实现。
  这一条写在这里，免得被当成"两边都有"。
