// The form, the runs list, and one run, chosen by the location hash. A run's page is
// updated in place, so open steps keep their scroll position and selection.
const WORDS = {running: "running", proved: "proved in Lean", flagged: "proved in Lean, statement not confirmed", disproved: "disproved in Lean",
  argued: "argument accepted, not proved in Lean", refuted: "refutation accepted, not checked in Lean",
  unproved: "not proved in Lean", open: "no accepted argument", error: "error", interrupted: "interrupted"};
const STATUS_CLASS = {running: "s-running", proved: "s-done", flagged: "s-waiting", disproved: "s-done", argued: "s-waiting",
  refuted: "s-waiting", unproved: "s-idle", open: "s-idle", error: "s-failed", interrupted: "s-idle"};
const STEP_CLASS = {running: "s-running", done: "s-done", failed: "s-failed", interrupted: "s-waiting"};
const PROVIDERS = {claude: "Claude", codex: "Codex", litellm: "Other"};
// Each mode's name, its stages (each with the limit), and the intro of the form.
const MODES = {
  full: {name: "Prove and formalize", stages: 3, title: "Prove a theorem in Lean",
    text: "State a theorem in natural language. The prover argues it, then proves it in Lean."},
  prove: {name: "Prove only", stages: 2, title: "Prove a theorem",
    text: "State a theorem in natural language. The prover argues it and stops once the argument is accepted."},
  formalize: {name: "Formalize only", stages: 1, title: "Formalize a proof",
    text: "State a theorem and its proof in natural language. The prover proves it in Lean from that proof."}};
// A referee's outcome; whether Lean confirms it is the run's status, known once stage 3 ends.
const OUTCOME = {argument: "argument accepted", refuted: "refutation accepted", open: "no accepted argument",
  revise: "judged not faithful", uncertain: "judge uncertain"};
const LIMITS = {spending: "stopped at its spending limit", turns: "stopped at its limit of turns", time: "stopped at its time limit",
  faults: "stopped after repeated unusable replies", context: "stopped since the context of the model was full"};
const SKIPPABLE = ["running", "interrupted", "error", "open", "argued", "refuted"];
const MAX_CONTEXT = 2 * 2 ** 30;  // the default of the server, which may set another
const current = () => location.hash.slice(1);
const fail = error => { $("account-error").textContent = error.message; };
const modeOf = r => MODES[r.mode || "full"];
const mode = () => document.querySelector('input[name="mode"]:checked').value;
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
// A limit below a cent keeps its first digits instead of showing as $0.00.
const usd = value => `$${value > 0 && value < 0.01 ? +value.toPrecision(2) : (value || 0).toFixed(2)}`;
const duration = seconds => seconds < 60 ? `${seconds} s` : `${Math.floor(seconds / 60)} min ${seconds % 60} s`;
const fullTime = seconds => new Date(seconds * 1000).toLocaleString();
let choices = [], files = [], run = null, timer = null, listScroll = 0;

// The text of a report or file; null when it does not exist yet.
async function fetchText(path) {
  const response = await fetch(path);
  return response.ok ? response.text() : null;
}
// A report written by an agent loads nothing from elsewhere, since an image could send its data out. The styles of its
// elements remain, since KaTeX places the parts of a formula by them; the content policy of the page confines them.
const NO_REQUESTS = {FORBID_TAGS: ["img", "image", "picture", "video", "audio", "source", "style"]};
// Shows a report rendered as Markdown with LaTeX, or as plain text when the libraries did not load.
function show(body, source, plain) {
  const html = plain || !window.marked || !window.DOMPurify ? null : DOMPurify.sanitize(marked.parse(source), NO_REQUESTS);
  body.querySelector(".md").classList.toggle("hidden", html === null);
  body.querySelector("pre").classList.toggle("hidden", html !== null);
  if (html === null) body.querySelector("pre").textContent = source;
  else body.querySelector(".md").innerHTML = html;
}
// A time relative to now, and its date past a week.
function ago(seconds) {
  const minutes = Math.max(0, Date.now() / 1000 - seconds) / 60;
  return minutes < 1 ? `${Math.floor(minutes * 60)} s ago` : minutes < 60 ? `${Math.round(minutes)} min ago`
    : minutes < 48 * 60 ? `${Math.round(minutes / 60)} h ago`
    : minutes < 7 * 1440 ? `${Math.round(minutes / 1440)} d ago` : new Date(seconds * 1000).toLocaleDateString();
}
// Polling waits while the page is hidden; the page is read again once it is shown.
function poll(work) { timer = setTimeout(() => { if (!document.hidden) work(); }, 5000); }

// The kept choices of the form are restored while they are still offered.
function pick(select, value) { if ([...select.options].some(option => option.value === value)) select.value = value; }
function remember() {
  const choice = choices[$("model").value] || {};
  localStorage.setItem("aiprover-form", JSON.stringify({provider: choice.provider, model: choice.model,
    effort: $("effort").value, lean: $("lean").value, library: $("library").value, mode: mode(), usd: $("usd").value,
    turns: $("turns").value, minutes: $("minutes").value}));
}
// Forgets the kept choices and selects what a first visit shows; the statement, notes, and files stay.
function resetForm() {
  localStorage.removeItem("aiprover-form");
  document.querySelector('input[name="mode"][value="full"]').checked = true;
  for (const id of ["usd", "turns", "minutes"]) $(id).value = $(id).defaultValue;
  for (const select of [$("model"), $("lean"), $("library")]) select.selectedIndex = 0;
  renderModel();
  renderMode();
}

// Models, accounts, libraries, and the form.
async function loadModels(selected) {
  const catalog = await api("/api/models");
  choices = Object.keys(PROVIDERS).flatMap(provider => catalog[provider].map(m => ({provider, ...m})));
  $("model").replaceChildren(...Object.entries(PROVIDERS).map(([provider, label]) => {
    const group = Object.assign(document.createElement("optgroup"), {label: provider === "litellm" ? "Other models" : label});
    choices.forEach((c, i) => { if (c.provider === provider) group.append(new Option(c.label, i)); });
    return group;
  }).filter(group => group.children.length));
  const {provider, model} = selected ? {provider: "litellm", model: selected} : remembered();
  const index = choices.findIndex(c => c.provider === provider && c.model === model);
  if (index >= 0) $("model").value = index;
  renderModel();
  if (run) renderRun(run);  // whose spending is shown only if its model has a price
}
function renderModel() {
  const {efforts} = choices[$("model").value];
  $("effort").replaceChildren(...efforts.map(effort => new Option(effort, effort)));
  pick($("effort"), "high");
  pick($("effort"), remembered().effort);
  $("effort-field").classList.toggle("hidden", efforts.length === 0);
  renderSpend();
}
// The most a run may spend, and a warning when the model's account is not signed in.
function renderSpend() {
  const {provider, free} = choices[$("model").value] || {};
  $("spend").textContent = free ? "This model has no cost, so the limit does not apply." : `A run of this mode spends at most ${usd(MODES[mode()].stages * Number($("usd").value))}.`;
  $("model-account").textContent = signedIn[provider] === null
    ? `Sign in to ${PROVIDERS[provider]} under Setup to use this model.` : "";
}
// The notes are the proof itself in formalization only, so their label says so.
function renderMode() {
  const formalizeOnly = mode() === "formalize";
  [$("mode-title").textContent, $("mode-text").textContent] = [MODES[mode()].title, MODES[mode()].text];
  $("notes-name").textContent = formalizeOnly ? "Proof" : "Proof or ideas";
  $("notes-hint").textContent = formalizeOnly ? "(recommended)" : "(optional)";
  renderSpend();
}
function renderReleases(names) {
  const selected = $("lean").value || remembered().lean;
  $("lean").replaceChildren(...names.map(name => new Option(name, name)));
  pick($("lean"), selected);
}
// The options are the names, with None first; the selection stays when it is still offered.
const NEW_LIBRARY = "+";  // the entry that opens the form of Setup; a library's name holds no such character
function chooseLibrary() {
  const select = $("library");
  if (select.value !== NEW_LIBRARY) { select.dataset.chosen = select.value; return; }
  select.value = select.dataset.chosen;
  openSetup();
  $("library-add").open = true;
  $("library-name").focus();
}
async function loadLibraries(selected = $("library").value || remembered().library) {
  const names = await api("/api/libraries");
  $("library").replaceChildren(new Option("None", ""), ...names.map(name => new Option(name, name)),
    new Option("New library…", NEW_LIBRARY));
  $("library").value = $("library").dataset.chosen = names.includes(selected) ? selected : "";
}
// The runs, running ones first and then the most recent unless a header sets another order, narrowed by the
// words of the search box.
const isLive = r => r.status === "running" || r.informal === "running";
const SORT_KEYS = {title: r => titleOf(r).toLowerCase(), stage: r => r.stage || 0, status: r => r.status,
  cost: r => r.cost_usd || 0, last: r => r.last || r.created};
const STAGE_WORD = ["Start", "Argue", "Explore", "Formalize"];
// A run's title, or the first words of its statement; a cut ends at a word.
const titleOf = r => r.title || (first => first.length > 70 ? `${first.slice(0, 70).replace(/\s+\S*$/, "")}…` : first)(
  r.statement.split("\n")[0].trim());
// One dot for each of the three stages, filled up to the stage the run has reached.
const stageDots = at => `<span class="stage" aria-hidden="true">${[1, 2, 3].map(k => `<i${k <= at ? ' class="on"' : ""}></i>`).join("")}</span>`;
// The most that a run's stages may spend: the limit per stage times its stages, and half of it for each
// continued round of stage 2.
const limitOf = (state, stages = 0) => state.usd * (Math.max(modeOf(state).stages, stages) + (state.continued || 0) / 2);
let runRows = [], runSort = JSON.parse(localStorage.getItem("aiprover-sort") || "{}");
const tickedRuns = new Set();  // the ids of the runs ticked for deletion
// A header orders by its column, then in reverse, then in the default order again.
function sortBy(key) {
  runSort = runSort.key !== key ? {key, order: 1} : runSort.order === 1 ? {key, order: -1} : {};
  localStorage.setItem("aiprover-sort", JSON.stringify(runSort));
  renderList();
}
function deleteSelected() {
  if (!confirm(`Delete ${plural(tickedRuns.size, "run")} and all their files?`)) return;
  return busy($("run-delete-selected"), $("account-error"), "Deleting", async () => {
    for (const id of tickedRuns) { await api(`/api/runs/${id}`, {method: "DELETE"}); tickedRuns.delete(id); }
  }).then(() => loadList().catch(fail));
}
async function loadList() {
  clearTimeout(timer);
  runRows = (await api("/api/runs")).sort((a, b) => isLive(b) - isLive(a) || SORT_KEYS.last(b) - SORT_KEYS.last(a));
  renderList();
  if (!current() && runRows.some(isLive)) poll(() => loadList().catch(fail));
}
function renderList() {
  const words = $("run-search").value.trim().toLowerCase();
  const rows = runRows.filter(r => `${r.title || ""} ${r.statement} ${r.id} ${r.model.model} ${r.status} ${WORDS[r.status]}`
    .toLowerCase().includes(words));
  const of = SORT_KEYS[runSort.key];
  if (of) rows.sort((a, b) => runSort.order * (of(a) < of(b) ? -1 : of(a) > of(b) ? 1 : 0));
  for (const button of $("run-sort").querySelectorAll("[data-sort]")) {
    if (button.dataset.sort === runSort.key) button.parentElement.setAttribute("aria-sort", runSort.order === 1 ? "ascending" : "descending");
    else button.parentElement.removeAttribute("aria-sort");
  }
  $("run-count").textContent = (rows.length === runRows.length ? "" : `${rows.length} of `) + plural(runRows.length, "run");
  // Only shown runs that are not running stay ticked, so a deletion never reaches a hidden run.
  for (const id of tickedRuns) if (!rows.some(r => r.id === id && !isLive(r))) tickedRuns.delete(id);
  $("run-delete-selected").textContent = `Delete selected (${tickedRuns.size})`;
  $("run-delete-selected").classList.toggle("hidden", !tickedRuns.size);
  const cell = (label, html, title = "") => `<td data-label="${label}" title="${esc(title)}">${html}</td>`;
  // A row shows its title and the start of its statement; its mode and model are in its tooltip.
  const settled = r => ["proved", "disproved", "flagged"].includes(r.status);
  $("runs").innerHTML = rows.map(r => `<tr data-id="${esc(r.id)}" title="${esc(`${modeOf(r).name} · ${r.model.model}`)}">`
    + cell("Select", isLive(r) ? "" : `<input type="checkbox" data-select="${esc(r.id)}" aria-label="Select this run"${tickedRuns.has(r.id) ? " checked" : ""}>`)
    + cell("Run", `<a class="name" href="#${esc(r.id)}">${esc(titleOf(r))}</a>`
      + (r.title || titleOf(r) !== r.statement.trim() ? `<div class="sub">${esc(r.statement.replace(/\s+/g, " ").replace(/^(.{139}).+$/, "$1…"))}</div>` : ""), r.statement)
    + cell("Stage", stageDots(r.stage || 0) + (settled(r) ? "Done" : STAGE_WORD[r.stage || 0]))
    + cell("Now", `<span class="status ${STATUS_CLASS[r.status]}">${esc(r.status[0].toUpperCase() + r.status.slice(1))}</span>`, WORDS[r.status])
    + `<td data-label="Spent" class="num" title="of at most ${usd(limitOf(r, r.stages))}">${usd(r.cost_usd)}</td>`
    + `<td data-label="Last activity" class="num" title="${esc(fullTime(r.last || r.created))}">${esc(ago(r.last || r.created))}</td></tr>`).join("")
    || `<tr><td colspan="6" class="note">${runRows.length ? "No runs match." : "No runs yet."}</td></tr>`;
}

// Context files: chosen, listed, removable, and sent as parts of the submission's form.
function renderFiles() {
  $("context-list").innerHTML = files.map((f, i) => `<li>${esc(f.name)} <small>${size(f.size)}</small>`
    + `<button type="button" data-remove="${i}" aria-label="Remove ${esc(f.name)}">×</button></li>`).join("");
  const total = files.reduce((sum, f) => sum + f.size, 0);
  $("context-error").textContent = total > MAX_CONTEXT ? `The files total ${size(total)}, above ${size(MAX_CONTEXT)}.` : "";
}
function submit(event) {
  event.preventDefault();
  if ($("context-error").textContent) return;
  return busy($("submit-button"), $("submit-error"), "Starting", async () => {
    const choice = choices[$("model").value], form = new FormData();
    form.append("submission", JSON.stringify({title: $("title").value.trim(), statement: $("statement").value.trim(), formal: $("formal").value.trim(), notes: $("notes").value,
      usd: Number($("usd").value), mode: mode(), library: $("library").value, lean: $("lean").value,
      turns: Number($("turns").value) || null, minutes: Number($("minutes").value) || null,
      model: {provider: choice.provider, model: choice.model, effort: $("effort").value}}));
    for (const file of files) form.append("context", file);
    const {id} = await api("/api/runs", {method: "POST", body: form});
    files = [];
    renderFiles();
    location.hash = id;
  });
}

// One run.
const setting = (name, value, title = "") => `<div><dt>${name}</dt><dd title="${esc(title)}">${esc(value)}</dd></div>`;
// Whether the model of a run has no price and the run cost nothing.
const isFree = state => !state.steps.some(s => s.cost_usd)
  && choices.some(c => c.free && c.provider === state.model?.provider && c.model === state.model?.model);
// The spending of the stages against their limit: the limit per stage times the stages of the mode, or of the
// steps when a skip changed the mode. Informalization is left out.
function renderMeter(state, stages) {
  const spent = state.steps.reduce((sum, s) => sum + (s.stage < 4 ? s.cost_usd || 0 : 0), 0);
  // Each continued round of stage 2 adds the budget of one of its two first rounds.
  const limit = limitOf(state, [...stages].filter(stage => stage < 4).length);
  const share = limit ? spent / limit : 0;
  $("run-meter").className = `meter${share >= .9 ? " high" : share >= .6 ? " mid" : ""}`;
  $("run-meter").firstElementChild.style.width = `${Math.min(100, 100 * share)}%`;
  $("run-meter").classList.toggle("hidden", isFree(state));
  $("run-spent").textContent = isFree(state) ? "no cost" : `${usd(spent)} of ${usd(limit)} spent`;
}
function renderRun(state) {
  $("run-title").textContent = titleOf(state);
  show($("run-statement"), state.statement, !!state.formal && /^(theorem|lemma)\s/.test(state.statement));
  $("run-formal").classList.toggle("hidden", !state.formal);
  $("run-formal").querySelector("pre").textContent = state.formal || "";
  $("run-formal").querySelector("p").textContent = [state.evidence, state.counterexample].filter(Boolean).join(" ");
  $("run-notes").classList.toggle("hidden", !state.notes);
  $("run-notes-text").textContent = state.notes;
  const stages = new Set(state.steps.map(s => s.stage));
  const live = isLive(state), m = state.model || {};
  renderMeter(state, stages);
  const cost = state.steps.reduce((sum, s) => sum + (s.cost_usd || 0), 0);
  $("run-now").className = `now${live ? " running" : ""}`;
  $("run-status").className = `status ${STATUS_CLASS[state.status] || ""}`;
  $("run-status").textContent = (state.mode === "prove" && state.status === "argued" ? "argument accepted"
    : WORDS[state.status] || state.status) + (live ? " (updated every 5 s)" : "")
    + (state.status === "interrupted" && state.interruption ? `: ${state.interruption}` : "");
  showError($("run-error"), state.error || "");
  $("run-settings").innerHTML = setting("Model", `${PROVIDERS[m.provider] || m.provider}: ${m.model}`)
    + (m.effort ? setting("Effort", m.effort) : "") + (isFree(state) ? "" : setting("USD per stage", usd(state.usd)))
    + setting("Mode", modeOf(state).name) + setting("Library", state.library || "None")
    + setting("Lean", state.lean) + setting("Context files", (state.context || []).join(", ") || "None")
    + setting("Created", ago(state.created), fullTime(state.created))
    + (isFree(state) ? "" : setting("Cost so far", usd(cost) + (live ? " and the running steps" : ""),
      live ? "A step's cost is known when it ends." : ""));
  $("run-log").href = `/api/runs/${state.id}/archive`;
  $("run-actions").classList.remove("hidden");
  $("run-rerun").classList.toggle("hidden", !!state.unreadable);
  $("run-stop").classList.toggle("hidden", state.status !== "running");
  $("run-skip").classList.toggle("hidden", !SKIPPABLE.includes(state.status) || stages.has(3) || !!state.unreadable);
  $("run-skip").textContent = state.status === "refuted" ? "Verify in Lean" : "Skip to formalization";
  $("run-resume").classList.toggle("hidden", !["interrupted", "error"].includes(state.status) || !!state.unreadable);
  $("run-continue").classList.toggle("hidden", state.status !== "open");
  $("run-delete").classList.toggle("hidden", live);
  const skipped = skippedNote(state, stages);
  $("stage-2-note").textContent = skipped;
  for (const stage of [1, 2, 3]) $(`stage-${stage}`).classList.toggle("hidden", !stages.has(stage) && !(stage === 2 && skipped));
  renderSteps(state, live);
  showProof(state);
  showInformal(state);
}
// Why stage 2 did not run, once that is known; empty while it may still run.
function skippedNote(state, stages) {
  if (stages.has(2)) return "";
  const decided = state.steps.filter(s => s.stage === 1 && s.outcome && s.outcome !== "open").pop();
  if (decided) return `Stage 2 did not run: the referee accepted the ${OUTCOME[decided.outcome].split(" ")[0]} of stage 1.`;
  if (state.counterexample && !stages.has(1)) return "Stages 1 and 2 did not run: testing in Lean refutes the statement.";
  if (state.mode !== "formalize") return "";
  return stages.has(1) ? "Stage 2 did not run: the run skipped to formalization."
    : "Stages 1 and 2 did not run: the mode Formalize only starts in Lean from the given proof.";
}
const STEP_HTML = `<summary><div class="line1"><span class="title"></span><span class="status"></span></div>`
  + `<div class="line2"><span class="outcome"></span><span class="cost"></span><span class="time"></span></div>`
  + `<span class="why"></span><ol class="tail"></ol></summary>`
  + `<button type="button" class="plain small jump hidden">First Lean error</button><pre class="box error-text"></pre>`
  + `<p class="note claim hidden">The agent's own report: its claims, a Lean check included, are unverified. `
  + `Only the verification in Lean of stage 3 decides the result.</p>`
  + `<div class="detail"><div class="md hidden"></div><pre class="box hidden"></pre></div>`;
function renderSteps(state, live) {
  for (const saved of state.steps) {
    // A step without a live process ended with its run.
    const step = saved.status === "running" && !live ? {...saved, status: "interrupted"} : saved;
    const steps = (step.stage === 4 ? $("informal-steps") : $(`stage-${step.stage}`)).querySelector(".steps");
    let element = [...steps.children].find(e => e.dataset.name === step.name);
    if (!element) {
      element = Object.assign(document.createElement("details"), {innerHTML: STEP_HTML});
      element.dataset.name = step.name;
      steps.append(element);
    }
    const put = (selector, value) => { element.querySelector(selector).textContent = value; };
    put(".title", step.label);
    const refused = step.outcome === "rejected";  // the session ended, but its result did not pass the checks
    element.className = `task ${refused ? "failed" : step.status}`;
    put(".status", refused ? "not accepted" : step.status);
    element.querySelector(".status").className = `status ${refused ? "s-failed" : STEP_CLASS[step.status] || ""}`;
    put(".outcome", [step.stage === 4 && step.outcome === "revise" ? "corrections requested" : OUTCOME[step.outcome], LIMITS[step.limit]].filter(Boolean).join(", ")
      + (step.outcome === "argument" && live && state.mode !== "prove" ? ", awaiting verification in Lean" : ""));
    put(".cost", {running: "cost so far unknown", interrupted: "cost not recorded"}[step.status] || usd(step.cost_usd));
    put(".time", step.status === "interrupted" ? "" : duration(Math.round((step.ended || Date.now() / 1000) - step.started)));
    element.dataset.started = step.status === "running" ? step.started : "";  // for the clock of tick()
    put(".why", step.error || (step.status === "interrupted" ? `Interrupted: ${state.interruption || "the run ended"}.` : ""));
    element.querySelector(".claim").classList.toggle("hidden", step.stage > 2 || step.name.endsWith("-referee"));
    showError(element.querySelector(".error-text"), step.error || "");
    if (step.status === "running") showTail(element, step.name);
    else element.querySelector(".tail").replaceChildren();
    refreshBody(element);
  }
  $("informal-steps").classList.toggle("hidden", !state.steps.some(s => s.stage === 4));
}
// An error that holds Lean output has a button before its box that scrolls the box to the first error line.
const LEAN_ERROR = /^.*:\d+:\d+: error/m;
function showError(box, text) {
  box.textContent = text;
  box.previousElementSibling.classList.toggle("hidden", !LEAN_ERROR.test(text));
}
function jumpToError(box) {
  const range = document.createRange(), at = box.textContent.search(LEAN_ERROR);
  range.setStart(box.firstChild, at);
  range.setEnd(box.firstChild, at + 1);
  box.scrollIntoView({block: "nearest"});
  box.scrollTop += range.getBoundingClientRect().top - box.getBoundingClientRect().top;
}
// The last actions of a running step's agent, under its summary.
async function showTail(element, name) {
  const lines = await api(`/api/runs/${run.id}/${encodeURIComponent(name)}/tail`).catch(() => []);
  element.querySelector(".tail").replaceChildren(...lines.map(line => Object.assign(document.createElement("li"), {textContent: line})));
}
// Loads a step's report when it is open; a step writes its report only once it is done.
async function refreshBody(element) {
  const step = run.steps.find(s => s.name === element.dataset.name);
  const seen = `${step?.status} ${isLive(run)}`;
  if (!element.open || !step || element.dataset.seen === seen) return;
  element.dataset.seen = seen;
  const source = step.status === "done" ? await fetchText(`/api/runs/${run.id}/${step.name}`) : null;
  show(element.querySelector(".detail"), source ?? (step.status === "running" && isLive(run)
    ? "The report appears when the step ends." : "No report: the step did not finish."), source === null);
}
// The clocks of the running steps, between two readings of the run.
function tick() {
  for (const element of document.querySelectorAll(".task[data-started]:not([data-started=''])")) {
    element.querySelector(".time").textContent = duration(Math.round(Date.now() / 1000 - element.dataset.started));
  }
}
async function showProof(state) {
  const panel = $("proof");
  const file = {proved: "solution.lean", flagged: "solution.lean", disproved: "refutation.lean"}[state.status];
  panel.classList.toggle("hidden", !file);
  if (!file) return;
  $("proof-title").textContent = state.status === "disproved" ? "Lean refutation" : "Lean proof";
  $("proof-link").href = `/api/runs/${state.id}/${state.library_build ? "standalone.lean" : file}`;
  // Verification refuses sorry and every axiom outside the standard three; runs before the record of axioms
  // name none.
  $("proof-checks").textContent = `Checked by Lean ${state.lean}: no sorry, and `
    + (state.axioms === "none" ? "no axioms." : state.axioms ? `the axioms ${state.axioms}.`
      : "no axioms beyond propext, Classical.choice, and Quot.sound (the ones used were not recorded).")
    + (state.steps.length ? "" : " The automation of Lean found the proof without a model.");
  if (!$("proof-details").open || panel.dataset.loaded === state.id) return;
  panel.dataset.loaded = state.id;
  $("proof-text").textContent = await fetchText(`/api/runs/${state.id}/${file}`) ?? "No Lean file.";
}
async function copyProof() {
  await navigator.clipboard.writeText(await fetchText($("proof-link").href) ?? "");
  $("proof-copy").textContent = "Copied";
  setTimeout(() => { $("proof-copy").textContent = "Copy"; }, 1500);
}
// The informalization of a result in Lean: a button, its progress, or the rendered text.
async function showInformal(state) {
  const inLean = ["proved", "disproved"].includes(state.status), status = state.informal || "";
  const offered = inLean && !["running", "done"].includes(status) && state.status !== "running";
  $("informal").classList.toggle("hidden", !inLean && !status);
  $("run-informalize").classList.toggle("hidden", !offered);
  $("run-informalize").textContent = status ? "Informalize again" : "Informalize";
  // informalize.py gives each of its at most three sessions a third of the limit per stage.
  $("informal-about").textContent = `A writer states the Lean ${state.status === "disproved" ? "refutation" : "proof"} `
    + "and its lemmas in mathematical language, a checker compares the text with the Lean file, and the writer "
    + `revises it once if they differ. It spends at most ${usd(state.usd)}.`;
  $("informal-about").classList.toggle("hidden", !offered);
  $("informal-progress").classList.toggle("hidden", status !== "running");
  $("informal-error").textContent = status === "error" ? `Informalization failed: ${state.informal_error || "no reason recorded"}`
    : status === "interrupted" ? `Informalization was interrupted: ${state.interruption}.` : "";
  const done = status === "done";
  $("informal-link").classList.toggle("hidden", !done);
  $("informal-text").classList.toggle("hidden", !done);
  if (!done) delete $("informal").dataset.loaded;  // an informalization run again replaces the text
  $("informal-link").href = `/api/runs/${state.id}/informal.md`;
  if (!done || !$("informal-details").open || $("informal").dataset.loaded === state.id) return;
  $("informal").dataset.loaded = state.id;
  show($("informal-text"), await fetchText(`/api/runs/${state.id}/informal.md`) ?? "No informalization.");
}
async function refreshRun(id) {
  clearTimeout(timer);
  try {
    const state = await api(`/api/runs/${id}`);
    if (id !== current()) return;
    run = state;
    renderRun(state);
  } catch (error) {
    $("run-action-error").textContent = error.message;
    if (run?.id !== id) $("run-actions").classList.add("hidden");  // no run to act on
  }
  if (id === current() && run?.id === id && isLive(run)) poll(() => refreshRun(id));
}
// An action on the run's page shows its progress on its button and its failure below the buttons.
function act(verb, label, work, question) {
  on(`run-${verb}`, "click", () => (!question || confirm(question)) && busy($(`run-${verb}`), $("run-action-error"), label, work));
}
const post = verb => api(`/api/runs/${run.id}/${verb}`, {method: "POST"});

// The hash selects the page: empty for the form and runs list, an id for one run.
function route() {
  const id = current();
  clearTimeout(timer);
  // A run opens at its top, and the list returns to where it was left.
  if (!$("new").classList.contains("hidden")) listScroll = scrollY;
  $("new").classList.toggle("hidden", !!id);
  $("run").classList.toggle("hidden", !id);
  if (!id) {
    loadList().catch(fail);
    loadSetup();
    scrollTo(0, listScroll);
    return;
  }
  if (run?.id !== id) {
    run = null;
    for (const element of document.querySelectorAll(".steps")) element.replaceChildren();
    for (const panel of [$("proof"), $("informal")]) {
      panel.classList.add("hidden");
      panel.querySelector("details").open = false;
      delete panel.dataset.loaded;
    }
    $("run-action-error").textContent = "";
  }
  scrollTo(0, 0);
  refreshRun(id);
}

addEventListener("load", () => {
  if (window.marked && window.markedKatex && window.katex) marked.use(markedKatex({throwOnError: false, nonStandard: true}));
  loadModels().catch(error => { $("submit-error").textContent = error.message; });
  loadLibraries().catch(fail);
  document.addEventListener("setup", ({detail: {part, value}}) => {
    if (part === "models") loadModels(value).catch(fail);
    else if (part === "libraries") loadLibraries(value).catch(fail);
    else if (part === "releases") renderReleases(value);
    else renderSpend();
  });
  const saved = remembered();
  const savedMode = document.querySelector(`input[name="mode"][value="${CSS.escape(saved.mode || "")}"]`);
  if (savedMode) savedMode.checked = true;
  for (const id of ["usd", "turns", "minutes"]) if (saved[id]) $(id).value = saved[id];
  renderMode();
  for (const radio of document.querySelectorAll('input[name="mode"]')) radio.addEventListener("change", renderMode);
  on("model", "change", renderModel);
  on("usd", "input", renderSpend);
  on("context-input", "change", event => {
    for (const file of event.target.files) if (!files.some(f => f.name === file.name)) files.push(file);
    event.target.value = "";
    renderFiles();
  });
  on("context-list", "click", event => {
    const index = event.target.dataset.remove;
    if (index !== undefined) { files.splice(index, 1); renderFiles(); }
  });
  on("formal", "input", () => { $("statement").required = !$("formal").value.trim(); });
  on("submit", "submit", submit);
  on("submit", "change", remember);
  on("form-reset", "click", resetForm);
  on("library", "change", chooseLibrary);
  for (const [verb, label] of [["stop", "Stopping"], ["skip", "Starting"], ["resume", "Resuming"], ["informalize", "Starting"]]) {
    act(verb, label, async () => { await post(verb); await refreshRun(run.id); });
  }
  act("continue", "Starting", async () => { await post("continue"); await refreshRun(run.id); },
    "Run another round of stage 2 on the agents' shared findings? It may spend half the limit per stage.");
  // Run again and Delete leave the run's page.
  act("rerun", "Starting", async () => { location.hash = (await post("rerun")).id; });
  act("delete", "Deleting", async () => {
    await api(`/api/runs/${run.id}`, {method: "DELETE"});
    location.hash = "";
  }, "Delete this run and all its files?");
  on("proof-copy", "click", () => copyProof().catch(error => { $("run-action-error").textContent = error.message; }));
  setInterval(tick, 1000);
  document.addEventListener("toggle", event => {
    if (event.target.matches(".steps > details") && event.target.open) refreshBody(event.target);
    if (event.target.id === "proof-details" && run) showProof(run);
    if (event.target.id === "informal-details" && run) showInformal(run);
  }, true);
  document.addEventListener("click", event => { if (event.target.matches(".jump")) jumpToError(event.target.nextElementSibling); });
  on("run-search", "input", renderList);
  // The boxes that tick runs for deletion show only while selecting.
  on("run-select", "click", () => {
    $("run-select").setAttribute("aria-pressed", $("run-table").classList.toggle("selecting"));
    tickedRuns.clear();
    renderList();
  });
  on("run-sort", "click", event => { if (event.target.dataset.sort) sortBy(event.target.dataset.sort); });
  on("run-delete-selected", "click", deleteSelected);
  // A click on a row opens its run, unless it falls on a link or button of the row or on its tick box.
  on("runs", "click", event => {
    const row = event.target.closest("tr[data-id]");
    if (row && !event.target.closest("a, button, [data-label=Select]")) location.hash = row.dataset.id;
  });
  on("runs", "change", event => {
    const id = event.target.dataset.select;
    if (id) { tickedRuns[event.target.checked ? "add" : "delete"](id); renderList(); }
  });
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) current() ? refreshRun(current()) : loadList().catch(fail);
  });
  addEventListener("hashchange", route);
  route();
});
