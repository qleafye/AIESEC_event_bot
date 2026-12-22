#!/usr/bin/env python3
"""Build standalone Russian-language guides from the Markdown in this checkout."""

import argparse
import base64
from collections import Counter
from dataclasses import dataclass, field
from html import escape
from os.path import abspath
from pathlib import Path
import re
import sys
import unicodedata
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt
from markdown_it.token import Token


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
ROLES = {"Delegate": "participant.md", "Payment": "payment.md", "Volunteer": "volunteer.md"}
NAMES = {
    "Organizer": "Организатор",
    "Delegate": "Делегат",
    "Payment": "Оплата",
    "Volunteer": "Волонтёр",
}
START = {
    "Organizer": ("Настроить работу города", "Откройте панель организатора и проверьте выбранный город и сезон."),
    "Delegate": ("Подать заявку", "Откройте бота своего события и нажмите «Начать»."),
    "Payment": ("Проверить оплату", "Откройте заявку и проверьте её статус перед оплатой."),
    "Volunteer": ("Начать смену на входе", "Откройте экран отметок и проверьте город и событие."),
}
ORGANIZER_ACTIONS = {
    "moderator-когда-придёт-уведомление-о-заявке": "Уведомления о заявках",
    "moderator-чеки": "Проверить чек",
    "organizers-анкета": "Закрыть приём заявок в городе",
    "ambassadors-подготовить-и-запустить": "Запустить конкурс",
}
ADDRESS = re.compile(
    r"(?i)\b(?:https?://[^\s<>]+|(?:www\.|t\.me/)[^\s<>]+)"
    r"|\b[\w.+-]+@[\w.-]+\.[a-z]{2,}\b"
)
IDENTIFIER = re.compile(
    r"(?i)\b\d{5,}:[a-z0-9_-]{20,}\b|\b\d{7,}\b"
    r"|(?<!\d)\+?[78][\s(-]*\d{3}[\s)-]*\d{3}[-\s]*\d{2}[-\s]*\d{2}(?!\d)"
    r"|(?<!\w)@(?!(?:username)\b)[a-z0-9_]{3,}\b"
)


def safe_text(value):
    """Keep instructions about credentials and addresses without their live values."""
    value = ADDRESS.sub(
        lambda match: match[0] if match[0] == "https://t.me/" else "адрес из материалов события",
        value,
    )
    value = re.sub(r"(?i)(?<!\w)@youlead2026_bot\b", "бот прошедшего форума", value)
    return IDENTIFIER.sub("учебный идентификатор", value)


def slug(value):
    value = unicodedata.normalize("NFC", value).lower()
    value = re.sub(r"[^\w -]", "", value)
    return re.sub(r"[- ]+", "-", value).strip("-") or "раздел"


def token_text(token):
    if token.type in {"softbreak", "hardbreak"}:
        return " "
    if token.children:
        return "".join(token_text(child) for child in token.children)
    if token.type in {"text", "code_inline", "image"}:
        return safe_text(token.content)
    return ""


@dataclass
class Step:
    anchor: str
    label: str
    level: int
    tokens: list[Token]


@dataclass
class Chapter:
    role: str
    path: Path
    steps: list[Step] = field(default_factory=list)
    fragments: dict[str, str] = field(default_factory=dict)


def read_chapter(md, role, path, used_ids):
    chapter = Chapter(role, path)
    tokens = md.parse(path.read_text(encoding="utf-8-sig"))
    boundaries = [i for i, t in enumerate(tokens) if t.type == "heading_open" and t.level == 0]
    if not boundaries or boundaries[0]:
        label = "Введение" if boundaries else NAMES[role]
        anchor = reserve(used_ids, slug(path.stem) + "-" + slug(label))
        first = boundaries[0] if boundaries else len(tokens)
        title = Token("heading_open", "h2", 1, attrs={"id": anchor, "tabindex": "-1"})
        inline = Token("inline", "", 0, children=[Token("text", "", 0, content=label)])
        chapter.steps.append(Step(anchor, label, 2, [title, inline, Token("heading_close", "h2", -1), *tokens[:first]]))

    ids = set()
    for start, end in zip(boundaries, [*boundaries[1:], len(tokens)]):
        opening, inline, closing = tokens[start:start + 3]
        label = token_text(inline).strip() or "Раздел"
        source_fragment = slug(label)
        github_fragment = re.sub(r"[^\w -]", "", label.lower()).replace(" ", "-")
        fragment = reserve(ids, source_fragment, first_suffix=1)
        anchor = reserve(used_ids, slug(path.stem) + "-" + fragment)
        chapter.fragments[fragment] = anchor
        chapter.fragments.setdefault(github_fragment, anchor)
        level = min(int(opening.tag[1:]) + 1, 6)
        opening.tag = closing.tag = f"h{level}"
        opening.attrSet("id", anchor)
        opening.attrSet("tabindex", "-1")
        chapter.steps.append(Step(anchor, label, level, tokens[start:end]))
    return chapter


def reserve(used, name, first_suffix=2):
    candidate = name
    suffix = first_suffix
    while candidate in used:
        candidate = f"{name}-{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def link_destination(chapter, href, chapters, source):
    try:
        parts = urlsplit(href)
    except ValueError:
        return None, "некорректный адрес"
    if parts.scheme or parts.netloc:
        return None, "внешний адрес"
    relative = unquote(parts.path)
    if parts.query or relative.startswith("/") or any(character in relative for character in "\\:\x00"):
        return None, "адрес вне комплекта"
    path = Path(abspath(chapter.path.parent / relative)) if relative else chapter.path
    target = chapters.get(path)
    if target is None:
        return None, "файл отсутствует" if path.is_relative_to(source) else "файл вне комплекта"
    fragment = unicodedata.normalize("NFC", unquote(parts.fragment))
    if fragment:
        anchor = target.fragments.get(fragment) or target.fragments.get(slug(fragment))
        if anchor is None:
            return None, "раздел отсутствует"
    else:
        anchor = target.steps[0].anchor
    prefix = "" if target.role == chapter.role else f"{target.role}.html"
    return f"{prefix}#{anchor}", None


def prepare_tokens(tokens, chapter, chapters, diagnostics, source):
    links = []
    for token in tokens:
        if token.type == "link_open":
            href = token.attrGet("href") or ""
            destination, reason = link_destination(chapter, href, chapters, source)
            links.append(destination)
            if destination:
                token.attrs = {"href": destination}
            else:
                token.tag = "span"
                token.attrs = {"class": "unavailable-link", "title": f"Ссылка недоступна офлайн. {reason.capitalize()}."}
                # External links can contain private values in their URL.
                locator = safe_text(unquote(href)) if reason != "внешний адрес" else "[внешняя ссылка]"
                diagnostics[(chapter.path.relative_to(source).as_posix(), locator, reason)] += 1
        elif token.type == "link_close":
            if links and not links.pop():
                token.tag = "span"
        elif token.type == "image":
            token.type = "text"
            token.content = "Изображение. " + token_text(token)
            token.attrs = {}
            token.children = None
        if token.type in {"text", "code_inline", "code_block", "fence"}:
            token.content = safe_text(token.content)
            if token.info:
                token.info = safe_text(token.info)
        if token.children:
            prepare_tokens(token.children, chapter, chapters, diagnostics, source)


def embedded_styles():
    static = ROOT / "miniapp/static"
    fonts = []
    for name, family, weight, style in (
        ("lato-400", "Lato", 400, "normal"),
        ("lato-700", "Lato", 700, "normal"),
        ("raleway-800", "Raleway", 800, "normal"),
        ("raleway-800italic", "Raleway", 800, "italic"),
    ):
        data = base64.b64encode((static / "fonts" / f"{name}.woff2").read_bytes()).decode("ascii")
        fonts.append(f"@font-face{{font-family:{family};src:url(data:font/woff2;base64,{data});font-weight:{weight};font-style:{style}}}")
    pattern = base64.b64encode((static / "pattern/youlead.webp").read_bytes()).decode("ascii")
    css = (HERE / "reader.css").read_text(encoding="utf-8")
    return "\n".join(fonts) + "\n" + css.replace("PATTERN_DATA", pattern)


def html_page(title, css, body, script=""):
    return f"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; font-src data:; base-uri 'none'; form-action 'none'">
<title>{escape(title)}</title>
<style>{css}</style>
</head>
<body>
<a class="skip" href="#main">К основному содержимому</a>
<header class="masthead">
  <div class="wrap"><span class="brand">YouLead <span class="year"><span>27</span></span></span></div>
</header>
{body}
{script}
</body>
</html>
"""


def render_index(css, sha):
    cards = "\n".join(
        f'<li><article><p>{NAMES[role]}</p><h2><a href="{role}.html">{title}</a></h2><p>{action}</p></article></li>'
        for role, (title, action) in START.items()
    )
    body = f"""<main class="wrap index" id="main" tabindex="-1">
<div class="index-heading">
  <h1>Руководства</h1>
  <a class="map-link" href="YouLead27.html">Карта YouLead 27 →</a>
</div>
<ul class="cards">{cards}</ul>
<footer>Версия {sha}</footer>
</main>"""
    return html_page("Руководства · YouLead 27", css, body)


def render_guide(md, role, chapters, css, script, sha):
    title = NAMES[role]
    toc = "\n".join(
        f'<li><a href="#{escape(chapter.steps[0].anchor, quote=True)}">{escape(chapter.steps[0].label)}</a></li>'
        for chapter in chapters
    )
    if len(chapters) == 1:
        toc = "\n".join(
            f'<li><a href="#{escape(step.anchor, quote=True)}">{escape(step.label)}</a></li>'
            for step in chapters[0].steps
        )
    quick_actions = ""
    if role == "Organizer":
        ids = {step.anchor for chapter in chapters for step in chapter.steps}
        actions = "".join(
            f'<li><a href="#{anchor}">{label}</a></li>'
            for anchor, label in ORGANIZER_ACTIONS.items() if anchor in ids
        )
        if actions:
            quick_actions = f'<nav class="quick-actions" aria-label="Частые действия"><ul>{actions}</ul></nav>'
    content = []
    for chapter in chapters:
        content.append('<article class="chapter">')
        for step in chapter.steps:
            markup = md.renderer.render(step.tokens, md.options, {})
            markup = markup.replace("<table>", '<div class="table-wrap" tabindex="0" role="region" aria-label="Таблица"><table>').replace("</table>", "</table></div>")
            content.append(
                '<section class="step">'
                f'{markup}<div class="step-actions"><button type="button" class="copy" data-js>Копировать шаг</button>'
                '<a href="#contents">К оглавлению</a></div></section>'
            )
        content.append("</article>")
    content_html = "\n".join(content)
    body = f"""<main class="wrap guide" id="main" tabindex="-1" data-role="{role}" data-revision="{sha}">
<div class="guide-links"><a href="index.html">← Все руководства</a><a href="#notes-panel" data-js>Личные заметки</a></div>
<h1>{title}</h1>
<div class="search panel" data-js>
  <label for="query">Найти шаг</label>
  <div class="search-row"><input id="query" type="search" placeholder="Например, заявка" autocomplete="off" aria-controls="results"><button type="button" id="clear" hidden>Очистить</button></div>
  <p id="status" role="status" hidden></p>
  <ol id="results" aria-label="Результаты поиска" hidden></ol>
</div>
{quick_actions}
<div class="guide-layout">
  <nav class="contents panel" id="contents" tabindex="-1" aria-labelledby="contents-title">
    <details open>
      <summary><h2 id="contents-title">Оглавление</h2></summary>
      <ul>{toc}</ul>
    </details>
  </nav>
  <div id="content">{content_html}</div>
</div>
<div class="panel notes" id="notes-panel" data-js>
  <label for="notes">Личные заметки</label>
  <textarea id="notes" rows="5"></textarea>
  <p id="storage" role="status"></p>
  <button type="button" id="save">Скачать HTML с заметками</button>
</div>
<div id="copy-status" class="screen-reader" role="status"></div>
<dialog id="copy-fallback" aria-labelledby="copy-title">
  <h2 id="copy-title">Скопировать шаг вручную</h2>
  <p>Текст выделен. Используйте команду копирования на своём устройстве.</p>
  <textarea id="copy-text" aria-label="Текст шага" rows="6" readonly></textarea>
  <button type="button" id="copy-close">Закрыть</button>
</dialog>
<footer>Версия {sha}</footer>
</main>"""
    return html_page(f"{title} · YouLead 27", css, body, f"<script>\n{script}\n</script>")


def print_guides(out):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            args=["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"],
            timeout=30_000,
        )
        with browser.new_context(offline=True, java_script_enabled=False) as context:
            page = context.new_page()
            for role in NAMES:
                page.goto((out / f"{role}.html").resolve().as_uri(), wait_until="load")
                page.emulate_media(media="print", color_scheme="light")
                # Chromium must lay out the document with the embedded fonts before printing.
                page.evaluate("document.fonts.ready.then(() => undefined)")
                page.locator(".contents details").evaluate("(details) => { details.open = true; }")
                # PDF links to sibling HTML would expose the absolute build path.
                page.locator('a[href]:not([href^="#"])').evaluate_all(
                    "(links) => links.forEach((link) => link.removeAttribute('href'))"
                )
                page.pdf(
                    path=out / f"{role}.pdf",
                    prefer_css_page_size=True,
                    print_background=True,
                    outline=True,
                    tagged=True,
                )
        browser.close()


def build(out, source, sha, pdf=False):
    if not re.fullmatch(r"[a-fA-F0-9]{12}", sha):
        raise ValueError("--sha: ожидается 12 шестнадцатеричных символов")
    source = source.resolve()
    readme = source / "README.md"
    paths = {role: [source / "current" / name] for role, name in ROLES.items()}
    paths["Organizer"] = [readme, *sorted(path for path in source.glob("*.md") if path != readme)]
    missing = [path.relative_to(source).as_posix() for files in paths.values() for path in files if not path.is_file()]
    if missing:
        raise ValueError("Нет исходных файлов: " + ", ".join(missing))

    md = MarkdownIt("commonmark", {"html": False}).enable("table")
    groups = {}
    for role in NAMES:
        used_ids = set()
        groups[role] = [read_chapter(md, role, path.resolve(), used_ids) for path in paths[role]]
    chapters = {chapter.path: chapter for group in groups.values() for chapter in group}
    diagnostics = Counter()
    for chapter in chapters.values():
        for step in chapter.steps:
            prepare_tokens(step.tokens, chapter, chapters, diagnostics, source)
    for (path, href, reason), count in sorted(diagnostics.items()):
        occurrences = f" ({count})" if count > 1 else ""
        print(f"Недоступная ссылка: {path} → {href}. {reason.capitalize()}{occurrences}.", file=sys.stderr)

    css = embedded_styles()
    script = (HERE / "reader.js").read_text(encoding="utf-8")
    pages = {"index": render_index(css, sha.lower())}
    pages.update({role: render_guide(md, role, chapters, css, script, sha.lower()) for role, chapters in groups.items()})
    out.mkdir(parents=True, exist_ok=True)
    for name, content in pages.items():
        (out / f"{name}.html").write_text(content, encoding="utf-8", newline="\n")
    if pdf:
        print_guides(out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="каталог назначения")
    parser.add_argument("--sha", required=True, help="12 шестнадцатеричных символов")
    parser.add_argument("--sources", type=Path, default=ROOT / "docs/guide", help="каталог Markdown вместо docs/guide")
    parser.add_argument("--pdf", action="store_true", help="напечатать четыре руководства через локальный Playwright Chromium")
    args = parser.parse_args()
    try:
        build(args.out, args.sources, args.sha, args.pdf)
    except (ValueError, OSError) as exc:
        parser.exit(2, f"{exc}\n")


if __name__ == "__main__":
    main()
