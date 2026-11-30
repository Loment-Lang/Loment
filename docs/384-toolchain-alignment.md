# 384 · 工具链对位表（第一梯队：Rust / C++ / Zig / Go / Swift）

> 状态：**盘点**（2026-11-29）。本表只回答三件事：这条重不重要、今天缺不缺、证据在哪。
> 基线：`origin/main` `2a4f0768`（2026-11-22）。行号一律 1-based，对这条提交成立。
> 本表是 `docs/382` 的工具链分册；382 是主矩阵，不另起第三份矩阵。

## 0. 口径

- **判定三档**：`有` = 今天可用且不靠外部工具；`半` = 有但不生产可用 / 只在开发树不在发货面 / 只覆盖一个平台；
  `缺` = 没有实现。**指不到行就不许写缺**，写 `未核`。
- **`0.1.6 定位`只判"是不是这条线的骨干"**，不判工期，也不判工作量：
  - `0.1.6 必须` —— 不发它，"0.1.6 能写系统程序 / 能调"这条线说不通；
  - `0.1.7+` —— 缺口真实，但不是这条线的骨干；
  - `观望` —— 证据不足以下注。
- 对照列只判"有没有这条能力"，不判质量高下，也不写版本号。
- **发货面**按本机安装的 `0.1.5.1`（`~/.local/Loment/bin`）核过；`loment commands` 共 39 条。
  开发树的 `tools/loment.py` 是 18 个子命令的另一套入口，两者不是一回事 —— 本表把这件事单列在"单测与基准"。

## 1. 表

| 能力 | 判定 | 0.1.6 定位 | Loment 今天 | Rust | C++ | Zig | Go | Swift | 证据 | 证伪判据 | 成本 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 包管理 | 半 | 0.1.7+ | `lompi 0.2.0` 随包发货：install/fetch/check/list/show/tree/resolve/verify/plan/obj，sha256 锁 + 索引哈希带外钉死；registry 只走明文 http，无 TLS、无 publish、版本精确匹配 | cargo：完整 | vcpkg/Conan：完整 | `zig fetch` + 哈希，无中心注册表 | go mod：完整（proxy+sumdb） | SwiftPM：完整 | `lompi/lpi_cli.lomt:998-1023`；`docs/236:5`；`bin/lompi.exe` | `lompi fetch --registry http://127.0.0.1:PORT`（假 registry，判据 `test_fetch_pulls_the_registry_over_http_itself`）；TLS 与 publish 无判据 = 未核 | M |
| 构建系统 | 有 | — | `loment build` 增量 + 内容哈希缓存；自带链接器 `loment-lomelf`，包内不需要 clang；Linux tar.gz / Windows zip / setup.exe 三种安装包 | cargo：完整 | cmake/ninja：完整 | `zig build`：完整 | `go build`：完整 | SwiftPM：完整 | `tools/loment_build.py:1-20`；`tools/loment_dist.py:5-7,91` | `loment_build_test`；`loment_dist_test`（装出来的编译器产物与参考逐字节相同） | — |
| 增量编译 | 有 | — | 内容哈希寻址的 IR 缓存（编译器身份 + 源 + 依赖进键），单元级跳过；冷 0/2 命中 72.2ms → 热 2/2 命中 4.6ms | rustc incremental：查询级 | ninja/ccache：文件级 | 无（每次全编） | 构建缓存：包级 | 模块级 | `tools/loment_cache.py:1-30`；`tools/loment_build.py:1-12` | `python tools/loment_build.py <dir> --report` 两次，看 `[COLD]/[HOT]` 命中数 | — |
| 交叉编译 | 半 | 0.1.7+ | 后端交 clang/LLVM：同一份 IR 可发 aarch64（实测 `elf64-littleaarch64` + `d65f03c0 ret`）；但自家链接器只认 `EM_X86_64`，交叉产物只能走 clang 链，且无 qemu 执行通路 | `--target` + rust-lld：完整 | 工具链文件：完整 | `-target` + 自带链接器：完整 | `GOOS/GOARCH`：一等公民 | `--triple`：完整 | `tools/lomelf.py:9376,9403`；判据 `tools/loment_p9_test.py:66` | 上面那条 clang 命令 + `llvm-objdump -f`；自家链接器对 aarch64 目标报错 | L |
| 调试信息（DWARF） | 半 | **0.1.6 必须** | IR 层齐全（M59：`!DICompileUnit`/`!DIFile`/`!DISubprogram`/`!DILocalVariable` + `#dbg_declare` + 逐指令 `!dbg`），clang `-g` 路径能落 6 个 `.debug_*`；**发货链路一个调试节都不带**：ELF 经 `loment-lomelf` 只剩 `.text/.data/.bss`，Windows PE 只剩 `.text/.idata/.data` | DWARF5：完整 | DWARF/CodeView：完整 | DWARF4：完整 | DWARF：完整 | DWARF：完整 | `tools/lomentc.py:17830`；`tools/lomelf.py:8948`；判据 `tools/loment_tools_test.py:427,454` | 同一份 `--debug` IR：clang -g 出 6 个 `.debug_*`，`lomelf` 出 0 个（本机实测，见 §2） | M |
| 调试器接入 | 半 | 0.1.7+ | DAP 服务：按行断点 / continue / next / stepIn / stepOut / stackTrace / scopes / registers；只跑 WSL（ptrace），无局部变量、无多帧、无条件断点；**不在安装包** | rust-gdb/lldb：完整 | gdb/lldb：完整 | gdb/lldb：完整 | delve：完整 | lldb：完整 | `tools/loment_dap.py:13,34,40-46`；`bin/` 无 dap | `loment_dap_test`；Windows 原生调试无判据 = 未核 | L |
| 性能剖析 | 缺 | 0.1.7+ | 只有 `loment bench`（函数级计时，Rust 路径 vs IR 路径）与 `loment cov`（IR 块覆盖）；lvm 的边剖面是 JIT 反馈输入，不是用户剖析器；无采样、无火焰图 | perf/flamegraph：完整 | perf/VTune：完整 | 无自带（用 perf） | pprof：内建 | Instruments：完整 | `tools/loment.py:247,326`；`tools/lvm_profile_test.py:1-14` | `grep -rn "flamegraph\|sampler" tools/` → 空；无采样入口 | M |
| 模糊测试 | 缺 | 0.1.7+ | 无 fuzz 目标、无插桩；只有固定种子 120 例的性质测试（能力域边界） | cargo-fuzz（libFuzzer） | libFuzzer/AFL | 无自带 | `go test -fuzz`：内建 | 无自带（走 libFuzzer） | `tools/lomentc_test.py:2022` | `grep -rn "libFuzzer\|afl" tools/` → 空；唯一 hit 是性质测试 | M |
| 文档生成 | 有 | — | `loment doc`：枚举/结构/函数签名出 Markdown；另有 book 站点生成器 | rustdoc：完整 | doxygen：完整 | `zig doc`：完整 | `go doc`：完整 | DocC：完整 | `tools/lomdoc.py`；判据 `loment_doc_test` | `loment doc <file> --out x.md` → `[OK]`，产物含 `# API:` | — |
| 格式化 | 有 | — | `loment fmt`，Python 与 Loment 两个实现逐字节相同（42 语料 + 幂等） | rustfmt：完整 | clang-format：完整 | `zig fmt`：完整 | gofmt：完整 | swift-format：完整 | `tools/lomfmt.py`；判据 `loment_fmt_test` | 同上；判据比的是两实现逐字节 | — |
| lint | 半 | 0.1.7+ | 错误级 E001–E038 + `loment diag` 修复建议 + 仓库级 `loment slop`（AI slop 门禁）；**没有编译通过后的告警级规则** | clippy：完整 | clang-tidy：完整 | 无自带 | `go vet`：完整 | SwiftLint（第三方） | `tools/loment_diag.py:1-8`；`tools/loment_slop.py:1` | `grep -n "W0[0-9][0-9]" tools/lomentc.py` → 空（无告警码） | M |
| LSP | 有 | — | completion / definition / formatting / publishDiagnostics；VS Code 宿主 + 6 条命令 + debugger 贡献点；无 hover/rename/引用 | rust-analyzer：完整 | clangd：完整 | zls：完整 | gopls：完整 | SourceKit-LSP：完整 | `tools/loment_lsp.py:360-376`；`editors/vscode/package.json`；判据 `tools/loment_audit.py:51,63` | C8/C11（本轮未复跑，见 §3）；`loment lsp` 走 JSON-RPC | — |
| 单测与基准 | 半 | 0.1.7+ | 开发树有 `loment test`（test_* → bool）与 `loment bench`（Rust 路径 vs IR 路径）；**发货 39 条命令里没有**；且 harness 走 `emit_rust` + rustc，不是自带后端 | cargo test/bench：完整 | ctest/google-bench | `zig test`：完整 | `go test -bench`：完整 | XCTest：完整 | `tools/loment.py:214,247`；`loment commands` | `loment test loment/examples/native_concat.lomt` → 5/5 PASS；`loment bench … --n 1000` → 两张路径的 ns 表 | S（装包）/ L（去 rustc） |
| 多目标 · x86-64 | 有 | — | ELF 与 PE 两条都出，实测编译出的 PE 能跑 | ✓ | ✓ | ✓ | ✓ | ✓ | `tools/lomelf.py:11`；实测 `loment build` 产物运行 | 实测 PE 运行 → `M67 RESULT: PASS loment-user` | — |
| 多目标 · 裸机（x86-64） | 半 | 0.1.7+ | `--target=x86_64-unknown-none` + `-ffreestanding` + 自带链接脚本能出 freestanding ELF；但**没有"无 OS 启动"的判据**：`bootprobe` 是 FujoOS 用户态里的 uname 探针，qemu 通道喂的是 `-kernel/-initrd` 的 FujoOS 内核 + FUJR 容器 —— 三者都不是裸机启动 | `no_std` | freestanding | freestanding | 需 TinyGo | 无 | `tools/loment_boot.py:2`；`tools/ci.py:1144`；`loment/examples/bootprobe.lomt:5`；`docs/167:69`（`sysname=Linux`） | 现在**没有**无 OS 启动判据 —— 要一条 qemu 直接 boot 本仓产物的判据；在那之前只能是"半" | — |
| 多目标 · aarch64 | 半 | 0.1.7+ | 发射通（见"交叉编译"）；无自家链接器、本机无 qemu-aarch64 | ✓ | ✓ | ✓ | ✓ | ✓ | `tools/loment_p9_test.py:66`；`tools/lomelf.py:9403` | `clang --target=aarch64-unknown-linux-gnu -c` → `elf64-littleaarch64` | L |
| 多目标 · riscv | 缺 | 0.1.7+ | 全仓无 riscv 目标代码 | ✓（tier2） | ✓ | ✓ | ✓ | ✓ | `tools/lomelf.py:11250`（`--target` 只认 `elf\|pe`）；全仓 grep 无 riscv 后端 | 目标表里没有 riscv；无判据可跑 | L |
| 多目标 · WASM | 缺 | 0.1.7+ | 无 wasm 目标；无 wasm 运行时/ABI | ✓ | ✓（emscripten） | ✓ | ✓ | 第三方 | 同上 | 同上 | L |

## 2. 唯一一格 `0.1.6 必须`：为什么是 DWARF

判定不是"重要"，是**这条线的承诺今天不成立**：

- 工具链的卖点之一是 VS Code 里 F5 调 `.lomt`（`tools/loment_dap.py` 头注、`editors/vscode` 的 debugger 贡献点）。
- 但**发货链路**（包内 `loment-lomelf.exe`，构建默认走它，包内不需要 clang —— `tools/loment_dist.py:91`）
  把 `.debug*` 明确列进"丢也无害"的名单（`tools/lomelf.py:8948`）。
- 实测：同一份 `--debug` IR，clang `-g` 出 `.debug_abbrev/.debug_info/.debug_str/.debug_pubnames/.debug_pubtypes/.debug_line` 六个节；
  过 `lomelf` 出 `.text/.data/.bss/.shstrtab`，**零调试节、零符号表**。
- 结论：调试器那头接得再好，**数据在链接这一步就没了**。所以骨干缺口不是"调试器"，是"产物带不带得出调试信息"。

## 3. 两处"有"的证据强度，分开写

- **格式化 / 文档生成**：判据是"两个实现逐字节相同"，这类判据不会假绿（任一边漂移就红）。
- **LSP**：本轮只做了代码级取证（`tools/loment_lsp.py:360-376` 的四个 handler + 包内 `loment-lsp.exe`），
  `loment_lsp_test` 在本机挂在 stdio 上被掐掉，**C8/C11 没有复跑**。这一格的"有"是 code-level，不是测过的。

## 4. 下一步（与 P0-3 同一件事）

1. 判据先进仓库：`--debug` IR 经 `lomelf` → ELF 的 `-h` 里有 `.debug_line`/`.debug_info`，`-d -l` 地址能映回 `.lomt:行`。
2. 参考实现 `tools/lomelf.py` 先绿；自举镜像 `loment/tools/lomelf.lomt` 必须同改 —— 否则发货链路仍然没修，
   而"镜像逐字节相同"那条判据会在 CI 红。**只改一边等于没修用户手上那份。**

> **2026-11-30 补**：上面第 2 条已在 PR #2157 里落地 —— 参考实现与自举镜像**都**发四个调试节，
> 同一份 `--debug` IR 的镜像产物与参考**逐字节相同**（21624 B），`loment_elf_test` 94/94。
> 合并之后，§2 里"发货链路一个调试节都不带"那句作废；在那之前它仍然成立。
