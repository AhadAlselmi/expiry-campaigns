"""Store identity (colors, font, logo) and the "final ad" view.

The final ad view shows an approved ad the way customers will see it: the ad
image with its headline, text and price. It is used by the review page's
preview and by the preview.html written with each export.
"""

import html
from typing import Any, Callable, Iterable

from src.review_queue import ReviewEntry

DEFAULT_BRAND: dict[str, Any] = {
    "name": "",
    "logo": "",
    "colors": {
        "primary": "#74C7D0",
        "primary_dark": "#18656E",
        "on_primary": "#0B3A40",
        "background": "#EAF7F8",
        "text": "#1F2D30",
    },
    "font_family": "Tahoma, Arial, sans-serif",
}


def _e(value: Any) -> str:
    return html.escape(str(value), quote=True)


def brand_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """settings['brand'] with any missing value taken from DEFAULT_BRAND."""
    given = settings.get("brand") or {}
    return {
        **DEFAULT_BRAND,
        **given,
        "colors": {**DEFAULT_BRAND["colors"], **(given.get("colors") or {})},
    }


def css_variables(brand: dict[str, Any]) -> str:
    c = brand["colors"]
    return (
        ":root{"
        f"--primary:{c['primary']};--primary-dark:{c['primary_dark']};--on-primary:{c['on_primary']};"
        f"--bg:{c['background']};--text:{c['text']};--font:{brand['font_family']}"
        "}"
    )


def header_html(brand: dict[str, Any], logo_src: str, title: str, extra: str = "") -> str:
    logo = f'<img class="logo" src="{_e(logo_src)}" alt="{_e(brand["name"])}">' if logo_src else ""
    return f'<header>{logo}<div><h1>{_e(title)}</h1>{extra}</div></header>'


BASE_CSS = """
body{font-family:var(--font);font-size:20px;background:var(--bg);color:var(--text);margin:0}
header{background:var(--primary);color:var(--on-primary);padding:12px 24px;display:flex;
       align-items:center;gap:16px}
header .logo{width:64px;height:64px;border-radius:12px}
header h1{margin:0;font-size:30px}
header a{color:var(--on-primary);font-weight:bold}
main{max-width:1100px;margin:0 auto;padding:16px}
"""

FINAL_AD_CSS = """
.posts{display:grid;grid-template-columns:repeat(auto-fill,minmax(340px,1fr));gap:20px}
.post{background:#fff;border-radius:14px;overflow:hidden;box-shadow:0 2px 8px rgba(11,58,64,.12)}
.post .top{display:flex;align-items:center;gap:10px;padding:10px 14px}
.post .top img{width:36px;height:36px;border-radius:8px}
.post .top b{font-size:20px}
.post .ad{width:100%;aspect-ratio:1;object-fit:contain;display:block;background:#fff}
.post .text{padding:12px 16px 16px}
.post h2{margin:0 0 6px;font-size:26px;color:var(--primary-dark)}
.post p{margin:0 0 10px;line-height:1.5}
.post .price{font-size:22px}.post .price s{color:#7a7a7a}
.post .price b{color:#fff;background:var(--primary-dark);padding:2px 10px;border-radius:8px}
.empty{background:#fff;border-radius:10px;padding:20px}
"""


def final_ad_html(entry: ReviewEntry, brand: dict[str, Any], ad_src: str, logo_src: str,
                  currency: str) -> str:
    logo = f'<img src="{_e(logo_src)}" alt="">' if logo_src else ""
    old = f"<s>{_e(entry.original_price)}</s> " if entry.effective_percent > 0 else ""
    return f"""
<article class="post">
  <div class="top">{logo}<b>{_e(brand["name"])}</b></div>
  <img class="ad" src="{_e(ad_src)}" alt="{_e(entry.name_ar)}">
  <div class="text">
    <h2>{_e(entry.headline)}</h2>
    <p>{_e(entry.body)}</p>
    <div class="price">{old}<b>{_e(entry.final_price)} {_e(currency)}</b></div>
  </div>
</article>"""


def final_ads_page(entries: Iterable[ReviewEntry], brand: dict[str, Any],
                   ad_src: Callable[[ReviewEntry], str], logo_src: str, currency: str,
                   title: str, intro: str = "") -> str:
    posts = "".join(final_ad_html(e, brand, ad_src(e), logo_src, currency) for e in entries)
    body = f'<div class="posts">{posts}</div>' if posts else (
        '<p class="empty">لا توجد إعلانات معتمدة بعد. اعتمد إعلانًا من صفحة المراجعة ليظهر هنا.</p>'
    )
    return f"""<!DOCTYPE html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8"><title>{_e(title)}</title>
<style>{css_variables(brand)}{BASE_CSS}{FINAL_AD_CSS}</style></head>
<body>{header_html(brand, logo_src, title, intro)}<main>{body}</main></body></html>"""
