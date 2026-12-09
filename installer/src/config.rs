use serde::Serialize;
use std::env;
use std::path::{Path, PathBuf};

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct AppConfig {
    pub display: String,
    pub version: String,
    pub mode: String, // "local" | "remote" | "demo"
    pub install_ps1: String,
    pub payload_zip: String,
    pub prefix: String,
    pub add_path: bool,
    pub register_file_types: bool,
    pub install_skills: bool,
    pub dry_run: bool,
    pub uninstall: bool,
    pub auto_run: bool,
    pub auto_close: bool,
    pub demo: bool,
    pub vscode_detected: bool,
    pub claude_detected: bool,
    pub codex_detected: bool,
    pub existing_install: bool,
    pub free_space_mb: u64,
    pub exe_dir: String,
    #[serde(skip)]
    pub screenshot_path: Option<PathBuf>,
    #[serde(skip)]
    pub screenshot_page: Option<String>,
}

impl AppConfig {
    pub fn from_args() -> Self {
        let exe_path = env::current_exe().unwrap_or_else(|_| PathBuf::from("."));
        let exe_dir = exe_path
            .parent()
            .unwrap_or_else(|| Path::new("."))
            .to_path_buf();

        let local_app_data = env::var("LOCALAPPDATA")
            .unwrap_or_else(|_| env::var("USERPROFILE").unwrap_or_else(|_| "C:\\".into()));
        let default_prefix = PathBuf::from(&local_app_data).join("Loment");

        let mut install_ps1 = String::new();
        let mut payload_zip = String::new();
        let mut prefix = default_prefix.to_string_lossy().to_string();
        let mut display = String::from("Loment 0.1.6");
        let mut add_path = true;
        let mut register_file_types = true;
        let mut install_skills = true;
        let mut dry_run = false;
        let mut uninstall = false;
        let mut auto_run = false;
        let mut auto_close = false;
        let mut demo = false;
        let mut screenshot_path: Option<PathBuf> = None;
        let mut screenshot_page: Option<String> = None;

        let args: Vec<String> = env::args().skip(1).collect();
        let mut i = 0;
        while i < args.len() {
            let arg = args[i].as_str();
            let lower = arg.to_ascii_lowercase();
            match lower.as_str() {
                "-installps1" | "--install-ps1" => {
                    if i + 1 < args.len() {
                        i += 1;
                        install_ps1 = args[i].clone();
                    }
                }
                "-payloadzip" | "--payload-zip" => {
                    if i + 1 < args.len() {
                        i += 1;
                        payload_zip = args[i].clone();
                    }
                }
                "-prefix" | "--prefix" => {
                    if i + 1 < args.len() {
                        i += 1;
                        prefix = args[i].clone();
                    }
                }
                "-display" | "--display" => {
                    if i + 1 < args.len() {
                        i += 1;
                        display = args[i].clone();
                    }
                }
                "-nopath" | "--no-path" => add_path = false,
                "-nofiletype" | "--no-file-type" => register_file_types = false,
                "-noskill" | "--no-skill" => install_skills = false,
                "-dryrun" | "--dry-run" => dry_run = true,
                "-uninstall" | "--uninstall" => uninstall = true,
                "-autorun" | "--auto-run" => auto_run = true,
                "-autoclose" | "--auto-close" => auto_close = true,
                "-demo" | "--demo" => demo = true,
                "-screenshot" | "--screenshot" => {
                    if i + 1 < args.len() {
                        i += 1;
                        screenshot_path = Some(PathBuf::from(&args[i]));
                    }
                }
                "-shotpage" | "--shot-page" => {
                    if i + 1 < args.len() {
                        i += 1;
                        screenshot_page = Some(args[i].clone());
                    }
                }
                _ => {}
            }
            i += 1;
        }

        // Auto-discover local install.ps1 / payload.zip beside exe or current working dir
        if install_ps1.is_empty() {
            let beside = exe_dir.join("install.ps1");
            if beside.is_file() {
                install_ps1 = beside.to_string_lossy().to_string();
            } else if let Ok(cwd) = env::current_dir() {
                let cwd_ps1 = cwd.join("install.ps1");
                if cwd_ps1.is_file() {
                    install_ps1 = cwd_ps1.to_string_lossy().to_string();
                }
            }
        }
        if payload_zip.is_empty() {
            let beside = exe_dir.join("payload.zip");
            if beside.is_file() {
                payload_zip = beside.to_string_lossy().to_string();
            }
        }

        let mode = if demo {
            "demo".to_string()
        } else if !install_ps1.is_empty() && Path::new(&install_ps1).is_file() {
            "local".to_string()
        } else {
            "remote".to_string()
        };

        let version = display
            .strip_prefix("Loment ")
            .unwrap_or(&display)
            .trim()
            .to_string();

        let existing_install = Path::new(&prefix).join("bin").join("loment.cmd").is_file();
        let vscode_detected = detect_vscode();
        let user_profile = env::var("USERPROFILE").unwrap_or_default();
        let claude_detected = !user_profile.is_empty() && Path::new(&user_profile).join(".claude").is_dir();
        let codex_detected = !user_profile.is_empty() && Path::new(&user_profile).join(".codex").is_dir();
        let free_space_mb = get_free_space_mb(&prefix);

        Self {
            display,
            version,
            mode,
            install_ps1,
            payload_zip,
            prefix,
            add_path,
            register_file_types,
            install_skills,
            dry_run,
            uninstall,
            auto_run,
            auto_close,
            demo,
            vscode_detected,
            claude_detected,
            codex_detected,
            existing_install,
            free_space_mb,
            exe_dir: exe_dir.to_string_lossy().to_string(),
            screenshot_path,
            screenshot_page,
        }
    }
}

pub fn detect_vscode() -> bool {
    for var in ["LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)"] {
        if let Ok(base) = env::var(var) {
            for rel in [
                r"Programs\Microsoft VS Code\Code.exe",
                r"Microsoft VS Code\Code.exe",
            ] {
                if Path::new(&base).join(rel).is_file() {
                    return true;
                }
            }
        }
    }
    false
}

pub fn get_free_space_mb(path_str: &str) -> u64 {
    use std::ffi::OsStr;
    use std::os::windows::ffi::OsStrExt;
    use windows::Win32::Storage::FileSystem::GetDiskFreeSpaceExW;
    use windows_core::PCWSTR;

    // Walk up to an existing directory or drive root (e.g. "C:\")
    let mut probe = PathBuf::from(path_str);
    while !probe.exists() {
        if let Some(parent) = probe.parent() {
            if parent == probe {
                break;
            }
            probe = parent.to_path_buf();
        } else {
            break;
        }
    }
    let wide: Vec<u16> = OsStr::new(&probe)
        .encode_wide()
        .chain(std::iter::once(0))
        .collect();
    let mut free_avail: u64 = 0;
    let ok = unsafe {
        GetDiskFreeSpaceExW(
            PCWSTR(wide.as_ptr()),
            Some(&mut free_avail),
            None,
            None,
        )
    };
    if ok.is_ok() {
        free_avail / (1024 * 1024)
    } else {
        0
    }
}
