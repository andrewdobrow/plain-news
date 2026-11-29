"""API-free incremental and provider regression checks."""
from types import SimpleNamespace
from unittest.mock import patch
import pytest
from plain_engine import incremental_edition as inc
from plain_engine.generation_cache import PersistentGenerationCache
from plain_engine.model_usage import ModelUsageTracker,GenerationStageStop,instrument_anthropic_client
from plain_engine.openai_editorial_client import translate_anthropic_request,DEFAULT_OPENAI_MODEL
from plain_engine.assignment_pipeline import run_assignment_card_batch


def test_adapter_matches_tct_provider_and_removes_anthropic_options():
    args=translate_anthropic_request({"model":"claude-sonnet-5","max_tokens":600,
        "thinking":{"type":"disabled"},"messages":[{"role":"user","content":"hello"}]})
    assert args["model"]==DEFAULT_OPENAI_MODEL
    assert args["input"][0]["content"]=="hello"
    assert "thinking" not in args


def test_optional_budget_stops_before_hard_cap(tmp_path,monkeypatch):
    monkeypatch.setenv("PLAIN_MAX_API_COST_USD","0.50")
    tracker=ModelUsageTracker(tmp_path/"usage.json")
    class Fake:
        budget_model=DEFAULT_OPENAI_MODEL
        def count_tokens(self,**kwargs):return SimpleNamespace(input_tokens=1000)
        def create(self,**kwargs):raise AssertionError("paid call not allowed")
    with tracker.stage_budget(reserve=.12,target=.01):
        with pytest.raises(GenerationStageStop):
            instrument_anthropic_client(SimpleNamespace(messages=Fake()),tracker).messages.create(
                model="claude-sonnet-4-5",max_tokens=1000,messages=[])
    assert tracker.stage_limit is None


def test_copy_fingerprint_changes_with_source_or_canonical(tmp_path):
    s={"title":"Story","link":"https://example.com/story","published":"date","source_quality":"full","article_text":"one"}
    assert inc._copy_key("us",s,False)!=inc._copy_key("us",dict(s,article_text="two"),False)
    assert inc._copy_key("us",s,False)!=inc._copy_key("us",dict(s,canonical_context={"slug":"old"}),False)
    assert inc._copy_key("us",s,False)!=inc._copy_key("us",s,True)


def test_plan_uses_editor_selection_only(tmp_path,monkeypatch):
    cache=PersistentGenerationCache(tmp_path/"cache.json")
    rows=[{"title":f"Distinct {i}","link":f"https://example.com/{i}","article_text":"text","source_quality":"full"} for i in range(12)]
    monkeypatch.setattr(inc,"run_assignment_editor",lambda *a,**k:{"hero":{"source_index":4},"cards":[{"source_index":6}],"rejected":[]})
    result=inc.select_incremental_sources(object(),cache,"us","U.S.",rows)
    assert [r["title"] for r in result]==["Distinct 3","Distinct 5"]
    assert inc.plan_for_selected_sources(result)["hero"]["source_index"]==1
    assert inc.plan_for_selected_sources(result)["cards"][0]["source_index"]==2


def test_batch_rejects_protected_canonical():
    with pytest.raises(ValueError,match="canonical context"):
        run_assignment_card_batch(object(),category_key="us",category_label="U.S.",
          assignments=[({"pre_generation_material_update":True},{"source_index":1})])


def test_story_copy_can_be_reused_without_writer(tmp_path,monkeypatch):
    cache=PersistentGenerationCache(tmp_path/"cache.json");copies=inc.StoryCopyCache(cache)
    monkeypatch.setattr(inc,"publication_quality",lambda *a,**k:(True,[]))
    monkeypatch.setattr(inc,"surface_errors",lambda *a,**k:[])
    source={"title":"One","link":"https://example.com/one","article_text":"text","published":"date","source_quality":"full"}
    copies.store("us",source,{"headline":"A","body":"body"},False)
    monkeypatch.setattr(inc,"run_assignment_writer",lambda *a,**k:pytest.fail("unnecessary write"))
    assert copies.write(None,category_key="us",category_label="U.S.",source=source,assignment={"source_index":3},hero=False)["source_index"]==3

def test_recent_retrieval_skips_expensive_old_candidate_comparison(monkeypatch):
    from plain_engine import semantic_publication_gate as gate
    compared=[]
    def evidence(incoming,candidate,**kwargs):
        compared.append(candidate["slug"])
        return {"eligible":True,"retrieval_score":1,"day_gap":0}
    monkeypatch.setattr(gate,"candidate_evidence",evidence)
    rows=[{"slug":"old","date":"2020-01-01"},{"slug":"recent","date":"2026-11-26"},
          {"slug":"undated"}]
    result=gate.retrieve_recent_candidates({"published_at":"2026-11-27"},rows,window_days=7)
    assert set(compared)=={"recent","undated"}
    assert {x["slug"] for x in result}=={"recent","undated"}


def test_optional_blurbs_defer_without_discarding_lead(tmp_path,monkeypatch):
    cache=PersistentGenerationCache(tmp_path/"cache.json");copies=inc.StoryCopyCache(cache)
    monkeypatch.setenv("PLAIN_MAX_API_COST_USD","0.50")
    tracker=ModelUsageTracker(tmp_path/"usage.json")
    section={"category_key":"us","category_label":"U.S.","hero":{"headline":"Lead","link":"https://example.com/lead"},"cards":[]}
    source={"title":"Independent story","link":"https://example.com/card","article_text":"source"}
    def stop(*a,**kw):raise GenerationStageStop("reserve")
    monkeypatch.setattr(inc,"run_assignment_card_batch",stop)
    inc.fill_incremental_cards(None,copies,section,[source],phase="new",tracker=tracker,reserve=.12,target=.30)
    assert section["hero"]["headline"]=="Lead"
    assert section["cards"]==[]
    assert copies.stats["optional_batches_deferred"]==1


def test_unchanged_published_story_is_not_selected_again(tmp_path,monkeypatch):
    from plain_engine import incremental_edition as inc
    from plain_engine.generation_cache import PersistentGenerationCache
    source={"title":"Existing event","link":"https://example.com/existing","published":"date","article_text":"Original evidence","source_quality":"full"}
    prior={"hero":{"source_title":"Existing event","link":source["link"],"source_published_raw":"date","article_text":"Original evidence","source_quality":"full"},"cards":[]}
    assert inc._unchanged_published_source(source,prior["hero"])
    assert not inc._unchanged_published_source(dict(source,article_text="New fact"),prior["hero"])
    monkeypatch.setattr(inc,"run_assignment_editor",lambda *a,**k:pytest.fail("should not pay to select unchanged copy"))
    assert inc.select_incremental_sources(None,PersistentGenerationCache(tmp_path/"cache.json"),"us","U.S.",[source],previous=prior)==[]


def test_new_candidates_precede_yesterdays_reports(tmp_path,monkeypatch):
    from datetime import datetime,timedelta,timezone
    from email.utils import format_datetime
    from plain_engine import incremental_edition as inc
    from plain_engine.generation_cache import PersistentGenerationCache
    now=datetime.now(timezone.utc)
    rows=[{"title":f"Distinct source {i}","link":f"https://publisher{i}.example/story","published":format_datetime(now-timedelta(hours=40 if i<10 else 2)), "article_text":"evidence","source_quality":"full"} for i in range(12)]
    def editor(client,key,label,sources,**kwargs):
        assert sources[0]["title"] in {"Distinct source 10","Distinct source 11"}
        assert len(sources)<=8
        return {"hero":{"source_index":1},"cards":[],"rejected":[]}
    monkeypatch.setattr(inc,"run_assignment_editor",editor)
    selected=inc.select_incremental_sources(None,PersistentGenerationCache(tmp_path/"cache.json"),"us","U.S.",rows)
    assert selected[0]["title"] in {"Distinct source 10","Distinct source 11"}
