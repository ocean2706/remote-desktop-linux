# Remmina Plugin for Linux RDP (`LINUXRDP`)

Native Remmina C protocol plugin for the custom `RDP\x03` wire protocol (`rdp_server.py`).

## Build & Install on Fedora

Install Remmina & GTK3 development headers:

```bash
sudo dnf install -y remmina-devel gtk3-devel zlib-devel cmake gcc
```

Build and install into `/usr/lib64/remmina/plugins/`:

```bash
cd remmina-plugin-linuxrdp
cmake -B build
cmake --build build
sudo cmake --install build
```

Then restart Remmina and create a new connection using protocol **`LINUXRDP`** (`server`: `192.168.110.162`, `port`: `3389`).
