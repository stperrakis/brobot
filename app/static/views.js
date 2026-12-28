"use strict";
const WEEK = 7;
const inbox = { classification: "", q: "", page: 1, review: false, academic: false };

function spamItem(item) {
  return el("div", { className: "item" },
    el("div", { className: "row" }, el("span", { className: "title grow" }, item.subject),
      el("span", { className: "tag warn" },
        item.verdict === "LIKELY_OK" ? "probably real" : "check with care")),
    el("p", { className: "muted" }, `${item.sender} · ${when(item.received_at)}`),
    el("p", {}, item.reason),
    el("div", { className: "row actions" },
      el("a", { href: item.gmail_url, target: "_blank", rel: "noopener noreferrer" }, "Open in Gmail"),
      button("It is spam", async () => {
        await api(`/spam/${item.id}/dismiss`, "PUT");
        await render();
      })));
}

async function overviewView() {
  const start = today();
  const [data, range, spam, clocks] = await Promise.all([api("/overview"),
    loadRange(start, addDays(start, WEEK)), api("/spam"), api("/clocks")]);
  const stat = (name, value, state = "") => el("div", { className: `stat ${state}` },
    el("b", {}, String(value)), el("span", {}, name));
  const google = !data.google_connected ? "Not connected"
    : data.google_can_write ? "Connected" : "Connected, read-only";
  const section = (title, count, items, nothing) => el("section", {},
    el("h2", {}, title, count > 0 && el("span", { className: "count" }, String(count))),
    items.length ? items : empty(nothing));
  // An urgent email is in both lists. Showing it once is enough.
  const important = data.important.filter((email) => !data.action.some((a) => a.id === email.id));
  return [
    data.last_error && el("p", { className: "notice bad" }, `Last sync had a problem: ${data.last_error}`),
    el("div", { className: "columns" },
      el("div", {},
        el("div", { className: "stats" },
          stat("need action", data.action.length, data.action.length ? "hot" : ""),
          stat("important", important.length),
          stat("maybe not spam", spam.items.length),
          stat("emails processed", data.processed),
          data.failed > 0 && stat("failed, Sync now retries", data.failed, "hot")),
        section("Needs action", data.action.length, data.action.map(emailItem), "Nothing needs action."),
        section("Important and unread", important.length, important.map(emailItem),
          "Nothing important is unread."),
        section("Maybe not spam", spam.items.length, spam.items.map(spamItem), ""),
        el("p", { className: "muted" }, `${spam.checked} emails in the Spam folder checked. `
          + (spam.items.length ? "To rescue one, open it in Gmail and choose “Not spam”."
            : "None looks like a real email."))),
      el("aside", {},
        clockCard(clocks),
        el("div", { className: "card" }, el("h2", {}, "Next 7 days"),
          agenda(range.items, start, WEEK), el("a", { href: "#calendar" }, "Open calendar")),
        el("div", { className: "card muted" }, el("h2", {}, "System"),
          el("p", { className: data.ollama.ok ? "" : "bad" }, `AI model: ${data.ollama.text}`),
          el("p", { className: data.google_connected ? "" : "bad" }, `Google: ${google}`),
          el("p", {}, `Last successful sync: ${when(data.last_success)}`)))),
  ];
}

async function inboxView() {
  const query = new URLSearchParams({ q: inbox.q, page: inbox.page, review: inbox.review,
    academic: inbox.academic });
  if (inbox.classification) query.set("classification", inbox.classification);
  const data = await api(`/emails?${query}`);
  const change = (values) => { Object.assign(inbox, { page: 1 }, values); return render(); };
  return [
    el("form", { className: "row actions", onsubmit: (event) => {
      event.preventDefault();
      change({ q: event.target.elements.q.value });
    } },
      el("input", { name: "q", type: "search", className: "grow", value: inbox.q,
        placeholder: "Search subject, sender, summary", "aria-label": "Search" }),
      el("select", { "aria-label": "Classification",
        onchange: (event) => change({ classification: event.target.value }) },
        el("option", { value: "" }, "All classes"),
        CLASSES.map((c) => el("option", { value: c, selected: c === inbox.classification }, label(c)))),
      el("label", {}, el("input", { type: "checkbox", checked: inbox.review,
        onchange: (event) => change({ review: event.target.checked }) }), " To check"),
      el("label", {}, el("input", { type: "checkbox", checked: inbox.academic,
        onchange: (event) => change({ academic: event.target.checked }) }), " Academic"),
      el("button", {}, "Search")),
    el("p", { className: "muted" }, `${data.total} emails`),
    ...data.items.map(emailItem),
    data.pages > 1 && el("div", { className: "row" },
      inbox.page > 1 && button("Previous", () => change({ page: inbox.page - 1 })),
      el("span", {}, `Page ${data.page} of ${data.pages}`),
      inbox.page < data.pages && button("Next", () => change({ page: inbox.page + 1 }))),
  ];
}

const REPEATS = { "": "Does not repeat", "RRULE:FREQ=DAILY": "Every day", "RRULE:FREQ=WEEKLY": "Every week",
  "RRULE:FREQ=MONTHLY": "Every month", "RRULE:FREQ=YEARLY": "Every year" };

function eventForm(title, event, save, isProposal) {
  const field = (name, text, props) => el("label", {}, text, el("input", { name, ...props }));
  const build = (allDay, start, end) => {
    const type = allDay ? "date" : "datetime-local";
    return [field("start", "Start", { type, value: start, required: true }),
      field("end", "End", { type, value: end, required: true })];
  };
  const times = el("div", { className: "row" }, build(event.all_day, event.start, event.end));
  const known = event.recurrence && !(event.recurrence in REPEATS)
    ? { ...REPEATS, [event.recurrence]: event.recurrence } : REPEATS;
  openDialog(title, el("form", { className: "fields", onsubmit: async (submit) => {
    submit.preventDefault();
    const data = Object.fromEntries(new FormData(submit.target));
    delete data.all_day;
    if (isProposal) data.reminder_minutes = data.reminder_minutes === "" ? null : Number(data.reminder_minutes);
    try { await save(data); closeDialog(); await render(); } catch (error) { toast(error.message); }
  } },
    field("title", "Title", { value: event.title, required: true, maxLength: 300 }),
    el("label", { className: "check" }, el("input", { type: "checkbox", name: "all_day",
      checked: event.all_day, onchange: (change) => {
        const [start, end] = [...times.querySelectorAll("input")].map((i) => i.value.slice(0, 10));
        const allDay = change.target.checked;
        times.replaceChildren(...build(allDay, allDay ? start : `${start}T09:00`,
          allDay ? end : `${end}T10:00`));
      } }), "All day"),
    times,
    field("location", "Location", { value: event.location ?? "" }),
    isProposal && el("label", {}, "Repeat", el("select", { name: "recurrence" },
      Object.entries(known).map(([value, text]) =>
        el("option", { value, selected: value === (event.recurrence ?? "") }, text)))),
    isProposal && field("reminder_minutes", "Reminder, minutes before (empty: calendar default)",
      { type: "number", min: 0, max: 40320, value: event.reminder_minutes ?? "" }),
    el("div", { className: "row" }, el("button", { className: "primary" }, "Save"),
      button("Cancel", closeDialog))));
}

async function approve(proposal, allowConflicts = false) {
  try {
    const result = await api(`/calendar/proposals/${proposal.id}/approve`, "POST",
      { allow_conflicts: allowConflicts });
    toast(result.status === "CREATED" ? "Added to Google Calendar."
      : "Approved. Dry run: nothing was added to Google Calendar.");
    await render();
  } catch (error) {
    if (!error.detail?.conflicts) throw error;
    // Wait for the current button to finish before opening the dialog.
    setTimeout(() => confirmDialog("This overlaps other events", error.detail.conflicts.join(", "),
      [["Add anyway", () => approve(proposal, true), "primary"]]));
  }
}

function proposalItem(proposal) {
  return el("div", { className: "item" },
    el("div", { className: "row" }, el("b", { className: "grow" }, proposal.title),
      proposal.status === "APPROVED" && el("span", { className: "tag" }, "approved in dry run")),
    el("p", {}, localWhen(proposal), proposal.location ? ` · ${proposal.location}` : ""),
    proposal.recurrence && el("p", { className: "muted" },
      REPEATS[proposal.recurrence] ?? proposal.recurrence),
    proposal.participants.length > 0 && el("p", { className: "muted" },
      `Participants: ${proposal.participants.join(", ")}`),
    proposal.email_subject && el("p", { className: "muted" }, `From email: ${proposal.email_subject}`),
    proposal.conflicts.length > 0 && el("p", { className: "warn" },
      `Overlaps: ${proposal.conflicts.join(", ")}`),
    el("div", { className: "row actions" },
      button("Approve", () => approve(proposal), "primary"),
      button("Edit", () => eventForm("Edit proposal", proposal,
        (data) => api(`/calendar/proposals/${proposal.id}`, "PATCH", data), true)),
      button("Reject", async () => {
        await api(`/calendar/proposals/${proposal.id}/reject`, "POST");
        await render();
      })));
}

function eventItem(event) {
  const path = `/calendar/events/${encodeURIComponent(event.id)}`;
  const remove = (series) => async () => {
    await api(`${path}?confirm=true&whole_series=${series}`, "DELETE");
    toast("Event deleted.");
    await render();
  };
  return el("div", { className: "item" },
    el("b", {}, event.title),
    el("p", {}, localWhen(event), event.location ? ` · ${event.location}` : "",
      event.recurring ? " · repeats" : ""),
    event.conflicts.length > 0 && el("p", { className: "warn" }, `Overlaps: ${event.conflicts.join(", ")}`),
    el("div", { className: "row actions" },
      event.link?.startsWith("https://") && el("a", { href: event.link, target: "_blank",
        rel: "noopener noreferrer" }, "Open in Google Calendar"),
      event.editable && button("Edit", () => eventForm(event.recurring ? "Edit this occurrence" : "Edit event", event,
        (data) => api(path, "PATCH", data), false)),
      event.editable && button("Delete", () => confirmDialog("Delete this event?", `${event.title}, ${localWhen(event)}`, [
        [event.recurring ? "Delete this occurrence" : "Delete event", remove(false), "danger"],
        ...(event.recurring ? [["Delete the whole series", remove(true), "danger"]] : [])]), "danger")));
}

async function activityView() {
  const rows = await api("/audit");
  return [el("h2", {}, "Recent activity"), ...rows.map((row) => el("div", { className: "item" },
    el("div", { className: "row" }, el("span", { className: "grow" }, `${row.actor}: ${label(row.action)}`),
      row.dry_run && el("span", { className: "tag" }, "dry run"),
      el("span", { className: "muted" }, when(row.at))),
    el("p", { className: "muted" }, row.target, " ", JSON.stringify(row.detail))))];
}

function trainingCard(data) {
  const link = (name, text) => el("a", { href: `/api/training/${name}.jsonl`, download: `${name}.jsonl` }, text);
  return el("div", { className: "card training" }, el("h3", {}, "Your training data"),
    el("p", {}, `${data.collected} examples collected on the Pi. Ready for training, because you `
      + `corrected or confirmed them: ${data.sorting} for sorting emails, ${data.replies} for writing replies.`),
    el("p", { className: "warn" }, "These files contain private emails, also from other people. "
      + "Copy them only to a computer that you trust."),
    el("div", { className: "row actions" }, link("sorting", "Download sorting"),
      link("replies", "Download replies"), link("actions", `Download your ${data.actions} actions`),
      data.collected > 0 && button("Remove examples", () => setTimeout(() => confirmDialog(
        "Remove all collected examples?", "This cannot be undone. Your emails and settings stay.",
        [["Remove", async () => { await api("/training", "DELETE"); await render(); }, "danger"]])), "quiet")));
}

async function settingsView() {
  const [settings, overview, training, google] = await Promise.all([api("/settings"),
    api("/overview"), api("/training"), api("/google")]);
  const check = (name, text) => el("label", { className: "check" },
    el("input", { type: "checkbox", name, checked: settings[name] }), text);
  const number = (name, text, props) => el("label", {}, text,
    el("input", { type: "number", name, value: settings[name], required: true, ...props }));
  const text = (name, title, props) => el("label", {}, title,
    el("input", { name, value: settings[name], ...props }));
  const lines = (name, text) => el("label", {}, text,
    el("textarea", { name, rows: 3, value: settings[name].join("\n") }));
  const models = [...new Set([settings.ollama_model, ...overview.ollama.models])];
  return [el("h2", {}, "Settings"), googleCard(google), el("form", { className: "fields card", onsubmit: async (event) => {
    event.preventDefault();
    const form = event.target.elements;
    const read = (name, value) => Array.isArray(value)
      ? form[name].value.split("\n").map((l) => l.trim()).filter(Boolean)
      : typeof value === "boolean" ? form[name].checked
        : typeof value === "number" ? Number(form[name].value) : form[name].value;
    try {
      // Only what was changed here: an email may have changed other settings meanwhile.
      const changed = Object.entries(settings).map(([name, value]) => [name, read(name, value)])
        .filter(([name, value]) => JSON.stringify(value) !== JSON.stringify(settings[name]));
      const latest = await api("/settings");
      await api("/settings", "PUT", { ...latest, ...Object.fromEntries(changed) });
      toast("Settings saved.");
      await Promise.all([render(), refreshStatus()]);
    } catch (error) { toast(error.message); }
  } },
    el("h3", {}, "This page"),
    text("assistant_name", "Name of the assistant", { required: true, maxLength: 30 }),
    text("page_signature", "Your signature, at the bottom of every page (empty for none)",
      { maxLength: 100 }),
    el("h3", {}, "Checking emails"),
    check("monitoring_enabled", "Check Gmail automatically"),
    number("interval_minutes", "Minutes between checks", { min: 5, max: 1440 }),
    check("auto_mark_read", "Mark routine emails as read automatically"),
    number("confidence_threshold", "Confidence needed to mark as read (0.80 to 1)",
      { min: 0.8, max: 1, step: 0.01 }),
    el("label", {}, "Ollama model", el("select", { name: "ollama_model" },
      models.map((m) => el("option", { value: m, selected: m === settings.ollama_model }, m)))),
    el("h3", {}, "Replies"),
    check("auto_drafts", "Write a draft reply when a real person needs an answer to something important"),
    el("p", { className: "muted" }, "Drafts are never sent. You check and send them in Gmail."),
    el("h3", {}, "Your taste"),
    el("label", {}, "What matters to you (the AI reads this with every email, so keep it short)",
      el("textarea", { name: "about_me", rows: 4, maxLength: 500, value: settings.about_me,
        placeholder: "Example: Emails from my lab matter most. I never care about sales." })),
    el("p", { className: "muted" }, "The assistant also learns when you change an email's class: "
      + "once for newsletters and shops, twice for a person."),
    lines("academic_senders", "Academic senders: always academic and important (one address or domain per line)"),
    el("h3", {}, "Protection"),
    check("check_spam", "Look for real emails in the Spam folder"),
    lines("protected_senders", "Protected senders: never change their emails (one address or domain per line)"),
    lines("extra_keywords", "Always keep unread if the email contains (one word or phrase per line)"),
    el("h3", {}, "By email"),
    check("remote_commands", "Follow instructions that I email to myself without a subject"),
    check("email_reports", "Put a report in my inbox when something needs attention or is new in my calendar"),
    !overview.google_can_report && el("p", { className: "warn" },
      "Reports need one more permission. Choose it under “Google account” above and connect again."),
    el("h3", {}, "Notifications"),
    check("notify_urgent", "Notify me about urgent emails"),
    check("notify_deadlines", "Notify me about close deadlines"),
    number("deadline_notice_hours", "Hours before a deadline", { min: 1, max: 720 }),
    check("notify_proposals", "Notify me about events to review"),
    "Notification" in window && Notification.permission === "default" &&
      button("Allow browser notifications", () => Notification.requestPermission()),
    el("h3", {}, "Training data"),
    check("collect_training", "Collect examples to fine-tune a model later"),
    el("button", { className: "primary" }, "Save")), trainingCard(training)];
}
