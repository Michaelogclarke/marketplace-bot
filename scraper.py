from __future__ import annotations

import asyncio
import logging
import random
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urlencode

from playwright.async_api import BrowserContext, Page, async_playwright

if TYPE_CHECKING:
    from config import AppConfig, SearchConfig
    from database import Database

logger = logging.getLogger(__name__)

# Miles per km — FB radius filter uses miles internally
KM_TO_MILES = 0.621371

CATEGORY_SLUGS: dict[str, str] = {
    "bikes": "bikes",
    "electronics": "electronics",
    "furniture": "furniture",
    "clothing": "apparel",
    "apparel": "apparel",
    "tools": "tools",
    "vehicles": "vehicles",
    "musical_instruments": "musical_instruments",
    "home_goods": "home_goods",
    "sporting_goods": "sporting_goods",
    "baby_kids": "baby_kids",
    "toys_games": "toys_games",
    "books": "books",
}

USER_AGENTS = [
    (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/121.0.0.0 Safari/537.36"
    ),
]


class LoginError(Exception):
    pass


class ScraperError(Exception):
    pass


@dataclass
class RawListing:
    id: str
    url: str
    title: str
    price_cents: int
    location: str
    image_url: str
    description: str
    search_keyword: str


class MarketplaceScraper:
    def __init__(self, config: "AppConfig", db: "Database") -> None:
        self._config = config
        self._db = db
        self._playwright = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None

    async def __aenter__(self) -> "MarketplaceScraper":
        await self._init_browser()
        return self

    async def __aexit__(self, *args: object) -> None:
        if self._context:
            await self._context.close()
        if self._playwright:
            await self._playwright.stop()

    async def _init_browser(self) -> None:
        session_path = self._config.session_dir / "chromium_profile"
        session_path.mkdir(parents=True, exist_ok=True)

        self._playwright = await async_playwright().start()
        self._context = await self._playwright.chromium.launch_persistent_context(
            user_data_dir=str(session_path),
            headless=True,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-notifications",
            ],
            user_agent=random.choice(USER_AGENTS),
            viewport={"width": random.randint(1280, 1440), "height": 900},
            locale="en-US",
            timezone_id="America/New_York",
            permissions=[],
        )
        self._page = await self._context.new_page()

    async def ensure_logged_in(self) -> None:
        assert self._page is not None
        logger.debug("Checking Facebook session...")
        await self._page.goto("https://www.facebook.com/", wait_until="domcontentloaded", timeout=30000)
        await self._human_delay(1500, 3000)

        if await self._page.query_selector('input[name="email"]'):
            logger.info("Session expired — logging in")
            await self._perform_login(self._page)
        else:
            logger.info("Facebook session active")

    async def _perform_login(self, page: Page) -> None:
        await page.goto("https://www.facebook.com/login", wait_until="domcontentloaded", timeout=30000)
        await self._human_delay(1000, 2500)

        email_field = page.locator('input[name="email"]')
        await email_field.click()
        await self._human_delay(300, 700)
        for char in self._config.fb_email:
            await email_field.type(char, delay=random.randint(60, 130))

        await self._human_delay(400, 900)

        pass_field = page.locator('input[name="pass"]')
        await pass_field.click()
        await self._human_delay(200, 500)
        for char in self._config.fb_password:
            await pass_field.type(char, delay=random.randint(60, 130))

        await self._human_delay(600, 1500)
        await page.mouse.move(random.randint(100, 400), random.randint(300, 600))
        await self._human_delay(200, 500)
        await page.locator('button[name="login"]').click()
        await page.wait_for_load_state("networkidle", timeout=30000)

        if "login" in page.url or await page.query_selector('input[name="email"]'):
            raise LoginError(
                "Login failed. Check your FB_EMAIL and FB_PASSWORD in .env. "
                "If credentials are correct, Facebook may be showing a CAPTCHA — "
                "try logging in manually in a browser first to clear it."
            )
        logger.info("Login successful")

    async def search(self, search: "SearchConfig", max_pages: int = 3) -> list[RawListing]:
        assert self._page is not None
        results: list[RawListing] = []

        for page_num in range(max_pages):
            url = self._build_search_url(search, offset=page_num * 24)
            logger.debug(f"Scraping page {page_num + 1} for '{search.keyword}': {url}")

            try:
                raw = await self._scrape_search_page(self._page, url)
            except Exception as e:
                logger.warning(f"Failed to scrape page {page_num + 1} for '{search.keyword}': {e}")
                break

            if not raw:
                logger.debug(f"No listings found on page {page_num + 1}, stopping")
                break

            ids = [r.id for r in raw]
            unseen = set(self._db.get_unseen_ids(ids))

            if not unseen:
                logger.debug("All listings on this page already seen — stopping early")
                break

            new_listings = [r for r in raw if r.id in unseen]
            logger.info(f"'{search.keyword}' page {page_num + 1}: {len(raw)} listings, {len(new_listings)} new")
            results.extend(new_listings)

            if len(unseen) < len(raw):
                # Mix of new and seen — no point going deeper
                break

            if page_num < max_pages - 1:
                await self._human_delay(2000, 5000)

        # Fetch descriptions for new listings
        for listing in results:
            if not listing.description:
                try:
                    listing.description = await self._fetch_listing_detail(self._page, listing.url)
                    await self._human_delay(800, 2000)
                except Exception as e:
                    logger.warning(f"Could not fetch description for {listing.id}: {e}")

        return results

    async def _scrape_search_page(self, page: Page, url: str) -> list[RawListing]:
        await page.goto(url, wait_until="domcontentloaded", timeout=30000)
        await self._human_delay(2000, 4000)

        if "checkpoint" in page.url or ("login" in page.url and "marketplace" not in page.url):
            raise LoginError("Facebook redirected to checkpoint/login — session may be blocked")

        await self._scroll_to_load(page)

        anchors = await page.query_selector_all('a[href*="/marketplace/item/"]')
        listings: list[RawListing] = []
        seen_ids: set[str] = set()

        for anchor in anchors:
            try:
                listing = await self._parse_card(anchor, page)
                if listing and listing.id not in seen_ids:
                    seen_ids.add(listing.id)
                    listings.append(listing)
            except Exception as e:
                logger.debug(f"Skipping card parse error: {e}")
                continue

        return listings

    async def _parse_card(self, anchor, page: Page) -> RawListing | None:
        href: str = await anchor.get_attribute("href") or ""
        match = re.search(r"/marketplace/item/(\d+)", href)
        if not match:
            return None
        listing_id = match.group(1)
        full_url = f"https://www.facebook.com/marketplace/item/{listing_id}/"

        # Try aria-label first (often "Title, $Price")
        aria = await anchor.get_attribute("aria-label") or ""
        title = ""
        price_cents = 0

        if aria:
            # Extract price from aria-label
            price_match = re.search(r"\$[\d,]+", aria)
            if price_match:
                price_str = price_match.group(0).replace("$", "").replace(",", "")
                price_cents = int(float(price_str) * 100)
            # Title is everything before the price
            title = re.sub(r"\s*\$[\d,]+.*$", "", aria).strip()

        # Fallback: search for price text inside card
        if not price_cents:
            card_text = await anchor.inner_text()
            price_match = re.search(r"\$\s*([\d,]+)", card_text)
            if price_match:
                price_cents = int(float(price_match.group(1).replace(",", "")) * 100)

        # Fallback: grab title from first meaningful span/div text
        if not title:
            card_text = await anchor.inner_text()
            lines = [l.strip() for l in card_text.splitlines() if l.strip()]
            for line in lines:
                if not re.match(r"^\$[\d,]+", line) and len(line) > 3:
                    title = line
                    break

        if not title:
            return None

        # Image
        img = await anchor.query_selector("img")
        image_url = ""
        if img:
            image_url = await img.get_attribute("src") or ""

        # Location — look for text near the bottom of the card that isn't price/title
        location = ""
        card_text = await anchor.inner_text()
        lines = [l.strip() for l in card_text.splitlines() if l.strip()]
        for line in lines:
            if (
                line != title
                and not re.match(r"^\$", line)
                and not re.match(r"^\d+$", line)
                and len(line) > 2
                and len(line) < 60
            ):
                location = line
                break

        return RawListing(
            id=listing_id,
            url=full_url,
            title=title,
            price_cents=price_cents,
            location=location,
            image_url=image_url,
            description="",
            search_keyword="",  # set by caller
        )

    async def _fetch_listing_detail(self, page: Page, url: str) -> str:
        await page.goto(url, wait_until="domcontentloaded", timeout=30000)
        await self._human_delay(1500, 3000)

        # Try common selectors for the description block
        selectors = [
            '[data-testid="marketplace-pdp-seller-notes"]',
            'div[class*="x1iorvi4"]',  # FB obfuscated class (may change)
            'div[aria-label="Seller notes"] span',
        ]
        for sel in selectors:
            el = await page.query_selector(sel)
            if el:
                text = await el.inner_text()
                if text and len(text) > 5:
                    return text.strip()

        # Fallback: grab all text from main content area
        main = await page.query_selector("main")
        if main:
            text = await main.inner_text()
            # Trim to first 1000 chars to avoid scraping nav/sidebar
            return text[:1000].strip()

        return ""

    def _build_search_url(self, search: "SearchConfig", offset: int = 0) -> str:
        base = "https://www.facebook.com/marketplace/search"
        radius_miles = int(search.radius_km * KM_TO_MILES)

        params: dict[str, str | int] = {
            "query": search.keyword,
            "minPrice": search.min_price,
            "maxPrice": search.max_price,
            "deliveryMethod": "local_pick_up",
            "sortBy": "creation_time_descend",
            "radius": radius_miles,
            "exact": "false",
        }
        if offset:
            params["startIndex"] = offset

        if search.category:
            slug = CATEGORY_SLUGS.get(search.category, search.category)
            return f"https://www.facebook.com/marketplace/category/{slug}/?{urlencode(params)}"

        return f"{base}?{urlencode(params)}"

    async def _human_delay(self, min_ms: int = 800, max_ms: int = 3000) -> None:
        await asyncio.sleep(random.uniform(min_ms / 1000, max_ms / 1000))

    async def _scroll_to_load(self, page: Page) -> None:
        for _ in range(4):
            await page.evaluate("window.scrollBy(0, window.innerHeight * 0.8)")
            await asyncio.sleep(random.uniform(0.4, 0.9))
        await asyncio.sleep(1.0)
