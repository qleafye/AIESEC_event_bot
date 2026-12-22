"""Build the standalone navigation map and its compact printable edition."""

import argparse
import base64
import json
import re
from html import escape
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SNAPSHOT_SOURCE = ROOT / "docs/youlead27-map/source/navigation.json"
GUIDES = {
    "Organizer": "организатору",
    "Delegate": "делегату",
    "Payment": "по оплате",
    "Volunteer": "волонтёру",
}
FONT_FILES = (
    ("lato-400", "Lato", 400, "normal"),
    ("lato-700", "Lato", 700, "normal"),
    ("raleway-800", "Raleway", 800, "normal"),
    ("raleway-800italic", "Raleway", 800, "italic"),
)
PLACEHOLDER = re.compile(r"@@([A-Z_]+)@@")
PUBLIC_CHANNEL_EXAMPLE = re.compile(r"https?://t\.me/[A-Za-z0-9_]+")


def substitute(template, **values):
    return PLACEHOLDER.sub(lambda match: str(values[match[1]]), template)


def read_local(name):
    return (HERE / name).read_text(encoding="utf-8")


def embed_file(path, mime):
    return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def snapshot_nodes(nodes):
    for node in nodes:
        yield node
        yield from snapshot_nodes(node.get("c", ()))


def load_snapshot():
    tree = json.loads(SNAPSHOT_SOURCE.read_text(encoding="utf-8"))
    for node in snapshot_nodes(tree):
        if node["t"] == "📣 Канал: ссылка" and "d" in node:
            node["d"] = PUBLIC_CHANNEL_EXAMPLE.sub("t.me/имя_канала", node["d"])
    return tree


def render_styles():
    static = ROOT / "miniapp/static"
    fonts = []
    for filename, family, weight, style in FONT_FILES:
        src = embed_file(static / "fonts" / (filename + ".woff2"), "font/woff2")
        fonts.append(
            f"@font-face {{ font-family: {family}; font-weight: {weight}; font-style: {style};"
            f" font-display: swap; src: url({src}) format('woff2'); }}"
        )
    pattern = embed_file(static / "pattern/youlead.webp", "image/webp")
    return substitute(read_local("map-style.css"), FONTS="\n".join(fonts), PATTERN=pattern)


def render_route(route):
    guide = route["guide"]
    steps = "\n".join(
        f"<li><strong>{escape(label)}</strong><br>{escape(description)}</li>"
        for label, description in route["steps"]
    )
    return f"""
    <article class="print-route" id="pdf-{escape(route['id'])}">
      <h3>{escape(route['t'])}</h3>
      <p class="route-meta">{escape(route['scope'])}. {escape(route['right'])}</p>
      <ol>{steps}</ol>
      <p class="print-back"><a href="#pdf-index">К оглавлению</a> ·
        Руководство {GUIDES[guide]} ({escape(guide)}.html)</p>
    </article>
    """


def render(tree, routes, sha):
    payload = {"tree": tree, "routes": routes, "guides": GUIDES}
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    tasks = "\n".join(
        f'<a class="task" href="#{escape(route["id"])}">{escape(route["t"])}'
        '<span class="arrow" aria-hidden="true">→</span></a>'
        for route in routes
    )
    guides = "\n".join(f'<li><a href="{name}.html">{label.capitalize()}</a></li>' for name, label in GUIDES.items())
    print_index = "\n".join(
        f'<li><a href="#pdf-{escape(route["id"])}">{escape(route["t"])}</a></li>'
        for route in routes
    )
    return substitute(
        read_local("map-template.html"),
        STYLES=render_styles(),
        SCRIPT=read_local("map-browser.js"),
        DATA=data,
        SHA=sha,
        TASKS=tasks,
        COUNT=sum(1 for _ in snapshot_nodes(tree)),
        GUIDES=guides,
        PRINT_INDEX=print_index,
        PRINT_ROUTES="\n".join(map(render_route, routes)),
    )


def render_pdf(target, output):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(args=["--disable-background-networking"])
        try:
            page = browser.new_page(offline=True, color_scheme="light")
            page.route("**/*", lambda route: (
                route.continue_() if route.request.url.startswith(("file:", "data:")) else route.abort()
            ))
            page.goto(target.as_uri(), wait_until="load")
            page.evaluate("document.fonts.ready")
            page.pdf(
                path=str(output),
                print_background=True,
                prefer_css_page_size=True,
                tagged=True,
                outline=True,
            )
        finally:
            browser.close()


def build(out, sha, pdf=False):
    if not re.fullmatch(r"[a-fA-F0-9]{12}", sha):
        raise ValueError("sha must be 12 hexadecimal characters")

    tree = load_snapshot()
    routes = json.loads(read_local("map-routes.json"))
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    target = out / "YouLead27.html"
    target.write_text(render(tree, routes, sha), encoding="utf-8")
    if pdf:
        render_pdf(target, out / "YouLead27.pdf")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, help="directory for YouLead27.html and optionally YouLead27.pdf")
    parser.add_argument("--sha", required=True, help="12 hexadecimal digits identifying the reviewed source")
    parser.add_argument("--pdf", action="store_true", help="build the PDF using local Playwright Chromium")
    args = parser.parse_args()
    build(args.out, args.sha, args.pdf)
