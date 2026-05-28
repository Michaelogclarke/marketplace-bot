from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from analyzer import Analysis
    from config import AppConfig
    from scraper import RawListing

logger = logging.getLogger(__name__)

CONFIDENCE_COLORS = {
    "high":   0x2ECC71,  # green
    "medium": 0xF39C12,  # yellow/orange
    "low":    0xE74C3C,  # red
}


class NotificationError(Exception):
    pass


class DiscordNotifier:
    def __init__(self, config: "AppConfig") -> None:
        self._webhook_url = config.discord_webhook_url

    def send_alert(self, listing: "RawListing", analysis: "Analysis") -> None:
        payload = self._build_payload(listing, analysis)
        self._post(payload)
        logger.info(f"Discord alert sent for listing {listing.id}: {listing.title}")

    def _build_payload(self, listing: "RawListing", analysis: "Analysis") -> dict:
        margin_pct = int(analysis.profit_margin * 100)
        asking = listing.price_cents / 100
        resale = analysis.resale_value_cents / 100
        color = CONFIDENCE_COLORS.get(analysis.confidence, 0x95A5A6)
        platforms = ", ".join(analysis.where_to_sell) if analysis.where_to_sell else "—"

        embed: dict = {
            "title": f"🔁 Flip Alert: {listing.title}",
            "url": listing.url,
            "color": color,
            "description": f"> {analysis.reasoning}",
            "fields": [
                {
                    "name": "💰 Asking Price",
                    "value": f"**${asking:.0f}**",
                    "inline": True,
                },
                {
                    "name": "📈 Est. Resale",
                    "value": f"**~${resale:.0f}**",
                    "inline": True,
                },
                {
                    "name": "📊 Profit Margin",
                    "value": f"**{margin_pct}%**",
                    "inline": True,
                },
                {
                    "name": "🎯 Confidence",
                    "value": analysis.confidence.capitalize(),
                    "inline": True,
                },
                {
                    "name": "🛒 Best Platforms",
                    "value": platforms,
                    "inline": True,
                },
                {
                    "name": "🔍 Search",
                    "value": f'"{listing.search_keyword}"',
                    "inline": True,
                },
            ],
            "footer": {
                "text": f"marketplace-bot • ID {listing.id}"
                + (f" • {listing.location}" if listing.location else ""),
            },
        }

        if listing.image_url:
            embed["image"] = {"url": listing.image_url}

        return {"embeds": [embed]}

    def _post(self, payload: dict) -> None:
        data = json.dumps(payload).encode()
        req = urllib.request.Request(
            self._webhook_url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                if resp.status not in (200, 204):
                    raise NotificationError(f"Discord webhook returned HTTP {resp.status}")
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")
            raise NotificationError(f"Discord webhook HTTP {e.code}: {body}") from e
        except urllib.error.URLError as e:
            raise NotificationError(f"Discord webhook network error: {e.reason}") from e
