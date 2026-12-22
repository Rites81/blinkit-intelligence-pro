"""Entry point. No arguments: GUI. With --pins and --keywords: unattended run (log beside the report)."""
import argparse
import sys
from pathlib import Path


def cli(argv) -> int:
    from blinkit_app.engine import SPEEDS, Config, Engine
    from blinkit_app.models import now_iso, parse_keywords, parse_pins
    a = argparse.ArgumentParser()
    a.add_argument("--pins", required=True)
    a.add_argument("--keywords", required=True)
    a.add_argument("--out", type=Path, default=Path("Blinkit_Report.xlsx"))
    a.add_argument("--workers", type=int, default=2)
    a.add_argument("--speed", choices=list(SPEEDS), default="Normal")
    a.add_argument("--show-browser", action="store_true")
    o = a.parse_args(argv)
    pins, bad = parse_pins(o.pins)
    kws = parse_keywords(o.keywords)
    out = o.out.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out.with_suffix(".log"), "w", encoding="utf8", buffering=1) as log:
        if bad or not pins or not kws:
            log.write(f"Invalid input: PINs {bad}\n")
            return 2

        def emit(kind, data):
            if kind == "log":
                log.write(f"{now_iso()} {data[0].upper():5} {data[1]}\n")
        e = Engine(Config(kws, pins, out, o.workers, o.speed, not o.show_browser), emit)
        e.run()
        return 0 if e.done == e.total and not e.failures else 1


if __name__ == "__main__":
    if len(sys.argv) > 1:
        sys.exit(cli(sys.argv[1:]))
    from blinkit_app.gui import run_gui
    sys.exit(run_gui())
