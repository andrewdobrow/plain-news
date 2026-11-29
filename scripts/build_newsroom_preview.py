"""Bundle the existing rendered newsroom for browser review, without AI calls."""
from pathlib import Path
import zipfile
import re
import html

ROOT = Path(__file__).resolve().parents[1]

def build_preview(root=ROOT, destination=None):
    root = Path(root)
    destination = Path(destination or root / "newsroom-preview.zip")
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as out:
        for name in ("news.html", "archive.html", "style.css", "main.js", "privacy.html", "terms.html", "about.html"):
            p = root / name
            if not p.is_file():
                raise FileNotFoundError(p)
            if p.suffix == ".html":
                body = p.read_text(encoding="utf-8")
                # Keep the original appearance, but avoid collecting local preview
                # analytics and direct same-origin navigation to the public landing.
                body = re.sub(r'<script[^>]*src="https://www.googletagmanager.com/[^"]*"[^>]*>\s*</script>', "", body, flags=re.I)
                body = re.sub(r'<script>\s*window\.dataLayer[\s\S]*?</script>', "", body, flags=re.I)
                body = body.replace('href="https://plainnews.app/', 'href="/')
                out.writestr(name, body)
                if name == "news.html":
                    out.writestr("index.html", body)
            else:
                out.write(p, name)
        for directory in ("articles", "images", "assets"):
            for p in sorted((root / directory).rglob("*")):
                if p.is_file() and p.suffix.lower() in {".html", ".jpg", ".jpeg", ".png", ".webp", ".avif", ".gif", ".svg", ".ico"}:
                    if p.suffix.lower() == ".html":
                        out.writestr(p.relative_to(root).as_posix(), p.read_text(encoding="utf-8").replace('href="https://plainnews.app/', 'href="/'))
                    else:
                        out.write(p, p.relative_to(root).as_posix())
        # Some legacy canonical articles live in the root rather than articles/.
        for p in sorted(root.glob("20*.html")):
            out.writestr(p.name, p.read_text(encoding="utf-8").replace('href="https://plainnews.app/', 'href="/'))
        out.writestr("README-preview.txt", "Extract this archive to a folder. Open a terminal in that folder and run:\n\n"
                     "  python -m http.server 8765 --bind 127.0.0.1\n\n"
                     "On Windows you may use py instead of python. Open http://127.0.0.1:8765/ in your browser.\n"
                     "This is a local snapshot; download the latest successful workflow artifact for the newest edition.\n"
                     "The preview is not an authenticated live web service. Only a private source repository restricts repository/artifact access.\n")
    return destination

if __name__ == "__main__":
    print(build_preview())
