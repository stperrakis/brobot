"use strict";
// One email in a list: its text, a draft reply, and the user's choices.
const CLASSES = ["URGENT", "ACTION_REQUIRED", "REPLY_REQUIRED", "DEADLINE", "IMPORTANT",
  "INFORMATIONAL", "NEWSLETTER", "PROMOTIONAL", "SPAM_LIKE"];
const IMPORTANCE = ["low", "medium", "high"];
const IMPORTANCE_FROM = { you: "set by you", learned: "from your last choice for this sender",
  ai: "guessed by the AI" };
const DRAFT_POLL_MS = 5000;

// The text of emails is kept in this tab only, until logout.
const emailTexts = new Map();
const openEmails = new Set();
function forgetEmails() {
  emailTexts.clear();
  openEmails.clear();
}

function emailText(email) {
  const box = el("div", { className: "email-text", tabIndex: 0 });
  const show = (body) => box.replaceChildren(
    body.text || "This email has no readable text. Open it in Gmail.",
    body.shortened ? "\n\n[The rest is only in Gmail.]" : "",
    body.attachments.length ? `\n\nAttachments: ${body.attachments.join(", ")}` : "");
  const load = async () => {
    if (emailTexts.has(email.id)) return show(emailTexts.get(email.id));
    box.textContent = "Loading…";
    try {
      const body = await api(`/emails/${email.id}/body`);
      emailTexts.set(email.id, body);
      show(body);
    } catch (error) { box.textContent = `Could not load the email: ${error.message}`; }
  };
  return el("details", { open: openEmails.has(email.id), ontoggle: (event) => {
    if (!event.target.open) return openEmails.delete(email.id);
    openEmails.add(email.id);
    return load();
  } }, el("summary", {}, "Read the email"), box);
}

// Changes that are not saved yet, so that a refresh of the page does not lose them.
const draftEdits = new Map();

function draftText(draft, email, show) {
  const saved = draft.status === "SAVED";
  if (!draft.editable) draftEdits.delete(email.id);
  const area = el("textarea", { className: "draft-text", "aria-label": "Draft reply", maxLength: 10000,
    readOnly: !draft.editable,
    value: draftEdits.get(email.id) ?? draft.text });
  const save = button("Save changes", async () => {
    const text = area.value;
    const result = await api(`/emails/${email.id}/draft`, "PUT", { text });
    if (area.value === text) draftEdits.delete(email.id);
    toast(result.status === "SAVED" ? "Saved, also in your Gmail drafts." : "Saved.");
    show(result);
  }, "primary");
  const update = () => {
    const changed = area.value !== draft.text;
    if (changed) draftEdits.set(email.id, area.value);
    else draftEdits.delete(email.id);
    save.hidden = !changed || !area.value.trim();
    area.rows = Math.min(18, area.value.split("\n").length + 2);
  };
  area.addEventListener("input", update);
  update();
  return el("div", { className: "draft" },
    el("p", {}, el("b", {}, "Draft reply"), draft.to ? ` to ${draft.to}` : ""), area,
    el("p", { className: "muted" }, saved
      ? "Saved in your Gmail drafts. Check it, then send it from there."
      : "Not in Gmail yet: the assistant is in dry run or waits for the next check."),
    el("div", { className: "row actions" }, save,
      saved && el("a", { href: email.gmail_url, target: "_blank", rel: "noopener noreferrer" },
        "Open the conversation in Gmail"),
      navigator.clipboard && button("Copy", async () => {
        await navigator.clipboard.writeText(area.value);
        toast("Copied.");
      }, "quiet")));
}

// The button that asks for a draft, and the place where the draft appears.
function draftParts(email) {
  const box = el("div", {});
  const ask = button("Draft a response", async () => {
    const draft = await api(`/emails/${email.id}/draft`, "POST");
    draftEdits.delete(email.id);
    show(draft);
  });
  const poll = async () => {
    if (!box.isConnected || document.getElementById("app").hidden) return;
    try {
      if (!document.hidden) show(await api(`/emails/${email.id}/draft`));
      else setTimeout(poll, DRAFT_POLL_MS);
    } catch (error) {
      if (error.status !== 401) setTimeout(poll, DRAFT_POLL_MS);
    }
  };
  function show(draft) {
    const writing = draft?.status === "QUEUED";
    ask.hidden = writing;
    ask.textContent = draft ? "Write another draft" : "Draft a response";
    box.replaceChildren(...!draft ? []
      : writing ? [el("p", { className: "muted" }, "Writing a draft reply. This takes a few minutes on the Pi.")]
        : draft.text ? [draftText(draft, email, show)] : []);
    if (draft?.status === "FAILED") box.append(el("p", { className: "bad" }, draft.text
      ? "It could not be saved in Gmail." : "The AI could not write a draft for this email."));
    if (writing) setTimeout(poll, DRAFT_POLL_MS);
  }
  show(email.draft);
  return [ask, box];
}

function importanceBar(email) {
  const choose = (level) => async () => {
    const importance = email.importance_from === "you" && level === email.importance ? null : level;
    await api(`/emails/${email.id}/importance`, "PUT", { importance });
    toast(importance ? "Saved. New emails from this sender get the same importance."
      : "The AI decides again for this email.");
    await render();
  };
  return el("div", { className: "row importance", role: "group", "aria-label": "Importance" },
    el("span", { className: "muted" }, "Importance"),
    el("span", { className: "group" }, IMPORTANCE.map((level) => {
      const node = button(level, choose(level), level);
      node.dataset.key = `importance-${email.id}-${level}`;
      node.setAttribute("aria-pressed", level === email.importance);
      return node;
    })),
    el("span", { className: "muted" }, IMPORTANCE_FROM[email.importance_from]));
}

function emailItem(email) {
  const act = (path, method, body) => async () => {
    await api(`/emails/${email.id}/${path}`, method, body);
    await render();
  };
  const correct = el("select", { "aria-label": "Change classification", onchange: (event) =>
    act("classification", "PUT", { classification: event.target.value || null })()
      .catch((error) => toast(error.message)) },
    el("option", { value: "" }, `AI: ${label(email.ai_classification)}`),
    CLASSES.map((c) => el("option", { value: c,
      selected: email.corrected && c === email.classification }, label(c))));
  const [askForDraft, draft] = draftParts(email);
  const name = email.sender.replace(/<[^>]*>/g, "").replaceAll('"', "").trim() || email.sender;
  return el("article", { className: `item email ${email.is_unread ? "unread" : ""}` },
    el("span", { className: `avatar hue${colorOf(email.sender)}`, "aria-hidden": "true" },
      name.replace(/^[^\p{L}\p{N}]+/u, "").slice(0, 1).toUpperCase() || "?"),
    el("div", { className: "body" },
      el("div", { className: "row" },
        el("span", { className: "title grow" }, email.subject),
        el("time", { className: "muted" }, when(email.received_at))),
      el("p", { className: "muted", title: email.sender }, name),
      el("p", {}, email.summary),
      el("div", { className: "row tags" },
        el("span", { className: `tag ${email.classification}` }, label(email.classification)),
        email.academic && el("span", { className: "tag academic" }, "academic"),
        email.needs_review && !email.corrected && el("span", { className: "tag warn" }, "check this"),
        email.protected && el("span", { className: "tag" }, "protected")),
      importanceBar(email),
      emailText(email),
      draft,
      el("details", {}, el("summary", {}, "Why?"),
        el("p", {}, `${email.explanation} (topic: ${label(email.topic)})`),
        el("p", { className: "muted" }, `Confidence ${Math.round(email.confidence * 100)}% after checks; `
          + `${email.model} said ${Math.round(email.model_confidence * 100)}%.`),
        email.reasons.length
          ? el("div", {}, "Kept unread because:", el("ul", {}, email.reasons.map((r) => el("li", {}, r))))
          : el("p", {}, "Routine email: it may be marked as read.")),
      el("div", { className: "row actions" },
        askForDraft,
        el("a", { href: email.gmail_url, target: "_blank", rel: "noopener noreferrer" }, "Open in Gmail"),
        button(email.is_unread ? "Mark read" : "Mark unread",
          act("read", "POST", { read: email.is_unread }), "quiet"),
        button(email.academic ? "Not academic" : "Academic",
          act("academic", "PUT", { academic: !email.academic }), "quiet"),
        button(email.protected ? "Unprotect" : "Protect",
          act("protection", "PUT", { protected: !email.protected }), "quiet"),
        correct)));
}

const COLORS = 6;
const colorOf = (text) => [...text].reduce((sum, c) => (sum + c.codePointAt(0)) % COLORS, 0);
