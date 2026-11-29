from datetime import datetime, timezone
from pathlib import Path
from scripts.build_edition_report import write_edition_report, _source_for


def test_final_report_preserves_app_order_and_exact_source_time(tmp_path):
    a={"headline":"The actual final lead","story_id":"story-a","body":"final lead","published":"A few minutes ago"}
    b={"headline":"Retained story","story_id":"story-b","body":"old text","published":"Earlier coverage · Nov 16, 3:33 PM ET"}
    details=[{"category_key":"politics","hero":dict(a,source_published_raw="2026-11-29T16:07:29Z"),
              "cards":[dict(b,source_published_raw="2026-11-16T20:33:00Z")]}]
    app={"updated":"12:00 PM ET","front_page":{"hero":dict(a,cat_label="Politics"),"cards":[dict(b,cat_label="Politics")]},
         "categories":[{"key":"politics","label":"Politics","hero":a,"cards":[b]}]}
    path=write_edition_report(app,categories=details,generated_at=datetime(2026,11,29,17,10,tzinfo=timezone.utc),destination=tmp_path/"report.md")
    s=path.read_text()
    assert "## Top News" in s and "## Politics" in s
    assert "| **Hero** | The actual final lead | 2026-11-29 11:07 AM EST |" in s
    assert "| Card 1 | Retained story | 2026-11-16 3:33 PM EST |" in s
    assert "Earlier coverage" in s


def test_relative_fallback_uses_edition_date_and_never_invents_minutes(tmp_path):
    from scripts.build_edition_report import ET
    ref=datetime(2026,11,29,12,10,tzinfo=ET)
    assert _source_for({"headline":"A","published":"Yesterday, 5:39 PM ET"},"us",[],[],ref)[0]=="2026-11-28 5:39 PM EST"
    assert _source_for({"headline":"B","published":"A few minutes ago"},"us",[],[],ref)[0]=="2026-11-29 (exact time unavailable)"
    assert _source_for({"headline":"A","body":"new","published":"Yesterday, 5:39 PM ET"},"us",
        [("us",{"headline":"A","body":"old","source_published_raw":"2026-11-10T15:00:00Z"})],[],ref)[0]=="2026-11-28 5:39 PM EST"
