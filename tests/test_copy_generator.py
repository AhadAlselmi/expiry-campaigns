import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import anthropic
import httpx2
import pytest
from google.genai import errors as genai_errors
from google.genai import types as genai_types

from src import rules
from src.copy_generator import (
    CLAUDE_FALLBACK_BETA,
    COPY_SCHEMA,
    CopyGenerationError,
    CredentialsError,
    build_facts,
    build_system_prompt,
    check_copy,
    generate_all,
    gemini_http_options,
    generate_copy,
    make_client,
)
from src.loader import CampaignItem

BASE = {
    "max_body_words": 40,
    "forbidden_phrases": ["أفضل سعر في المملكة", "الأرخص"],
    "avoid_phrases": ["فرصة رائعة", "الصلاحية"],
    "claude": {"model": "claude-opus-5-5", "effort": "medium", "max_tokens": 16000},
    "gemini": {"model": "gemini-4-hydrogen", "thinking_level": "low", "max_output_tokens": 8192},
}
CLAUDE_CFG = {**BASE, "provider": "claude"}
GEMINI_CFG = {**BASE, "provider": "gemini"}
CFG = CLAUDE_CFG  # for provider-independent checks


def make_item(sku="SKU-1", name="جبنة شيدر", price="18.00", cost="15.00", percent=40, days=1):
    price, cost = Decimal(price), Decimal(cost) if cost else None
    return CampaignItem(
        sku=sku,
        name_ar=name,
        price=price,
        cost=cost,
        expiry_date=date(2026, 12, 13),
        days_left=days,
        image_path=Path("unused.jpg"),
        pricing=rules.final_price(price, percent, cost),
    )


CLEAN = {"headline": "شيدر يذوب على خبزك", "body": "شرائح ذهبية لساندويتش الصباح، الآن بخصم 16% بسعر 15.00 ريال بدل 18.00. أضفها لسلتك اليوم."}


# --- Claude fakes ------------------------------------------------------------

def claude_response(payload=None, *, text=None, stop_reason="end_turn", model="claude-opus-5-5",
                    content=None, stop_details=None):
    if text is None and payload is not None:
        text = json.dumps(payload, ensure_ascii=False)
    if content is None:
        content = [SimpleNamespace(type="text", text=text)]
    return SimpleNamespace(stop_reason=stop_reason, stop_details=stop_details, model=model, content=content)


def claude_client(*responses):
    client = MagicMock()
    client.beta.messages.create.side_effect = list(responses)
    return client


# --- Gemini fakes ------------------------------------------------------------

def gemini_response(payload=None, *, text=None, finish="STOP", model_version="gemini-4-hydrogen",
                    parts=None, block_reason=None, candidates=True):
    if text is None and payload is not None:
        text = json.dumps(payload, ensure_ascii=False)
    if parts is None:
        parts = [SimpleNamespace(text=text, thought=None)]
    cands = [
        SimpleNamespace(
            finish_reason=genai_types.FinishReason[finish],
            content=SimpleNamespace(parts=parts),
        )
    ] if candidates else []
    feedback = SimpleNamespace(block_reason=block_reason) if block_reason else None
    return SimpleNamespace(candidates=cands, prompt_feedback=feedback, model_version=model_version)


def gemini_client(*responses):
    client = MagicMock()
    client.models.generate_content.side_effect = list(responses)
    return client


def gemini_error(cls, code, status, message, reason=None):
    error = {"code": code, "message": message, "status": status}
    if reason:
        error["details"] = [{"reason": reason}]
    return cls(code, {"error": error})


# --- safety: no real clients in tests ---------------------------------------

@pytest.mark.parametrize("cfg", [CLAUDE_CFG, GEMINI_CFG])
def test_real_clients_cannot_be_created_in_tests(cfg):
    with pytest.raises(RuntimeError, match="must not"):
        make_client(cfg)


def test_gemini_client_gets_retry_options_from_settings(monkeypatch):
    from google import genai
    captured = {}
    monkeypatch.setattr(genai, "Client", lambda **kw: captured.update(kw) or "client")
    cfg = {**GEMINI_CFG, "gemini": {**BASE["gemini"],
           "retry": {"attempts": 4, "initial_delay_seconds": 1.5, "status_codes": [503]}}}
    assert make_client(cfg) == "client"
    retry = captured["http_options"].retry_options
    assert (retry.attempts, retry.initial_delay, retry.http_status_codes) == (4, 1.5, [503])


def test_gemini_retry_defaults_to_busy_and_rate_limit():
    retry = gemini_http_options({}).retry_options
    assert (retry.attempts, retry.http_status_codes) == (3, [429, 503])


def test_unknown_provider_is_rejected():
    with pytest.raises(ValueError, match="provider"):
        make_client({**BASE, "provider": "other"})


# --- facts sent to the model -----------------------------------------------

def test_facts_use_effective_percent_not_tier():
    facts = build_facts(make_item())  # 18.00 -> 15.00 after cost floor
    assert "Discount: 16%" in facts
    assert "40" not in facts
    assert "Campaign price: 15.00 SAR" in facts


def test_facts_do_not_mention_expiry():
    facts = build_facts(make_item())
    assert "13/12/2026" not in facts
    assert "xpir" not in facts and "Days left" not in facts


def test_system_prompt_lists_phrases_to_avoid():
    prompt = build_system_prompt(CFG)
    assert "«فرصة رائعة»" in prompt and "«الصلاحية»" in prompt
    assert "40 words" in prompt
    assert "Do not mention expiry" in prompt


def test_facts_without_discount_say_so():
    facts = build_facts(make_item(price="10.00", cost="12.00", percent=20))
    assert "Discount: none" in facts
    assert "%" not in facts


# --- Claude provider ---------------------------------------------------------

def test_claude_request_uses_settings_schema_and_fallbacks():
    client = claude_client(claude_response(CLEAN))
    generate_copy(make_item(), CLAUDE_CFG, client)
    kwargs = client.beta.messages.create.call_args.kwargs
    assert kwargs["model"] == "claude-opus-5-5"
    assert kwargs["max_tokens"] == 16000
    assert kwargs["betas"] == [CLAUDE_FALLBACK_BETA]
    assert kwargs["fallbacks"] == "default"
    assert kwargs["output_config"] == {
        "effort": "medium",
        "format": {"type": "json_schema", "schema": COPY_SCHEMA},
    }
    assert "40 words" in kwargs["system"]
    assert "Discount: 16%" in kwargs["messages"][0]["content"]
    assert "thinking" not in kwargs and "temperature" not in kwargs


def test_claude_clean_copy_has_no_issues():
    result = generate_copy(make_item(), CLAUDE_CFG, claude_client(claude_response(CLEAN)))
    assert (result.headline, result.body) == (CLEAN["headline"], CLEAN["body"])
    assert result.issues == []
    assert result.model == "claude-opus-5-5"


def test_claude_fallback_model_is_recorded():
    client = claude_client(claude_response(CLEAN, model="claude-opus-4-8"))
    assert generate_copy(make_item(), CLAUDE_CFG, client).model == "claude-opus-4-8"


def test_claude_refusal_raises():
    resp = claude_response(content=[], stop_reason="refusal", stop_details=SimpleNamespace(category="cyber"))
    with pytest.raises(CopyGenerationError, match="refused"):
        generate_copy(make_item(), CLAUDE_CFG, claude_client(resp))


def test_claude_max_tokens_raises():
    with pytest.raises(CopyGenerationError, match="cut off"):
        generate_copy(make_item(), CLAUDE_CFG, claude_client(claude_response(CLEAN, stop_reason="max_tokens")))


def test_claude_no_text_block_raises():
    resp = claude_response(content=[SimpleNamespace(type="thinking", thinking="")])
    with pytest.raises(CopyGenerationError, match="no text"):
        generate_copy(make_item(), CLAUDE_CFG, claude_client(resp))


# --- Gemini provider ---------------------------------------------------------

def test_gemini_request_uses_settings_and_schema():
    client = gemini_client(gemini_response(CLEAN))
    generate_copy(make_item(), GEMINI_CFG, client)
    kwargs = client.models.generate_content.call_args.kwargs
    config = kwargs["config"]
    assert kwargs["model"] == "gemini-4-hydrogen"
    assert "Discount: 16%" in kwargs["contents"]
    assert "40 words" in config.system_instruction
    assert config.response_mime_type == "application/json"
    assert config.response_json_schema == COPY_SCHEMA
    assert config.max_output_tokens == 8192
    assert config.thinking_config.thinking_level == genai_types.ThinkingLevel.LOW
    assert config.temperature is None


def test_gemini_clean_copy_has_no_issues():
    result = generate_copy(make_item(), GEMINI_CFG, gemini_client(gemini_response(CLEAN)))
    assert (result.headline, result.body) == (CLEAN["headline"], CLEAN["body"])
    assert result.issues == []
    assert result.model == "gemini-4-hydrogen"


def test_gemini_thought_parts_are_ignored():
    parts = [
        SimpleNamespace(text="thinking about it...", thought=True),
        SimpleNamespace(text=json.dumps(CLEAN, ensure_ascii=False), thought=None),
    ]
    result = generate_copy(make_item(), GEMINI_CFG, gemini_client(gemini_response(parts=parts)))
    assert result.headline == CLEAN["headline"]


@pytest.mark.parametrize("finish", ["SAFETY", "PROHIBITED_CONTENT", "RECITATION", "OTHER"])
def test_gemini_safety_or_early_stop_raises(finish):
    with pytest.raises(CopyGenerationError, match=finish):
        generate_copy(make_item(), GEMINI_CFG, gemini_client(gemini_response(CLEAN, finish=finish)))


def test_gemini_max_tokens_raises():
    with pytest.raises(CopyGenerationError, match="cut off"):
        generate_copy(make_item(), GEMINI_CFG, gemini_client(gemini_response(CLEAN, finish="MAX_TOKENS")))


def test_gemini_blocked_prompt_raises():
    resp = gemini_response(candidates=False, block_reason=genai_types.BlockedReason.SAFETY)
    with pytest.raises(CopyGenerationError, match="prompt blocked: SAFETY"):
        generate_copy(make_item(), GEMINI_CFG, gemini_client(resp))


def test_gemini_no_candidates_raises():
    with pytest.raises(CopyGenerationError, match="no candidates"):
        generate_copy(make_item(), GEMINI_CFG, gemini_client(gemini_response(candidates=False)))


def test_gemini_empty_text_raises():
    resp = gemini_response(parts=[SimpleNamespace(text="hidden", thought=True)])
    with pytest.raises(CopyGenerationError, match="no text"):
        generate_copy(make_item(), GEMINI_CFG, gemini_client(resp))


# --- shared JSON handling ------------------------------------------------------

@pytest.mark.parametrize("cfg, client_for", [
    (CLAUDE_CFG, lambda t: claude_client(claude_response(text=t))),
    (GEMINI_CFG, lambda t: gemini_client(gemini_response(text=t))),
])
@pytest.mark.parametrize("text", ["not json", '{"headline": "x"}', "[1, 2]"])
def test_bad_json_raises(cfg, client_for, text):
    with pytest.raises(CopyGenerationError, match="JSON"):
        generate_copy(make_item(), cfg, client_for(text))


# --- local checks ------------------------------------------------------------

def test_tier_percent_instead_of_effective_is_flagged():
    issues = check_copy("خصم 40%", "اشترِ الآن.", make_item(), CFG)
    assert issues == ["numbers not in the product facts: 40"]


def test_arabic_indic_digits_are_checked():
    assert check_copy("خصم ١٦٪", "بسعر ١٥٫٠٠ ريال", make_item(), CFG) == []
    assert check_copy("خصم ٤٠٪", "عرض", make_item(), CFG) == ["numbers not in the product facts: 40"]


def test_numbers_from_product_name_are_allowed():
    item = make_item(name="حليب طازج 1 لتر", price="6.50", cost="4.00", percent=20, days=3)
    assert check_copy("حليب طازج 1 لتر", "خصم 20% والسعر 5.2 ريال", item, CFG) == []


def test_forbidden_phrase_is_flagged_even_with_diacritics():
    issues = check_copy("أفضلُ سعرٍ في المملكة", "عرض", make_item(), CFG)
    assert issues == ["forbidden phrase: أفضل سعر في المملكة"]


def test_phrase_to_avoid_is_flagged():
    issues = check_copy("فرصة رائعة", "قبل انتهاء الصلاحية", make_item(), CFG)
    assert issues == ["phrase to avoid: فرصة رائعة", "phrase to avoid: الصلاحية"]


def test_expiry_date_or_days_left_in_copy_are_flagged():
    issues = check_copy("عرض", "حتى 13/12/2026 وباقي 1 يوم", make_item(), CFG)
    assert issues == ["numbers not in the product facts: 1, 12, 13, 2026"]


def test_long_body_and_empty_headline_are_flagged():
    issues = check_copy(" ", "كلمة " * 41, make_item(), CFG)
    assert "empty headline" in issues
    assert "body too long: 41 words (max 40)" in issues


# --- generate_all ------------------------------------------------------------

def _request():
    return httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


def test_claude_generate_all_continues_after_item_failures():
    refusal = claude_response(content=[], stop_reason="refusal")
    conn_error = anthropic.APIConnectionError(request=_request())
    client = claude_client(refusal, conn_error, claude_response(CLEAN))
    items = [make_item(sku="A"), make_item(sku="B"), make_item(sku="C")]

    results, failures = generate_all(items, CLAUDE_CFG, client)

    assert [r.sku for r in results] == ["C"]
    assert [f.sku for f in failures] == ["A", "B"]
    assert "refused" in failures[0].error
    assert "connection" in failures[1].error


def test_claude_generate_all_stops_on_authentication_error():
    auth = anthropic.AuthenticationError(
        "invalid x-api-key", response=httpx2.Response(401, request=_request()), body=None
    )
    client = claude_client(auth, claude_response(CLEAN))
    with pytest.raises(CredentialsError, match="Claude"):
        generate_all([make_item(sku="A"), make_item(sku="B")], CLAUDE_CFG, client)
    assert client.beta.messages.create.call_count == 1


def test_gemini_generate_all_continues_after_rate_limit_and_server_error():
    rate_limit = gemini_error(genai_errors.ClientError, 429, "RESOURCE_EXHAUSTED", "quota exceeded")
    server = gemini_error(genai_errors.ServerError, 503, "UNAVAILABLE", "overloaded")
    client = gemini_client(rate_limit, server, gemini_response(CLEAN))
    items = [make_item(sku="A"), make_item(sku="B"), make_item(sku="C")]

    results, failures = generate_all(items, GEMINI_CFG, client)

    assert [r.sku for r in results] == ["C"]
    assert [(f.sku, f.error) for f in failures] == [
        ("A", "API error 429: quota exceeded"),
        ("B", "API error 503: overloaded"),
    ]


def test_requests_are_spaced_out_to_stay_under_rate_limit():
    cfg = {**GEMINI_CFG, "gemini": {**BASE["gemini"], "requests_per_minute": 4}}  # 15 s apart
    now = [100.0]
    waits = []

    def fake_sleep(seconds):
        waits.append(seconds)
        now[0] += seconds

    def fake_create(**kwargs):
        now[0] += 5.0  # each request takes 5 s
        return gemini_response(CLEAN)

    client = MagicMock()
    client.models.generate_content.side_effect = fake_create
    items = [make_item(sku=s) for s in ("A", "B", "C")]
    results, failures = generate_all(items, cfg, client, sleep=fake_sleep, clock=lambda: now[0])

    assert len(results) == 3 and failures == []
    assert waits == [10.0, 10.0]  # 15 s gap minus the 5 s the request took


def test_no_pacing_without_requests_per_minute():
    waits = []
    client = gemini_client(gemini_response(CLEAN), gemini_response(CLEAN))
    generate_all([make_item(sku="A"), make_item(sku="B")], GEMINI_CFG, client, sleep=waits.append)
    assert waits == []


@pytest.mark.parametrize("code, status, reason", [
    (400, "INVALID_ARGUMENT", "API_KEY_INVALID"),
    (403, "PERMISSION_DENIED", None),
])
def test_gemini_generate_all_stops_on_bad_key(code, status, reason):
    bad_key = gemini_error(genai_errors.ClientError, code, status, "API key not valid", reason)
    client = gemini_client(bad_key, gemini_response(CLEAN))
    with pytest.raises(CredentialsError, match="Gemini"):
        generate_all([make_item(sku="A"), make_item(sku="B")], GEMINI_CFG, client)
    assert client.models.generate_content.call_count == 1


def test_gemini_request_timeout_comes_from_settings():
    assert gemini_http_options({"request_timeout_seconds": 12}).timeout == 12000
    assert gemini_http_options({}).timeout == 30000


def test_gemini_generate_all_continues_after_timeout():
    client = gemini_client(httpx2.ReadTimeout("timed out"), gemini_response(CLEAN))
    results, failures = generate_all([make_item(sku="A"), make_item(sku="B")], GEMINI_CFG, client)
    assert [r.sku for r in results] == ["B"]
    assert [f.sku for f in failures] == ["A"] and "ReadTimeout" in failures[0].error
