//! Zero-DLL direct Microsoft Edge WebView2 COM host.
//!
//! Locates the system Evergreen WebView2 Runtime via Windows Registry (or optional
//! local `WebView2Loader.dll`), creates an `ICoreWebView2Environment` +
//! `ICoreWebView2Controller`, exposes bidirectional JSON messaging, and supports
//! native `CapturePreview` PNG rendering for automated visual inspection.

use std::ffi::{c_void, OsStr};
use std::os::windows::ffi::{OsStrExt, OsStringExt};
use std::path::{Path, PathBuf};
use std::ptr;
use std::sync::atomic::{AtomicU32, Ordering};
use windows::Win32::Foundation::{E_NOINTERFACE, HWND, RECT, S_OK};
use windows::Win32::System::Com::{CoTaskMemFree, IStream, STGM_CREATE, STGM_WRITE};
use windows::Win32::System::LibraryLoader::{GetProcAddress, LoadLibraryW};
use windows::Win32::System::Registry::{
    RegCloseKey, RegOpenKeyExW, RegQueryValueExW, HKEY, HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE,
    KEY_READ, REG_SZ,
};
use windows::Win32::UI::Shell::SHCreateStreamOnFileEx;
use windows::Win32::Storage::FileSystem::FILE_ATTRIBUTE_NORMAL;
use windows_core::{BOOL, GUID, HRESULT, PCSTR, PCWSTR, PWSTR};

// ---- Raw WebView2 COM vtables (frozen v1.0 ABI from WebView2.h) ------------

const IID_IUNKNOWN: GUID = GUID::from_u128(0x00000000_0000_0000_c000_000000000046);
const IID_ENV_COMPLETED: GUID = GUID::from_u128(0x4e8a3389_c9d8_4bd2_b6b5_124fee6cc14d);
const IID_CTRL_COMPLETED: GUID = GUID::from_u128(0x6c4819f3_c9b7_4260_8127_c9f5bde7f68c);
const IID_MSG_RECEIVED: GUID = GUID::from_u128(0x57213f19_00e6_49fa_8e07_898ea01ecbd2);
const IID_CAPTURE_COMPLETED: GUID = GUID::from_u128(0x697e05e9_3d8f_45fa_96f4_8ffe1ededaf5);
const IID_CONTROLLER2: GUID = GUID::from_u128(0xc979903e_d4ca_4228_92eb_47ee3fa96eab);

#[repr(C)]
struct IUnknownVtbl {
    query_interface: unsafe extern "system" fn(*mut c_void, *const GUID, *mut *mut c_void) -> HRESULT,
    add_ref: unsafe extern "system" fn(*mut c_void) -> u32,
    release: unsafe extern "system" fn(*mut c_void) -> u32,
}

#[repr(C)]
struct ICoreWebView2EnvironmentVtbl {
    base: IUnknownVtbl,
    create_controller: unsafe extern "system" fn(*mut c_void, HWND, *mut c_void) -> HRESULT,
}

#[repr(C)]
struct ICoreWebView2ControllerVtbl {
    base: IUnknownVtbl,
    get_is_visible: *const c_void,                        // 3
    put_is_visible: unsafe extern "system" fn(*mut c_void, BOOL) -> HRESULT, // 4
    get_bounds: *const c_void,                            // 5
    put_bounds: unsafe extern "system" fn(*mut c_void, RECT) -> HRESULT, // 6
    _pad7_23: [*const c_void; 17],                        // 7..=23
    close: unsafe extern "system" fn(*mut c_void) -> HRESULT, // 24
    get_core_webview2: unsafe extern "system" fn(*mut c_void, *mut *mut c_void) -> HRESULT, // 25
}

#[repr(C)]
#[derive(Copy, Clone)]
struct CoreWebView2Color {
    a: u8,
    r: u8,
    g: u8,
    b: u8,
}

#[repr(C)]
struct ICoreWebView2Controller2Vtbl {
    base: ICoreWebView2ControllerVtbl,
    get_default_background_color: *const c_void, // 26
    put_default_background_color: unsafe extern "system" fn(*mut c_void, CoreWebView2Color) -> HRESULT, // 27
}

#[repr(C)]
struct ICoreWebView2Vtbl {
    base: IUnknownVtbl,
    get_settings: unsafe extern "system" fn(*mut c_void, *mut *mut c_void) -> HRESULT, // 3
    get_source: *const c_void,                                                          // 4
    navigate: unsafe extern "system" fn(*mut c_void, PCWSTR) -> HRESULT,                // 5
    navigate_to_string: unsafe extern "system" fn(*mut c_void, PCWSTR) -> HRESULT,      // 6
    _pad7_28: [*const c_void; 22],                                                      // 7..=28
    execute_script: unsafe extern "system" fn(*mut c_void, PCWSTR, *mut c_void) -> HRESULT, // 29
    capture_preview: unsafe extern "system" fn(*mut c_void, i32, *mut c_void, *mut c_void) -> HRESULT, // 30
    reload: *const c_void,                                                              // 31
    post_web_message_as_json: unsafe extern "system" fn(*mut c_void, PCWSTR) -> HRESULT, // 32
    post_web_message_as_string: *const c_void,                                          // 33
    add_web_message_received: unsafe extern "system" fn(*mut c_void, *mut c_void, *mut i64) -> HRESULT, // 34
}

#[repr(C)]
struct ICoreWebView2SettingsVtbl {
    base: IUnknownVtbl,
    get_is_script_enabled: *const c_void,                                                // 3
    put_is_script_enabled: unsafe extern "system" fn(*mut c_void, BOOL) -> HRESULT,      // 4
    get_is_web_message_enabled: *const c_void,                                           // 5
    put_is_web_message_enabled: unsafe extern "system" fn(*mut c_void, BOOL) -> HRESULT, // 6
    get_are_default_script_dialogs_enabled: *const c_void,                               // 7
    put_are_default_script_dialogs_enabled: unsafe extern "system" fn(*mut c_void, BOOL) -> HRESULT, // 8
    get_is_status_bar_enabled: *const c_void,                                            // 9
    put_is_status_bar_enabled: unsafe extern "system" fn(*mut c_void, BOOL) -> HRESULT,  // 10
    get_are_dev_tools_enabled: *const c_void,                                            // 11
    put_are_dev_tools_enabled: unsafe extern "system" fn(*mut c_void, BOOL) -> HRESULT,  // 12
    get_are_default_context_menus_enabled: *const c_void,                                // 13
    put_are_default_context_menus_enabled: unsafe extern "system" fn(*mut c_void, BOOL) -> HRESULT, // 14
    get_are_host_objects_allowed: *const c_void,                                         // 15
    put_are_host_objects_allowed: *const c_void,                                         // 16
    get_is_zoom_control_enabled: *const c_void,                                          // 17
    put_is_zoom_control_enabled: unsafe extern "system" fn(*mut c_void, BOOL) -> HRESULT, // 18
}

#[repr(C)]
struct ICoreWebView2WebMessageReceivedEventArgsVtbl {
    base: IUnknownVtbl,
    get_source: *const c_void,                                                           // 3
    get_web_message_as_json: unsafe extern "system" fn(*mut c_void, *mut PWSTR) -> HRESULT, // 4
    try_get_web_message_as_string: unsafe extern "system" fn(*mut c_void, *mut PWSTR) -> HRESULT, // 5
}

// ---- Generic COM callback wrapper ------------------------------------------

#[repr(C)]
struct HandlerVtbl {
    base: IUnknownVtbl,
    invoke: *const c_void,
}
unsafe impl Sync for HandlerVtbl {}

#[repr(C)]
struct ComHandler<F> {
    vtbl: *const HandlerVtbl,
    ref_count: AtomicU32,
    iid: GUID,
    callback: F,
}

impl<F> ComHandler<F> {
    fn new(vtbl: &'static HandlerVtbl, iid: GUID, callback: F) -> *mut c_void {
        let boxed = Box::new(Self {
            vtbl,
            ref_count: AtomicU32::new(1),
            iid,
            callback,
        });
        Box::into_raw(boxed) as *mut c_void
    }

    unsafe extern "system" fn query_interface(
        this: *mut c_void,
        riid: *const GUID,
        ppv: *mut *mut c_void,
    ) -> HRESULT {
        if ppv.is_null() {
            return HRESULT(-2147467261); // E_POINTER
        }
        let me = &*(this as *const Self);
        let target = *riid;
        if target == IID_IUNKNOWN || target == me.iid {
            *ppv = this;
            Self::add_ref(this);
            S_OK
        } else {
            *ppv = ptr::null_mut();
            E_NOINTERFACE
        }
    }

    unsafe extern "system" fn add_ref(this: *mut c_void) -> u32 {
        let me = &*(this as *const Self);
        me.ref_count.fetch_add(1, Ordering::Relaxed) + 1
    }

    unsafe extern "system" fn release(this: *mut c_void) -> u32 {
        let me = &*(this as *const Self);
        let prev = me.ref_count.fetch_sub(1, Ordering::Release);
        if prev == 1 {
            std::sync::atomic::fence(Ordering::Acquire);
            drop(Box::from_raw(this as *mut Self));
            0
        } else {
            prev - 1
        }
    }
}

type EnvCallback = Box<dyn FnMut(HRESULT, *mut c_void)>;
type CtrlCallback = Box<dyn FnMut(HRESULT, *mut c_void)>;
type MsgCallback = Box<dyn FnMut(String)>;
type VoidCallback = Box<dyn FnMut(HRESULT)>;

unsafe extern "system" fn invoke_env(
    this: *mut c_void,
    res: HRESULT,
    env: *mut c_void,
) -> HRESULT {
    let me = &mut *(this as *mut ComHandler<EnvCallback>);
    (me.callback)(res, env);
    S_OK
}

unsafe extern "system" fn invoke_ctrl(
    this: *mut c_void,
    res: HRESULT,
    ctrl: *mut c_void,
) -> HRESULT {
    let me = &mut *(this as *mut ComHandler<CtrlCallback>);
    (me.callback)(res, ctrl);
    S_OK
}

unsafe extern "system" fn invoke_msg(
    this: *mut c_void,
    _sender: *mut c_void,
    args: *mut c_void,
) -> HRESULT {
    if !args.is_null() {
        let vtbl = *(args as *const *const ICoreWebView2WebMessageReceivedEventArgsVtbl);
        let mut raw = PWSTR::null();
        let hr = ((*vtbl).get_web_message_as_json)(args, &mut raw);
        if hr.is_ok() && !raw.is_null() {
            let s = pwstr_to_string(raw);
            CoTaskMemFree(Some(raw.0 as *const c_void));
            let me = &mut *(this as *mut ComHandler<MsgCallback>);
            (me.callback)(s);
        }
    }
    S_OK
}

unsafe extern "system" fn invoke_void(this: *mut c_void, res: HRESULT) -> HRESULT {
    let me = &mut *(this as *mut ComHandler<VoidCallback>);
    (me.callback)(res);
    S_OK
}

static ENV_VTBL: HandlerVtbl = HandlerVtbl {
    base: IUnknownVtbl {
        query_interface: ComHandler::<EnvCallback>::query_interface,
        add_ref: ComHandler::<EnvCallback>::add_ref,
        release: ComHandler::<EnvCallback>::release,
    },
    invoke: invoke_env as *const c_void,
};

static CTRL_VTBL: HandlerVtbl = HandlerVtbl {
    base: IUnknownVtbl {
        query_interface: ComHandler::<CtrlCallback>::query_interface,
        add_ref: ComHandler::<CtrlCallback>::add_ref,
        release: ComHandler::<CtrlCallback>::release,
    },
    invoke: invoke_ctrl as *const c_void,
};

static MSG_VTBL: HandlerVtbl = HandlerVtbl {
    base: IUnknownVtbl {
        query_interface: ComHandler::<MsgCallback>::query_interface,
        add_ref: ComHandler::<MsgCallback>::add_ref,
        release: ComHandler::<MsgCallback>::release,
    },
    invoke: invoke_msg as *const c_void,
};

static VOID_VTBL: HandlerVtbl = HandlerVtbl {
    base: IUnknownVtbl {
        query_interface: ComHandler::<VoidCallback>::query_interface,
        add_ref: ComHandler::<VoidCallback>::add_ref,
        release: ComHandler::<VoidCallback>::release,
    },
    invoke: invoke_void as *const c_void,
};

// ---- Helpers ---------------------------------------------------------------

pub fn to_wide(s: &str) -> Vec<u16> {
    OsStr::new(s)
        .encode_wide()
        .chain(std::iter::once(0))
        .collect()
}

unsafe fn pwstr_to_string(p: PWSTR) -> String {
    if p.is_null() {
        return String::new();
    }
    let mut len = 0usize;
    while *p.0.add(len) != 0 {
        len += 1;
    }
    let slice = std::slice::from_raw_parts(p.0, len);
    std::ffi::OsString::from_wide(slice)
        .to_string_lossy()
        .into_owned()
}

unsafe fn com_add_ref(ptr: *mut c_void) {
    if !ptr.is_null() {
        let vtbl = *(ptr as *const *const IUnknownVtbl);
        ((*vtbl).add_ref)(ptr);
    }
}

unsafe fn com_release(ptr: *mut c_void) {
    if !ptr.is_null() {
        let vtbl = *(ptr as *const *const IUnknownVtbl);
        ((*vtbl).release)(ptr);
    }
}

fn read_reg_sz(root: HKEY, subkey: &str, value_name: &str) -> Option<String> {
    let sub_w = to_wide(subkey);
    let val_w = to_wide(value_name);
    let mut hkey = HKEY::default();
    unsafe {
        if RegOpenKeyExW(root, PCWSTR(sub_w.as_ptr()), Some(0), KEY_READ, &mut hkey).is_err() {
            return None;
        }
        let mut kind = REG_SZ;
        let mut size: u32 = 0;
        let q1 = RegQueryValueExW(
            hkey,
            PCWSTR(val_w.as_ptr()),
            None,
            Some(&mut kind),
            None,
            Some(&mut size),
        );
        if q1.is_err() || size < 2 {
            let _ = RegCloseKey(hkey);
            return None;
        }
        let mut buf: Vec<u16> = vec![0; (size as usize + 1) / 2];
        let q2 = RegQueryValueExW(
            hkey,
            PCWSTR(val_w.as_ptr()),
            None,
            Some(&mut kind),
            Some(buf.as_mut_ptr() as *mut u8),
            Some(&mut size),
        );
        let _ = RegCloseKey(hkey);
        if q2.is_err() {
            return None;
        }
        while buf.last() == Some(&0) {
            buf.pop();
        }
        Some(String::from_utf16_lossy(&buf))
    }
}

fn find_embedded_webview_dll() -> Option<PathBuf> {
    // 1. Check Evergreen WebView2 Runtime registry entries (HKLM WOW6432, HKLM, HKCU)
    let client_keys = [
        (
            HKEY_LOCAL_MACHINE,
            r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}",
        ),
        (
            HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}",
        ),
        (
            HKEY_CURRENT_USER,
            r"Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}",
        ),
    ];

    for (root, key) in client_keys {
        if let Some(loc) = read_reg_sz(root, key, "location") {
            let base = PathBuf::from(&loc);
            if let Some(found) = scan_webview_app_dir(&base) {
                return Some(found);
            }
        }
        if let Some(pv) = read_reg_sz(root, key, "pv") {
            for base in [
                r"C:\Program Files (x86)\Microsoft\EdgeWebView\Application",
                r"C:\Program Files\Microsoft\EdgeWebView\Application",
            ] {
                let cand = Path::new(base)
                    .join(&pv)
                    .join("EBWebView")
                    .join("x64")
                    .join("EmbeddedBrowserWebView.dll");
                if cand.is_file() {
                    return Some(cand);
                }
            }
        }
    }

    // 2. Direct filesystem scan fallback (EdgeWebView Runtime or Microsoft Edge)
    let mut dirs = vec![
        PathBuf::from(r"C:\Program Files (x86)\Microsoft\EdgeWebView\Application"),
        PathBuf::from(r"C:\Program Files\Microsoft\EdgeWebView\Application"),
        PathBuf::from(r"C:\Program Files (x86)\Microsoft\Edge\Application"),
        PathBuf::from(r"C:\Program Files\Microsoft\Edge\Application"),
    ];
    if let Ok(lad) = std::env::var("LOCALAPPDATA") {
        dirs.push(PathBuf::from(&lad).join(r"Microsoft\EdgeWebView\Application"));
    }
    for d in dirs {
        if let Some(found) = scan_webview_app_dir(&d) {
            return Some(found);
        }
    }
    None
}

fn scan_webview_app_dir(app_dir: &Path) -> Option<PathBuf> {
    if !app_dir.is_dir() {
        return None;
    }
    // Check direct child EBWebView first
    let direct = app_dir
        .join("EBWebView")
        .join("x64")
        .join("EmbeddedBrowserWebView.dll");
    if direct.is_file() {
        return Some(direct);
    }
    // Otherwise scan versioned subdirectories, newest version first
    let mut entries: Vec<PathBuf> = std::fs::read_dir(app_dir)
        .ok()?
        .filter_map(|e| e.ok().map(|e| e.path()))
        .filter(|p| p.is_dir())
        .collect();
    entries.sort();
    entries.reverse();
    for ver_dir in entries {
        let cand = ver_dir
            .join("EBWebView")
            .join("x64")
            .join("EmbeddedBrowserWebView.dll");
        if cand.is_file() {
            return Some(cand);
        }
    }
    None
}

// ---- Public WebView2 Wrapper -----------------------------------------------

pub struct WebViewHost {
    controller: *mut c_void,
    webview: *mut c_void,
}

impl WebViewHost {
    pub fn resize(&self, width: i32, height: i32) {
        if self.controller.is_null() {
            return;
        }
        unsafe {
            let vtbl = *(self.controller as *const *const ICoreWebView2ControllerVtbl);
            let rect = RECT {
                left: 0,
                top: 0,
                right: width,
                bottom: height,
            };
            let _ = ((*vtbl).put_bounds)(self.controller, rect);
        }
    }

    pub fn post_json(&self, json: &str) {
        if self.webview.is_null() {
            return;
        }
        let w = to_wide(json);
        unsafe {
            let vtbl = *(self.webview as *const *const ICoreWebView2Vtbl);
            let _ = ((*vtbl).post_web_message_as_json)(self.webview, PCWSTR(w.as_ptr()));
        }
    }

    pub fn capture_png<F>(&self, path: &Path, on_done: F) -> Result<(), String>
    where
        F: FnMut(HRESULT) + 'static,
    {
        if self.webview.is_null() {
            return Err("WebView2 not initialized".into());
        }
        if let Some(parent) = path.parent() {
            let _ = std::fs::create_dir_all(parent);
        }
        let w = to_wide(&path.to_string_lossy());
        unsafe {
            let stream: IStream = SHCreateStreamOnFileEx(
                PCWSTR(w.as_ptr()),
                (STGM_CREATE.0 | STGM_WRITE.0) as u32,
                FILE_ATTRIBUTE_NORMAL.0,
                true,
                None,
            )
            .map_err(|e| format!("SHCreateStreamOnFileEx failed: {e}"))?;

            let stream_clone = stream.clone();
            let mut user_cb = on_done;
            let handler = ComHandler::new(
                &VOID_VTBL,
                IID_CAPTURE_COMPLETED,
                Box::new(move |hr: HRESULT| {
                    // Keep stream alive until CapturePreview finishes
                    let _keep = &stream_clone;
                    user_cb(hr);
                }) as VoidCallback,
            );
            let vtbl = *(self.webview as *const *const ICoreWebView2Vtbl);
            let stream_ptr = windows_core::Interface::as_raw(&stream);
            let hr = ((*vtbl).capture_preview)(self.webview, 0 /* PNG */, stream_ptr, handler);
            com_release(handler);
            if hr.is_err() {
                return Err(format!("CapturePreview failed: 0x{:08X}", hr.0 as u32));
            }
        }
        Ok(())
    }

    pub fn close(&mut self) {
        unsafe {
            if !self.controller.is_null() {
                let vtbl = *(self.controller as *const *const ICoreWebView2ControllerVtbl);
                let _ = ((*vtbl).close)(self.controller);
                com_release(self.controller);
                self.controller = ptr::null_mut();
            }
            if !self.webview.is_null() {
                com_release(self.webview);
                self.webview = ptr::null_mut();
            }
        }
    }
}

impl Drop for WebViewHost {
    fn drop(&mut self) {
        self.close();
    }
}

type CreateEnvInternalFn = unsafe extern "system" fn(
    bool,
    i32,
    PCWSTR,
    *mut c_void,
    *mut c_void,
) -> HRESULT;

type CreateEnvPublicFn = unsafe extern "system" fn(
    PCWSTR,
    PCWSTR,
    *mut c_void,
    *mut c_void,
) -> HRESULT;

/// Asynchronously initializes WebView2 on `hwnd`, loads `html`, wires `on_message`,
/// and invokes `on_ready(WebViewHost)` on the UI thread when ready.
pub fn init_webview<FReady, FMsg>(
    hwnd: HWND,
    width: i32,
    height: i32,
    html: String,
    on_ready: FReady,
    on_message: FMsg,
) -> Result<(), String>
where
    FReady: FnOnce(WebViewHost) + 'static,
    FMsg: FnMut(String) + 'static,
{
    let user_data = std::env::temp_dir().join("Lomentinstaller-WebView2");
    let _ = std::fs::create_dir_all(&user_data);
    let user_data_w = to_wide(&user_data.to_string_lossy());

    let mut ready_opt = Some(on_ready);
    let mut msg_opt = Some(on_message);

    let env_handler = ComHandler::new(
        &ENV_VTBL,
        IID_ENV_COMPLETED,
        Box::new(move |hr: HRESULT, env: *mut c_void| {
            if hr.is_err() || env.is_null() {
                return;
            }
            let mut ready_cb = ready_opt.take();
            let mut msg_cb = msg_opt.take();
            let html_clone = html.clone();
            let ctrl_handler = ComHandler::new(
                &CTRL_VTBL,
                IID_CTRL_COMPLETED,
                Box::new(move |hr2: HRESULT, ctrl: *mut c_void| {
                    if hr2.is_err() || ctrl.is_null() {
                        return;
                    }
                    unsafe {
                        com_add_ref(ctrl);
                        let ctrl_vtbl = *(ctrl as *const *const ICoreWebView2ControllerVtbl);

                        // Match Loment paper background (#FFFFFF) immediately to avoid black flash
                        let mut ctrl2: *mut c_void = ptr::null_mut();
                        if ((*ctrl_vtbl).base.query_interface)(ctrl, &IID_CONTROLLER2, &mut ctrl2)
                            .is_ok()
                            && !ctrl2.is_null()
                        {
                            let c2_vtbl = *(ctrl2 as *const *const ICoreWebView2Controller2Vtbl);
                            let _ = ((*c2_vtbl).put_default_background_color)(
                                ctrl2,
                                CoreWebView2Color {
                                    a: 255,
                                    r: 255,
                                    g: 255,
                                    b: 255,
                                },
                            );
                            com_release(ctrl2);
                        }

                        let mut wv: *mut c_void = ptr::null_mut();
                        if ((*ctrl_vtbl).get_core_webview2)(ctrl, &mut wv).is_err() || wv.is_null()
                        {
                            com_release(ctrl);
                            return;
                        }
                        // get_core_webview2 already returns an AddRef'd pointer

                        // Configure crisp desktop-app settings
                        let mut settings: *mut c_void = ptr::null_mut();
                        let wv_vtbl = *(wv as *const *const ICoreWebView2Vtbl);
                        if ((*wv_vtbl).get_settings)(wv, &mut settings).is_ok()
                            && !settings.is_null()
                        {
                            let s_vtbl = *(settings as *const *const ICoreWebView2SettingsVtbl);
                            let _ = ((*s_vtbl).put_is_script_enabled)(settings, BOOL(1));
                            let _ = ((*s_vtbl).put_is_web_message_enabled)(settings, BOOL(1));
                            let _ = ((*s_vtbl).put_are_default_script_dialogs_enabled)(
                                settings,
                                BOOL(0),
                            );
                            let _ = ((*s_vtbl).put_is_status_bar_enabled)(settings, BOOL(0));
                            let _ = ((*s_vtbl).put_are_default_context_menus_enabled)(
                                settings,
                                BOOL(0),
                            );
                            let _ = ((*s_vtbl).put_is_zoom_control_enabled)(settings, BOOL(0));
                            #[cfg(not(debug_assertions))]
                            let _ = ((*s_vtbl).put_are_dev_tools_enabled)(settings, BOOL(0));
                            com_release(settings);
                        }

                        // Wire WebMessageReceived
                        if let Some(cb) = msg_cb.take() {
                            let msg_handler = ComHandler::new(
                                &MSG_VTBL,
                                IID_MSG_RECEIVED,
                                Box::new(cb) as MsgCallback,
                            );
                            let mut token: i64 = 0;
                            let _ = ((*wv_vtbl).add_web_message_received)(
                                wv,
                                msg_handler,
                                &mut token,
                            );
                            com_release(msg_handler);
                        }

                        // Set bounds and make visible
                        let rect = RECT {
                            left: 0,
                            top: 0,
                            right: width,
                            bottom: height,
                        };
                        let _ = ((*ctrl_vtbl).put_bounds)(ctrl, rect);
                        let _ = ((*ctrl_vtbl).put_is_visible)(ctrl, BOOL(1));

                        // Load embedded single-file UI
                        let html_w = to_wide(&html_clone);
                        let _ = ((*wv_vtbl).navigate_to_string)(wv, PCWSTR(html_w.as_ptr()));

                        if let Some(ready) = ready_cb.take() {
                            ready(WebViewHost {
                                controller: ctrl,
                                webview: wv,
                            });
                        }
                    }
                }) as CtrlCallback,
            );

            unsafe {
                let env_vtbl = *(env as *const *const ICoreWebView2EnvironmentVtbl);
                let _ = ((*env_vtbl).create_controller)(env, hwnd, ctrl_handler);
                com_release(ctrl_handler);
            }
        }) as EnvCallback,
    );

    // Try optional local WebView2Loader.dll first, then direct EmbeddedBrowserWebView.dll
    unsafe {
        let exe_dir = std::env::current_exe()
            .ok()
            .and_then(|p| p.parent().map(|d| d.to_path_buf()));
        if let Some(dir) = exe_dir {
            let loader = dir.join("WebView2Loader.dll");
            if loader.is_file() {
                let lw = to_wide(&loader.to_string_lossy());
                if let Ok(hmod) = LoadLibraryW(PCWSTR(lw.as_ptr())) {
                    if let Some(sym) =
                        GetProcAddress(hmod, PCSTR(b"CreateCoreWebView2EnvironmentWithOptions\0".as_ptr()))
                    {
                        let func: CreateEnvPublicFn = std::mem::transmute(sym);
                        let hr = func(
                            PCWSTR::null(),
                            PCWSTR(user_data_w.as_ptr()),
                            ptr::null_mut(),
                            env_handler,
                        );
                        com_release(env_handler);
                        if hr.is_ok() {
                            return Ok(());
                        }
                    }
                }
            }
        }

        let dll_path = find_embedded_webview_dll()
            .ok_or_else(|| "Microsoft Edge WebView2 Runtime not found on this machine".to_string())?;
        let dll_w = to_wide(&dll_path.to_string_lossy());
        let hmod = LoadLibraryW(PCWSTR(dll_w.as_ptr()))
            .map_err(|e| format!("Failed to load EmbeddedBrowserWebView.dll: {e}"))?;
        let sym = GetProcAddress(
            hmod,
            PCSTR(b"CreateWebViewEnvironmentWithOptionsInternal\0".as_ptr()),
        )
        .ok_or_else(|| "CreateWebViewEnvironmentWithOptionsInternal export missing".to_string())?;
        let create_env: CreateEnvInternalFn = std::mem::transmute(sym);
        let hr = create_env(
            true,
            0, // Installed Evergreen WebView2 Runtime
            PCWSTR(user_data_w.as_ptr()),
            ptr::null_mut(),
            env_handler,
        );
        com_release(env_handler);
        if hr.is_err() {
            return Err(format!(
                "CreateWebViewEnvironmentWithOptionsInternal failed: 0x{:08X}",
                hr.0 as u32
            ));
        }
    }
    Ok(())
}
