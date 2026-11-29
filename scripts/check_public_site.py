"""Assert that the real Pages build exposes only app-facing content."""
import json
from pathlib import Path
import sys

def validate(site):
    site = Path(site)
    required = {"index.html", "privacy.html", "terms.html", "about.html", "support.html", "data.json",
                "sitemap.xml", "robots.txt", "assets/screenshot-1.png", "assets/screenshot-2.png",
                "404.html", "news.html", "archive.html"}
    paths = {p.relative_to(site).as_posix() for p in site.rglob("*") if p.is_file()}
    missing = required - paths
    assert not missing, f"Public app files missing: {sorted(missing)}"
    landing = (site / "index.html").read_text(encoding="utf-8")
    assert "Signal over noise" not in landing and "Low Signal Labs" not in landing
    assert "/news.html" not in landing
    for path in ("news.html", "archive.html"):
        value = (site / path).read_text(encoding="utf-8")
        assert 'http-equiv="refresh"' in value and 'content="noindex,follow"' in value, path
        assert 'class="article-card' not in value
    data = json.loads((site / "data.json").read_text(encoding="utf-8"))
    assert data.get("front_page", {}).get("hero") and isinstance(data.get("categories"), list)
    for entry in [data["front_page"]["hero"], *[c["hero"] for c in data["categories"]]]:
        img = entry.get("image_url") or ""
        if img.startswith("https://plainnews.app/"):
            assert img.removeprefix("https://plainnews.app/") in paths, img
        elif img.startswith("/") and not img.startswith("//"):
            assert img.lstrip("/") in paths, img
    # An explicit allowlist also catches future unexpected generated files.
    allowed = required | {"CNAME", "social-card.png", "favicon.ico", "style.css", "main.js", ".nojekyll", "assets/css/style.css"}
    unexpected = {p for p in paths if p not in allowed and not (
        p.startswith(("assets/", "images/")) and Path(p).suffix.lower() in
        {".jpg",".jpeg",".png",".webp",".avif",".gif",".svg",".ico"})}
    assert not unexpected, f"Unexpected public output: {sorted(unexpected)}"
    print(f"Public app surface verified: {len(paths)} files; newsroom, archive and diagnostics excluded.")

if __name__ == "__main__":
    validate(sys.argv[1])
