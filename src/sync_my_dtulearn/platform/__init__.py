import sys


def create_platform():
    if sys.platform == "win32":
        from .windows import WindowsPlatform

        return WindowsPlatform()
    raise RuntimeError(f"Sync-My-DTULearn does not support {sys.platform} yet.")
