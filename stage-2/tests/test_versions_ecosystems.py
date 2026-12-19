"""The version grammars and orders of stage 2, from the spec's "Versions" section."""
import itertools
import random

import pytest

from exposure.core import ApiError
from exposure.versions import ECOSYSTEMS, first_outside, in_ranges, order

# Each list is oldest first; entries of one inner list are the same version.
CHAINS = {
    "plain": [["0.0.0"], ["0.0.1"], ["0.1.0"], ["1.9.0"], ["1.10.0"], ["999999999.0.0"]],
    # Rule 3: a numeric identifier is newer than an alphanumeric one.
    "wren": [
        ["0.9.9"], ["1.4.0--"], ["1.4.0-1a"], ["1.4.0-RC"], ["1.4.0-alpha"], ["1.4.0-alpha.beta"],
        ["1.4.0-alpha.1"], ["1.4.0-beta"], ["1.4.0-rc"], ["1.4.0-rc.alpha"], ["1.4.0-rc.2"],
        ["1.4.0-rc.2.0"], ["1.4.0-rc.10", "1.4.0-rc.10+exp.7"], ["1.4.0-1"], ["1.4.0-2"],
        ["1.4.0-10"],
        ["1.4.0", "1.4.0+exp.7", "1.4.0+007", "1.4.0+a-b.0"], ["1.4.1-0"], ["1.4.1"], ["1.10.0"],
        ["2.0.0"]],
    "heron": [
        ["1.0.dev0", "1.dev0"], ["1.0.dev1"], ["1.0a0"], ["1.0a2"], ["1.0a10"], ["1.0b1"],
        ["1.0rc1"], ["1", "1.0", "1.0.0", "1.0.0.0.0", "0!1.0"], ["1.0.post0"],
        ["1.0.post3"], ["1.0.0.0.1"], ["1.1.dev0"], ["1.2"], ["1.10"], ["2.0rc1"], ["2.0"],
        ["1!0.3"], ["2!0"]],
    "crane": [
        ["0.9~~"], ["0.9~~a"], ["0.9~"], ["0.9~rc1-1"], ["0.9~rc2"],
        ["0.9", "0.9-0", "0.09", "0:0.9", "0.9-00"], ["0.9-1"], ["0.9-1.1"], ["0.9a"],
        ["0.9a1"], ["0.9b"], ["0.9."], ["0.9+"], ["0.10"], ["1.0~beta"],
        ["1.0", "1.", "001.0"], ["1.2"], ["1.2-3"], ["1.2-10"], ["1.10+dfsg.1"], ["1:0.1"],
        ["2:0.9~rc1-1"]],
}
INVALID = {
    "plain": ["1.2", "1.2.3.4", "01.0.0", "1.0.0-rc.1", "1000000000.0.0", "v1.0.0"],
    "wren": ["1.4", "1.4.0.0", "01.4.0", "1.4.0-", "1.4.0+", "1.4.0-rc..1", "1.4.0-.1",
             "1.4.0-01", "1.4.0-rc.00", "1.4.0-1000000000", "1.4.0-rc_1", "1.4.0+a+b",
             "1.4.0+exp.", "1.4.0 ", "v1.4.0", "1!1.4.0", "1.4.0-rc+", "1.4.0\n"],
    "heron": ["", "1.2.3.4.5.6", "01", "1.02", "1.", ".1", "1!!2", "!1", "1!", "1.0c1",
              "1.0rc", "1.0alpha1", "1.0.rc1", "1.0post1", "1.0.post", "1.0dev1", "1.0-1",
              "1.0a1.post1", "1.0.post1.dev1", "1.0rc01", "1.0+local", "01!1", "v1.0",
              "1.0A1", "1000000000"],
    "crane": ["", "a1", "~1", ".1", "1-", "-1", "1-2-3", "1:2:3", ":1", "1:", "01:1",
              "a:1", "1000000000:1", "1_0", "1 0", "1.0\n", "1234567890", "1.0000000001",
              "1-1234567890", "1:a"],
}


@pytest.mark.parametrize("ecosystem", ECOSYSTEMS)
def test_S2_R10_R11_R12_versions_sort_in_the_ecosystems_order(ecosystem):
    groups = CHAINS[ecosystem]
    keyed = [(order(ecosystem, text), rank) for rank, group in enumerate(groups)
             for text in group]
    for (one, rank), (other, other_rank) in itertools.product(keyed, repeat=2):
        assert (one < other) == (rank < other_rank), (groups[rank], groups[other_rank])
        assert (one == other) == (rank == other_rank), (groups[rank], groups[other_rank])
    shuffled = [text for group in groups for text in group]
    random.Random(1).shuffle(shuffled)
    assert sorted(shuffled, key=lambda t: order(ecosystem, t)) == sorted(
        shuffled, key=lambda t: next(i for i, group in enumerate(groups) if t in group))


@pytest.mark.parametrize("ecosystem", ECOSYSTEMS)
def test_S2_R6_text_outside_the_grammar_is_422(ecosystem):
    for text in INVALID[ecosystem] + [None, 1, 1.0, True, ["1.0.0"], {"v": 1}]:
        for _ in range(2):                      # a cached refusal stays a refusal
            with pytest.raises(ApiError) as refused:
                order(ecosystem, text)
            assert (refused.value.status, refused.value.code) == (422, "validation_failed"), text


def test_S2_R6_a_version_longer_than_64_characters_is_422():
    for ecosystem, text in (("crane", "1" + "." * 63), ("wren", "1.0.0-" + "a" * 58),
                            ("wren", "1.0.0+" + "a" * 58)):
        assert len(text) == 64
        order(ecosystem, text)
        with pytest.raises(ApiError):
            order(ecosystem, text + "a")


def test_S2_R9_numbers_have_at_most_nine_digits():
    order("heron", "999999999!999999999.999999999rc999999999")
    order("wren", "1.0.0-999999999")
    order("crane", "999999999:000000001.999999999-000000000")


def test_S2_R12_crane_runs_are_compared_pair_by_pair():
    older = [("1.0", "1.0.0"), ("1~", "1"), ("1", "1a"), ("1a", "1."), ("1.", "1.1"),
             ("1.a", "1.+"), ("1Z", "1a"), ("a", None), ("1-~", "1"), ("1", "1-1"),
             ("1-1", "1-a"), ("1-a", "1-.")]
    for one, other in older:
        if other is not None:
            assert order("crane", one) < order("crane", other), (one, other)
    assert order("crane", "1.0") == order("crane", "1.") == order("crane", "1.000")
    assert order("crane", "1-0") == order("crane", "1")


def _naive_crane(one: str, other: str) -> int:
    """The spec's rule walked literally, to check the key against."""
    def parts(text):
        epoch, _, rest = text.rpartition(":")
        upstream, _, revision = rest.partition("-")
        return int(epoch or 0), upstream, revision or "0"

    def rank(character):
        return {"~": 0, "": 1, ".": 200, "+": 201}.get(character) \
            if character in ("~", "", ".", "+") else 2 + ord(character)

    def compare(a, b):
        while a or b:
            i = next((n for n, c in enumerate(a) if c.isdigit()), len(a))
            j = next((n for n, c in enumerate(b) if c.isdigit()), len(b))
            x, y, a, b = a[:i], b[:j], a[i:], b[j:]
            for n in range(max(len(x), len(y))):
                left, right = rank(x[n:n + 1]), rank(y[n:n + 1])
                if left != right:
                    return -1 if left < right else 1
            i = next((n for n, c in enumerate(a) if not c.isdigit()), len(a))
            j = next((n for n, c in enumerate(b) if not c.isdigit()), len(b))
            left, right, a, b = int(a[:i] or 0), int(b[:j] or 0), a[i:], b[j:]
            if left != right:
                return -1 if left < right else 1
        return 0

    first, second = parts(one), parts(other)
    if first[0] != second[0]:
        return -1 if first[0] < second[0] else 1
    return compare(first[1], second[1]) or compare(first[2], second[2])


def test_S2_R12_crane_keys_agree_with_the_rule_walked_literally():
    rng = random.Random(7)

    def version():
        part = lambda: "".join(rng.choice("0019aZ.+~") for _ in range(rng.randrange(5)))
        text = rng.choice("012") + part()
        if rng.random() < 0.4:
            text += "-" + (part() or "0")
        return ("1:" if rng.random() < 0.1 else "") + text

    pool = [version() for _ in range(600)]
    for _ in range(40000):
        one, other = rng.choice(pool), rng.choice(pool)
        left, right = order("crane", one), order("crane", other)
        assert (left > right) - (left < right) == _naive_crane(one, other), (one, other)


def test_S2_R7_ranges_and_releases_work_on_keys():
    key = lambda text: order("heron", text)
    ranges = ((key("1.0"), key("2.0")),)
    assert in_ranges(key("1.0.0"), ranges) and in_ranges(key("2.0rc1"), ranges)
    assert not in_ranges(key("2.0.0"), ranges) and not in_ranges(key("1.0rc1"), ranges)
    releases = [key(t) for t in ("1.0", "1.5", "2.0rc1", "2.0", "2.1")]
    assert first_outside(releases, key("1.0.0"), ranges) == key("2.0")
