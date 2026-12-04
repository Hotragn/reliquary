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

  /* Glossary key of a Status value, from the key table that view.py sends with the glossary.
     Without the table there is no key, so no control is built. */
  var statusKeys = {};

  function termKeyOfStatus(value) {
    return typeof value === "string" && typeof statusKeys[value] === "string" ? statusKeys[value] : "";
  }

  /* A Term_Control for a Glossary_Term shown as run-time text, or plain text when the page has no
     Glossary or the key is unknown (Requirement 27.4, 27.37). */
  function termNode(key, label) {
    if (R.terms && typeof key === "string" && key !== "") return R.terms.control(key, label);
    return document.createTextNode(label);
  }

  /* A term in a heading, a figure or a chip: gloss only, never a control (Requirement 28.7). */
  function glossNode(key, label) {
    if (R.terms && typeof key === "string" && key !== "") return R.terms.gloss(key, label);
    return document.createTextNode(label);
  }

  /* A term is a control only at its first occurrence in a section (Requirement 28.6). The list of
     Graves, the open Grave and the Raise dialog are each one section: a render of the section
     starts a new set. */
  var seenTerms = { list: {}, detail: {}, dialog: {} };

  function resetSeen(scope) {
    seenTerms[scope] = {};
  }

  function wrapTerm(scope, node, word, key) {
    if (!R.terms || !node || seenTerms[scope][key] === true) return;
    if (R.terms.wrapWord(node, word, key)) seenTerms[scope][key] = true;
  }

  function statusChip(sv) {
    var chip = el("span", joinClass("status-chip", sv.css_class));
    var mark = icon(sv.icon, "status-icon");
    if (mark) chip.appendChild(mark);
    var label = el("span", "status-label");
    label.appendChild(glossNode(termKeyOfStatus(sv.value), text(sv.label, "unknown")));
    chip.appendChild(label);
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

  /* Every timestamp goes through time.js: local time with the zone, the raw
     UTC value in datetime and title, and a hidden sentence for screen readers. */
  function timeValue(raw) {
    return R.time.element(raw, "not recorded");
  }

  /* "Outcome reason: plain words (code)". The plain words come from view.py,
     so a reason is never shown as a raw code only. Old data without a label
     shows the code. Returns null when there is no reason. */
  function outcomeReasonNode(code, label, className) {
    if (typeof code !== "string" || code === "") return null;
    var shown = typeof label === "string" && label !== "" ? label + " (" + code + ")" : code;
    return el("span", className || "outcome-reason", "Outcome reason: " + shown);
  }

  /* The epitaph line comes from view.py. Nothing is invented here. */
  function epitaphNode(value, tag) {
    if (typeof value !== "string" || value === "") return null;
    return el(tag || "p", "epitaph", value);
  }

  /* Decorative candle. Its flame state follows the Status class of the parent
     (status-protected, status-partial, status-not-protected,
     status-nothing-at-risk) in the style sheet. The same state is also stated
     as text by the candle_text line, so this element carries no information. */
  function candle() {
    var wrap = el("span", "grave-candle");
    wrap.setAttribute("aria-hidden", "true");
    wrap.appendChild(el("span", "candle-smoke"));
    wrap.appendChild(el("span", "candle-flame"));
    wrap.appendChild(el("span", "candle-wick"));
    wrap.appendChild(el("span", "candle-wax"));
    return wrap;
  }

  /* Decorative weeds and fog at the foot of a stone. Both sit in the gap under the stone,
     are hidden from assistive technology and hold no text. */
  function decoration(className) {
    var node = el("span", className);
    node.setAttribute("aria-hidden", "true");
    return node;
  }

  /* Height variation of the headstones: a small hash (FNV-1a) of the Event_Id picks one of five
     classes, stone-h1 to stone-h5, so the yard looks the same on every load. */
  var STONE_HEIGHTS = 5;

  function stoneHeightClass(eventId) {
    var source = String(eventId === undefined || eventId === null ? "" : eventId);
    var hash = 2166136261;
    for (var i = 0; i < source.length; i += 1) {
      hash ^= source.charCodeAt(i);
      hash = Math.imul(hash, 16777619) >>> 0;
    }
    return "stone-h" + ((hash % STONE_HEIGHTS) + 1);
  }

  /* The short command is the engraving. Data without it (an older export) shows the command. */
  function shortCommandOf(record) {
    if (typeof record.short_command === "string" && record.short_command !== "") return record.short_command;
    return text(record.command);
  }

  /* The four figures of the plaque, shown as real text exactly as view.py wrote them. The NOT
     PROTECTED figure gets the alarm look only when its number is above zero. */
  var FIGURE_KEYS = ["commands", "files", "raised", "not-protected"];

  function figureItem(value, index, alarm) {
    var li = el("li", "hero-figure" + (index === 3 ? (alarm ? " fig-alarm" : " fig-calm") : ""));
    li.setAttribute("data-figure", FIGURE_KEYS[index]);
    var parts = /^(\d+) (.+)$/.exec(value);
    if (parts) {
      li.appendChild(el("span", "fig-num", parts[1]));
      li.appendChild(document.createTextNode(" "));
      li.appendChild(el("span", "fig-label", parts[2]));
    } else {
      li.appendChild(el("span", "fig-label", value));
    }
    if (index === 3 && R.terms) R.terms.annotate(li.querySelector(".fig-label"), termKeyOfStatus("NOT_PROTECTED"));
    return li;
  }

  function renderHero(section, hero) {
    var list = byId("hero-figures");
    if (!section || !list) return;
    clear(list);
    var texts = isObject(hero) ? asList(hero.hero_text) : [];
    var ok =
      texts.length === FIGURE_KEYS.length &&
      texts.every(function (t) {
        return typeof t === "string" && t !== "";
      });
    if (!ok) {
      section.hidden = true; // no figures, nothing is invented
      return;
    }
    var alarm = typeof hero.not_protected === "number" && hero.not_protected > 0;
    texts.forEach(function (value, index) {
      list.appendChild(figureItem(value, index, alarm));
    });
    section.hidden = false;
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
    var id = text(summary.event_id, "");
    var li = el("li", joinClass("grave", sv.css_class) + " " + stoneHeightClass(id));
    li.setAttribute("data-event-id", id);
    li.setAttribute("data-status", text(summary.status, ""));

    li.appendChild(candle());
    if (sv.value === "NOT_PROTECTED") {
      // Cracked stone: decorative, in the arch zone above every line of text.
      li.appendChild(decoration("grave-crack"));
    }
    var head = el("div", "grave-head");
    head.appendChild(statusChip(sv));
    li.appendChild(head);

    var full = text(summary.command);
    var short = shortCommandOf(summary);
    var title = el("h3", "grave-title");
    var link = el("a", "grave-open grave-command");
    link.appendChild(el("span", "engraved-text", short));
    link.setAttribute("href", "#/grave/" + encodeURIComponent(id));
    link.setAttribute("title", full);
    var name = short + ". " + text(sv.label, "unknown") + ".";
    if (full !== short) name += " Full command: " + full;
    link.setAttribute("aria-label", name);
    title.appendChild(link);
    li.appendChild(title);
    li.appendChild(el("p", "grave-event digest", "Event " + id));

    var meta = el("dl", "grave-meta");
    meta.appendChild(metaItem("Created", timeValue(summary.created_at)));
    meta.appendChild(metaItem("Pattern ids", patternList(summary.pattern_ids)));
    li.appendChild(meta);

    var counts = el("ul", "grave-counts plain-list");
    counts.appendChild(countItem("Candidates", summary.candidate_count));
    counts.appendChild(countItem("Captured files", summary.captured_count));
    counts.appendChild(countItem("Skipped files", summary.skipped_count));
    li.appendChild(counts);

    if (sv.candle_text) {
      var candleLine = el("p", "candle-text", sv.candle_text);
      wrapTerm("list", candleLine, "Candle", "candle");
      li.appendChild(candleLine);
    }
    var line = epitaphNode(summary.epitaph);
    if (line) li.appendChild(line);
    li.appendChild(decoration("grave-weeds"));
    li.appendChild(decoration("grave-fog"));
    return li;
  }

  function renderGraveList(listNode, graves) {
    clear(listNode);
    resetSeen("list");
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

  // Fallback only, for an export written before banner_text existed.
  var EXPORT_BANNER_FALLBACK = "Static export, read only. Restoring files is disabled here.";

  /* The banner is persistent: it has no dismiss control and is never hidden again once shown.
     It holds one line: banner_text from data/graves.json, verbatim. The export time and the
     redaction statement are in the footer (renderExportMeta). */
  function renderExportBanner(banner, textNode, meta) {
    var m = isObject(meta) ? meta : {};
    textNode.textContent =
      typeof m.banner_text === "string" && m.banner_text !== "" ? m.banner_text : EXPORT_BANNER_FALLBACK;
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
    var note = el("p", "badge-note", text(info.note, "SHA-256 verifies file bytes only"));
    wrapTerm("detail", note, "SHA-256", "sha256");
    return note;
  }

  function renderStatusPanel(container, d) {
    clear(container);
    var sv = isObject(d.status) ? d.status : { value: "", label: "unknown", css_class: "", icon: "" };
    var notProtected = sv.value === "NOT_PROTECTED";
    var panel = el("div", joinClass("status-panel", sv.css_class));
    panel.appendChild(candle());
    panel.appendChild(statusChip(sv));
    if (sv.candle_text) {
      var panelCandle = el("p", "candle-text", sv.candle_text);
      wrapTerm("detail", panelCandle, "Candle", "candle");
      panel.appendChild(panelCandle);
    }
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
    dl.appendChild(metaItem("Created", timeValue(d.created_at)));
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

  /* Outcome glyphs: one shape per outcome in the page sprite. The accessible name of the
     glyph is its outcome text. */
  var GLYPH_KEYS = [
    "can_raise", "refused_exists", "not_captured", "restored_verified",
    "restored_not_verified", "failed", "unknown"
  ];

  function glyphClass(key) {
    return "glyph-" + (GLYPH_KEYS.indexOf(key) >= 0 ? key : "unknown").replace(/_/g, "-");
  }

  function glyphNode(key, label) {
    var sprite = document.querySelector("svg.sprite");
    if (!sprite) return null;
    var ns = sprite.namespaceURI;
    var name = glyphClass(key);
    var svg = document.createElementNS(ns, "svg");
    svg.setAttribute("class", "icon glyph " + name);
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", label);
    svg.setAttribute("focusable", "false");
    var use = document.createElementNS(ns, "use");
    use.setAttribute("href", "#" + name);
    svg.appendChild(use);
    return svg;
  }

  var DIGEST_SHOWN = 12;

  function shortDigest(digest) {
    var value = text(digest);
    return value.length > DIGEST_SHOWN ? value.slice(0, DIGEST_SHOWN) + "..." : value;
  }

  function renderCaptured(listNode, files) {
    clear(listNode);
    asList(files).forEach(function (file) {
      var f = isObject(file) ? file : {};
      var key = GLYPH_KEYS.indexOf(f.glyph) >= 0 ? f.glyph : "unknown";
      var outcome = text(f.glyph_text, "Not checked");
      var li = el("li", "file-item file-row");
      var mark = glyphNode(key, outcome);
      if (mark) li.appendChild(mark);

      var main = el("div", "file-main");
      main.appendChild(el("code", "file-path", text(f.path)));
      main.appendChild(el("span", "file-meta", typeof f.size === "number" ? f.size + " bytes" : "size not recorded"));
      var digest = el("code", "digest", "SHA-256 " + shortDigest(f.digest));
      digest.setAttribute("title", text(f.digest));
      main.appendChild(digest);
      li.appendChild(main);

      li.appendChild(el("span", "glyph-text " + glyphClass(key), outcome));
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
      var reasonNode = outcomeReasonNode(e.outcome_reason, e.outcome_reason_label);
      if (reasonNode) li.appendChild(reasonNode);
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

  /* The label for a restore that replaced a file identical to the last commit,
     shown next to the Outcome. Null unless the recorded value is true. */
  function replacedNode(entry) {
    if (entry.replace_committed_used !== true) return null;
    return el("span", "replaced-label", text(entry.replace_committed_label, "Replaced a file that was identical to the last commit"));
  }

  function restoreEntry(entry) {
    var e = isObject(entry) ? entry : {};
    var box = el("div", "restore-entry");
    box.appendChild(el("code", "file-path", text(e.path)));
    box.appendChild(el("span", "outcome", "Outcome: " + text(e.outcome, "unknown")));
    var replaced = replacedNode(e);
    if (replaced) box.appendChild(replaced);
    var reasonNode = outcomeReasonNode(e.outcome_reason, e.outcome_reason_label);
    if (reasonNode) box.appendChild(reasonNode);
    if (typeof e.current_file_matches_head === "boolean") {
      box.appendChild(el("span", "head-label", text(e.head_label, "")));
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
      var heading = el("h4", null, "Restore at ");
      heading.appendChild(timeValue(r.created_at));
      box.appendChild(heading);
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
    renderHeadNote(d.head_note_export);
  }

  /* Export mode only: the comparison with the last commit is the recorded one
     and no live comparison was made. The text comes from view.py. */
  function renderHeadNote(value) {
    var note = byId("head-note-export");
    if (!note) return;
    var shown = typeof value === "string" && value !== "";
    note.textContent = shown ? value : "";
    note.hidden = !shown;
  }

  /* The epitaph of the open Grave. Static node in index.html, text from view.py. */
  function renderEpitaph(node, value) {
    if (!node) return;
    var shown = typeof value === "string" && value !== "";
    node.textContent = shown ? value : "";
    node.hidden = !shown;
  }

  /* The short command is engraved at the top of the vault. The full command stays in the
     Details list below it. */
  function renderDetailHeading(heading, d) {
    clear(heading);
    heading.appendChild(el("span", "engraving", shortCommandOf(d)));
    heading.appendChild(el("span", "plain-term", "Grave (destructive command)"));
  }

  /* The vault takes the Status class, so the candles beside it show the same flame state as
     the headstone. The candles are decorative and hold no text. */
  function renderVault(d) {
    var vault = byId("detail-vault");
    var sv = isObject(d.status) ? d.status : {};
    vault.className = joinClass("vault", sv.css_class);
    Array.prototype.slice.call(byId("vault-candles").childNodes).forEach(function (slot) {
      if (slot.nodeType !== 1) return;
      clear(slot);
      slot.appendChild(candle());
    });
    // The header candle in the arch, above the engraved title. Decorative, the Status text is below it.
    var arch = byId("vault-arch-candle");
    if (arch) {
      clear(arch);
      arch.appendChild(candle());
    }
  }

  /* Fill every container of the detail view. The Raise control is handled by
     renderRaiseControl so that the caller can keep its own focus and state. */
  function renderDetail(d) {
    resetSeen("detail");
    renderVault(d);
    renderDetailHeading(byId("detail-heading"), d);
    renderEpitaph(byId("detail-epitaph"), d.epitaph);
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
        var shownReason =
          typeof e.outcome_reason_label === "string" && e.outcome_reason_label !== ""
            ? e.outcome_reason_label + " (" + e.outcome_reason + ")"
            : e.outcome_reason;
        outcome += ", reason: " + shownReason;
      }
      li.appendChild(el("span", "outcome-reason", outcome));
      li.appendChild(el("span", "head-label", text(e.head_label, "Not compared with the last commit")));
      if (typeof e.reason_code === "string" && e.reason_code !== "") {
        li.appendChild(el("span", "file-note", "Reason code: " + e.reason_code));
      }
      listNode.appendChild(li);
      rows.push({ entry: e, input: input });
    });
    return rows;
  }

  /* The explanation for files identical to the last commit. The string comes
     from view.py and is shown verbatim. It is text only: there is no overwrite
     or replace control anywhere in the crypt. */
  function renderHeadExplanation(preview) {
    var block = byId("raise-head-block");
    var node = byId("raise-head-explanation");
    if (!block || !node) return;
    var value = isObject(preview) ? preview.head_explanation : null;
    var shown = typeof value === "string" && value !== "";
    node.textContent = shown ? value : "";
    if (shown) wrapTerm("dialog", node, "replace_committed", "replace_committed");
    block.hidden = !shown;
  }

  /* Decorative ghost for a verified Raise. aria-hidden, no text, and it is
     removed when its animation ends, or after a fixed time when there is no
     animation (reduced motion shows a static glyph for that time). The ARIA
     announcement of the Raise carries the same information. */
  var GHOST_LIFETIME_MS = 6500;

  function showGhost(slot) {
    if (!slot) return;
    clear(slot);
    var ghost = el("span", "ghost");
    ghost.setAttribute("aria-hidden", "true");
    slot.appendChild(ghost);
    slot.hidden = false;
    var gone = false;
    function remove() {
      if (gone) return;
      gone = true;
      if (ghost.parentNode === slot) slot.removeChild(ghost);
      if (slot.childNodes.length === 0) slot.hidden = true;
    }
    ghost.addEventListener("animationend", remove);
    global.setTimeout(remove, GHOST_LIFETIME_MS);
  }

  /* The header of the Raise dialog follows the Grave it was opened for: the dialog takes the
     Status class, a decorative candle shows the same flame state as the headstone, and the
     Status chip states it in text, so the candle carries no information of its own. */
  function renderDialogHeader(grave) {
    resetSeen("dialog");
    var dialog = byId("raise-dialog");
    var holder = byId("raise-candle");
    var chipSlot = byId("raise-grave-status");
    var sv = isObject(grave) && isObject(grave.status) ? grave.status : {};
    dialog.className = joinClass("raise-dialog", sv.css_class);
    clear(holder);
    holder.appendChild(candle());
    clear(chipSlot);
    if (typeof sv.label === "string" && sv.label !== "") chipSlot.appendChild(statusChip(sv));
    chipSlot.hidden = chipSlot.childNodes.length === 0;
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

      // Line 1: the path. Line 2: the Outcome, its reason and the badge. Each label is its own
      // element in its own block, and a plain space separates them in the text as well, so
      // that nothing runs into the path or into another label, visually or when read aloud.
      var pathLine = el("div", "result-path");
      pathLine.appendChild(el("span", "file-path mono", text(e.path)));
      li.appendChild(pathLine);
      li.appendChild(document.createTextNode(" "));

      var detail = el("div", "result-detail");
      var parts = [el("span", "outcome", "Outcome: " + text(e.outcome, "unknown"))];
      var replaced = replacedNode(e);
      if (replaced) parts.push(replaced);
      var reasonNode = outcomeReasonNode(e.outcome_reason, e.outcome_reason_label);
      if (reasonNode) parts.push(reasonNode);
      parts.push(badge(e.badge));
      parts.forEach(function (part, index) {
        if (index > 0) detail.appendChild(document.createTextNode(" "));
        detail.appendChild(part);
      });
      li.appendChild(detail);
      li.appendChild(document.createTextNode(" "));
      li.appendChild(badgeNote(e.badge));
      listNode.appendChild(li);
    });
    if (typeof response.nothing_to_restore_text === "string" && response.nothing_to_restore_text !== "") {
      listNode.appendChild(el("li", "raise-result", response.nothing_to_restore_text));
    }
    listNode.hidden = listNode.childNodes.length === 0;
  }

  // ------------------------------------------------------ first-time visitor guide

  /* Build DOM from runs: {t}, {t, term: key}, {t, gloss: key} (headings) and {t, code: true}. The browser never searches text
     for words, so a word in a command is never wrapped by mistake. */
  function runsInto(parent, runs) {
    asList(runs).forEach(function (run) {
      if (!isObject(run) || typeof run.t !== "string") return;
      if (typeof run.term === "string" && run.term !== "") {
        parent.appendChild(termNode(run.term, run.t));
      } else if (typeof run.gloss === "string" && run.gloss !== "") {
        parent.appendChild(glossNode(run.gloss, run.t));
      } else if (run.code === true) {
        parent.appendChild(el("code", "run-code", run.t));
      } else {
        parent.appendChild(document.createTextNode(run.t));
      }
    });
    return parent;
  }

  function plainRuns(runs) {
    return asList(runs)
      .map(function (run) {
        return isObject(run) && typeof run.t === "string" ? run.t : "";
      })
      .join("");
  }

  function isText(value) {
    return typeof value === "string" && value !== "";
  }

  function showText(id, value) {
    var node = byId(id);
    if (!node) return false;
    if (!isText(value)) return false;
    node.textContent = value;
    node.hidden = false;
    return true;
  }

  /* "Words in plain English": every Glossary_Term with its definition, in both modes. */
  function renderGlossary(glossary) {
    var section = byId("glossary");
    var list = byId("glossary-list");
    var heading = byId("glossary-heading");
    if (!section || !list || !heading) return;
    var terms = isObject(glossary) ? asList(glossary.terms) : [];
    var valid = terms.filter(function (item) {
      return (
        isObject(item) && /^[a-z0-9_]+$/.test(String(item.key)) && isText(item.term) && isText(item.definition)
      );
    });
    clear(list);
    if (valid.length === 0 || !isText(glossary.heading)) {
      statusKeys = {};
      if (R.terms) R.terms.configure(null);
      section.hidden = true;
      return;
    }
    statusKeys = isObject(glossary.status_keys) ? glossary.status_keys : {};
    if (R.terms) R.terms.configure({ terms: valid });
    heading.textContent = glossary.heading;
    var hint = byId("term-hint");
    if (hint && hint.parentNode) hint.parentNode.removeChild(hint);
    if (isText(glossary.hint)) {
      hint = el("span", "visually-hidden", glossary.hint);
      hint.id = "term-hint";
      section.appendChild(hint);
    }
    valid.forEach(function (item) {
      var row = el("div", "gloss-item");
      var dt = el("dt", null, item.term);
      dt.id = "gloss-term-" + item.key;
      if (isText(item.gloss)) {
        dt.appendChild(document.createTextNode(" "));
        dt.appendChild(el("span", "plain-term", "(" + item.gloss + ")"));
      }
      var dd = el("dd", null, item.definition);
      dd.id = "gloss-def-" + item.key;
      row.appendChild(dt);
      row.appendChild(dd);
      list.appendChild(row);
    });
    section.hidden = false;
  }

  function renderIntro(intro, story) {
    if (!isObject(intro)) return;
    showText("brand-line", intro.brand);
    showText("hero-tagline", intro.tagline);
    if (isText(intro.heading)) {
      byId("app-title").textContent = intro.heading;
      byId("app-intro").hidden = true;
    }
    showText("intro-subline", intro.subline);
    showText("intro-recorded", intro.recorded_on);
    var button = byId("try-demo");
    if (isObject(story) && isText(intro.try_label)) {
      button.textContent = intro.try_label;
      button.hidden = false;
      byId("intro-actions").hidden = false;
      showText("try-walk", story.walk_text);
    }
  }

  function renderStrip(strip) {
    var list = byId("how-strip");
    clear(list);
    var steps = isObject(strip) ? asList(strip.steps) : [];
    steps.forEach(function (step) {
      if (!isObject(step) || asList(step.title_runs).length === 0 || asList(step.runs).length === 0) return;
      var li = el("li", "how-step");
      li.appendChild(runsInto(el("span", "how-title"), step.title_runs));
      li.appendChild(runsInto(el("p", "how-body"), step.runs));
      list.appendChild(li);
    });
    list.hidden = list.childNodes.length === 0;
  }

  /* The export time and the redaction statement, in the footer, always shown in the export
     (Requirement 28.3). The labels come from the footer data. */
  function renderExportMeta(footer, list) {
    var line = byId("footer-export-meta");
    if (!line) return;
    var words = isObject(footer.redaction_words) ? footer.redaction_words : {};
    if (!isText(footer.exported_at_label) || !isText(footer.redaction_label)) return;
    var key = list.redacted === true ? "applied" : list.redacted === false ? "not_applied" : "unknown";
    clear(line);
    line.appendChild(document.createTextNode(footer.exported_at_label + " "));
    line.appendChild(R.time.element(list.export_time, isText(words.unknown) ? words.unknown : ""));
    line.appendChild(document.createTextNode(". " + footer.redaction_label + ": " + (words[key] || "") + "."));
    line.hidden = false;
  }

  function renderFooter(footer, list) {
    if (!isObject(footer)) return;
    showText("footer-source", footer.source);
    showText("footer-video", footer.video);
    renderExportMeta(footer, isObject(list) ? list : {});
    var section = byId("footer-install");
    var list = byId("footer-install-list");
    clear(list);
    asList(footer.install).forEach(function (item) {
      if (!isObject(item) || !isText(item.command)) return;
      var li = el("li", "install-step");
      li.appendChild(el("code", "cmd", item.command));
      var note = el("span", "cmd-note");
      if (asList(item.note_runs).length > 0) {
        runsInto(note, item.note_runs);
      } else if (isText(item.note)) {
        note.textContent = item.note;
      }
      li.appendChild(document.createTextNode(" "));
      li.appendChild(note);
      list.appendChild(li);
    });
    if (list.childNodes.length > 0 && isText(footer.install_heading)) {
      byId("footer-install-heading").textContent = footer.install_heading;
      section.hidden = false;
    } else {
      section.hidden = true;
    }
  }

  /* Render the guide from the list data. Only what the data carries is shown, and a missing or
     malformed key removes only its part. The Glossary is shown in both modes. The intro, the
     strip and the footer lines are Export_Mode only (Requirement 27.2). */
  function renderGuide(list, mode) {
    var data = isObject(list) ? list : {};
    renderGlossary(data.glossary);
    if (mode === "export") {
      renderIntro(data.intro, data.story);
      showText("hero-caption", data.hero_caption);
      renderStrip(data.how_it_works);
      renderFooter(data.footer, data);
    }
    if (R.terms) R.terms.upgrade(document);
  }

  R.render = {
    byId: byId,
    runsInto: runsInto,
    plainRuns: plainRuns,
    termNode: termNode,
    renderGuide: renderGuide,
    el: el,
    clear: clear,
    statusChip: statusChip,
    graveCard: graveCard,
    renderGraveList: renderGraveList,
    renderCaptured: renderCaptured,
    renderHero: renderHero,
    stoneHeightClass: stoneHeightClass,
    shortCommandOf: shortCommandOf,
    renderListErrors: renderListErrors,
    renderLoadErrors: renderLoadErrors,
    renderExportBanner: renderExportBanner,
    renderFooter: renderFooter,
    renderDetail: renderDetail,
    renderRaiseControl: renderRaiseControl,
    renderRaiseEntries: renderRaiseEntries,
    renderHeadExplanation: renderHeadExplanation,
    renderDialogHeader: renderDialogHeader,
    showGhost: showGhost,
    renderRaiseWarnings: renderRaiseWarnings,
    renderRaiseResults: renderRaiseResults
  };
})(window);
