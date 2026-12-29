import sys

from xinghuan.window import run

if __name__ == "__main__":
    if sys.argv[1:] == ["--check"]:
        from xinghuan.diagnostics import run as check

        raise SystemExit(check())
    raise SystemExit(run())
