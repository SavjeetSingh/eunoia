/* Objective check for the "todo page" bench task.
 *
 * The prompt pins every id it needs, so this asserts behaviour rather than
 * shape: it drives the page the way a person would and reads the result back
 * out of the DOM. The filter assertions exist because a 7B wrote this:
 *
 *     todos.forEach(todo => {
 *       todoList.children[todoList.children.length - 1].style.display = ...
 *     });
 *
 * - a loop over every todo that only ever touches the last DOM node. The page
 * looked finished and the filter did nothing. Nothing in the Python-only
 * bench could see that, because the bug is in the running page, not the file.
 *
 *   node bench/web/check_todo.js path/to/index.html
 */
const fs = require("fs");
const { JSDOM } = require("jsdom");

const file = process.argv[2];

const fails = [];
const check = (name, cond) => { if (!cond) fails.push(name); };

async function main() {
  if (!fs.existsSync(file)) {
    console.log("FAIL no such file: " + file);
    return 1;
  }

  let dom;
  try {
    dom = new JSDOM(fs.readFileSync(file, "utf8"), {
      runScripts: "dangerously",
      url: "https://localhost/",
      pretendToBeVisual: true,
    });
  } catch (e) {
    console.log("FAIL page would not parse: " + e.message);
    return 1;
  }

  const { window } = dom;
  const { document } = window;

  // A page whose script throws on load is a failure, not a crash of the bench.
  const scriptErrors = [];
  window.addEventListener("error", (e) => scriptErrors.push(e.message || String(e.error)));

  // Let any DOMContentLoaded / defer handlers run.
  await new Promise((r) => window.setTimeout(r, 100));

  const $ = (sel) => document.querySelector(sel);
  const click = (el) =>
    el.dispatchEvent(new window.MouseEvent("click", { bubbles: true, cancelable: true }));

  // Visible = nothing in the ancestor chain hides it.
  const visible = (el) => {
    for (let n = el; n && n !== document.body; n = n.parentElement) {
      const st = window.getComputedStyle(n);
      if (st.display === "none" || st.visibility === "hidden" || n.hasAttribute("hidden")) {
        return false;
      }
    }
    return true;
  };
  const items = () => Array.from(document.querySelectorAll("#list > li"));
  const shown = () => items().filter(visible);

  const add = (text) => {
    const input = $("#new-todo");
    input.value = text;
    input.dispatchEvent(new window.Event("input", { bubbles: true }));
    click($("#add"));
  };

  // ---- required structure ------------------------------------------------
  for (const sel of ["#new-todo", "#add", "#list", "#f-all", "#f-active", "#f-done"]) {
    check("missing " + sel, $(sel) !== null);
  }
  if (fails.length) {
    console.log("FAIL " + fails.join("; "));
    return 1;
  }

  // ---- adding ------------------------------------------------------------
  add("write tests");
  add("ship it");
  check("add did not create 2 items (got " + items().length + ")", items().length === 2);
  if (items().length !== 2) {
    console.log("FAIL " + fails.join("; "));
    return 1;
  }

  // ---- toggling ----------------------------------------------------------
  const toggle = items()[0].querySelector(".toggle");
  check("first item has no .toggle", toggle !== null);
  if (toggle) click(toggle);
  check("toggle did not put .done on the item", items()[0].classList.contains("done"));

  // ---- filtering (the bug this task exists for) --------------------------
  click($("#f-active"));
  check("Active filter should show 1 item, showed " + shown().length, shown().length === 1);
  check(
    "Active filter showed the completed item",
    shown().length === 1 && !shown()[0].classList.contains("done"),
  );

  click($("#f-done"));
  check("Done filter should show 1 item, showed " + shown().length, shown().length === 1);
  check(
    "Done filter showed the active item",
    shown().length === 1 && shown()[0].classList.contains("done"),
  );

  click($("#f-all"));
  check("All filter should show 2 items, showed " + shown().length, shown().length === 2);

  // ---- the filter must survive a mutation --------------------------------
  click($("#f-active"));
  add("third");
  check(
    "filter lost after adding while filtered (showed " + shown().length + ", want 2)",
    shown().length === 2,
  );

  // ---- deleting ----------------------------------------------------------
  click($("#f-all"));
  const before = items().length;
  const del = items()[0].querySelector(".delete");
  check("item has no .delete", del !== null);
  if (del) click(del);
  check(
    "delete removed " + (before - items().length) + " items, want 1",
    items().length === before - 1,
  );

  // ---- persistence -------------------------------------------------------
  const raw = window.localStorage.getItem("todos");
  check("nothing saved under localStorage key 'todos'", raw !== null);
  try {
    const saved = JSON.parse(raw || "null");
    check("localStorage 'todos' is not an array", Array.isArray(saved));
    check(
      "localStorage has " + (Array.isArray(saved) ? saved.length : "?") + " items, want 2",
      Array.isArray(saved) && saved.length === 2,
    );
  } catch (e) {
    check("localStorage 'todos' is not valid JSON", false);
  }

  // ---- escaping ----------------------------------------------------------
  let popped = false;
  window.alert = () => { popped = true; };
  add('<img src=x onerror="alert(1)">');
  check(
    "unescaped HTML injected into the list",
    !popped && document.querySelector("#list img") === null,
  );

  check("page script threw: " + scriptErrors[0], scriptErrors.length === 0);

  console.log(fails.length ? "FAIL " + fails.join("; ") : "ALL CHECKS PASSED");
  return fails.length ? 1 : 0;
}

main().then(
  (code) => process.exit(code),
  (e) => {
    console.log("FAIL harness error: " + (e && e.message));
    process.exit(1);
  },
);
