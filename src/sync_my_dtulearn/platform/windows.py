import ctypes
import json
import os
import subprocess
import sys
import threading
import time
from ctypes import wintypes

ENCRYPTED_SESSION_FILE = os.path.expanduser("~/.dtu_sync_session.bin")


class DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi_encrypt(data_bytes: bytes) -> bytes:
    if sys.platform != "win32":
        raise RuntimeError("Windows DPAPI is only available on Windows.")
    blob_in = DATA_BLOB(len(data_bytes), ctypes.cast(ctypes.create_string_buffer(data_bytes), ctypes.POINTER(ctypes.c_char)))
    blob_out = DATA_BLOB()
    if ctypes.windll.crypt32.CryptProtectData(ctypes.byref(blob_in), "DTUSession", None, None, None, 0, ctypes.byref(blob_out)):
        encrypted = ctypes.string_at(blob_out.pbData, blob_out.cbData)
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)
        return encrypted
    raise RuntimeError("DPAPI encryption failed.")


def _dpapi_decrypt(encrypted_bytes: bytes) -> bytes:
    if sys.platform != "win32":
        raise RuntimeError("Windows DPAPI is only available on Windows.")
    blob_in = DATA_BLOB(len(encrypted_bytes), ctypes.cast(ctypes.create_string_buffer(encrypted_bytes), ctypes.POINTER(ctypes.c_char)))
    blob_out = DATA_BLOB()
    if ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)):
        decrypted = ctypes.string_at(blob_out.pbData, blob_out.cbData)
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)
        return decrypted
    raise RuntimeError("DPAPI decryption failed.")


def save_session_cookies(cookies_dict):
    try:
        raw_json = json.dumps(cookies_dict).encode("utf-8")
        encrypted = _dpapi_encrypt(raw_json)
        with open(ENCRYPTED_SESSION_FILE, "wb") as f:
            f.write(encrypted)
    except Exception as e:
        print(f"[SECURITY] Failed to write session: {e}")


def load_session_cookies():
    if not os.path.exists(ENCRYPTED_SESSION_FILE):
        return None
    try:
        with open(ENCRYPTED_SESSION_FILE, "rb") as f:
            encrypted = f.read()
        decrypted = _dpapi_decrypt(encrypted)
        return json.loads(decrypted.decode("utf-8"))
    except Exception:
        return None


def get_app_icon_path():
    candidates = [
        os.path.join(getattr(sys, "_MEIPASS", ""), "app_icon.ico"),
        os.path.join(os.path.dirname(sys.executable), "app_icon.ico"),
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "app_icon.ico"),
        os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "assets", "app_icon.ico")),
        os.path.join(os.getcwd(), "app_icon.ico"),
        os.path.join(os.getcwd(), "assets", "app_icon.ico"),
    ]
    for path in candidates:
        if path and os.path.exists(path):
            return path
    return None


class WindowsPlatform:
    web_link_extension = ".url"

    def initialize(self):
        if sys.platform != "win32":
            raise RuntimeError("The Windows platform services require Windows.")

        if getattr(sys, "frozen", False):
            app_root = os.path.dirname(sys.executable)
            for root, dirs, files in os.walk(app_root):
                for fname in files:
                    zone_stream = f"{os.path.join(root, fname)}:Zone.Identifier"
                    if os.path.exists(zone_stream):
                        try:
                            os.remove(zone_stream)
                        except Exception:
                            pass

            base_dir = getattr(sys, "_MEIPASS", app_root)
            internal_dir = os.path.join(app_root, "_internal")
            candidates = [
                os.path.join(base_dir, f"python3{sys.version_info.minor}.dll"),
                os.path.join(internal_dir, f"python3{sys.version_info.minor}.dll"),
                os.path.join(base_dir, "python3.dll"),
                os.path.join(internal_dir, "python3.dll"),
            ]
            for dll_path in candidates:
                if os.path.exists(dll_path):
                    os.environ["PYTHONNET_PYDLL"] = dll_path
                    break

        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("DTU.SyncMyDTULearn.v1")
        except Exception:
            pass

    def load_session_cookies(self):
        return load_session_cookies()

    def save_session_cookies(self, cookies_dict):
        save_session_cookies(cookies_dict)

    def set_window_icon(self, window, default=False):
        icon_path = get_app_icon_path()
        if not icon_path:
            return
        try:
            if default:
                window.iconbitmap(default=icon_path)
            else:
                window.iconbitmap(icon_path)
        except Exception:
            if default:
                try:
                    window.iconbitmap(icon_path)
                except Exception:
                    pass

    def write_web_link(self, path, url):
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"[InternetShortcut]\nURL={url}\n")

    def launch_login_process(self):
        if getattr(sys, "frozen", False):
            command = [sys.executable, "--login"]
        else:
            entry_point = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "main.py"))
            command = [sys.executable, entry_point, "--login"]
        return subprocess.Popen(command)

    def run_login_popup(self):
        import webview

        window = webview.create_window(
            title="Sync-My-DTULearn v1.2.0 - Sign In",
            url="https://learn.inside.dtu.dk/d2l/home",
            width=850,
            height=720,
        )

        def watcher():
            while True:
                time.sleep(1.0)
                try:
                    curr_url = window.get_current_url() or ""
                    if "d2l/home" in curr_url.lower() or "inside.dtu.dk" in curr_url.lower():
                        raw_cookies = window.get_cookies()
                        if not raw_cookies:
                            continue

                        cookie_dict = {}
                        for cookie in raw_cookies:
                            if hasattr(cookie, "items"):
                                for key, morsel in cookie.items():
                                    cookie_dict[key] = morsel.value if hasattr(morsel, "value") else str(morsel)
                            elif isinstance(cookie, dict):
                                name = cookie.get("name")
                                value = cookie.get("value")
                                if name and value is not None:
                                    cookie_dict[name] = value

                        if any("d2l" in key.lower() for key in cookie_dict):
                            self.save_session_cookies(cookie_dict)
                            time.sleep(0.5)
                            window.destroy()
                            break
                except Exception:
                    pass

        threading.Thread(target=watcher, daemon=True).start()
        webview.start(private_mode=False)
