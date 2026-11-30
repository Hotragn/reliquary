/*
 * data.js: Export_Mode loaders.
 *
 * Reads the static JSON files of an Export_Site: data/graves.json and
 * data/graves/ID.json. Every load resolves to {file, data, error}. It never
 * rejects, so one missing or unparsable file is reported by name while the
 * Graves that did load still render. This module sends GET requests only.
 */
(function (global) {
  "use strict";

  var R = (global.Reliquary = global.Reliquary || {});

  var DEFAULT_BASE = "data";
  var base = DEFAULT_BASE;

  /* A relative folder name only. Anything else falls back to "data". */
  function safeBase(value) {
    if (typeof value !== "string" || value === "") return DEFAULT_BASE;
    if (!/^[A-Za-z0-9_][A-Za-z0-9_\-\/]*$/.test(value)) return DEFAULT_BASE;
    return value.replace(/\/+$/, "") || DEFAULT_BASE;
  }

  function configure(config) {
    base = safeBase((config || {}).dataBase);
  }

  function listFile() {
    return base + "/graves.json";
  }

  function graveFile(eventId) {
    return base + "/graves/" + encodeURIComponent(eventId) + ".json";
  }

  function failure(file, reason) {
    return {
      file: file,
      data: null,
      error: "Error: could not load " + file + " (" + reason + ")"
    };
  }

  /* Load one JSON file. `check` returns a reason string when the parsed value
     has the wrong shape, or null when it is fine. */
  async function loadJson(file, check) {
    var response;
    try {
      response = await fetch(file, { method: "GET", cache: "no-store", credentials: "same-origin" });
    } catch (networkError) {
      return failure(file, "the file could not be fetched");
    }
    if (!response.ok) {
      return failure(file, "HTTP " + response.status);
    }
    var parsed;
    try {
      parsed = JSON.parse(await response.text());
    } catch (parseError) {
      return failure(file, "the file is not valid JSON");
    }
    var problem = check(parsed);
    if (problem) return failure(file, problem);
    return { file: file, data: parsed, error: null };
  }

  function isObject(value) {
    return value !== null && typeof value === "object" && !Array.isArray(value);
  }

  function checkList(value) {
    if (!isObject(value)) return "the file does not hold a list of recorded commands";
    if (!Array.isArray(value.graves)) return "the file has no list of recorded commands";
    return null;
  }

  function checkGrave(value) {
    if (!isObject(value)) return "the file does not hold one recorded command";
    if (typeof value.event_id !== "string") return "the file has no event id";
    return null;
  }

  /* data/graves.json: export_time, redacted, skipped_count and the live list shape. */
  function loadList() {
    return loadJson(listFile(), checkList);
  }

  /* data/graves/ID.json: the same shape as the live Grave detail. */
  function loadGrave(eventId) {
    return loadJson(graveFile(eventId), checkGrave);
  }

  R.data = {
    configure: configure,
    listFile: listFile,
    graveFile: graveFile,
    loadList: loadList,
    loadGrave: loadGrave
  };
})(window);
