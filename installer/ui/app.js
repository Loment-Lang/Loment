/* Lomentinstaller — Interactive Controller & Bilingual Editorial Copy */

(function () {
  "use strict";

  const I18N = {
    en: {
      step1Title: "Overview",
      step1Desc: "Sealed toolchain",
      step2Title: "Configure",
      step2Desc: "Prefix & hooks",
      step3Title: "Install",
      step3Desc: "Verify & deploy",
      step4Title: "Receipt",
      step4Desc: "Verified output",
      specTarget: "TARGET",
      specDeps: "DEPS",
      specDepsVal: "None (Native)",
      specCheck: "INTEGRITY",
      keySealed: "Sealed",
      keyOpen: "Configurable",
      eyebrow1: "OVERVIEW",
      eyebrow2: "CONFIGURE",
      eyebrow3: "INSTALLING",
      eyebrow4: "RECEIPT",
      h1Overview: "Install Loment",
      ledeOverview:
        "A self-hosted systems programming language. Native PE executables and standard library — no Python, no clang, no WSL required.",
      c1Title: "Compiler & Native Linker",
      c1Desc:
        "Self-hosted <code>loment-driver</code>, <code>lomelf</code> PE linker, <code>flomtc</code> fast path, and <code>loment-lvm</code>.",
      c2Title: "Developer Toolchain",
      c2Desc:
        "Language server (<code>loment-lsp</code>), formatter, doc generator, CLI, and <code>lomenterr</code>.",
      c3Title: "lompi & Standard Library",
      c3Desc:
        "Standalone package manager plus 217 verified <code>std</code>, <code>host</code>, and domain modules.",
      c4Title: "System & AI Agent Hooks",
      c4Desc:
        "User <code>PATH</code>, <code>.lomt</code> editor bindings, and <code>LomentSkill</code> guides for Claude &amp; Codex.",
      retryRemote: "Retry",
      previewBtn: "Preview Flow",
      exitPreviewBtn: "Exit Preview",
      h1Configure: "Destination & Integrations",
      h1Uninstall: "Uninstall Loment",
      prefixLabel: "Install location",
      browseBtn: "Browse…",
      noAdmin: "User-level install (no admin)",
      existingBadge: "Existing install detected",
      optPathTitle: "Add Loment to User PATH",
      optPathDesc:
        "Appends <code>bin\\</code> to HKCU PATH without reordering existing tools.",
      optTypeTitle: "Register .lomt, .lom and .lomp files",
      optTypeDesc:
        "Associates Loment source &amp; package files under HKCU with the official icon.",
      optSkillTitle: "Install AI Agent Guides (LomentSkill)",
      optSkillDesc:
        "Installs self-contained Loment &amp; lompi guides for Claude Code, Codex, and <code>LOMENT_SKILL</code>.",
      dryRunLabel: "Dry run (print plan only, write nothing)",
      switchUninstall: "Uninstall existing…",
      switchInstall: "Back to install mode",
      h1Installing: "Verifying & deploying",
      h1Uninstalling: "Removing installation",
      p1: "Verify SHA256SUMS",
      p2: "Deploy PE toolchain",
      p3: "Configure User PATH",
      p4: "Native smoke test",
      p5: "lompi store & skills",
      p6: "Register file types",
      s1: "Verifying SHA256SUMS manifest",
      s2: "Deploying native PE toolchain",
      s3: "Configuring User PATH",
      s4: "Running native smoke test",
      s5: "Populating lompi store & skills",
      s6: "Registering file associations",
      consoleTitle: "INSTALLER OUTPUT",
      rtLocation: "LOCATION",
      copyBtn: "Copy",
      copiedBtn: "Copied",
      warnTitle: "PATH notice:",
      qsLabel: "FIRST COMMANDS",
      copyCmdBtn: "Copy command",
      openTermBtn: "Open Terminal",
      openDirBtn: "Open Folder",
      readBookBtn: "Loment Book ↗",
      copyLogBtn: "Copy Log",
      backBtn: "← Back",
      cancelBtn: "Cancel",
      continueBtn: "Continue",
      installBtn: "Install Loment",
      uninstallBtn: "Uninstall",
      dryRunBtn: "Run Dry Plan",
      finishBtn: "Finish",
      retryBtn: "Retry",
      freeSpace: "Free:",
      localPill: "Local Bundle",
      remotePill: "Remote Release",
      demoPill: "Preview Mode",
      sbLocalTitle: "Offline package ready",
      sbLocalSub: "SHA256SUMS will be verified before writing any file.",
      sbRemoteLoading: "Checking Loment-Lang/Loment latest release…",
      sbRemoteReady: "Official GitHub release ready",
      sbRemoteErr: "Could not reach GitHub Releases",
      sbDemoTitle: "Interactive aesthetic preview mode",
      sbDemoSub: "Simulates the 6-stage pipeline safely without writing to disk.",
    },
    zh: {
      step1Title: "概览",
      step1Desc: "自举工具链",
      step2Title: "配置",
      step2Desc: "路径与集成",
      step3Title: "安装",
      step3Desc: "校验与部署",
      step4Title: "回执",
      step4Desc: "校验结果",
      specTarget: "目标平台",
      specDeps: "外部依赖",
      specDepsVal: "无（原生）",
      specCheck: "完整性",
      keySealed: "封装产物",
      keyOpen: "可配置边界",
      eyebrow1: "概览 · OVERVIEW",
      eyebrow2: "配置 · CONFIGURE",
      eyebrow3: "正在安装 · INSTALLING",
      eyebrow4: "安装回执 · RECEIPT",
      h1Overview: "安装 Loment",
      ledeOverview:
        "自举系统编程语言。随包提供原生 PE 可执行文件与完整标准库——无需 Python、clang 或 WSL。",
      c1Title: "编译器与原生链接器",
      c1Desc:
        "自举 <code>loment-driver</code>、<code>lomelf</code> PE 链接器、<code>flomtc</code> 与 <code>loment-lvm</code>。",
      c2Title: "开发者工具链",
      c2Desc:
        "语言服务（<code>loment-lsp</code>）、格式化器、文档生成、CLI 与 <code>lomenterr</code> 报错器。",
      c3Title: "lompi 与标准库",
      c3Desc:
        "独立包管理器 <code>lompi</code> 与 217 个经校验的 <code>std</code> / <code>host</code> / 领域模块。",
      c4Title: "系统与 AI Agent 集成",
      c4Desc:
        "用户级 <code>PATH</code>、<code>.lomt</code> 文件关联，以及 Claude / Codex 的 <code>LomentSkill</code> 指南。",
      retryRemote: "重试",
      previewBtn: "预览流程",
      exitPreviewBtn: "退出预览",
      h1Configure: "安装位置与集成选项",
      h1Uninstall: "卸载 Loment",
      prefixLabel: "安装目录",
      browseBtn: "浏览…",
      noAdmin: "用户级安装（无需管理员权限）",
      existingBadge: "检测到已有安装",
      optPathTitle: "将 Loment 加入用户 PATH",
      optPathDesc:
        "仅追加 <code>bin\\</code> 到 HKCU PATH，不重排您原有的命令顺序。",
      optTypeTitle: "关联 .lomt / .lom / .lomp 文件",
      optTypeDesc:
        "在当前用户下注册 Loment 源码与包清单关联及官方图标。",
      optSkillTitle: "安装 AI Agent 指南（LomentSkill）",
      optSkillDesc:
        "为 Claude Code、Codex 与 <code>LOMENT_SKILL</code> 安装自足的 Loment 与 lompi 指南。",
      dryRunLabel: "演练模式（仅打印安装计划，不写入磁盘）",
      switchUninstall: "卸载已有安装…",
      switchInstall: "切回安装模式",
      h1Installing: "正在校验并部署",
      h1Uninstalling: "正在移除安装",
      p1: "校验 SHA256SUMS",
      p2: "部署原生 PE 工具链",
      p3: "配置用户 PATH",
      p4: "原生编译冒烟测试",
      p5: "同步 lompi 库与指南",
      p6: "注册文件类型关联",
      s1: "正在校验 SHA256SUMS 清单",
      s2: "正在部署原生 PE 工具链",
      s3: "正在配置用户级 PATH",
      s4: "正在运行原生编译冒烟测试",
      s5: "正在同步 lompi 标准库与指南",
      s6: "正在注册 .lomt 文件关联",
      consoleTitle: "安装器实时输出",
      rtLocation: "安装路径",
      copyBtn: "复制",
      copiedBtn: "已复制",
      warnTitle: "PATH 提示：",
      qsLabel: "快速开始",
      copyCmdBtn: "复制命令",
      openTermBtn: "打开终端",
      openDirBtn: "打开目录",
      readBookBtn: "Loment 手册 ↗",
      copyLogBtn: "复制日志",
      backBtn: "← 上一步",
      cancelBtn: "取消",
      continueBtn: "继续",
      installBtn: "开始安装",
      uninstallBtn: "确认卸载",
      dryRunBtn: "运行演练计划",
      finishBtn: "完成",
      retryBtn: "重试",
      freeSpace: "可用空间：",
      localPill: "本地离线包",
      remotePill: "远端官方发行版",
      demoPill: "交互预览模式",
      sbLocalTitle: "本地离线安装包已就绪",
      sbLocalSub: "写入任何文件前都会先逐条校验 SHA256SUMS。",
      sbRemoteLoading: "正在检查 Loment-Lang/Loment 远端最新发行版…",
      sbRemoteReady: "远端官方 GitHub 发行版已就绪",
      sbRemoteErr: "暂时无法连接 GitHub Releases",
      sbDemoTitle: "审美与交互预览模式",
      sbDemoSub: "安全模拟完整 6 阶段安装与回执流程，不会改动磁盘。",
    },
  };

  const state = {
    lang: (navigator.language || "").toLowerCase().startsWith("zh") ? "zh" : "en",
    step: 1,
    busy: false,
    config: {
      display: "Loment 0.1.6",
      version: "0.1.6",
      mode: "demo",
      installPs1: "",
      payloadZip: "",
      prefix: "C:\\Users\\User\\AppData\\Local\\Loment",
      addPath: true,
      registerFileTypes: true,
      installSkills: true,
      dryRun: false,
      uninstall: false,
      autoRun: false,
      autoClose: false,
      vscodeDetected: false,
      claudeDetected: false,
      codexDetected: false,
      existingInstall: false,
      freeSpaceMb: 0,
    },
    origMode: "local",
    remote: {
      loading: false,
      ok: false,
      tag: "",
      version: "",
      zipName: "",
      zipUrl: "",
      sumsUrl: "",
      sizeBytes: 0,
      error: "",
    },
    logs: [],
    lastSha: "",
    doneResult: null,
  };

  const $ = (id) => document.getElementById(id);

  function postHost(payload) {
    if (window.chrome && window.chrome.webview) {
      window.chrome.webview.postMessage(payload);
    }
  }

  function t(key) {
    return (I18N[state.lang] && I18N[state.lang][key]) || I18N.en[key] || key;
  }

  function applyI18n() {
    document.querySelectorAll("[data-i18n]").forEach((el) => {
      const k = el.getAttribute("data-i18n");
      const val = t(k);
      if (val.includes("<code>") || val.includes("&")) {
        el.innerHTML = val;
      } else {
        el.textContent = val;
      }
    });
    $("btn-lang").textContent = state.lang === "en" ? "EN" : "中文";
    updateSourceBanner();
    updateConfigureModeUI();
    updateFooter();
    updatePrefixMeta();
  }

  function formatSize(bytes) {
    if (!bytes) return "";
    const mb = bytes / (1024 * 1024);
    return mb >= 1 ? `${mb.toFixed(1)} MB` : `${Math.round(bytes / 1024)} KB`;
  }

  function formatFreeSpace(mb) {
    if (!mb) return "--";
    return mb >= 1024 ? `${(mb / 1024).toFixed(1)} GB` : `${mb} MB`;
  }

  function updateSourceBanner() {
    const pill = $("source-pill");
    const dot = $("source-dot");
    const label = $("source-label");
    const sbTitle = $("sb-title");
    const sbSub = $("sb-sub");
    const retryBtn = $("btn-retry-remote");
    const demoBtn = $("btn-toggle-demo");

    dot.className = "source-dot";
    pill.classList.remove("is-dashed");
    retryBtn.classList.add("hidden");

    if (state.config.mode === "demo") {
      dot.classList.add("is-demo");
      pill.classList.add("is-dashed");
      label.textContent = t("demoPill");
      sbTitle.textContent = t("sbDemoTitle");
      sbSub.textContent = t("sbDemoSub");
      demoBtn.textContent = state.origMode === "demo" ? t("previewBtn") : t("exitPreviewBtn");
      demoBtn.classList.toggle("hidden", state.origMode === "demo");
    } else if (state.config.mode === "local") {
      label.textContent = t("localPill");
      sbTitle.textContent = t("sbLocalTitle");
      sbSub.textContent = state.config.payloadZip
        ? `payload.zip · ${t("sbLocalSub")}`
        : t("sbLocalSub");
      demoBtn.textContent = t("previewBtn");
      demoBtn.classList.remove("hidden");
    } else {
      dot.classList.add(state.remote.error ? "is-err" : "is-remote");
      pill.classList.add("is-dashed");
      label.textContent = state.remote.ok
        ? `${t("remotePill")} · ${state.remote.tag}`
        : t("remotePill");
      demoBtn.textContent = t("previewBtn");
      demoBtn.classList.remove("hidden");

      if (state.remote.loading) {
        sbTitle.textContent = t("sbRemoteLoading");
        sbSub.textContent = "github.com/Loment-Lang/Loment";
      } else if (state.remote.ok) {
        sbTitle.textContent = `${t("sbRemoteReady")} (${state.remote.tag})`;
        sbSub.textContent = `${state.remote.zipName}${
          state.remote.sizeBytes ? " · " + formatSize(state.remote.sizeBytes) : ""
        }`;
      } else {
        sbTitle.textContent = t("sbRemoteErr");
        sbSub.textContent = state.remote.error || "Switch to Preview Flow or place beside install.ps1.";
        retryBtn.classList.remove("hidden");
      }
    }
  }

  function updatePrefixMeta() {
    $("meta-space").textContent = `${t("freeSpace")} ${formatFreeSpace(state.config.freeSpaceMb)}`;
    $("meta-existing").classList.toggle("hidden", !state.config.existingInstall);
  }

  function updateConfigureModeUI() {
    const isUn = state.config.uninstall;
    $("cfg-headline").textContent = isUn ? t("h1Uninstall") : t("h1Configure");
    const btn = $("btn-mode-uninstall");
    btn.textContent = isUn ? t("switchInstall") : t("switchUninstall");
    btn.classList.toggle("is-active", isUn);
    $("toggles-list").style.opacity = isUn ? "0.62" : "1";
  }

  function setStep(nextStep) {
    state.step = nextStep;
    document.querySelectorAll(".view").forEach((v, idx) => {
      v.classList.toggle("is-active", idx + 1 === nextStep);
    });
    document.querySelectorAll(".step").forEach((el) => {
      const s = Number(el.getAttribute("data-step"));
      el.classList.toggle("is-active", s === nextStep);
      el.classList.toggle("is-done", s < nextStep);
      el.disabled = state.busy || s > 2 || nextStep >= 3;
    });
    const fillPct = ((nextStep - 1) / 3) * 100;
    $("stepper-fill").style.height = `${fillPct}%`;
    updateFooter();
  }

  function updateFooter() {
    const btnBack = $("btn-back");
    const btnCancel = $("btn-cancel");
    const btnPrimary = $("btn-primary");
    const primaryLabel = $("btn-primary-label");
    const arrow = btnPrimary.querySelector(".btn-arrow");
    const hint = $("foot-hint");

    btnPrimary.classList.remove("is-danger");
    btnPrimary.disabled = false;
    arrow.classList.remove("hidden");

    if (state.step === 1) {
      btnBack.classList.add("hidden");
      hint.classList.remove("hidden");
      btnCancel.classList.remove("hidden");
      primaryLabel.textContent = t("continueBtn");
    } else if (state.step === 2) {
      btnBack.classList.remove("hidden");
      hint.classList.add("hidden");
      btnCancel.classList.remove("hidden");
      if (state.config.uninstall) {
        primaryLabel.textContent = t("uninstallBtn");
        btnPrimary.classList.add("is-danger");
      } else if (state.config.dryRun) {
        primaryLabel.textContent = t("dryRunBtn");
      } else {
        primaryLabel.textContent = t("installBtn");
      }
      if (state.config.mode === "remote" && !state.config.uninstall && !state.remote.ok) {
        btnPrimary.disabled = true;
      }
    } else if (state.step === 3) {
      btnBack.classList.add("hidden");
      hint.classList.remove("hidden");
      hint.textContent = state.config.mode === "demo" ? t("demoPill") : "install.ps1";
      btnCancel.classList.add("hidden");
      btnPrimary.disabled = true;
      arrow.classList.add("hidden");
      primaryLabel.textContent = state.config.uninstall ? t("h1Uninstalling") : t("h1Installing");
    } else if (state.step === 4) {
      const ok = state.doneResult ? state.doneResult.ok : true;
      btnBack.classList.toggle("hidden", ok);
      hint.classList.toggle("hidden", !ok);
      hint.textContent = state.config.display;
      btnCancel.classList.add("hidden");
      arrow.classList.add("hidden");
      primaryLabel.textContent = ok ? t("finishBtn") : t("retryBtn");
    }
  }

  function resetPipeline() {
    state.logs = [];
    state.lastSha = "";
    $("console-body").innerHTML = "";
    $("live-sha").classList.add("hidden");
    $("live-sha").textContent = "";
    $("progress-fill").style.width = "6%";
    $("pct-readout").textContent = "0%";
    $("install-status-title").textContent = state.config.uninstall
      ? t("h1Uninstalling")
      : t("h1Installing");
    document.querySelectorAll(".pstep").forEach((el) => {
      el.classList.remove("is-running", "is-done");
    });
  }

  function appendLog(line, level) {
    state.logs.push(line);
    const body = $("console-body");
    const div = document.createElement("div");
    div.className = `log-line log-${level || "info"}`;
    div.textContent = line;
    body.appendChild(div);
    body.scrollTop = body.scrollHeight;
  }

  function updatePipelineStage(stage, percent, status, sha256) {
    $("progress-fill").style.width = `${Math.max(4, Math.min(100, percent))}%`;
    $("pct-readout").textContent = `${percent}%`;
    if (!state.config.uninstall && stage >= 1 && stage <= 6) {
      $("install-status-title").textContent = t(`s${stage}`);
    } else if (status) {
      $("install-status-title").textContent = status;
    }
    if (sha256) {
      state.lastSha = sha256;
      $("live-sha").textContent = `SHA-256 ${sha256.slice(0, 14)}…`;
      $("live-sha").classList.remove("hidden");
    }
    document.querySelectorAll(".pstep").forEach((el) => {
      const p = Number(el.getAttribute("data-p"));
      el.classList.remove("is-running", "is-done");
      if (p < stage || (percent >= 100 && p <= stage)) {
        el.classList.add("is-done");
      } else if (p === stage) {
        el.classList.add("is-running");
      }
    });
  }

  function startInstall() {
    state.busy = true;
    state.config.prefix = $("input-prefix").value.trim() || state.config.prefix;
    state.config.addPath = $("opt-path").checked;
    state.config.registerFileTypes = $("opt-types").checked;
    state.config.installSkills = $("opt-skill").checked;
    state.config.dryRun = $("opt-dryrun").checked;

    resetPipeline();
    setStep(3);

    postHost({
      cmd: "startInstall",
      request: {
        mode: state.config.mode,
        installPs1: state.config.installPs1,
        payloadZip: state.config.payloadZip,
        prefix: state.config.prefix,
        addPath: state.config.addPath,
        registerFileTypes: state.config.registerFileTypes,
        installSkills: state.config.installSkills,
        dryRun: state.config.dryRun,
        uninstall: state.config.uninstall,
        remoteTag: state.remote.tag || null,
        remoteZipUrl: state.remote.zipUrl || null,
        remoteSumsUrl: state.remote.sumsUrl || null,
      },
    });
  }

  function showReceipt(res) {
    state.busy = false;
    state.doneResult = res;
    setStep(4);

    const ok = !!res.ok;
    $("seal-svg-ok").classList.toggle("hidden", !ok);
    $("seal-svg-err").classList.toggle("hidden", ok);

    if (ok) {
      if (res.uninstall) {
        $("receipt-title").textContent =
          state.lang === "zh"
            ? `${state.config.display} 已卸载`
            : `${state.config.display} has been removed.`;
        $("receipt-sub").textContent =
          state.lang === "zh"
            ? "工具链目录、PATH 与文件关联均已安全清理。"
            : "Toolchain directory, PATH entry, and file associations were cleaned up.";
      } else if (res.dryRun) {
        $("receipt-title").textContent =
          state.lang === "zh" ? "演练计划已完成" : "Dry-run plan complete.";
        $("receipt-sub").textContent =
          state.lang === "zh"
            ? "未修改任何系统文件或注册表项。"
            : "No files or registry keys were modified.";
      } else {
        $("receipt-title").textContent =
          state.lang === "zh"
            ? `${state.config.display} 已安装完成`
            : `${state.config.display} is installed.`;
        $("receipt-sub").textContent =
          state.lang === "zh"
            ? "所有原生二进制均已通过 SHA-256 校验，新开终端即可使用。"
            : "Native toolchain verified and ready in any new terminal.";
      }
    } else {
      $("receipt-title").textContent =
        state.lang === "zh"
          ? `安装未完成（退出码 ${res.exitCode}）`
          : `Install failed (exit ${res.exitCode}).`;
      $("receipt-sub").textContent =
        state.lang === "zh"
          ? "未留下半成品状态——请查看下方诊断信息。"
          : "Nothing was left half-written — review the diagnostic detail below.";
    }

    $("rt-prefix").textContent = res.prefix || state.config.prefix;
    const sha = res.sha256 || state.lastSha || "";
    $("rt-sha-row").classList.toggle("hidden", !sha);
    if (sha) {
      $("rt-sha").textContent = `${sha.slice(0, 20)}…${sha.slice(-10)}`;
      $("rt-sha").title = sha;
    }

    const hasWarn = ok && res.warnings && res.warnings.length > 0;
    $("receipt-warn").classList.toggle("hidden", !hasWarn);
    if (hasWarn) {
      $("receipt-warn-text").textContent = res.warnings.join(" ");
    }

    $("receipt-err").classList.toggle("hidden", ok);
    if (!ok) {
      $("receipt-err-code").textContent = `Exit ${res.exitCode}`;
      $("receipt-err-text").textContent = res.errorSummary || "Unknown error.";
    }

    const showQuick = ok && !res.uninstall && !res.dryRun;
    $("quickstart-box").classList.toggle("hidden", !showQuick);
    $("btn-open-term").classList.toggle("hidden", !showQuick);
    $("btn-open-dir").classList.toggle("hidden", !showQuick);
    $("btn-open-book").classList.toggle("hidden", !ok);
    $("btn-copy-log").classList.toggle("hidden", ok);

    if (state.config.autoClose) {
      setTimeout(() => postHost({ cmd: "close" }), 350);
    }
  }

  function applyInit(cfg, shotPage) {
    state.config = Object.assign(state.config, cfg);
    state.origMode = state.config.mode;
    if (state.config.mode === "remote") {
      state.remote.loading = true;
    }

    $("splash-ver").textContent = state.config.version || "0.1.6";
    $("rail-version").textContent = `v${state.config.version || "0.1.6"}`;
    $("input-prefix").value = state.config.prefix;
    $("opt-path").checked = !!state.config.addPath;
    $("opt-types").checked = !!state.config.registerFileTypes;
    $("opt-skill").checked = !!state.config.installSkills;
    $("opt-dryrun").checked = !!state.config.dryRun;

    const vsPill = $("pill-vscode");
    if (state.config.vscodeDetected) {
      vsPill.textContent = "VS Code ✓";
      vsPill.classList.add("is-hit");
    } else {
      vsPill.textContent = "VS Code";
      vsPill.classList.remove("is-hit");
    }

    const agPill = $("pill-agents");
    const hits = [];
    if (state.config.claudeDetected) hits.push("Claude");
    if (state.config.codexDetected) hits.push("Codex");
    if (hits.length) {
      agPill.textContent = `${hits.join(" + ")} ✓`;
      agPill.classList.add("is-hit");
    }

    applyI18n();

    // Automated screenshot capture support (--screenshot + --shot-page)
    if (shotPage) {
      $("splash").classList.add("is-gone");
      if (shotPage === "splash") {
        $("splash").classList.remove("is-gone");
      } else if (shotPage === "1" || shotPage === "overview") {
        setStep(1);
      } else if (shotPage === "2" || shotPage === "configure") {
        setStep(2);
      } else if (shotPage === "3" || shotPage === "install") {
        resetPipeline();
        setStep(3);
        updatePipelineStage(
          4,
          72,
          "Running native smoke test",
          "8f4c19a2e7b53d10c4a8092fe3d11b7a91e4c05283d66b91f0a2c7e5d381b40e"
        );
        appendLog("Loment 0.1.6 (0.1.6)", "info");
        appendLog("[1/6] SHA256SUMS verified (249 sealed artifacts)", "step");
        appendLog("[1a/6] SHA256SUMS digest: 8f4c19a2e7b53d10c4a8092fe3d11b7a...", "ok");
        appendLog("[2/6] toolchain -> C:\\Users\\User\\AppData\\Local\\Loment\\bin", "step");
        appendLog("[3/6] user PATH += C:\\Users\\User\\AppData\\Local\\Loment\\bin", "step");
        appendLog("[3a/6] no other loment/lompi earlier on PATH", "ok");
        appendLog("[5/6] smoke test ok (version + compile user_hello.lomt)", "step");
      } else if (shotPage === "4" || shotPage === "receipt") {
        showReceipt({
          ok: true,
          exitCode: 0,
          uninstall: false,
          dryRun: false,
          prefix: state.config.prefix,
          sha256: "8f4c19a2e7b53d10c4a8092fe3d11b7a91e4c05283d66b91f0a2c7e5d381b40e",
          warnings: [],
          errorSummary: "",
        });
      }
      setTimeout(() => postHost({ cmd: "requestScreenshot" }), 520);
      return;
    }

    // Normal editorial splash dissolve -> Stage 01 (or AutoRun straight into install)
    const splashDelay = state.config.autoRun ? 260 : 980;
    setTimeout(() => {
      $("splash").classList.add("is-gone");
      if (state.config.autoRun) {
        setTimeout(() => startInstall(), 220);
      }
    }, splashDelay);
  }

  // ---- Wire Events ---------------------------------------------------------

  document.querySelectorAll("[data-drag]").forEach((el) => {
    el.addEventListener("mousedown", (e) => {
      if (e.button !== 0) return;
      if (e.target.closest("button, input, a, label")) return;
      postHost({ cmd: "dragWindow" });
    });
  });

  $("splash").addEventListener("click", () => {
    $("splash").classList.add("is-gone");
  });

  $("btn-min").addEventListener("click", () => postHost({ cmd: "minimize" }));
  $("btn-close").addEventListener("click", () => postHost({ cmd: "close" }));
  $("btn-cancel").addEventListener("click", () => postHost({ cmd: "close" }));

  $("btn-lang").addEventListener("click", () => {
    state.lang = state.lang === "en" ? "zh" : "en";
    applyI18n();
  });

  document.querySelectorAll(".step").forEach((el) => {
    el.addEventListener("click", () => {
      if (el.disabled || state.busy) return;
      const target = Number(el.getAttribute("data-step"));
      if (target <= 2) setStep(target);
    });
  });

  $("btn-toggle-demo").addEventListener("click", () => {
    if (state.config.mode === "demo") {
      state.config.mode = state.origMode;
    } else {
      state.config.mode = "demo";
    }
    updateSourceBanner();
    updateFooter();
  });

  $("btn-retry-remote").addEventListener("click", () => {
    state.remote.loading = true;
    state.remote.error = "";
    updateSourceBanner();
    postHost({ cmd: "fetchRemote" });
  });

  $("btn-browse").addEventListener("click", () => {
    postHost({ cmd: "pickFolder", current: $("input-prefix").value.trim() });
  });

  let probeTimer = null;
  $("input-prefix").addEventListener("input", () => {
    clearTimeout(probeTimer);
    probeTimer = setTimeout(() => {
      const p = $("input-prefix").value.trim();
      if (p) postHost({ cmd: "probePrefix", prefix: p });
    }, 280);
  });

  $("opt-dryrun").addEventListener("change", () => {
    state.config.dryRun = $("opt-dryrun").checked;
    updateFooter();
  });

  $("btn-mode-uninstall").addEventListener("click", () => {
    state.config.uninstall = !state.config.uninstall;
    updateConfigureModeUI();
    updateFooter();
  });

  $("btn-back").addEventListener("click", () => {
    if (state.step === 2) setStep(1);
    else if (state.step === 4) setStep(2);
  });

  $("btn-primary").addEventListener("click", () => {
    if (state.step === 1) {
      setStep(2);
    } else if (state.step === 2) {
      startInstall();
    } else if (state.step === 4) {
      if (state.doneResult && !state.doneResult.ok) {
        startInstall();
      } else {
        postHost({ cmd: "close" });
      }
    }
  });

  function copyWithFeedback(text, btn, origKey) {
    if (!text) return;
    navigator.clipboard.writeText(text).catch(() => {});
    btn.textContent = t("copiedBtn");
    setTimeout(() => {
      btn.textContent = t(origKey);
    }, 1400);
  }

  $("btn-copy-sha").addEventListener("click", () => {
    const sha = (state.doneResult && state.doneResult.sha256) || state.lastSha;
    copyWithFeedback(sha, $("btn-copy-sha"), "copyBtn");
  });

  $("btn-copy-cmd").addEventListener("click", () => {
    copyWithFeedback("loment version && loment example tour", $("btn-copy-cmd"), "copyCmdBtn");
  });

  $("btn-copy-log").addEventListener("click", () => {
    copyWithFeedback(state.logs.join("\n"), $("btn-copy-log"), "copyLogBtn");
  });

  $("btn-open-term").addEventListener("click", () => {
    postHost({ cmd: "openTerminal", prefix: state.config.prefix });
  });

  $("btn-open-dir").addEventListener("click", () => {
    postHost({ cmd: "openFolder", path: state.config.prefix });
  });

  $("btn-open-book").addEventListener("click", () => {
    postHost({
      cmd: "openUrl",
      url: "https://loment-lang.github.io/Loment/usage/src/00-introduction.html",
    });
  });

  // ---- Host Message Listener -----------------------------------------------

  if (window.chrome && window.chrome.webview) {
    window.chrome.webview.addEventListener("message", (event) => {
      const msg = event.data;
      if (!msg || !msg.type) return;

      switch (msg.type) {
        case "init":
          applyInit(msg.config || {}, msg.shotPage || null);
          break;
        case "remoteRelease":
          state.remote.loading = false;
          state.remote.ok = !!msg.ok;
          state.remote.tag = msg.tag || "";
          state.remote.version = msg.version || "";
          state.remote.zipName = msg.zipName || "";
          state.remote.zipUrl = msg.zipUrl || "";
          state.remote.sumsUrl = msg.sumsUrl || "";
          state.remote.sizeBytes = msg.sizeBytes || 0;
          state.remote.error = msg.error || "";
          if (msg.ok && msg.version) {
            $("rail-version").textContent = `v${msg.version}`;
          }
          updateSourceBanner();
          updateFooter();
          break;
        case "prefixInfo":
          state.config.prefix = msg.prefix;
          state.config.freeSpaceMb = msg.freeSpaceMb || 0;
          state.config.existingInstall = !!msg.existingInstall;
          $("input-prefix").value = msg.prefix;
          updatePrefixMeta();
          break;
        case "installLog":
          appendLog(msg.line, msg.level);
          break;
        case "installProgress":
          updatePipelineStage(msg.stage, msg.percent, msg.status, msg.sha256);
          break;
        case "installDone":
          showReceipt(msg);
          break;
      }
    });
    postHost({ cmd: "ready" });
  } else {
    // Standalone browser preview fallback
    applyInit(state.config, null);
  }
})();
