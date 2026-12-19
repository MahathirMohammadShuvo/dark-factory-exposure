"""The risks teams have accepted (stage 4, "Accepted risk"; D40, D41).

An acceptance belongs to the pair of a deployment and an advisory, not to one exposure: it
also covers a later exposure of the same pair on a day inside it. It starts on the day it was
made and is never made for the past, so what was known at the end of day k about an earlier
day d is simply what covers d.
"""
from __future__ import annotations


class Acceptances:
    """Every acceptance of one fleet."""

    def __init__(self):
        # (deployment_id, advisory_id) -> [(from, until)], both days included
        self._spans: dict[tuple[str, str], list[tuple[int, int]]] = {}

    def add(self, deployment_id: str, advisory_id: str, from_day: int, until: int) -> None:
        self._spans.setdefault((deployment_id, advisory_id), []).append((from_day, until))

    def accepted_until(self, deployment_id: str, advisory_id: str, day: int) -> int | None:
        """The highest `until` among the pair's acceptances that cover `day`, or None when
        it is not accepted on that day."""
        spans = self._spans.get((deployment_id, advisory_id))
        if spans is None:
            return None
        return max((until for start, until in spans if start <= day <= until), default=None)

    def accepted_on(self, day: int) -> list[tuple[str, str, int]]:
        """(deployment_id, advisory_id, accepted until) of every pair accepted on `day`, so
        that totals can take those out without asking about every exposure."""
        found = []
        for (deployment_id, advisory_id), spans in self._spans.items():
            until = max((u for start, u in spans if start <= day <= u), default=None)
            if until is not None:
                found.append((deployment_id, advisory_id, until))
        return found
