/*
 * app.js: mode selection, wiring and the Raise flow.
 *
 * The embedded config is read once at startup. mode "live" uses api.js.
 * Anything else, including an unparsable or placeholder config, is export mode
 * and uses data.js only. Export mode sends no POST and keeps Raise disabled.
 *
 * Raise flow: preview first (POST), then a separate confirm (POST) with only
 * the checked paths, confirm disabled while a request is in flight, one ARIA
 * announcement, then exactly one reload of the Grave. The client never sends an
 * extra request field and holds no restore logic: the server decides every outcome.
 *
 * First-time visitor guide (Requirement 27): after the list file loads, render.renderGuide shows
 * the Glossary in both modes and the intro, strip and footer lines in Export_Mode only, and
 * story.init wires the Story in Export_Mode only. The Scope_Control keeps the list on the Story
 * Grave until the visitor asks for all Graves or picks a Status.
 */
(function (global) {
  "use strict";

  var R = global.Reliquary;
  var api = R.api;
  var data = R.data;
  var render = R.render;
  var byId = render.byId;

  var LIST_LIMIT = 500;
  var EMPTY_FILTER_FALLBACK = "No recorded destructive commands match this status.";
  var EVENT_ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;
  var FOCUSABLE =
    "a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), " +
    "textarea:not([disabled]), [tabindex]:not([tabindex='-1'])";

  var state = {
    mode: "export",
    filter: "",
    scope: "all", // "story" shows the Story Grave alone (Export_Mode with a Story), "all" shows the filtered list
    story: null, // the Story object of the data, or null
    scopeData: null, // the scope texts of the data, or null
    guideDone: false,
    exportList: null, // parsed data/graves.json, once loaded
    exportMeta: null,
    listToken: 0,
    detailToken: 0,
    pending: 0,
    loadErrors: {}, // key -> message
    loadErrorOrder: [],
    view: "list",
    detail: null,
    openLink: null,
    raise: null, // state of the open Raise dialog, or null
    raiseStarting: false,
    defaultNothingText: ""
  };

  // ------------------------------------------------------------------ config

  /* Read the embedded config once. Not "live" with a valid object means export. */
  function readConfig() {
    var node = byId("reliquary-config");
    var parsed = null;
    try {
      parsed = JSON.parse(node ? node.textContent : "");
    } catch (parseError) {
      parsed = null;
    }
    if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) {
      return { mode: "export" };
    }
    if (parsed.mode === "live") {
      return { mode: "live", apiBase: parsed.api_base, sessionToken: parsed.session_token };
    }
    return { mode: "export", dataBase: parsed.data_base };
  }

  // ----------------------------------------------------------- small helpers

  function setLoading(delta) {
    state.pending = Math.max(0, state.pending + delta);
    byId("loading").hidden = state.pending === 0;
  }

  function setLoadError(key, message) {
    if (!Object.prototype.hasOwnProperty.call(state.loadErrors, key)) {
      state.loadErrorOrder.push(key);
    }
    state.loadErrors[key] = message;
    showLoadErrors();
  }

  function clearLoadError(key) {
    if (!Object.prototype.hasOwnProperty.call(state.loadErrors, key)) return;
    delete state.loadErrors[key];
    state.loadErrorOrder = state.loadErrorOrder.filter(function (k) {
      return k !== key;
    });
    showLoadErrors();
  }

  function showLoadErrors() {
    var messages = state.loadErrorOrder.map(function (key) {
      return state.loadErrors[key];
    });
    render.renderLoadErrors(byId("load-errors"), byId("load-error-list"), messages);
  }

  /* Polite announcement for assistive technology. Cleared first so that the
     same text said twice is still announced. */
  function announce(message) {
    var region = byId("live-region");
    region.textContent = "";
    global.setTimeout(function () {
      region.textContent = message;
    }, 50);
  }

  function errorText(error) {
    return error && typeof error.message === "string" ? error.message : "Error: the request failed";
  }

  function showView(name) {
    state.view = name;
    byId("list-view").hidden = name !== "list";
    byId("detail-view").hidden = name !== "detail";
  }

  // --------------------------------------------------------------- list view

  /* The Scope_Control exists only in Export_Mode with a Story and its scope texts. It keeps focus
     when pressed, because only its text changes. */
  function updateScopeToggle() {
    var button = byId("scope-toggle");
    var scope = state.scopeData;
    var usable =
      state.mode === "export" &&
      scope !== null &&
      typeof scope.show_all_label === "string" &&
      typeof scope.show_story_label === "string";
    button.hidden = !usable;
    if (usable) button.textContent = state.scope === "story" ? scope.show_all_label : scope.show_story_label;
  }

  function scopeCountText() {
    var texts = state.scopeData && state.scopeData.texts;
    if (state.mode !== "export" || !texts || typeof texts !== "object") return "";
    var key = state.scope === "story" ? "story" : state.filter === "" ? "all" : state.filter;
    return typeof texts[key] === "string" ? texts[key] : "";
  }

  function isObjectValue(value) {
    return value !== null && typeof value === "object" && !Array.isArray(value);
  }

  /* Read the guide parts of the list file once, then render them and wire the Story. */
  function startGuide(list) {
    if (state.guideDone) return;
    state.guideDone = true;
    render.renderGuide(list, state.mode);
    if (state.mode !== "export") return;
    state.story = isObjectValue(list.story) ? list.story : null;
    state.scopeData = state.story !== null && isObjectValue(list.scope) ? list.scope : null;
    state.scope = state.scopeData !== null ? "story" : "all";
    if (state.story !== null) R.story.init(state.story);
  }

  function applyList(result) {
    var graves = Array.isArray(result.graves) ? result.graves : [];
    render.renderGraveList(byId("grave-list"), graves);
    render.renderListErrors(byId("list-errors-wrap"), byId("list-errors"), result.errors);
    render.renderHero(byId("hero-plaque"), result.loaded === false ? null : result.hero);
    byId("list-count").textContent = typeof result.count_text === "string" ? result.count_text : "";
    updateScopeToggle();

    var empty = byId("list-empty");
    if (result.loaded === false) {
      empty.hidden = true; // a failed load must not say that nothing is recorded
    } else {
      if (typeof result.empty_text === "string" && result.empty_text !== "") {
        empty.textContent = result.empty_text;
      }
      empty.hidden = graves.length > 0;
    }
  }

  async function loadListLive(token) {
    var result = null;
    try {
      result = await api.listGraves(state.filter, LIST_LIMIT);
      clearLoadError("list");
    } catch (error) {
      setLoadError("list", errorText(error));
    }
    if (token !== state.listToken) return;
    if (result === null) {
      applyList({ graves: [], errors: [], count_text: "", loaded: false });
    } else {
      result.loaded = true;
      startGuide(result);
      applyList(result);
    }
  }

  /* The figures of an export come from the data: all Graves, or those of the chosen Status
     (hero_by_status, written by the Export_Builder with the same view.py function). */
  function exportHero(list, filter) {
    if (filter === "") return list.hero;
    var by = list.hero_by_status;
    return by && typeof by === "object" ? by[filter] : null;
  }

  async function loadListExport(token) {
    if (state.exportList === null) {
      var loaded = await data.loadList();
      if (loaded.error) {
        setLoadError(loaded.file, loaded.error);
      } else {
        clearLoadError(loaded.file);
        state.exportList = loaded.data;
        state.exportMeta = {
          export_time: loaded.data.export_time, redacted: loaded.data.redacted, banner_text: loaded.data.banner_text
        };
        render.renderExportBanner(byId("export-banner"), byId("export-banner-text"), state.exportMeta);
        startGuide(loaded.data);
      }
    }
    if (token !== state.listToken) return;
    if (state.exportList === null) {
      applyList({ graves: [], errors: [], count_text: "", loaded: false });
      return;
    }
    var all = state.exportList.graves;
    var shown = all.filter(function (g) {
      if (state.scope === "story") return g && state.story && g.event_id === state.story.event_id;
      return state.filter === "" || (g && g.status === state.filter);
    });
    if (state.scope === "story" && shown.length === 0) {
      // The Story Grave is not in the list file: never show an empty list under a Story count.
      state.scope = "all";
      shown = all;
    }
    applyList({
      graves: shown,
      errors: state.exportList.errors,
      count_text: scopeCountText(),
      loaded: true,
      hero: exportHero(state.exportList, state.filter),
      empty_text: all.length > 0 && state.filter !== "" ? EMPTY_FILTER_FALLBACK : state.exportList.empty_text
    });
  }

  async function loadList() {
    state.listToken += 1;
    var token = state.listToken;
    setLoading(1);
    try {
      if (state.mode === "live") {
        await loadListLive(token);
      } else {
        await loadListExport(token);
      }
    } finally {
      setLoading(-1);
    }
  }

  // ------------------------------------------------------------- detail view

  async function fetchGraveLive(eventId) {
    try {
      var grave = await api.getGrave(eventId);
      return { file: "grave:" + eventId, data: grave, error: null };
    } catch (error) {
      return { file: "grave:" + eventId, data: null, error: errorText(error) };
    }
  }

  async function fetchGraveExport(eventId) {
    return data.loadGrave(eventId);
  }

  function fetchGrave(eventId) {
    return state.mode === "live" ? fetchGraveLive(eventId) : fetchGraveExport(eventId);
  }

  function applyDetail(grave) {
    state.detail = grave;
    render.renderDetail(grave);
    render.renderRaiseControl(byId("raise-button"), byId("raise-note"), grave, state.mode === "export");
  }

  async function openGrave(eventId, moveFocus) {
    state.detailToken += 1;
    var token = state.detailToken;
    setLoading(1);
    var result;
    try {
      result = await fetchGrave(eventId);
    } finally {
      setLoading(-1);
    }
    if (token !== state.detailToken) return;

    if (result.error) {
      setLoadError(result.file, result.error);
      state.detail = null;
      global.location.hash = "#/";
      return;
    }
    clearLoadError(result.file);
    applyDetail(result.data);
    showView("detail");
    if (moveFocus) byId("detail-heading").focus();
  }

  /* Exactly one reload of the Grave after a completed Raise. The Raise button
     and the dialog stay as they are, so focus is not disturbed. */
  async function reloadGraveOnce(eventId) {
    var result = await fetchGrave(eventId);
    if (state.raise === null && state.view !== "detail") return;
    if (result.error) {
      setLoadError(result.file, result.error);
      return result.error;
    }
    clearLoadError(result.file);
    if (state.detail && state.detail.event_id === eventId) applyDetail(result.data);
    return null;
  }

  // ----------------------------------------------------------------- routing

  function parseRoute() {
    var hash = global.location.hash || "";
    var prefix = "#/grave/";
    if (hash.indexOf(prefix) !== 0) return { name: "list" };
    var id;
    try {
      id = decodeURIComponent(hash.slice(prefix.length));
    } catch (decodeError) {
      return { name: "invalid" };
    }
    return EVENT_ID_PATTERN.test(id) ? { name: "grave", id: id } : { name: "invalid" };
  }

  function route(moveFocus) {
    if (state.raise !== null && !state.raise.busy) closeRaiseDialog();
    var target = parseRoute();
    if (target.name === "grave") {
      openGrave(target.id, moveFocus);
      return;
    }
    state.detailToken += 1; // drop any detail load that is still running
    if (target.name === "invalid") {
      setLoadError("route", "Error: the address does not name a recorded destructive command.");
    } else {
      clearLoadError("route");
    }
    var wasDetail = state.view === "detail";
    showView("list");
    if (wasDetail && moveFocus) {
      var link = state.openLink;
      if (link && document.body.contains(link)) {
        link.focus();
      } else {
        byId("main").focus();
      }
    }
  }

  // -------------------------------------------------------------- Raise flow

  function dialogNode() {
    return byId("raise-dialog");
  }

  /* A row is selected when the user ticked it and it is a captured file of this
     Grave (skipped files and unknown paths cannot be selected). */
  function rowSelected(row) {
    return row.entry.selectable !== false && row.input.checked;
  }

  function selectionAllows() {
    var r = state.raise;
    if (r === null || r.confirmAllowed !== true) return false;
    return r.rows.some(function (row) {
      return rowSelected(row) && row.entry.outcome === "restored_verified";
    });
  }

  /* Confirm is enabled only when the preview allowed it and the current
     selection still includes a file that would be restored. It is always
     disabled while a request is in flight and after the Raise has finished. */
  function updateRaiseControls() {
    var r = state.raise;
    if (r === null) return;
    var selectionOk = selectionAllows();
    var confirm = byId("raise-confirm");
    var disabled = !selectionOk || r.busy || r.done;
    confirm.disabled = disabled;
    if (disabled) {
      confirm.setAttribute("aria-disabled", "true");
    } else {
      confirm.removeAttribute("aria-disabled");
    }
    byId("raise-nothing").hidden = selectionOk || r.done;
    byId("raise-close").disabled = r.busy;
    byId("raise-done").disabled = r.busy;
    r.rows.forEach(function (row) {
      row.input.disabled = row.entry.selectable === false || r.busy || r.done;
    });
  }

  /* Before the Raise finishes the dialog offers Confirm and Cancel. When it has finished it
     offers one Close action and nothing else, so the focus trap has a single stop. */
  function setDialogDone(done) {
    byId("raise-confirm").hidden = done;
    byId("raise-close").hidden = done;
    byId("raise-done").hidden = !done;
  }

  /* The ghost is decorative and lives in the dialog, so it is in the top layer with it. */
  function clearGhost() {
    var slot = byId("raise-ghost-slot");
    render.clear(slot);
    slot.hidden = true;
  }

  function focusables(root) {
    return Array.prototype.filter.call(root.querySelectorAll(FOCUSABLE), function (node) {
      return !node.hidden && node.getClientRects().length > 0;
    });
  }

  /* Keep Tab and Shift+Tab inside the dialog. Native showModal already makes
     the rest of the page inert, this also covers the fallback and the wrap-around. */
  function onDialogKeydown(event) {
    var dialog = dialogNode();
    if (event.key === "Escape" && state.raise !== null && !dialog.showModal) {
      event.preventDefault();
      closeRaiseDialog();
      return;
    }
    if (event.key !== "Tab") return;
    var nodes = focusables(dialog);
    if (nodes.length === 0) {
      event.preventDefault();
      byId("raise-dialog-title").focus();
      return;
    }
    var first = nodes[0];
    var last = nodes[nodes.length - 1];
    var active = document.activeElement;
    if (!dialog.contains(active)) {
      event.preventDefault();
      first.focus();
    } else if (event.shiftKey && (active === first || active === byId("raise-dialog-title"))) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && active === last) {
      event.preventDefault();
      first.focus();
    }
  }

  function openDialog() {
    var dialog = dialogNode();
    var title = byId("raise-dialog-title");
    title.setAttribute("tabindex", "-1");
    if (typeof dialog.showModal === "function") {
      dialog.showModal();
      state.raise.fallback = false;
    } else {
      // No <dialog> support: show it with the open attribute and make the page inert.
      dialog.setAttribute("open", "");
      state.raise.fallback = true;
      var shell = document.querySelector(".shell");
      if (shell) shell.setAttribute("inert", "");
    }
    title.focus();
  }

  function restoreFocusAfterDialog() {
    var button = byId("raise-button");
    if (button && !button.disabled) {
      button.focus();
    } else {
      byId("detail-heading").focus();
    }
  }

  /* Runs once per close, whether closed by a button, Escape or code. */
  function onDialogClosed() {
    if (state.raise === null) return;
    var wasFallback = state.raise.fallback;
    state.raise = null;
    if (wasFallback) {
      var shell = document.querySelector(".shell");
      if (shell) shell.removeAttribute("inert");
    }
    render.clear(byId("raise-entries"));
    render.clear(byId("raise-results"));
    byId("raise-results").hidden = true;
    byId("raise-warnings").hidden = true;
    byId("raise-status").textContent = "";
    byId("raise-nothing").hidden = true;
    setDialogDone(false);
    byId("raise-close").disabled = false;
    byId("raise-done").disabled = false;
    clearGhost();
    render.renderHeadExplanation(null);
    restoreFocusAfterDialog();
  }

  function closeRaiseDialog() {
    if (state.raise === null || state.raise.busy) return;
    var dialog = dialogNode();
    if (dialog.open && typeof dialog.close === "function" && !state.raise.fallback) {
      dialog.close(); // fires the close event, which runs onDialogClosed
    }
    if (state.raise !== null) {
      dialog.removeAttribute("open");
      onDialogClosed();
    }
  }

  function showPreview(eventId, preview) {
    var nothing = byId("raise-nothing");
    var disabledText = typeof preview.raise_disabled_text === "string" ? preview.raise_disabled_text : "";
    var nothingText = typeof preview.nothing_text === "string" ? preview.nothing_text : "";
    var message = preview.raise_disabled === true && disabledText !== "" ? disabledText : nothingText;
    nothing.textContent = message !== "" ? "Warning: " + message : state.defaultNothingText;

    state.raise = {
      id: eventId,
      preview: preview,
      rows: [],
      busy: false,
      done: false,
      ghost: false,
      fallback: false,
      confirmAllowed: preview.confirm_enabled === true && preview.raise_disabled !== true
    };

    byId("raise-overwrite-note").textContent =
      typeof preview.existing_files_note === "string" ? preview.existing_files_note : "";
    byId("raise-counts").textContent = typeof preview.counts_text === "string" ? preview.counts_text : "";
    render.renderHeadExplanation(preview);
    state.raise.rows = render.renderRaiseEntries(byId("raise-entries"), preview, updateRaiseControls);
    render.clear(byId("raise-results"));
    byId("raise-results").hidden = true;
    byId("raise-warnings").hidden = true;
    byId("raise-status").textContent = "";
    setDialogDone(false);
    clearGhost();
    render.renderDialogHeader(state.detail);
    updateRaiseControls();
    openDialog();
  }

  /* Step 1: ask for the preview. Nothing is restored here. */
  async function onRaiseClick() {
    var button = byId("raise-button");
    if (state.mode !== "live" || button.disabled || state.raiseStarting || state.raise !== null) return;
    var grave = state.detail;
    if (grave === null || typeof grave.event_id !== "string") return;

    state.raiseStarting = true;
    button.setAttribute("aria-disabled", "true"); // keeps focus, unlike disabled
    byId("raise-note").textContent = "Loading the Raise preview.";
    var paths = (Array.isArray(grave.captured_files) ? grave.captured_files : [])
      .map(function (file) {
        return file && file.path;
      })
      .filter(function (path) {
        return typeof path === "string";
      });

    var preview = null;
    var failure = "";
    try {
      preview = await api.previewRaise(grave.event_id, paths);
    } catch (error) {
      failure = errorText(error);
    }
    state.raiseStarting = false;
    button.removeAttribute("aria-disabled");
    byId("raise-note").textContent = failure;
    if (failure !== "") {
      announce(failure);
      return;
    }
    if (state.detail === null || state.detail.event_id !== grave.event_id) return;
    showPreview(grave.event_id, preview);
  }

  /* Step 2: a separate confirm. Only the checked paths are sent. */
  async function onConfirmClick() {
    var r = state.raise;
    if (state.mode !== "live" || r === null || r.busy || r.done || !selectionAllows()) return;

    var paths = r.rows
      .filter(rowSelected)
      .map(function (row) {
        return row.entry.path;
      })
      .filter(function (path) {
        return typeof path === "string";
      });

    r.busy = true; // set before any await so a second click cannot start another request
    updateRaiseControls();
    byId("raise-dialog-title").focus(); // the confirm button is now disabled
    byId("raise-status").textContent = "Raising files. Please wait.";

    var response = null;
    var failure = "";
    try {
      response = await api.raise(r.id, paths);
    } catch (error) {
      failure = errorText(error);
    }

    r.busy = false;
    if (failure !== "") {
      byId("raise-status").textContent = failure;
      announce(failure);
      updateRaiseControls();
      var again = byId("raise-confirm");
      if (!again.disabled) again.focus();
      return;
    }

    r.done = true;
    r.ghost = response.ghost === true; // decorative only
    var announcement =
      typeof response.announcement === "string" && response.announcement !== ""
        ? response.announcement
        : "Restore finished.";
    byId("raise-status").textContent = announcement;
    announce(announcement);
    render.renderRaiseWarnings(byId("raise-warnings"), response.warnings);
    render.renderRaiseResults(byId("raise-results"), response);
    // The ghost rises inside the dialog as soon as the result is shown, above the backdrop.
    if (r.ghost) render.showGhost(byId("raise-ghost-slot"));
    setDialogDone(true);
    updateRaiseControls();
    byId("raise-done").focus(); // Confirm and Cancel are hidden now, Close is the only action

    var reloadError = await reloadGraveOnce(r.id);
    if (reloadError) {
      byId("raise-status").textContent = announcement + " " + reloadError;
    }
  }

  // ----------------------------------------------------------------- startup

  function start() {
    var config = readConfig();
    state.mode = config.mode;
    document.body.setAttribute("data-mode", config.mode);
    state.defaultNothingText = byId("raise-nothing").textContent;

    if (config.mode === "live") {
      api.configure(config);
    } else {
      data.configure(config);
      render.renderExportBanner(byId("export-banner"), byId("export-banner-text"), null);
    }

    byId("filter-form").addEventListener("submit", function (event) {
      event.preventDefault();
    });
    byId("status-filter").addEventListener("change", function (event) {
      state.filter = event.target.value;
      if (state.filter !== "") state.scope = "all"; // a Status choice shows every Grave of that Status
      loadList();
    });
    byId("scope-toggle").addEventListener("click", function () {
      state.scope = state.scope === "story" ? "all" : "story";
      state.filter = "";
      byId("status-filter").value = "";
      loadList();
    });
    byId("grave-list").addEventListener("click", function (event) {
      var target = event.target;
      if (target && target.classList && target.classList.contains("grave-open")) {
        state.openLink = target;
      }
    });
    byId("back-button").addEventListener("click", function () {
      global.location.hash = "#/";
    });
    byId("raise-button").addEventListener("click", onRaiseClick);
    byId("raise-confirm").addEventListener("click", onConfirmClick);
    byId("raise-close").addEventListener("click", closeRaiseDialog);
    byId("raise-done").addEventListener("click", closeRaiseDialog);

    var dialog = dialogNode();
    dialog.addEventListener("keydown", onDialogKeydown);
    dialog.addEventListener("close", onDialogClosed);
    dialog.addEventListener("cancel", function (event) {
      if (state.raise !== null && state.raise.busy) event.preventDefault();
    });
    global.addEventListener("hashchange", function () {
      route(true);
    });

    loadList();
    route(false);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start);
  } else {
    start();
  }
})(window);
