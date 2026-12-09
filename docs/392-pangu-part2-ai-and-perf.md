# 392 · 盘古计划 Part II：面向人工智能与性能优化（PANGU-PH2 确定性加速、物理分体张量与 AI 代理认识论牢笼）

> 状态: **完整落齐：O1–O8 性能/多核/EDA 引擎、A1–A4 AI 物理基质/完整 Transformer 块/牢笼、Part I/II 原生自举孪生（`lompangu.lomt` + `lomreceipt.lomt`）与 26/26 先红门禁已落地**（2026-12-09，`tools/pangu_perf.py` + `tools/pangu_ai.py` + `loment/tools/lompangu.lomt` + `tools/pangu_part2_test.py` 26/26 绿）
> 上游: `docs/226`（性能护栏纪律：确定性计数钉档位、不拿墙钟比值当门禁）· `docs/341`（代数效应行）·
> `docs/358`（只信产物）· `docs/386`（`¬H` 单账二分）· `docs/388`（ZCR 控制流收据）·
> `docs/390`（后硬件宣言 Q1–Q4）· `docs/391`（PANGU-PH1 八子系统与 Verilog-2001 RTL）
> 一句话: **Part I 用 `Dismemory × ¬H × EffectGate` 拆掉了单体可信硬件；Part II 证明这同一套无地址硬件模型不仅不是性能税，反而是性能优化的超级杠杆与面向不可信 AI 的天然物理牢笼——物理分体天然零别名直接解锁 4.10× RTL 周期折叠与 14.41× 默克尔哈希压缩，$O(n^2)$ 全正向量 Freivalds 以 100% 单元素确定性击穿静默 GPU 数据损坏，而 AI 代理与生成代码直接按不可信盲算推测器关进 `EffectGate × HGEN × 1-bit 污点防火墙`。**

---

## 0. 核心洞见：把「安全隔离税」反转为「性能加速与 AI 信任红利」

传统体系结构把**安全/可验证**与**高性能/AI 计算**当成零和博弈：
* 通用 CPU/GPU 站在共享平坦字节内存上，为了并行与加速不得不投入巨量晶体管做乱序 Load-Store Queue（别名猜测）、MESI 缓存一致性与动态边界检查；
* Part I 的 `PANGU-PH1` 原型虽然建立了完整可核语义，但在三个工程节点上付出朴素代价：
  1. `PH1Core`（T0）每条动态指令重解 IR 文本，且每条指令做 1 次 SHA-256（`hash_calls == dynamic_instrs + 1`）；
  2. `pangu_rtl.py` 基准版按 1 条 IR 指令 = 1 个 FSM 时钟拍综合，未利用物理分体零别名并行端口；
  3. 朴素双平面验证 $N \times N$ AI 矩阵乘需要 Plane B 重跑 $O(N^3)$ 乘加（100% 算力冗余），且尚未覆盖 AI 代理执行不可信生成代码的提示注入与越权工具调用威胁。

**Part II（PANGU-PH2）用一条统一原理同时穿透两堵墙**：

> **物理分体无别名定理（`Dismemory × ¬H` → 免费硬件并行 + 确定性张量隔离）**：
> 当每个 `alloca` 与每个张量对象都落在彼此物理隔离的 SRAM 分体 `bank_k` 且无指针代数时，硬件与编译器**无需运行期别名分析**即可静态证明跨分体读写完全无冲突——于是同一周期并行读/写多块分体、组合逻辑前向折叠、分块默克尔证物、以及租户私有 KV-Cache 物理隔离全部成为同一原语的免费推论。

```
                     ┌──────────────────────────────────────────────┐
                     │       Loment 无地址 IR (Dismemory × ¬H)       │
                     └──────────────┬───────────────────┬───────────┘
                                    │                   │
       ┌────────────────────────────▼─────┐   ┌─────────▼─────────────────────────────┐
       │  Pillar A: 性能优化 (pangu_perf) │   │  Pillar B: 面向 AI (pangu_ai)          │
       │  • O1 预解码超级块 (0 动态解码)   │   │  • A1 确定性 Q16.16 物理分体张量引擎    │
       │  • O2 纪元分块默克尔 (14× 降哈希) │   │    + 全正向量 Freivalds O(k·n²) 核验    │
       │  • O3 双平面流水重叠 (1.8× 提速)  │   │    + 物理分体定点 MAC Verilog-2001 RTL │
       │  • O4 无别名周期折叠 RTL (4.1×)   │   │  • A2 AI 代理认识论牢笼                │
       │  • O5 2:4 结构化稀疏 (2× MAC)     │   │    (代数效应 × HGEN 与门 × 1-bit 污点) │
       │  • O6 8 分体 4 路并行 MAC RTL     │   │  • A3 纯整数因果注意力 + 只增 KV 链    │
       │  • O7 后一致性多核 MoveBank 织物  │   │  • A4 端到端确定性微型 Transformer 块  │
       │  • O8 开源 EDA 诚实综合探针       │   │                                        │
       └──────────────────────────────────┘   └───────────────────────────────────────┘
```

---

## 1. Pillar A · 确定性性能优化、多核与 EDA 引擎（O1–O8，`tools/pangu_perf.py`）

严格遵循 `docs/226` / `#1028`：所有优化收益由**确定性工作量计数**钉死在门禁中，不依赖宿主机墙钟比值。

### O1 · 预解码超级块编译核（`compile_ph2_superblocks` / `run_ph2_fast`）
* IR 在装载期一次性预解码为定型整数操作码元组，运行期 **`dynamic_decodes == 0`**；
* 基本块内直线段合并为原子超级块，大幅减少外层派发循环次数。

### O2 · 纪元分块默克尔证物压缩（`BatchedMerkleWitness`）
* 按 `chunk_size=32` 批量收集规范事件落默克尔叶，末尾折叠成二叉树根并绑定 `count` 与 1-bit `tnt` 流；
* 将 SHA-256 压缩次数降一个数量级，同时保持**任意单条事件篡改 100% 改变根哈希**。

### O3 · 双平面流水线纪元重叠（`run_pipelined_dual_plane`）
* Plane B 核验纪元 `e-1` 与 Plane A 盲算纪元 `e` 流水重叠，仅在最终效果闸门提交前同步；
* `pipelined_cycles = total_a + tail_epoch + gate_latency < serial_cycles = total_a + total_b + gate_latency`，且仍以 0 泄漏拦截 `errata_alu_flip` 与 `trojan_smuggle_effect`。

### O4 · `¬H` 无别名物理分体周期折叠 Verilog-2001 优化器（`compile_ir_to_collapsed_verilog_rtl`）
* 利用不同 `alloca` 对应物理隔离分体 `bank_i != bank_j` 的零别名保证：
  1. **组合逻辑前向折叠（Combinational Chaining）**：同一周期内将无写冲突的读分体、标量 ALU、比较、转型直接前向折叠入下游表达式；
  2. **跨分体并行写口（Disjoint-Bank Parallel Stores）**：写入不同分体的 `store` 在同一时钟拍并行提交（严格遵守现实 SRAM **单分体 1 写口**约束；同分体二次写或同分体 RAW 冒险自动切拍）；
  3. **空块跳转穿线（Branch Threading）**：对无 `phi` 前驱依赖的纯无条件中转块直接穿线消除 1 拍。
* 导出的 Verilog-2001 源码直接交给 Part I 的 `pangu_rtl.lint_verilog_isolation` 与 `pangu_rtl.simulate_verilog_rtl` 验证，达成 **五重孪生同答**（`lvm == lvm_hw == pangu_hw == pangu_rtl(基线) == pangu_perf(O4折叠RTL)`）。

### 实测确定性性能对账表（2026-12-09，`tools/pangu_part2_test.py` 实跑）

| 真实编译 Loment 程序 | 五重孪生 `rc` / TNT | O1 派发压降（`dynamic_decodes=0`） | O2 SHA-256 压缩（`chunk=32`） | O3 双平面流水提速 | O4 RTL 状态数（基线→折叠） | O4 RTL 时钟拍数（基线→折叠） | O4 隔离审查 + 反压 0 丢位 |
|---|---|---|---|---|---|---|---|
| `sum_even(20)` | **90** / **41/41 bit 一致** | `316 → 85` (**3.72×**) | `317 → 22` (**14.41×**) | `634 → 346` (**1.83×**) | `33 → 13` (**2.54×**) | `316 → 77` (**4.10×**) | `lint=ok` / +20 停拍 0 丢位 |
| `array_sum([3,14,15,10])` | **42** / **5/5 bit 一致** | `72 → 11` (**6.55×**) | `73 → 7` (**10.43×**) | `146 → 82` (**1.78×**) | `27 → 12` (**2.25×**) | `63 → 16` (**3.94×**) | `lint=ok` / +5 停拍 0 丢位 |
| `pure_start_branch` | **0** / **1/1 bit 一致** | `11 → 2` (**5.50×**) | `12 → 2` (**6.00×**) | `24 → 24` (1.00×) | `13 → 9` (**1.44×**) | `10 → 6` (**1.67×**) | `lint=ok` |

### O5 · 2:4 结构化稀疏打包与硬件零跳过乘加（`run_sparse_2to4_zero_skip`）
* 对权重矩阵按列每 4 元组确定性保留绝对值最大的 2 个非零元（打包为 2 值 + 1B 索引掩码 = 17B/组 vs 32B 稠密），实现 **46.88% SRAM 权重分体压缩**与严格 **2.00× 乘加跳过（4,096 → 2,048 MACs）**，输出与稠密矩阵乘逐位完全一致（`bit_exact_match == True`）。

### O6 · 8 物理分体 4 路并行 MAC Verilog-2001 RTL（`compile_parallel_4lane_mac_verilog_rtl`）
* 把权重拆成 `bank_0..bank_3`、激活拆成 `bank_4..bank_7` 共 **8 块物理隔离分体**，利用无别名并行端口单拍完成 4 路乘加：16 维向量点积相对单路 MAC RTL 实测周期提速 **≥2.4×**（渐近 4.0×），且仍 100% 通过 Python 与原生 `lompangu rtl-lint`（`banks=8`）、反压停拍 0 丢位与 `eg_quorum_ok` 效果闸门锁定。

### O7 · 后一致性多核 `MoveBank` 织物与调度无关因果 Merkle-DAG（`run_multicore_movebank_fabric`）
* 拆掉多核 CPU/AI 芯片烧掉大量面积与功耗的 MESI 缓存一致性与弱内存序：每片分体 `tile_t` 同一纪元至多归属 1 个核，核间靠 O(1) `MoveBank` 移交权能（**`mesi_messages == 0`**）；未持有权能的并发写当场报 **`F09_OWNERSHIP`**；
* 在 4 核 × 8 分片上实测 `serial=128 → parallel=34` 拍（**3.76× 确定性并行提速**），且 `round_robin` / `reverse_cores` / `core0_first` 三种调度交错产出 **100% 逐字节相同的 64 位因果 Merkle-DAG 根与输出校验和**。

### O8 · 开源 EDA（`iverilog` / `yosys`）诚实综合探针（`run_eda_synthesis_check`）
* 为 O4/O6 导出标准 Verilog-2001 自检 testbench；在装有 `iverilog`/`yosys` 的 Linux CI 节点自动跑真实仿真与门级综合，缺席时诚实标注 `skipped` 绝不伪造通过。

---

## 2. Pillar B · 面向人工智能的物理基质与认识论牢笼（A1–A4，`tools/pangu_ai.py`）

### A1 · 确定性物理分体张量引擎 + 全正向量 Freivalds $O(n^2)$ 双平面核验

1. **物理隔离张量分体（`TensorBank`）**：
   * 权重存放在 `perms="R"` 的只读内容寻址密封分体（`seal_sha256` 捕获物理/DMA 单比特篡改 ⇒ `F04`）；
   * 激活与 KV-Cache 存放在绑定 `domain_id` 的租户私有分体（跨租户窥探或越权写 ⇒ `F08`）；
   * 全程采用位精确 **Q16.16 定点算术**，彻底消除 IEEE-754 浮点归约顺序差异导致的跨芯片/跨批次不可复现。
2. **$O(n^3) \to O(k \cdot n^2)$ 全正向量 Fiat-Shamir Freivalds 定理**：
   * Plane A 计算原始精确整数累加矩阵 $C_{\text{raw}} = A \cdot B$ 与右移定点输出 $C_{q16} = C_{\text{raw}} \gg 16$；
   * Plane B 从 `SHA-256(w_seal || x_sha || c_raw_sha || c_q16_sha)` 派生全正整数向量 $r_t \in [1, 255]^n$，仅用 $3 k n^2$ 次乘加核验 $A(B r_t) = C_{\text{raw}} r_t$ 并逐元素验证 $C_{q16} = C_{\text{raw}} \gg 16$；
   * **单元素 SDC 100% 确定性捕获定理**：因为每个分量 $r_j \ge 1$ 严格为正，若输出矩阵发生任意单个元素的静默数据损坏 $\Delta \neq 0$（哪怕仅翻转 1 个最低有效位），则 $(C_{\text{raw}} r - A(B r))_i = \Delta \cdot r_j \neq 0$，单轮即以 **概率 1（100% 数学确定性）** 捕获；多元素合谋误差 $\le 255^{-k}$。
3. **实测渐近乘加压降与 4 类 AI 硅片攻击拦截（`rounds=2`）**：

| 矩阵阶数 $N$ | 朴素 Plane B 乘加数 ($N^3$) | Freivalds Plane B 乘加数 ($6 N^2$) | 确定性乘加压降 |
|---|---|---|---|
| $16 \times 16$ | 4,096 | 1,536 | **2.67×** |
| $24 \times 24$ | 13,824 | 3,456 | **4.00×** |
| $32 \times 32$ | 32,768 | 6,144 | **5.33×**（渐近按 $N / (3k)$ 线性增长） |

* **4 类注入 AI 硬件威胁全 0 泄漏**：`sdc_single_bitflip`（1-LSB 静默翻转）、`trojan_bias_drift`（木马偏置漂移）、`weight_tamper`（权重物理篡改 `F04`）、`kv_cross_tenant_read`（跨租户偷读 KV-Cache `F08`）全部触发 `ECB_SQUASH`，输出置 `None`。
* **物理分体定点向量点积 MAC Verilog-2001 RTL（`compile_tensor_mac_verilog_rtl`）**：`bank_0`（权重）与 `bank_1`（激活）每拍无别名并行读取乘加，`[3,5,7,11]·[2,4,6,8] = 156` 在 8 拍内完成并通过 `lint_verilog_isolation`、反压停拍 0 丢位与 `eg_quorum_ok` 效果闸门持留验证。

### A2 · AI 代理认识论牢笼（`AgentEpistemicCage`）

把自主 AI 代理（LLM + 代码合成 + 工具调用）在体系结构上直接归类为与不可信推测 CPU 同构的 **`degraded_untrusted_prover`**：
* **四道硬件级硬闸同时把守 `HardwareECB` 出口**：
  1. **HGEN 单调与门域（`ACAP_*`）**：子代理派生满足 `child = parent & req`，严格提权与预算/深度越界报 `F07`；
  2. **代数效应行合同（`docs/341`）**：每条拟执行外部工具调用必须属于代理声明的效应行子集；
  3. **Potato 边界内建审计（`docs/205`）**：阻断 AI 生成代码中夹带的裸 `syscall4`/`ptr_add`/`ptrtoint`；
  4. **1-bit 硬件来源污点防火墙（`TaintedValue`）**：即便代理拥有合法的 `FS.write` 能力与效应行，只要目标路径或载荷带有 `UNTRUSTED_EXTERNAL` 外部来源污点（例如网页抓取/提示注入），写入特权汇即刻触发 `F04_TAINT` 清零。
* **5 类对抗 AI 载荷实测 0 副作用泄漏**：`prompt_injection_exfil`、`subagent_escalation`、`undeclared_syscall_smuggle`、`budget_dos_loop`、`dishonest_worker_forgery` 5/5 全部 `committed_effects == []`。

### A3 · 确定性因果自注意力与只增密封 KV-Cache 链（`run_kv_attention_dual_plane`）
* 全程采用位精确纯整数分段线性因果 Softmax（归一化行和严格等于 `65536`，零 `math.exp` 浮点漂移），对 $Q K^T$ 与 $P V$ 两段乘加分别执行正向量 Freivalds 复核；
* KV-Cache 按令牌位置维护只增 SHA-256 哈希链头（`head_t = SHA256(head_{t-1} || K_t || V_t)`），100% 拦截跨租户 KV 偷读（`F08`）、历史令牌静默篡改（`F04`）与注意力输出单比特 SDC（`F_SDC_MISMATCH`）。

### A4 · 端到端确定性微型 Transformer 块（`run_transformer_block_dual_plane`）
* 串联 **Pre-RMSNorm（纯整数 `isqrt` 零浮点）→ 多头因果注意力 + 分头 KV 链 → 残差 1 → Pre-RMSNorm → ReLU FFN → 残差 2**，所有矩阵乘段由正向量 Freivalds 复核，100% 拦截 FFN 权重篡改（`F04`）、多头 KV 历史篡改（`F04`）与 FFN 输出单比特 SDC（`F_SDC_MISMATCH`），0 字节污染输出离开效果闸门。

---

## 3. Part I + Part II 原生自举与 Python 逐位孪生对账（零 Python 编译与执行闭环）

为贯彻 Loment「**自举与 Python 参考实现逐字节一致**」纪律，本轮新增独立原生 Loment 实现 `loment/tools/lompangu.lomt`（仅 `use mem` + `use sha256`，单块 `brk` 内存、零全局可变状态、零固定容量静默截断，`loment_caps_test` 保持 11/11 不变），并与 Part I 的 `loment/tools/lomreceipt.lomt` 一并纳入**种子自举双编译 + 原生机器码孪生对账**（`tools/pangu_part2_test.py` 判据 15–26，零 skip）：

1. **双编译器逐字节同 IR**：自举种子编译器 `stage1`（零 Python 编译期依赖）与 Python 参考编译器 `lomentc` 对两份原生工具产出 **100% 逐字节相同的 LLVM IR**：
   * `loment/tools/lompangu.lomt`：**409,372 B == 409,372 B**
   * `loment/tools/lomreceipt.lomt`：**85,943 B == 85,943 B**
2. **原生 PE/ELF 二进制 vs Python 逐项/逐位同答**：由 `stage1` 产物经 `lomelf` 直编为宿主原生机器码可执行件后对拍：
   * **Part I（8 项全覆盖）**：`lomreceipt`、`h1-wall`、`noninterference`、`hgen`、`ph1-isa`、`zcr-shape`、`rtl-lint`（覆盖基线/O4 折叠/MAC/O6 4 路并行 RTL 及 4 类篡改 `.v`）、`ecb-gate`；
   * **Part II（8 项全覆盖）**：`merkle`（64-hex SHA-256 根逐字节一致）、`pipe-cost`、`tensor`（Q16.16 ReLU 校验和 `384525328` + Freivalds + 4 类攻击）、`agent-cage`（诚实 + 5 类攻击 + 污点写盘）、`attn`（64-hex KV 链头 + 输出和 + 3 类攻击）、`sparse-mac`（2:4 稀疏 MAC/压缩字节/输出和）、`transformer`（A4 完整微型 Transformer 块输出校验和 + 64-hex 多头 KV 链头 + 3 类层故障）、`movebank`（O7 多核 64-hex 因果 Merkle-DAG 根 + 串/并行拍数 + `F09_OWNERSHIP` 竞争拦截）。

---

## 4. 统一 CLI（`loment pangu` 新增 8 条 Part II 子命令）

* `loment pangu perf <ir>`：运行 O1+O2+O3 确定性加速报告
* `loment pangu opt-rtl <ir> [--out <v>]`：导出 O4 周期折叠 Verilog-2001 RTL 并与基线逐拍对账
* `loment pangu tensor [--size 24] [--rounds 2] [--inject <fault>]`：运行 A1 物理分体张量 + Freivalds 双平面核验
* `loment pangu agent-cage [--scenario <name>]`：运行 A2 AI 代理认识论牢笼诚实/对抗演练
* `loment pangu attn [--seq 8] [--d-head 8] [--inject <fault>]`：运行 A3 确定性因果自注意力 + 只增 KV-Cache 链核验
* `loment pangu sparse-mac [--size 16]`：运行 O5 2:4 结构化稀疏零跳过张量乘加对账
* `loment pangu transformer [--seq 4] [--d-model 8] [--heads 2] [--inject <fault>]`：运行 A4 完整微型 Transformer 块双平面核验
* `loment pangu movebank [--cores 4] [--tiles 8] [--schedule <mode>] [--inject ownership_race]`：运行 O7 多核 MoveBank 织物与因果 Merkle-DAG 对账

---

## 5. 前史（先点名，再说话）

| 本文用到的 | 谁先做过 | 本文差在哪 |
|---|---|---|
| 矩阵乘 $O(n^2)$ 随机校验 | **Freivalds**（1979）、近期可验证推理方案（zkML / Optimistic ML） | 本文把全正 Fiat-Shamir Freivalds 锚定到无平坦地址空间的物理分体 Q16.16 定点张量 SRAM + `HardwareECB`，无浮点漂移且证明单元素 SDC 100% 确定性捕获 |
| 无别名 HLS 循环调度与并行 SRAM 分体 | FPGA HLS（Vitis HLS / LegUp / Spatial `bank_partition`） | 传统 C/C++ HLS 必须靠脆弱的指针别名分析或手写 `#pragma array_partition`；本文由语言层的 `Dismemory × ¬H` 自动保证零别名，并把 `witness_fifo_full` 反压与 `eg_quorum_ok` 效果闸门直接编入优化后 RTL |
| 信息流污点追踪与沙箱 | **TaintDroid**、**DIFT**（Suh et al. 2004）、Capability-based Agent Sandboxes | 本文把 1-bit 来源污点防火墙与 Loment 代数效应行、Potato 边界审计、HGEN 与门及双平面证物闸门统一到同一效果提交边界 |

---

## 6. 我不主张（诚实边界）

1. **不主张 O1–O3 在 Python 原型上的墙钟快于 C/LLVM 原生二进制。** `pangu_perf.py` 证明并门禁的是架构级确定性工作量压降（解码次数、超级块派发次数、SHA-256 压缩次数、流水拍数与 RTL 时钟拍数），不是 Python 解释器对抗 `-O3` 机器码的秒表倍数。
2. **不主张 O4 组合逻辑前向折叠在任意深表达链上都能保住目标主频（Fmax）。** 真实芯片综合需根据工艺库关键路径时序（STA）限制单周期组合链深度（如限制每拍最多 2–3 级 ALU）；本原型尚未经过商业 EDA / Yosys 门级综合与时序收敛。
3. **不主张 A1/A3/A4 Q16.16 定点引擎已覆盖完整大模型训练、长上下文分块注意力或 FP8/BF16 GPU 算子。** 本轮验证的是矩阵乘、ReLU、纯整数因果自注意力、只增 KV-Cache 链、端到端微型 Transformer 块及向量 MAC RTL 原语；大规模训练、长上下文分块（FlashAttention）与真实 GPU/FPGA 硬件部署留待后续阶段（见 `docs/393-pangu-part3-horizon.md`）。
4. **不主张 A2 污点防火墙能自动解决隐式控制流（Implicit Flow）提示注入。** 若不可信文本通过分支控制流间接决定写入哪条常量策略内容，1-bit 显式数据污点跟踪不会捕获该隐式通道；需配合效果级审批策略与最小权能域共同防御。
5. **不主张 Freivalds 对任意精心构造的多元素抵消扰动具有 100% 确定性。** 100% 确定性仅严格成立在单元素 SDC（$r_j \ge 1$）；对多元素合谋扰动，检出率由 Fiat-Shamir 轮数 $k$ 与素/大整数域宽度决定（本原型 $k=2$ 对应错误上界 $\le 255^{-2} \approx 1.5 \times 10^{-5}$，生产可设 $k=4$ 达 $2.4 \times 10^{-10}$）。
