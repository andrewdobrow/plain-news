"""Rolling inventory regression tests; no paid model calls."""
from copy import deepcopy
from plain_engine import incremental_edition as inc
from plain_engine.front_page_hero import evaluate_front_page_candidates


def story(n,age):
    return {"headline":f"Distinct story number {n}","source_title":f"Distinct story number {n}",
            "source_published_raw":f"original-{n}","link":f"https://example.org/{n}","age":age,
            "body":"Already validated body","story_id":f"id-{n}"}


def section(hero,cards):
    return {"category_key":"politics","category_label":"Politics","hero":hero,"cards":cards}


def merge(monkeypatch,current,previous,archive=(),archive_rows=()):
    monkeypatch.setattr(inc,"surface_errors",lambda *a,**kw:[])
    monkeypatch.setattr(inc,"_same_source_story",lambda a,b:a.get("link")==b.get("link"))
    return inc.rolling_inventory(current,previous,archive,age=lambda x:x.get("age"),
        archive_items=lambda c:archive_rows,compact=deepcopy,format_date=lambda x:x,target_cards=5)


def test_two_new_replace_two_oldest_in_six_story_section(monkeypatch):
    previous=[section(story(1,24),[story(i,24+i) for i in range(2,7)])]
    current=[section(story(7,1),[story(8,2)])]
    report=merge(monkeypatch,current,previous)
    assert [x["story_id"] for x in current[0]["cards"]]==["id-8","id-1","id-2","id-3","id-4"]
    assert report[0]["total"]==6
    assert current[0]["cards"][1]["published"]=="original-1"
    assert report[0]["retained"]==4


def test_no_new_cards_keeps_prior_inventory_past_48_hours(monkeypatch):
    old=[section(story(1,72),[story(i,72+i) for i in range(2,7)])]
    current=[section(story(7,2),[])]
    merge(monkeypatch,current,old)
    assert len(current[0]["cards"])==5
    assert all(x["_rolling_earlier"] for x in current[0]["cards"])
    assert current[0]["cards"][0]["story_id"]=="id-1"


def test_reject_undated_future_withdrawn_and_duplicate(monkeypatch):
    old=[section(story(1,8),[story(2,None),story(3,-4),story(4,18),story(5,9),story(5,10)])]
    current=[section(story(1,8),[])]
    report=merge(monkeypatch,current,old,[{"withdrawn":True,"story_id":"id-4"}])
    assert [x["story_id"] for x in current[0]["cards"]]==["id-5"]
    assert report[0]["shortfall"]==4


def test_archive_bootstrap_when_prior_edition_thin(monkeypatch):
    current=[section(story(1,3),[])]
    report=merge(monkeypatch,current,[],archive_rows=[story(i,72+i) for i in range(2,8)])
    assert report[0]["total"]==6
    assert all(x["_rolling_earlier"] for x in current[0]["cards"])


def test_retained_earlier_coverage_cannot_lead_top_news():
    current=[section(dict(story(1,72),_rolling_earlier=True),[])]
    candidates,rejected=evaluate_front_page_candidates(current)
    assert candidates==[]
    assert rejected[0]["reason"]=="retained_earlier_category_coverage"
