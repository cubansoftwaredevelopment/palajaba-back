from __future__ import annotations

import json
import re
from html import escape
from typing import Any


SEO_DESCRIPTION_MAX_LENGTH = 160

SEO_PAGE_STYLE = """
      html.js .seo-store-page, html.js .seo-product-page { display: none !important; }
      .seo-store-page, .seo-product-page { max-width: 42rem; margin: 0 auto; padding: 1.25rem; font-family: Georgia, serif; color: #2d5016; line-height: 1.5; }
      .seo-store-page h1, .seo-product-page h1 { font-size: 1.75rem; margin-bottom: 0.5rem; }
      .seo-store-page h2, .seo-product-page h2 { font-size: 1.15rem; margin-top: 1.5rem; }
      .seo-store-page ul, .seo-product-page ul { padding-left: 1.25rem; }
      .seo-store-page li, .seo-product-page li { margin: 0.35rem 0; }
      .seo-store-page img, .seo-product-page img { max-width: 100%; height: auto; }
"""


def normalize_site_url(site_url: str) -> str:
    return site_url.strip().rstrip("/")


def truncate(text: str, limit: int) -> str:
    cleaned = re.sub(r"\s+", " ", text.strip())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 1].rstrip() + "…"


def format_price(amount: float, currency: str) -> str:
    rounded = int(amount) if float(amount).is_integer() else round(float(amount), 2)
    return f"{rounded} {currency.upper()}"


def discounted_price(amount: float, discount_percent: int | None) -> float:
    if not discount_percent:
        return float(amount)
    return round(float(amount) * (100 - int(discount_percent)) / 100, 2)


def json_ld_script(block: dict[str, Any]) -> str:
    return f'<script type="application/ld+json">{json.dumps(block, ensure_ascii=False)}</script>'


def seo_document(*, head: str, body: str, asset_tags: str = "") -> str:
    return f"""<!doctype html>
<html lang="es">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png" />
    <link rel="icon" href="/favicon.ico" sizes="48x48" />
    <link rel="icon" type="image/png" sizes="192x192" href="/favicon-192x192.png" />
    <link rel="icon" type="image/png" sizes="48x48" href="/favicon-48x48.png" />
    <link rel="icon" type="image/png" sizes="32x32" href="/favicon-32x32.png" />
    <link rel="icon" type="image/png" sizes="16x16" href="/favicon-16x16.png" />
    <link rel="manifest" href="/site.webmanifest" />
    <script>document.documentElement.classList.add('js')</script>
    <style>{SEO_PAGE_STYLE}
    </style>
    {head}
    {asset_tags}
  </head>
  <body>
    <div id="root">
      {body}
    </div>
  </body>
</html>
"""


def meta_head(
    *,
    title: str,
    description: str,
    canonical: str,
    og_image: str,
    json_ld_blocks: list[dict[str, Any]],
    og_type: str = "website",
) -> str:
    lines = [
        f"<title>{escape(title)}</title>",
        f'<meta name="description" content="{escape(description)}" />',
        '<meta name="robots" content="index, follow" />',
        f'<link rel="canonical" href="{escape(canonical)}" />',
        f'<meta property="og:type" content="{escape(og_type)}" />',
        '<meta property="og:site_name" content="Pa\' La Jaba" />',
        f'<meta property="og:url" content="{escape(canonical)}" />',
        f'<meta property="og:title" content="{escape(title)}" />',
        f'<meta property="og:description" content="{escape(description)}" />',
        f'<meta property="og:image" content="{escape(og_image)}" />',
        '<meta name="twitter:card" content="summary_large_image" />',
        f'<meta name="twitter:title" content="{escape(title)}" />',
        f'<meta name="twitter:description" content="{escape(description)}" />',
        f'<meta name="twitter:image" content="{escape(og_image)}" />',
    ]
    for block in json_ld_blocks:
        lines.append(json_ld_script(block))
    return "\n    ".join(lines)
