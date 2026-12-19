"""The dashboard in a real browser, over the real HTTP shell and a small stand-in fleet.

Needs Playwright with Chromium; skips without it. `DASHBOARD_SHOTS=<folder>` keeps
screenshots of the states.
"""
import http.client
import os
import threading
from urllib.parse import urlsplit

import pytest

from exposure.core import ApiError, Caller
from exposure.journal import Journal
from exposure.server import App, Server

LONG_DAY = 123456789012345678901      # days are unbounded: every digit must be shown


class Fleet:
    """Sixty exposures in two ecosystems, and whatever a test changes."""

    def __init__(self):
        self.max_day = 0
        self.tokens = {"ops": Caller("ops"), "team": Caller("team", "t1")}
        self.summary = {"day": 41, "open_exposures": 60, "overdue": 9, "exploited_open": 14,
                        "risk": 187400}
        self.rows = [{
            "deployment_id": f"d{n:03}", "advisory_id": "A1",
            "ecosystem": "heron" if n % 3 == 0 else "wren", "package": "libz",
            "version": f"1.{n}", "opened_day": 1, "fix_by": 30 + n,
            "exploited": n in (1, 2), "overdue": n in (2, 3),
            "via": ["api", "worker"] if n == 1 else []} for n in range(1, 61)]

    @classmethod
    def from_reset(cls, body):
        return cls()

    def caller_for_token(self, token):
        return self.tokens.get(token)


class Route:
    idempotent = False

    def __init__(self, pattern, roles, handle):
        self.method, self.pattern, self.roles, self.handle = "GET", pattern, roles, handle

    def check_path(self, fleet, caller, params):
        pass

    def parse(self, body, query):
        if set(query) - {"limit", "ecosystem"}:
            raise ApiError(422, "validation_failed", "unknown parameter")
        return {name: values[0] for name, values in query.items()}


def summary(fleet, caller, params, args):
    return 200, fleet.summary


def exposures(fleet, caller, params, args):
    rows = [r for r in fleet.rows
            if args.get("ecosystem") in (None, r["ecosystem"])]
    limit = int(args["limit"])
    return 200, {"exposures": rows[:limit], "has_more": len(rows) > limit}


ROUTES = [Route("/summary", {"ops"}, summary),
          Route("/exposures", {"ops", "team"}, exposures)]


@pytest.fixture
def service(tmp_path):
    app = App(ROUTES, Fleet.from_reset, Journal(str(tmp_path / "journal")))
    server = Server(("127.0.0.1", 0), app)
    thread = threading.Thread(target=server.serve_forever, args=(0.05,))
    thread.start()
    connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
    connection.request("POST", "/_test/reset", body=b"{}")
    assert connection.getresponse().status == 204
    connection.close()
    yield app, f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()
    thread.join()
    app.journal.close()


def test_S2_R19_the_page_needs_no_token_and_is_one_document(service):
    _, url = service
    parts = urlsplit(url)
    connection = http.client.HTTPConnection(parts.hostname, parts.port, timeout=10)
    connection.request("GET", "/dashboard")
    response = connection.getresponse()
    page = response.read().decode("utf-8")
    assert response.status == 200
    assert response.getheader("Content-Type") == "text/html; charset=utf-8"
    assert "default-src 'none'" in response.getheader("Content-Security-Policy")
    for elsewhere in ("http://", "https://", "src=\"//", "url(", "@import"):
        assert elsewhere not in page
    connection.close()


@pytest.fixture(scope="module")
def browser():
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as driver:
        try:
            instance = driver.chromium.launch(channel="chromium")
        except sync_api.Error as error:
            pytest.skip(f"no browser: {error}")
        yield instance
        instance.close()


@pytest.fixture
def page(browser, service):
    context = browser.new_context(viewport={"width": 1200, "height": 900})
    tab = context.new_page()
    tab.set_default_timeout(5000)
    tab.faults, tab.asked = [], []
    tab.on("pageerror", lambda error: tab.faults.append(str(error)))
    tab.on("request", lambda request: tab.asked.append(request.url))
    tab.goto(service[1] + "/dashboard")
    yield tab
    assert tab.faults == []
    assert all(u.startswith((service[1], "data:")) for u in tab.asked), tab.asked
    context.close()


def tid(name):
    return f"[data-testid='{name}']"


def shown(page, name):
    return page.locator(tid(name)).inner_text()


def fleet_elements(page):
    """How many `summary-*` and `exposure-*` elements are visible."""
    return page.locator("[data-testid^='summary-']:visible, "
                        "[data-testid^='exposure-']:visible").count()


def open_with(page, token):
    page.fill(tid("dashboard-token"), token)
    page.click(tid("dashboard-open"))
    page.locator(f"{tid('summary-day')}:visible, {tid('dashboard-error')}:visible").wait_for()


def rows(page):
    return page.eval_on_selector(tid("exposures"),
                                 "e => [...e.children].map(c => c.dataset.testid)")


def picture(page, name):
    folder = os.environ.get("DASHBOARD_SHOTS")
    if folder:
        page.screenshot(path=os.path.join(folder, name + ".png"), full_page=True)


def test_S2_R21_nothing_of_the_fleet_shows_before_opening(page):
    assert fleet_elements(page) == 0
    assert not page.locator(tid("dashboard-error")).is_visible()
    assert page.locator(tid("dashboard-token")).is_visible()
    picture(page, "1-before")


def test_S2_R20_opening_shows_the_summary_and_the_first_fifty(page):
    open_with(page, "ops")
    assert [shown(page, f"summary-{f}") for f in
            ("day", "open-exposures", "overdue", "exploited-open", "risk")] \
        == ["41", "60", "9", "14", "187400"]
    assert rows(page) == [f"exposure-d{n:03}/A1" for n in range(1, 51)]
    assert shown(page, "exposure-d001/A1-package") == "wren libz"
    assert "api, worker" in shown(page, "exposure-d001/A1")      # what brings it in (stage 3)
    assert shown(page, "exposure-d003/A1-package") == "heron libz"
    assert shown(page, "exposure-d001/A1-version") == "1.1"
    assert shown(page, "exposure-d001/A1-due") == "31"
    assert [shown(page, f"exposure-d{n:03}/A1-state") for n in (1, 2, 3, 4)] \
        == ["exploited", "exploited", "overdue", "open"]
    assert not page.locator(tid("dashboard-error")).is_visible()
    options = page.eval_on_selector(tid("exposures-ecosystem"),
                                    "s => [...s.options].map(o => o.value)")
    assert options == ["", "plain", "wren", "heron", "crane"]
    picture(page, "2-data")


@pytest.mark.parametrize("token", ["team", "nobody", "", "töken✓"])
def test_S2_R20_any_other_token_shows_only_the_error(page, token):
    open_with(page, "ops")
    open_with(page, token)
    assert shown(page, "dashboard-error").strip()
    assert fleet_elements(page) == 0 and not page.locator(tid("exposures")).is_visible()
    picture(page, "3-error")
    open_with(page, "ops")
    assert fleet_elements(page) > 0
    assert not page.locator(tid("dashboard-error")).is_visible()


def test_S2_R20_the_token_is_sent_as_typed(page, service):
    service[0]._state.fleet.tokens[" spaced  ops"] = Caller("ops")
    open_with(page, " spaced  ops")
    assert shown(page, "summary-day") == "41"
    asked = len(page.asked)
    open_with(page, "")                      # nothing to send: said without a request
    assert page.locator(tid("dashboard-error")).is_visible() and len(page.asked) == asked


def test_S2_R20_the_filter_and_refresh_keep_token_and_ecosystem(page, service):
    fleet = service[0]._state.fleet
    open_with(page, "ops")
    page.select_option(tid("exposures-ecosystem"), "heron")
    page.locator(tid("exposure-d060/A1")).wait_for()
    assert rows(page) == [f"exposure-d{n:03}/A1" for n in range(3, 61, 3)]
    fleet.summary = {**fleet.summary, "day": LONG_DAY, "risk": 5}
    fleet.rows = [r for r in fleet.rows if r["deployment_id"] != "d003"]
    page.fill(tid("dashboard-token"), "typed but not opened")
    page.click(tid("dashboard-refresh"))
    page.locator(tid("exposure-d003/A1")).wait_for(state="detached")
    assert shown(page, "summary-day") == str(LONG_DAY) and shown(page, "summary-risk") == "5"
    assert page.input_value(tid("exposures-ecosystem")) == "heron"
    assert len(rows(page)) == 19
    page.select_option(tid("exposures-ecosystem"), "crane")
    page.get_by_text("No open exposures in crane.").wait_for()
    assert rows(page) == []
    picture(page, "4-empty")
    page.select_option(tid("exposures-ecosystem"), "")
    page.locator(tid("exposure-d001/A1")).wait_for()
    assert len(rows(page)) == 50


def test_S2_R22_a_failing_service_is_said_and_not_taken_for_a_wrong_token(page):
    open_with(page, "ops")
    page.route("**/summary", lambda route: route.fulfill(status=500, body="{}"))
    page.click(tid("dashboard-refresh"))
    page.get_by_text("Could not read the fleet").wait_for()
    assert not page.locator(tid("dashboard-error")).is_visible()
    assert shown(page, "summary-day") == "41"


@pytest.mark.parametrize("width", [320, 390])
def test_S2_R22_a_narrow_screen_does_not_scroll_sideways(page, service, width):
    fleet = service[0]._state.fleet
    fleet.rows[0] = {**fleet.rows[0], "package": "a" * 64, "version": "1.0.0+" + "b" * 58}
    page.set_viewport_size({"width": width, "height": 700})
    open_with(page, "ops")
    assert page.evaluate("document.documentElement.scrollWidth") <= width
    assert page.locator(tid("exposure-d001/A1-state")).is_visible()
    picture(page, f"5-narrow-{width}")
