import json
import os
import re
import tempfile

CONFIG_FILE = os.path.expanduser("~/.dtu_sync_config.json")
DEFAULT_TARGET_DIR = os.path.expanduser("~/DTU_Courses")

def format_size(bytes_num: int) -> str:
    if bytes_num is None or bytes_num < 0:
        return "Unknown size"
    for unit in ["B", "KB", "MB", "GB"]:
        if bytes_num < 1024.0:
            return f"{bytes_num:.1f} {unit}"
        bytes_num /= 1024.0
    return f"{bytes_num:.1f} TB"

def sanitize(name: str) -> str:
    clean = re.sub(r'[\/\\:*?"<>|]', "_", str(name or "")).strip()
    clean = re.sub(r"^\.+", "_", clean)
    return re.sub(r"\s+", " ", clean) or "unnamed"

def safe_join(base_dir: str, *paths: str) -> str:
    base_dir = os.path.abspath(base_dir)
    target = os.path.abspath(os.path.join(base_dir, *paths))
    if os.path.commonpath([base_dir, target]) != base_dir:
        raise ValueError(f"Path traversal detected: {target} is outside {base_dir}")
    return target

def write_json_atomic(path, data):
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(
        dir=directory,
        prefix=f".{os.path.basename(path)}.",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_path, path)
    except Exception:
        try:
            os.remove(temp_path)
        except OSError:
            pass
        raise

def load_config():
    defaults = {"target_dir": DEFAULT_TARGET_DIR, "excluded_courses": []}
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                return {**defaults, **json.load(f)}
        except Exception:
            pass
    return defaults

def save_config(cfg):
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
    except Exception:
        pass
