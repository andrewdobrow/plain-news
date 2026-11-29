"""Human-readable snapshot of exactly the edition served to the iOS app.

No model, network call, generation, or ranking is performed here. Source times
are explicit, absolute ET dates. Never turn an undated/relative label into an
invented exact timestamp.
"""
from __future__ import annotations
import json
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo
import re

ROOT = Path(__file__).resolve().parents[1]
REPORT = "data/current-edition-report.md"
ET = ZoneInfo("America/New_York")


def _read(path, fallback):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return fallback


def _stamp(raw):
    value = str(raw or "").strip()
    if not value or re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            dt = parsedate_to_datetime(value)
        except (ValueError, TypeError):
            return None
    return dt.astimezone(ET) if dt and dt.tzinfo else None


def _fmt(dt):
    return dt.strftime("%Y-%m-%d %I:%M %p %Z").replace(" 0", " ", 1)


def _md(s):
    return str(s or "").replace("|", r"\|").replace("\r", " ").replace("\n", " ").strip()


def _matches(item, other):
    if not isinstance(other, dict) or item.get("headline") != other.get("headline"):
        return False
    sid = item.get("story_id")
    other_sid = other.get("story_id")
    return not (sid and other_sid and sid != other_sid)


def _source_for(item, key, details, archive, reference):
    # Exact body and title match prevents a failed or different edition's cache
    # from assigning the wrong date to an otherwise similar headline.
    candidates = [d for k, d in details if k == key and _matches(item, d)
                  and item.get("body") == d.get("body")]
    canonicals = [a for a in archive if a.get("category_key") == key and _matches(item, a)]
    # The final engine objects know the actual input publisher timestamp.
    # On historical snapshots, an exact archived headline can corroborate it.
    for row in candidates + canonicals:
        stamp = _stamp(row.get("source_published_raw") or row.get("published_raw"))
        if stamp:
            return _fmt(stamp), "source timestamp"
    label = str(item.get("published") or "").replace("Earlier coverage · ", "").strip()
    direct = _stamp(label)
    if direct:
        return _fmt(direct), "source timestamp"
    # The prior app feed stored human-readable labels only. Reconstruct absolute
    # date/time where unambiguous, using that edition's recorded date, not today.
    if reference:
        m = re.fullmatch(r"(Yesterday, )?(\d{1,2}:\d{2} [AP]M) ET", label)
        if m:
            day = reference.date() - timedelta(days=bool(m.group(1)))
            time = datetime.strptime(m.group(2), "%I:%M %p").time()
            return _fmt(datetime.combine(day, time, ET)), "edition display (minute precision)"
        m = re.fullmatch(r"([A-Z][a-z]{2}) (\d{1,2})(?:, (\d{4}))?, (\d{1,2}:\d{2} [AP]M) ET", label)
        if m:
            month = datetime.strptime(m.group(1), "%b").month
            year = int(m.group(3) or reference.year)
            try:
                dt = datetime.combine(datetime(year, month, int(m.group(2))).date(),
                                      datetime.strptime(m.group(4), "%I:%M %p").time(), ET)
                if not m.group(3) and dt > reference + timedelta(days=1):
                    dt = dt.replace(year=year-1)
                return _fmt(dt), "edition display (minute precision)"
            except ValueError:
                pass
        if label == "A few minutes ago":
            return reference.date().isoformat() + " (exact time unavailable)", "relative edition display"
    return label or "Unavailable", "exact timestamp unavailable"


def _first_plain(item, key, archive):
    matches = [a for a in archive if a.get("category_key") == key and _matches(item, a)]
    for row in matches:
        stamp = _stamp(row.get("first_published") or row.get("canonical_first_published_at"))
        if stamp:
            return _fmt(stamp)
        date = str(row.get("date") or "")
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
            return date + " (time unavailable)"
    return "—"


def write_edition_report(app_data, *, categories=(), top_cat=None, archive=(), generated_at=None, destination=None):
    reference = _stamp(generated_at) if isinstance(generated_at, str) else (
        generated_at.astimezone(ET) if generated_at and generated_at.tzinfo else None)
    details = [(c["category_key"], d) for c in categories
               for d in [c.get("hero") or {}, *c.get("cards", [])]]
    if top_cat:
        details.insert(0, (top_cat["category_key"], top_cat.get("hero") or {}))
    sections = app_data.get("categories", [])
    labels = {c.get("label"):c.get("key") for c in sections}
    lines = ["# Plain — current published edition", "",
             "**Edition generated:** " + (_fmt(reference) if reference else "Unknown") ,
             "**App update label:** " + _md(app_data.get("updated")), "",
             "Exactly the published app feed, in display order. All times are Eastern Time. ",
             "Source publication time is distinct from the first time a full Plain article was archived. ",
             "Supporting cards may not have an individual archive entry. Earlier coverage keeps its original date. ",
             "Missing exact times are identified rather than guessed.", "",
             "| Section | Hero | Supporting cards | Total |", "|---|---|---:|---:|"]
    top = app_data.get("front_page") or {}
    for label, c in [("Top News", top), *[(c.get("label") or c.get("key"), c) for c in sections]]:
        n = len(c.get("cards") or [])
        h = c.get("hero") or {}
        lines.append(f"| {_md(label)} | {_md(h.get('headline') or 'No hero')} | {n} | {n+bool(h.get('headline'))} |")
    for label, c in [("Top News", top), *[(c.get("label") or c.get("key"), c) for c in sections]]:
        lines.extend(["", f"## {_md(label)}", "", "| Placement | Headline | Source date & time (ET) | First archived by Plain (ET) | Coverage | Date basis |",
                      "|---|---|---|---|---|---|"])
        for role, item in [("**Hero**", c.get("hero") or {}), *[(f"Card {i}", x) for i,x in enumerate(c.get("cards") or [], 1)]]:
            if not item.get("headline"):
                continue
            key = c.get("key") or labels.get(item.get("cat_label")) or ""
            source, basis = _source_for(item, key, details, archive, reference)
            earlier = str(item.get("published") or "").startswith("Earlier coverage")
            coverage = "Earlier coverage" if earlier else "Current edition"
            if label == "Top News" and item.get("cat_label"):
                coverage += " · " + item["cat_label"]
            lines.append(f"| {role} | {_md(item['headline'])} | {_md(source)} | {_md(_first_plain(item,key,archive))} | {_md(coverage)} | {_md(basis)} |")
    expected = ("world", "us", "politics", "business", "tech", "sports", "entertainment")
    omitted = [k for k in expected if k not in {c.get("key") for c in sections}]
    if omitted:
        lines.extend(["", "**Sections absent from the published feed:** " + ", ".join(omitted)])
    output = "\n".join(lines) + "\n"
    path = Path(destination or ROOT / REPORT)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(output, encoding="utf-8")
    return path


def report_existing(root=ROOT):
    root = Path(root)
    app_data = _read(root / "data.json", {})
    if not app_data.get("front_page") or not app_data.get("categories"):
        raise ValueError("Missing published data.json edition")
    archive = _read(root / "archive.json", [])
    cache = _read(root / "data/generation-cache.json", {})
    previous = cache.get("previous_edition", {}).get("published", {}).get("value", [])
    if not isinstance(previous, list):
        previous = []
    edition = _read(root / "rolling-edition-report.json", {})
    return write_edition_report(app_data, categories=previous, archive=archive,
                                generated_at=edition.get("generated_at"), destination=root/REPORT)


if __name__ == "__main__":
    print(report_existing())
