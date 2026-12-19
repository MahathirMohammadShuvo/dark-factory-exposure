"""Stage 3 "Reading the past" through the routes: the domain tells the history of every change,
so a read with `as_of` shows what a read without it showed at the end of that day."""
import random

import pytest

from test_domain_requires import needs, release, scan
from test_domain_support import FEED, OPS, SCANNER, Service

DEPLOYMENTS = ("d1", "d2", "d3")


def reads(service: Service, query: str = "") -> list:
    """Everything `as_of` can be asked of, with `query` added to each."""
    joiner = "&" if query else ""
    answers = [service.ok(OPS, "GET", f"/exposures?limit=500{joiner}{query}"),
               service.ok(OPS, "GET", f"/summary?{query}"),
               service.ok("token-t1", "GET", f"/exposures?limit=500{joiner}{query}"),
               service.ok(OPS, "GET", f"/exposures?limit=2&after=d1/A1&ecosystem=wren{joiner}{query}")]
    answers += [service.ok(OPS, "GET", f"/deployments/{d}?{query}") for d in DEPLOYMENTS]
    return answers


def busy_day(service: Service, rng: random.Random, day: int, advisories: list) -> None:
    names = ["liba", "libb", "libc", "app"]
    for _ in range(rng.randint(0, 6)):
        action = rng.choice(("scan", "scan", "scan", "advise", "change", "flag", "release"))
        if action == "scan":
            running = rng.sample(names, rng.randint(0, 4))
            scan(service, rng.choice(DEPLOYMENTS), day=day,
                 **{name: rng.choice(("1.0.0", "2.0.0", "2.0.0+b1")) for name in running})
        elif action == "advise":
            advisories.append(f"A{len(advisories)}")
            service.ok(FEED, "POST", "/advisories", {
                "advisory_id": advisories[-1], "ecosystem": "wren",
                "package": rng.choice(names),
                "ranges": [{"introduced": None, "fixed": rng.choice(("2.0.0", None))}],
                "severity": rng.choice((10, 50, 80, 95)), "likelihood": 1, "day": day})
        elif action == "change":
            body = {"day": day, "criticality": rng.randint(1, 5),
                    "windows": rng.sample(range(7), rng.randint(1, 3))}
            service.ok(OPS, "POST", f"/deployments/{rng.choice(DEPLOYMENTS)}/changes", body)
        elif action == "flag" and advisories:
            service.call(FEED, "POST", f"/advisories/{rng.choice(advisories)}/exploited",
                         {"day": day})
        else:
            release(service, f"other{day}-{rng.randrange(10 ** 9)}", "1.0.0", day=day)


@pytest.mark.parametrize("seed", range(5))
def test_S3_R6_a_past_day_reads_as_it_did_at_its_end(seed):
    rng = random.Random(seed)
    service = Service()
    for name in ("liba", "libb", "libc"):
        release(service, name, "1.0.0")
        release(service, name, "2.0.0")
    release(service, "app", "1.0.0", needs("liba"), needs("libb"))
    release(service, "app", "2.0.0", needs("libc"))
    advisories: list = []
    ended: dict[int, list] = {}
    day = 0
    for _ in range(40):
        busy_day(service, rng, day, advisories)
        now = service.fleet.max_day
        ended[now] = reads(service)
        day = now + rng.choice((1, 1, 2, 9, 40))
    ended_days = sorted(ended)
    release(service, "last", "1.0.0", day=day)
    for past in range(day):
        # A day with no requests ends as the last day before it did, but for what the day
        # itself changes: the summary's day and what has become overdue by it.
        if past in ended:
            assert reads(service, f"as_of={past}") == ended[past], (seed, past)
    assert len(ended_days) > 5


def test_S3_R6_a_day_without_requests_shows_that_day():
    service = Service()
    release(service, "liba", "1.0.0")
    service.ok(FEED, "POST", "/advisories", {
        "advisory_id": "A1", "ecosystem": "wren", "package": "liba",
        "ranges": [{"introduced": None, "fixed": None}], "severity": 95, "likelihood": 1,
        "day": 1})
    scan(service, "d1", day=2, liba="1.0.0")
    release(service, "libz", "1.0.0", day=30)
    [row] = service.exposures("?as_of=9")
    assert (row["fix_by"], row["overdue"]) == (9, False)
    assert service.exposures("?as_of=10")[0]["overdue"] is True
    assert service.exposures("?as_of=1") == []
    assert service.ok(OPS, "GET", "/summary?as_of=10") == {
        "day": 10, "open_exposures": 1, "overdue": 1, "exploited_open": 0, "risk": 3 * 95 * 5}


@pytest.mark.parametrize("url", ["/summary", "/exposures", "/deployments/d1"])
@pytest.mark.parametrize("query", ["as_of=8", "as_of=-1", "as_of=x", "as_of=", "as_of=1.0",
                                   "as_of=+1", "as_of=%D9%A1", "as_of=1&as_of=1",
                                   "as_of=" + "9" * 5000])
def test_S3_R7_as_of_is_a_day_up_to_the_highest_accepted(url, query):
    service = Service()
    release(service, "liba", "1.0.0", day=7)
    assert service.refused(OPS, "GET", f"{url}?{query}") == (422, "validation_failed")


def test_S3_R7_the_first_and_the_highest_day_are_readable():
    service = Service()
    release(service, "liba", "1.0.0", day=7)
    for url in ("/summary", "/exposures", "/deployments/d1"):
        for day in ("0", "7", "007"):
            assert service.call(OPS, "GET", f"{url}?as_of={day}")[0] == 200


def test_S3_R7_as_of_below_the_floor_is_refused():
    """D29: an import of an older stage raises the floor."""
    service = Service()
    release(service, "liba", "1.0.0", day=7)
    service.fleet.history.floor = 5
    assert service.refused(OPS, "GET", "/summary?as_of=4") == (422, "validation_failed")
    assert service.call(OPS, "GET", "/summary?as_of=5")[0] == 200


def test_S3_R8_who_may_read_the_past_is_who_may_read_the_present():
    service = Service()
    assert service.refused("token-t2", "GET", "/deployments/d1?as_of=0") == (404, "not_found")
    assert service.refused("token-t2", "GET",
                           "/exposures?as_of=0&deployment_id=d1") == (404, "not_found")
    assert service.refused(SCANNER, "GET", "/summary?as_of=0") == (403, "forbidden")
    assert service.refused("token-t1", "GET", "/summary?as_of=0") == (403, "forbidden")
    # The query is checked before what it names is looked for.
    assert service.refused(OPS, "GET",
                           "/exposures?as_of=9&deployment_id=d9") == (422, "validation_failed")
    assert service.refused(OPS, "GET", "/summary?as_of=0&limit=1") == (422, "validation_failed")
