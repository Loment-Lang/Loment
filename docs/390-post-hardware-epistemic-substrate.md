# 390 · 后硬件宣言（Post-Hardware）：把「下一代硬件」拆成「盲算硅片 + 证物合同 + 效果闸门 + 拓扑即权能」

> 状态: **原型与判据已落地**（2026-12-01，`tools/epistemic_substrate.py` + `tools/epistemic_substrate_test.py` 12/12 绿）
> 上游: `docs/357`（盘古三增量与 W3）· `docs/358`（只信产物）· `docs/359`（本世代的六堵墙 W1–W6）·
> `docs/360`（LVM 时间桥梁）· `docs/373`/`docs/377`（Dismemory 深度 4 无地址路径）·
> `docs/381`（信任商团）· `docs/384`（运行收据与 `hw_cap` S3/S4）·
> `docs/386`（猜想 OL 单账二分与 `¬H`）· `docs/388`（ZCR 零插桩控制流收据）
> 一句话: **「下一代硬件」是一个过时的单体词。盘古计划的终点不是苦等 CHERI 硅片降临，
> 而是把「硬件」彻底解体为不可信的盲算加速器、最小熵证物、效果闸门商团与拓扑即权能导线——
> 从此不再是语言去迁就芯片，而是任何物理基质向 Loment 参加试镜。**

---

## 0. 先颠覆一个词：为什么「下一代硬件」本身是错误的靶子

从 `docs/359` 到 `docs/360`，盘古计划前半段一直站在一个看似理所当然、实则继承自 1945 年冯·诺依曼与 1964 年 IBM System/360 的隐含前提上：

> **前提（单体神谕硅片假设）**：存在一块叫「硬件」的单一物理芯片，它必须**同时**承担两件南辕北辙的工作：
> 1. **物理做功（速度与热力学）**：乱序发射、分支预测、推测执行、多级缓存、尽可能高的 IPC/FLOPS；
> 2. **认识论裁决（规律、隔离与真理）**：能力边界、对象代、无伪造、故障归因与不可篡改见证。

正是这个合二为一的幻想，把盘古计划前半段逼进了三堵死墙：

| 死墙 | 出处 | 为什么撞上去 |
|---|---|---|
| **W6 硅片不可核（无解）** | `docs/359` §1 W6 | 你永远证不了手里这颗复杂乱序 CPU 真的忠实实现了 ISA；`docs/360` 只能把公理下移一层，不能动它 |
| **等 CHERI 来救命** | `docs/360` §5.3 | 语言被迫当「时间桥梁」苦等芯片厂二十年换代周期；芯片一有 errata/Spectre 侧信道，整座桥跟着抖 |
| **微架构不肯交数据访问** | `docs/388` §8 | Intel PT 只交控制流，数据流一旦由堆图决定，零插桩就退化成采样 |

**本文的核心颠覆只有一句话**：

> `docs/358` 与 `docs/381` 已经把**编译器**赶出了信任边界（从「可信编译器」降级为「不可信证明生产者」）；
> **后硬件（Post-Hardware）对 CPU 硅片做完全同构的一刀——把整颗高速硅片本身也赶出信任边界！**

```
旧范式（等「下一代硬件」）:
  Loment 语义 ──被迫等待──▶ [ 单体可信下一代 CPU（既要乱序快，又要做安全裁决） ] ──▶ 外部世界
                              ▲ W6 无解：勘误 / Spectre / 木马 / 20年流片周期

后硬件范式（硬件解体论）:
  Loment 无地址代数 (Dismemory × ¬H)
         │
         ├──▶ [ 盲算硅片 Untrusted Fast Prover ]  (任意 x86/ARM/GPU/ASIC/光子/未来芯片，可勘误可木马)
         │         │  极简控制流证物 W（实测 0.1082 bits/instr，0 地址位，0 标签位）
         │         ▼
         ├──▶ [ 效果闸门 Effect Gate + K-of-N 异构基质商团 ] ──仅当商团一致通过──▶ 外部世界 (I/O/权能)
         │         ▲ 独立零 import ZCR-CFG + hw_cap + dismemory (+ 未来极小形式验证 FPGA 核)
         │
         └──▶ [ 拓扑即权能编译器 Wire-as-Capability ] ──(¬H 段)──▶ 物理分体 SRAM + 点对点导线 (零地址总线、零运行期标签)
```

**「硬件」这个单薄的词就此解体为三件正交之物**：
1. **盲算介质（Prover）**：负责把热力学能量变成候选答案与极简证物；**不需要被信任**。
2. **裁决边界（Effect Gate）**：只在副作用跨出纯计算边界前，由异构商团复查极简证物；**不需要乱序/缓存/分支预测**。
3. **物理拓扑（Wire-as-Capability）**：在 `¬H` 子集上，语言的能力路径直接综合成物理导线的有无；**不存在全局地址总线，因此不需要运行期检查电路**。

---

## 1. 四条不可能性与我们合法拿掉的假设

照 `docs/358` / `docs/381` 的纪律，先写死撞不穿的墙，再写清拿掉了哪条假设：

| # | 不可消除的硬底 | 我们合法拿掉的旧假设 | 付出的真代价 |
|---|---|---|---|
| **I1** | **完整性与机密性不可混为一谈**（效果闸门拦得住坏硅片造假输出，拦不住坏硅片在内部通过功耗/时序侧信道偷窥明文秘密） | 拿掉「执行芯片必须保证完整性」 | 仅主张**完整性**抗不可信盲算器；机密性需靠拓扑物理隔离（Q3）或密码学计算 |
| **I2** | **总要至少一个诚实核验者不与盲算者共错**（商团里全部验证器跑在同一颗有同源 bug 的芯片上会一起错） | 拿掉「单颗 CPU 必须无 errata（W6 单体公理）」 | 异构商团（不同实现 + 未来不同 ISA/FPGA 核）与提交延迟（纯计算段末才过闸门） |
| **I3** | **证物熵不低于分支与外部输入的信息熵**（信息论下界） | 拿掉「证物必须记录地址、对象号、标签与堆图」 | `Dismemory × ¬H × ZCR` 把证物压到仅剩控制流 + 承诺输入；越出 `¬H`/纯计算段须显式回退 |
| **I4** | **动态堆图（`H` 模式）无法静态综合成固定点对点导线** | 拿掉「所有内存隔离都必须依赖共享总线 + 128 位 CHERI 标签」 | 零标签物理导线仅覆盖 `¬H`（但本仓 K3 实测 **113/115 文件与 100% 自举编译器核心已在 `¬H` 内**） |

---

## 2. 四个后硬件原语（Q1–Q4）：取代 `docs/359` 的被动清单 P1–P6

`docs/359` 的 `P1–P6` 是一张「等芯片厂施舍给我们什么」的清单；下面的 `Q1–Q4` 是**今天已经落地、可跑、先红后绿**的主动原语（`tools/epistemic_substrate.py`）：

### Q1 · 效果闸门与盲算硅片（Effect-Gated Speculation）

* **机制**：高速不可信硅片全速推测执行，所有外部副作用（`write` / `exit` / 权能移交）先扣押在 `EffectGate` 缓冲内，同时交出一份极简证物 `witness` 与 `effect_digest`。
* **裁决**：`EffectGate.evaluate_and_commit` 调用 K-of-N 异构基质商团（原型实装 3 异构核：`zcr-cfg-reconstructor` 零 import 静态控制流重建 + `hw-cap-not-h` 独立能力路径机 + `dismemory-reference` 参考实现）。
* **硬不变量**：只要任一核验者拒绝、链头分歧、票数 `< k`、证物被 AUX 截断（`truncated=true`）、或者盲算器试图走私一条未由已核事件流蕴含的额外副作用 ⇒ **`committed == []`（0 字节外部副作用泄漏）**。
* **为什么能打穿 W6**：就算盲算 CPU 存在硬件勘误、甚至被植入硬件木马（例如吞掉 F01 越界并伪造 `exit(0)`，或往输出缓冲里硬塞 `write("PWNED")`），只要商团里有一名独立诚实核验者（哪怕是一颗慢 1000× 但无乱序、无缓存、几十行就能形式验证的小核），坏硅片就**一字节也送不出效果闸门**。

### Q2 · 最小证物熵机（`Dismemory × ¬H × ZCR`）与新摩尔定律 **WBI**

把本仓三条此前各自为政的主线合为一条尖锐的统一律：

1. **`Dismemory`（`docs/373`/`docs/377`）** 消灭了地址代数 ⇒ 证物里 **0 地址比特**；
2. **`¬H`（`docs/386` 猜想 OL）** 禁止句柄入体 ⇒ 堆图可达塌缩为词法槽作用域 ⇒ 证物里 **0 标签比特、0 堆图比特**；
3. **`ZCR`（`docs/388`）** 用 1-bit 条件分支流重建整条指令事件流 ⇒ 证物熵严格等于**分支熵 + 外部输入熵**。

由此提出后硬件时代的衡量标尺——**WBI（Witness Bits per Instruction，每条语义指令所需的证物比特数）**与 **VTPJ（Verified Transitions Per Joule，每焦耳可核迁移数）**，取代只看盲算速度的 IPC / GHz / FLOPS。

**本仓实测数据（2026-12-01，`tools/epistemic_substrate_test.py` Q2 & `tools/zcr_test.py` S1 G）**：

| 真实编译 Loment 程序 | 指令事件数 | TNT 比特数 | 实测 WBI | 香农分支熵下界 | 地址/标签/堆图比特 | 相对 JSON 收据压缩比 |
|---|---|---|---|---|---|---|
| `sum_even(20)`（`zcr_test`） | 315 | 41 bit | **0.1302 bits/instr** | — | **0 / 0 / 0** | **14.7×**（1,206 B vs 17,672 B） |
| `checksum(24)`（`epistemic_substrate_test`） | 453 | 49 bit | **0.1082 bits/instr** | **0.1042 bits/instr** | **0 / 0 / 0** | **16.23×** |

实测 WBI 已逼近该分支流的理论香农熵下界（差距仅 **3.8%**），且整条事件流与 `hw_cap` / `dismemory` 逐字节完全一致。

### Q3 · 拓扑即权能（Wire-as-Capability / Topology-Compiled Substrates）

传统硬件安全（MMU、MPK、MTE、CHERI）全部建立在**共享全局字节内存总线**之上——因为每根导线都能摸到任意地址，芯片被迫花掉巨量面积、功耗与延迟去做运行期标签与边界比对。

Loment 的 **深度 4 类型化路径（`docs/377`）+ `¬H`（`docs/386`）** 直接给出一条跳过 CHERI 的正交路径：**把能力图直接综合为物理导线拓扑**（面向 FPGA / CGRA / Chiplet / 可重构逻辑）：

* **`global_address_bus = False`**：取消全局地址总线；
* **物理分体（Disjoint Banks）**：每个局部帧对象、全局常量、定长块纪元各自落成一块物理隔离的 SRAM/BRAM 阵列（`reg [7:0] bank_k [0:N-1]`）；
* **点对点导线（Wire IS Capability）**：每条 `load`/`store` 综合为只连向其所属分体的静态导线（`cap_wire_i`），**运行期标签位 = 0（`runtime_tag_bits_total == 0`）**；
* **物理不可表达**：越体访问（F01/F05）、指针洗白（F04）、跨函数偷窥别人栈帧——不是「运行时检查报错」，而是**电路网表里根本没有那根导线**，连 Spectre 推测越界都失去了物理载体！
* **全仓可行性（回应 `docs/386` K3）**：本轮全仓扫描 115 份 `.lomt` 源码（`examples` 34 + `selfhost` 28 + `lib` 13 + `tools` 40），共 23 个结构体里**仅 2 个**含 `ptr`/`&T` 字段（`ir_borrow.lomt::Holder` 借用测试夹具与 `lomcapasserts.lomt::CapAssert` 静态元数据）——**100% 的 `examples/`、100% 的 `lib/` 与 100% 的自举编译器核心已经天然生活在 `¬H` 内**！这意味着拓扑即权能不是玩具子集，而是 Loment 真实代码的主体。

`tools/epistemic_substrate.py` 已实装 `synthesize_topology`、`verify_topology_isolation` 与 `emit_verilog_skeleton`，可将无地址 `¬H` IR 综合为带密封的拓扑网表、导出结构化 Verilog-2001 骨架，并机械拦截任何注入的跨体导线、全局地址总线或绕过 `EffectGate` 的外部引脚。

### Q4 · 基质试镜协议（Hardware-as-Untrusted-Supplier）

彻底反转「语言向芯片厂乞求原语」的权力关系：从今天起，**Loment 是裁判，硬件是来试镜的供应商**。

`audition_substrate(name, runner)` 对任何候选执行基质（商品 x86/ARM、CHERI、RISC-V、FPGA 网表、ZK 电路或未来光子协处理器）运行统一 7 项对抗试镜：
1. `legal_compute`（合法计算语义）
2. `f01_bounds`（越界拦截）
3. `f02_dangling`（跨函数帧退休悬垂拦截）
4. `f03_null`（空句柄拦截）
5. `f04_launder`（`ptrtoint` 洗白拦截）
6. `not_h_inbody`（`¬H` 禁止句柄入体拦截）
7. `effect_gate_quarantine`（故障路径 0 外部副作用泄漏）

按实测签发内容寻址的 **基质试镜证书（`cert_sha256`）**：

| 试镜结果 | 分级（`tier`） | 允许担任的角色（`permitted_role`） | 本轮实测样例 |
|---|---|---|---|
| 7/7 全过 | `post_hardware_full` | 独立运行或担任效果闸门验证商团 | `lvm_hw(no_holding=True)` |
| 6/7（仅允许 `H`） | `capability_honest` | 担任 `H` 档验证商团 | `lvm_hw(no_holding=False)` |
| 合法对、缺安全探针、0 泄漏 | `degraded_untrusted_prover` | **仅允许在 `EffectGate` 后方做不可信盲算加速器** | 模拟无安全检查的商品 CPU |
| 算错或故障路径泄漏副作用 | `rejected` | **禁用（`none`）** | 故障路径走私 `write` 的泄漏硅片 |

---

## 3. 判据（`tools/epistemic_substrate_test.py`，12/12 绿）

| # | 判据 | 钉住什么 |
|---|---|---|
| **1** | `test_q1_honest_prover_commits_through_heterogeneous_quorum` | 诚实盲算器通过 ZCR-CFG + `hw_cap` + `dismemory` 3/3 异构商团放行并盖 `commit_seal` |
| **2** | `test_q1_errata_cpu_blocked_zero_effects_leaked` | 硬件勘误错报退出码 ⇒ 0 副作用泄漏 |
| **3** | `test_q1_trojan_cpu_forged_effect_blocked` | 木马 CPU 走私额外 `write("PWNED")` ⇒ 0 泄漏 |
| **4** | `test_q1_fault_swallowing_cpu_blocked` | 吞掉 F01 伪造 `exit(0)` 的坏硅片被 `hw_cap` 商团击穿 ⇒ 0 泄漏 |
| **5** | `test_q1_truncated_trace_blocked_loudly` | AUX 截断（`truncated=true`）大声拒收 ⇒ 0 泄漏 |
| **6** | `test_q1_buffer_tamper_after_digest_blocked` | 事后改缓冲副作用被 `effect_digest` 拦截 |
| **7** | `test_q2_witness_entropy_zero_addr_zero_tag_zero_heap` | 实测 WBI=0.1082（香农下界 0.1042）、0 地址/标签/堆图位、16.23× 压缩 |
| **8** | `test_q3_topology_synthesis_and_verilog_skeleton` | 无地址 `¬H` IR 综合为 0 总线/0 标签物理分体网表并导出 Verilog-2001 骨架 |
| **9** | `test_q3_topology_rejects_addr_algebra_and_h_holding` | `ptrtoint` 与 `H` 句柄入体在综合期被精准拒收 |
| **10** | `test_q3_topology_verifier_catches_cross_bank_wire_and_bypass` | 跨体越权连线 / 全局总线 / EffectGate 旁路 3/3 被机械捕获 |
| **11** | `test_q4_audition_grades_hw_cap_full_and_degrades_commodity_cpu` | `hw_cap(¬H)` 获满级证书；盲算商品芯片降级为 `degraded_untrusted_prover` |
| **12** | `test_q4_audition_rejects_leaking_silicon` | 故障路径泄漏副作用的硅片直接判 `rejected` |

---

## 4. 前史（先点名，再说话）

| 本文用到的 | 谁先做过 | 本文差在哪 |
|---|---|---|
| 把证明生产与检查解耦 | **PCC**（Necula 1996）、**ZK-VM / IVC**（RISC Zero / SP1 / Jolt）、`docs/381` 信任商团 | 传统 zkVM 咬着 x86/RISC-V 平面字节 RAM 证明，耗费绝大部分约束在内存一致性上；本文用 `Dismemory × ¬H × ZCR` 先把地址与堆图从语言层消掉，再交给异构效果闸门 |
| 执行与检查分离 | **DIVA**（Austin 1999，乱序核 + 简单检查核）、锁步双核（ARM Lockstep） | DIVA 检查单条微架构指令并共享同一块硅片的地址空间模型；本文在语义效果边界（Effect Gate）做异构商团裁决，核验者可跨芯片厂商与实现谱系 |
| 硬件控制流追踪 | Intel PT、ARM CoreSight ETM、`docs/388` ZCR | 本文把它与 `¬H` 结合，定量化出 WBI 证物熵并接入 Effect Gate |
| 物理隔离与 HLS 综合 | FPGA HLS、空间计算（Spatial / CGRA）、能力芯片 CHERI | CHERI 在共享总线上加 128 位运行期标签；本文在 `¬H` 子集上取消全局总线，使导线本身即权能（0 运行期标签） |

**没检索到的组合**：无地址路径代数（`Dismemory`）+ 非持有单账（`¬H`）+ 1-bit 控制流最小熵证物（`ZCR`）+ 异构商团效果闸门（`EffectGate`）+ 零标签物理导线综合 + 硬件试镜协议——六件在同一语言工具链里首尾咬合。**没检索到 ≠ 没有**。

---

## 5. 我不主张

1. **不主张已消灭全部硬件公理。** `EffectGate` 把「信任一颗复杂乱序 CPU」缩成「异构商团里至少有一名诚实核验者不与盲算者共错 + 效果闸门硬件本身不旁路」。公理变小、变异构，不等于零。
2. **不主张防侧信道机密性。** 盲算硅片若被攻破且看到明文秘密，它可以不通过 `EffectGate` 而通过功耗/电磁/时间把秘密泄出去；本文保护的是**完整性与副作用边界**，不是机密性。
3. **不主张导出的 Verilog-2001 骨架已可综合流片。** `emit_verilog_skeleton` 产出的是结构化分体与导线拓扑骨架（验证架构映射与隔离不变量），不包含完整 ALU 数据通路与时序收敛（可执行/可综合风格数据通路与独立逐拍 Verilog-2001 仿真器见后续 `docs/391` + `tools/pangu_rtl.py`，仍未跑商业 EDA 布局布线）。
4. **不主张已接入真实 Intel PT 内核驱动。** 本轮在无 PT 硬件的宿主上用 `lvm_hw` 控制流记录器验证了 `.nrc` 位流与零 import 静态 CFG 重建的逐事件等价性；真机 PT `perf_event_open` 驱动采集留待带 PT 的 Linux 宿主机接入。
5. **不主张覆盖动态 `H` 堆图与无界外部交互的零标签综合。** 需要 `store ptr` 入体的程序仍回退到能力路径表（`hw_cap` / `dismemory`），不冒充可静态导线化。
6. **不主张性能倍数。** 效果闸门引入提交屏障延迟，跨核验证有带宽与算力账；本轮只报确定性证物熵（WBI / 压缩比），不拿未测的墙钟倍数画饼。
