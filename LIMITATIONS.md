# Protocol & Platform Limitations Specification

This document clarifies the OS, compositor, and kernel boundaries that prevent a pure user-space implementation of **RDTP** from achieving 100% parity across all target platforms.

---

## 1. Linux (Wayland / GNOME Shell)
- **Lock-Screen vs. Capture Coupling:** Wayland compositors render what is currently on-screen; locking the physical seat (`loginctl lock-session`) causes `ScreenCast` on that session to stream the lock screen rather than the unlocked desktop.
- **Workaround:** Separate virtual sessions use `gnome-shell --headless --virtual-monitor` with a CoW `overlayfs` `$HOME`, keeping the physical seat independent.
- **Clipboard & Portal Permissions:** Unattended Wayland input/clipboard injection requires compositor-specific D-Bus APIs (`org.gnome.Mutter.RemoteDesktop`) or interactive portal consent on non-Mutter compositors.

## 2. FreeBSD
- **X11-Only Capture/Input:** Uses `Xlib` `GetImage` + `XTest` (or `Xvfb`), which does not capture hardware-accelerated Wayland compositors without a compositor-specific PipeWire/wlroots backend.
- **No Native `overlayfs` Parity:** FreeBSD uses `unionfs` / ZFS clones rather than Linux `overlayfs` for CoW `$HOME` isolation.

## 3. Darwin (macOS)
- **Single-User GUI Session:** macOS does not support spawning independent multi-user headless GUI sessions from user space; CoreGraphics (`CGDisplayCreateImage` / `CGEventPost`) operates on the active console session.
- **TCC / Privacy Gates:** Screen Recording and Accessibility permissions must be granted interactively in System Settings.

## 4. Windows
- **Multi-Session Kernel Restriction:** Windows restricts concurrent interactive user sessions to its built-in **Remote Desktop Services (RDS)** kernel session manager. A user-space `RDTP` server can only mirror/control the active console session directly.
- **Full Multi-Session Workaround:** Requires the **RDTP → MS-RDP Gateway Translator** (`--rdp-gateway`) to bridge `RDTP` clients into native RDS sessions.

## 5. Hardware & Codec Constraints
- **Software Tile Diffing:** `64×64` RGB24 dirty-tile diffing with `zlib` is CPU-bound; hardware-accelerated H.264/AV1 encoding (NVENC/VAAPI/VideoToolbox) is not yet implemented in the reference server.
