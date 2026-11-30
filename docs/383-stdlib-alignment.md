# 383 · 标准库对位表：0.1.6 骨干判定

> 状态: **盘点**（2026-11-29）。基线 `origin/main` `2a4f0768`（2026-11-22）。
> 口径: 每格只回答三件事 —— **重不重要、今天缺不缺、证据在哪**。来不来得及是排期问题，不在本表判定。
> 证据写法: 静态事实用 `路径:行`；行为事实用 `判据文件::test_名`。指不到的写 `未核`，本表没有猜的"缺"。
> 判定: **有** = 实现存在且至少有一条能跑的判据；**半** = 实现存在但边界写在文件头（有，不生产可用）；**缺** = 无实现或只有声明。
> 0.1.6 列: 对"有"格，表示**这一格必须在 0.1.6 里成立，但不需要新动工**；对"半/缺"格，表示**缺口是否属于 0.1.6 这条线的骨干**。

## 1. 对位表

| 格 | 判定 | 证据 | 缺口（可证伪） | 0.1.6 |
|---|---|---|---|---|
| 容器 | 半 | `lompi/store/std/0.1.0/vec.lomt:1`（u32 动态数组，调用方持有缓冲）；`map.lomt:1,6-7`（u64→u64 开放寻址，调用方缓冲）。行为: `loment test .../vec.lomt` → `12/12 PASS`；`map.lomt` → `14/14 PASS` | 无泛型容器（只有 u32/u64），无自动扩容（满时原样返回）；根因是语言面无泛型、无按值聚合体，加内建 `alloc` 64 KiB arena（`docs/379:106-111`）。`set/deque/heap/bst/ilist/lru/trie/graph` 同形，见 `docs/store-index.md:9-` 的 std 清单 | **0.1.7+**（泛型容器属语言面，按 portfolio 反想法不塞进 0.1.6 编译器线；调用方缓冲形态已可用） |
| 字符串 | 半 | `lompi/store/std/0.1.0/string.lomt:1-8`（LibL `<string.h>`）；`text.lomt:4`（运行期 `(ptr,off,len)`，不是 `str` 那种编译期字面量）；`utf8.lomt:1-6`。行为: `trim` → `7/7`；`utf8` → `12/12` | 无运行期 owned string；`str` 只承载编译期字面量。另: `string.lomt` 走 `loment test` 在本机 rustc 上报 16 个 E0133（Rust emit 未包 unsafe，是测试通路缺口，不是库算错） | **0.1.7+**（owned string 是语言面；0.1.6 的字节文本层可用） |
| IO | 有 | `lompi/store/os/0.1.0/fdio.lomt:1-10`（EINTR 重试、短写补完、pread/pwrite、readv/writev）；`std/stdio.lomt:6-8`（只做格式化那半，`FILE*` 明确划到 world 面）；`std/bufio.lomt`。行为: `loment_std_test::test_new_stdlib_modules_match_python` 的探针含 `stdlib`/`stdio` | 无 `FILE*`/`stdin` 缓冲流（刻意划到 world 面，不是没写完）；核心 fd 路径的独立判据 `未核`（模块自检只覆盖 `io_iov_*`、`io_short_write` 辅助函数） | **0.1.6 必须（已成立，守住）** |
| 文件系统 | 有 | `lompi/store/os/0.1.0/fsops.lomt:1-12`（tmp+fsync+rename 原子写、复制/删除树、遍历）；`docs/379:44`（"文件层是齐的"）；`file`/`filestat`/`readdir`/`lockfile`/`mmapfile`/`watcher` 在 `docs/store-index.md` 的 os 清单 | 无事务/崩溃恢复（那是存储引擎层，`docs/379:42-57`，不属标准库这一格）；原子写的崩溃一致性没有独立判据（`fsops.lomt:562-602` 的自检只覆盖纯辅助函数），标 `未核` | **0.1.6 必须（已成立，守住）** |
| 网络 | 半 | `lompi/store/internet/0.1.0/dns.lomt:9-10`（不做解析器、不重试、不缓存）；`httpsrv.lomt:16-18`（不做 keep-alive、不做 TLS）。行为: `loment_internet_test::test_http_client_against_real_server`（真起 Python `http.server`，明文）；`::test_dns_wire_format` | 无 resolver（主机名→IP），因此只能对 IPv4 字面量；无退避重试；HTTP/2、重定向、gzip 未做。基础件（tcp/udp/sock/ip/uri）在 | **0.1.6 必须（补 resolver + 退避重试；HTTP/2 等留 0.1.7+）** |
| TLS | 半 | `lompi/store/internet/0.1.0/tls.lomt:9-13`（套件只有 ChaCha20-Poly1305，密钥交换只有 x25519，证书只有 Ed25519 叶证书，"不声称与真实服务器互通"）。行为: `loment test .../tls.lomt` → `7/7 PASS`（本次手跑，非 CI） | 无 RSA/ECDSA 证书链、SNI、ALPN、主机名校验、会话恢复；对真实 HTTPS 站点握手必红（`docs/379:77-81`）。`loment_internet_test.py:40` 的 `MODULES` 不含 `tls`，没有端到端门禁 | **0.1.6 必须（补真实服务器互通）** |
| JSON | 有 | `lompi/store/std/0.1.0/jsn.lomt:1-10`（游标读取、零分配、不建 DOM）；`jsonw.lomt`（写出）。行为: `loment_json_test::test_json_library_matches_python`；`loment_std_test::test_new_stdlib_modules_match_python`；`loment test .../jsn.lomt` → `34/34 PASS` | 无 typed serde 映射（语言面无泛型/反射）；`jsn` 刻意不解析 double，用 `jsn_num_parts` 精确拆成尾数×10^-scale | **0.1.6 必须（已成立，守住）** |
| 正则 | 有 | `lompi/store/std/0.1.0/regex.lomt:1-20`（编译成字节码 + 显式回溯栈 + UTF-8）。行为: `loment_regex_test::test_the_loment_engine_agrees_with_cpython_re`（对 CPython `re`）；`::test_the_engine_self_checks_pass`；`loment test .../regex.lomt` → `1/1 PASS` | 语法边界以文件头为准；未逐条对 PCRE 的 lookaround/backref，标 `未核` | **0.1.6 必须（已成立，守住）** |
| 时间 | 半 | `lompi/store/os/0.1.0/time.lomt:1-8`（clock_gettime/nanosleep）；`std/clock.lomt:1-6`（排版/时长）；`std/civil.lomt`；`world/tzoff.lomt:3-6`（时区名要一张会变的数据库）。行为: `loment test .../clock.lomt` → `21/21 PASS` | 无 IANA tzdata：`Asia/Shanghai` 这类名字不能解析、不能换算 DST；只有固定偏移 | **0.1.7+**（UTC/偏移/格式化已覆盖日志与 HTTP 日期；tzdata 是数据管道，不是这条线的骨干） |
| 测试 | 有 | `tools/loment.py:9,214`（`loment test FILE`，发现 `test_*() -> bool`）；`tools/loment_tools_test.py:614`（`test_m61_test_framework`）。量: store 里 `316` 个文件、`2601` 条 `fn test_`（`git grep -c`）；本次手跑 10 个模块全绿 | 无"一条命令跑全 store"的聚合门禁；`loment test` 只走 Rust emit，`string.lomt` 在本机 16 个 E0133 挂掉 | **0.1.6 必须（已成立，守住）** |
| 并发原语 | 半 | `lompi/store/std/0.1.0/atomics.lomt:8-11`（全部原子原语只有 `atomic_add`）；`atomics.lomt:21-26`（无 CAS 堵死无锁栈/引用计数）；`os/thread.lomt:1-10`（futex/mutex/cond/join）；`std/channel.lomt:3-4`（无函数指针 → 线程池写不出）。行为: `docs/379:118-131` | 无 CAS/xchg/fence 内建；`thread_spawn` 之后自动 GC 不再运行、堆只增不减；无 `Send`/`Sync` 类型级约束 | **0.1.6 必须（线程 + 自动回收；修复在运行期线，不是库线）** |
| 数学 | 有 | `lompi/store/std/0.1.0/mathf.lomt:1-24`（归约+级数，~1 ULP，不承诺正确舍入）；`bigint.lomt`；`linalg.lomt`；`complex.lomt`。行为: `loment test .../mathf.lomt` → `25/25 PASS`；`bigint.lomt` → `27/27 PASS` | 无正确舍入（Ziv 检验未做）；三角在 `abs(x) > 2^20` 归约会丢精度（`mathf.lomt:21`）；`loment_std_test` 的八模块探针不含 `mathf`，精度只由模块自检钉住 | **0.1.6 必须（已成立，守住）** |

汇总: **有 6 / 半 6 / 缺 0**。广度是够的（332 模块、2795 个公开函数，`docs/store-index.md:7`，`loment_store_index.py --check` 本次返回 0）；缺的全是**生产深度**，不是"没有模块"。

## 2. 0.1.6 骨干里真正要动工的三格

其余"有"格不需要新动工，但必须在版本里。真正有缺口、且缺口属于 0.1.6 这条线骨干的是三格:

1. **网络** —— 没有 resolver，"联网"只能对 IPv4 字面量。补 `/etc/resolv.conf`（Linux）+ 显式 nameserver（跨平台）+ A/AAAA + 超时/退避重试。
2. **TLS** —— 模块对外叫 TLS，却明确写"不与真实服务器互通"。补 RSA/ECDSA 证书链、SNI、ALPN、主机名校验。
3. **并发原语** —— 线程 + 自动回收不成立，长跑多线程进程漏堆。这条的修复在运行期线，标准库只能提供 `channel`/`mutex`/`cond`，不能单独交付。

**为什么这三条不是"0.1.7+"**: 不是排期问题。缺了它们，0.1.6 不能对外说"网络可用"、也不能说"多线程可长跑"；把这三条挪到 0.1.7+ 只是把"这也叫系统语言"那句话往后推。

## 3. 第一条纵切（建议 P0-1）

从**网络**切，先做 **DNS resolver + 退避重试**，不动 TLS。理由: TLS 和 HTTP 都要先有"主机名 → IP"；这是最小的一片，能把"只能写 IP 字面量"变成"能连域名"。

范围（一个 PR、一条判据）:

- `internet/dns`: `dns_resolve_at(server: u32, port: u16, name: str, qtype: u32, out: ptr, cap: u32, timeout_ms: u32) -> i32` —— 组查询、UDP 发、解析 A/AAAA、超时重发；不做 DNSSEC、不做缓存。
- `std/netretry`: 纯函数退避表（capped exponential + jitter，seed 由调用方给），便于逐毫秒对表。
- 判据 `loment_internet_test::test_dns_resolver_and_retry`: 本机假 resolver（高端口）返回 A/AAAA/NXDOMAIN；首个包丢弃 → 重试 2 次后成功；退避表与期望逐项相等。**不依赖外网。**

## 4. 本次实跑（可复现）

```
python tools/loment.py test lompi/store/std/0.1.0/vec.lomt      -> RESULT: 12/12 PASS
python tools/loment.py test lompi/store/std/0.1.0/trim.lomt     -> RESULT: 7/7 PASS
python tools/loment.py test lompi/store/std/0.1.0/regex.lomt    -> RESULT: 1/1 PASS
python tools/loment.py test lompi/store/std/0.1.0/utf8.lomt     -> RESULT: 12/12 PASS
python tools/loment.py test lompi/store/std/0.1.0/mathf.lomt    -> RESULT: 25/25 PASS
python tools/loment.py test lompi/store/std/0.1.0/clock.lomt    -> RESULT: 21/21 PASS
python tools/loment.py test lompi/store/std/0.1.0/map.lomt      -> RESULT: 14/14 PASS
python tools/loment.py test lompi/store/std/0.1.0/bigint.lomt   -> RESULT: 27/27 PASS
python tools/loment.py test lompi/store/std/0.1.0/jsn.lomt      -> RESULT: 34/34 PASS
python tools/loment.py test lompi/store/internet/0.1.0/tls.lomt -> RESULT: 7/7 PASS
python tools/loment.py test lompi/store/std/0.1.0/string.lomt   -> exit 1, 16 x E0133
python tools/loment_store_index.py --check                      -> 一致（697 行），exit 0
```

`loment test` 是手跑，不等于 CI 门禁；哪些格有 CI 判据、哪些只有模块自检，已写在证据列。
