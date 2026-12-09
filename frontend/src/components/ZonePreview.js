import { browserTimeZone, dateInZone, timeInZone, zonedToDate } from "../utils/zonedTime";

// Under a time typed in a chosen zone: what that is on this computer's clock and for the candidate, so nobody
// books 11:00 in one zone thinking of another (CEO 2026-12-09).
export default function ZonePreview({ date, time, timeZone, candidateTimeZone }) {
  const at = date && time && timeZone ? zonedToDate(date, time, timeZone) : null;
  if (!at || Number.isNaN(at.getTime())) return null;
  const mine = browserTimeZone();
  const lines = [];
  if (timeZone !== mine) lines.push(`On your clock: ${dateInZone(at, mine)}, ${timeInZone(at, mine)}`);
  if (candidateTimeZone && candidateTimeZone !== timeZone && candidateTimeZone !== mine) {
    lines.push(`For the candidate: ${dateInZone(at, candidateTimeZone)}, ${timeInZone(at, candidateTimeZone)}`);
  }
  if (!lines.length) lines.push(`${dateInZone(at, timeZone)}, ${timeInZone(at, timeZone)}`);
  return <div className="sm:col-span-2 text-xs text-gray-600">{lines.join(" · ")}</div>;
}
