// The Activity panel: the app's processes by group, with the machine's totals and a button to kill each process.
// It adds itself to the page with a button in the header that shows the app's processes and memory, and asks the
// server every POLL_MS while it is open, or every CLOSED_POLL_MS for the button alone, while the page is visible.
(() => {
  const POLL_MS = 2000, CLOSED_POLL_MS = 15000, WIDE = matchMedia("(min-width: 1100px)"), KEY = "aiprover-activity";
  const folded = new Set();  // the groups that the user closed
  let timer = 0, turn = 0;  // the newest request alone schedules the next

  document.head.insertAdjacentHTML("beforeend", '<link rel="stylesheet" href="/static/activity.css">');
  const panel = Object.assign(document.createElement("aside"), { id: "activity", className: "activity" });
  panel.setAttribute("aria-label", "Activity");
  panel.innerHTML = `<div class="activity-head"><h2>Activity</h2>
    <button type="button" class="plain activity-close" aria-label="Close the activity panel">&times;</button></div>
    <div class="activity-totals"></div><p class="error activity-error" role="alert"></p><div class="activity-groups"></div>`;
  const opener = Object.assign(document.createElement("button"), { type: "button", className: "plain activity-opener" });
  opener.innerHTML = 'Activity <small class="activity-count"></small>';
  document.body.append(panel);
  document.querySelector(".mast-tools")?.prepend(opener);

  const element = (tag, className, text) => Object.assign(document.createElement(tag), { className, textContent: text ?? "" });
  const gigabytes = bytes => `${(bytes / 2 ** 30).toFixed(1)} GB`;
  const megabytes = bytes => bytes >= 2 ** 30 ? gigabytes(bytes) : `${Math.round(bytes / 2 ** 20)} MB`;
  const duration = seconds => seconds < 60 ? `${Math.round(seconds)} s`
    : seconds < 3600 ? `${Math.floor(seconds / 60)} min` : `${Math.floor(seconds / 3600)} h ${Math.floor(seconds % 3600 / 60)} min`;
  const sum = (rows, key) => rows.reduce((total, row) => total + row[key], 0);
  const usage = rows => `${Math.round(sum(rows, "cpu"))}% · ${megabytes(sum(rows, "memory"))} · ${sum(rows, "threads")} thr`;
  const isOpen = () => document.documentElement.classList.contains("activity-open");

  function bar(name, fraction, text, title = "") {
    const line = Object.assign(element("div", "activity-bar"), { title });
    const meter = element("span", "activity-meter");
    meter.style.setProperty("--fill", `${Math.min(100, Math.round(fraction * 100))}%`);
    line.append(element("span", "", name), meter, element("span", "activity-number", text));
    return line;
  }

  function killButton(name, pid, question) {
    const button = element("button", "activity-kill", "\u00d7");
    button.type = "button";
    button.setAttribute("aria-label", `Kill ${name}`);
    button.addEventListener("click", async event => {
      event.preventDefault();  // a button in a summary would also fold its group
      if (!confirm(question)) return;
      button.disabled = true;
      const response = await fetch(`/api/processes/${pid}/kill`, { method: "POST" });
      panel.querySelector(".activity-error").textContent =
        response.ok ? "" : (await response.json().catch(() => ({}))).detail || `the kill failed (${response.status})`;
      refresh();
    });
    return button;
  }

  function processRow(row) {
    const line = element("div", "activity-process");
    line.style.setProperty("--depth", row.depth);
    line.title = `${row.command}\nMemory: private memory, without the files it shares with other processes`;
    line.append(element("span", "activity-label", row.label),
      killButton(`${row.label} ${row.pid}`, row.pid, `Kill ${row.label} (pid ${row.pid}) and the processes it started?`),
      element("span", "activity-number", `${row.pid} · ${usage([row])} · ${duration(row.seconds)}`));
    return line;
  }

  function group(entry) {
    const [root, ...rest] = entry.processes, key = `${entry.kind} ${root.pid}`;
    const fold = element("details", `activity-group activity-${entry.kind}`);
    fold.open = !folded.has(key);
    fold.addEventListener("toggle", () => fold.open ? folded.delete(key) : folded.add(key));
    const summary = element("summary");
    summary.append(element("span", "activity-title", entry.title));
    if (entry.kind !== "server") {
      const question = entry.kind === "run"
        ? `Stop ${entry.title}? The run and its ${rest.length} processes end as with its Stop button.`
        : `Kill the ${entry.title.toLowerCase()} and its ${rest.length} processes?`;
      summary.append(killButton(entry.title, root.pid, question));
    }
    summary.append(element("span", "activity-number", `${entry.processes.length} proc · ${usage(entry.processes)}`));
    fold.append(summary, ...rest.map(processRow));
    return fold;
  }

  function show({ groups, totals }) {
    const all = groups.flatMap(entry => entry.processes), used = totals.memory_total - totals.memory_available;
    opener.querySelector(".activity-count").textContent = `${all.length} proc · ${megabytes(sum(all, "memory"))}`;
    panel.querySelector(".activity-totals").replaceChildren(
      bar("Memory", used / totals.memory_total, `${gigabytes(used)} / ${gigabytes(totals.memory_total)}`),
      bar("Swap", totals.swap_total ? totals.swap_used / totals.swap_total : 0, `${gigabytes(totals.swap_used)} / ${gigabytes(totals.swap_total)}`),
      bar("Load", totals.load / totals.cpus, `${totals.load.toFixed(1)} / ${totals.cpus} CPUs`),
      bar("App", sum(all, "memory") / totals.memory_total, `${megabytes(sum(all, "memory"))} · ${Math.round(sum(all, "cpu"))}% CPU`,
        "The private memory of the app's processes, without the files that they share"),
      bar("Files", totals.shared_files / totals.memory_total, `${megabytes(totals.shared_files)} shared`,
        "The files that the processes map and share through the page cache, such as the .olean files of Mathlib: "
        + "the most that one process maps, held once for all"));
    panel.querySelector(".activity-groups").replaceChildren(...groups.map(group));
  }

  async function refresh() {
    clearTimeout(timer);
    const mine = ++turn;
    if (document.hidden) return;
    try {
      const response = await fetch("/api/processes");
      if (response.ok && mine === turn) show(await response.json());
    } catch { /* the server is restarting; the next poll tries again */ }
    if (mine === turn) timer = setTimeout(refresh, isOpen() ? POLL_MS : CLOSED_POLL_MS);
  }

  function setOpen(open) {
    document.documentElement.classList.toggle("activity-open", open);
    opener.setAttribute("aria-expanded", open);
    if (WIDE.matches) localStorage.setItem(KEY, open ? "open" : "closed");
    refresh();
  }

  // On a wide window the open panel takes its width from the page; on a narrow one it is a drawer over the page,
  // so it starts closed there.
  const restore = () => setOpen(WIDE.matches && localStorage.getItem(KEY) === "open");
  opener.addEventListener("click", () => setOpen(!isOpen()));
  panel.querySelector(".activity-close").addEventListener("click", () => setOpen(false));
  document.addEventListener("visibilitychange", refresh);
  WIDE.addEventListener("change", restore);
  restore();
})();
