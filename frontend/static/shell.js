// Shared helpers for the task pages (home, tasks). Each calls startShell("home"|"board"|"myboard").
const $ = (id) => document.getElementById(id);

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

async function api(path, options = {}) {
  if (options.json !== undefined) {
    options = { ...options, headers: { "Content-Type": "application/json" }, body: JSON.stringify(options.json) };
  }
  const response = await fetch(path, options);
  if (response.status === 401) { location.href = "/login"; throw new Error("Please sign in"); }
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.detail || `Request failed (${response.status})`);
  return body;
}

function showMessage(text, ok = false) {
  const box = $("message");
  if (!box) return;
  box.textContent = text || "";
  box.classList.toggle("ok", ok);
}

// The server stores UTC without a zone marker.
function when(value) {
  const date = value ? new Date(/[zZ]|[+-]\d\d:\d\d$/.test(value) ? value : value + "Z") : null;
  return date && !isNaN(date) ? date.toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) : "";
}

// Sidebar + top bar come from sidebar.js (shared with the invoice pages).
function startShell(current) {
  return AppSidebar.start(current);
}

// One task card. `opts.users` (for leaders' Assign menu) and `opts.onChange` (reload) are required.
function taskCard(task, me, opts) {
  const owned = task.owner_id !== null;
  const mine = task.owner_id === me.id;
  const leader = me.leads;
  const readOnly = opts.readOnly || me.access.tasks !== "write";
  const card = el("article", { className: `task ${owned ? "owned" : "open"}${task.done_at ? " done" : ""}` });

  const act = async (button, call, okText) => {
    if (button) button.disabled = true;
    try {
      await call();
      showMessage(okText, true);
      await opts.onChange();
    } catch (error) {
      showMessage(error.message);
      if (button) button.disabled = false;
    }
  };

  const state = owned
    ? el("span", { className: "state" }, task.done_at ? "✓ Done by" : "Owned by",
        el("a", { href: `/tasks/board/${task.owner_id}`, textContent: `→ ${task.owner_name}`, title: `Open ${task.owner_name}'s board` }))
    : el("span", { className: "state", textContent: "● Unassigned" });

  const info = el("div", {},
    el("div", { className: "title", textContent: task.title }),
    task.notes ? el("div", { className: "notes", textContent: task.notes }) : null,
    el("div", { className: "meta" }, state, " · added by ", task.created_by, ", ", when(task.created_at),
      task.assigned_by ? ` · assigned by ${task.assigned_by}` : "",
      task.done_at ? ` · done ${when(task.done_at)}` : ""));

  const actions = el("div", { className: "actions" });
  if (!owned && !readOnly) {
    const take = el("button", { className: "btn primary small", type: "button", textContent: "Take it" });
    take.addEventListener("click", () => act(take, () => api(`/api/tasks/${task.id}/take`, { method: "POST" }),
      `"${task.title}" is on your board now.`));
    actions.append(take);
  }
  if ((mine || (leader && owned)) && !readOnly) {
    const box = el("input", { type: "checkbox", checked: Boolean(task.done_at) });
    box.addEventListener("change", () => act(null, () => api(`/api/tasks/${task.id}/done`, { method: "POST", json: { done: box.checked } }),
      box.checked ? `Marked "${task.title}" done.` : `"${task.title}" is open again.`));
    actions.append(el("label", { className: "check" }, box, "Done"));
    const back = el("button", { className: "btn small", type: "button", textContent: mine ? "Give back" : "Unassign" });
    back.addEventListener("click", () => act(back, () => api(`/api/tasks/${task.id}/release`, { method: "POST" }),
      `"${task.title}" is back on the board, unassigned.`));
    actions.append(back);
  }
  if (leader && !readOnly) {
    const pick = el("select", { ariaLabel: `Assign "${task.title}" to` },
      el("option", { value: "", textContent: owned ? "Reassign to…" : "Assign to…" }),
      ...opts.users.filter((u) => u.can_take_tasks && u.id !== task.owner_id).map((u) => el("option", { value: u.id, textContent: u.display_name })));
    pick.addEventListener("change", () => {
      if (!pick.value) return;
      const name = pick.selectedOptions[0].textContent;
      act(pick, () => api(`/api/tasks/${task.id}/assign`, { method: "POST", json: { owner_id: Number(pick.value) } }),
        `Assigned "${task.title}" to ${name}.`);
    });
    actions.append(pick);
  }
  const canDelete = leader || (task.created_by_id === me.id && !owned);
  if (canDelete && !readOnly) {
    const del = el("button", { className: "btn small danger", type: "button", textContent: "Delete" });
    del.addEventListener("click", () => {
      if (confirm(`Delete "${task.title}"?`)) act(del, () => api(`/api/tasks/${task.id}`, { method: "DELETE" }), `Deleted "${task.title}".`);
    });
    actions.append(del);
  }
  card.append(info, actions);
  return card;
}
