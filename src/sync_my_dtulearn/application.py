import multiprocessing
import sys

from .platform import create_platform


def main(argv=None):
    """Initialize platform services and launch the selected application mode."""
    multiprocessing.freeze_support()
    args = sys.argv[1:] if argv is None else argv
    platform = create_platform()
    platform.initialize()

    if "--login" in args:
        platform.run_login_popup()
        return

    from .gui import DTUSyncApp

    app = DTUSyncApp(platform)
    app.mainloop()
