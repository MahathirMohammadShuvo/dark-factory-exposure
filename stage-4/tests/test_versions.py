"""Versions, ranges and names (spec §3)."""
import pytest

from exposure.versions import (first_outside, format_version, in_ranges, is_id,
                               is_package_name, parse_version)


@pytest.mark.parametrize("text", ["0.0.0", "1.2.3", "10.0.1", "999999999.999999999.999999999"])
def test_S1_R11_versions_are_read_and_spelled_back(text):
    assert format_version(parse_version(text)) == text


@pytest.mark.parametrize("text", [
    "1.2", "1.2.3.4", "01.2.3", "1.02.3", "1.2.03", "1.2.x", "v1.2.3", "1.2.3-rc1", " 1.2.3",
    "1.2.3\n", "", "-1.0.0", "+1.0.0", "1000000000.0.0", "1..3", "١.0.0", None, 123, ["1.0.0"]])
def test_S1_R11_other_text_is_not_a_version(text):
    assert parse_version(text) is None


def test_S1_R11_versions_compare_as_numbers():
    assert parse_version("1.10.0") > parse_version("1.9.0")
    assert parse_version("2.0.0") > parse_version("1.999.999")


def test_S1_R12_a_range_includes_introduced_and_excludes_fixed():
    ranges = (((1, 0, 0), (1, 2, 0)),)
    assert in_ranges((1, 0, 0), ranges)
    assert in_ranges((1, 1, 9), ranges)
    assert not in_ranges((1, 2, 0), ranges)
    assert not in_ranges((0, 9, 9), ranges)


def test_S1_R12_open_ended_ranges():
    assert in_ranges((0, 0, 0), ((None, (1, 0, 0)),))
    assert in_ranges((9, 0, 0), (((1, 0, 0), None),))
    assert in_ranges((5, 5, 5), ((None, None),))


def test_S1_R13_package_names_and_ids():
    assert is_package_name("lib-z0") and is_package_name("a" * 64)
    for bad in ("", "-a", "A", "a_b", "a" * 65, "a\n", None):
        assert not is_package_name(bad)
    assert is_id("A_b.c:d-1") and is_id("x" * 64)
    for bad in ("", "a/b", "a b", "x" * 65, "a\n", 1, None):
        assert not is_id(bad)


def test_S1_R37_first_outside_is_the_oldest_newer_release_outside_every_range():
    releases = [(1, 0, patch) for patch in range(10)]
    ranges = (((1, 0, 0), (1, 0, 3)), ((1, 0, 4), (1, 0, 7)))
    assert first_outside(releases, (1, 0, 0), ranges) == (1, 0, 3)
    assert first_outside(releases, (1, 0, 3), ranges) == (1, 0, 7)
    assert first_outside(releases, (1, 0, 9), ranges) is None
    assert first_outside(releases, (1, 0, 0), (((1, 0, 0), None),)) is None
    assert first_outside(releases, (1, 0, 0), ((None, (2, 0, 0)),)) is None
    assert first_outside(releases, (1, 0, 0), (((1, 0, 5), None),)) == (1, 0, 1)


def test_S1_R11_refused_values_are_the_same_on_a_second_reading():
    for value in ({"major": 1}, ["1.0.0"], "1.0.0" * 1000, "01.0.0"):
        assert parse_version(value) is None
        assert parse_version(value) is None
    for value in (["libz"], "a" * 5000, "-a"):
        assert not is_package_name(value)
        assert not is_package_name(value)
