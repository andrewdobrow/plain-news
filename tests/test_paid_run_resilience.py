"""Offline regressions for cost and section failure containment."""
from types import SimpleNamespace

import pytest

from plain_engine.model_usage import ModelUsageTracker, GenerationSpendStop, instrument_anthropic_client
from scripts import generate


class FakeMessages:
    def __init__(self, error=None, tokens=100):
        self.error = error
        self.tokens = tokens
        self.paid_calls = 0

    def count_tokens(self, **kwargs):
        return SimpleNamespace(input_tokens=self.tokens)

    def create(self, **kwargs):
        self.paid_calls += 1
        if self.error:
            raise self.error
        return SimpleNamespace(model="claude-sonnet-4-5", usage=SimpleNamespace(input_tokens=100, output_tokens=10))


def client(tmp_path, monkeypatch, limit, messages):
    monkeypatch.setenv("PLAIN_MAX_API_COST_USD", str(limit))
    tracker = ModelUsageTracker(tmp_path / "usage.json")
    return instrument_anthropic_client(SimpleNamespace(messages=messages), tracker), tracker


def test_budget_stops_before_paid_request(tmp_path, monkeypatch):
    messages = FakeMessages(tokens=10000)
    wrapped, tracker = client(tmp_path, monkeypatch, 0.01, messages)
    with pytest.raises(GenerationSpendStop, match="ceiling"):
        wrapped.messages.create(model="claude-sonnet-4-5", max_tokens=100, messages=[])
    assert messages.paid_calls == 0


def test_billing_error_bypasses_ordinary_recovery(tmp_path, monkeypatch):
    messages = FakeMessages(error=ValueError("Your credit balance is too low to access the Anthropic API"))
    wrapped, tracker = client(tmp_path, monkeypatch, 1.25, messages)
    with pytest.raises(GenerationSpendStop, match="credits insufficient"):
        try:
            wrapped.messages.create(model="claude-sonnet-4-5", max_tokens=100, messages=[])
        except Exception:
            pytest.fail("Billing failure was caught by editorial retry handler")
    assert messages.paid_calls == 1


def test_budget_uses_actual_cost_for_next_request(tmp_path, monkeypatch):
    messages = FakeMessages()
    wrapped, tracker = client(tmp_path, monkeypatch, 0.003, messages)
    wrapped.messages.create(model="claude-sonnet-4-5", max_tokens=100, messages=[])
    messages.tokens = 1000
    with pytest.raises(GenerationSpendStop):
        wrapped.messages.create(model="claude-sonnet-4-5", max_tokens=100, messages=[])
    assert messages.paid_calls == 1
    assert tracker.calls[0]["estimated_list_cost_usd"] > 0


def test_ordinary_stale_section_can_be_omitted(monkeypatch):
    monkeypatch.setattr(generate, "_fresh_surface_item", lambda item, *a, **kw: item.get("fresh", False))
    categories = [{"category_key":"tech", "hero":{"headline":"old"}, "cards":[]},
                  {"category_key":"us", "hero":{"headline":"new", "fresh":True}, "cards":[]}]
    assert generate._omit_unrecoverable_stale_sections(categories, []) == ["tech"]
    assert [c["category_key"] for c in categories] == ["us"]


def test_stale_section_with_protected_update_cannot_be_omitted(monkeypatch):
    monkeypatch.setattr(generate, "_fresh_surface_item", lambda *a, **kw: False)
    categories = [{"category_key":"tech", "hero":{"headline":"old"},
                   "cards":[{"pre_generation_material_update":True}]}]
    with pytest.raises(RuntimeError, match="protected material update"):
        generate._omit_unrecoverable_stale_sections(categories, [])
    assert len(categories) == 1


def test_ordinary_stale_lead_promotes_verified_card(monkeypatch):
    hero = {"headline":"old"}
    card = {"headline":"fresh", "fresh":True}
    categories = [{"category_key":"tech", "category_label":"Tech", "hero":hero, "cards":[card]}]
    monkeypatch.setattr(generate, "find_matching_entry", lambda *a, **kw: None)
    monkeypatch.setattr(generate, "_fresh_surface_item", lambda item, *a, **kw: item.get("fresh", False))
    monkeypatch.setattr(generate, "surface_errors", lambda *a, **kw: [])
    monkeypatch.setattr(generate, "_expand_verified_homepage_card", lambda client, candidate: dict(candidate["item"]))
    assert generate._repair_misbound_live_section_heroes(categories, [], None) == 1
    assert categories[0]["hero"]["headline"] == "fresh"
    assert categories[0]["cards"] == []
