import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import anthropic
import httpx2
import pytest

from src import rules
from src.copy_generator import (
    COPY_SCHEMA,
    FALLBACK_BETA,
    CopyGenerationError,
    build_facts,
    check_copy,
    generate_all,
    generate_copy,
    make_client,
)
from src.loader import CampaignItem

CFG = {
    "model": "claude-opus-5-5",
    "effort": "medium",
    "max_tokens": 16000,
    "max_body_words": 40,
    "forbidden_phrases": ["أفضل سعر في المملكة", "الأرخص"],
}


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


def fake_response(payload=None, *, text=None, stop_reason="end_turn", model="claude-opus-5-5",
                  content=None, stop_details=None):
    if text is None and payload is not None:
        text = json.dumps(payload, ensure_ascii=False)
    if content is None:
        content = [SimpleNamespace(type="text", text=text)]
    return SimpleNamespace(stop_reason=stop_reason, stop_details=stop_details, model=model, content=content)


def fake_client(*responses):
    client = MagicMock()
    client.beta.messages.create.side_effect = list(responses)
    return client


CLEAN = {"headline": "جبنة شيدر بسعر مخفض", "body": "اشترِ الآن بخصم 16% بسعر 15.00 ريال، صالحة حتى 13/12/2026."}


# --- safety: no real client in tests ----------------------------------------------

def test_real_client_cannot_be_created_in_tests():
    with pytest.raises(RuntimeError, match="must not"):
        make_client()


# --- facts sent to the model -----------------------------------------------

def test_facts_use_effective_percent_not_tier():
    facts = build_facts(make_item())  # 18.00 -> 15.00 after cost floor
    assert "Discount: 16%" in facts
    assert "40" not in facts
    assert "Campaign price: 15.00 SAR" in facts
    assert "Expiry date: 13/12/2026" in facts


def test_facts_without_discount_say_so():
    facts = build_facts(make_item(price="10.00", cost="12.00", percent=20))
    assert "Discount: none" in facts
    assert "%" not in facts


# --- request shape -----------------------------------------------------------

def test_request_uses_settings_schema_and_fallbacks():
    client = fake_client(fake_response(CLEAN))
    generate_copy(make_item(), CFG, client)
    kwargs = client.beta.messages.create.call_args.kwargs
    assert kwargs["model"] == "claude-opus-5-5"
    assert kwargs["max_tokens"] == 16000
    assert kwargs["betas"] == [FALLBACK_BETA]
    assert kwargs["fallbacks"] == "default"
    assert kwargs["output_config"] == {
        "effort": "medium",
        "format": {"type": "json_schema", "schema": COPY_SCHEMA},
    }
    assert "40 words" in kwargs["system"]
    assert "Discount: 16%" in kwargs["messages"][0]["content"]
    assert "thinking" not in kwargs and "temperature" not in kwargs


# --- response handling -------------------------------------------------------

def test_clean_copy_has_no_issues():
    result = generate_copy(make_item(), CFG, fake_client(fake_response(CLEAN)))
    assert result.headline == CLEAN["headline"]
    assert result.body == CLEAN["body"]
    assert result.issues == []
    assert result.model == "claude-opus-5-5"


def test_fallback_model_is_recorded():
    result = generate_copy(make_item(), CFG, fake_client(fake_response(CLEAN, model="claude-opus-4-8")))
    assert result.model == "claude-opus-4-8"


def test_refusal_raises():
    resp = fake_response(content=[], stop_reason="refusal", stop_details=SimpleNamespace(category="cyber"))
    with pytest.raises(CopyGenerationError, match="refused"):
        generate_copy(make_item(), CFG, fake_client(resp))


def test_max_tokens_raises():
    with pytest.raises(CopyGenerationError, match="cut off"):
        generate_copy(make_item(), CFG, fake_client(fake_response(CLEAN, stop_reason="max_tokens")))


@pytest.mark.parametrize("text", ["not json", '{"headline": "x"}', "[1, 2]"])
def test_bad_json_raises(text):
    with pytest.raises(CopyGenerationError, match="JSON"):
        generate_copy(make_item(), CFG, fake_client(fake_response(text=text)))


def test_no_text_block_raises():
    resp = fake_response(content=[SimpleNamespace(type="thinking", thinking="")])
    with pytest.raises(CopyGenerationError, match="no text"):
        generate_copy(make_item(), CFG, fake_client(resp))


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


def test_long_body_and_empty_headline_are_flagged():
    issues = check_copy(" ", "كلمة " * 41, make_item(), CFG)
    assert "empty headline" in issues
    assert "body too long: 41 words (max 40)" in issues


# --- generate_all ------------------------------------------------------------

def _request():
    return httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


def test_generate_all_continues_after_item_failures():
    refusal = fake_response(content=[], stop_reason="refusal")
    conn_error = anthropic.APIConnectionError(request=_request())
    client = fake_client(refusal, conn_error, fake_response(CLEAN))
    items = [make_item(sku="A"), make_item(sku="B"), make_item(sku="C")]

    results, failures = generate_all(items, CFG, client)

    assert [r.sku for r in results] == ["C"]
    assert [f.sku for f in failures] == ["A", "B"]
    assert "refused" in failures[0].error
    assert "connection" in failures[1].error


def test_generate_all_stops_on_authentication_error():
    auth = anthropic.AuthenticationError(
        "invalid x-api-key", response=httpx2.Response(401, request=_request()), body=None
    )
    client = fake_client(auth, fake_response(CLEAN))
    with pytest.raises(anthropic.AuthenticationError):
        generate_all([make_item(sku="A"), make_item(sku="B")], CFG, client)
    assert client.beta.messages.create.call_count == 1
