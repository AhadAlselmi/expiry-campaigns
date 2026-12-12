"""Generate Arabic ad copy for campaign items with Claude.

The model only receives facts computed elsewhere (prices and the effective
discount come from src/rules.py via item.pricing). Every generated text is
checked locally; problems are returned as `issues` for the human reviewer,
never silently accepted or dropped.
"""

import json
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

import anthropic
from dotenv import load_dotenv

from src.formatting import format_date, format_price
from src.loader import CampaignItem

FALLBACK_BETA = "server-side-fallback-2026-07-01"

COPY_SCHEMA = {
    "type": "object",
    "properties": {
        "headline": {"type": "string"},
        "body": {"type": "string"},
    },
    "required": ["headline", "body"],
    "additionalProperties": False,
}

SYSTEM_PROMPT = """\
You write short ad copy in Arabic (Modern Standard Arabic) for a Saudi grocery \
store's near-expiry discount campaign. The copy appears next to an ad image that \
already shows the product, the prices and the discount.

Write warm, persuasive copy that is strictly truthful:
- Use only the facts in the request. If you mention a number, it must be exactly \
one of the given values (discount percent, prices in SAR, expiry date, days left).
- Do not make claims that cannot be verified: no superlatives about prices or the \
store (for example "أفضل سعر في المملكة" or "الأرخص"), no health or quality \
guarantees, no invented stock limits or deadlines.
- The product is close to its expiry date. Be honest about it: present it as a \
chance to buy now at a lower price for use before the expiry date. Never imply a \
long shelf life.
- If the request says there is no discount, do not mention a discount.
- No emojis and no hashtags.

Return a headline of at most 8 words and a body of at most {max_body_words} words."""


class CopyGenerationError(RuntimeError):
    """The model did not return usable copy for one item."""


@dataclass
class CopyResult:
    sku: str
    headline: str
    body: str
    model: str                       # model that actually answered (may be a fallback)
    issues: list[str] = field(default_factory=list)


@dataclass
class CopyFailure:
    sku: str
    error: str


def make_client() -> anthropic.Anthropic:
    """Client with credentials from the environment (.env is loaded if present)."""
    load_dotenv()
    return anthropic.Anthropic()


def build_facts(item: CampaignItem) -> str:
    p = item.pricing
    lines = [
        f"Product name: {item.name_ar}",
        f"Original price: {format_price(p.original_price)} SAR",
        f"Campaign price: {format_price(p.final_price)} SAR",
    ]
    if p.effective_percent > 0:
        lines.append(f"Discount: {p.effective_percent}%")
    else:
        lines.append("Discount: none (the price is not reduced; do not mention a discount)")
    lines += [
        f"Expiry date: {format_date(item.expiry_date)}",
        f"Days left before expiry: {item.days_left}",
    ]
    return "\n".join(lines)


# --- local checks ------------------------------------------------------------

_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫", "01234567890123456789.")
_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_DIACRITICS = re.compile(r"[ً-ْـ]")  # tashkeel and tatweel


def _numbers(text: str) -> set[Decimal]:
    found = set()
    for match in _NUMBER.findall(text.translate(_DIGITS)):
        try:
            found.add(Decimal(match))
        except InvalidOperation:
            pass
    return found


def _normalize(text: str) -> str:
    return _DIACRITICS.sub("", text)


def allowed_numbers(item: CampaignItem) -> set[Decimal]:
    p = item.pricing
    allowed = {
        p.original_price,
        p.final_price,
        Decimal(item.days_left),
        Decimal(item.expiry_date.day),
        Decimal(item.expiry_date.month),
        Decimal(item.expiry_date.year),
    }
    if p.effective_percent > 0:
        allowed.add(Decimal(p.effective_percent))
    return allowed | _numbers(item.name_ar)


def check_copy(headline: str, body: str, item: CampaignItem, cfg: dict[str, Any]) -> list[str]:
    """Return problems for the reviewer; an empty list means no problem was found."""
    issues = []
    if not headline.strip():
        issues.append("empty headline")
    if not body.strip():
        issues.append("empty body")

    text = _normalize(f"{headline}\n{body}")
    for phrase in cfg.get("forbidden_phrases", []):
        if _normalize(phrase) in text:
            issues.append(f"forbidden phrase: {phrase}")

    unknown = _numbers(text) - allowed_numbers(item)
    if unknown:
        listed = ", ".join(sorted(str(n) for n in unknown))
        issues.append(f"numbers not in the product facts: {listed}")

    max_words = int(cfg.get("max_body_words", 0))
    words = len(body.split())
    if max_words and words > max_words:
        issues.append(f"body too long: {words} words (max {max_words})")
    return issues


# --- generation --------------------------------------------------------------

def generate_copy(item: CampaignItem, cfg: dict[str, Any], client: anthropic.Anthropic) -> CopyResult:
    """Generate and check copy for one item. `cfg` is the copy_generator settings section."""
    response = client.beta.messages.create(
        model=cfg["model"],
        max_tokens=int(cfg["max_tokens"]),
        betas=[FALLBACK_BETA],
        fallbacks="default",  # on a safety refusal the API retries on a fallback model
        output_config={
            "effort": cfg["effort"],
            "format": {"type": "json_schema", "schema": COPY_SCHEMA},
        },
        system=SYSTEM_PROMPT.format(max_body_words=cfg["max_body_words"]),
        messages=[{"role": "user", "content": build_facts(item)}],
    )

    if response.stop_reason == "refusal":
        category = getattr(response.stop_details, "category", None)
        raise CopyGenerationError(f"model refused (category: {category})")
    if response.stop_reason == "max_tokens":
        raise CopyGenerationError("response was cut off (max_tokens reached)")

    text = next((b.text for b in response.content if b.type == "text"), None)
    if text is None:
        raise CopyGenerationError("response contained no text")
    try:
        data = json.loads(text)
        headline, body = str(data["headline"]).strip(), str(data["body"]).strip()
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise CopyGenerationError(f"response was not the expected JSON: {exc}") from exc

    return CopyResult(
        sku=item.sku,
        headline=headline,
        body=body,
        model=response.model,
        issues=check_copy(headline, body, item, cfg),
    )


def generate_all(
    items: list[CampaignItem], cfg: dict[str, Any], client: anthropic.Anthropic
) -> tuple[list[CopyResult], list[CopyFailure]]:
    """Generate copy for every item. A failure on one item does not stop the others,
    except credential and permission errors, which would fail every item the same way."""
    results, failures = [], []
    for item in items:
        try:
            results.append(generate_copy(item, cfg, client))
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError):
            raise
        except CopyGenerationError as exc:
            failures.append(CopyFailure(item.sku, str(exc)))
        except anthropic.APIStatusError as exc:
            failures.append(CopyFailure(item.sku, f"API error {exc.status_code}: {exc.message}"))
        except anthropic.APIConnectionError as exc:
            failures.append(CopyFailure(item.sku, f"connection error: {exc}"))
    return results, failures
