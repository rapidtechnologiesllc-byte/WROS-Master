import { useCallback, useEffect, useRef, useState } from "react";
import { getMyInterviews } from "../services/api/interviews";
import { dateInZone, timeInZone } from "../utils/zonedTime";

// A pop-up (and a desktop notification when allowed) before an interview you are on, from this computer's own
// clock, so a time zone or a busy calendar never makes you miss it (CEO 2026-12-09).
const ALERT_MINUTES = [10, 1];
const RELOAD_MS = 5 * 60 * 1000;
const TICK_MS = 20 * 1000;

const seenKey = (id, start, minutes) => `interview-alert:${id}:${start}:${minutes}`;

export default function InterviewAlerts() {
  const [interviews, setInterviews] = useState([]);
  const [alerts, setAlerts] = useState([]);
  const loading = useRef(false);

  const load = useCallback(async () => {
    if (loading.current) return;
    loading.current = true;
    try {
      const data = await getMyInterviews("Scheduled");
      setInterviews(Array.isArray(data?.interviews) ? data.interviews : []);
    } catch (err) {
      // not every login sits on panels; the alerts are a convenience, the screens stay usable
      console.warn("[InterviewAlerts] could not load your interviews", err?.message);
    } finally {
      loading.current = false;
    }
  }, []);

  useEffect(() => {
    load();
    const id = setInterval(load, RELOAD_MS);
    return () => clearInterval(id);
  }, [load]);

  useEffect(() => {
    const check = () => {
      const now = Date.now();
      const due = [];
      for (const iv of interviews) {
        const start = new Date(iv?.start_time).getTime();
        if (!start || start < now - 5 * 60 * 1000) continue;
        const left = (start - now) / 60000;
        const minutes = ALERT_MINUTES.find((m) => left <= m);
        if (minutes === undefined) continue;
        const key = seenKey(iv.interview_id, iv.start_time, minutes);
        if (sessionStorage.getItem(key)) continue;
        sessionStorage.setItem(key, "1");
        due.push({ key, iv, left: Math.max(0, Math.round(left)) });
      }
      if (!due.length) return;
      setAlerts((current) => [...current, ...due]);
      if (typeof Notification !== "undefined" && Notification.permission === "granted") {
        due.forEach(({ iv, left }) => {
          const note = new Notification(`${iv.round_name || "Interview"} with ${iv.candidate_name} ${left ? `in ${left} min` : "now"}`, {
            body: `${dateInZone(iv.start_time)}, ${timeInZone(iv.start_time)}`,
            tag: `interview-${iv.interview_id}`,
          });
          if (iv.meeting_link) note.onclick = () => window.open(iv.meeting_link, "_blank", "noopener");
        });
      }
    };
    check();
    const id = setInterval(check, TICK_MS);
    return () => clearInterval(id);
  }, [interviews]);

  useEffect(() => {
    if (interviews.length && typeof Notification !== "undefined" && Notification.permission === "default") {
      Notification.requestPermission().catch(() => undefined);
    }
  }, [interviews.length]);

  if (!alerts.length) return null;
  return (
    <div className="fixed bottom-4 right-4 z-[60] flex w-80 flex-col gap-2">
      {alerts.map(({ key, iv, left }) => (
        <div key={key} role="alert" className="rounded-2xl border border-blue-200 bg-white p-4 shadow-xl">
          <div className="text-sm font-semibold text-gray-900">
            {iv.round_name || "Interview"} with {iv.candidate_name} {left ? `in ${left} min` : "now"}
          </div>
          <div className="mt-1 text-xs text-gray-600">{dateInZone(iv.start_time)}, {timeInZone(iv.start_time)} - {timeInZone(iv.end_time)}</div>
          <div className="mt-3 flex gap-2">
            {iv.meeting_link ? (
              <a href={iv.meeting_link} target="_blank" rel="noreferrer" className="rounded-xl bg-blue-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-blue-700">Join</a>
            ) : null}
            <a href={`/candidates/${iv.candidate_id}`} className="rounded-xl border border-gray-200 px-3 py-1.5 text-sm text-gray-700 hover:bg-gray-50">Profile</a>
            <button type="button" onClick={() => setAlerts((c) => c.filter((a) => a.key !== key))} className="ml-auto rounded-xl px-2 py-1.5 text-sm text-gray-500 hover:bg-gray-50">Dismiss</button>
          </div>
        </div>
      ))}
    </div>
  );
}
