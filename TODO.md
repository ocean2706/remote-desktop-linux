# TODO — RDTP Roadmap & Enterprise Architecture

> **Project Context:** This project will be integrated into **molcajete6072** — see [molcajete6072-docs](https://github.com/ocean2706/molcajete6072-docs).

---

## 1. Remote Desktop Access Traversal & Web Access
- [ ] **NAT Traversal & Rendezvous (RustDesk-style):**
  - Peer ID registration + rendezvous/relay server so workstations behind NAT/CGNAT are reachable without port-forwarding.
  - Direct P2P hole-punching when possible, automatic encrypted relay fallback when blocked.
- [ ] **Web Browser Client (`wss://`):**
  - Browser-based RDTP client over WebSocket (`3390` / `443`) using WebCodecs / Canvas2D + `navigator.clipboard`.
- [ ] **Secured Access Considerations:**
  - End-to-end session encryption (ephemeral key exchange) so even the relay server cannot inspect screen/input/clipboard payloads.
  - Short-lived signed session tokens, device attestation, and automatic clipboard/file-transfer policy enforcement.

## 2. Self-Hosted Enterprise Traversal Server
- [ ] **Identity, RBAC & MFA:**
  - Enterprise SSO / LDAP / IPA / PAM integration + mandatory **TOTP (RFC 6238)** / hardware-key MFA.
  - Fine-grained access permissions (who can access which workstation/group, view-only vs. full-control, time-windowed access).
- [ ] **Session Governance & Audit:**
  - Owner consent prompts for shadowing, immutable audit logs (connect, disconnect, auth failures, file transfers), and admin kill-switch.

## 3. Secure VPN Layer & Network Segmentation (Boundaries)
- [ ] **Overlay VPN Layer (Draft):**
  - Integrate a WireGuard-based (or equivalent) zero-trust VPN mesh so RDTP traffic never traverses untrusted networks unencapsulated.
- [ ] **Multi-Boundary Network Segmentation:**
  - **Zone 1 (DMZ / Edge):** Public-facing traversal/relay & `wss://` gateway (no direct LAN routing).
  - **Zone 2 (Control Plane):** Auth, TOTP, RBAC, and SQLite/DB session broker.
  - **Zone 3 (Workstation / Server Enclaves):** Isolated VLANs/subnets per department or tenant; workstations only accept RDTP from the authenticated VPN/relay boundary.
  - **Zone 4 (Management / Audit):** Out-of-band logging and `session_ctl` administration.

## 4. Molcajete Unified Proxy & Routing Architecture
- [ ] **Unified RDTP Data Plane:** Browser ↔ `web-client-server` ↔ `molcajete-proxy` (Rust) speak `RDTP` (binary WebSocket or WebRTC); `molcajete-proxy` translates to target protocols (`rdtp`, `rdp`, `vnc`).
- [ ] **Text-Terminal Structured Logging:** Non-TTY command + output audit logging (PowerShell-style transcript) at the proxy/recorder, with optional `asciinema` replay.
- [ ] **Web Proxy Endpoint:** Sandboxed `<iframe>` in the browser backed by `molcajete-proxy`.
- [ ] **Single-Host Fast Path:** Auto-detect co-located `web-client-server` + `molcajete-proxy` and use Unix domain sockets / shared memory instead of TCP.
- [ ] **Proxy Chains & Gateways (Molcajete Routing):** Multi-hop proxy chaining to reach devices in deep segmented networks.
