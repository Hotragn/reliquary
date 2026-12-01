/*
 * time.js: local time display for every timestamp the crypt shows.
 *
 * The API and the exported data keep the raw UTC value exactly as recorded.
 * This file converts for display only, with the built-in Date and Intl
 * facilities of the user agent. It loads no library and makes no request.
 *
 * time.element(raw) returns a time element whose text is the viewer's local
 * time with the zone abbreviation as the user agent gives it, for example
 * "2026-03-02 14:05:09 EST". The raw value stays in the datetime attribute and
 * in the title attribute, and a visually hidden sentence repeats it for
 * assistive technology, because a title tooltip is not reliably announced.
 * A value that cannot be parsed is shown as recorded, with no zone and no error.
 *
 * Sorting and filtering never use this file: they work on the raw values.
 */
(function (global) {
  "use strict";

  var R = (global.Reliquary = global.Reliquary || {});

  // Date, time with optional seconds and fraction, optional zone (Z or offset).
  var STAMP = /^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})(?::(\d{2})(?:[.,](\d+))?)?\s*(Z|[+-]\d{2}(?::?\d{2})?)?$/i;

  /* Date does not reject a day such as February 30, it rolls over to March. A
     rolled over value would show a time that was never recorded, so the parts
     are checked first and such a value is shown raw instead. */
  function realCalendarTime(day, clock, seconds) {
    var d = day.split("-");
    var year = Number(d[0]);
    var month = Number(d[1]);
    var dayOfMonth = Number(d[2]);
    var hour = Number(clock.slice(0, 2));
    var minute = Number(clock.slice(3, 5));
    if (month < 1 || month > 12 || dayOfMonth < 1) return false;
    if (hour > 23 || minute > 59 || Number(seconds) > 59) return false;
    var probe = new Date(0);
    probe.setUTCFullYear(year, month, 0); // day 0 of next month is the last day of this one
    return dayOfMonth <= probe.getUTCDate();
  }

  /* Turn a recorded value into a Date, or null. A value without a zone is
     read as UTC, the way the recorder writes it. */
  function parse(raw) {
    if (typeof raw !== "string") return null;
    var m = STAMP.exec(raw.trim());
    if (m === null) return null;
    if (!realCalendarTime(m[1], m[2], m[3] === undefined ? "00" : m[3])) return null;
    var seconds = m[3] === undefined ? "00" : m[3];
    var millis = m[4] === undefined ? "" : "." + (m[4] + "00").slice(0, 3);
    var zone = m[5] === undefined ? "Z" : m[5].toUpperCase();
    if (zone !== "Z") {
      var digits = zone.slice(1).replace(":", "");
      if (digits.length === 2) digits += "00";
      zone = zone.charAt(0) + digits.slice(0, 2) + ":" + digits.slice(2);
    }
    var date = new Date(m[1] + "T" + m[2] + ":" + seconds + millis + zone);
    return isNaN(date.getTime()) ? null : date;
  }

  function partsOf(date) {
    var formatter = new Intl.DateTimeFormat(undefined, {
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hourCycle: "h23",
      timeZoneName: "short"
    });
    var found = {};
    formatter.formatToParts(date).forEach(function (part) {
      found[part.type] = part.value;
    });
    return found;
  }

  /* "YYYY-MM-DD HH:MM:SS ZONE" in the viewer's zone, or null when the value
     cannot be parsed or the user agent cannot format it. */
  function format(raw) {
    var date = parse(raw);
    if (date === null) return null;
    try {
      var p = partsOf(date);
      var zone = typeof p.timeZoneName === "string" ? p.timeZoneName : "";
      var day = p.year + "-" + p.month + "-" + p.day;
      var clock = p.hour + ":" + p.minute + ":" + p.second;
      if (!p.year || !p.month || !p.day || !p.hour || !p.minute || !p.second) return null;
      return day + " " + clock + (zone === "" ? "" : " " + zone);
    } catch (formatError) {
      return null;
    }
  }

  /* One time element. `fallback` is shown when there is no value at all. */
  function element(raw, fallback) {
    var hasValue = typeof raw === "string" && raw !== "";
    if (!hasValue) {
      return document.createTextNode(typeof fallback === "string" ? fallback : "not recorded");
    }
    var shown = format(raw);
    var node = document.createElement("time");
    node.className = "local-time";
    if (shown === null) {
      node.className = "local-time local-time-raw";
      node.textContent = raw;
      return node;
    }
    node.setAttribute("datetime", raw);
    node.setAttribute("title", raw);
    node.appendChild(document.createTextNode(shown));
    var spoken = document.createElement("span");
    spoken.className = "visually-hidden";
    spoken.textContent = " (recorded UTC value: " + raw + ")";
    node.appendChild(spoken);
    return node;
  }

  R.time = {
    parse: parse,
    format: format,
    element: element
  };
})(window);
