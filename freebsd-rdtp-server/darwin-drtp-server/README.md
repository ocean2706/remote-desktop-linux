# Darwin (macOS) DRTP Server (`darwin-drtp-server`)

macOS/Darwin port of the Remote Desktop Terminal Protocol (`RDTP` / `RDT\x03`) server using CoreGraphics (`Quartz`).

## Dependencies (macOS)
```sh
pip3 install pyobjc-framework-Quartz pillow
```
*(Grant **Screen Recording** and **Accessibility** permissions to your terminal/Python binary in System Settings → Privacy & Security.)*

## Run
```sh
python3 -u rdp_server.py --console --port 3389
```
