// Setup: the color theme, the accounts, the models, the libraries, and the Lean releases, in a box over any page. It
// adds itself to the page with a gear in the header, and tells the page of a change by the event "setup". The
// helpers at the top are shared with app.js.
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
// Runs `work` with its button disabled and showing `label`, and shows a failure in `error`.
async function busy(button, error, label, work) {
  const text = button.textContent;
  [button.disabled, button.textContent, error.textContent] = [true, label, ""];
  try { await work(); } catch (failure) { error.textContent = failure.message; }
  finally { [button.disabled, button.textContent] = [false, text]; }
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
      <details class="library" id="model-add">
        <summary>Add a model</summary>
        <form id="model-form">
          <label for="model-name">Name</label><input id="model-name" required>
          <label for="model-id">LiteLLM model</label><input id="model-id" placeholder="openai/my-model" required>
          <label for="model-base">Endpoint <small>(optional)</small></label><input id="model-base" placeholder="http://localhost:9000/v1">
          <label for="model-key">API key <small>(optional)</small></label><input id="model-key" type="password" autocomplete="off">
          <p class="help">The key is kept in models.json on the server. The model must support tool calls.</p>
          <div class="row gap"><button type="submit" class="plain" id="model-button">Add</button>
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
const loadSetup = () => loaded ??= Promise.all([loadAccounts(), loadReleases()])
  .catch(error => { loaded = null; failed(error); });
function openSetup(reason = "") {
  $("setup-error").textContent = reason;
  loadSetup();
  if (!$("setup-box").open) $("setup-box").showModal();
}

// The server checks a model of another provider with one reply before it stores it.
function addModel(event) {
  event.preventDefault();
  return busy($("model-button"), $("model-error"), "Checking", async () => {
    const name = $("model-name").value.trim();
    await api("/api/models", {method: "POST", body: JSON.stringify({name, model: $("model-id").value.trim(),
      api_base: $("model-base").value.trim(), api_key: $("model-key").value})});
    $("model-form").reset();
    $("model-add").open = false;
    changed("models", name);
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
      ? `${link} and enter the code <code>${esc(code)}</code>; then reload this page.</p>`
      : `${link}, then paste the code it shows.</p><input id="account-code" aria-label="Sign-in code">`
        + `<div class="row gap"><button type="button" class="primary" id="account-finish">Finish</button></div>`;
  } catch (error) { openSetup(error.message); }
}
async function finishSignIn() {
  try {
    const body = JSON.stringify({value: $("account-code").value});
    signedIn.claude = (await api("/api/accounts/claude/code", {method: "POST", body})).account;
    renderAccounts();
    $("sign-in").replaceChildren();
  } catch (error) { openSetup(error.message); }
}

on("setup-open", "click", () => openSetup());
on("setup-box", "click", event => { if (event.target === $("setup-box")) $("setup-box").close(); });  // a click beside the box
on("model-form", "submit", addModel);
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
