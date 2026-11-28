from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from types import SimpleNamespace

from plain_engine import source_recovery as sr
from scripts import generate as g


def test_publisher_balance_prevents_single_feed_monopoly():
    rows=[{"link":f"https://www.espn.com/a/{i}"} for i in range(20)]
    rows += [{"link":"https://www.cbssports.com/a"},{"link":"https://sports.yahoo.com/a"}]
    picked=sr.publisher_balanced_rows(rows,5)
    assert len(picked)==5
    assert any("cbssports" in r["link"] for r in picked)
    assert any("yahoo" in r["link"] for r in picked)
    assert sr.publisher_balanced_rows(rows,0)==[]


def test_quality_prioritized_before_assignment_cap():
    weak=[{"title":f"Brief {i}", "link":f"https://brief.example/{i}","source_quality":"brief"} for i in range(20)]
    full={"title":"Verified story", "link":"https://full.example/1","source_quality":"full","article_text":"word "*160}
    rows=weak+[full]
    assert full in g._apply_category_classification(rows,"politics",{},limit=3)


def test_freshness_applied_before_candidate_limit(monkeypatch):
    now=datetime.now(timezone.utc)
    entries=[{"title":f"Old {i}", "link":f"https://example.org/old/{i}","published":format_datetime(now-timedelta(days=10)),"summary":"word "*160} for i in range(4)]
    entries += [{"title":"Current", "link":"https://other.example/current","published":format_datetime(now),"summary":"word "*160}]
    monkeypatch.setattr(sr,"fetch_article_text",lambda *a,**kw: "")
    rows=sr.fetch_headlines(["feed"],cache=None,limit=1,feed_documents={"feed":SimpleNamespace(entries=entries)},max_age_hours=60,balance_publishers=True)
    assert [r["title"] for r in rows]==["Current"]
    assert rows[0]["source_quality"]=="full"


def test_all_sections_have_diverse_direct_feeds():
    for key,cfg in g.CATEGORIES.items():
        assert len(cfg["feeds"])>=7, key
        assert not any("news.google.com" in url or "nytimes.com" in url for url in cfg["feeds"]), key
