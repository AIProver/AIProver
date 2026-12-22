// Color theme: the choice in the picker (id "theme"), kept in local storage; white until one is made.
const THEMES = ["white", "warm", "dark"];
const setTheme = name => { document.documentElement.dataset.theme = name; };
let savedTheme = null;
try { savedTheme = localStorage.getItem("aiprover-theme"); } catch {}
setTheme(THEMES.includes(savedTheme) ? savedTheme : "white");

document.addEventListener("DOMContentLoaded", () => {
  const picker = document.getElementById("theme");
  if (!picker) return;
  picker.replaceChildren(...THEMES.map(name => new Option(name[0].toUpperCase() + name.slice(1), name)));
  picker.value = document.documentElement.dataset.theme;
  picker.onchange = () => {
    setTheme(picker.value);
    try { localStorage.setItem("aiprover-theme", picker.value); } catch {}
  };
});
