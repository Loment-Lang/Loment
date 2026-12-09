//! Installer execution engine, remote GitHub release fetcher, and native Win32 helpers.
//!
//! Security contract (matching Loment-DEV #422 / #423 / #424):
//! - Always invokes Windows PowerShell by absolute System32 path (`%SystemRoot%\System32\...`).
//! - Never rewrites local installation/verification logic: drives `install.ps1` directly and
//!   captures BOTH normal output streams and terminating exceptions into a GUID-named log file.
//! - In remote mode, downloads the official release archive from `Loment-Lang/Loment`, checks
//!   its SHA-256 against the release `SHA256SUMS`, and delegates to the release's own `install.ps1`.

use crate::config::get_free_space_mb;
use crate::webview::to_wide;
use serde::{Deserialize, Serialize};
use std::env;
use std::fs;
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use windows::Win32::Foundation::{HWND, LPARAM, WPARAM};
use windows::Win32::System::Com::{
    CoCreateInstance, CoTaskMemFree, CLSCTX_INPROC_SERVER,
};
use windows::Win32::UI::Shell::{
    FileOpenDialog, IFileOpenDialog, IShellItem, SHCreateItemFromParsingName, ShellExecuteW,
    FOS_FORCEFILESYSTEM, FOS_PICKFOLDERS, SIGDN_FILESYSPATH,
};
use windows::Win32::UI::WindowsAndMessaging::{PostMessageW, SW_SHOWNORMAL, WM_APP};
use windows_core::PCWSTR;

pub const WM_APP_IPC_EVENT: u32 = WM_APP + 101;
const CREATE_NO_WINDOW: u32 = 0x08000000;

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct InstallRequest {
    pub mode: String, // "local" | "remote" | "demo"
    pub install_ps1: String,
    pub payload_zip: String,
    pub prefix: String,
    pub add_path: bool,
    pub register_file_types: bool,
    pub install_skills: bool,
    pub dry_run: bool,
    pub uninstall: bool,
    pub remote_tag: Option<String>,
    pub remote_zip_url: Option<String>,
    pub remote_sums_url: Option<String>,
}

#[derive(Debug, Serialize)]
#[serde(tag = "type", rename_all = "camelCase")]
pub enum HostEvent {
    #[serde(rename_all = "camelCase")]
    RemoteRelease {
        ok: bool,
        tag: String,
        version: String,
        zip_name: String,
        zip_url: String,
        sums_url: String,
        published_at: String,
        size_bytes: u64,
        error: String,
    },
    #[serde(rename_all = "camelCase")]
    InstallLog {
        line: String,
        level: String, // "info" | "step" | "ok" | "warn" | "error"
    },
    #[serde(rename_all = "camelCase")]
    InstallProgress {
        stage: u8,     // 0..=6
        percent: u8,   // 0..=100
        status: String,
        sha256: Option<String>,
        warning: Option<String>,
    },
    #[serde(rename_all = "camelCase")]
    InstallDone {
        ok: bool,
        exit_code: i32,
        uninstall: bool,
        dry_run: bool,
        prefix: String,
        sha256: String,
        warnings: Vec<String>,
        error_summary: String,
    },
    #[serde(rename_all = "camelCase")]
    PrefixInfo {
        prefix: String,
        free_space_mb: u64,
        existing_install: bool,
    },
}

pub struct EventBus {
    hwnd: isize,
    queue: Arc<Mutex<Vec<String>>>,
}

impl EventBus {
    pub fn new(hwnd: HWND, queue: Arc<Mutex<Vec<String>>>) -> Self {
        Self {
            hwnd: hwnd.0 as isize,
            queue,
        }
    }

    pub fn emit(&self, event: &HostEvent) {
        if let Ok(json) = serde_json::to_string(event) {
            if let Ok(mut q) = self.queue.lock() {
                q.push(json);
            }
            unsafe {
                let _ = PostMessageW(
                    Some(HWND(self.hwnd as *mut _)),
                    WM_APP_IPC_EVENT,
                    WPARAM(0),
                    LPARAM(0),
                );
            }
        }
    }
}

fn system_powershell_exe() -> Result<PathBuf, String> {
    let sysroot = env::var("SystemRoot").unwrap_or_else(|_| r"C:\Windows".to_string());
    let ps = PathBuf::from(sysroot).join(r"System32\WindowsPowerShell\v1.0\powershell.exe");
    if ps.is_file() {
        Ok(ps)
    } else {
        Err(format!("Windows PowerShell not found at {}", ps.display()))
    }
}

fn unique_token() -> String {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    format!("{:x}-{:x}", std::process::id(), nanos)
}

fn ps_quote(val: &str) -> String {
    format!("'{}'", val.replace('\'', "''"))
}

fn classify_line(line: &str) -> (&'static str, Option<u8>, Option<u8>, Option<String>, Option<String>, Option<String>) {
    let t = line.trim();
    if t.starts_with("[1/6]") {
        return ("step", Some(1), Some(18), Some("SHA256SUMS verified".into()), None, None);
    }
    if let Some(rest) = t.strip_prefix("[1a/6] SHA256SUMS digest:") {
        let digest = rest.trim().to_string();
        return ("ok", Some(1), Some(24), Some("Manifest digest recorded".into()), Some(digest), None);
    }
    if t.starts_with("[1b/6]") {
        return ("ok", Some(1), Some(28), Some("Detached signature verified".into()), None, None);
    }
    if t.starts_with("[2/6]") {
        return ("step", Some(2), Some(46), Some("Native PE toolchain deployed".into()), None, None);
    }
    if t.starts_with("[3/6]") {
        return ("step", Some(3), Some(60), Some("User PATH configured".into()), None, None);
    }
    if t.starts_with("[3a/6] WARNING:") {
        return ("warn", Some(3), Some(64), Some("Shadowed binary detected on PATH".into()), None, Some(t.to_string()));
    }
    if t.starts_with("[3a/6]") {
        return ("ok", Some(3), Some(66), Some("PATH precedence clean".into()), None, None);
    }
    if t.starts_with("[5/6]") {
        return ("step", Some(4), Some(78), Some("Native smoke test passed".into()), None, None);
    }
    if t.starts_with("[5a/6]") {
        return ("step", Some(5), Some(86), Some("lompi standard library populated".into()), None, None);
    }
    if t.starts_with("[5b/6]") {
        return ("step", Some(5), Some(92), Some("AI Agent Skill guides configured".into()), None, None);
    }
    if t.starts_with("[6/6]") {
        return ("step", Some(6), Some(98), Some("File type registration complete".into()), None, None);
    }
    if t.starts_with("installed.") || t == "uninstalled" {
        return ("ok", Some(6), Some(100), Some("Complete".into()), None, None);
    }
    if t.starts_with("WARNING:") {
        return ("warn", None, None, None, None, Some(t.to_string()));
    }
    if t.contains("MISMATCH:") || t.contains("failed:") || t.contains("Exception") || t.starts_with("error:") {
        return ("error", None, None, None, None, None);
    }
    ("info", None, None, None, None, None)
}

/// Fetches latest release metadata from `Loment-Lang/Loment` using System32 PowerShell
/// (so it respects Windows system TLS / proxy configuration cleanly).
pub fn spawn_fetch_remote_release(bus: EventBus) {
    thread::spawn(move || {
        let ps = match system_powershell_exe() {
            Ok(p) => p,
            Err(e) => {
                bus.emit(&HostEvent::RemoteRelease {
                    ok: false,
                    tag: String::new(),
                    version: String::new(),
                    zip_name: String::new(),
                    zip_url: String::new(),
                    sums_url: String::new(),
                    published_at: String::new(),
                    size_bytes: 0,
                    error: e,
                });
                return;
            }
        };

        let script = r#"
$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$headers = @{ 'User-Agent' = 'Lomentinstaller/0.1.6'; 'Accept' = 'application/vnd.github+json' }
$rel = Invoke-RestMethod -Uri 'https://api.github.com/repos/Loment-Lang/Loment/releases/latest' -Headers $headers -TimeoutSec 15
$zip = $rel.assets | Where-Object { $_.name -like '*windows-x64.zip' } | Select-Object -First 1
$sums = $rel.assets | Where-Object { $_.name -eq 'SHA256SUMS' } | Select-Object -First 1
$out = @{
    tag = [string]$rel.tag_name
    published_at = [string]$rel.published_at
    zip_name = if ($zip) { [string]$zip.name } else { '' }
    zip_url = if ($zip) { [string]$zip.browser_download_url } else { '' }
    size_bytes = if ($zip) { [int64]$zip.size } else { 0 }
    sums_url = if ($sums) { [string]$sums.browser_download_url } else { '' }
}
$out | ConvertTo-Json -Compress
"#;

        let output = Command::new(&ps)
            .args(["-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script])
            .creation_flags(CREATE_NO_WINDOW)
            .output();

        match output {
            Ok(out) if out.status.success() => {
                let raw = String::from_utf8_lossy(&out.stdout).trim().to_string();
                match serde_json::from_str::<serde_json::Value>(&raw) {
                    Ok(v) => {
                        let tag = v["tag"].as_str().unwrap_or("").to_string();
                        let version = tag.strip_prefix('v').unwrap_or(&tag).to_string();
                        let zip_name = v["zip_name"].as_str().unwrap_or("").to_string();
                        let zip_url = v["zip_url"].as_str().unwrap_or("").to_string();
                        let sums_url = v["sums_url"].as_str().unwrap_or("").to_string();
                        let published_at = v["published_at"].as_str().unwrap_or("").to_string();
                        let size_bytes = v["size_bytes"].as_u64().unwrap_or(0);
                        bus.emit(&HostEvent::RemoteRelease {
                            ok: !zip_url.is_empty(),
                            tag,
                            version,
                            zip_name,
                            zip_url: zip_url.clone(),
                            sums_url,
                            published_at,
                            size_bytes,
                            error: if zip_url.is_empty() {
                                "Latest release does not include a windows-x64.zip asset.".into()
                            } else {
                                String::new()
                            },
                        });
                    }
                    Err(e) => {
                        bus.emit(&HostEvent::RemoteRelease {
                            ok: false,
                            tag: String::new(),
                            version: String::new(),
                            zip_name: String::new(),
                            zip_url: String::new(),
                            sums_url: String::new(),
                            published_at: String::new(),
                            size_bytes: 0,
                            error: format!("Could not parse release metadata: {e}"),
                        });
                    }
                }
            }
            Ok(out) => {
                let err = String::from_utf8_lossy(&out.stderr).trim().to_string();
                bus.emit(&HostEvent::RemoteRelease {
                    ok: false,
                    tag: String::new(),
                    version: String::new(),
                    zip_name: String::new(),
                    zip_url: String::new(),
                    sums_url: String::new(),
                    published_at: String::new(),
                    size_bytes: 0,
                    error: if err.is_empty() {
                        "Unable to reach GitHub Releases.".into()
                    } else {
                        err.lines().next().unwrap_or("Network error").to_string()
                    },
                });
            }
            Err(e) => {
                bus.emit(&HostEvent::RemoteRelease {
                    ok: false,
                    tag: String::new(),
                    version: String::new(),
                    zip_name: String::new(),
                    zip_url: String::new(),
                    sums_url: String::new(),
                    published_at: String::new(),
                    size_bytes: 0,
                    error: format!("Failed to query remote release: {e}"),
                });
            }
        }
    });
}

pub fn spawn_install(req: InstallRequest, bus: EventBus, final_exit: Arc<Mutex<i32>>) {
    thread::spawn(move || {
        if req.mode == "demo" {
            run_demo_install(&req, &bus, &final_exit);
            return;
        }
        if req.mode == "remote" && !req.uninstall {
            run_remote_install(&req, &bus, &final_exit);
            return;
        }
        run_local_install(&req, &bus, &final_exit);
    });
}

fn run_demo_install(req: &InstallRequest, bus: &EventBus, final_exit: &Arc<Mutex<i32>>) {
    let digest = "8f4c19a2e7b53d10c4a8092fe3d11b7a91e4c05283d66b91f0a2c7e5d381b40e";
    let steps: Vec<(u8, u8, &str, Vec<(&str, String)>)> = if req.uninstall {
        vec![
            (1, 20, "Inspecting Loment installation", vec![("info", format!("Lomentinstaller Preview — Uninstall {}", req.prefix))]),
            (3, 55, "Reclaiming lompi store & user PATH", vec![("step", "[--] removed bundled std/host packages from lompi store".into())]),
            (5, 80, "Removing file associations & agent skills", vec![("step", "[--] .lomt/.lom/.lomp registration removed".into())]),
            (6, 100, "Uninstalled cleanly", vec![("ok", "uninstalled".into())]),
        ]
    } else {
        vec![
            (
                1,
                22,
                "Verifying SHA256SUMS manifest",
                vec![
                    ("info", format!("Loment 0.1.6 (0.1.6) — Preview Mode")),
                    ("info", format!("  prefix:  {}", req.prefix)),
                    ("step", "[1/6] SHA256SUMS verified (249 sealed artifacts)".into()),
                    ("ok", format!("[1a/6] SHA256SUMS digest: {}", digest)),
                ],
            ),
            (
                2,
                46,
                "Deploying native PE toolchain",
                vec![
                    ("step", format!("[2/6] toolchain -> {}\\bin (11 native PE executables + hot-update slots)", req.prefix)),
                ],
            ),
            (
                3,
                64,
                "Configuring User PATH",
                vec![
                    ("step", if req.add_path { format!("[3/6] user PATH += {}\\bin", req.prefix) } else { "[3/6] PATH unchanged (-NoPath)".into() }),
                    ("ok", "[3a/6] no other loment/lompi earlier on PATH".into()),
                ],
            ),
            (
                4,
                78,
                "Running native smoke test",
                vec![
                    ("step", "[5/6] smoke test ok (version + compile user_hello.lomt -> PE)".into()),
                ],
            ),
            (
                5,
                91,
                "Populating lompi store & AI Agent skills",
                vec![
                    ("step", "[5a/6] lompi store (std + host + domain packages, 217 files) synced".into()),
                    ("step", if req.install_skills { "[5b/6] agent skill -> claude, codex (+ LOMENT_SKILL)".into() } else { "[5b/6] agent skill not installed (-NoSkill)".into() }),
                ],
            ),
            (
                6,
                100,
                "Registering .lomt / .lom / .lomp file types",
                vec![
                    ("step", if req.register_file_types { "[6/6] .lomt/.lom/.lomp registered (HKCU, no admin)".into() } else { "[6/6] file type registration skipped (-NoFileType)".into() }),
                    ("ok", "installed. Try:  loment version".into()),
                ],
            ),
        ]
    };

    for (stage, pct, status, lines) in steps {
        bus.emit(&HostEvent::InstallProgress {
            stage,
            percent: pct,
            status: status.to_string(),
            sha256: if stage == 1 && !req.uninstall {
                Some(digest.to_string())
            } else {
                None
            },
            warning: None,
        });
        for (lvl, line) in lines {
            bus.emit(&HostEvent::InstallLog {
                line,
                level: lvl.to_string(),
            });
            thread::sleep(Duration::from_millis(160));
        }
        thread::sleep(Duration::from_millis(260));
    }

    if let Ok(mut ec) = final_exit.lock() {
        *ec = 0;
    }
    bus.emit(&HostEvent::InstallDone {
        ok: true,
        exit_code: 0,
        uninstall: req.uninstall,
        dry_run: req.dry_run,
        prefix: req.prefix.clone(),
        sha256: if req.uninstall { String::new() } else { digest.to_string() },
        warnings: vec![],
        error_summary: String::new(),
    });
}

fn run_remote_install(req: &InstallRequest, bus: &EventBus, final_exit: &Arc<Mutex<i32>>) {
    let ps = match system_powershell_exe() {
        Ok(p) => p,
        Err(e) => {
            emit_failure(req, bus, final_exit, 1, &e, vec![]);
            return;
        }
    };

    let zip_url = match &req.remote_zip_url {
        Some(u) if !u.is_empty() => u.clone(),
        _ => {
            emit_failure(
                req,
                bus,
                final_exit,
                1,
                "No remote release URL available. Check network connectivity or place Lomentinstaller.exe next to install.ps1.",
                vec![],
            );
            return;
        }
    };

    let work_dir = env::temp_dir().join(format!("loment-remote-{}", unique_token()));
    if let Err(e) = fs::create_dir_all(&work_dir) {
        emit_failure(req, bus, final_exit, 1, &format!("Cannot create temp directory: {e}"), vec![]);
        return;
    }

    let zip_path = work_dir.join("payload.zip");
    let sums_path = work_dir.join("SHA256SUMS");
    let ps1_path = work_dir.join("install.ps1");

    bus.emit(&HostEvent::InstallProgress {
        stage: 1,
        percent: 8,
        status: "Downloading official release package from GitHub...".into(),
        sha256: None,
        warning: None,
    });
    bus.emit(&HostEvent::InstallLog {
        line: format!(
            "Fetching remote release {}: {}",
            req.remote_tag.as_deref().unwrap_or("latest"),
            zip_url
        ),
        level: "info".into(),
    });

    let sums_url = req.remote_sums_url.clone().unwrap_or_default();
    let dl_script = format!(
        r#"
$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$hdr = @{{ 'User-Agent' = 'Lomentinstaller/0.1.6' }}
Invoke-WebRequest -Uri {zip_url} -OutFile {zip_path} -Headers $hdr -UseBasicParsing
if ({sums_url} -ne '') {{
    Invoke-WebRequest -Uri {sums_url} -OutFile {sums_path} -Headers $hdr -UseBasicParsing
    $got = (Get-FileHash -LiteralPath {zip_path} -Algorithm SHA256).Hash.ToLower()
    $matched = $false
    foreach ($ln in Get-Content -LiteralPath {sums_path}) {{
        if ($ln -match '^([0-9a-f]{{64}})\s+(.+)$' -and $Matches[2] -like '*windows-x64.zip') {{
            if ($Matches[1].ToLower() -ne $got) {{ throw "Remote archive SHA256 mismatch! expected $($Matches[1]) got $got" }}
            $matched = $true
        }}
    }}
    if ($matched) {{ Write-Host "[remote] release archive SHA-256 verified: $got" }}
}}
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zf = [IO.Compression.ZipFile]::OpenRead({zip_path})
try {{
    $entry = $zf.Entries | Where-Object {{ $_.Name -eq 'install.ps1' }} | Select-Object -First 1
    if (-not $entry) {{ throw "install.ps1 not found inside remote release archive" }}
    [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, {ps1_path}, $true)
}} finally {{ $zf.Dispose() }}
"#,
        zip_url = ps_quote(&zip_url),
        zip_path = ps_quote(&zip_path.to_string_lossy()),
        sums_url = ps_quote(&sums_url),
        sums_path = ps_quote(&sums_path.to_string_lossy()),
        ps1_path = ps_quote(&ps1_path.to_string_lossy()),
    );

    let out = Command::new(&ps)
        .args(["-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", &dl_script])
        .creation_flags(CREATE_NO_WINDOW)
        .output();

    match out {
        Ok(o) if o.status.success() && ps1_path.is_file() => {
            for ln in String::from_utf8_lossy(&o.stdout).lines() {
                if !ln.trim().is_empty() {
                    bus.emit(&HostEvent::InstallLog {
                        line: ln.to_string(),
                        level: "ok".into(),
                    });
                }
            }
            let local_req = InstallRequest {
                mode: "local".into(),
                install_ps1: ps1_path.to_string_lossy().to_string(),
                payload_zip: zip_path.to_string_lossy().to_string(),
                prefix: req.prefix.clone(),
                add_path: req.add_path,
                register_file_types: req.register_file_types,
                install_skills: req.install_skills,
                dry_run: req.dry_run,
                uninstall: req.uninstall,
                remote_tag: None,
                remote_zip_url: None,
                remote_sums_url: None,
            };
            run_local_install(&local_req, bus, final_exit);
            let _ = fs::remove_dir_all(&work_dir);
        }
        Ok(o) => {
            let err = format!(
                "{}\n{}",
                String::from_utf8_lossy(&o.stdout),
                String::from_utf8_lossy(&o.stderr)
            );
            let summary = err
                .lines()
                .find(|l| !l.trim().is_empty())
                .unwrap_or("Download failed")
                .trim()
                .to_string();
            for ln in err.lines().filter(|l| !l.trim().is_empty()) {
                bus.emit(&HostEvent::InstallLog {
                    line: ln.to_string(),
                    level: "error".into(),
                });
            }
            let _ = fs::remove_dir_all(&work_dir);
            emit_failure(req, bus, final_exit, 1, &summary, vec![]);
        }
        Err(e) => {
            let _ = fs::remove_dir_all(&work_dir);
            emit_failure(req, bus, final_exit, 1, &format!("Download failed: {e}"), vec![]);
        }
    }
}

fn run_local_install(req: &InstallRequest, bus: &EventBus, final_exit: &Arc<Mutex<i32>>) {
    let ps = match system_powershell_exe() {
        Ok(p) => p,
        Err(e) => {
            emit_failure(req, bus, final_exit, 1, &e, vec![]);
            return;
        }
    };

    if req.install_ps1.is_empty() || !Path::new(&req.install_ps1).is_file() {
        emit_failure(
            req,
            bus,
            final_exit,
            1,
            &format!("install.ps1 not found at '{}'", req.install_ps1),
            vec![],
        );
        return;
    }

    let log_file = env::temp_dir().join(format!("loment-setup-{}.log", unique_token()));
    let _ = fs::remove_file(&log_file);

    let mut parts: Vec<String> = vec!["-Prefix".into(), ps_quote(&req.prefix)];
    if !req.add_path {
        parts.push("-NoPath".into());
    }
    if !req.register_file_types {
        parts.push("-NoFileType".into());
    }
    if !req.install_skills {
        parts.push("-NoSkill".into());
    }
    if !req.payload_zip.is_empty() {
        parts.push("-PayloadZip".into());
        parts.push(ps_quote(&req.payload_zip));
    }
    if req.dry_run {
        parts.push("-DryRun".into());
    }
    if req.uninstall {
        parts.push("-Uninstall".into());
    }

    // Exact same terminating-error capture contract as Loment-DEV (#1132):
    // `*>` misses terminating throws, so the catch block writes the exception into the same log.
    let inner = format!(
        "try {{ & {} {} *> {} }} catch {{ ($_ | Out-String) | Out-File -LiteralPath {} -Append; exit 1 }}",
        ps_quote(&req.install_ps1),
        parts.join(" "),
        ps_quote(&log_file.to_string_lossy()),
        ps_quote(&log_file.to_string_lossy()),
    );

    bus.emit(&HostEvent::InstallProgress {
        stage: 1,
        percent: 10,
        status: if req.uninstall {
            "Removing Loment installation...".into()
        } else {
            "Verifying package integrity...".into()
        },
        sha256: None,
        warning: None,
    });

    let mut child = match Command::new(&ps)
        .args(["-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", &inner])
        .creation_flags(CREATE_NO_WINDOW)
        .spawn()
    {
        Ok(c) => c,
        Err(e) => {
            emit_failure(req, bus, final_exit, 1, &format!("Failed to launch PowerShell: {e}"), vec![]);
            return;
        }
    };

    let mut seen_lines: usize = 0;
    let mut sha256_digest = String::new();
    let mut warnings: Vec<String> = Vec::new();
    let mut last_error_line = String::new();

    loop {
        let exited = match child.try_wait() {
            Ok(Some(status)) => Some(status.code().unwrap_or(1)),
            Ok(None) => None,
            Err(_) => Some(1),
        };

        if let Ok(raw_bytes) = fs::read(&log_file) {
            let text = decode_ps_log(&raw_bytes);
            let all_lines: Vec<&str> = text.lines().collect();
            if all_lines.len() > seen_lines {
                for &ln in &all_lines[seen_lines..] {
                    let trimmed = ln.trim_end();
                    if trimmed.is_empty() {
                        continue;
                    }
                    let (level, stage_opt, pct_opt, status_opt, digest_opt, warn_opt) =
                        classify_line(trimmed);
                    if let Some(d) = digest_opt.clone() {
                        sha256_digest = d;
                    }
                    if let Some(w) = warn_opt.clone() {
                        warnings.push(w);
                    }
                    if level == "error" {
                        last_error_line = trimmed.to_string();
                    }
                    bus.emit(&HostEvent::InstallLog {
                        line: trimmed.to_string(),
                        level: level.to_string(),
                    });
                    if let (Some(stage), Some(pct), Some(status)) = (stage_opt, pct_opt, status_opt) {
                        bus.emit(&HostEvent::InstallProgress {
                            stage,
                            percent: pct,
                            status,
                            sha256: digest_opt,
                            warning: warn_opt,
                        });
                    }
                }
                seen_lines = all_lines.len();
            }
        }

        if let Some(code) = exited {
            // One final flush wait for file buffers
            thread::sleep(Duration::from_millis(80));
            if let Ok(raw_bytes) = fs::read(&log_file) {
                let text = decode_ps_log(&raw_bytes);
                let all_lines: Vec<&str> = text.lines().collect();
                if all_lines.len() > seen_lines {
                    for &ln in &all_lines[seen_lines..] {
                        let trimmed = ln.trim_end();
                        if trimmed.is_empty() {
                            continue;
                        }
                        let (level, _, _, _, digest_opt, warn_opt) = classify_line(trimmed);
                        if let Some(d) = digest_opt {
                            sha256_digest = d;
                        }
                        if let Some(w) = warn_opt {
                            warnings.push(w);
                        }
                        if level == "error" || (code != 0 && last_error_line.is_empty()) {
                            last_error_line = trimmed.to_string();
                        }
                        bus.emit(&HostEvent::InstallLog {
                            line: trimmed.to_string(),
                            level: level.to_string(),
                        });
                    }
                }
            }
            let _ = fs::remove_file(&log_file);

            if let Ok(mut ec) = final_exit.lock() {
                *ec = code;
            }
            let ok = code == 0;
            if ok {
                bus.emit(&HostEvent::InstallProgress {
                    stage: 6,
                    percent: 100,
                    status: if req.uninstall {
                        "Uninstalled".into()
                    } else {
                        "Installed".into()
                    },
                    sha256: None,
                    warning: None,
                });
            }
            bus.emit(&HostEvent::InstallDone {
                ok,
                exit_code: code,
                uninstall: req.uninstall,
                dry_run: req.dry_run,
                prefix: req.prefix.clone(),
                sha256: sha256_digest,
                warnings,
                error_summary: if ok {
                    String::new()
                } else if !last_error_line.is_empty() {
                    last_error_line
                } else {
                    format!("Installer exited with code {code}. See log for details.")
                },
            });
            return;
        }

        thread::sleep(Duration::from_millis(90));
    }
}

fn emit_failure(
    req: &InstallRequest,
    bus: &EventBus,
    final_exit: &Arc<Mutex<i32>>,
    code: i32,
    msg: &str,
    warnings: Vec<String>,
) {
    if let Ok(mut ec) = final_exit.lock() {
        *ec = code;
    }
    bus.emit(&HostEvent::InstallLog {
        line: msg.to_string(),
        level: "error".into(),
    });
    bus.emit(&HostEvent::InstallDone {
        ok: false,
        exit_code: code,
        uninstall: req.uninstall,
        dry_run: req.dry_run,
        prefix: req.prefix.clone(),
        sha256: String::new(),
        warnings,
        error_summary: msg.to_string(),
    });
}

/// PowerShell 5.1 `*> file` writes UTF-16LE with BOM by default, while some lines may be UTF-8.
fn decode_ps_log(bytes: &[u8]) -> String {
    if bytes.len() >= 2 && bytes[0] == 0xFF && bytes[1] == 0xFE {
        let u16s: Vec<u16> = bytes[2..]
            .chunks_exact(2)
            .map(|c| u16::from_le_bytes([c[0], c[1]]))
            .collect();
        return String::from_utf16_lossy(&u16s);
    }
    if bytes.len() >= 3 && bytes[0] == 0xEF && bytes[1] == 0xBB && bytes[2] == 0xBF {
        return String::from_utf8_lossy(&bytes[3..]).into_owned();
    }
    String::from_utf8_lossy(bytes).into_owned()
}

// ---- Native Windows UI helpers ---------------------------------------------

pub fn pick_folder(hwnd: HWND, initial: &str) -> Option<String> {
    unsafe {
        let dialog: IFileOpenDialog =
            CoCreateInstance(&FileOpenDialog, None, CLSCTX_INPROC_SERVER).ok()?;
        let opts = dialog.GetOptions().ok()?;
        dialog
            .SetOptions(opts | FOS_PICKFOLDERS | FOS_FORCEFILESYSTEM)
            .ok()?;

        let title_w = to_wide("Select Loment installation directory");
        let _ = dialog.SetTitle(PCWSTR(title_w.as_ptr()));

        if !initial.is_empty() && Path::new(initial).is_dir() {
            let init_w = to_wide(initial);
            if let Ok(folder_item) =
                SHCreateItemFromParsingName::<_, _, IShellItem>(PCWSTR(init_w.as_ptr()), None)
            {
                let _ = dialog.SetFolder(&folder_item);
            }
        }

        if dialog.Show(Some(hwnd)).is_err() {
            return None;
        }
        let item = dialog.GetResult().ok()?;
        let raw = item.GetDisplayName(SIGDN_FILESYSPATH).ok()?;
        let path_str = raw.to_string().ok();
        CoTaskMemFree(Some(raw.0 as *const _));
        path_str
    }
}

pub fn probe_prefix(prefix: &str) -> HostEvent {
    let existing_install = Path::new(prefix).join("bin").join("loment.cmd").is_file();
    let free_space_mb = get_free_space_mb(prefix);
    HostEvent::PrefixInfo {
        prefix: prefix.to_string(),
        free_space_mb,
        existing_install,
    }
}

pub fn open_terminal_with_loment(prefix: &str) {
    let bin = Path::new(prefix).join("bin");
    let bin_str = bin.to_string_lossy().to_string();
    let init_cmd = format!(
        "$env:Path = {}; Clear-Host; Write-Host 'Loment ready.' -ForegroundColor Cyan; loment version",
        ps_quote(&format!("{};$env:Path", bin_str))
    );
    if let Ok(ps) = system_powershell_exe() {
        let _ = Command::new(ps)
            .args(["-NoExit", "-NoProfile", "-Command", &init_cmd])
            .spawn();
    }
}

pub fn open_folder(path: &str) {
    let p = to_wide(path);
    let verb = to_wide("open");
    unsafe {
        let _ = ShellExecuteW(
            None,
            PCWSTR(verb.as_ptr()),
            PCWSTR(p.as_ptr()),
            PCWSTR::null(),
            PCWSTR::null(),
            SW_SHOWNORMAL,
        );
    }
}

pub fn open_url(url: &str) {
    if !url.starts_with("https://") && !url.starts_with("http://") {
        return;
    }
    let u = to_wide(url);
    let verb = to_wide("open");
    unsafe {
        let _ = ShellExecuteW(
            None,
            PCWSTR(verb.as_ptr()),
            PCWSTR(u.as_ptr()),
            PCWSTR::null(),
            PCWSTR::null(),
            SW_SHOWNORMAL,
        );
    }
}
