from __future__ import annotations

import asyncio
import logging
import time
from typing import Optional

from analyzer import Analysis, AnalysisError, ListingAnalyzer
from config import AppConfig, SearchConfig
from database import Database
from notifier import DiscordNotifier, NotificationError
from scraper import LoginError, MarketplaceScraper, RawListing

logger = logging.getLogger(__name__)

# Pause between Claude API calls to stay within rate limits
INTER_LISTING_DELAY = 1.5


class MarketplaceBot:
    def __init__(self, config: AppConfig, dry_run: bool = False) -> None:
        self._config = config
        self._dry_run = dry_run
        self._db = Database(config.db_path)
        self._analyzer = ListingAnalyzer(config)
        self._notifier = DiscordNotifier(config)

    def run_once(self) -> None:
        asyncio.run(self._run_once_async())

    async def _run_once_async(self) -> None:
        enabled = [s for s in self._config.searches if s.enabled]
        if not enabled:
            logger.warning("No enabled searches found in searches.yaml — nothing to do")
            return

        try:
            async with MarketplaceScraper(self._config, self._db) as scraper:
                await scraper.ensure_logged_in()
                for search in enabled:
                    await self._process_search(scraper, search)
        except LoginError as e:
            logger.error(f"Login failed: {e}")
            raise

    async def _process_search(
        self, scraper: MarketplaceScraper, search: SearchConfig
    ) -> None:
        run_id = self._db.start_run(search.keyword)
        found = new = alerts = 0
        error: Optional[str] = None

        try:
            listings = await scraper.search(search)
            found = len(listings)

            for listing in listings:
                listing.search_keyword = search.keyword
                self._db.mark_seen(listing)
                new += 1

                analysis = self._analyze_safely(listing)
                if analysis is None:
                    continue

                self._db.save_analysis(listing.id, analysis)

                if analysis.worth_flipping:
                    if self._dry_run:
                        logger.info(
                            f"[DRY RUN] Would alert: {listing.title} "
                            f"@ ${listing.price_cents/100:.0f} → "
                            f"{analysis.profit_margin:.0%} margin ({analysis.confidence} confidence)"
                        )
                    else:
                        try:
                            self._notifier.send_alert(listing, analysis)
                            self._db.mark_alerted(listing.id)
                            alerts += 1
                        except NotificationError as e:
                            logger.error(f"Failed to send alert for {listing.id}: {e}")
                else:
                    logger.debug(
                        f"Skipping {listing.id}: margin={analysis.profit_margin:.0%} "
                        f"confidence={analysis.confidence}"
                    )

                time.sleep(INTER_LISTING_DELAY)

        except LoginError:
            raise  # let caller handle session issues
        except Exception as e:
            error = str(e)
            logger.exception(f"Error processing search '{search.keyword}'")
        finally:
            self._db.end_run(run_id, found, new, alerts, error)
            logger.info(
                f"Search '{search.keyword}' complete: "
                f"{found} new listings, {alerts} alerts sent"
            )

    def _analyze_safely(self, listing: RawListing) -> Optional[Analysis]:
        try:
            return self._analyzer.analyze(listing)
        except AnalysisError as e:
            logger.warning(f"Analysis failed for {listing.id} ({listing.title}): {e}")
            # Mark as analyzed so we don't retry endlessly
            from analyzer import Analysis as A
            dummy = A(
                listing_id=listing.id,
                resale_value_cents=0,
                profit_margin=0.0,
                confidence="low",
                where_to_sell=[],
                reasoning=f"Analysis failed: {e}",
                worth_flipping=False,
                raw_response="",
            )
            self._db.save_analysis(listing.id, dummy)
            return None

    def run_loop(self) -> None:
        logger.info(
            f"Starting bot loop — polling every {self._config.poll_interval_minutes} minutes"
        )
        if self._dry_run:
            logger.info("DRY RUN mode — no emails will be sent")

        while True:
            start = time.monotonic()
            try:
                self.run_once()
            except LoginError:
                sleep_secs = self._config.poll_interval_minutes * 60 * 10
                logger.error(
                    f"Login blocked — sleeping {sleep_secs/60:.0f} minutes before retry"
                )
                time.sleep(sleep_secs)
                continue
            except KeyboardInterrupt:
                raise
            except Exception as e:
                logger.exception(f"Unexpected error in bot loop: {e}")

            elapsed = time.monotonic() - start
            sleep_secs = max(0, self._config.poll_interval_minutes * 60 - elapsed)
            logger.info(f"Cycle done in {elapsed:.0f}s. Next run in {sleep_secs:.0f}s.")
            time.sleep(sleep_secs)

    def close(self) -> None:
        self._db.close()
