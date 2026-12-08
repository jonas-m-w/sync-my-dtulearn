import os
import subprocess
import sys
import threading
import json
import time

ENCRYPTED_SESSION_FILE = os.path.expanduser("~/.dtu_sync_session.json")


def _dpapi_encrypt(data_bytes: bytes) -> bytes:
    raise NotImplementedError()
def _dpapi_decrypt(encrypted_bytes: bytes) -> bytes:
    raise NotImplementedError()

def save_session_cookies(cookies_dict):
    try:
        raw_json = json.dumps(cookies_dict).encode("utf-8")
        # TODO encrypt
        # encrypted = _dpapi_encrypt(raw_json)
        with open(ENCRYPTED_SESSION_FILE, "wb") as f:
            f.write(raw_json)
    except Exception as e:
        print(f"[SECURITY] Failed to write session: {e}")

def load_session_cookies():
    if not os.path.exists(ENCRYPTED_SESSION_FILE):
        return None
    try:
        with open(ENCRYPTED_SESSION_FILE, "rb") as f:
            # TODO decrypt
            decrypted = f.read()
        # decrypted = _dpapi_decrypt(encrypted)
        return json.loads(decrypted.decode("utf-8"))
    except Exception:
        return None

def get_app_icon_path():
    raise NotImplementedError()

class MacOSPlatform:

    def initialize(self):
        pass
    
    # copied from WindowsPlatform - TODO: refactor to avoid code duplication
    def load_session_cookies(self):
        return load_session_cookies()
    
    # copied from WindowsPlatform - TODO: refactor to avoid code duplication
    def save_session_cookies(self, cookies_dict):
        save_session_cookies(cookies_dict)

    # TODO
    def set_window_icon(self, window, default=False):
        pass    

    def write_web_link(self, path, url):
        raise NotImplementedError()

    # copied from WindowsPlatform - TODO: refactor to avoid code duplication
    def launch_login_process(self):
        if getattr(sys, "frozen", False):
            command = [sys.executable, "--login"]
        else:
            entry_point = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "main.py"))
            command = [sys.executable, entry_point, "--login"]
        return subprocess.Popen(command)

    # copied from WindowsPlatform - TODO: refactor to avoid code duplication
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
                    raise NotImplementedError()

        threading.Thread(target=watcher, daemon=True).start()
        webview.start(private_mode=False)
