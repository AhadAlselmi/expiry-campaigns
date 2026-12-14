"""Create the demo products CSV with expiry dates relative to the demo day.

Usage (from the project folder):
    .venv\\Scripts\\python scripts\\make_demo_data.py --all      # every product gets an ad
    .venv\\Scripts\\python scripts\\make_demo_data.py --mixed    # show every rule case
    add --date YYYY-MM-DD to prepare for another day (default: today, Riyadh time)

Then:
    .venv\\Scripts\\python -m src.cli build --csv data/demo_products.csv --force
"""

import argparse
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.config import load_settings, today_in  # noqa: E402
from src.demo_data import make_demo_csv  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--all", dest="mode", action="store_const", const="all",
                      help="every product has 1-3 days left")
    mode.add_argument("--mixed", dest="mode", action="store_const", const="mixed",
                      help="keep the sample's mix of cases")
    parser.add_argument("--date", type=date.fromisoformat, help="demo day (default: today)")
    args = parser.parse_args()

    settings = load_settings(ROOT / "settings.yaml")
    demo = settings["demo"]
    demo_day = args.date or today_in(settings["timezone"])
    out = ROOT / demo["output_csv"]
    count = make_demo_csv(
        ROOT / settings["paths"]["input_csv"], out, demo_day, args.mode,
        date.fromisoformat(str(demo["sample_reference_date"])),
    )
    print(f"wrote {count} products to {demo['output_csv']} (mode: {args.mode}, demo day: {demo_day})")
    print(f"next: .venv\\Scripts\\python -m src.cli build --csv {demo['output_csv']} --date {demo_day} --force")
    return 0


if __name__ == "__main__":
    sys.exit(main())
