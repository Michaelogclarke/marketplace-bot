from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

import anthropic
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

if TYPE_CHECKING:
    from config import AppConfig
    from scraper import RawListing

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are an expert resale arbitrage analyst. You evaluate items listed on Facebook Marketplace and assess their profit potential for flipping.

You have deep knowledge of:
- eBay sold listings and typical resale prices for used items
- Category-specific depreciation and demand patterns
- Platform fees: eBay ~13%, Facebook Marketplace 5%, Craigslist 0%
- Shipping costs: typically $10–25 for small items, $30–80 for large items
- High-value flip categories: vintage electronics, name-brand tools, musical instruments, bikes, retro furniture, designer clothing

You ALWAYS respond with a single valid JSON object matching this exact schema and nothing else — no markdown, no explanation outside the JSON:
{
  "resale_value_cents": <integer, estimated resale price in US cents>,
  "profit_margin": <float 0.0–1.0, calculated as (resale - buy_price - fees - shipping) / resale>,
  "confidence": <"high"|"medium"|"low">,
  "where_to_sell": <array of strings, best platforms in priority order, e.g. ["eBay", "Craigslist"]>,
  "worth_flipping": <boolean, true only if profit_margin >= 0.25 AND confidence is "high" or "medium">,
  "reasoning": <string, 2-4 sentences explaining your estimate, key value signals, and any risks>
}"""

USER_PROMPT_TEMPLATE = """Analyze this Facebook Marketplace listing for flip potential:

TITLE: {title}
ASKING PRICE: ${price_dollars:.2f}
LOCATION: {location}
SEARCH CATEGORY: {category}
DESCRIPTION:
{description}

Step through your analysis:
1. What is this item likely worth on eBay based on recent sold listings?
2. What condition signals are in the title/description?
3. After platform fees (~13% eBay or 5% FB) and estimated shipping, what is net profit?
4. Is the asking price clearly below market, at market, or unclear?

Return ONLY the JSON object."""


@dataclass
class Analysis:
    listing_id: str
    resale_value_cents: int
    profit_margin: float
    confidence: str
    where_to_sell: list[str]
    reasoning: str
    worth_flipping: bool
    raw_response: str


class AnalysisError(Exception):
    pass


class ListingAnalyzer:
    def __init__(self, config: "AppConfig") -> None:
        self._client = anthropic.Anthropic(api_key=config.anthropic_api_key)
        self._model = config.anthropic_model

    def analyze(self, listing: "RawListing") -> Analysis:
        prompt = self._build_prompt(listing)
        logger.debug(f"Analyzing listing {listing.id}: {listing.title}")
        response_text = self._call_claude(prompt)
        analysis = self._parse_response(listing.id, response_text)
        logger.info(
            f"Analysis [{listing.id}]: margin={analysis.profit_margin:.0%} "
            f"confidence={analysis.confidence} flip={analysis.worth_flipping}"
        )
        return analysis

    def _build_prompt(self, listing: "RawListing") -> str:
        description = listing.description or "(no description provided)"
        if len(description) > 800:
            description = description[:800] + "…"
        return USER_PROMPT_TEMPLATE.format(
            title=listing.title,
            price_dollars=listing.price_cents / 100,
            location=listing.location or "unknown",
            category=listing.search_keyword or "general",
            description=description,
        )

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=4, max=60),
        retry=retry_if_exception_type(
            (anthropic.APIConnectionError, anthropic.RateLimitError, anthropic.InternalServerError)
        ),
        reraise=True,
    )
    def _call_claude(self, prompt: str) -> str:
        message = self._client.messages.create(
            model=self._model,
            max_tokens=512,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": prompt}],
        )
        return message.content[0].text  # type: ignore[union-attr]

    def _parse_response(self, listing_id: str, text: str) -> Analysis:
        # Strip accidental markdown fences
        clean = text.strip()
        for fence in ("```json", "```"):
            clean = clean.removeprefix(fence).removesuffix("```").strip()

        try:
            data = json.loads(clean)
        except json.JSONDecodeError as e:
            logger.error(f"Claude returned non-JSON for listing {listing_id}: {text!r}")
            raise AnalysisError(f"Failed to parse Claude response: {e}") from e

        try:
            return Analysis(
                listing_id=listing_id,
                resale_value_cents=int(data["resale_value_cents"]),
                profit_margin=float(data["profit_margin"]),
                confidence=str(data["confidence"]),
                where_to_sell=list(data["where_to_sell"]),
                reasoning=str(data["reasoning"]),
                worth_flipping=bool(data["worth_flipping"]),
                raw_response=clean,
            )
        except (KeyError, TypeError, ValueError) as e:
            logger.error(f"Claude response missing expected fields for {listing_id}: {data}")
            raise AnalysisError(f"Malformed analysis response: {e}") from e
