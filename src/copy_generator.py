"""Generate Arabic ad copy for campaign items with an LLM (Gemini or Claude).

The model only receives facts computed elsewhere (prices and the effective
discount come from src/rules.py via item.pricing). Every generated text is
checked locally; problems are returned as `issues` for the human reviewer,
never silently accepted or dropped.

The provider is chosen by `copy_generator.provider` in settings.yaml. Each
provider is a small function that sends one request and returns the raw JSON
text and the model that answered; everything else is shared.
"""

import json
import re
import time
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Callable

import anthropic
import httpx2
from dotenv import load_dotenv
from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types

from src.formatting import format_price
from src.loader import CampaignItem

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
You write short, attractive ad copy in Arabic (Modern Standard Arabic) for a Saudi \
grocery store's discount campaign. The copy appears next to an ad image that \
already shows the product photo, both prices, the discount and the validity date.

Style:
- Make people want this specific product: its taste or texture, how people enjoy \
it, a serving idea or a moment it suits. Be vivid and appetizing, not generic.
- A catchy headline and a confident call to action. Short sentences, natural rhythm.
- Open differently each time. Do not use these words or phrases: {avoid_phrases}.

Truthfulness (strict):
- Use only the facts in the request. If you mention a number, it must be exactly \
one of the given values (discount percent, prices in SAR).
- No claims that cannot be verified: no superlatives about prices or the store \
(for example "أفضل سعر في المملكة" or "الأرخص"), no health or quality guarantees, \
no invented stock limits or deadlines.
- Do not mention expiry, shelf life, validity dates or days left, and do not imply \
the product keeps for a long time.
- If the request says there is no discount, do not mention a discount.
- No emojis and no hashtags.

Return a headline of at most 8 words and a body of at most {max_body_words} words."""


class CopyGenerationError(RuntimeError):
    """The model did not return usable copy for one item."""


class CredentialsError(RuntimeError):
    """The API rejected the credentials; every item would fail the same way."""


@dataclass
class CopyResult:
    sku: str
    headline: str
    body: str
    model: str                       # model that actually answered
    issues: list[str] = field(default_factory=list)


@dataclass
class CopyFailure:
    sku: str
    error: str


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
    # The expiry date is deliberately not sent: the ad image shows it, and the
    # copy must not talk about expiry.
    return "\n".join(lines)


def build_system_prompt(cfg: dict[str, Any]) -> str:
    avoid = cfg.get("avoid_phrases", [])
    return SYSTEM_PROMPT.format(
        max_body_words=cfg["max_body_words"],
        avoid_phrases="، ".join(f"«{p}»" for p in avoid) if avoid else "(none)",
    )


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


def _allowed_numbers(name_ar: str, pricing) -> set[Decimal]:
    # Dates and days left are not allowed: the copy must not mention expiry.
    allowed = {pricing.original_price, pricing.final_price}
    if pricing.effective_percent > 0:
        allowed.add(Decimal(pricing.effective_percent))
    return allowed | _numbers(name_ar)


def allowed_numbers(item: CampaignItem) -> set[Decimal]:
    return _allowed_numbers(item.name_ar, item.pricing)


def check_copy(headline: str, body: str, item: CampaignItem, cfg: dict[str, Any]) -> list[str]:
    """Return problems for the reviewer; an empty list means no problem was found."""
    return check_copy_facts(headline, body, item.name_ar, item.pricing, cfg)


def check_copy_facts(headline: str, body: str, name_ar: str, pricing, cfg: dict[str, Any]) -> list[str]:
    """Same checks as check_copy, from the product name and a rules.PriceResult
    (used to re-check copy edited by the reviewer)."""
    issues = []
    if not headline.strip():
        issues.append("empty headline")
    if not body.strip():
        issues.append("empty body")

    text = _normalize(f"{headline}\n{body}")
    for phrase in cfg.get("forbidden_phrases", []):
        if _normalize(phrase) in text:
            issues.append(f"forbidden phrase: {phrase}")
    for phrase in cfg.get("avoid_phrases", []):
        if _normalize(phrase) in text:
            issues.append(f"phrase to avoid: {phrase}")

    unknown = _numbers(text) - _allowed_numbers(name_ar, pricing)
    if unknown:
        listed = ", ".join(sorted(str(n) for n in unknown))
        issues.append(f"numbers not in the product facts: {listed}")

    max_words = int(cfg.get("max_body_words", 0))
    words = len(body.split())
    if max_words and words > max_words:
        issues.append(f"body too long: {words} words (max {max_words})")
    return issues


# --- providers -----------------------------------------------------------------
# Each provider: (system, facts, provider_cfg, client) -> (json_text, model_used).
# Raises CopyGenerationError for a per-item problem, CredentialsError for bad
# credentials; other transport errors are converted in generate_all.

CLAUDE_FALLBACK_BETA = "server-side-fallback-2026-07-01"

# Gemini finish reasons that mean the answer is usable / cut off
_GEMINI_OK = {"STOP"}
_GEMINI_TRUNCATED = {"MAX_TOKENS"}


def call_claude(system: str, facts: str, pcfg: dict[str, Any], client) -> tuple[str, str]:
    response = client.beta.messages.create(
        model=pcfg["model"],
        max_tokens=int(pcfg["max_tokens"]),
        betas=[CLAUDE_FALLBACK_BETA],
        fallbacks="default",  # on a safety refusal the API retries on a fallback model
        output_config={
            "effort": pcfg["effort"],
            "format": {"type": "json_schema", "schema": COPY_SCHEMA},
        },
        system=system,
        messages=[{"role": "user", "content": facts}],
    )
    if response.stop_reason == "refusal":
        category = getattr(response.stop_details, "category", None)
        raise CopyGenerationError(f"model refused (category: {category})")
    if response.stop_reason == "max_tokens":
        raise CopyGenerationError("response was cut off (max_tokens reached)")
    text = next((b.text for b in response.content if b.type == "text"), None)
    if text is None:
        raise CopyGenerationError("response contained no text")
    return text, response.model


def call_gemini(system: str, facts: str, pcfg: dict[str, Any], client) -> tuple[str, str]:
    config = genai_types.GenerateContentConfig(
        system_instruction=system,
        response_mime_type="application/json",
        response_json_schema=COPY_SCHEMA,
        max_output_tokens=int(pcfg["max_output_tokens"]),
        thinking_config=genai_types.ThinkingConfig(thinking_level=pcfg["thinking_level"].upper()),
    )
    response = client.models.generate_content(model=pcfg["model"], contents=facts, config=config)

    feedback = getattr(response, "prompt_feedback", None)
    if feedback is not None and getattr(feedback, "block_reason", None):
        raise CopyGenerationError(f"model refused (prompt blocked: {_name(feedback.block_reason)})")
    if not response.candidates:
        raise CopyGenerationError("response contained no candidates")

    candidate = response.candidates[0]
    reason = _name(candidate.finish_reason)
    if reason in _GEMINI_TRUNCATED:
        raise CopyGenerationError("response was cut off (max_output_tokens reached)")
    if reason not in _GEMINI_OK:
        raise CopyGenerationError(f"model refused or stopped early (finish reason: {reason})")

    parts = candidate.content.parts if candidate.content and candidate.content.parts else []
    text = "".join(p.text for p in parts if p.text and not p.thought)
    if not text:
        raise CopyGenerationError("response contained no text")
    return text, response.model_version or pcfg["model"]


def _name(value: Any) -> str:
    """Enum or string -> plain name (e.g. FinishReason.STOP -> 'STOP')."""
    return getattr(value, "name", None) or str(value)


PROVIDERS: dict[str, Callable[..., tuple[str, str]]] = {
    "claude": call_claude,
    "gemini": call_gemini,
}


def provider_settings(cfg: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    provider = cfg.get("provider", "")
    if provider not in PROVIDERS:
        raise ValueError(f"copy_generator.provider must be one of {sorted(PROVIDERS)}, got {provider!r}")
    return provider, cfg[provider]


def make_client(cfg: dict[str, Any]):
    """Client for the configured provider. Keys come only from the environment
    (.env is loaded if present): GEMINI_API_KEY for Gemini, ANTHROPIC_API_KEY
    (or an `ant auth login` profile) for Claude."""
    provider, pcfg = provider_settings(cfg)
    load_dotenv()
    if provider == "gemini":
        return genai.Client(http_options=gemini_http_options(pcfg))
    return anthropic.Anthropic()  # the Anthropic SDK already retries 429/5xx itself


def gemini_http_options(pcfg: dict[str, Any]) -> genai_types.HttpOptions:
    """Limit how long one request may take, and retry busy (503), rate-limited
    (429) and timed-out requests with growing waits."""
    retry = pcfg.get("retry", {})
    return genai_types.HttpOptions(
        timeout=int(float(pcfg.get("request_timeout_seconds", 30)) * 1000),  # milliseconds
        retry_options=genai_types.HttpRetryOptions(
            attempts=int(retry.get("attempts", 3)),
            initial_delay=float(retry.get("initial_delay_seconds", 2.0)),
            http_status_codes=[int(c) for c in retry.get("status_codes", [429, 503])],
        )
    )


# --- generation --------------------------------------------------------------

def generate_copy(item: CampaignItem, cfg: dict[str, Any], client) -> CopyResult:
    """Generate and check copy for one item. `cfg` is the copy_generator settings section."""
    provider, pcfg = provider_settings(cfg)
    system = build_system_prompt(cfg)
    text, model = PROVIDERS[provider](system, build_facts(item), pcfg, client)

    try:
        data = json.loads(text)
        headline, body = str(data["headline"]).strip(), str(data["body"]).strip()
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise CopyGenerationError(f"response was not the expected JSON: {exc}") from exc

    return CopyResult(
        sku=item.sku,
        headline=headline,
        body=body,
        model=model,
        issues=check_copy(headline, body, item, cfg),
    )


def generate_all(
    items: list[CampaignItem], cfg: dict[str, Any], client,
    sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
) -> tuple[list[CopyResult], list[CopyFailure]]:
    """Generate copy for every item. A failure on one item (refusal, rate limit,
    network) does not stop the others; rejected credentials stop everything,
    because every item would fail the same way.

    If the provider settings have `requests_per_minute`, requests are spaced
    out to stay under that limit (the Gemini free tier allows very few)."""
    _, pcfg = provider_settings(cfg)
    rpm = float(pcfg.get("requests_per_minute") or 0)
    gap = 60.0 / rpm if rpm > 0 else 0.0
    last_start = None

    results, failures = [], []
    for item in items:
        if gap and last_start is not None:
            wait = gap - (clock() - last_start)
            if wait > 0:
                sleep(wait)
        last_start = clock()
        try:
            results.append(generate_copy(item, cfg, client))
        except CopyGenerationError as exc:
            failures.append(CopyFailure(item.sku, str(exc)))
        # Claude
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as exc:
            raise CredentialsError(f"Claude rejected the credentials: {exc}") from exc
        except anthropic.APIStatusError as exc:
            failures.append(CopyFailure(item.sku, f"API error {exc.status_code}: {exc.message}"))
        except anthropic.APIConnectionError as exc:
            failures.append(CopyFailure(item.sku, f"connection error: {exc}"))
        # Gemini (an invalid key is reported as 400 API_KEY_INVALID, or 401/403)
        except genai_errors.APIError as exc:
            if exc.code in (401, 403) or "API_KEY_INVALID" in str(exc.details):
                raise CredentialsError(f"Gemini rejected the credentials: {exc.message}") from exc
            failures.append(CopyFailure(item.sku, f"API error {exc.code}: {exc.message}"))
        # The Gemini SDK lets timeouts and dropped connections through as they are
        except httpx2.TransportError as exc:
            failures.append(CopyFailure(item.sku, f"connection error: {type(exc).__name__}: {exc}"))
    return results, failures
