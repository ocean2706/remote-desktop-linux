# FreeBSD RDTP Server (`freebsd-rdtp-server`)

FreeBSD port of the Remote Desktop Terminal Protocol (`RDTP` / `RDT\x03`) server.

## Dependencies (FreeBSD)
```sh
sudo pkg install -y python3 py311-python-xlib xorg-vfbserver xclip
```

## Run
```sh
# Console mode (attach to existing X11 display :0)
python3 -u rdp_server.py --display :0 --console --port 3389

# Headless virtual session mode (Xvfb)
python3 -u rdp_server.py --headless --port 3389
```
