from pathlib import Path
import re
import shutil
import subprocess
import sys
from urllib.parse import unquote, urlsplit

from bs4 import BeautifulSoup
import fitz
from playwright.sync_api import sync_playwright
import pytest

from tools.yl27_docs import build as reader


SHA = "123456abcdef"


@pytest.fixture(scope="module")
def guides(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("reader")
    source = tmp / "source"
    organizer_sources = sorted((reader.ROOT / "docs/guide").glob("*.md"))
    assert len(organizer_sources) >= 14
    (source / "current").mkdir(parents=True)
    for path in organizer_sources:
        shutil.copyfile(path, source / path.name)
    synthetic_token = f"{123_456_789}:{'x' * 36}"
    samples = {
        "participant.md": f"""# Учебный путь делегата

[Как открыть заявку](#учебная-заявка) · [Раздел организатора](../README.md#что-хотите-сделать) ·
[Как оплатить](payment.md#вариант-оплаты) · [Участок потерян](#потерянный-участок).

## Учебная заявка

Артефакт первой строки.

- Подготовьте данные.
- Откройте анкету.

[Второй повтор](#повтор-1). [Синтетический адрес](https://example.test/hidden).
@example_live_bot, person@example.test, {synthetic_token}.

## Повтор

Первый шаг.

## Повтор

Второй шаг.

## ДлинныйзаголовоксословамиДлинныйзаголовоксословамиДлинныйзаголовоксословами

Финальная проверка руководства.

## Правки в анкете

Откройте редактирование и исправьте опечатку.
""",
        "payment.md": """# Учебная оплата

## Вариант оплаты

Только в учебном примере проверьте заявку для NatCo 26. Перед переводом проверьте сумму.

| Действие | Ответ |
| --- | --- |
| Передать квитанцию | Получить подтверждение |

[Вернуться к заявке](participant.md#учебная-заявка)

## Кто проверяет платёж

Квитанция ждёт подтверждения. Проверку проводит модератор.

## Отправить квитанцию ещё раз

Используйте кнопку повторной загрузки, если это запросил организатор.
""",
        "volunteer.md": """# Учебная смена

## Отметка на входе

Сверьте пропуск и отметьте вход на учебном форуме.

## Поиск по фамилии без QR или телефона

Найдите участника в учебном списке. При отсутствии сети этот поиск недоступен.

## Вход без интернета

Воспользуйтесь согласованным бумажным списком.

## Передать спор старшему

Без интернета направьте участника к ответственному.

## Если QR сканируют снова

Проверьте, осталась ли прежняя отметка участника.
""",
    }
    for name, content in samples.items():
        (source / "current" / name).write_text(content, encoding="utf-8")
    out = tmp / "guides"
    command = [sys.executable, "-B", str(reader.HERE / "build.py"), "--out", str(out), "--sources", str(source), "--sha", SHA]
    build = subprocess.run(command, cwd=tmp, encoding="utf-8", capture_output=True, timeout=30, check=True)
    assert "раздел отсутствует" in build.stderr.lower()
    assert "потерянный-участок" in build.stderr
    assert "REGISTRATION_64.md" in build.stderr and "ADMIN_GUIDE.md" in build.stderr
    assert "example.test" not in build.stderr
    return out, tmp


def test_generated_navigation(guides):
    out, _ = guides
    pages = {path.name: BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser") for path in out.glob("*.html")}
    assert set(pages) == {"index.html", *(f"{role}.html" for role in reader.NAMES)}
    assert len(pages["index.html"].select(".cards article")) == 4
    organizer = pages["Organizer.html"]
    assert len(organizer.select(".chapter")) >= 14
    assert len(organizer.select(".quick-actions a")) == 4
    assert len(organizer.select("table")) > 2
    assert organizer.select_one('[href="#ambassadors-как-устроена-волна-амбассадоров"]')
    participant = pages["Delegate.html"]
    assert participant.select_one('[href="Organizer.html#readme-что-хотите-сделать"]')
    assert participant.select_one('[href="#participant-повтор-1"]')
    assert participant.select_one("#participant-повтор-1").get_text() == "Повтор"
    assert participant.select_one('[href="Payment.html#payment-вариант-оплаты"]')
    assert participant.select_one(".step li").get_text() == "Подготовьте данные."
    assert "NatCo 26" in pages["Payment.html"].get_text()
    for name, page in pages.items():
        assert page.html["lang"] == "ru"
        assert "maximum-scale" not in page.find("meta", attrs={"name": "viewport"})["content"]
        markup = str(page)
        for private in ("YouLead2026_bot", "example_live_bot", "person@example.test", "123456789:"):
            assert private not in markup
        assert markup.count("data:font/woff2;base64,") == 4
        assert "data:image/webp;base64," in markup
        ids = [tag["id"] for tag in page.select("[id]")]
        assert len(ids) == len(set(ids))
        for link in page.select("a[href]"):
            href = urlsplit(link["href"])
            assert not href.scheme and not href.netloc
            if href.path == "YouLead27.html":
                assert name == "index.html"
                continue
            target = pages[href.path or name]
            if href.fragment:
                assert target.find(id=unquote(href.fragment)), (name, link["href"])


def test_browser(guides):
    out, tmp = guides
    requests = []
    errors = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            args=["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"], timeout=30_000
        )
        with browser.new_context(offline=True, accept_downloads=True, viewport={"width": 320, "height": 750}) as context:
            context.on("request", lambda request: requests.append(request.url))
            page = context.new_page()
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.set_default_timeout(8_000)
            page.goto((out / "index.html").as_uri())
            map_link = page.get_by_role("link", name=re.compile("Карта YouLead"))
            assert map_link.bounding_box()["y"] < page.locator(".cards").bounding_box()["y"]
            page.screenshot(path=tmp / "index-320.png")
            page.get_by_role("link", name="Подать заявку").click()
            assert page.title().startswith("Делегат")
            page.locator('#content a[href="Payment.html#payment-вариант-оплаты"]').click()
            assert unquote(urlsplit(page.url).fragment) == "payment-вариант-оплаты"
            page.go_back()
            page.keyboard.press("Tab")
            query = page.locator("#query")
            query.fill("квитанция")
            assert "Найдено" in page.locator("#status").inner_text()
            query.fill("неизвестныйсюжет")
            assert "Шаги не найдены" in page.locator("#status").inner_text()
            assert page.locator("#participant-учебная-заявка").is_visible()
            page.locator("#clear").click()
            assert query.input_value() == ""
            query.fill("регистрация")
            page.locator("#results a[href='#participant-учебная-заявка']").press("Enter")
            assert unquote(urlsplit(page.url).fragment) == "participant-учебная-заявка"
            assert page.locator("#participant-учебная-заявка").evaluate("(heading) => document.activeElement === heading")

            page.evaluate("""Object.defineProperty(navigator, "clipboard", {value: {
              writeText: async (text) => { window.savedStep = text; }
            }, configurable: true})""")
            step = page.locator("section").filter(has=page.locator("#participant-учебная-заявка"))
            step.get_by_role("button", name="Копировать шаг").click()
            copied = page.evaluate("window.savedStep")
            assert "Подготовьте данные." in copied and "Копировать шаг" not in copied

            page.evaluate("""Object.defineProperty(navigator, "clipboard", {value: {
              writeText: async () => { throw new Error("blocked"); }
            }, configurable: true})""")
            step.get_by_role("button", name=re.compile("Копировать шаг|Скопировано")).click()
            fallback = page.locator("#copy-text")
            assert fallback.input_value() == copied
            assert fallback.evaluate("(field) => field.selectionStart === 0 && field.selectionEnd === field.value.length")
            page.keyboard.press("Escape")
            assert not page.locator("#copy-fallback").is_visible()

            notes_text = '\n"кавычки" & </textarea><script>window.noteInjection = true</script>\n'
            page.locator("#notes").fill(notes_text)
            page.reload()
            assert page.locator("#notes").input_value() == notes_text
            payment = context.new_page()
            payment.goto((out / "Payment.html").as_uri())
            assert payment.locator("#notes").input_value() == ""
            payment.locator("#notes").fill("Заметка о другой задаче")
            assert page.locator("#notes").input_value() == notes_text
            with page.expect_download() as downloaded:
                page.locator("#save").click()
            assert downloaded.value.suggested_filename == "Delegate-notes.html"
            exported = tmp / downloaded.value.suggested_filename
            downloaded.value.save_as(exported)
            page.goto(exported.as_uri())
            assert page.locator("#notes").input_value() == notes_text
            assert page.evaluate("window.noteInjection === undefined")
            assert "кавычки" not in exported.read_text(encoding="utf-8")
            assert page.locator("#participant-учебная-заявка").is_visible()

            page.goto((out / "Organizer.html").as_uri())
            assert not page.locator(".contents details").evaluate("(details) => details.open")
            page.get_by_role("link", name="Проверить чек", exact=True).click()
            assert unquote(urlsplit(page.url).fragment) == "moderator-чеки"
            step = page.locator("section").filter(has=page.locator("#moderator-чеки"))
            step.get_by_role("link", name="К оглавлению").click()
            assert page.locator(".contents details").evaluate("(details) => details.open")
            page.locator(".contents summary").press("Enter")
            assert not page.locator(".contents details").evaluate("(details) => details.open")
            for width in (320, 390, 768, 1366):
                page.set_viewport_size({"width": width, "height": 800})
                page.emulate_media(color_scheme="dark" if width in (390, 1366) else "light")
                page.evaluate("window.scrollTo(0, 0)")
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                assert page.evaluate("document.fonts.check('italic 800 24px Raleway')")
                if width in (390, 1366):
                    assert page.locator("body").evaluate("(body) => getComputedStyle(body).backgroundColor") == "rgb(21, 26, 34)"
                page.screenshot(path=tmp / f"organizer-{width}.png")
            page.set_viewport_size({"width": 320, "height": 750})
            page.evaluate("document.documentElement.style.fontSize = '24px'")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        with browser.new_context(offline=True, accept_downloads=True) as blocked:
            blocked.add_init_script('Object.defineProperty(window, "localStorage", {get: () => { throw new Error("blocked"); }});')
            page = blocked.new_page()
            page.goto((out / "Volunteer.html").as_uri())
            assert "недоступно" in page.locator("#storage").inner_text()
            page.locator("#notes").fill("Заметка без хранилища")
            with page.expect_download() as downloaded:
                page.locator("#save").click()
            exported = tmp / "offline-volunteer.html"
            downloaded.value.save_as(exported)
            page.goto(exported.as_uri())
            assert page.locator("#notes").input_value() == "Заметка без хранилища"
        browser.close()
    assert all(url.startswith(("file:", "data:", "blob:")) for url in requests)
    assert not errors


def test_ranked_search(guides):
    out, _ = guides
    scenarios = {
        "Organizer": {
            "недельный конкурс": "ambassadors-как-устроена-волна-амбассадоров",
            "где изменить срок": "organizers-анкета",
            "закрыть Петербург": "organizers-анкета",
            "кто проверяет чек": "moderator-чеки",
            "отменить отказ": "moderator-как-найти-участника-после-решения",
            "правила автоотказа": "organizers-заявки",
            "отбор анкет": "moderator-заявки-в-mini-app",
            "анкеты по одной": "moderator-когда-придёт-уведомление-о-заявке",
        },
        "Delegate": {
            "зарегистрироваться": "participant-учебная-заявка",
            "как исправить": "participant-правки-в-анкете",
        },
        "Payment": {
            "прислать повторно": "payment-отправить-квитанцию-ещё-раз",
            "не проверили оплату": "payment-кто-проверяет-платёж",
            "менеджер": "payment-кто-проверяет-платёж",
        },
        "Volunteer": {
            "гость без телефона": "volunteer-поиск-по-фамилии-без-qr-или-телефона",
            "без телефона": "volunteer-поиск-по-фамилии-без-qr-или-телефона",
            "без камеры": "volunteer-поиск-по-фамилии-без-qr-или-телефона",
            "нет сети": "volunteer-вход-без-интернета",
            "повторный QR": "volunteer-если-qr-сканируют-снова",
            "разрядился телефон": "volunteer-поиск-по-фамилии-без-qr-или-телефона",
        },
    }
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            args=["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"], timeout=30_000
        )
        with browser.new_context(offline=True) as context:
            page = context.new_page()
            page.set_default_timeout(8_000)
            for role, cases in scenarios.items():
                page.goto((out / f"{role}.html").as_uri())
                for phrase, target in cases.items():
                    page.locator("#query").fill(phrase)
                    actual = page.locator("#results a").evaluate_all("(links) => links.map((link) => link.getAttribute('href'))")
                    assert 0 < len(actual) <= 8 and actual[0] == "#" + target, (phrase, actual)
            page.goto((out / "Payment.html").as_uri())
            for phrase in ("деньги", "денег"):
                page.locator("#query").fill(phrase)
                assert page.locator('#results a[href="#payment-вариант-оплаты"]').count() == 1
                assert page.locator('#results a[href="#payment-отправить-квитанцию-ещё-раз"]').count() == 0
            page.goto((out / "Organizer.html").as_uri())
            for phrase, unrelated in (("чек", "#checkin-"), ("чек-ин", "#moderator-чеки")):
                page.locator("#query").fill(phrase)
                assert page.locator("#results a").count() > 0
                assert page.locator(f'#results a[href^="{unrelated}"]').count() == 0
            page.locator("#query").fill("где найти калибровку аквариума")
            assert page.locator("#results a").count() == 0
        browser.close()


def test_pdf(guides):
    out, _ = guides
    reader.print_guides(out)
    assert {path.stem for path in out.glob("*.pdf")} == set(reader.NAMES)
    for role in reader.NAMES:
        with fitz.open(out / f"{role}.pdf") as document:
            text = "\n".join(page.get_text() for page in document)
            assert reader.NAMES[role] in text
            for control in ("Найти шаг", "Личные заметки", "Копировать шаг", "Скачать HTML"):
                assert control not in text
            assert document.get_toc(), role
            links = [link for page in document for link in page.get_links()]
            assert any(link["kind"] in (fitz.LINK_GOTO, fitz.LINK_NAMED) for link in links), (role, links)
            assert not any(link.get("uri", "").startswith("file:") for link in links)
            if role == "Organizer":
                assert "Поддержка" in text
                assert "Провести соревнование амбассадоров" in text
                assert len(document) > 10
                document[0].get_pixmap().save(out.parent / "organizer-print.png")
            if role == "Delegate":
                assert "Финальная проверка руководства." in text
            if role == "Payment":
                assert "Получить подтверждение" in text


def test_missing_sources(tmp_path):
    with pytest.raises(ValueError, match="Нет исходных файлов"):
        reader.build(tmp_path / "out", tmp_path, SHA)
    assert not (tmp_path / "out").exists()
