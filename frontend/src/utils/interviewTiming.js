// Where an interview is in time (CEO 2026-12-10): before it starts the card says when it is ("Interviewing in
// 14 hours, 22 minutes"), never that feedback is pending; once it is over, feedback is due.
import { useEffect, useState } from "react";

const MINUTE = 60 * 1000;

// "upcoming" before the start, "in_progress" until the end, "ended" after it (a missing end counts one hour)
export const interviewPhase = (startTime, endTime, now = Date.now()) => {
  const start = startTime ? new Date(startTime).getTime() : NaN;
  if (Number.isNaN(start)) return "ended";
  const parsedEnd = endTime ? new Date(endTime).getTime() : NaN;
  const end = Number.isNaN(parsedEnd) ? start + 60 * MINUTE : parsedEnd;
  if (now < start) return "upcoming";
  return now < end ? "in_progress" : "ended";
};

const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

// "14 hours, 22 minutes"; "3 days, 2 hours" from two days out; "less than a minute" at the very end
export const timeUntil = (startTime, now = Date.now()) => {
  const minutes = Math.floor((new Date(startTime).getTime() - now) / MINUTE);
  if (!(minutes > 0)) return "less than a minute";
  const days = Math.floor(minutes / (24 * 60));
  const hours = Math.floor((minutes % (24 * 60)) / 60);
  const mins = minutes % 60;
  if (days >= 2) return [plural(days, "day"), hours ? plural(hours, "hour") : null].filter(Boolean).join(", ");
  const totalHours = Math.floor(minutes / 60);
  return [totalHours ? plural(totalHours, "hour") : null, mins ? plural(mins, "minute") : null]
    .filter(Boolean).join(", ") || "less than a minute";
};

// the current time, moving on every minute, so a countdown and its phase stay right on an open screen
export const useNow = (everyMs = MINUTE) => {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), everyMs);
    return () => clearInterval(timer);
  }, [everyMs]);
  return now;
};
