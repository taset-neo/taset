"use strict";
const el = (id) => document.getElementById(id);
const incoming = location.hash.slice(1);
if (/^[A-Za-z0-9_-]{40,}$/.test(incoming))
  sessionStorage.setItem("taset-owner-capability", incoming);
const authorization = (async () => {
  const cached = sessionStorage.getItem("taset-owner-capability");
  if (location.protocol !== "https:" || incoming.length > 40)
    return cached || "";
  const response = await fetch("/session");
  if (!response.ok) return "";
  return (await response.json()).capability;
})();
history.replaceState(null, "", location.pathname);
async function api(op, data = {}) {
  const res = await fetch("/api", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-Taset-Review": await authorization,
    },
    body: JSON.stringify({ ...data, op }),
  });
  if (!res.ok) {
    const failure = await res.json().catch(() => ({}));
    throw Error(
      failure.error || "Reopen the private review URL printed by Taset.",
    );
  }
  return res.json();
}
function node(tag, text, parent, cls) {
  const n = document.createElement(tag);
  n.textContent = text;
  if (cls) n.className = cls;
  parent.append(n);
  return n;
}
function button(parent, label, fn) {
  const b = node("button", label, parent);
  b.type = "button";
  b.onclick = async () => {
    b.disabled = true;
    try {
      await fn();
    } catch (e) {
      el("status").textContent = e.message;
    } finally {
      b.disabled = false;
    }
  };
  return b;
}
async function change(op, data) {
  const r = await api(op, data);
  await refresh();
  el("status").textContent = r.state || "Workspace updated.";
  return r;
}
async function detail(id) {
  const p = await api("show", { run: id }),
    d = el("detail");
  d.hidden = false;
  d.replaceChildren();
  node(
    "h3",
    p.operation === "publish_webdav"
      ? "Review external publication"
      : "Review file creation",
    d,
  );
  node("p", p.state, d);
  if (p.withdrawable)
    button(d, "Preview withdrawal", async () => {
      const undo = await change("withdraw", { run: id });
      await detail(undo.id);
    });
  if (p.remote_receipt && p.state === "applied")
    button(d, "Check remote withdrawal", async () => {
      const undo = await change("withdraw_remote", { run: id });
      await detail(undo.id);
    });
  if (p.state !== "ready") return;
  node(
    "p",
    (p.operation === "withdraw_file"
      ? "Move " + p.source + " to "
      : p.operation === "delete_webdav"
        ? "Delete "
        : "Create ") + p.target,
    d,
  );
  node(
    "p",
    "Expires " + new Date(p.expires * 1000).toLocaleString(),
    d,
    "meta",
  );
  node("pre", p.content, d);
  if (!["withdraw_file", "delete_webdav"].includes(p.operation))
    button(d, "Edit draft", () => {
      const label = node("label", "Draft content", d),
        area = node("textarea", "", label);
      area.rows = 10;
      area.value = p.content;
      button(d, "Save revised preview", async () => {
        await change("edit_preview", {
          run: id,
          digest: p.digest,
          content: area.value,
        });
        await detail(id);
      });
      for (const b of d.querySelectorAll("button"))
        if (b.textContent.startsWith("Approve")) b.disabled = true;
      area.focus();
    });
  button(
    d,
    p.operation === "publish_webdav"
      ? "Approve and publish externally"
      : ["withdraw_file", "delete_webdav"].includes(p.operation)
        ? "Approve withdrawal"
        : "Approve and create file",
    async () => {
      await change("approve", { run: id, digest: p.digest });
      await detail(id);
    },
  );
  button(d, "Cancel preview", async () => {
    await change("cancel", { run: id });
    await detail(id);
  });
  d.scrollIntoView();
}
async function preview(query, family = null) {
  const p = await change("preview", {
    query,
    destination: el("destination").value,
    family,
  });
  await detail(p.id);
}
async function refresh() {
  const state = await api("state");
  el("workspace").textContent =
    state.workspace + " · " + state.location + " workspace";
  if (state.destination && !el("destination").querySelector("[value=webdav]"))
    el("destination").add(new Option(state.destination, "webdav"));
  for (const id of ["inventory", "runs", "suggestions", "controls"])
    el(id).replaceChildren();
  for (const src of state.sources) {
    const box = node("div", "", el("inventory"), "entry");
    node("strong", src.name, box);
    node(
      "p",
      "Revision " +
        src.revision +
        " · " +
        (src.agent ? "Shared with agents" : "Private"),
      box,
      "meta",
    );
    button(box, src.agent ? "Revoke agent access" : "Share with agents", () =>
      change("grant", {
        source: src.id,
        revision: src.revision,
        audience: src.agent ? "private" : "agent",
      }),
    );
    button(box, "Delete source", () => {
      if (
        confirm(
          "Delete this source and invalidate its citations and pending previews?",
        )
      )
        return change("delete", { source: src.id });
    });
  }
  if (!state.runs.length) node("p", "No previews yet.", el("runs"));
  for (const run of state.runs) {
    button(
      el("runs"),
      new Date(run.created * 1000).toLocaleString() + " · " + run.state,
      () => detail(run.id),
    );
  }
  for (const s of state.suggestions) {
    const box = node("article", "", el("suggestions"));
    node("h3", "Prepare a recurring brief for “" + s.query + "”", box);
    node("p", s.proposal, box);
    node(
      "p",
      s.observed_days +
        " observed days across " +
        s.distinct_sources +
        " sources.",
      box,
    );
    for (const e of s.observations)
      button(box, e.day + " · View evidence", async () => {
        const hit = await api("evidence", { citation: e.citation });
        node("p", hit.text, box);
      });
    button(box, "Preview once", () => preview(s.query, s.family));
    button(box, "Dismiss for 30 days", () =>
      change("dismiss", { family: s.family }),
    );
  }
  button(
    el("controls"),
    state.learning === "on" ? "Pause quiet learning" : "Enable quiet learning",
    () => change("learning", { value: state.learning === "on" ? "off" : "on" }),
  );
  button(
    el("controls"),
    state.notices === "on"
      ? "Mute weekly suggestions"
      : "Show occasional suggestions",
    () => change("notices", { value: state.notices === "on" ? "off" : "on" }),
  );
  button(el("controls"), "Forget lookup history", () => {
    if (confirm("Forget all observed lookup habits?"))
      return change("learning", { value: "forget" });
  });
  button(
    el("controls"),
    state.capture === "on" ? "Pause imports" : "Resume imports",
    () => change("imports", { value: state.capture === "on" ? "off" : "on" }),
  );
}
el("search").onsubmit = async (e) => {
  e.preventDefault();
  try {
    const packet = await api("search", { query: e.target.query.value });
    const box = el("results");
    box.replaceChildren();
    if (!packet.items.length) node("p", "No matching evidence.", box);
    for (const hit of packet.items) {
      const a = node("article", "", box);
      node("strong", hit.source, a);
      node("p", hit.text, a);
      node(
        "p",
        hit.locator + " · revision " + hit.revision + " · " + hit.citation,
        a,
        "meta",
      );
      button(a, "Correct excerpt", async () => {
        const text = prompt(
          "Replace this excerpt for this workspace",
          hit.text,
        );
        if (text) {
          await change("correct", { citation: hit.citation, text });
          el("search").requestSubmit();
        }
      });
    }
  } catch (e) {
    el("status").textContent = e.message;
  }
};
el("preview").onclick = () =>
  preview(el("search").query.value).catch(
    (e) => (el("status").textContent = e.message),
  );
el("note").onsubmit = async (e) => {
  e.preventDefault();
  const f = e.target;
  try {
    await change("note", {
      name: f.elements.name.value,
      text: f.text.value,
      agent: f.agent.checked,
    });
    f.reset();
  } catch (e) {
    el("status").textContent = e.message;
  }
};
refresh().catch((e) => (el("status").textContent = e.message));

el("upload").onsubmit = async (e) => {
  e.preventDefault();
  const f = e.target,
    file = f.file.files[0];
  if (!file) return;
  const submit = f.querySelector("button");
  submit.disabled = true;
  try {
    if (file.size > 32 * 1024 * 1024)
      throw Error("Choose a file up to 32 MiB.");
    el("status").textContent = "Importing " + file.name + "…";
    const r = await fetch("/upload", {
      method: "POST",
      headers: {
        "X-Taset-Review": await authorization,
        "X-Filename": encodeURIComponent(file.name),
        "X-Agent-Grant": f.agent.checked ? "yes" : "no",
      },
      body: file,
    });
    const result = await r.json();
    if (!r.ok) throw Error(result.error || "Import failed");
    await refresh();
    f.reset();
    el("status").textContent = file.name + " · revision " + result.revision;
  } catch (err) {
    el("status").textContent = err.message;
  } finally {
    submit.disabled = false;
  }
};
async function checkNotices() {
  if (document.visibilityState !== "visible") return;
  try {
    const candidate = await api("notice");
    if (!candidate) return;
    const box = el("notice");
    box.hidden = false;
    box.replaceChildren();
    node("p", candidate.proposal, box);
    button(box, "Review suggestion", async () => {
      await refresh();
      el("review").scrollIntoView();
      box.hidden = true;
    });
    button(box, "Snooze 30 days", async () => {
      await change("dismiss", { family: candidate.family });
      box.hidden = true;
    });
  } catch {
    /* The owner can reopen a stopped workspace from the launcher. */
  }
}
setInterval(checkNotices, 60000);
document.addEventListener("visibilitychange", checkNotices);
checkNotices();
