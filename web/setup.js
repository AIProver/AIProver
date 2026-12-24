// Setup: the color theme, the accounts, the models, the libraries, and the Lean releases, in a box over any page. It
// adds itself to the page with a gear in the header, and tells the page of a change by the event "setup". The
// helpers at the top are shared with app.js and activity.js.
const $ = id => document.getElementById(id);
const on = (id, type, handler) => $(id).addEventListener(type, handler);
const esc = value => String(value ?? "").replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const size = bytes => bytes < 2 ** 20 ? `${Math.max(1, Math.round(bytes / 1024))} KB`
  : bytes < 2 ** 30 ? `${(bytes / 2 ** 20).toFixed(1)} MB` : `${(bytes / 2 ** 30).toFixed(1)} GB`;
const signedIn = {};  // the account of each service, or null

async function api(path, options = {}) {
  // A form, such as a submission with files, sets its own type and boundary.
  const headers = options.body instanceof FormData ? {} : {"Content-Type": "application/json"};
  const response = await fetch(path, {...options, headers});
  if (!response.ok) {
    const reason = (await response.json().catch(() => ({}))).detail || response.statusText;
    if (response.status === 401) openSetup(reason);  // the model's account is not signed in
    throw new Error(reason);
  }
  return response.json();
}
// The choices of the new-run form, kept in the browser.
const remembered = () => JSON.parse(localStorage.getItem("aiprover-form") || "{}");
// Runs `work` with its button disabled and showing `label`, and shows a failure in `error`.
async function busy(button, error, label, work) {
  const text = button.textContent;
  [button.disabled, button.textContent, error.textContent] = [true, label, ""];
  try { await work(); } catch (failure) {
    error.textContent = failure.message;
    error.scrollIntoView({block: "nearest"});
  }
  finally {
    button.disabled = false;
    if (button.textContent === label) button.textContent = text;  // unless the work gave it another
  }
}

document.querySelector(".mast-tools").insertAdjacentHTML("beforeend",
  '<button type="button" class="gear" id="setup-open" title="Setup" aria-label="Setup"></button>');
document.body.insertAdjacentHTML("beforeend", `<dialog id="setup-box" aria-labelledby="setup-title">
  <div class="row list-head"><h2 id="setup-title">Setup</h2>
    <form method="dialog"><button class="plain small">Close</button></form></div>
  <p class="error" id="setup-error" role="alert"></p>
    <div class="setup">
      <div class="small row theme"><label for="theme">Color theme</label><select id="theme"></select></div>
      <p class="small accounts">
        <span>Claude: <span id="account-claude"></span> <button type="button" class="plain" data-sign-in="claude">Sign in</button></span>
        <span>Codex: <span id="account-codex"></span> <button type="button" class="plain" data-sign-in="codex">Sign in</button></span>
      </p>
      <ul id="model-list" class="chips"></ul>
      <p class="small" id="model-status" role="status"></p>
      <details class="library" id="model-add">
        <summary>Add a model</summary>
        <form id="model-form">
          <label for="model-place">Where does the model run?</label><select id="model-place"></select>
          <div id="model-server">
            <label for="model-base">Address of the server</label>
            <div class="row"><input id="model-base" placeholder="localhost:8000"><button type="button" class="plain" id="model-find">Find models</button></div>
          </div>
          <label for="model-key">API key <small id="model-key-hint"></small></label><input id="model-key" type="password" autocomplete="off">
          <label for="model-id">Model</label><select id="model-choice" class="hidden" aria-label="Model"></select><input id="model-id" placeholder="provider/model">
          <label for="model-name">Name <small>(optional)</small></label><input id="model-name">
          <details><summary class="small">Prices and token limits</summary>
            <p class="help">US dollars per million tokens. A model on this computer or its network costs nothing unless a price is given; an online model needs prices if none are known for it.</p>
            <div class="row"><input id="model-input-price" type="number" min="0" step="any" placeholder="Input" aria-label="Price of input tokens">
              <input id="model-output-price" type="number" min="0" step="any" placeholder="Output" aria-label="Price of output tokens"></div>
            <label for="model-max">Most tokens in one reply <small>(optional)</small></label><input id="model-max" type="number" min="1" step="1">
            <label for="model-context">Tokens in the context <small>(optional; the size that the server tells comes first)</small></label><input id="model-context" type="number" min="1" step="1">
          </details>
          <p class="help">The test sends two requests and checks that the model calls a tool and reads a long message. The key is kept in models.json on this computer.</p>
          <div class="row gap"><button type="submit" class="plain" id="model-button">Test and add</button>
            <button type="button" class="plain hidden" id="model-cancel">Cancel</button>
            <span id="model-error" class="error" role="alert"></span></div>
        </form>
      </details>
      <details class="library" id="library-add">
        <summary>New library</summary>
        <form id="library-form">
          <label for="library-name">Name</label><input id="library-name" required>
          <label for="library-file">Lean file <small>(optional)</small></label><input id="library-file" type="file" accept=".lean">
          <p class="help">A library holds definitions and theorems that runs build on, and each proof of a run on it joins it. Without a file it starts empty. It is checked on the Lean release of the form.</p>
          <div class="row gap"><button type="submit" class="plain" id="library-button">Create</button>
            <span id="library-error" class="error" role="alert"></span></div>
        </form>
      </details>
      <details class="library" id="releases">
        <summary>Lean releases</summary>
        <ul id="release-list" class="chips"></ul>
        <p class="help" id="release-space"></p>
        <form id="release-form" class="row">
          <label class="sr" for="release-choice">Release to install</label><select id="release-choice"></select>
          <button type="submit" class="plain" id="release-button">Install</button></form>
        <p class="small" id="release-progress" role="status"></p>
        <span id="release-error" class="error" role="alert"></span>
      </details>
    </div>
    <div id="sign-in"></div>
</dialog>`);
const changed = (part, value) => document.dispatchEvent(new CustomEvent("setup", {detail: {part, value}}));
const failed = error => { $("setup-error").textContent = error.message; };
// The accounts and the releases are read once, when a page needs them or the box first opens.
let loaded = null;
const loadSetup = () => loaded ??= Promise.all([loadAccounts(), loadAdded(), loadReleases()])
  .catch(error => { loaded = null; failed(error); });
function openSetup(reason = "") {
  $("setup-error").textContent = reason;
  loadSetup();
  if (!$("setup-box").open) $("setup-box").showModal();
}

// Where a model runs, with the usual address of each server; without one, the model is a provider's by its LiteLLM name.
const PLACES = {"Ollama on this computer": "localhost:11434", "LM Studio on this computer": "localhost:1234",
  "vLLM on this computer": "localhost:8000", "Another server, by its address": "", "Online service, by its LiteLLM name": null};
$("model-place").replaceChildren(...Object.keys(PLACES).map(name => new Option(name, name)));
const hasServer = () => PLACES[$("model-place").value] !== null;
const NUMBERS = [["model-input-price", "input_price"], ["model-output-price", "output_price"], ["model-max", "max_tokens"],
  ["model-context", "context"]];
let added = [], edited = "";  // the models added, and the name of the one that the form changes
function choosePlace() {
  $("model-base").value = PLACES[$("model-place").value] ?? "";
  $("model-server").classList.toggle("hidden", !hasServer());
  offerFound([]);
}
// The models found at the address replace the field for a name.
function offerFound(names) {
  $("model-choice").replaceChildren(...names.map(name => new Option(name, name)));
  const written = $("model-id").value.trim();  // stays selected, and several others require a choice
  $("model-choice").value = names.length === 1 ? names[0] : names.includes(written) ? written : "";
  $("model-choice").classList.toggle("hidden", !names.length);
  $("model-id").classList.toggle("hidden", !!names.length);
  $("model-id").placeholder = hasServer() ? "the name that the server gives the model" : "provider/model";
}
async function findModels() {
  const found = await api("/api/models/find", {method: "POST",
    body: JSON.stringify({api_base: $("model-base").value, api_key: $("model-key").value, name: edited})});
  $("model-base").value = found.api_base;
  const names = Object.keys(found.models);
  offerFound(names);
  if (!names.length) throw new Error("The server has no model yet.");
}
// The form for the model `name`, whose key stays on the server and whose name stays, since runs refer to it; or, without
// a name, the empty form.
function editModel(name = "") {
  const entry = added.find(m => m.model === name)?.entry;
  edited = name;
  $("model-form").reset();
  if (entry) $("model-place").value = Object.keys(PLACES).find(place => PLACES[place] === (entry.api_base ? "" : null));
  choosePlace();
  if (entry) {
    $("model-base").value = entry.api_base || "";
    $("model-id").value = entry.api_base ? entry.model.replace(/^openai\//, "") : entry.model;
    $("model-name").value = name;
    for (const [id, key] of NUMBERS) $(id).value = entry[key] ?? "";
  }
  $("model-name").disabled = !!entry;
  $("model-key-hint").textContent = entry ? "(empty keeps the present one at the same address)" : "(none for a local model)";
  $("model-add").querySelector("summary").textContent = entry ? `Edit ${name}` : "Add a model";
  $("model-button").textContent = entry ? "Test and save" : "Test and add";
  $("model-cancel").classList.toggle("hidden", !entry);
  $("model-error").textContent = $("model-status").textContent = "";
  $("model-add").open = !!entry;
}
function addModel(event) {
  event.preventDefault();
  $("model-status").textContent = "";
  return busy($("model-button"), $("model-error"), "Testing", async () => {
    if (hasServer() && $("model-choice").classList.contains("hidden") && !$("model-id").value.trim()) {
      await findModels();
      if ($("model-choice").options.length > 1) throw new Error("Choose one of the models found, then test it.");
    }
    const model = $("model-choice").options.length ? $("model-choice").value : $("model-id").value.trim();
    const name = $("model-name").value.trim() || model;
    // LiteLLM calls a server of the OpenAI protocol by this prefix.
    await api("/api/models", {method: "POST", body: JSON.stringify({name, model: hasServer() ? `openai/${model}` : model,
      api_base: hasServer() ? $("model-base").value : "", api_key: $("model-key").value,
      ...Object.fromEntries(NUMBERS.map(([id, key]) => [key, $(id).value === "" ? null : Number($(id).value)])),
      replace: !!edited})});
    editModel();
    $("model-status").textContent = `${name} passed the test and is selected for the next run.`;
    localStorage.setItem("aiprover-form", JSON.stringify({...remembered(), provider: "litellm", model: name}));
    await loadAdded();
    changed("models", name);
  });
}
// The models added, each with a test, a form to change it, and its removal. A model of another protocol at an address
// of its own was listed by hand and is changed there.
async function loadAdded() {
  const {litellm, problem} = await api("/api/models");
  added = litellm;
  $("model-list").innerHTML = litellm.map(m => `<li title="${esc(`${m.entry.model} ${m.entry.api_base || ""}`)}">${esc(m.label)} `
    + `<button type="button" data-test="${esc(m.model)}">Test</button>`
    + (m.entry.api_base && !m.entry.model.startsWith("openai/") ? "" : `<button type="button" data-edit="${esc(m.model)}">Edit</button>`)
    + `<button type="button" data-remove="${esc(m.model)}" aria-label="Remove ${esc(m.label)}">×</button></li>`).join("");
  if (problem) failed(new Error(problem));
}
function actOnModel(event) {
  const {test, edit, remove} = event.target.dataset, name = test || remove;
  if (edit) return editModel(edit);
  if (!name || remove && !confirm(`Remove the model ${name}?`)) return;
  const path = `/api/models${test ? "/test" : ""}?name=${encodeURIComponent(name)}`;
  $("model-status").textContent = "";
  return busy(event.target, $("setup-error"), test ? "Testing" : "…", async () => {
    await api(path, {method: test ? "POST" : "DELETE"});
    if (test) $("model-status").textContent = `${name} passed the test.`;
    if (remove) {
      if (edited === name) editModel();
      await loadAdded();
      changed("models");
      $("model-status").textContent = `${name} was removed.`;
    }
  });
}
function addLibrary(event) {
  event.preventDefault();
  return busy($("library-button"), $("library-error"), "Checking", async () => {
    const name = $("library-name").value.trim();
    const file = $("library-file").files[0];
    const body = JSON.stringify({name, text: file ? await file.text() : "import Mathlib\n", lean: $("lean")?.value || ""});
    await api("/api/libraries", {method: "POST", body});
    changed("libraries", name);
    $("library-form").reset();
    $("library-add").open = false;
    $("setup-box").close();
  });
}

// Lean releases: the installer runs on the server apart from it, and the page polls its status.
const PHASES = {project: "writing the project", download: "downloading and decompressing Mathlib",
  check: "checking Mathlib", index: "indexing the declarations",
  embeddings: "downloading the embedding index", failed: "failed"};
let releaseTimer = null, installed = [];
async function loadReleases() {
  clearTimeout(releaseTimer);
  const state = await api("/api/releases/state");
  installed = state.installed.map(r => r.name);
  changed("releases", installed);
  const remove = name => `<button type="button" data-release="${esc(name)}" aria-label="Remove ${esc(name)}">×</button>`;
  $("release-list").innerHTML = state.installed.map(r => `<li>${esc(r.name)} <small>${r.name === state.pinned ? "pinned"
    : ""}${r.indexed ? "" : " without index"}</small>${r.name === state.pinned ? "" : remove(r.name)}</li>`).join("");
  $("release-space").textContent = `Free disk space: ${size(state.free_bytes)}. A release occupies about `
    + `${size(state.release_bytes)}: its compiled Mathlib and the index of its declarations.`;
  $("release-progress").innerHTML = state.installations.map(s => `<span>${esc(s.release)}: ${esc(PHASES[s.phase] || s.phase)}`
    + (s.error ? `: ${esc(s.error)}` : s.log ? ` <small>(${esc(s.log.trim().split("\n").pop())})</small>` : "")
    + (s.phase === "failed" ? ` <button type="button" class="plain small" data-release="${esc(s.release)}">Remove</button>` : "") + "</span>").join("<br>");
  const running = state.installations.some(s => s.phase !== "failed");
  $("release-button").disabled = running;
  if (running) releaseTimer = setTimeout(() => loadReleases().catch(failed), 3000);
}
// The releases that can be installed are listed by GitHub, once the part is opened.
async function loadOffered() {
  const {releases, error} = await api("/api/releases/offered");
  $("release-choice").replaceChildren(...releases.filter(r => !installed.includes(r)).map(r => new Option(r, r)));
  $("release-error").textContent = error;
}
function installRelease(event) {
  event.preventDefault();
  if (!$("release-choice").value) return;
  return busy($("release-button"), $("release-error"), "Starting", async () => {
    await api(`/api/releases/${encodeURIComponent($("release-choice").value)}`, {method: "POST"});
  }).then(() => loadReleases().catch(failed));
}
function removeRelease(event) {
  const name = event.target.dataset.release;
  if (!name || !confirm(`Remove the Lean release ${name} and its files?`)) return;
  $("release-error").textContent = "";
  api(`/api/releases/${encodeURIComponent(name)}`, {method: "DELETE"})
    .then(loadReleases).catch(error => { $("release-error").textContent = error.message; });
}
async function loadAccounts() {
  await Promise.all(["claude", "codex"].map(async service => {
    signedIn[service] = (await api(`/api/accounts/${service}`)).account;
  }));
  renderAccounts();
}
function renderAccounts() {
  for (const service of Object.keys(signedIn)) $(`account-${service}`).textContent = signedIn[service] || "not signed in";
  changed("accounts");
}
// Codex shows a code to enter; Claude shows a field for the code it issues.
async function signIn(service) {
  $("setup-error").textContent = "";
  $("sign-in").replaceChildren();
  try {
    const {url, code} = await api(`/api/accounts/${service}`, {method: "POST"});
    const link = `<p class="small">Open <a href="${esc(url)}" target="_blank" rel="noopener">the sign-in page</a>`;
    $("sign-in").innerHTML = code
      ? `${link}, enter the code <code>${esc(code)}</code>, and then select Finish.</p>`
      : `${link}, then paste the code it shows.</p><input id="account-code" aria-label="Sign-in code">`;
    $("sign-in").insertAdjacentHTML("beforeend", '<div class="row gap"><button type="button" class="primary" id="account-finish">Finish</button></div>');
  } catch (error) { openSetup(error.message); }
}
const finishSignIn = () => busy($("account-finish"), $("setup-error"), "Finishing", async () => {
  if ($("account-code")) {
    const body = JSON.stringify({value: $("account-code").value});
    signedIn.claude = (await api("/api/accounts/claude/code", {method: "POST", body})).account;
  } else {
    signedIn.codex = (await api("/api/accounts/codex")).account;
    if (!signedIn.codex) throw new Error("Codex is not signed in yet; enter the code on the sign-in page first.");
  }
  renderAccounts();
  $("sign-in").replaceChildren();
});

on("setup-open", "click", () => openSetup());
on("setup-box", "click", event => { if (event.target === $("setup-box")) $("setup-box").close(); });  // a click beside the box
on("model-form", "submit", addModel);
on("model-place", "change", choosePlace);
on("model-base", "input", () => offerFound([]));
on("model-find", "click", () => busy($("model-find"), $("model-error"), "Finding", findModels));
on("model-list", "click", actOnModel);
on("model-cancel", "click", () => editModel());
editModel();
on("library-form", "submit", addLibrary);
on("release-form", "submit", installRelease);
on("releases", "click", removeRelease);
on("releases", "toggle", () => {
  if ($("releases").open && !$("release-choice").options.length) loadOffered().catch(failed);
});
for (const button of document.querySelectorAll("[data-sign-in]")) {
  button.addEventListener("click", () => signIn(button.dataset.signIn));
}
on("sign-in", "click", event => { if (event.target.id === "account-finish") finishSignIn(); });
