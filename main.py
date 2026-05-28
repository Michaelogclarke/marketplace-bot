from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from bot import MarketplaceBot
from config import load_config


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Facebook Marketplace Flipping Bot",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python main.py --once --dry-run       # test run, no emails sent
  python main.py --once                 # single cycle with email alerts
  python main.py                        # run continuously every POLL_INTERVAL_MINUTES
  python main.py --config /path/.env    # use a different .env file
        """,
    )
    parser.add_argument(
        "--config",
        default=".env",
        metavar="PATH",
        help="Path to .env file (default: .env)",
    )
    parser.add_argument(
        "--searches",
        default="searches.yaml",
        metavar="PATH",
        help="Path to searches.yaml (default: searches.yaml)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Analyze listings but do not send email alerts",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run one cycle then exit (default: run continuously)",
    )
    parser.add_argument(
        "--log-level",
        default=None,
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Override log level from .env",
    )
    args = parser.parse_args()

    try:
        config = load_config(args.config, args.searches)
    except ValueError as e:
        print(f"Configuration error: {e}", file=sys.stderr)
        sys.exit(1)

    if args.log_level:
        config.log_level = args.log_level

    Path("logs").mkdir(exist_ok=True)
    logging.basicConfig(
        level=getattr(logging, config.log_level, logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler("logs/bot.log"),
        ],
    )

    bot = MarketplaceBot(config, dry_run=args.dry_run)
    try:
        if args.once:
            bot.run_once()
        else:
            bot.run_loop()
    except KeyboardInterrupt:
        logging.getLogger(__name__).info("Shutting down — goodbye")
    finally:
        bot.close()


if __name__ == "__main__":
    main()
