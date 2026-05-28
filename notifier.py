from __future__ import annotations

import logging
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import TYPE_CHECKING

from jinja2 import BaseLoader, Environment

if TYPE_CHECKING:
    from analyzer import Analysis
    from config import AppConfig
    from scraper import RawListing

logger = logging.getLogger(__name__)

EMAIL_TEMPLATE = """<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <style>
    body { font-family: Arial, sans-serif; max-width: 600px; margin: 0 auto; color: #222; background: #f0f2f5; padding: 16px; }
    .header { background: #1877f2; color: white; padding: 18px 20px; border-radius: 8px 8px 0 0; }
    .header h1 { margin: 0 0 4px; font-size: 18px; }
    .header small { opacity: 0.85; font-size: 13px; }
    .card { background: white; border-radius: 0 0 8px 8px; overflow: hidden; box-shadow: 0 1px 3px rgba(0,0,0,0.15); }
    .image-wrap { text-align: center; background: #f5f5f5; padding: 12px; }
    .image-wrap img { max-width: 100%; max-height: 280px; object-fit: contain; border-radius: 4px; }
    .body { padding: 20px; }
    .price-row { display: flex; justify-content: space-between; align-items: baseline; margin-bottom: 12px; }
    .asking-price { font-size: 26px; font-weight: bold; }
    .resale-price { font-size: 16px; color: #2d7a2d; font-weight: bold; }
    .label { font-size: 11px; text-transform: uppercase; color: #888; letter-spacing: 0.5px; margin: 14px 0 4px; font-weight: bold; }
    .margin-bar { background: #e9ecef; border-radius: 4px; height: 8px; margin: 4px 0 6px; }
    .margin-fill { height: 8px; border-radius: 4px; background: linear-gradient(90deg, #28a745, #20c997); }
    .margin-text { font-size: 15px; font-weight: bold; }
    .pill { display: inline-block; padding: 2px 10px; border-radius: 999px; font-size: 12px; font-weight: bold; margin-left: 6px; vertical-align: middle; }
    .pill-high   { background: #d4edda; color: #155724; }
    .pill-medium { background: #fff3cd; color: #856404; }
    .pill-low    { background: #f8d7da; color: #721c24; }
    .platforms { margin: 4px 0; }
    .platform-tag { display: inline-block; background: #e8f0fe; color: #1a56db; padding: 3px 10px; border-radius: 4px; margin: 2px 4px 2px 0; font-size: 13px; }
    .reasoning { background: #f8f9fa; border-left: 3px solid #1877f2; padding: 10px 14px; font-size: 14px; border-radius: 0 4px 4px 0; line-height: 1.5; }
    .cta { display: block; margin: 20px 0 8px; background: #1877f2; color: white !important; text-align: center; padding: 13px; border-radius: 6px; text-decoration: none; font-weight: bold; font-size: 16px; }
    .footer { text-align: center; font-size: 11px; color: #aaa; padding: 12px 0 4px; }
  </style>
</head>
<body>
  <div class="header">
    <h1>Flip Alert: {{ listing.title }}</h1>
    <small>Search: "{{ listing.search_keyword }}"{% if listing.location %} &middot; {{ listing.location }}{% endif %}</small>
  </div>
  <div class="card">
    {% if listing.image_url %}
    <div class="image-wrap">
      <img src="{{ listing.image_url }}" alt="{{ listing.title }}">
    </div>
    {% endif %}
    <div class="body">
      <div class="price-row">
        <span class="asking-price">${{ "%.0f"|format(listing.price_cents / 100) }} <span style="font-size:14px;font-weight:normal;color:#666;">asking</span></span>
        <span class="resale-price">~${{ "%.0f"|format(analysis.resale_value_cents / 100) }} resale</span>
      </div>

      <div class="label">Estimated Profit Margin</div>
      <div class="margin-bar">
        <div class="margin-fill" style="width: {{ [analysis.profit_margin * 100, 100]|min|int }}%;"></div>
      </div>
      <span class="margin-text">{{ "%.0f"|format(analysis.profit_margin * 100) }}%</span>
      <span class="pill pill-{{ analysis.confidence }}">{{ analysis.confidence }} confidence</span>

      <div class="label">Best Places to Sell</div>
      <div class="platforms">
        {% for platform in analysis.where_to_sell %}
        <span class="platform-tag">{{ platform }}</span>
        {% endfor %}
      </div>

      <div class="label">Claude's Analysis</div>
      <div class="reasoning">{{ analysis.reasoning }}</div>

      <a href="{{ listing.url }}" class="cta">View Listing on Facebook Marketplace &rarr;</a>
    </div>
    <div class="footer">marketplace-bot &middot; Listing ID {{ listing.id }}</div>
  </div>
</body>
</html>"""


class NotificationError(Exception):
    pass


class EmailNotifier:
    def __init__(self, config: "AppConfig") -> None:
        self._config = config
        self._env = Environment(loader=BaseLoader())
        self._template = self._env.from_string(EMAIL_TEMPLATE)

    def send_alert(self, listing: "RawListing", analysis: "Analysis") -> None:
        margin_pct = int(analysis.profit_margin * 100)
        asking = listing.price_cents / 100
        resale = analysis.resale_value_cents / 100
        subject = (
            f"[Flip Alert] {listing.title} — "
            f"${asking:.0f} asking / ${resale:.0f} resale ({margin_pct}% margin)"
        )
        html = self._template.render(listing=listing, analysis=analysis)
        self._send(subject, html)
        logger.info(f"Alert email sent for listing {listing.id}: {listing.title}")

    def _send(self, subject: str, html: str) -> None:
        cfg = self._config
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = cfg.smtp_user
        msg["To"] = cfg.alert_email_to
        msg.attach(MIMEText(html, "html"))

        try:
            with smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=15) as server:
                server.ehlo()
                server.starttls()
                server.ehlo()
                server.login(cfg.smtp_user, cfg.smtp_password)
                server.sendmail(cfg.smtp_user, cfg.alert_email_to, msg.as_string())
        except smtplib.SMTPException as e:
            raise NotificationError(f"SMTP error sending alert: {e}") from e
        except OSError as e:
            raise NotificationError(f"Network error contacting SMTP server: {e}") from e
