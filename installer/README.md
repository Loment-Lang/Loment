# Lomentinstaller

Native Windows visual installer for the [Loment](https://github.com/Loment-Lang/Loment) systems programming language.

## Design Philosophy — Paper & Ink Boundary

`Lomentinstaller` extends the official Loment editorial design system (`Loment-Site/style.css`) into a frameless Windows 11 desktop application:

- **Palette**: Pure paper (`#FFFFFF`), archival wash (`#F7F9FC`), deep ink (`#1D2733`), and cobalt accent (`#2F4BFF`) spent with strict restraint.
- **Boundary Motif**: Solid hairlines (`#CBD4E0`) enclose sealed, SHA-256 verified artifacts; dashed hairlines mark open, user-configurable hooks and live streams.
- **Single-File Native Binary**: Built with Rust + direct Windows Evergreen WebView2 COM hosting (no external `WebView2Loader.dll`, ~566 KB stripped release binary).
- **One Installer Logic, Two Faces**: Drives the official `install.ps1` via absolute System32 PowerShell (`#422` hardened) without reimplementing verification or copy logic, capturing both normal output streams and terminating errors (`#1132`).
- **Online & Offline Modes**:
  - **Local Bundle**: Automatically detects adjacent `install.ps1` / `payload.zip` inside `loment-<ver>-windows-x64.zip` or `setup.exe`.
  - **Remote Release**: When launched standalone, queries `Loment-Lang/Loment` latest GitHub Release, verifies archive SHA-256, and delegates to the remote release's `install.ps1`.
  - **Preview Mode (`--demo`)**: Safe interactive preview of all four stages and the completion receipt without writing to disk.

## Build

```powershell
cargo build --release
# Output: target\release\Lomentinstaller.exe
```

## CLI Flags

| Flag | Purpose |
| --- | --- |
| `-Prefix <dir>` | Default installation prefix (default `%LOCALAPPDATA%\Loment`) |
| `-InstallPs1 <path>` | Path to `install.ps1` (auto-detected beside executable) |
| `-PayloadZip <path>` | Path to `payload.zip` for self-extracting `setup.exe` layout |
| `-Display <text>` | Display version string (default `Loment 0.1.6`) |
| `-NoPath` / `-NoFileType` / `-NoSkill` | Default toggle states |
| `-DryRun` / `-Uninstall` | Start in dry-run or uninstall mode |
| `-AutoRun` / `-AutoClose` | Automated execution for CI/smoke verification |
| `--demo` | Interactive aesthetic preview mode (no disk writes) |
| `--screenshot <out.png> --shot-page <splash\|overview\|configure\|install\|receipt>` | Render a specific stage directly to PNG via WebView2 `CapturePreview` |

## Integration with `Loment-DEV`

`Loment-DEV/tools/loment_dist.py` automatically discovers `Lomentinstaller.exe` (via `LOMENT_INSTALLER_EXE`, `loment/build/Lomentinstaller.exe`, or sibling `../Lomentinstaller/target/release/Lomentinstaller.exe`), bundles it into the Windows distribution & `setup.exe`, and updates `install.cmd` to prefer `Lomentinstaller.exe` on double-click with graceful fallback to the redesigned `welcome.ps1`.
