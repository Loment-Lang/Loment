# 383 · 发布清单：0.1.6 → 0.1.7

> 维护：门禁与交付主管。**只写事实状态，不写愿望**。
> 状态口径只有三种：**已落**（有判据且今天绿）/ **部分**（有判据但覆盖不到验收面）/
> **未落**（无实现或无判据）。"模拟中""基本可用""差不多"这类词在这份清单里不允许出现。
> 判据绿不绿是唯一完成标准；日期只用来排序，不用来删项。

---

## 0. 当前基线

- 权威状态：`origin/main`（本清单起于 `20f7dc28`，PR #2154 合入后）。
- 片 7 `loment_docs_test::test_no_new_collisions`：**已绿**（`379-trust-quorum.md` → `381`，
  `379` 留给 `379-large-project-readiness.md`，`380` 留给 PR #2153）。
- 本地静态门禁的固有红项仍是 `LinuxFUAI/` 缺失那两条（`lom_audit` / `lomc_test` 的两条 spec
  判据），已在 `.github/gate-baseline.txt` 里逐条授权，不是回归。

---

## 1. 0.1.6 发布阻断面

| # | 项 | 判据 / 证据 | 状态（`20f7dc28`） |
|---|---|---|---|
| 1 | 全门禁绿 | GitHub `ci.py --static-only` + 各片静态门禁 | **已落**（#2154 的检查全绿；main 自身检查在合入后重跑） |
| 2 | PR #2153（LMS L2 站点 / dominance order 收口） | `lnotary_test` 等 | **未落**：门禁已解除阻塞，待 rebase 后合入 |
| 3 | PR #2152（`as` 优先级） | `lomentc_test` 等 | **未落**：门禁已解除阻塞，待 rebase 后合入 |
| 4 | PR #2151（自举链接器 chmod 0755） | `loment_seed_test` 等 | **未落**：门禁已解除阻塞，待 rebase 后合入 |
| 5 | 自举未提交在制品（potato #2122 借用类型） | `loment_potato_emit_test` / `loment_seed_test` / `loment_p8_test` | **部分**：源码与语料 13/13 绿；genesis 记录漂移待收口 |
| 6 | LVM 运行收据（Run Receipt） | 三条会红的判据 + 重放 demo | **未落**：从零起 |
| 7 | LNotary 站点表 schema 接受范围 | `lnotary_test` 新增 SR1–SR6 | **未落**：规格在本地（`docs/382`），代码等 #2153 合入 |

---

## 2. LVM `hw_cap`（下一代硬件模拟）—— 单列，不许模糊

| 项 | 内容 |
|---|---|
| 依据 | `docs/360` §3.3：同一份字节码、同一份封印，跨代成立；`sw_cap` 是第一实现，`hw_cap` 是第二实现 |
| 今天的实现状态 | **已落（软件第二实现，2026-12-01）**：`tools/lvm_hw.py`（1,379 行 / 53.6 KiB，纯标准库、零 import `lvm`/`lomelf`/`lomentc`/`lvm_receipt`/`lvm_seal`）落齐 S2/S3 完整能力路径机（GEP 路径派生查界、聚合逐叶、跨函数栈退休、堆 `alloc`/`free`、`brk`、虚拟系统调用、无地址代数与标签能力格）。`lvm_hw_test` 14/14（含 `ELF.CORPUS` 10/10 共 86,272 事件、11 份深度 4 形状/示例与 8 种常驻降级必红）、`lvm_receipt_test` 19/19（含 `dismemory <-> hw_cap` 双向跨基质重放与静态封印锚定）、`lvm_twin_test::test_hw_cap_matches_reference_event_by_event` 绿 |
| 0.1.6 状态口径 | **已落（软件第二实现）/ 后硬件原语 Q1–Q4 与 PANGU-PH1 八子系统+RTL 已落地 / 真硅公理仍保留**：四条验收全部有绿判据（独立实现 / 逐事件同答 / 8 种降级必红 / 无地址代数）。**不主张等于真 CHERI 硅片**：`lvm_seal` 里 `W6.cheri_silicon` 仍是本机降级假设；同时本轮已把盘古计划收口并推进至 `docs/390` 后硬件四原语与 `docs/391` PANGU-PH1 架构 + 可综合级 Verilog-2001 RTL + 零 Python 原生 `lomreceipt.lomt`（`zcr_test` 12/12、`ol_probe_test` 10/10、`pangu_genesis_test` 10/10、`epistemic_substrate_test` 12/12、`pangu_hw_test` 16/16） |
| 落 = 什么 | ① `hw_cap` 与 `sw_cap` **不共享实现代码**；② 同一字节码在两边落**同一个事件**（逐事件同答，不是 rc + stdout 对拍）；③ 篡改降级必红；④ guest 可见状态无地址代数（沿用 `docs/373` / `docs/377` 的 dismemory 纪律） |
| 历史记录（`20f7dc28`） | 该基线时为零行实现；经 PR #2167（S2 最小闭环）与 S3/S4（完整能力路径机 + 常驻降级判据 + 收据跨基质重放）收口 |

---

## 3. 里程碑收口账（`docs/145` / `docs/154` 复核）

`docs/154` 由 `docs/145` 生成，两者不是独立来源；下面的状态是逐条核过判据的。

| 里程碑 | `docs/145` 表格 | 复核（`20f7dc28`） |
|---|---|---|
| M15 堆分配 | ✅ | **已落**：`lomentc_test::test_m15_alloc_both_backends` PASS（`lomentc_test` 271/271） |
| M18 溢出/除零语义 | ✅ | **已落**：`lomentc_test::test_m18_wrap_and_divzero` PASS |
| M21 原子 | ✅（单线程验证） | **已落**：`lomentc_test::test_m21_atomics` PASS；口径仍是单线程验证，多核验证另有判据前不升级表述 |
| M39 域模型对齐 | 未开始 | **未落，但不是产品缺口**：双向 diff 的 F-K / K-F / 字段差全 0，两条 `WIRE` 红是 `tools/loment_caps_diff.py` 解析口径过期（域表 W64c 后搬进 arena）。要修的是 compat 侧判据工具，修好前不进 `parallel_gate` |
| M56 LSP | 部分 | **部分**：VS Code 扩展无头验收 5/5，编辑器内人工点验待做 |
| M92 aarch64 | 部分 | **部分**：交叉编译通过，无模拟器执行 |
| M100 发布审计 | ⚠️ 未达 | 审计 24/24 + 第三方复核已做；**仍缺"全门禁绿"**——本条随第 1 项变绿后重判 |

> 更正一条流传的口径：`docs/145` 里 **M15 / M18 / M21 是 ✅**，不是"没绿的五行"之一；
> 真正没绿的是 **M39（未落）+ M56 / M92（部分）+ M100（未达）**。

---

## 4. 0.1.7 候补（0.1.6 冻结后重判，不在 0.1.6 承诺里）

- `hw_cap` 若 0.1.6 未落，落在这里（含逐事件同答判据）。
- LNotary：R4 的 L2、第三/第四个独立内核、`diversity_axes` 的作者/组织轴（需外部独立维护者，
  不拿"同作者换语言"冒充独立）、原生公证人封印重算。
- LMS：`dominance order`（需把 IR 结构带进公证人，与"零 import"冲突，属设计变更）。
- M39 的 compat 侧判据工具修复。
