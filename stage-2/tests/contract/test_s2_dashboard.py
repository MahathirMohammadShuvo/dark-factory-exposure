"""Stage 2 "Dashboard", in a real browser (Playwright, Chromium)."""
import pytest

from cutil import FEED, OPS, SCANNER, Caller, do_reset, ok

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import sync_playwright  # noqa: E402


def tid(name):
    return f"[data-testid='{name}']"


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def page(browser, base_url):
    ctx = browser.new_context(base_url=base_url)
    pg = ctx.new_page()
    pg.foreign = []
    pg.on("request", lambda r: None if r.url.startswith(base_url) or r.url.startswith("data:")
          or r.url.startswith("about:") else pg.foreign.append(r.url))
    yield pg
    ctx.close()


@pytest.fixture
def fleet(http):
    """30 deployments, 4 ecosystems, more than 50 exposures, one overdue, one exploited."""
    deps = [{"deployment_id": f"d{i:02d}", "team_id": "t1", "criticality": 1 + i % 5,
             "windows": [i % 7]} for i in range(30)]
    assert do_reset(http, {"teams": [{"team_id": "t1", "token": "tt1"}], "deployments": deps,
                           "feed_token": FEED, "scanner_token": SCANNER,
                           "ops_token": OPS}).status_code == 204
    feed, scanner, ops = Caller(http, FEED), Caller(http, SCANNER), Caller(http, OPS)
    rel = [("plain", "libp", "1.0.0"), ("wren", "libz", "1.0.0-rc.1"), ("heron", "libz", "2.0"),
           ("crane", "libq", "1:0.9~rc1-1")]
    for e, p, v in rel:
        ok(feed.post("/releases", {"ecosystem": e, "package": p, "version": v, "day": 0}), 201)
    advs = [("A-plain", "plain", "libp", 95), ("A-wren", "wren", "libz", 50),
            ("A-heron", "heron", "libz", 75), ("A-crane", "crane", "libq", 20)]
    for aid, e, p, sev in advs:
        ok(feed.post("/advisories", {"advisory_id": aid, "ecosystem": e, "package": p,
                                     "ranges": [{"introduced": None, "fixed": None}],
                                     "severity": sev, "likelihood": 1, "day": 0}), 201)
    for i, d in enumerate(deps):
        rows = [rel[i % 4], rel[(i + 1) % 4]]
        ok(scanner.post(f"/deployments/{d['deployment_id']}/scans", {"day": 0, "packages": [
            {"ecosystem": e, "package": p, "version": v} for e, p, v in rows]}))
    ok(feed.post("/advisories/A-wren/exploited", {"day": 3}))
    ok(feed.post("/releases", {"package": "other", "version": "1.0.0", "day": 8}), 201)
    return ops


def open_dashboard(page, token):
    page.goto("/dashboard")
    page.fill(tid("dashboard-token"), token)
    page.click(tid("dashboard-open"))
    page.locator(f"{tid('summary-day')}:visible, {tid('dashboard-error')}:visible").first.wait_for()


def rows_shown(page):
    container = page.locator(tid("exposures"))
    return container.locator(":scope > *").evaluate_all(
        "els => els.map(e => e.getAttribute('data-testid'))")


def expected_state(e):
    return "exploited" if e["exploited"] else "overdue" if e["overdue"] else "open"


def test_page_needs_no_token_and_shows_nothing_before_open(page, fleet):
    r = page.goto("/dashboard")
    assert r.status == 200
    for name in ("dashboard-token", "dashboard-open", "dashboard-refresh", "exposures-ecosystem"):
        assert page.locator(tid(name)).count() == 1, name
    for name in ("summary-day", "summary-open-exposures", "summary-overdue",
                 "summary-exploited-open", "summary-risk"):
        assert not page.locator(tid(name)).is_visible(), name
    assert page.locator("[data-testid^='exposure-']:visible").count() == 0
    assert not page.locator(f"{tid('dashboard-error')}:visible").count()
    assert page.foreign == []


@pytest.mark.parametrize("token", ["wrong", FEED, "tt1", ""])
def test_wrong_token_shows_error_and_no_fleet(page, fleet, token):
    page.goto("/dashboard")
    page.fill(tid("dashboard-token"), token)
    page.click(tid("dashboard-open"))
    err_el = page.locator(f"{tid('dashboard-error')}:visible")
    err_el.first.wait_for()
    assert err_el.first.inner_text().strip(), "error must carry a message"
    for name in ("summary-day", "summary-risk"):
        assert not page.locator(tid(name)).is_visible()
    assert page.locator("[data-testid^='exposure-']:visible").count() == 0


def test_summary_and_first_50_rows(page, fleet):
    open_dashboard(page, OPS)
    summary = ok(fleet.get("/summary"))
    for name in ("day", "open_exposures", "overdue", "exploited_open", "risk"):
        shown = page.locator(tid(f"summary-{name.replace('_', '-')}")).inner_text().strip()
        assert shown == str(summary[name]), name
    assert not page.locator(f"{tid('dashboard-error')}:visible").count()
    want = ok(fleet.get("/exposures", params={"limit": 50}))["exposures"]
    assert len(want) == 50
    assert rows_shown(page) == [f"exposure-{e['deployment_id']}/{e['advisory_id']}" for e in want]
    for e in want:
        row = f"exposure-{e['deployment_id']}/{e['advisory_id']}"
        assert page.locator(tid(f"{row}-package")).inner_text().strip() == f"{e['ecosystem']} {e['package']}"
        assert page.locator(tid(f"{row}-version")).inner_text().strip() == e["version"]
        assert page.locator(tid(f"{row}-due")).inner_text().strip() == str(e["fix_by"])
        assert page.locator(tid(f"{row}-state")).inner_text().strip() == expected_state(e)
    states = {expected_state(e) for e in want}
    assert states == {"open", "overdue", "exploited"}, "fixture must exercise every state"
    assert page.foreign == []


def test_ecosystem_filter_and_refresh(page, fleet):
    open_dashboard(page, OPS)
    values = page.locator(f"{tid('exposures-ecosystem')} option").evaluate_all(
        "os => os.map(o => o.value)")
    assert sorted(values) == sorted(["", "plain", "wren", "heron", "crane"])
    for eco in ("heron", "crane", "plain", "wren", ""):
        page.select_option(tid("exposures-ecosystem"), eco)
        params = {"limit": 50, **({"ecosystem": eco} if eco else {})}
        want = [f"exposure-{e['deployment_id']}/{e['advisory_id']}"
                for e in ok(fleet.get("/exposures", params=params))["exposures"]]
        page.wait_for_function(
            "([sel, n, first]) => { const c = document.querySelector(sel); if (!c) return false;"
            " const k = Array.from(c.children); return k.length === n &&"
            " (n === 0 || k[0].getAttribute('data-testid') === first); }",
            arg=[tid("exposures"), len(want), want[0] if want else None])
        assert rows_shown(page) == want, eco
    # refresh keeps token and filter, and shows the fleet as it is now
    page.select_option(tid("exposures-ecosystem"), "crane")
    Caller(fleet.http, FEED).post("/advisories/A-crane/exploited", {"day": 9})
    page.click(tid("dashboard-refresh"))
    summary = ok(fleet.get("/summary"))
    page.wait_for_function(
        "([sel, v]) => { const e = document.querySelector(sel); return e && e.innerText.trim() === v; }",
        arg=[tid("summary-exploited-open"), str(summary["exploited_open"])])
    assert page.locator(tid("summary-day")).inner_text().strip() == str(summary["day"])
    want = ok(fleet.get("/exposures", params={"limit": 50, "ecosystem": "crane"}))["exposures"]
    assert rows_shown(page) == [f"exposure-{e['deployment_id']}/{e['advisory_id']}" for e in want]
    first = f"exposure-{want[0]['deployment_id']}/{want[0]['advisory_id']}"
    assert page.locator(tid(f"{first}-state")).inner_text().strip() == "exploited"
    assert page.locator(tid("exposures-ecosystem")).input_value() == "crane"
    assert page.locator(tid("dashboard-token")).input_value() == OPS
    assert page.foreign == []


def test_old_token_after_rotation_is_refused(page, fleet):
    ok(fleet.post("/tokens", {"role": "feed", "token": "feed-new", "day": 9}))
    open_dashboard(page, "feed-new")
    assert page.locator(f"{tid('dashboard-error')}:visible").count() == 1
    open_dashboard(page, OPS)
    assert page.locator(tid("summary-day")).is_visible()
    assert not page.locator(f"{tid('dashboard-error')}:visible").count()
