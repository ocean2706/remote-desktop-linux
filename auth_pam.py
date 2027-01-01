"""Linux PAM authentication helper (supports local users, SSSD, ipa-client, etc.)."""

import ctypes
import ctypes.util
from typing import Optional


class _PamMessage(ctypes.Structure):
    _fields_ = [("msg_style", ctypes.c_int), ("msg", ctypes.c_char_p)]


class _PamResponse(ctypes.Structure):
    _fields_ = [("resp", ctypes.c_char_p), ("resp_retcode", ctypes.c_int)]


_CONV_FUNC = ctypes.CFUNCTYPE(
    ctypes.c_int,
    ctypes.c_int,
    ctypes.POINTER(ctypes.POINTER(_PamMessage)),
    ctypes.POINTER(ctypes.POINTER(_PamResponse)),
    ctypes.c_void_p,
)


class _PamConv(ctypes.Structure):
    _fields_ = [("conv", _CONV_FUNC), ("appdata_ptr", ctypes.c_void_p)]


def authenticate_pam(username: str, password: str, service: str = "login") -> bool:
    """Authenticate username/password via libpam.so.0."""
    if not username or password is None:
        return False

    pam_lib_path = ctypes.util.find_library("pam")
    libc_path = ctypes.util.find_library("c")
    if not pam_lib_path or not libc_path:
        return False

    libpam = ctypes.CDLL(pam_lib_path)
    libc = ctypes.CDLL(libc_path)
    libc.calloc.restype = ctypes.c_void_p
    libc.strdup.restype = ctypes.c_char_p

    pw_bytes = password.encode("utf-8")

    @_CONV_FUNC
    def conv(n_messages, messages, p_response, _appdata):
        resp_array = ctypes.cast(
            libc.calloc(n_messages, ctypes.sizeof(_PamResponse)),
            ctypes.POINTER(_PamResponse),
        )
        for i in range(n_messages):
            style = messages[i].contents.msg_style
            if style in (1, 2):  # PAM_PROMPT_ECHO_OFF (1) / ECHO_ON (2)
                resp_array[i].resp = libc.strdup(pw_bytes)
                resp_array[i].resp_retcode = 0
        p_response[0] = resp_array
        return 0

    handle = ctypes.c_void_p()
    pam_conv = _PamConv(conv, None)

    rc = libpam.pam_start(
        service.encode("utf-8"),
        username.encode("utf-8"),
        ctypes.byref(pam_conv),
        ctypes.byref(handle),
    )
    if rc != 0:
        return False

    try:
        rc = libpam.pam_authenticate(handle, 0)
        if rc != 0:
            return False
        rc = libpam.pam_acct_mgmt(handle, 0)
        return rc == 0
    finally:
        libpam.pam_end(handle, rc)
