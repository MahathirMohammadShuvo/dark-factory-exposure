"use strict";
(function () {
  const PAGE_SIZE = 50;
  const byId = (id) => document.getElementById(id);
  const byTestId = (name) => document.querySelector(`[data-testid="${name}"]`);

  const form = byId("signin"), tokenInput = byId("token"), ecosystem = byId("ecosystem");
  const fleet = byId("fleet"), rows = byId("rows"), intro = byId("intro");
  const loading = byId("loading"), errorBox = byId("error"), problem = byId("problem");
  const empty = byId("empty"), more = byId("more"), columns = byId("columns");

  let token = null;   // the token of the fleet on show, kept in memory only
  let latest = 0;     // only the answer to the latest request is shown

  class NotOps extends Error {}

  function show(element, text) {
    if (text !== undefined) element.textContent = text;
    element.hidden = false;
  }

  function hide(...elements) {
    for (const element of elements) element.hidden = true;
  }

  async function read(path, bearer) {
    // A token a header cannot carry is certainly not the ops token.
    if (!/^[\t\x20-\x7e\x80-\xff]+$/.test(bearer)) throw new NotOps();
    const response = await fetch(path, {
      headers: { Authorization: "Bearer " + bearer }, cache: "no-store",
    });
    if (response.status === 401 || response.status === 403) throw new NotOps();
    if (!response.ok) throw new Error("the service answered " + response.status);
    const text = await response.text();
    // Days are unbounded integers: keep the long ones as text so no digit is lost.
    return JSON.parse(text.replace(/([:[,])(\d{16,})(?=[,}\]])/g, '$1"$2"'));
  }

  function listPath() {
    const chosen = ecosystem.value;
    return "/exposures?limit=" + PAGE_SIZE
      + (chosen ? "&ecosystem=" + encodeURIComponent(chosen) : "");
  }

  function cell(testId, label, text, className) {
    const element = document.createElement("span");
    element.setAttribute("role", "cell");
    element.dataset.label = label;
    if (testId) element.dataset.testid = testId;
    if (className) element.className = className;
    element.textContent = text;
    return element;
  }

  function row(exposure) {
    const name = `exposure-${exposure.deployment_id}/${exposure.advisory_id}`;
    const state = exposure.exploited ? "exploited" : exposure.overdue ? "overdue" : "open";
    const element = document.createElement("div");
    element.className = "row";
    element.setAttribute("role", "row");
    element.dataset.testid = name;
    element.append(
      cell(null, "Deployment", exposure.deployment_id),
      cell(null, "Advisory", exposure.advisory_id),
      cell(name + "-package", "Package", `${exposure.ecosystem} ${exposure.package}`),
      cell(null, "Brought in by", (exposure.via || []).join(", ") || "–"),
      cell(name + "-version", "Version", exposure.version),
      cell(name + "-due", "Fix by day", String(exposure.fix_by)),
      cell(name + "-state", "State", state, "badge " + state));
    return element;
  }

  function showSummary(summary) {
    for (const field of ["day", "open_exposures", "overdue", "exploited_open", "risk"]) {
      byTestId("summary-" + field.replace(/_/g, "-")).textContent = String(summary[field]);
    }
  }

  function showList(list) {
    rows.replaceChildren(...list.exposures.map(row));
    const chosen = ecosystem.value;
    columns.hidden = list.exposures.length === 0;
    hide(empty, more);
    if (list.exposures.length === 0) {
      show(empty, chosen ? `No open exposures in ${chosen}.`
        : "No open exposures. Nothing in the fleet is exposed.");
    } else if (list.has_more) {
      show(more, `Showing the first ${list.exposures.length} open exposures; there are more.`);
    }
  }

  function showFailure(failure) {
    if (failure instanceof NotOps) {
      token = null;
      rows.replaceChildren();
      hide(fleet, intro, problem);
      show(errorBox, "That is not the operations token. Check it and open again.");
    } else {
      show(problem, `Could not read the fleet: ${failure.message}. `
        + (token === null ? "Try opening again." : "What is shown may be out of date."));
    }
  }

  /* Run `work` with a loading notice; whatever a newer request overtakes is dropped. */
  async function load(work) {
    const turn = ++latest;
    show(loading);
    fleet.setAttribute("aria-busy", "true");
    hide(problem, errorBox);
    try {
      const apply = await work();
      if (turn === latest) apply();
    } catch (failure) {
      if (turn === latest) showFailure(failure);
    } finally {
      if (turn === latest) {
        hide(loading);
        fleet.removeAttribute("aria-busy");
      }
    }
  }

  /* Summary first: only the ops token may read it, so no one else sees any of the fleet. */
  function readFleet(bearer) {
    return load(async () => {
      const summary = await read("/summary", bearer);
      const list = await read(listPath(), bearer);
      return () => {
        token = bearer;
        showSummary(summary);
        showList(list);
        hide(intro);
        show(fleet);
      };
    });
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    token = null;
    rows.replaceChildren();
    hide(fleet, intro);
    readFleet(tokenInput.value);
  });

  byId("refresh").addEventListener("click", () => {
    if (token !== null) readFleet(token);
  });

  ecosystem.addEventListener("change", () => {
    if (token === null) return;
    rows.replaceChildren();     // never show another ecosystem's rows under this choice
    hide(empty, more);
    readFleet(token);
  });
}());
