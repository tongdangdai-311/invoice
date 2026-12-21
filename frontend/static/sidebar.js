// The app's left sidebar and top bar. Self-contained (no globals except AppSidebar) so it
// can sit on any page. Pages call AppSidebar.start("<current key>") and get the signed-in user.
window.AppSidebar = (() => {
  const make = (tag, props = {}, ...children) => {
    const node = Object.assign(document.createElement(tag), props);
    node.append(...children);
    return node;
  };

  async function me() {
    const response = await fetch("/api/me");
    if (response.status === 401) { location.href = "/login"; throw new Error("Please sign in"); }
    if (!response.ok) throw new Error(`Could not load your account (${response.status})`);
    return response.json();
  }

  // Pages without their own sidebar link highlight their parent: personal boards -> Task board;
  // Paid invoices and Import log (reached from the invoice page's buttons) -> Supplier invoices.
  const PARENT = { myboard: "board", paid: "invoices", log: "invoices" };

  function sidebar(user, current) {
    current = PARENT[current] || current;
    const link = (href, text, key) => {
      const a = make("a", { href, textContent: text });
      if (key === current) a.setAttribute("aria-current", "page");
      return a;
    };
    // Pages hidden from this account are left out (the server refuses them too).
    const group = (page, title, ...links) => user.access[page] === "hidden" ? []
      : [make("div", { className: "nav-group" }, title, user.access[page] === "read" ? " · view only" : ""), ...links];
    const nav = make("nav", { className: "nav" },
      ...group("tasks", "Tasks", link("/", "My to-do", "home"), link("/tasks", "Task board", "board")),
      ...group("invoices", "Invoices", link("/fw-webb", "Supplier invoices", "invoices")),
      ...group("tracking", "Coming soon",
        make("span", {}, "Camera work tracking", make("small", { className: "soon", textContent: "Soon" }))),
      ...(user.role === "admin" ? [make("div", { className: "nav-group", textContent: "Admin" }), link("/admin", "Accounts", "admin")] : []));
    nav.setAttribute("aria-label", "App");
    document.getElementById("side").replaceChildren(
      make("a", { className: "brand", href: "/" }, make("span", { className: "mark" }), "Workspace"), nav);
  }

  function topBar(user) {
    const menu = make("button", { className: "menu-btn", type: "button", textContent: "☰ Menu" });
    menu.addEventListener("click", () => document.getElementById("side").classList.toggle("open"));
    document.getElementById("top").replaceChildren(menu,
      make("span", { className: "top-user" }, "Signed in as ", make("strong", { textContent: user.display_name }),
        make("span", { className: "role", textContent: user.role })),
      make("form", { method: "post", action: "/logout" },
        make("button", { className: "signout", type: "submit", textContent: "Sign out" })));
  }

  async function start(current) {
    const user = await me();
    sidebar(user, current);
    topBar(user);
    return user;
  }

  return { start };
})();
