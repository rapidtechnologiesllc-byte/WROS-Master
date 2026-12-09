// Dates and times picked "in a time zone" (reported issue #2, 2026-12-08: scheduling ignored the chosen time zone and
// read the time in the scheduler's own browser zone). The zone list is the browser's IANA list, not a fixed one.

const offsetMs = (instant, timeZone) => {
  const parts = {};
  new Intl.DateTimeFormat("en-US", {
    timeZone, hourCycle: "h23", year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit",
  }).formatToParts(instant).forEach((p) => { parts[p.type] = p.value; });
  const asUtc = Date.UTC(+parts.year, +parts.month - 1, +parts.day, +parts.hour, +parts.minute, +parts.second);
  return asUtc - Math.floor(instant.getTime() / 1000) * 1000;
};

// "2026-12-11", "21:30", "Asia/Kolkata" -> the Date of that wall-clock time in that zone (null when incomplete)
export const zonedToDate = (date, time, timeZone) => {
  if (!date || !time || !timeZone) return null;
  const [y, mo, d] = date.split("-").map(Number);
  const [h, mi] = time.split(":").map(Number);
  if ([y, mo, d, h, mi].some((n) => Number.isNaN(n))) return null;
  const wall = Date.UTC(y, mo - 1, d, h, mi);
  let instant = wall - offsetMs(new Date(wall), timeZone);
  const corrected = offsetMs(new Date(instant), timeZone); // across a DST change the first guess is an hour off
  if (wall - corrected !== instant) instant = wall - corrected;
  return new Date(instant);
};

export const browserTimeZone = () => Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";

export const timeZoneOptions = (...wanted) => {
  const all = typeof Intl.supportedValuesOf === "function" ? Intl.supportedValuesOf("timeZone") : [];
  return [...new Set([...wanted.filter(Boolean), ...all])];
};

// "11:00 AM CST": a stored time shown in a zone (this computer's by default), the zone named, so a person who
// travels sees the right hour and knows which zone it is in (CEO 2026-12-09).
export function timeInZone(value, timeZone, withZone = true) {
  if (!value) return "-";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "-";
  const options = { hour: "numeric", minute: "2-digit", ...(timeZone ? { timeZone } : {}) };
  if (withZone) options.timeZoneName = "short";
  return date.toLocaleTimeString("en-US", options);
}

export function dateInZone(value, timeZone) {
  if (!value) return "-";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "-";
  return date.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", ...(timeZone ? { timeZone } : {}) });
}
