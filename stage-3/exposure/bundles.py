"""Which sets of upgrades rule 3 allows (spec stage 3), for the planner.

A release may require versions of other packages, so moving one package of a deployment can
mean moving others with it. Everything here works on release **indexes**: a package's releases
sorted oldest first, a requirement's range as the half-open interval of indexes inside it, so
that checking whether a requirement holds is two comparisons.

`Site` is one deployment on the day of the plan. `Site.solve` searches for the cheapest set of
upgrades that includes the ones asked for and leaves every requirement of, and on, an upgraded
package holding. The search is complete: a requirement left broken can only be mended by moving
the required package into its range or by moving the requiring one, and it tries both.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from itertools import accumulate
from operator import xor

MOST_STEPS = 4000       # sets looked at in one search before it settles for the best found


class Package:
    """A package's releases, oldest first: which advisories cover each (advisory `i` of the
    package is bit `i` of a mask), which may be targets, and what each requires."""

    def __init__(self, name, releases, advisories, yanked: set[int], requirements):
        self.name = name
        self.releases = releases
        self.keys = [release.key for release in releases]
        self.advisories = advisories
        self.bit = {a.advisory_id: 1 << i for i, a in enumerate(advisories)}
        count = len(releases)
        toggles = [0] * (count + 1)
        for i, advisory in enumerate(advisories):
            for start, end in _covered(self.keys, advisory.ranges):
                toggles[start] ^= 1 << i
                toggles[end] ^= 1 << i
        self.masks = list(accumulate(toggles[:count], xor))
        self.usable = [i for i in range(count) if i not in yanked]
        self.clean = next((i for i in reversed(self.usable) if not self.masks[i]), -1)
        self._requirements = requirements
        self._needs: dict[int, tuple] = {}
        self._bounds = None

    def index(self, key) -> int:
        return bisect_left(self.keys, key)

    def needs(self, index: int, catalog) -> tuple:
        """((required package, first index in range, first index past it), ...) of a release."""
        found = self._needs.get(index)
        if found is None:
            wanted = []
            for name, low, high in self._requirements(self.releases[index]):
                other = catalog.get(name)
                keys = other.keys if other else []
                wanted.append((name, 0 if low is None else bisect_left(keys, low),
                               len(keys) if high is None else bisect_left(keys, high)))
            found = self._needs[index] = tuple(wanted)
        return found

    def bounds(self, catalog) -> dict:
        """required package -> the interval ends any release of this package names for it."""
        if self._bounds is None:
            self._bounds = {}
            for index in range(len(self.releases)):
                for name, low, high in self.needs(index, catalog):
                    self._bounds.setdefault(name, set()).update((low, high))
        return self._bounds


def _covered(keys: list, ranges) -> list[list[int]]:
    """The index intervals [start, end) of `keys` inside any range, overlaps joined."""
    spans = sorted(
        (0 if low is None else bisect_left(keys, low.key),
         len(keys) if high is None else bisect_left(keys, high.key))
        for low, high in ranges)
    joined: list[list[int]] = []
    for start, end in spans:
        if joined and start <= joined[-1][1]:
            joined[-1][1] = max(joined[-1][1], end)
        else:
            joined.append([start, end])
    return joined


class Site:
    """One deployment's packages, at the release each runs."""

    def __init__(self, running: dict, catalog):
        self.catalog = catalog
        self.running = running      # package -> index of the running release
        self.dependents: dict = {}  # required package -> [the running packages requiring it]
        for name, index in running.items():
            for required, _, _ in catalog[name].needs(index, catalog):
                self.dependents.setdefault(required, []).append(name)
        self._options: dict = {}
        self._bounds = None

    def bounds(self, name) -> list[int]:
        """Where requirements on `name`, from anything here now or later, start and stop."""
        if self._bounds is None:
            self._bounds = {}
            for other in self.running:
                for required, ends in self.catalog[other].bounds(self.catalog).items():
                    self._bounds.setdefault(required, set()).update(ends)
            self._bounds = {k: sorted(v) for k, v in self._bounds.items()}
        return self._bounds.get(name, [])

    def free(self, name, index: int) -> bool:
        """Whether no requirement can be in the way of moving `name` alone to that release."""
        return name not in self.dependents and not self.catalog[name].needs(index, self.catalog)

    def options(self, name) -> list[int]:
        """The releases newer than the running one that are worth telling apart, newest first:
        of those with the same advisories, the same requirements and the same requirements met,
        only the newest."""
        found = self._options.get(name)
        if found is None:
            package, ends = self.catalog[name], self.bounds(name)
            usable, seen, found = package.usable, set(), []
            # deployments that run the same release under the same bounds share the answer
            alike_sites = (name, self.running[name], tuple(ends))
            shared = self.catalog.options.get(alike_sites)
            if shared is not None:
                self._options[name] = shared
                return shared
            self.catalog.options[alike_sites] = found
            for at in range(len(usable) - 1, bisect_right(usable, self.running[name]) - 1, -1):
                index = usable[at]
                alike = (package.masks[index], package.needs(index, self.catalog),
                         bisect_right(ends, index))
                if alike not in seen:
                    seen.add(alike)
                    found.append(index)
            self._options[name] = found
        return found

    def violation(self, moved: dict):
        """A requirement of or on a moved package that does not hold, as (requiring package,
        required package, start, end), or None."""
        catalog, running = self.catalog, self.running
        for name, index in moved.items():
            for required, start, end in catalog[name].needs(index, catalog):
                there = moved.get(required)
                if there is None:
                    there = running.get(required)
                if there is None or not start <= there < end:
                    return name, required, start, end
        for name, index in moved.items():
            for holder in self.dependents.get(name, ()):
                if holder in moved:
                    continue
                for required, start, end in catalog[holder].needs(running[holder], catalog):
                    if required == name and not start <= index < end:
                        return holder, name, start, end
        return None

    def solve(self, asked: dict, fixed: dict, budget: int, price) -> dict | None:
        """The cheapest set of further upgrades, holding `asked`, that rule 3 lets join the
        `fixed` ones, at a `price` of at most `budget`; None when there is none."""
        if any(name in fixed for name in asked):
            return None
        best, limit, steps, seen = None, budget + 1, 0, set()
        stack = [(dict(asked), sum(price(n, i) for n, i in asked.items()))]
        while stack and steps < MOST_STEPS:
            moved, cost = stack.pop()
            if cost >= limit:
                continue
            state = frozenset(moved.items())
            if state in seen:
                continue
            seen.add(state)
            steps += 1
            broken = self.violation({**fixed, **moved} if fixed else moved)
            if broken is None:
                best, limit = moved, cost
                continue
            holder, required, start, end = broken
            further = []
            if required in self.running and required not in moved and required not in fixed:
                further += [(required, i) for i in self.options(required) if start <= i < end]
            if holder not in moved and holder not in fixed:
                further += [(holder, i) for i in self.options(holder)]
            # pushed in reverse, so that the newest is tried first
            for name, index in reversed(further):
                stack.append(({**moved, name: index}, cost + price(name, index)))
        return best
