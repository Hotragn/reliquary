/*
 * api.js: Live_Mode fetch wrappers for the Crypt_API.
 *
 * Used only when the page config says mode "live". Export_Mode never calls
 * anything in this file. The wrappers return the JSON that the server built
 * with view.py, unchanged.
 *
 * Raise and preview requests are POSTs that carry the Session_Token in the
 * X-Reliquary-Session-Token header and a JSON body of exactly {"paths": [...]}.
 * There is no overwrite field, option or parameter anywhere in this file.
 */
(function (global) {
  "use strict";

  var R = (global.Reliquary = global.Reliquary || {});

  var TOKEN_HEADER = "X-Reliquary-Session-Token";
  var DEFAULT_BASE = "/api";
  var MAX_ECHOED_CHARS = 200;

  var state = { base: DEFAULT_BASE, token: "" };

  /* Error with a message that is safe to show: fixed words, the server's
     short error text, an HTTP status and an Event_Id. Never a response body. */
  function ApiError(message, status) {
    this.name = "ApiError";
    this.message = message;
    this.status = status;
  }
  ApiError.prototype = Object.create(Error.prototype);
  ApiError.prototype.constructor = ApiError;

  /* The base must be a path on this origin, so the token cannot be sent to
     another host through a bad config value. */
  function safeBase(value) {
    if (typeof value !== "string") return DEFAULT_BASE;
    if (value.charAt(0) !== "/" || value.charAt(1) === "/") return DEFAULT_BASE;
    if (value.indexOf("\\") !== -1 || value.indexOf("..") !== -1) return DEFAULT_BASE;
    return value.replace(/\/+$/, "") || DEFAULT_BASE;
  }

  function configure(config) {
    var cfg = config || {};
    state.base = safeBase(cfg.apiBase);
    state.token = typeof cfg.sessionToken === "string" ? cfg.sessionToken : "";
  }

  function clip(text) {
    return String(text).slice(0, MAX_ECHOED_CHARS);
  }

  function errorMessage(json, status) {
    var text = "Error: the request failed";
    if (json && typeof json === "object" && typeof json.error === "string") {
      text = "Error: " + clip(json.error);
      if (typeof json.event_id === "string") {
        text += " (" + clip(json.event_id) + ")";
      }
    }
    return text + " [HTTP " + status + "]";
  }

  function onlyStrings(paths) {
    var out = [];
    var source = Array.isArray(paths) ? paths : [];
    for (var i = 0; i < source.length; i += 1) {
      if (typeof source[i] === "string") out.push(source[i]);
    }
    return out;
  }

  /* One request. GET carries no body. POST carries the token and {"paths": [...]}. */
  async function request(method, path, paths) {
    var url = state.base + path;
    var init = {
      method: method,
      cache: "no-store",
      credentials: "same-origin",
      headers: { Accept: "application/json" }
    };
    if (method === "POST") {
      init.headers["Content-Type"] = "application/json";
      init.headers[TOKEN_HEADER] = state.token;
      init.body = JSON.stringify({ paths: onlyStrings(paths) });
    }

    var response;
    try {
      response = await fetch(url, init);
    } catch (networkError) {
      throw new ApiError("Error: could not reach the crypt server for " + clip(path), 0);
    }

    var json = null;
    try {
      json = JSON.parse(await response.text());
    } catch (parseError) {
      json = null;
    }

    if (!response.ok) {
      throw new ApiError(errorMessage(json, response.status), response.status);
    }
    if (json === null || typeof json !== "object" || Array.isArray(json)) {
      throw new ApiError("Error: unreadable response for " + clip(path), response.status);
    }
    return json;
  }

  function graveUrl(eventId, suffix) {
    return "/graves/" + encodeURIComponent(eventId) + (suffix || "");
  }

  /* GET /api/graves?status=...&limit=... */
  function listGraves(status, limit) {
    var query = [];
    if (typeof status === "string" && status !== "") {
      query.push("status=" + encodeURIComponent(status));
    }
    if (typeof limit === "number" && isFinite(limit)) {
      query.push("limit=" + encodeURIComponent(String(Math.floor(limit))));
    }
    return request("GET", "/graves" + (query.length ? "?" + query.join("&") : ""));
  }

  /* GET /api/graves/ID */
  function getGrave(eventId) {
    return request("GET", graveUrl(eventId));
  }

  /* POST /api/graves/ID/preview with {"paths": [...]} */
  function previewRaise(eventId, paths) {
    return request("POST", graveUrl(eventId, "/preview"), paths);
  }

  /* POST /api/graves/ID/raise with {"paths": [...]} */
  function raise(eventId, paths) {
    return request("POST", graveUrl(eventId, "/raise"), paths);
  }

  R.api = {
    configure: configure,
    listGraves: listGraves,
    getGrave: getGrave,
    previewRaise: previewRaise,
    raise: raise,
    ApiError: ApiError
  };
})(window);
