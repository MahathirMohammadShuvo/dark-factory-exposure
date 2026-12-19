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
from time import perf_counter

MOST_STEPS = 200        # sets looked at in one search before it settles for the best found
# D32: a deployment on which at most this many packages are tied to one another by
# requirements is searched to the end, however long it takes. Only the search of a larger
# tangle stops when the plan's time for rule 4 is up (see `planner.py`).
SEARCHED_IN_FULL = 8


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
        self._ties = None

    def bounds(self, name) -> list[int]:
        """Where requirements on `name`, from anything here now or later, start and stop."""
        if self._bounds is None:
            self._bounds = {}
            for other in self.running:
                for required, ends in self.catalog[other].bounds(self.catalog).items():
                    self._bounds.setdefault(required, set()).update(ends)
            self._bounds = {k: sorted(v) for k, v in self._bounds.items()}
        return self._bounds.get(name, [])

    def around(self, name) -> tuple:
        """What a search for upgrades from `name` can depend on: the releases run by every
        package that requirements, of any release here now or later, tie to it."""
        if self._ties is None:
            ties: dict = {}
            for holder in self.running:
                for required in self.catalog[holder].bounds(self.catalog):
                    if required in self.running:
                        ties.setdefault(holder, set()).add(required)
                        ties.setdefault(required, set()).add(holder)
            self._ties, self._around = ties, {}
        found = self._around.get(name)
        if found is None:
            seen, stack = {name}, [name]
            while stack:
                for other in self._ties.get(stack.pop(), ()):
                    if other not in seen:
                        seen.add(other)
                        stack.append(other)
            found = tuple(sorted((other, self.running[other]) for other in seen))
            for other in seen:
                self._around[other] = found
        return found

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

    def violations(self, moved: dict):
        """Every requirement of or on a moved package that does not hold, as (requiring
        package, required package, start, end)."""
        catalog, running = self.catalog, self.running
        for name, index in moved.items():
            for required, start, end in catalog[name].needs(index, catalog):
                there = moved.get(required)
                if there is None:
                    there = running.get(required)
                if there is None or not start <= there < end:
                    yield name, required, start, end
        for name, index in moved.items():
            for holder in self.dependents.get(name, ()):
                if holder in moved:
                    continue
                for required, start, end in catalog[holder].needs(running[holder], catalog):
                    if required == name and not start <= index < end:
                        yield holder, name, start, end

    def violation(self, moved: dict):
        return next(self.violations(moved), None)

    def agrees(self, name, index: int, moved: dict, demands: dict) -> bool:
        """Whether moving `name` to `index` can stand beside the upgrades in `moved`, whose
        releases ask `demands`: what is wrong between two moved packages stays wrong."""
        for start, end in demands.get(name, ()):
            if not start <= index < end:
                return False
        for required, start, end in self.catalog[name].needs(index, self.catalog):
            if required not in self.running:
                return False
            there = moved.get(required)
            if there is not None and not start <= there < end:
                return False
        return True

    def candidates(self, name, paid: dict) -> list[int]:
        """`options`, and the releases of `name` already on the plan: one of those costs no
        slot, so it is not the same as a newer release that otherwise does what it does."""
        found = self.options(name)
        extra = [i for i in paid.get(name, ())
                 if i > self.running[name] and i not in found]
        return extra + found if extra else found

    def mend(self, asked: dict, fixed: dict, budget: int, price, paid: dict) -> dict | None:
        """The quick answer most searches have: mend each broken requirement with the newest
        release that agrees with what is moving, without looking back. Only what a new move
        touches is looked at, `fixed` holding together already. None proves nothing."""
        catalog, running = self.catalog, self.running
        moved = dict(asked)
        together = {**fixed, **moved}
        demands: dict = {}
        for name, index in together.items():
            for required, start, end in catalog[name].needs(index, catalog):
                demands.setdefault(required, []).append((start, end))
        pending = list(asked)

        def move(name) -> bool:
            for index in self.candidates(name, paid):
                if self.agrees(name, index, together, demands):
                    moved[name] = together[name] = index
                    for required, start, end in catalog[name].needs(index, catalog):
                        demands.setdefault(required, []).append((start, end))
                    pending.append(name)
                    return True
            return False

        while pending:
            name = pending.pop()
            index = together[name]
            for start, end in demands.get(name, ()):
                if not start <= index < end:
                    return None
            for required, start, end in catalog[name].needs(index, catalog):
                there = together.get(required, running.get(required))
                if there is None:
                    return None
                # `move` only takes a release that meets what is asked of it
                if not start <= there < end and (required in together or not move(required)):
                    return None
            for holder in self.dependents.get(name, ()):
                if holder in together:
                    continue
                for required, start, end in catalog[holder].needs(running[holder], catalog):
                    if required == name and not start <= index < end and not move(holder):
                        return None
        cost = sum(price(n, i) for n, i in moved.items())
        return moved if cost <= budget else None

    def solve(self, asked: dict, fixed: dict, budget: int, price,
              allowance: list | None = None, paid: dict | None = None,
              exact: bool = False, deadline: float | None = None) -> dict | None:
        """A set of further upgrades, holding `asked`, that rule 3 lets join the `fixed` ones,
        at a `price` of at most `budget`; None when there is none.

        With `exact`, the search is exhaustive and answers with the first set it meets: only
        sets that cost more than `budget` are cut, so None means that nothing fits (rule 4).
        The one exception (D32): in a tangle of more than `SEARCHED_IN_FULL` packages it
        stops once `deadline` (a `time.perf_counter` reading) has passed. Otherwise it looks for the cheapest and gives up after a while, `allowance` holding the
        number of sets that such searches may still look at between them."""
        if any(name in fixed for name in asked):
            return None
        catalog, paid = self.catalog, paid or {}
        if not exact and allowance is not None and allowance[0] <= 0:
            return None
        # What an exhaustive search answers stands for every deployment whose packages bound
        # to these run, and already have on the plan, the same releases: a set found is taken
        # again where it fits the budget, and releases that require the same and meet the same
        # requirements are refused alike when no price had a part in the refusal.
        answered = refusal = None
        if exact:
            around = self.around(next(iter(asked)))
            have = tuple((n, fixed[n]) for n, _ in around if n in fixed)
            answered = (tuple(asked.items()), around, have)
            found = catalog.solved.get(answered)
            if found is not None and sum(price(n, i) for n, i in found.items()) <= budget:
                return dict(found)
            refusal = (tuple((n, catalog[n].needs(i, catalog), bisect_right(self.bounds(n), i))
                             for n, i in asked.items()), around, have)
            if refusal in catalog.refused:
                return None
            found = self.mend(asked, fixed, budget, price, paid)
            if found is not None:
                catalog.solved[answered] = found
                return dict(found)
        best, limit, steps, seen, priced_out = None, budget + 1, 0, set(), False
        timed = exact and deadline is not None and len(around) > SEARCHED_IN_FULL
        if timed and perf_counter() > deadline:
            return None
        if exact:
            most = float("inf")
        else:
            most = MOST_STEPS if allowance is None else min(MOST_STEPS, allowance[0])
        stack = [(dict(asked), sum(price(n, i) for n, i in asked.items()))]
        while stack and steps < most:
            moved, cost = stack.pop()
            if cost >= limit:
                priced_out = True
                continue
            state = frozenset(moved.items())
            if state in seen:
                continue
            seen.add(state)
            steps += 1
            if timed and not steps % 32 and perf_counter() > deadline:
                stack.append((moved, cost))     # unfinished: no refusal to remember
                break
            together = {**fixed, **moved} if fixed else moved
            broken = list(self.violations(together))
            if not broken:
                best, limit = moved, cost
                if exact:
                    break
                continue
            demands: dict = {}
            for name, index in together.items():
                for required, start, end in catalog[name].needs(index, catalog):
                    demands.setdefault(required, []).append((start, end))
            # Mend the requirement with the fewest ways to mend it; with none, give up here.
            fewest = None
            for holder, required, start, end in broken:
                further = []
                if required in self.running and required not in together:
                    further += [(required, i) for i in self.candidates(required, paid)
                                if start <= i < end
                                and self.agrees(required, i, together, demands)]
                if holder not in together:
                    further += [(holder, i) for i in self.candidates(holder, paid)
                                if self.agrees(holder, i, together, demands)]
                if fewest is None or len(further) < len(fewest):
                    fewest = further
                    if not further:
                        break
            # pushed in reverse, so that the newest is tried first
            for name, index in reversed(fewest):
                stack.append(({**moved, name: index}, cost + price(name, index)))
        if exact:
            if best is not None:
                catalog.solved[answered] = best
            elif not priced_out and not stack:
                catalog.refused.add(refusal)
        elif allowance is not None:
            allowance[0] -= steps
        return best
