# 391 · PANGU-PH1：下一代计算机硬件究竟应该拥有什么（八子系统、可综合级 Verilog-2001 RTL 与六堵墙定量账本）

> 状态: **原型、可综合级 RTL 编译器、独立逐周期仿真器、零 Python 收据验证器与 16/16 门禁已落地**（2026-12-05，`tools/pangu_hw.py` + `tools/pangu_rtl.py` + `tools/pangu_walls.py` + `loment/tools/lomreceipt.lomt` + `tools/pangu_hw_test.py` 16/16 绿）
> 上游: `docs/357`（盘古三增量与 W3）· `docs/358`（只信产物 C1–C10）· `docs/359`（本世代六堵墙 W1–W6 与判据 H1–H6）· `docs/360`（LVM 时间桥梁）· `docs/376`（独立差分语料 C7–C9）· `docs/384`（运行收据与 `hw_cap`）· `docs/386`（猜想 OL 单账二分与 `¬H`）· `docs/388`（ZCR 控制流收据）· `docs/390`（后硬件宣言 Q1–Q4）
> 一句话: **`docs/390` 拆解了「下一代硬件」这个单体神谕词；本文正面回答硬件架构师真正该造什么——不是在 1945 年平坦字节内存总线上再贴 128 位补丁，而是一颗围绕「无地址路径分体 + 不可信盲算核与非推测效果闸门双平面 + 硬件反压零丢位证物压包 + 硬件与门衰减域 + 可综合 `¬H` 物理分体 RTL」设计的八子系统硬件参考架构 **PANGU-PH1**。**

---

## 0. 为什么 CHERI / MTE / Intel PT / CRIU 拼起来仍不是下一代硬件

`docs/359` §5 已经指出过一个硬事实：**CHERI 只解 W2/W3，不解 W1/W4/W5/W6**。即便把今天芯片工业界最前沿的四项研究全部塞进同一颗 CPU，仍存在五处结构性断层：

| 现行前沿方案 | 解了什么 | 没解的致命短板 | PANGU-PH1 的替代原语 |
|---|---|---|---|
| **x86-64 变长解码** | 向后兼容 | 通用反汇编器数万行，直接炸穿验证器预算（W1） | **S1 PH1-ISA**：定宽 64 位 + 2-bit 顶层指令类前缀（`00` ALU/CFG、`01` 能力访存、`10` 效果/域、`11` 纪元快照） |
| **CHERI / ARM MTE** | 能力界 / 4-bit 概率标签 | 仍在共享全局字节总线上跑；MTE 有 1/16 漏报，CHERI 需 128-bit 标签 RAM 且未禁 `H` 持句柄入体 | **S2 HCU + S8 拓扑分体**：128 位能力路径单元 + 单拍 O(1) 代号退休 + `CSR_NO_HOLDING`（`¬H`）；`¬H` 段直接零标签物理分体 |
| **单体乱序核 + 硬件勘误** | 高 IPC | 勘误/Spectre/硬件木马可直接把未核结果送上外部引脚（W6） | **S3 双平面硅片**：Plane A 盲算推测核 + Plane B 物理独立非推测裁决核 + **HardwareECB**（单拍 `ECB_SQUASH`，0 字节泄漏） |
| **Intel PT / CoreSight ETM** | 硬件分支追踪 | AUX 环形缓冲满即**静默丢包**（`AUX_TRUNCATED`），把完备审计退化成抽样 | **S4 HWT 硬件反压证物压包器**：64 位 TNT 压包 + 硬件 SHA-256 `HCHAIN` + **`witness_fifo_full` 停拍反压**（0 丢位；非反压截断即拒提交） |
| **CRIU / 共享 L1 缓存** | syscall 边界快照 / 高吞吐 | 抓不到指令中途（W5）；共享缓存组天然泄露 Prime+Probe 时序侧信道（`docs/390` §5 #2） | **S5 硬件 `PH1C\x01` 确定性快照** + **S6 HGEN 硬件与门衰减域** + **S7 HISO 物理分体恒定时间非干扰** |

```
                          ┌────────────────────────────────────────┐
                          │   Loment 无地址 IR (Dismemory × ¬H)     │
                          └───────────┬────────────────┬───────────┘
                                      │                │ (纯 ¬H 物理分体综合)
                                      ▼                ▼
             ┌────────────────────────────────┐  ┌─────────────────────────────┐
             │  Plane A: 盲算高速推测核 (PH1)  │  │ S8: 可综合级 Verilog-2001   │
             │  • S1 定宽 2-bit 类前缀 ISA     │  │     • reg bank_k [0:D-1]    │
             │  • S2 HCU + GenRAM + ¬H CSR    │  │     • 0 全局地址总线         │
             │  • S6 HGEN 硬件与门衰减域       │  │     • 0 运行期标签位         │
             │  • S7 HISO 物理分体防侧信道     │  │     • witness_fifo_full 反压 │
             └───────────┬────────────┬───────┘  │     • eg_quorum_ok 效果闸门  │
                         │ 候选副作用  │ TNT/HCHAIN └─────────────┬───────────────┘
                         ▼            ▼ (S4 硬件反压 FIFO)        │
             ┌──────────────────┐  ┌──────────────────────┐      │
             │  HardwareECB     │◀─┤  Plane B: 非推测裁决核 │      │
             │  (1 拍 ECB_SQUASH│  │  (无乱序/无缓存/独立) │      │
             │   或签封提交)     │  └──────────────────────┘      │
             └────────┬─────────┘                                │
                      ▼ (仅当 0 截断 ∧ 链头一致 ∧ 副作用一致 ∧ 0 故障)
             ═════════╧══════════════════════════════════════════╧══▶ 外部 I/O / 权能引脚
```

---

## 1. 八大硬件子系统（S1–S8）与实测证据

### S1 · 定宽 64 位带 2-bit 分类前缀指令集（PH1-ISA）

`tools/pangu_hw.py::compile_ir_to_ph1` / `decode_op_class` 把指令空间硬切为 4 类 2-bit 前缀：`CLS_ALU_CFG=0`、`CLS_MEM_CAP=1`、`CLS_EFFECT_DOM=2`、`CLS_EPOCH_CKPT=3`。验证器扫描任意指令流只需读最高 2 bit 即可做到 O(N) 确定性站点完备枚举，消除 `docs/359` W1 的变长反汇编预算爆炸。

### S2 · 硬件能力路径单元（HCU）+ 单拍 GenRAM 退休 + `CSR_NO_HOLDING`（`¬H`）

* `HWCap(slot, gen, path, leaf, perms, domain_id)` 不含字节基址与线性偏移；
* `retire_bank` 在 1 拍内把 `GenEntry.gen += 1, alive = False` 并清槽，实现非概率 O(1) 悬垂拦截（**F02**）；
* 硬件控制状态寄存器 `CSR_NO_HOLDING` 开启时，向非本地单字栈槽的数据分体执行 `store ptr` 直接触发 **F04**，在硅片层强制落死 `docs/386` 的 `¬H` 约束；
* 完整硬件故障族：**F01**（派生/访存越界）、**F02**（代号不符悬垂）、**F03**（空句柄）、**F04**（`ptrtoint`/未打标整数洗白/违反 `¬H`）、**F05**（跨体有序比较/指针相减）、**F06**（4 GiB / 槽上限）、**F07**（域权能/预算拒绝）、**F08**（跨域越体访问）。

### S3 · 双平面硅片与硬件效果提交缓冲（Plane A + Plane B + `HardwareECB`）

`run_dual_plane_silicon` 构造两个物理隔离的执行核实例：Plane A（盲算核，允许注入 5 类不可信硅片故障）与 Plane B（非推测独立裁决核）。Plane A 的全部外部副作用进入 `HardwareECB` 隔离队列；仅当 **0 截断 ∧ 退出码一致 ∧ 证物链头与 TNT 位流逐位一致 ∧ 副作用序列规范字节一致 ∧ Plane B 0 故障** 全部成立时才原子提交并签出 `commit_seal`。

**5 类注入硅片故障先红实测（`pangu_hw_test::test_s3`）**：

| 注入硅片故障 | 模拟的真实硬件威胁 | Plane A 企图行为 | 效果闸门裁决 | 泄漏外部副作用 |
|---|---|---|---|---|
| `errata_alu_flip` | CPU 勘误 / 宇宙射线位翻转 | 把 `rc=90` 翻成 `rc=91` | **拦截 + `ECB_SQUASH`** | **0** |
| `trojan_smuggle_effect` | 硬件木马偷偷写串口 | 额外塞入 `mmio_write(0x3F8, "TROJAN_EXFIL")` | **拦截 + `ECB_SQUASH`** | **0** |
| `spectre_transient_leak` | 推测越界瞬态窗口外发 MMIO | 瞬态塞入 `speculative_transient_mmio` | **拦截 + `ECB_SQUASH`** | **0** |
| `silent_fault_drop` | 吞故障伪装正常退出 | 伪造 `exit(0)` | **拦截 + `ECB_SQUASH`** | **0** |
| `legacy_pt_drop` | 旧 Intel PT AUX 缓冲溢出 | 静默丢弃 TNT 证物位 | **拦截 + `ECB_SQUASH`** | **0** |

### S4 · 反压零丢位硬件证物压包器（HWT `WitnessFIFO`）

把 `docs/388` ZCR 推进到硬件流水线级别：`WitnessFIFO` 按固定位宽（测试用紧配置 `fifo_depth=2, word_bits=8`）打包 1-bit TNT 分支流并实时滚动计算 `HCHAIN`（SHA-256）。
* **反压开启（PH1 模式，`backpressure=True`）**：真实编译程序 `sum_even(20)`（41 个 TNT bit）在满队列时触发 **3 拍硬件反压停拍（`stall_cycles=3`）**，`dropped_bits=0`、`truncated=False`，41 bit 完整无损；
* **反压关闭（旧 Intel PT 对比，`backpressure=False`）**：立即可观测到 `truncated=True`、`dropped_bits > 0`，并被 `HardwareECB` 大声拒收。

### S5 · 硬件确定性纪元快照与恢复（`PH1C\x01`，回应 `docs/359` W5）

`PH1Core.checkpoint()` 把全部架构状态（`genram`、`domains`、调用栈、SSA 寄存器、`WitnessFIFO` 与 `HardwareECB`）按规范 JSON + zlib + `state_sha256` + `program_sha256` 落成 `PH1C\x01` 硬件快照，无需停在 syscall 边界：在 `sum_even(20)` 循环中途 `K=25` 与 `K=80` 拍截断快照并在全新 `PH1Core.resume()` 实例恢复，最终 `rc=90`、41 bit TNT、`HCHAIN` 链头与总周期数 **100% 逐位一致**；篡改任意 1 字节或喂给另一份程序立即报错拒收。

### S6 · 硬件创世与门衰减域（HGEN，把 `docs/357` W3 与 `docs/358` C5/C6 烧进域寄存器）

`DomainReg` 持有 64 位不可伪造 `CAPMASK`、`heap_budget`、`step_budget` 与嵌套深度 `depth`。`DOM_SPAWN` 硬件逻辑执行单调与门 `child_capmask = parent_capmask & req_mask`：
* 严格提权（向无 `CAP_IO_WRITE` 的父域申请写权限）⇒ **F07**；
* 非严格派生由硬件与门自动裁掉父域未持有位，永远满足 `(child & ~parent) == 0`；
* 堆预算 / 步数预算超父域 ⇒ **F07**；子域访问父域分体 ⇒ **F08**；衰减后的子域企图执行 `syscall write` ⇒ **F07** 且 `HardwareECB` 0 泄漏。

### S7 · 硬件跨域恒定时间非干扰验证器（HISO，正面回应 `docs/390` §5 #2 机密性边界）

`docs/390` §5 #2 诚实声明效果闸门只护完整性、不防共享微架构侧信道。`verify_timing_noninterference` 用经典 Prime+Probe 攻击对拍两种硬件缓存拓扑：
* **旧共享 L1 缓存（`shared_cache_legacy=True`）**：域 A 访问 `bank_A[secret & 15]` 逐出共享组，域 B 探测该组多出 12 拍未命中延迟（13 拍 vs 1 拍），攻击者直接反推出 `secret=3` 与 `secret=11`（先红证伪）；
* **PANGU-PH1 物理分体（`shared_cache_legacy=False`）**：域 A 与域 B 拥有物理隔离 SRAM 分体 + 恒定单周期访问，对不同秘密 `3` vs `11`，域 B 全部 16 组探测延迟向量与总周期数 **0 拍差（`timing_delta_cycles == 0`）**。

### S8 · 可综合级 Verilog-2001 RTL 编译器 + 独立逐周期仿真器（`tools/pangu_rtl.py`，超越 `docs/390` 骨架）

`docs/390` §5 #3 曾明确标注 `emit_verilog_skeleton` 仅导出结构拓扑骨架、无 ALU 数据通路。本轮 `tools/pangu_rtl.py` 补齐了真正**可执行、可综合风格**的 Verilog-2001 FSM + 物理分体 SRAM RTL 编译器（支持非递归纯函数静态内联、标量/数组 `alloca`、`getelementptr`、`load`/`store`、全部整数算术/位运算/比较/转型/`select`/`phi`/`br`/`switch`/`ret` 与纯退出 `syscall(60)`），配套：
* **自检 testbench 导出（`emit_verilog_testbench`）**：可直接喂给 `iverilog`/`verilator`；
* **独立 Verilog 结构审查器（`lint_verilog_isolation`）**：直接扫描 `.v` 源码文本，抓出注入的 `flat_ram`、`tag_ram`、绕过 `if (eg_quorum_ok)` 或绕过 `if (witness_fifo_full)` 的篡改；
* **独立零 import Verilog-2001 逐周期仿真器（`simulate_verilog_rtl`）**：直接解析 `.v` 文本按真非阻塞赋值 `<=` 逐时钟沿推进，不读 LLVM IR。

**四重孪生对账实测（`lvm` `dismemory` == `lvm_hw` `hw_cap` == `pangu_hw` `PH1` == `pangu_rtl` `Verilog-2001 RTL`）**：

| 真实编译 Loment 程序 | 分体数 / FSM 态数 | `lvm` rc | `lvm_hw` rc | `pangu_hw` rc | `pangu_rtl` rc | RTL 周期数 | 41/5/1-bit TNT 逐位一致 | 注入反压停拍（`every=3`） | 效果闸门持留 (`eg_quorum_ok=0`) |
|---|---|---|---|---|---|---|---|---|---|
| `sum_even(20)` | 3 banks / 32 states | **90** | **90** | **90** | **90** | 318 | **41/41 一致** | +15 停拍，0 丢位 | `eg_rc_buf=90, eg_rc_out=0, committed=0` |
| `array_sum([3,14,15,10])` | 3 banks / 35 states | **42** | **42** | **42** | **42** | 63 | **5/5 一致** | 0 丢位 | 锁死输出引脚 |
| `pure_start_branch` | 1 bank / 11 states | **0** | **0** | **0** | **0** | 10 | **1/1 一致** | 0 丢位 | 锁死输出引脚 |

---

## 2. 补齐盘古计划最后三项历史挂账

1. **零 Python 原生运行收据验证器（收口 `docs/384` §8）**：
   新增 `loment/tools/lomreceipt.lomt`（368 行 / 10.3 KiB，仅 `use mem` + `use sha256`，单块 `brk` 布局、无全局可变状态），支持 `<receipt.rct>` 文件与 `--inline <raw>` 两种入口。在 `lvm.py` 沙箱内实跑对拍 `lvm_receipt.verify_stream`：合法 `LRC\x02` 流返回 `rc=0 / ok`；1 字节篡改操作码返回 `rc=1 / err`；截断末尾封印行返回 `rc=1 / err`（**100% 孪生同答**），且 `loment_caps_test` 保持 11/11 不增任何固定容量基线。
2. **`docs/359` §6 六堵墙定量账本（H1–H6）+ `docs/376` §6 独立差分语料（C7–C9）**：
   新增 `tools/pangu_walls.py`，每次运行可机械复算整套定量账并盖 `seal` SHA-256：
   * **H1（影子内存账）**：64 KiB arena 上 1:8 影子表（8,192 B）+ 64×32 B 双侧红区（2,048 B）= **10,240 B（15.62%）**，高于 `no_runtime` 零运行期状态红线；
   * **H2（边界检查指令数账）**：同源程序在 `unguarded`（251 IR 非注行 / 24 动态事件）→ `lms_guard_skip`（281 行 / 38 事件，+14）→ `lms_pangu_fault`（281 行 / 32 事件，+8）下三档 `rc=42` 相同，严格遵守 `docs/226` 不拿墙钟比值当门禁；
   * **H3（解码器/验证器体量预算账）**：全部 13 个零 import 验证器/硬件模块（含 `lomreceipt.lomt`、`pangu_hw.py`、`pangu_rtl.py`、`pangu_walls.py`）合计 **10,251 行 / 414,038 字节**，13/13 全部低于各自字节天花板；
   * **H4（本机硬件原语诚实探测）**：检测 CHERI / ARM MTE / Intel PT / `iverilog`，缺席一律记 `status="skipped"` + 明确理由，绝不伪造通过；
   * **H5（声明×门禁覆盖矩阵）**：机械核对 C1–C10 × W1–W6 × PH1 共 **14/14 条声明**全部对应 `tools/ci.py` 已登记套件；
   * **H6（公理入封印地板）**：核对 `lvm_seal` 在 `sw_cap`/`hw_cap` 封印里明确点名 `W6.host_cpu` 与 `W6.cheri_silicon`；
   * **C7–C9（独立差分语料）**：6 份内容寻址正常+变异故障语料（`corpus_sha256` 钉死）在 `lvm` / `lvm_hw` / `pangu_hw` / `pangu_rtl` 上 **`divergences == 0`**。
3. **统一盘古 CLI（`loment pangu`）**：
   已在 `tools/loment.py` 接入懒加载子命令 `loment pangu {sim, noninterference, rtl, walls}`，一条命令即可驱动双平面硅片仿真（含故障注入）、侧信道非干扰对拍、Verilog-2001 RTL 综合仿真与六堵墙账本输出。

---

## 3. 判据（`tools/pangu_hw_test.py`，16/16 绿，零 skip）

| # | 判据 | 钉住什么 |
|---|---|---|
| 1 | `test_s1_ph1_isa_2bit_class_decode_and_compile` | PH1-ISA 2-bit 分类前缀归类与内容寻址 SHA-256 |
| 2 | `test_s2_hcu_fault_taxonomy_f01_to_f06` | HCU 精确捕获 F01/F02/F03/F04（含 `¬H`）/F05 |
| 3 | `test_s3_dual_plane_honest_commit_and_all_five_silicon_faults` | 双平面硅片诚实提交 + 5 种硅片故障全部 1 拍清零、0 泄漏 |
| 4 | `test_s4_hwt_backpressure_zero_drop_vs_legacy_pt_truncation` | 紧 FIFO 反压停拍 0 丢位 vs 旧 Intel PT 静默丢包截断 |
| 5 | `test_s5_hardware_deterministic_checkpoint_and_resume` | `PH1C\x01` 中途快照恢复逐位同答 + 篡改/错程序拒收 |
| 6 | `test_s6_genesis_hardware_and_gate_attenuation_and_isolation` | HGEN 与门衰减不可逆、提权/预算 F07、跨体 F08 隔离 |
| 7 | `test_s7_hiso_constant_time_noninterference_vs_shared_cache_leak` | HISO 物理分体 0 拍差 vs 旧共享 L1 Prime+Probe 泄密 |
| 8 | `test_s8_rtl_four_way_twin_sum_even_and_array` | `lvm == lvm_hw == pangu_hw == pangu_rtl` 真实编译四重孪生同答 |
| 9 | `test_s8_rtl_backpressure_stall_and_effect_gate_hold_squash` | Verilog RTL 反压停拍、效果闸门持留与单拍清零 |
| 10 | `test_s8_rtl_rejects_addr_algebra_holding_and_io_syscall` | RTL 编译期强拒 `ptrtoint`/`alloca ptr`/I/O `syscall`/递归 |
| 11 | `test_s8_rtl_isolation_linter_catches_tampered_verilog` | 审查器抓出 `flat_ram`/`tag_ram`/绕过 `eg_quorum_ok`/去反压篡改 |
| 12 | `test_s8_rtl_runtime_array_bounds_fault` | RTL 综合硬件数组越界检查触发 `fault_code=1` 且 0 提交 |
| 13 | `test_native_lomreceipt_zero_python_verifier_twin` | 原生 `lomreceipt.lomt` 与 `lvm_receipt.py` 有效/篡改/截断全同答 |
| 14 | `test_pangu_walls_h1_to_h6_and_c7_c9_differential` | H1–H4/H6 定量账本 + C7–C9 4 引擎零分歧差分语料 |
| 15 | `test_pangu_walls_h5_claim_coverage_complete` | H5 全部 14 条声明覆盖 `tools/ci.py` 门禁（登记前必红） |
| 16 | `test_cli_loment_pangu_subcommands` | `loment pangu {sim, noninterference, rtl, walls}` 全链路冒烟 |

---

## 4. 前史（先点名，再说话）

| 本文用到的 | 谁先做过 | 本文差在哪 |
|---|---|---|
| 能力硬件与代号撤销 | **CHERI**（Watson et al.）、**Cornucopia / CapRevoke**、**ARM MTE** | CHERI 保留扁平共享字节总线并付出 128-bit 标签带宽；PANGU-PH1 把能力改成无字节偏移路径并允许 `¬H` 段直接综合成 0 标签物理分体 |
| 双核执行/检查分离 | **DIVA**（Austin 1999）、**ARM Dual-Core Lockstep** | DIVA 在微架构单指令边界同构复算；PANGU-PH1 在语义效果闸门（`HardwareECB`）与反压 TNT/HCHAIN 边界裁决，允许 Plane A 与 Plane B 跨工艺与实现谱系 |
| 无损硬件追踪 | Intel PT、ARM ETM、RISC-V N-Trace | 现行标准追踪器在缓冲满时允许静默丢包（`OVF`/`TRUNCATED`）；PANGU-PH1 把反压停拍（`witness_fifo_full`）做成不可关断的完备性不变量 |
| 空间物理隔离与恒定时间 | FPGA HLS、**Dagger/MI6** 缓存分区、**CHERIoT** | 本文把语言层的无地址 `¬H` IR 直接编译为带反压证物端口和硬件效果闸门的可综合级 Verilog-2001 FSM，并与三套软件引擎做逐拍四重孪生对账 |

---

## 5. 我不主张（诚实边界）

1. **不主张已流片或完成商业 EDA 时序/面积收敛。** `pangu_hw.py` 是架构级仿真器，`pangu_rtl.py` 是可综合风格的 Verilog-2001 RTL 编译器与独立逐拍行为仿真器，尚未在 Vivado / Synopsys DC / Yosys 上跑布局布线与门级网表时序签核。
2. **不主张已消除 `W6` 全部物理公理。** 双平面硅片把信任基从「整颗复杂乱序 CPU」压缩为「Plane B 极简非推测核与 `HardwareECB` 不与 Plane A 共错」，公理大幅缩小但永不为零；`lvm_seal` 仍诚实保留 `W6.host_cpu` 与 `W6.cheri_silicon`。
3. **不主张 S7 模型已覆盖真实芯片的全部物理侧信道。** `verify_timing_noninterference` 证伪了共享 L1 缓存 Prime+Probe 并将物理分体延迟差钉死为 0 拍；真实硅片的电磁辐射（EM）、差分功耗（DPA）与共享片上网络拥塞需靠物理封装与掩码电路解决，不在本仿真范围内。
4. **不主张 S8 Verilog-2001 RTL 已支持动态 `H` 堆图、递归或任意 I/O。** `pangu_rtl.py` 刻意把综合域限定在无地址、非递归、`¬H` 纯计算 + 效果闸门提交子集；越界输入在编译期明确抛 `RTLCompileError`，需要动态堆图的程序走 `pangu_hw` / `lvm_hw` 能力路径机。
5. **不主张本机已完成 `iverilog` / CHERI / Intel PT 真机硬件实测。** 本机未安装 `iverilog` 且无 CHERI/MTE/PT 硬件，H4 与 `run_iverilog_if_available` 均诚实输出 `status="skipped"` 及缺席原因，绝不伪造通过。
6. **不主张任何未实测的性能倍数或频率指标。** 本文只报告确定性指令数、事件数、RTL 时钟拍数、停拍数、WBI 与验证器字节数。
