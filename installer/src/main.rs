#![windows_subsystem = "windows"]

mod config;
mod installer;
mod webview;

use config::AppConfig;
use installer::{
    open_folder, open_terminal_with_loment, open_url, pick_folder, probe_prefix,
    spawn_fetch_remote_release, spawn_install, EventBus, InstallRequest, WM_APP_IPC_EVENT,
};
use serde::Deserialize;
use std::cell::RefCell;
use std::ffi::c_void;
use std::sync::{Arc, Mutex};
use webview::{init_webview, to_wide, WebViewHost};
use windows::Win32::Foundation::{COLORREF, HWND, LPARAM, LRESULT, RECT, WPARAM};
use windows::Win32::Graphics::Dwm::{
    DwmExtendFrameIntoClientArea, DwmSetWindowAttribute, DWMWA_BORDER_COLOR,
    DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_ROUND,
};
use windows::Win32::Graphics::Gdi::{CreateSolidBrush, HBRUSH};
use windows::Win32::System::Com::{CoInitializeEx, CoUninitialize, COINIT_APARTMENTTHREADED};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::Controls::MARGINS;
use windows::Win32::UI::HiDpi::{
    GetDpiForWindow, SetProcessDpiAwarenessContext, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2,
};
use windows::Win32::UI::Input::KeyboardAndMouse::ReleaseCapture;
use windows::Win32::UI::WindowsAndMessaging::{
    CreateWindowExW, DefWindowProcW, DestroyWindow, DispatchMessageW, GetClientRect, GetMessageW,
    GetSystemMetrics, LoadCursorW, LoadIconW, PostMessageW, PostQuitMessage, RegisterClassExW,
    SendMessageW, ShowWindow, TranslateMessage, HTCAPTION, IDC_ARROW, MSG, SM_CXSCREEN,
    SM_CYSCREEN, SW_MINIMIZE, SW_SHOW, WM_CLOSE, WM_DESTROY, WM_NCLBUTTONDOWN, WM_SIZE,
    WNDCLASSEXW, WS_CLIPCHILDREN, WS_MINIMIZEBOX, WS_POPUP, WS_SYSMENU,
};
use windows_core::PCWSTR;

const LOGICAL_WIDTH: i32 = 880;
const LOGICAL_HEIGHT: i32 = 584;

const UI_INDEX_HTML: &str = include_str!("../ui/index.html");
const UI_STYLES_CSS: &str = include_str!("../ui/styles.css");
const UI_APP_JS: &str = include_str!("../ui/app.js");

struct AppState {
    hwnd: HWND,
    config: AppConfig,
    webview: Option<WebViewHost>,
    ipc_queue: Arc<Mutex<Vec<String>>>,
    final_exit: Arc<Mutex<i32>>,
    pending_messages: Vec<String>,
}

thread_local! {
    static STATE: RefCell<Option<AppState>> = const { RefCell::new(None) };
}

#[derive(Debug, Deserialize)]
#[serde(tag = "cmd", rename_all = "camelCase")]
enum UiCommand {
    Ready,
    DragWindow,
    Minimize,
    Close,
    PickFolder { current: String },
    ProbePrefix { prefix: String },
    FetchRemote,
    StartInstall { request: InstallRequest },
    OpenTerminal { prefix: String },
    OpenFolder { path: String },
    OpenUrl { url: String },
    RequestScreenshot,
}

fn assemble_single_html() -> String {
    UI_INDEX_HTML
        .replace(
            "<!-- INLINE_CSS -->",
            &format!("<style>\n{}\n</style>", UI_STYLES_CSS),
        )
        .replace(
            "<!-- INLINE_JS -->",
            &format!("<script>\n{}\n</script>", UI_APP_JS),
        )
}

fn send_to_ui(json: String) {
    STATE.with(|cell| {
        if let Some(st) = cell.borrow_mut().as_mut() {
            if let Some(wv) = &st.webview {
                wv.post_json(&json);
            } else {
                st.pending_messages.push(json);
            }
        }
    });
}

fn handle_ui_message(raw_json: String) {
    let parsed: Result<UiCommand, _> = serde_json::from_str(&raw_json);
    let cmd = match parsed {
        Ok(c) => c,
        Err(_) => return,
    };

    match cmd {
        UiCommand::Ready => {
            let (init_payload, shot_page, should_fetch_remote, bus) = STATE.with(|cell| {
                let borrow = cell.borrow();
                let st = borrow.as_ref().unwrap();
                let payload = serde_json::json!({
                    "type": "init",
                    "config": st.config,
                    "shotPage": st.config.screenshot_page,
                })
                .to_string();
                let bus = EventBus::new(st.hwnd, Arc::clone(&st.ipc_queue));
                (
                    payload,
                    st.config.screenshot_page.clone(),
                    st.config.mode == "remote",
                    bus,
                )
            });
            send_to_ui(init_payload);
            if should_fetch_remote && shot_page.is_none() {
                spawn_fetch_remote_release(bus);
            }
        }
        UiCommand::DragWindow => {
            let hwnd = STATE.with(|c| c.borrow().as_ref().map(|s| s.hwnd));
            if let Some(h) = hwnd {
                unsafe {
                    let _ = ReleaseCapture();
                    let _ = SendMessageW(
                        h,
                        WM_NCLBUTTONDOWN,
                        Some(WPARAM(HTCAPTION as usize)),
                        Some(LPARAM(0)),
                    );
                }
            }
        }
        UiCommand::Minimize => {
            let hwnd = STATE.with(|c| c.borrow().as_ref().map(|s| s.hwnd));
            if let Some(h) = hwnd {
                unsafe {
                    let _ = ShowWindow(h, SW_MINIMIZE);
                }
            }
        }
        UiCommand::Close => {
            let hwnd = STATE.with(|c| c.borrow().as_ref().map(|s| s.hwnd));
            if let Some(h) = hwnd {
                unsafe {
                    let _ = PostMessageW(Some(h), WM_CLOSE, WPARAM(0), LPARAM(0));
                }
            }
        }
        UiCommand::PickFolder { current } => {
            let hwnd = STATE.with(|c| c.borrow().as_ref().map(|s| s.hwnd));
            if let Some(h) = hwnd {
                if let Some(chosen) = pick_folder(h, &current) {
                    let ev = probe_prefix(&chosen);
                    if let Ok(json) = serde_json::to_string(&ev) {
                        send_to_ui(json);
                    }
                }
            }
        }
        UiCommand::ProbePrefix { prefix } => {
            let ev = probe_prefix(&prefix);
            if let Ok(json) = serde_json::to_string(&ev) {
                send_to_ui(json);
            }
        }
        UiCommand::FetchRemote => {
            let bus = STATE.with(|c| {
                let b = c.borrow();
                let s = b.as_ref().unwrap();
                EventBus::new(s.hwnd, Arc::clone(&s.ipc_queue))
            });
            spawn_fetch_remote_release(bus);
        }
        UiCommand::StartInstall { request } => {
            let (bus, exit_arc) = STATE.with(|c| {
                let b = c.borrow();
                let s = b.as_ref().unwrap();
                (
                    EventBus::new(s.hwnd, Arc::clone(&s.ipc_queue)),
                    Arc::clone(&s.final_exit),
                )
            });
            spawn_install(request, bus, exit_arc);
        }
        UiCommand::OpenTerminal { prefix } => open_terminal_with_loment(&prefix),
        UiCommand::OpenFolder { path } => open_folder(&path),
        UiCommand::OpenUrl { url } => open_url(&url),
        UiCommand::RequestScreenshot => {
            STATE.with(|cell| {
                if let Some(st) = cell.borrow().as_ref() {
                    if let (Some(wv), Some(path)) = (&st.webview, &st.config.screenshot_path) {
                        let hwnd = st.hwnd;
                        let _ = wv.capture_png(path, move |_hr| unsafe {
                            let _ = PostMessageW(Some(hwnd), WM_CLOSE, WPARAM(0), LPARAM(0));
                        });
                    }
                }
            });
        }
    }
}

unsafe extern "system" fn wnd_proc(
    hwnd: HWND,
    msg: u32,
    wparam: WPARAM,
    lparam: LPARAM,
) -> LRESULT {
    match msg {
        WM_SIZE => {
            let mut rc = RECT::default();
            if GetClientRect(hwnd, &mut rc).is_ok() {
                STATE.with(|cell| {
                    if let Some(st) = cell.borrow().as_ref() {
                        if let Some(wv) = &st.webview {
                            wv.resize(rc.right - rc.left, rc.bottom - rc.top);
                        }
                    }
                });
            }
            LRESULT(0)
        }
        WM_APP_IPC_EVENT => {
            let drained: Vec<String> = STATE.with(|cell| {
                if let Some(st) = cell.borrow().as_ref() {
                    if let Ok(mut q) = st.ipc_queue.lock() {
                        return std::mem::take(&mut *q);
                    }
                }
                Vec::new()
            });
            for msg_json in drained {
                send_to_ui(msg_json);
            }
            LRESULT(0)
        }
        WM_CLOSE => {
            let _ = DestroyWindow(hwnd);
            LRESULT(0)
        }
        WM_DESTROY => {
            STATE.with(|cell| {
                if let Some(st) = cell.borrow_mut().as_mut() {
                    if let Some(mut wv) = st.webview.take() {
                        wv.close();
                    }
                }
            });
            PostQuitMessage(0);
            LRESULT(0)
        }
        _ => DefWindowProcW(hwnd, msg, wparam, lparam),
    }
}

fn main() {
    let config = AppConfig::from_args();
    let final_exit = Arc::new(Mutex::new(0i32));

    unsafe {
        let _ = SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
        let _ = CoInitializeEx(None, COINIT_APARTMENTTHREADED);

        let hinstance = GetModuleHandleW(None).unwrap_or_default();
        let class_name = to_wide("LomentinstallerWindowClass");
        let title = to_wide(&format!("{} — Lomentinstaller", config.display));

        let icon = LoadIconW(Some(hinstance.into()), PCWSTR(1usize as *const u16)).ok();
        let cursor = LoadCursorW(None, IDC_ARROW).unwrap_or_default();
        let bg_brush: HBRUSH = CreateSolidBrush(COLORREF(0x00FFFFFF));

        let wc = WNDCLASSEXW {
            cbSize: std::mem::size_of::<WNDCLASSEXW>() as u32,
            lpfnWndProc: Some(wnd_proc),
            hInstance: hinstance.into(),
            hIcon: icon.unwrap_or_default(),
            hIconSm: icon.unwrap_or_default(),
            hCursor: cursor,
            hbrBackground: bg_brush,
            lpszClassName: PCWSTR(class_name.as_ptr()),
            ..Default::default()
        };
        RegisterClassExW(&wc);

        // Initial centered size (scaled after DPI query)
        let screen_w = GetSystemMetrics(SM_CXSCREEN);
        let screen_h = GetSystemMetrics(SM_CYSCREEN);
        let init_x = (screen_w - LOGICAL_WIDTH) / 2;
        let init_y = (screen_h - LOGICAL_HEIGHT) / 2;

        let hwnd = CreateWindowExW(
            Default::default(),
            PCWSTR(class_name.as_ptr()),
            PCWSTR(title.as_ptr()),
            WS_POPUP | WS_MINIMIZEBOX | WS_SYSMENU | WS_CLIPCHILDREN,
            init_x,
            init_y,
            LOGICAL_WIDTH,
            LOGICAL_HEIGHT,
            None,
            None,
            Some(hinstance.into()),
            None,
        )
        .expect("Failed to create Lomentinstaller window");

        // Scale window accurately to monitor DPI and re-center
        let dpi = GetDpiForWindow(hwnd);
        let phys_w = (LOGICAL_WIDTH * dpi as i32 + 48) / 96;
        let phys_h = (LOGICAL_HEIGHT * dpi as i32 + 48) / 96;
        let cx = (screen_w - phys_w) / 2;
        let cy = (screen_h - phys_h) / 2;
        let _ = windows::Win32::UI::WindowsAndMessaging::SetWindowPos(
            hwnd,
            None,
            cx,
            cy,
            phys_w,
            phys_h,
            Default::default(),
        );

        // Windows 11 crisp DWM rounded corners, hairline border (#CBD4E0 -> BGR 0x00E0D4CB), and soft drop shadow
        let corner_pref = DWMWCP_ROUND;
        let _ = DwmSetWindowAttribute(
            hwnd,
            DWMWA_WINDOW_CORNER_PREFERENCE,
            &corner_pref as *const _ as *const c_void,
            std::mem::size_of_val(&corner_pref) as u32,
        );
        let border_bgr: u32 = 0x00E0D4CB; // #CBD4E0 (Loment --line-2)
        let _ = DwmSetWindowAttribute(
            hwnd,
            DWMWA_BORDER_COLOR,
            &border_bgr as *const _ as *const c_void,
            std::mem::size_of_val(&border_bgr) as u32,
        );
        let margins = MARGINS {
            cxLeftWidth: 1,
            cxRightWidth: 1,
            cyTopHeight: 1,
            cyBottomHeight: 1,
        };
        let _ = DwmExtendFrameIntoClientArea(hwnd, &margins);

        let ipc_queue = Arc::new(Mutex::new(Vec::new()));
        STATE.with(|cell| {
            *cell.borrow_mut() = Some(AppState {
                hwnd,
                config: config.clone(),
                webview: None,
                ipc_queue: Arc::clone(&ipc_queue),
                final_exit: Arc::clone(&final_exit),
                pending_messages: Vec::new(),
            });
        });

        let html = assemble_single_html();
        let init_res = init_webview(
            hwnd,
            phys_w,
            phys_h,
            html,
            move |wv| {
                STATE.with(|cell| {
                    if let Some(st) = cell.borrow_mut().as_mut() {
                        let queued = std::mem::take(&mut st.pending_messages);
                        for q in queued {
                            wv.post_json(&q);
                        }
                        st.webview = Some(wv);
                    }
                });
            },
            move |msg_json| {
                handle_ui_message(msg_json);
            },
        );

        if let Err(err) = init_res {
            let msg = to_wide(&format!(
                "Lomentinstaller requires Microsoft Edge WebView2 Runtime.\n\nDetails: {err}"
            ));
            let cap = to_wide("Lomentinstaller");
            let _ = windows::Win32::UI::WindowsAndMessaging::MessageBoxW(
                Some(hwnd),
                PCWSTR(msg.as_ptr()),
                PCWSTR(cap.as_ptr()),
                windows::Win32::UI::WindowsAndMessaging::MB_OK
                    | windows::Win32::UI::WindowsAndMessaging::MB_ICONERROR,
            );
            CoUninitialize();
            std::process::exit(1);
        }

        let _ = ShowWindow(hwnd, SW_SHOW);

        let mut msg = MSG::default();
        while GetMessageW(&mut msg, None, 0, 0).as_bool() {
            let _ = TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }

        CoUninitialize();
    }

    let code = *final_exit.lock().unwrap_or_else(|e| e.into_inner());
    std::process::exit(code);
}
