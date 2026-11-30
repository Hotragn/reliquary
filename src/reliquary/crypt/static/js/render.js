/*
 * render.js: DOM building shared by Live_Mode and Export_Mode.
 *
 * It shows what view.py produced, verbatim: labels, badges, notes and counts
 * come from the data. It builds nodes with createElement and textContent only,
 * never HTML strings, and it has no restore logic and no overwrite option.
 * The DOM contract (ids, classes) is the comment block at the top of index.html.
 */
(function (global) {
  "use strict";

  var R = (global.Reliquary = global.Reliquary || {});

  // Fallback only, for exported data that lacks raise_control.note.
  var EXPORT_RAISE_NOTE =
    "Raise is disabled in this read-only export. " +
    "Use the reliquary CLI or MCP server on the machine that holds the Store.";

  // ---------------------------------------------------------------- helpers

  function byId(id) {
    return document.getElementById(id);
  }

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function clear(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function isObject(value) {
    return value !== null && typeof value === "object" && !Array.isArray(value);
  }

  function asList(value) {
    return Array.isArray(value) ? value : [];
  }

  function text(value, fallback) {
    if (typeof value === "string" && value !== "") return value;
    return fallback === undefined ? "not recorded" : fallback;
  }

  /* Class names come from view.py. Keep them to a safe character set anyway. */
  function safeClass(value) {
    return typeof value === "string" && /^[a-z0-9-]+$/.test(value) ? value : "";
  }

  function joinClass(base, extra) {
    var cleaned = safeClass(extra);
    return cleaned ? base + " " + cleaned : base;
  }

  /* Icons reference the sprite in index.html. The SVG namespace is read from
     the sprite element, so this file holds no URL. */
  function icon(iconId, extraClass) {
    var sprite = document.querySelector("svg.sprite");
    if (!sprite || typeof iconId !== "string" || !/^icon-[a-z-]+$/.test(iconId)) return null;
    var ns = sprite.namespaceURI;
    var svg = document.createElementNS(ns, "svg");
    svg.setAttribute("class", extraClass ? "icon " + extraClass : "icon");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("focusable", "false");
    var use = document.createElementNS(ns, "use");
    use.setAttribute("href", "#" + iconId);
    svg.appendChild(use);
    return svg;
  }

  function statusViewOf(summary) {
    if (isObject(summary.status_view)) return summary.status_view;
    if (isObject(summary.status)) return summary.status;
    var raw = typeof summary.status === "string" ? summary.status : "unknown";
    return { value: raw, label: raw, css_class: "", icon: "" };
  }

  function statusChip(sv) {
    var chip = el("span", joinClass("status-chip", sv.css_class));
    var mark = icon(sv.icon, "status-icon");
    if (mark) chip.appendChild(mark);
    chip.appendChild(el("span", "status-label", text(sv.label, "unknown")));
    return chip;
  }

  function metaItem(term, valueNode) {
    var item = el("div", "meta-item");
    item.appendChild(el("dt", null, term));
    var dd = el("dd");
    dd.appendChild(valueNode);
    item.appendChild(dd);
    return item;
  }

  function plainValue(value) {
    return document.createTextNode(text(value));
  }

  function patternList(ids) {
    var list = asList(ids);
    if (list.length === 0) return document.createTextNode("none recorded");
    var ul = el("ul", "pattern-ids plain-list");
    list.forEach(function (id) {
      ul.appendChild(el("li", "pattern-id", String(id)));
    });
    return ul;
  }

  function countItem(label, value) {
    var li = el("li", "count");
    li.appendChild(el("span", "count-label", label));
    li.appendChild(el("span", "count-value", typeof value === "number" ? value : "not recorded"));
    return li;
  }

  // ------------------------------------------------------------- list view

  function graveCard(summary) {
    var sv = statusViewOf(summary);
    var li = el("li", joinClass("grave", sv.css_class));
    li.setAttribute("data-event-id", text(summary.event_id, ""));
    li.setAttribute("data-status", text(summary.status, ""));

    var head = el("div", "grave-head");
    head.appendChild(statusChip(sv));
    var title = el("h3", "grave-title");
    var link = el("a", "grave-open", "Grave " + text(summary.event_id, ""));
    link.setAttribute("href", "#/grave/" + encodeURIComponent(text(summary.event_id, "")));
    title.appendChild(link);
    head.appendChild(title);
    li.appendChild(head);

    li.appendChild(el("code", "grave-command", text(summary.command)));

    var meta = el("dl", "grave-meta");
    meta.appendChild(metaItem("Created (UTC)", plainValue(summary.created_at)));
    meta.appendChild(metaItem("Pattern ids", patternList(summary.pattern_ids)));
    li.appendChild(meta);

    var counts = el("ul", "grave-counts plain-list");
    counts.appendChild(countItem("Candidates", summary.candidate_count));
    counts.appendChild(countItem("Captured files", summary.captured_count));
    counts.appendChild(countItem("Skipped files", summary.skipped_count));
    li.appendChild(counts);

    if (sv.candle_text) li.appendChild(el("p", "candle-text", sv.candle_text));
    return li;
  }

  function renderGraveList(listNode, graves) {
    clear(listNode);
    asList(graves).forEach(function (summary) {
      if (isObject(summary)) listNode.appendChild(graveCard(summary));
    });
  }

  /* Unreadable Manifest entries from the live list: {path, reason}. */
  function renderListErrors(wrap, listNode, errors) {
    clear(listNode);
    var items = asList(errors);
    items.forEach(function (entry) {
      var li = el("li", "unreadable");
      var e = isObject(entry) ? entry : {};
      li.appendChild(el("span", "unreadable-path", text(e.path, "unknown file")));
      li.appendChild(document.createTextNode(": "));
      li.appendChild(el("span", "unreadable-reason", text(e.reason, "unreadable")));
      listNode.appendChild(li);
    });
    wrap.hidden = items.length === 0;
  }

  /* Export mode: one entry per file that failed to load. */
  function renderLoadErrors(wrap, listNode, messages) {
    clear(listNode);
    messages.forEach(function (message) {
      listNode.appendChild(el("li", null, message));
    });
    wrap.hidden = messages.length === 0;
  }

  function renderExportBanner(banner, textNode, meta) {
    var m = isObject(meta) ? meta : {};
    var when = typeof m.export_time === "string" && m.export_time !== "" ? m.export_time + " (UTC)" : "unknown";
    var redaction;
    if (m.redacted === true) {
      redaction = "applied";
    } else if (m.redacted === false) {
      redaction = "not applied";
    } else {
      redaction = "unknown";
    }
    textNode.textContent =
      "Read-only export. Exported at: " + when + ". Redaction of workspace paths: " + redaction + ".";
    banner.hidden = false;
  }

  // ----------------------------------------------------------- detail view

  function fileItem() {
    return el("li", "file-item");
  }

  function badge(b) {
    var info = isObject(b) ? b : {};
    var span = el("span", joinClass("badge", info.css_class || "badge-not-restored"));
    span.setAttribute("role", "group");
    span.setAttribute("aria-label", text(info.accessible_name, "Verification result: " + text(info.text, "not restored")));
    var mark = icon(info.icon || "icon-not-restored");
    if (mark) span.appendChild(mark);
    span.appendChild(el("span", "badge-text", text(info.text, "not restored")));
    return span;
  }

  function badgeNote(b) {
    var info = isObject(b) ? b : {};
    return el("p", "badge-note", text(info.note, "SHA-256 verifies file bytes only"));
  }

  function renderStatusPanel(container, d) {
    clear(container);
    var sv = isObject(d.status) ? d.status : { value: "", label: "unknown", css_class: "", icon: "" };
    var notProtected = sv.value === "NOT_PROTECTED";
    var panel = el("div", joinClass("status-panel", sv.css_class));
    panel.appendChild(statusChip(sv));
    if (sv.candle_text) panel.appendChild(el("p", "candle-text", sv.candle_text));
    if (sv.notice) {
      panel.appendChild(
        notProtected ? el("div", "not-protected-notice", sv.notice) : el("p", "statement", sv.notice)
      );
    }
    var reasons = asList(d.status_reasons);
    if (reasons.length > 0) {
      var ul = el("ul", "reason-list");
      reasons.forEach(function (reason) {
        var r = isObject(reason) ? reason : {};
        var li = el("li", "reason-item");
        if (notProtected) {
          li.appendChild(el("span", "file-note", text(sv.label, "") + ": "));
        }
        li.appendChild(el("span", "reason-code", text(r.code, "unknown")));
        li.appendChild(el("span", "reason-message", text(r.message, "")));
        if (typeof r.detail === "string" && r.detail !== "") {
          li.appendChild(document.createTextNode(" "));
          li.appendChild(el("span", "file-meta", r.detail));
        }
        ul.appendChild(li);
      });
      panel.appendChild(ul);
    }
    container.appendChild(panel);
  }

  function renderMeta(dl, d) {
    clear(dl);
    var command = el("code", "mono", text(d.command));
    dl.appendChild(metaItem("Command", command));
    dl.appendChild(metaItem("Pattern ids", patternList(d.pattern_ids)));
    dl.appendChild(metaItem("Event id", plainValue(d.event_id)));
    dl.appendChild(metaItem("Created (UTC)", plainValue(d.created_at)));
    dl.appendChild(metaItem("Workspace", plainValue(d.workspace)));
    dl.appendChild(metaItem("Git root", plainValue(d.git_root)));
    dl.appendChild(metaItem("Effective working directory", plainValue(d.effective_cwd)));
  }

  function renderWarnings(box, warnings) {
    clear(box);
    var items = asList(warnings);
    if (items.length > 0) {
      var ul = el("ul", "plain-list");
      items.forEach(function (w) {
        ul.appendChild(el("li", "warning", "Warning: " + (typeof w === "string" ? w : JSON.stringify(w))));
      });
      box.appendChild(ul);
    }
    box.hidden = items.length === 0;
  }

  function renderCounts(dl, d) {
    clear(dl);
    [
      ["Candidates", d.candidate_count],
      ["Captured files", d.captured_count],
      ["Skipped files", d.skipped_count]
    ].forEach(function (pair) {
      var cell = el("div");
      cell.appendChild(el("dt", null, pair[0]));
      cell.appendChild(el("dd", null, typeof pair[1] === "number" ? pair[1] : "not recorded"));
      dl.appendChild(cell);
    });
  }

  function renderCaptured(listNode, files) {
    clear(listNode);
    asList(files).forEach(function (file) {
      var f = isObject(file) ? file : {};
      var li = fileItem();
      li.appendChild(el("code", "file-path", text(f.path)));
      li.appendChild(el("span", "file-meta", typeof f.size === "number" ? f.size + " bytes" : "size not recorded"));
      li.appendChild(el("code", "digest", "SHA-256 " + text(f.digest)));
      if (typeof f.stored_copy_label === "string") {
        li.appendChild(el("span", "file-note", f.stored_copy_label));
      }
      listNode.appendChild(li);
    });
  }

  function renderSkipped(listNode, emptyNode, files) {
    clear(listNode);
    var items = asList(files);
    items.forEach(function (file) {
      var f = isObject(file) ? file : {};
      var li = fileItem();
      li.appendChild(el("code", "file-path", text(f.path)));
      li.appendChild(el("span", "skip-label", text(f.plain_label, "")));
      li.appendChild(el("span", "file-meta", "Reason code: " + text(f.reason_code, "unknown")));
      listNode.appendChild(li);
    });
    emptyNode.hidden = items.length > 0;
  }

  function renderRecoverability(listNode, countNode, d) {
    clear(listNode);
    asList(d.recoverability).forEach(function (entry) {
      var e = isObject(entry) ? entry : {};
      var li = fileItem();
      li.appendChild(el("code", "file-path", text(e.path)));
      li.appendChild(el("span", joinClass("recover-label", e.css_class), text(e.label, "")));
      if (typeof e.outcome_reason === "string" && e.outcome_reason !== "") {
        li.appendChild(el("span", "outcome-reason", "Outcome reason: " + e.outcome_reason));
      }
      if (typeof e.reason_code === "string" && e.reason_code !== "") {
        var why = "Reason code: " + e.reason_code;
        if (typeof e.reason_label === "string" && e.reason_label !== "") why += " (" + e.reason_label + ")";
        li.appendChild(el("span", "file-note", why));
      }
      listNode.appendChild(li);
    });

    var old = listNode.parentNode.querySelector("[data-role='export-target-note']");
    if (old) old.parentNode.removeChild(old);
    if (typeof d.export_target_note === "string" && d.export_target_note !== "") {
      var note = el("p", "statement", d.export_target_note);
      note.setAttribute("data-role", "export-target-note");
      listNode.parentNode.insertBefore(note, countNode);
    }
    countNode.textContent = text(d.can_be_raised_text, "");
  }

  /* The Raise control: disabled in Export_Mode and when no captured file exists. */
  function renderRaiseControl(button, noteNode, d, isExport) {
    var control = isObject(d.raise_control) ? d.raise_control : {};
    var disabled = isExport || control.disabled === true;
    button.disabled = disabled;
    if (disabled) {
      button.setAttribute("aria-disabled", "true");
    } else {
      button.removeAttribute("aria-disabled");
    }
    var note = typeof control.note === "string" ? control.note : "";
    if (isExport && note === "") note = EXPORT_RAISE_NOTE;
    noteNode.textContent = note;
  }

  function restoreEntry(entry) {
    var e = isObject(entry) ? entry : {};
    var box = el("div", "restore-entry");
    box.appendChild(el("code", "file-path", text(e.path)));
    box.appendChild(el("span", "outcome", "Outcome: " + text(e.outcome, "unknown")));
    if (typeof e.outcome_reason === "string" && e.outcome_reason !== "") {
      box.appendChild(el("span", "outcome-reason", "Outcome reason: " + e.outcome_reason));
    }
    box.appendChild(badge(e.badge));
    box.appendChild(badgeNote(e.badge));
    return box;
  }

  function summaryText(summary) {
    if (!isObject(summary)) return "";
    var parts = [];
    Object.keys(summary).forEach(function (key) {
      if (typeof summary[key] === "number" && summary[key] > 0) parts.push(summary[key] + " " + key);
    });
    return parts.length ? "Summary: " + parts.join(", ") : "";
  }

  function renderRestoreRecords(container, emptyNode, d) {
    clear(container);
    var records = asList(d.restore_records);
    records.forEach(function (record) {
      var r = isObject(record) ? record : {};
      var box = el("div", "restore-record");
      box.appendChild(el("h4", null, "Restore at " + text(r.created_at) + " (UTC)"));
      box.appendChild(el("p", "file-meta", "Overwrite flag: " + String(r.overwrite)));
      var summary = summaryText(r.summary);
      if (summary) box.appendChild(el("p", "file-meta", summary));
      asList(r.entries).forEach(function (entry) {
        box.appendChild(restoreEntry(entry));
      });
      container.appendChild(box);
    });
    if (typeof d.restore_empty_text === "string" && d.restore_empty_text !== "") {
      emptyNode.textContent = d.restore_empty_text;
    }
    emptyNode.hidden = records.length > 0;
  }

  function renderDetailHeading(heading, d) {
    clear(heading);
    heading.appendChild(document.createTextNode("Grave " + text(d.event_id, "") + " "));
    heading.appendChild(el("span", "plain-term", "(destructive command)"));
  }

  /* Fill every container of the detail view. The Raise control is handled by
     renderRaiseControl so that the caller can keep its own focus and state. */
  function renderDetail(d) {
    renderDetailHeading(byId("detail-heading"), d);
    renderStatusPanel(byId("detail-status"), d);
    renderMeta(byId("detail-meta"), d);
    renderWarnings(byId("detail-warnings"), d.warnings);
    renderCounts(byId("detail-counts"), d);
    renderCaptured(byId("captured-list"), d.captured_files);
    renderSkipped(byId("skipped-list"), byId("skipped-empty"), d.skipped_files);
    renderRecoverability(byId("recoverability-list"), byId("can-raise-count"), d);
    renderRestoreRecords(byId("restore-records"), byId("restore-empty"), d);
    if (typeof d.ignored_files_statement === "string" && d.ignored_files_statement !== "") {
      byId("ignored-files-note").textContent = d.ignored_files_statement;
    }
  }

  // --------------------------------------------------------- raise dialog

  /* One li.raise-entry per preview entry. Returns [{entry, input}] so the
     caller can read the selection. Selection starts from default_selected. */
  function renderRaiseEntries(listNode, preview, onChange) {
    clear(listNode);
    var selected = {};
    asList(preview.default_selected).forEach(function (path) {
      if (typeof path === "string") selected[path] = true;
    });
    var rows = [];
    asList(preview.entries).forEach(function (entry, index) {
      var e = isObject(entry) ? entry : {};
      var path = text(e.path, "");
      var li = el("li", "raise-entry");
      li.setAttribute("data-path", path);

      var input = document.createElement("input");
      input.type = "checkbox";
      input.id = "raise-pick-" + index;
      input.checked = selected[path] === true;
      input.disabled = e.selectable === false;
      input.addEventListener("change", onChange);

      var label = el("label");
      label.setAttribute("for", input.id);
      label.appendChild(input);
      label.appendChild(el("code", "file-path", path));
      li.appendChild(label);

      li.appendChild(el("span", joinClass("recover-label", e.css_class), text(e.label, "")));
      var outcome = "Predicted outcome: " + text(e.outcome, "unknown");
      if (typeof e.outcome_reason === "string" && e.outcome_reason !== "") {
        outcome += ", reason: " + e.outcome_reason;
      }
      li.appendChild(el("span", "outcome-reason", outcome));
      if (typeof e.reason_code === "string" && e.reason_code !== "") {
        li.appendChild(el("span", "file-note", "Reason code: " + e.reason_code));
      }
      listNode.appendChild(li);
      rows.push({ entry: e, input: input });
    });
    return rows;
  }

  function renderRaiseWarnings(box, warnings) {
    clear(box);
    var items = asList(warnings);
    if (items.length > 0) {
      var ul = el("ul", "plain-list");
      items.forEach(function (w) {
        var t = isObject(w) ? w.text : w;
        ul.appendChild(el("li", "warning", text(t, "")));
      });
      box.appendChild(ul);
    }
    box.hidden = items.length === 0;
  }

  function renderRaiseResults(listNode, response) {
    clear(listNode);
    var entries = asList(response.entries);
    entries.forEach(function (entry) {
      var e = isObject(entry) ? entry : {};
      var li = el("li", "raise-result");
      li.appendChild(el("span", "file-path mono", text(e.path)));
      li.appendChild(el("span", "outcome", "Outcome: " + text(e.outcome, "unknown")));
      if (typeof e.outcome_reason === "string" && e.outcome_reason !== "") {
        li.appendChild(el("span", "outcome-reason", "Outcome reason: " + e.outcome_reason));
      }
      li.appendChild(badge(e.badge));
      li.appendChild(badgeNote(e.badge));
      listNode.appendChild(li);
    });
    if (typeof response.nothing_to_restore_text === "string" && response.nothing_to_restore_text !== "") {
      listNode.appendChild(el("li", "raise-result", response.nothing_to_restore_text));
    }
    listNode.hidden = listNode.childNodes.length === 0;
  }

  R.render = {
    byId: byId,
    el: el,
    clear: clear,
    statusChip: statusChip,
    graveCard: graveCard,
    renderGraveList: renderGraveList,
    renderListErrors: renderListErrors,
    renderLoadErrors: renderLoadErrors,
    renderExportBanner: renderExportBanner,
    renderDetail: renderDetail,
    renderRaiseControl: renderRaiseControl,
    renderRaiseEntries: renderRaiseEntries,
    renderRaiseWarnings: renderRaiseWarnings,
    renderRaiseResults: renderRaiseResults
  };
})(window);
