"""Static page that presents the project to people outside it.

The page is plain HTML with no server and no API calls, so any static host can
serve it. Discount numbers come from src/rules.py and the ads from the review
queue; nothing is typed in twice.
"""

from datetime import date
from decimal import Decimal
from typing import Any, Callable, Iterable

from src import rules
from src.brand import FINAL_AD_CSS, _e, css_variables, final_ad_html
from src.review_queue import REJECTED, ReviewEntry

DAY_LABELS = {1: "يوم واحد", 2: "يومان"}

STEPS = [
    ("ملف المنتجات", "يقرأ النظام جدولًا فيه المنتج وسعره وتكلفته وتاريخ انتهائه."),
    ("حساب الخصم", "قواعد ثابتة ومختبرة تحدد السعر حسب الأيام المتبقية."),
    ("تصميم الإعلان", "توضع صورة المنتج كما هي على قالب بألوان الهوية."),
    ("كتابة النص", "يكتب الذكاء الاصطناعي نصًا عربيًا، ثم يمر بفحص آلي."),
    ("مراجعة إنسان", "يعدّل المراجع الإعلان أو يعتمده أو يرفضه."),
    ("التصدير", "تُفحص الإعلانات المعتمدة مرة أخيرة، ثم تخرج جاهزة للنشر."),
]

PRINCIPLES = [
    ("السعر لا يحسبه الذكاء الاصطناعي", "الأسعار من قواعد واضحة في الكود، ولكل قاعدة اختبار."),
    ("الخصم لا ينزل بالسعر تحت التكلفة", "إذا نزل عنها رُفع إليها، وظهر تنبيه للمراجع."),
    ("النسبة المعلنة هي الحقيقية", "تُحسب من السعر النهائي وتُقرّب إلى الأسفل، فلا يبالغ الإعلان."),
    ("لا يُصدَّر إعلان دون موافقة إنسان", "والمنتج المنتهي يُستبعد حتى لو سبق اعتماده."),
]

SITE_CSS = """
*{box-sizing:border-box}
body{font-family:var(--font);font-size:18px;line-height:1.7;background:var(--bg);color:var(--text);margin:0}
.wrap{max-width:1100px;margin:0 auto;padding:0 16px}
.hero{background:var(--primary);color:var(--on-primary);padding:48px 0}
.hero .wrap{display:flex;align-items:center;gap:28px;flex-wrap:wrap}
.hero img{width:112px;height:112px;border-radius:20px}
.hero div div{flex:1;min-width:260px}
.hero h1{margin:0 0 8px;font-size:clamp(28px,5vw,44px);line-height:1.3}
.hero p{margin:0;font-size:20px;max-width:36em}
.notice{background:var(--on-primary);color:#fff;font-size:16px;padding:10px 0}
section{padding:36px 0 8px}
section>h2{margin:0 0 12px;font-size:28px;line-height:1.4;color:var(--primary-dark)}
.steps{list-style:none;counter-reset:s;margin:0;padding:0;display:grid;gap:16px;
       grid-template-columns:repeat(auto-fit,minmax(min(100%,300px),1fr))}
.steps li{counter-increment:s;background:#fff;border-radius:14px;padding:16px 18px}
.steps b{display:block;font-size:20px;color:var(--primary-dark)}
.steps b::before{content:counter(s) ". "}
.scroll{overflow-x:auto}
table{border-collapse:collapse;background:#fff;border-radius:14px;overflow:hidden;width:100%;max-width:560px}
th,td{padding:10px 18px;text-align:start;border-bottom:1px solid var(--bg)}
th{background:var(--primary-dark);color:#fff}
.roadmap{max-width:none}
.roadmap th[scope=row]{background:none;color:var(--primary-dark)}
dl{margin:0;display:grid;gap:14px 32px;grid-template-columns:repeat(auto-fit,minmax(min(100%,420px),1fr))}
dt{font-weight:bold;font-size:20px;color:var(--primary-dark)}dd{margin:0}
.shot{display:block;width:100%;border-radius:14px;border:1px solid var(--primary)}
.posts{grid-template-columns:repeat(auto-fill,minmax(min(100%,300px),1fr))}
footer{margin-top:40px;background:var(--on-primary);color:#fff;padding:24px 0}
footer p{margin:0}
"""


def showable(entries: Iterable[ReviewEntry]) -> list[ReviewEntry]:
    """Ads fit to show: has copy, no automatic copy issues, not rejected."""
    return [e for e in entries
            if e.headline and e.body and not e.copy_issues and e.status != REJECTED]


def rules_table() -> str:
    rows = "".join(
        f"<tr><td>{DAY_LABELS.get(days, f'{days} أيام')}</td><td>{percent}%</td></tr>"
        for days, percent in sorted(rules.DISCOUNT_BY_DAYS_LEFT.items(), reverse=True)
    )
    return f"<table><tr><th>المتبقي على الانتهاء</th><th>الخصم</th></tr>{rows}</table>"


def floor_example(entries: Iterable[ReviewEntry], currency: str) -> str:
    """One real case where the cost floor changed the price, if there is one."""
    for e in entries:
        if e.cost_floor_applied and Decimal(e.final_price) < Decimal(e.original_price):
            return (f"<p>مثال: {_e(e.name_ar)} سعره {_e(e.original_price)} {_e(currency)}. خصم {e.tier_percent}% "
                    f"يجعله {_e(e.discounted_price)}، وهذا أقل من تكلفته، فيُعرض بـ {_e(e.final_price)} "
                    f"ويُكتب في الإعلان خصم {e.effective_percent}% فقط.</p>")
    return ""


def roadmap_table(rows: Iterable[dict[str, str]]) -> str:
    body = "".join(f'<tr><th scope="row">{_e(r["topic"])}</th><td>{_e(r["today"])}</td><td>{_e(r["later"])}</td></tr>'
                   for r in rows)
    return f'<table class="roadmap"><tr><td></td><th>اليوم</th><th>لاحقًا</th></tr>{body}</table>'


def site_page(entries: Iterable[ReviewEntry], brand: dict[str, Any], site: dict[str, Any],
              ad_src: Callable[[ReviewEntry], str], logo_src: str, screenshot_src: str,
              currency: str, reference_date: date) -> str:
    ads = showable(entries)
    page_brand = {**brand, "font_family": site["font_family"]}
    logo = f'<img src="{_e(logo_src)}" alt="شعار {_e(brand["name"])}">' if logo_src else ""
    steps = "".join(f"<li><b>{t}</b>{d}</li>" for t, d in STEPS)
    principles = "".join(f"<div><dt>{t}</dt><dd>{d}</dd></div>" for t, d in PRINCIPLES)
    posts = "".join(final_ad_html(e, brand, ad_src(e), logo_src, currency) for e in ads)
    shot = (f'<section><h2>صفحة المراجعة</h2><img class="shot" src="{_e(screenshot_src)}" '
            f'alt="صفحة المراجعة وفيها الإعلانات وأزرار الاعتماد والرفض"></section>') if screenshot_src else ""
    return f"""<!DOCTYPE html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex">
<title>{_e(site["title"])}</title>
<link rel="stylesheet" href="{_e(site["font_url"])}">
<style>{css_variables(page_brand)}{FINAL_AD_CSS}{SITE_CSS}</style></head>
<body>
<div class="notice"><div class="wrap">{_e(site["disclaimer"])}</div></div>
<div class="hero"><div class="wrap">{logo}<div><h1>{_e(site["title"])}</h1><p>{_e(site["tagline"])}</p></div></div></div>
<main class="wrap">
<section><h2>المشكلة</h2><p>المنتج القريب من الانتهاء أمامه أيام قليلة ليُباع. وتجهيز إعلان له يدويًا يحتاج حساب سعر
وتصميمًا ونصًا ومراجعة، وقد ينتهي المنتج قبل أن يصل إعلانه إلى العميل.</p></section>
<section><h2>كيف يعمل النظام</h2><ol class="steps">{steps}</ol></section>
<section><h2>قواعد الخصم</h2><div class="scroll">{rules_table()}</div>{floor_example(ads, currency)}</section>
<section><h2>ضوابط السعر والنشر</h2><dl>{principles}</dl></section>
{shot}
<section><h2>نماذج من الإعلانات</h2><p>إعلانات أنتجها النظام من بيانات تجريبية بتاريخ {reference_date:%d/%m/%Y}.
الأسعار والتواريخ للعرض فقط.</p><div class="posts">{posts}</div></section>
<section><h2>الوضع الحالي والخطوات القادمة</h2><div class="scroll">{roadmap_table(site["roadmap"])}</div><p>{_e(site["future"])}</p></section>
</main>
<footer><div class="wrap"><p>{_e(site["disclaimer"])}</p></div></footer>
</body></html>"""
