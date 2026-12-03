/*
 * terms.js: Term_Control and Term_Popover (Requirement 27, criteria 36 to 42).
 *
 * A Glossary_Term shown in the page is a button.term-btn whose aria-describedby names
 * dd#gloss-def-KEY, the element that holds the plain definition. The popover shows a copy of
 * that text. It opens on pointer hover, on keyboard focus and on click or tap, and closes on
 * Escape, on a click outside, and when the pointer and focus have left. The popover is
 * aria-hidden, so a screen reader reads the definition once, through aria-describedby.
 *
 * A control shows no marker besides its dotted underline. A heading, a hero figure or a status chip
 * never holds a control: it carries the gloss as a title and an aria-describedby (annotate, gloss).
 *
 * This file has no network, storage or cookie access and holds no sentence. The glossary text
 * and the screen reader hint come from the page (rendered by render.js from the data). Terms are
 * never guessed: only a span[data-term] with a known key, or a call with a fixed word and key,
 * becomes a control.
 */
(function (global) {
  "use strict";

  var R = (global.Reliquary = global.Reliquary || {});

  var TERM_LEAVE_MS = 200;
  var EDGE_PX = 8;
  var GAP_PX = 6;

  // Never place a control inside these (Requirements 27.40 and 28.7). The Words_List explains them.
  var FORBIDDEN = "a, button, summary, option, label";

  var keys = null; // set of Glossary keys, or null until configure() is called
  var open = null; // null or {key, control, pinned}
  var leaveTimer = null;
  var overControl = false;
  var overPopover = false;
  var wired = false;
  var restoringFocus = false; // true while Escape puts focus back, so the focus handler does not reopen

  function byId(id) {
    return document.getElementById(id);
  }

  function popover() {
    return byId("term-popover");
  }

  /* A key is in the Glossary when configure() listed it, or, before that, when its
     definition element exists in the page. */
  /* A heading never holds a control, only a gloss (Requirement 28.7). */
  function inHeading(node) {
    for (var n = node; n; n = n.parentElement) {
      if (n instanceof global.HTMLHeadingElement) return true;
    }
    return false;
  }

  function known(key) {
    if (typeof key !== "string" || key === "") return false;
    if (keys !== null) return keys[key] === true;
    return byId("gloss-def-" + key) !== null;
  }

  function configure(glossary) {
    var list = glossary && Array.isArray(glossary.terms) ? glossary.terms : null;
    if (list === null) {
      keys = null;
      return;
    }
    keys = {};
    list.forEach(function (item) {
      if (item && typeof item.key === "string" && item.key !== "") keys[item.key] = true;
    });
  }

  // ------------------------------------------------------------------- gloss

  function definitionText(key) {
    var node = byId("gloss-def-" + key);
    return node ? node.textContent : "";
  }

  /* The gloss of a term without a control: a title with the definition and an aria-describedby
     that names the definition element. Nothing is added to the visible text. */
  function annotate(node, key) {
    if (!node || !known(key)) return node;
    node.setAttribute("data-gloss", key);
    node.setAttribute("aria-describedby", "gloss-def-" + key);
    var definition = definitionText(key);
    if (definition !== "") node.setAttribute("title", definition);
    return node;
  }

  function gloss(key, label) {
    var shown = typeof label === "string" ? label : "";
    if (!known(key)) return document.createTextNode(shown);
    var span = document.createElement("span");
    span.className = "gloss-term";
    span.textContent = shown;
    return annotate(span, key);
  }

  // ----------------------------------------------------------------- popover

  function clamp(value, low, high) {
    if (high < low) return low;
    return Math.min(Math.max(value, low), high);
  }

  function position() {
    if (open === null) return;
    var pop = popover();
    if (!pop || pop.hidden) return;
    var rect = open.control.getBoundingClientRect();
    var width = pop.offsetWidth;
    var height = pop.offsetHeight;
    var viewW = document.documentElement.clientWidth;
    var viewH = global.innerHeight;
    var left = clamp(rect.left, EDGE_PX, viewW - width - EDGE_PX);
    var top = rect.bottom + GAP_PX;
    if (top + height > viewH - EDGE_PX && rect.top - GAP_PX - height >= EDGE_PX) {
      top = rect.top - GAP_PX - height;
    }
    pop.style.left = left + "px";
    pop.style.top = top + "px";
  }

  function cancelLeave() {
    if (leaveTimer !== null) {
      global.clearTimeout(leaveTimer);
      leaveTimer = null;
    }
  }

  function closePopover() {
    cancelLeave();
    if (open === null) return;
    var control = open.control;
    open = null;
    control.setAttribute("aria-expanded", "false");
    var pop = popover();
    if (pop) pop.hidden = true;
  }

  function openPopover(control, pinned) {
    var key = control.getAttribute("data-term-key");
    var definition = byId("gloss-def-" + key);
    var pop = popover();
    if (!definition || !pop) return;
    if (open !== null && open.control !== control) closePopover();
    cancelLeave();
    pop.textContent = definition.textContent;
    // Inside a modal dialog the popover must live in the dialog, or it would sit under the backdrop.
    var host = control.closest("dialog") || document.body;
    if (pop.parentNode !== host) host.appendChild(pop);
    pop.hidden = false;
    control.setAttribute("aria-expanded", "true");
    open = { key: key, control: control, pinned: pinned === true };
    position();
  }

  function scheduleLeave() {
    cancelLeave();
    leaveTimer = global.setTimeout(function () {
      leaveTimer = null;
      if (open === null || open.pinned) return;
      if (overControl || overPopover) return;
      if (document.activeElement === open.control) return;
      closePopover();
    }, TERM_LEAVE_MS);
  }

  function wirePage() {
    if (wired) return;
    wired = true;
    var pop = popover();
    if (pop) {
      pop.addEventListener("pointerenter", function () {
        overPopover = true;
        cancelLeave();
      });
      pop.addEventListener("pointerleave", function () {
        overPopover = false;
        scheduleLeave();
      });
    }
    // Capture phase: an open popover takes Escape first, so an enclosing dialog stays open.
    document.addEventListener(
      "keydown",
      function (event) {
        if (event.key !== "Escape" || open === null) return;
        event.preventDefault();
        event.stopPropagation();
        var control = open.control;
        closePopover();
        if (document.activeElement !== control && document.body.contains(control)) {
          restoringFocus = true;
          control.focus();
          restoringFocus = false;
        }
      },
      true
    );
    document.addEventListener(
      "pointerdown",
      function (event) {
        if (open === null) return;
        var target = event.target;
        if (target && target.nodeType === 1) {
          if (open.control.contains(target)) return;
          var p = popover();
          if (p && p.contains(target)) return;
        }
        closePopover();
      },
      true
    );
    global.addEventListener("scroll", position, true);
    global.addEventListener("resize", position);
    // A dialog that closes takes its popover with it.
    document.addEventListener("close", closePopover, true);
  }

  // ---------------------------------------------------------------- controls

  function control(key, label) {
    var shown = typeof label === "string" ? label : "";
    if (!known(key)) return document.createTextNode(shown);
    wirePage();
    var button = document.createElement("button");
    button.type = "button";
    button.className = "term-btn";
    button.textContent = shown;
    button.setAttribute("data-term-key", key);
    // The hint ("Definition available") is read first, then the definition itself.
    button.setAttribute("aria-describedby", (byId("term-hint") ? "term-hint " : "") + "gloss-def-" + key);
    button.setAttribute("aria-expanded", "false");
    button.addEventListener("pointerenter", function () {
      overControl = true;
      cancelLeave();
      if (open === null || open.control !== button) openPopover(button, false);
    });
    button.addEventListener("pointerleave", function () {
      overControl = false;
      scheduleLeave();
    });
    button.addEventListener("focus", function () {
      if (restoringFocus) return;
      if (open === null || open.control !== button) openPopover(button, false);
    });
    button.addEventListener("blur", function () {
      if (open === null || open.control !== button || open.pinned) return;
      if (overControl || overPopover) return;
      closePopover();
    });
    button.addEventListener("click", function () {
      if (open !== null && open.control === button) {
        if (open.pinned) {
          closePopover();
        } else {
          open.pinned = true;
        }
      } else {
        openPopover(button, true);
      }
    });
    return button;
  }

  /* Turn each span[data-term] under root into a control. A span inside a link, button,
     summary, option, label or heading stays text. A span[data-gloss] gets its gloss. */
  function upgrade(root) {
    var scope = root && root.querySelectorAll ? root : document;
    Array.prototype.forEach.call(scope.querySelectorAll("span[data-gloss]"), function (span) {
      annotate(span, span.getAttribute("data-gloss"));
    });
    var spans = Array.prototype.slice.call(scope.querySelectorAll("span[data-term]"));
    spans.forEach(function (span) {
      var key = span.getAttribute("data-term");
      if (!known(key) || span.closest(FORBIDDEN) || inHeading(span) || !span.parentNode) return;
      span.parentNode.replaceChild(control(key, span.textContent), span);
    });
  }

  function escapeRegExp(value) {
    return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  }

  /* Wrap the first whole-word match of a fixed word in the text of element. Used only at the
     fixed call sites of render.js. Does nothing when the key is unknown, the element is in a
     forbidden container, or the word is not found. */
  function wrapWord(element, word, key) {
    if (!element || typeof word !== "string" || word === "" || !known(key)) return false;
    if (element.closest(FORBIDDEN) || inHeading(element) || element.querySelector(".term-btn")) return false;
    var pattern = new RegExp("(^|[^\\w-])(" + escapeRegExp(word) + ")(?![\\w-])");
    var walker = document.createTreeWalker(element, global.NodeFilter.SHOW_TEXT);
    var node = walker.nextNode();
    while (node) {
      var match = pattern.exec(node.nodeValue);
      if (match) {
        var start = match.index + match[1].length;
        var after = node.splitText(start + word.length);
        var middle = node.splitText(start);
        middle.parentNode.replaceChild(control(key, word), middle);
        return after !== null;
      }
      node = walker.nextNode();
    }
    return false;
  }

  R.terms = {
    configure: configure,
    control: control,
    gloss: gloss,
    annotate: annotate,
    upgrade: upgrade,
    wrapWord: wrapWord,
    closeAll: closePopover
  };
})(window);
