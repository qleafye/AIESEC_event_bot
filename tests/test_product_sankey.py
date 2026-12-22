"""Воронка на странице: порог 5 людей, Sankey и текстовая таблица из одного кадра."""
from __future__ import annotations

from datetime import date
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from dashboard.product_scope import Frame, StoreHealth, read_frame
from dashboard.product_sankey import build_paths
from tests.test_product_scope import insert, memory, scope

ROOT = Path(__file__).resolve().parents[1]


def _add(conn, event_id, alias, at, **kwargs):
    insert(conn, event_id=event_id, actor_alias=alias, occurred_at=at, received_at=at, **kwargs)


def _pair(conn, index, channel_switch=False):
    alias = f"{index:02d}" + "p" * 62
    flow = f"f{index:02d}"
    _add(conn, f"s{index:02d}", alias, "2026-01-02T07:00:00Z",
         channel="telegram", entry_type="button", button="start", step="start",
         goal="registration", outcome="started", flow_id=flow, screen="registration")
    _add(conn, f"c{index:02d}", alias, "2026-01-02T07:10:00Z",
         channel="miniapp" if channel_switch else "telegram",
         entry_type="accepted_step", step="confirm",
         goal="registration", outcome="stepped", flow_id=flow, screen="form", session_id=f"s{index}")
    _add(conn, f"u{index:02d}", alias, "2026-01-02T07:20:00Z",
         channel="miniapp" if channel_switch else "telegram",
         entry_type="server_result", step="submit",
         goal="registration", outcome="succeeded", flow_id=flow, screen="form", session_id=f"s{index}")


def _view(conn, goal="registration", channel=None, query=None):
    frame = read_frame(conn, scope())
    return build_paths(frame, scope(), goal, channel, query or {
        "role": "participant", "start": "2026-01-01", "end": "2026-01-10", "goal": goal, "view": "paths",
    })


def _html(view) -> str:
    env = Environment(
        loader=FileSystemLoader(str(ROOT / "dashboard" / "templates")),
        autoescape=select_autoescape(["html"]),
    )
    return env.get_template("_product_paths.html").render(paths=view)


def test_replicated_branch_matches_table_and_svg():
    conn = memory()
    for index in range(15):
        _pair(conn, index, channel_switch=index < 5)
    view = _view(conn)
    assert view.state == "ready"
    assert view.goal_label == "Регистрация"
    assert view.people == 15
    assert view.attempts == 15
    assert view.conversion_num == 15 and view.conversion_den == 15
    assert view.share_label == "100%"
    assert any(row.label == "Завершена" and row.people == 15 and row.attempts == 15 for row in view.statuses)
    assert sum(edge.attempts for edge in view.edges) == sum(route.attempts * max(len(route.edge_keys), 1) for route in view.routes if route.people)
    edge_people = sum(edge.people for edge in view.edges)
    assert edge_people == 30
    html = _html(view)
    assert "Чат" in html and "Mini App" in html
    assert "Подтверждение" in html and "Отправка" in html
    assert "<script" not in html
    assert "p" * 62 not in html
    assert "data-edge=\"0|telegram|start&gt;1|" in html
    widths = sorted({edge.width for edge in view.edges})
    assert len(widths) >= 2
    assert widths[-1] > widths[0]


def test_single_path_is_one_ribbon():
    conn = memory()
    for index in range(5):
        _pair(conn, index, channel_switch=False)
    view = _view(conn, channel="telegram")
    assert view.channel_label == "Чат"
    assert len(view.routes) == 1
    assert len(view.edges) == 2
    assert view.routes[0].people == 5
    assert view.routes[0].attempts == 5
    assert view.edges[0].attempts == 5
    html = _html(view)
    assert html.count('class="paths-flow"') == 2
    assert "Показаны все пути" in html
    assert 'id="paths-reset"' in html
    assert 'tabindex="0"' in html
    assert 'role="button"' in html


def test_rare_branch_and_residual_stay_out_of_markup():
    conn = memory()
    for index in range(5):
        _pair(conn, index, channel_switch=False)
    alias = "z" * 64
    _add(conn, "rare1", alias, "2026-01-03T07:00:00Z",
         channel="telegram", entry_type="button", button="start", step="start",
         goal="registration", outcome="started", flow_id="rare", screen="registration")
    _add(conn, "rare2", alias, "2026-01-03T07:05:00Z",
         channel="telegram", entry_type="button", button="back", step="cancel",
         goal="registration", outcome="cancelled", flow_id="rare")
    view = _view(conn)
    assert view.people == 6
    html = _html(view)
    assert "cancel" not in html
    assert "z" * 64 not in html
    assert ">1<" not in html
    assert all(edge.people is None or edge.people >= 5 for edge in view.edges)
    assert all(route.people is None or route.people >= 5 for route in view.routes)
    assert "Отменена" not in html or all(row.people is None or row.people >= 5 for row in view.statuses)
    assert all(step.people >= 5 for step in view.steps)
    assert all("Отмена" not in step.label for step in view.steps)
    assert "<script" not in html


def test_empty_and_small_cohorts_have_no_graph():
    conn = memory()
    empty = _view(conn, goal="shop")
    assert empty.state == "empty"
    assert empty.edges == () and empty.nodes == ()
    assert "За период нет действий" in _html(empty)
    for index in range(2):
        _pair(conn, index)
    small = _view(conn)
    assert small.state == "small"
    assert small.people is None and small.edges == ()
    html = _html(small)
    assert "Недостаточно данных" in html
    assert "data-edge" not in html
    assert "paths-step" not in html
    assert "p" * 62 not in html


def test_repeat_position_and_collapsed_tail():
    conn = memory()
    for index in range(5):
        alias = f"{index:02d}" + "q" * 62
        flow = f"q{index:02d}"
        steps = ["start", "confirm", "start", "confirm", "submit"]
        for step_index, step in enumerate(steps):
            minute = 10 + step_index
            outcome = "started" if step_index == 0 else "succeeded" if step == "submit" else "stepped"
            entry = "button" if step_index == 0 else "server_result" if step == "submit" else "accepted_step"
            _add(conn, f"q{index}{step_index}", alias, f"2026-01-04T08:{minute:02d}:00Z",
                 channel="telegram", entry_type=entry, step=step, button="start" if step == "start" else None,
                 goal="receipt", outcome=outcome, flow_id=flow)
    view = _view(conn, goal="receipt")
    positions = [node.position for node in view.nodes if node.action_label == "Старт"]
    assert positions == [0, 2]
    assert len({node.key for node in view.nodes}) == len(view.nodes)
    start_steps = [step for step in view.steps if "Старт" in step.label]
    assert len(start_steps) == 2
    assert all(step.drop_label is None or step.drop_label.endswith("% людей") for step in view.steps)

    conn = memory()
    for index in range(5):
        alias = f"{index:02d}" + "w" * 62
        flow = f"w{index:02d}"
        for step_index in range(14):
            step = "start" if step_index == 0 else "submit" if step_index == 13 else "confirm"
            outcome = "started" if step_index == 0 else "succeeded" if step_index == 13 else "stepped"
            entry = "button" if step_index == 0 else "server_result" if step_index == 13 else "accepted_step"
            _add(conn, f"w{index:02d}{step_index:02d}", alias, f"2026-01-04T08:{step_index:02d}:00Z",
                 channel="miniapp", entry_type=entry, step=step,
                 goal="shop", outcome=outcome, flow_id=flow, session_id=f"sw{index}", screen="shop")
    long = _view(conn, goal="shop", channel="miniapp")
    assert long.channel_label == "Mini App"
    assert any("Дальше по пути" in route.sequence for route in long.routes if route.people)
    assert any(step.note and "собран" in step.note for step in long.steps)
    assert any("Дальше по пути" in step.label for step in long.steps)
    html = _html(long)
    assert "flow_id" not in html and "w" * 62 not in html


def test_missing_store_and_gap_do_not_draw_false_edges():
    health = StoreHealth("missing", ("missing_tables",), 0, None, None)
    frame = Frame((), health, date(2026, 1, 1), date(2026, 1, 10))
    view = build_paths(frame, scope(), "registration", None, {})
    assert view.state == "not_started"
    assert "Сбор ещё не начался" in _html(view)
    assert view.edges == ()

    conn = memory()
    conn.execute("DELETE FROM analytics_schema")
    frame = read_frame(conn, scope())
    broken = build_paths(frame, scope(), "registration", "", {})
    assert broken.edges == ()


def test_cross_channel_filter_keeps_later_miniapp_step():
    conn = memory()
    for index in range(5):
        _pair(conn, index, channel_switch=True)
    view = _view(conn, channel="telegram")
    assert view.attempts == 5
    assert any(node.channel_label == "Mini App" and node.action_label == "Подтверждение" for node in view.nodes)
    assert any("Чат → Mini App" in route.channels for route in view.routes)


def test_paths_markup_has_keyboard_and_mobile_hooks():
    conn = memory()
    for index in range(5):
        _pair(conn, index)
    html = _html(_view(conn))
    assert 'data-product-paths' in html
    assert 'class="paths-list"' in html
    assert 'aria-pressed="false"' in html
    script = (ROOT / "dashboard" / "static" / "product.js").read_text(encoding="utf-8")
    assert "eval(" not in script and "innerHTML" not in script
    assert "paths-reset" in script and "popstate" in script and "keydown" in script
    css = (ROOT / "dashboard" / "static" / "product-paths.css").read_text(encoding="utf-8")
    assert "max-width: 700px" in css and "prefers-reduced-motion" in css and "44px" in css
    assert "paths-step-bar" in css


def test_attempt_conversion_and_depth_funnel_for_repeated_tries():
    conn = memory()
    for index in range(5):
        alias = f"{index:02d}" + "m" * 62
        _add(conn, f"a{index:02d}", alias, "2026-01-02T07:00:00Z",
             channel="telegram", entry_type="button", button="start", step="start",
             goal="registration", outcome="started", flow_id=f"ok{index:02d}", screen="registration")
        _add(conn, f"b{index:02d}", alias, "2026-01-02T07:10:00Z",
             channel="telegram", entry_type="accepted_step", step="confirm",
             goal="registration", outcome="stepped", flow_id=f"ok{index:02d}", screen="form")
        _add(conn, f"c{index:02d}", alias, "2026-01-02T07:20:00Z",
             channel="telegram", entry_type="server_result", step="submit",
             goal="registration", outcome="succeeded", flow_id=f"ok{index:02d}", screen="form")
        _add(conn, f"d{index:02d}", alias, "2026-01-03T07:00:00Z",
             channel="telegram", entry_type="button", button="start", step="start",
             goal="registration", outcome="started", flow_id=f"no{index:02d}", screen="registration")
        _add(conn, f"e{index:02d}", alias, "2026-01-03T07:05:00Z",
             channel="telegram", entry_type="button", button="back", step="cancel",
             goal="registration", outcome="cancelled", flow_id=f"no{index:02d}")
    view = _view(conn)
    assert view.people == 5 and view.attempts == 10
    assert view.conversion_num == 5 and view.conversion_den == 10
    assert view.conversion_people_num == 5 and view.conversion_people_den == 5
    assert view.share_label == "50%"
    assert view.median_steps_label
    html = _html(view)
    assert "5 из 10 попыток" in html
    assert "5 из 5 человек" in html
    assert "paths-steps" in html and "<script" not in html
    assert all("cancel" not in step.label and "cancel" not in (step.note or "") for step in view.steps)
    assert [step.attempts for step in view.steps] == [10, 10, 5]
    assert [step.people for step in view.steps] == [5, 5, 5]
    assert "Подтверждение" in view.steps[1].label and "Отмена" in view.steps[1].label
    assert view.steps[1].width == 100 and view.steps[2].width == 50
    assert view.steps[2].drop_label == "От прошлого шага не дошли 0% людей"
    assert "Пропущенные глубины не добавляются" in html

    sparse = memory()
    for index in range(4):
        alias = f"{index:02d}" + "n" * 62
        for copy in range(3):
            flow = f"s{index}{copy}"
            _add(sparse, f"s{index}{copy}a", alias, f"2026-01-0{copy + 2}T07:00:00Z",
                 channel="telegram", entry_type="button", button="start", step="start",
                 goal="registration", outcome="started", flow_id=flow, screen="registration")
            _add(sparse, f"s{index}{copy}b", alias, f"2026-01-0{copy + 2}T07:20:00Z",
                 channel="telegram", entry_type="server_result", step="submit",
                 goal="registration", outcome="succeeded", flow_id=flow, screen="form")
    for index in range(5):
        alias = f"{index + 4:02d}" + "n" * 62
        _add(sparse, f"x{index}a", alias, "2026-01-06T07:00:00Z",
             channel="telegram", entry_type="button", button="start", step="start",
             goal="registration", outcome="started", flow_id=f"x{index}", screen="registration")
        _add(sparse, f"x{index}b", alias, "2026-01-06T07:05:00Z",
             channel="telegram", entry_type="button", button="back", step="cancel",
             goal="registration", outcome="cancelled", flow_id=f"x{index}")
    hidden = _view(sparse)
    assert hidden.people == 9 and hidden.attempts == 17
    assert hidden.conversion_num is None and hidden.conversion_den is None
    assert hidden.conversion_people_num is None
    assert hidden.median_steps_label is None
    assert hidden.steps == () or all(step.people >= 5 for step in hidden.steps)


def test_funnel_bar_stretches_and_kpis_split_secondary_line():
    conn = memory()
    for index in range(5):
        _pair(conn, index)
    html = _html(_view(conn))
    assert 'preserveAspectRatio="none"' in html
    css = (ROOT / "dashboard" / "static" / "product-paths.css").read_text(encoding="utf-8")
    assert "display: block" in css
    assert ".paths-base" in css


def test_same_action_on_two_channels_is_not_repeated_bare():
    conn = memory()
    for index in range(10):
        _pair(conn, index, channel_switch=index < 5)
    view = _view(conn)
    labels = [step.label for step in view.steps]
    assert labels
    assert all("Подтверждение · Подтверждение" not in label for label in labels)
    joined = " ".join(labels)
    assert "Подтверждение, Чат" in joined and "Подтверждение, Mini App" in joined


def test_single_hidden_route_does_not_leave_a_residual_of_one():
    conn = memory()
    for index in range(5):
        _pair(conn, index, channel_switch=False)
    for index in range(5, 10):
        _pair(conn, index, channel_switch=True)
    alias = "y" * 64
    _add(conn, "rare1", alias, "2026-01-03T07:00:00Z",
         channel="telegram", entry_type="button", button="start", step="start",
         goal="registration", outcome="started", flow_id="rare", screen="registration")
    _add(conn, "rare2", alias, "2026-01-03T07:05:00Z",
         channel="telegram", entry_type="button", button="back", step="cancel",
         goal="registration", outcome="cancelled", flow_id="rare")
    view = _view(conn)
    assert view.people == 11
    published = [route.people for route in view.routes if route.people is not None]
    assert published
    assert all(count >= 5 for count in published)
    assert view.people - sum(published) != 1
    assert view.edges
    assert all(edge.people is None or edge.people >= 5 for edge in view.edges)
    html = _html(view)
    assert ">1<" not in html
    assert "из" in html
    assert "data-source-attempts" in html
    for edge in view.edges:
        assert edge.source_attempts is not None and edge.source_attempts >= edge.attempts


def test_all_suppressed_routes_say_insufficient_without_counts():
    conn = memory()
    for index in range(5):
        _pair(conn, index, channel_switch=False)
    alias = "z" * 64
    _add(conn, "rare1", alias, "2026-01-03T07:00:00Z",
         channel="telegram", entry_type="button", button="start", step="start",
         goal="registration", outcome="started", flow_id="rare", screen="registration")
    _add(conn, "rare2", alias, "2026-01-03T07:05:00Z",
         channel="telegram", entry_type="button", button="back", step="cancel",
         goal="registration", outcome="cancelled", flow_id="rare")
    view = _view(conn)
    assert all(route.people is None for route in view.routes)
    html = _html(view)
    assert "Недостаточно данных" in html
    assert "Отмена" not in html
    assert ">1<" not in html
