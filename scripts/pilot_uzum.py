"""Bounded public HTML pilot: no LLM, database, Telegram or application actions."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.collectors.uzum_public import UzumPilotConfig, UzumPublicPilot  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Optional new JSON evidence file; existing files are never overwritten")
    parser.add_argument("--max-page", type=int, default=5)
    parser.add_argument("--max-details", type=int, default=5)
    args = parser.parse_args()
    if args.output and args.output.exists():
        parser.error("Output already exists; choose a new evidence file")
    result = UzumPublicPilot(UzumPilotConfig(max_page=args.max_page, max_detail_requests=args.max_details), log=print).run()
    result["checked_at"] = datetime.now(timezone.utc).isoformat()
    result["method"] = "Public ru HTML + published UI pagination; unchanged title/seniority/domain rules; no LLM scores"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as handle:
            json.dump(result, handle, ensure_ascii=False, indent=2)
    print("Strict candidates:", sum(row["strict_candidate"] for row in result["listing"]))
    for row in result["details"]:
        v = row["vacancy"]
        print(v["external_id"], v["title"], v["url"])
    return 1 if result["error"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
