"""Entry point for the packaged app (PyInstaller needs an absolute-import script).

    Polish.exe                         the tray app
    Polish.exe --uia-selftest [FILE]   create the UI Automation client, write OK/FAIL to FILE
                                       (default %TEMP%\\polish-uia-selftest.txt) and stdout, exit 0/1.
                                       Runs before Qt starts; used by the release build to check packaging.
"""
import os
import sys
import tempfile


def uia_selftest(argv) -> int:
    i = argv.index("--uia-selftest")
    out_path = argv[i + 1] if len(argv) > i + 1 else os.path.join(tempfile.gettempdir(), "polish-uia-selftest.txt")
    lines = []
    try:
        from wa_desktop.live.uia import selftest
        code = selftest(lines.append)
    except Exception as exc:  # e.g. not Windows, or comtypes missing from the bundle
        lines.append(f"FAIL {type(exc).__name__}: {exc}")
        code = 1
    text = "\n".join(lines) + "\n"
    try:
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(text)
    except OSError:
        pass
    if sys.stdout is not None:  # a windowed exe has no console
        try:
            sys.stdout.write(text)
            sys.stdout.flush()
        except (OSError, ValueError):
            pass
    return code


if __name__ == "__main__":
    if "--uia-selftest" in sys.argv:
        raise SystemExit(uia_selftest(sys.argv))
    from wa_desktop.app import main
    raise SystemExit(main())
