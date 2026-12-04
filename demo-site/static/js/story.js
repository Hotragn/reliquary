/*
 * story.js: the Story panel, the Story_Replay and the headstone highlight (Requirement 27).
 *
 * Every sentence, number, path, size, digest and outcome shown here comes from the Story object
 * of data/graves.json (built by view.py). This file holds only the words "Step" and "of" of the
 * step counter. It sends no request, and it writes no file, cookie or browser storage: the replay
 * only shows data that is already loaded.
 *
 * The candle row (div#story-candles) is decoration only: one candle per step, lit for the current
 * step, lit dim for earlier steps and unlit for later ones (Requirement 30.16).
 *
 * State: index (the step number, or a negative value when closed), replay (idle, running, done)
 * and timers. Transitions: start, next, back, close, finish, replay. Back is hidden on the first
 * step. On the last step Finish takes the place of Next, closes the Story and moves focus to the
 * heading of the Words list.
 */
(function (global) {
  "use strict";

  var R = (global.Reliquary = global.Reliquary || {});

  var REPLAY_GHOST_MS = 1100;
  var REPLAY_ROW_MS = 500;
  var ANNOUNCE_DELAY_MS = 50;
  var CLOSED = -1;

  var data = null; // the Story object, or null
  var index = CLOSED;
  var replayState = "idle";
  var timers = [];
  var observer = null;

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

  function list(value) {
    return Array.isArray(value) ? value : [];
  }

  function isText(value) {
    return typeof value === "string" && value !== "";
  }

  function steps() {
    return data ? list(data.steps) : [];
  }

  function reducedMotion() {
    return typeof global.matchMedia === "function" && global.matchMedia("(prefers-reduced-motion: reduce)").matches;
  }

  function scrollBehavior() {
    return reducedMotion() ? "auto" : "smooth";
  }

  /* Runs become DOM through render.js, which builds term controls for term runs. */
  function runsInto(parent, runs) {
    if (R.render && R.render.runsInto) return R.render.runsInto(parent, runs);
    list(runs).forEach(function (run) {
      if (isObject(run) && typeof run.t === "string") parent.appendChild(document.createTextNode(run.t));
    });
    return parent;
  }

  function plain(runs) {
    return R.render && R.render.plainRuns ? R.render.plainRuns(runs) : "";
  }

  function termNode(key, label) {
    return R.render && R.render.termNode ? R.render.termNode(key, label) : document.createTextNode(label);
  }

  /* Cleared first and set on the next task, so the same text said twice is announced again. */
  function announce(message) {
    var region = byId("live-region");
    if (!region) return;
    region.textContent = "";
    global.setTimeout(function () {
      region.textContent = message;
    }, ANNOUNCE_DELAY_MS);
  }

  function later(fn, delay) {
    var id = global.setTimeout(fn, delay);
    timers.push(id);
  }

  function cancelTimers() {
    timers.forEach(function (id) {
      global.clearTimeout(id);
    });
    timers = [];
  }

  // -------------------------------------------------------------- highlight

  function headstone() {
    if (!data) return null;
    var items = document.querySelectorAll("#grave-list li.grave");
    for (var i = 0; i < items.length; i += 1) {
      if (items[i].getAttribute("data-event-id") === data.event_id) return items[i];
    }
    return null;
  }

  function clearHighlight() {
    var marked = document.querySelectorAll("li.story-highlight");
    Array.prototype.forEach.call(marked, function (node) {
      node.classList.remove("story-highlight");
      node.removeAttribute("aria-current");
      var tags = node.querySelectorAll(".story-tag");
      Array.prototype.forEach.call(tags, function (tag) {
        tag.parentNode.removeChild(tag);
      });
    });
  }

  /* Outline plus a text tag, so the highlight is not color only. Focus never moves here. */
  function applyHighlight(bringIntoView) {
    clearHighlight();
    var stone = headstone();
    if (!stone) return;
    stone.classList.add("story-highlight");
    stone.setAttribute("aria-current", "true");
    var head = stone.querySelector(".grave-head") || stone;
    if (isText(data.tag)) head.appendChild(el("span", "story-tag", data.tag));
    // Block nearest moves the page only as far as needed, and not at all when the stone is fully shown.
    if (bringIntoView) stone.scrollIntoView({ block: "nearest", behavior: scrollBehavior() });
  }

  function currentStep() {
    var all = steps();
    return index >= 0 && index < all.length ? all[index] : null;
  }

  /* The list is rebuilt by the Scope_Control and the filter, so the highlight follows it. */
  function watchList() {
    var node = byId("grave-list");
    if (!node || observer !== null || typeof global.MutationObserver !== "function") return;
    observer = new global.MutationObserver(function () {
      var step = currentStep();
      if (step && step.highlight === true) applyHighlight(false);
    });
    observer.observe(node, { childList: true });
  }

  // ---------------------------------------------------------------- blocks

  function hideBlocks() {
    ["story-result", "story-manifest", "story-restore", "story-replay"].forEach(function (id) {
      byId(id).hidden = true;
    });
  }

  function renderManifest() {
    var m = data.manifest;
    if (!isObject(m)) return;
    var parts = byId("story-parts");
    var files = byId("story-files");
    clear(parts);
    clear(files);
    list(m.parts).forEach(function (part) {
      if (!isObject(part)) return;
      var row = el("div", "story-part");
      row.appendChild(el("dt", null, part.label));
      var dd = el("dd");
      if (isText(part.term)) {
        dd.appendChild(termNode(part.term, String(part.value)));
      } else {
        dd.appendChild(document.createTextNode(String(part.value)));
      }
      if (isText(part.note)) {
        dd.appendChild(document.createTextNode(" "));
        dd.appendChild(el("span", "story-part-note", part.note));
      }
      row.appendChild(dd);
      parts.appendChild(row);
    });
    list(m.files).forEach(function (file) {
      if (!isObject(file)) return;
      var li = el("li", "story-file");
      li.appendChild(el("code", "file-path", file.path));
      li.appendChild(document.createTextNode(" "));
      li.appendChild(el("span", "file-meta", file.size_text));
      li.appendChild(document.createTextNode(" "));
      var digest = el("code", "digest");
      digest.title = String(file.digest);
      var shown = el("span", null, file.digest_short);
      shown.setAttribute("aria-hidden", "true");
      digest.appendChild(shown);
      digest.appendChild(el("span", "visually-hidden", file.digest));
      li.appendChild(digest);
      files.appendChild(li);
    });
    byId("story-manifest").hidden = false;
  }

  function renderRestore() {
    var r = data.restore;
    if (!isObject(r)) return;
    var facts = byId("story-restore-facts");
    clear(facts);
    list(r.facts).forEach(function (fact) {
      if (!isObject(fact)) return;
      var row = el("div", "story-fact");
      var dt = el("dt");
      dt.appendChild(isText(fact.term) ? termNode(fact.term, String(fact.label)) : document.createTextNode(fact.label));
      row.appendChild(dt);
      row.appendChild(el("dd", null, fact.value));
      facts.appendChild(row);
    });
    var note = byId("story-restore-note");
    clear(note);
    runsInto(note, r.explanation);
    byId("story-restore").hidden = false;
  }

  /* Before the replay runs, the result box says what pressing the button will show. */
  function showIdleText() {
    var done = byId("story-replay-done");
    var idle = data && isObject(data.replay) ? data.replay.idle_text : "";
    done.textContent = isText(idle) ? idle : "";
    done.classList.add("story-result-idle");
    done.hidden = !isText(idle);
  }

  function resetReplay(showIdle) {
    cancelTimers();
    replayState = "idle";
    clear(byId("story-replay-list"));
    var slot = byId("story-ghost-slot");
    clear(slot);
    slot.hidden = true;
    byId("story-replay-done").hidden = true;
    if (showIdle === true) showIdleText();
  }

  function renderReplay() {
    var r = data.replay;
    if (!isObject(r)) return;
    resetReplay(true);
    byId("story-replay-button").textContent = String(r.button);
    byId("story-replay-notice").textContent = String(r.notice);
    byId("story-replay").hidden = false;
  }

  function renderResult() {
    var r = data.result;
    if (!isObject(r)) return;
    var text = byId("story-result-text");
    clear(text);
    if (list(r.runs).length > 0) {
      runsInto(text, r.runs);
    } else {
      text.textContent = String(r.text);
    }
    var note = byId("story-result-note");
    note.hidden = !isText(r.coverage_note);
    note.textContent = isText(r.coverage_note) ? r.coverage_note : "";
    byId("story-result").hidden = false;
  }

  var BLOCKS = {
    manifest: renderManifest,
    restore: renderRestore,
    replay: renderReplay,
    result: renderResult
  };

  // ---------------------------------------------------------------- replay

  function spriteIcon(iconId) {
    var sprite = document.querySelector("svg.sprite");
    if (!sprite || typeof iconId !== "string") return null;
    var ns = sprite.namespaceURI;
    var svg = document.createElementNS(ns, "svg");
    svg.setAttribute("class", "icon");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("focusable", "false");
    var use = document.createElementNS(ns, "use");
    use.setAttribute("href", "#" + iconId);
    svg.appendChild(use);
    return svg;
  }

  /* The badge comes from the data. Its text is "SHA-256 verified" only for a verified entry. */
  function badgeNode(badge) {
    var info = isObject(badge) ? badge : {};
    var span = el("span", "badge " + (isText(info.css_class) ? info.css_class : "badge-not-restored"));
    span.setAttribute("role", "group");
    if (isText(info.accessible_name)) span.setAttribute("aria-label", info.accessible_name);
    var mark = spriteIcon(info.icon);
    if (mark) span.appendChild(mark);
    span.appendChild(el("span", "badge-text", info.text));
    return span;
  }

  function replayRow(entry) {
    var li = el("li", "replay-row");
    var pathLine = el("div", "result-path");
    pathLine.appendChild(el("span", "file-path", entry.path));
    li.appendChild(pathLine);
    var detail = el("div", "result-detail");
    detail.appendChild(el("span", "outcome", entry.outcome_text));
    detail.appendChild(document.createTextNode(" "));
    detail.appendChild(badgeNode(entry.badge));
    if (isText(entry.replace_committed_label)) {
      detail.appendChild(document.createTextNode(" "));
      detail.appendChild(el("span", "replaced-label", entry.replace_committed_label));
    }
    if (isText(entry.head_label)) {
      detail.appendChild(document.createTextNode(" "));
      detail.appendChild(el("span", "head-label", entry.head_label));
    }
    li.appendChild(detail);
    return li;
  }

  function ghostNode() {
    var ghost = el("span", "ghost");
    ghost.setAttribute("aria-hidden", "true");
    return ghost;
  }

  function finishReplay(keepGhost) {
    var slot = byId("story-ghost-slot");
    if (!keepGhost) {
      clear(slot);
      slot.hidden = true;
    }
    replayState = "done";
    var done = byId("story-replay-done");
    var text = data.replay.done_text;
    done.classList.remove("story-result-idle");
    done.textContent = isText(text) ? text : "";
    done.hidden = !isText(text);
    if (isText(text)) announce(text);
  }

  function replay() {
    if (!data || !isObject(data.replay)) return;
    // Read the motion preference before any timer starts.
    var reduce = reducedMotion();
    resetReplay();
    var rows = byId("story-replay-list");
    var slot = byId("story-ghost-slot");
    var entries = list(data.replay.entries).filter(isObject);
    slot.appendChild(ghostNode());
    slot.hidden = false;
    replayState = "running";
    if (reduce) {
      entries.forEach(function (entry) {
        rows.appendChild(replayRow(entry));
      });
      finishReplay(true);
      return;
    }
    later(function () {
      entries.forEach(function (entry, position) {
        later(function () {
          rows.appendChild(replayRow(entry));
        }, position * REPLAY_ROW_MS);
      });
      later(function () {
        finishReplay(false);
      }, entries.length * REPLAY_ROW_MS);
    }, REPLAY_GHOST_MS);
  }

  // ----------------------------------------------------------------- steps

  /* Back is hidden on the first step. On the last step Finish takes the place of Next, when the
     data has its label, and Next stays but disabled when it has not. */
  function renderNav(count) {
    var last = index === count - 1;
    var finish = byId("story-finish");
    var useFinish = last && isText(data.finish_label);
    byId("story-back").hidden = index === 0;
    byId("story-next").hidden = useFinish;
    byId("story-next").disabled = last;
    finish.hidden = !useFinish;
    if (useFinish) finish.textContent = data.finish_label;
  }

  /* Decorative progress (Requirement 30.16): one candle per step, lit for the current step, lit dim
     for earlier steps and unlit for later ones. The row is aria-hidden and holds no text, so the
     counter text stays the only statement of progress. */
  function renderCandles(count) {
    var row = byId("story-candles");
    if (!row) return;
    if (row.childNodes.length !== count) {
      clear(row);
      for (var n = 0; n < count; n += 1) {
        var candle = el("span", "story-candle");
        candle.appendChild(el("span", "story-flame"));
        candle.appendChild(el("span", "story-wax"));
        row.appendChild(candle);
      }
    }
    Array.prototype.forEach.call(row.childNodes, function (candle, place) {
      var state = place === index ? "candle-current" : place < index ? "candle-past" : "candle-next";
      candle.className = "story-candle " + state;
    });
  }

  function render() {
    var all = steps();
    var step = all[index];
    var heading = byId("story-step-heading");
    clear(heading);
    runsInto(heading, step.heading);
    byId("story-counter").textContent = "Step " + (index + 1) + " of " + all.length;
    renderCandles(all.length);

    var body = byId("story-text");
    clear(body);
    list(step.paragraphs).forEach(function (runs) {
      body.appendChild(runsInto(el("p", "story-text"), runs));
    });
    if (typeof step.code === "string" && step.code !== "") {
      var pre = el("pre", "story-code");
      pre.appendChild(el("code", null, step.code));
      body.appendChild(pre);
    }

    cancelTimers();
    replayState = "idle";
    hideBlocks();
    if (typeof step.block === "string" && Object.prototype.hasOwnProperty.call(BLOCKS, step.block)) {
      BLOCKS[step.block]();
    }

    renderNav(all.length);

    if (step.highlight === true) {
      applyHighlight(false);
    } else {
      clearHighlight();
    }

    heading.focus({ preventScroll: true });
    heading.scrollIntoView({ block: "nearest", behavior: scrollBehavior() });
    announce("Step " + (index + 1) + " of " + all.length + ": " + plain(step.heading));
    if (step.highlight === true) applyHighlight(true);
  }

  function go(position) {
    var all = steps();
    if (all.length === 0) return;
    var target = Math.min(Math.max(Number(position) || 0, 0), all.length - 1);
    var wasClosed = index === CLOSED;
    index = target;
    byId("story").hidden = false;
    render();
    if (wasClosed) byId("story").scrollIntoView({ block: "start", behavior: scrollBehavior() });
  }

  function start() {
    if (!data) return;
    go(0);
  }

  function next() {
    var all = steps();
    if (index >= 0 && index < all.length - 1) go(index + 1);
  }

  function back() {
    if (index > 0) go(index - 1);
  }

  function shut() {
    cancelTimers();
    replayState = "idle";
    var slot = byId("story-ghost-slot");
    clear(slot);
    slot.hidden = true;
    clearHighlight();
    index = CLOSED;
    byId("story").hidden = true;
  }

  /* Close returns keyboard focus to the Try_Button. */
  function close() {
    shut();
    var button = byId("try-demo");
    if (button && !button.hidden) button.focus();
  }

  /* Finish closes the Story and moves focus to the heading of the Words list. */
  function finish() {
    shut();
    var heading = byId("glossary-heading");
    var section = byId("glossary");
    if (heading && section && !section.hidden) {
      heading.focus({ preventScroll: true });
      heading.scrollIntoView({ block: "start", behavior: scrollBehavior() });
      return;
    }
    var button = byId("try-demo");
    if (button && !button.hidden) button.focus();
  }

  function valid(candidate) {
    return isObject(candidate) && Array.isArray(candidate.steps) && candidate.steps.length > 0;
  }

  /* Wire the controls once. A missing or malformed Story wires nothing, and the Try_Button stays hidden. */
  function init(story) {
    data = valid(story) ? story : null;
    if (data === null) return;
    byId("try-demo").addEventListener("click", start);
    byId("story-next").addEventListener("click", next);
    byId("story-back").addEventListener("click", back);
    byId("story-close").addEventListener("click", close);
    byId("story-finish").addEventListener("click", finish);
    byId("story-replay-button").addEventListener("click", replay);
    watchList();
  }

  R.story = { init: init, open: start, close: close, finish: finish, go: go };
})(window);
