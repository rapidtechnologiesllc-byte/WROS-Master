// My reported issues (2026-12-03): the issues I reported from Ask Flash -> Report an Issue, with their ticket number
// (#42), status and the activity on each. A fix comes back as "Ready for retest": I try it and press "It works"
// (closed as fixed) or "Still broken" (reopened, saying what still fails). Each step is also emailed to me; the
// emails link here with ?issue=<id>, which opens that issue.
import { useCallback, useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Card } from "../components/ui";
import { commentOnMyIssue, getMyIssue, listMyIssues, retestMyIssue } from "../services/api/defects";
import cx from "../utils/cx";
import { useSoftRefresh } from "../utils/softRefresh";
import {
  CLOSED_ISSUE_STATUSES, ISSUE_STATUS_LABELS, ISSUE_STATUS_STYLES, TRIAGE_STYLES, issueTime,
} from "../utils/issueStatus";

function StatusBadge({ status }) {
  return (
    <span className={cx("rounded px-2 py-0.5 text-xs", ISSUE_STATUS_STYLES[status])}>
      {ISSUE_STATUS_LABELS[status] || status}
    </span>
  );
}

function MyIssueDetail({ issueId, onChanged, onClose }) {
  const [issue, setIssue] = useState(null);
  const [comment, setComment] = useState("");
  const [note, setNote] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      setIssue(await getMyIssue(issueId));
    } catch (err) {
      setError(`Could not open the issue: ${err.message}`);
    }
  }, [issueId]);
  useSoftRefresh(load);

  useEffect(() => {
    load();
  }, [load]);

  const run = async (action) => {
    setBusy(true);
    setError("");
    try {
      setIssue(await action());
      onChanged();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  if (!issue) return <div className="p-4 text-sm text-gray-500">{error || "Loading..."}</div>;
  return (
    <div className="space-y-4 p-4">
      <div className="flex items-start justify-between gap-3">
        <div>
          <div className="text-xs text-gray-500">{issue.reference} · {issue.screen} · reported {issueTime(issue.created_at)}</div>
          <h3 className="text-base font-semibold text-gray-900">{issue.summary}</h3>
        </div>
        <button type="button" onClick={onClose} className="text-sm text-gray-500 hover:text-gray-800">Close</button>
      </div>
      {error ? <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">{error}</div> : null}
      <div className="flex flex-wrap items-center gap-3 text-xs">
        <StatusBadge status={issue.status} />
        <span className="text-gray-600">Severity: {issue.severity}{issue.blocking ? " · blocking" : ""}</span>
        <span className="text-gray-600">Being handled by: {issue.assignee_name || "not assigned yet"}</span>
      </div>
      <p className="whitespace-pre-wrap rounded-lg bg-gray-50 p-3 text-sm text-gray-800">{issue.description}</p>
      {issue.triage_verdict ? (
        <div className="space-y-1 rounded-lg border p-3 text-sm">
          <div className="text-xs">
            <span className="font-semibold text-gray-700">We checked it: </span>
            <span className={cx("rounded px-2 py-0.5", TRIAGE_STYLES[issue.triage_verdict])}>{issue.triage_label}</span>
            {issue.duplicate_of ? <span className="ml-2 text-gray-600">Same problem as {issue.duplicate_of}, fixed together.</span> : null}
          </div>
          {issue.triage_verdict === "NEEDS_INFO" ? (
            <div className="text-gray-700">We found no error on record for this. Please add the exact steps, what you expected and what you saw, below.</div>
          ) : issue.root_cause ? (
            <div className="text-gray-700"><span className="font-semibold">What we found:</span> {issue.root_cause}</div>
          ) : null}
        </div>
      ) : null}
      {issue.resolution ? (
        <div className="text-sm text-gray-700"><span className="font-semibold">What was done:</span> {issue.resolution}</div>
      ) : null}

      {issue.status === "READY_FOR_RETEST" ? (
        <div className="space-y-2 rounded-lg border border-sky-200 bg-sky-50 p-3">
          <div className="text-sm font-semibold text-sky-900">A fix is ready. Please try it again.</div>
          <textarea
            className="w-full rounded-lg border px-2 py-1.5 text-sm"
            rows={2}
            placeholder="If it is still broken, say what still goes wrong (optional when it works)"
            value={note}
            disabled={busy}
            onChange={(e) => setNote(e.target.value)}
          />
          <div className="flex gap-2">
            <button
              type="button"
              disabled={busy}
              className="rounded-lg bg-emerald-600 px-3 py-2 text-xs font-semibold text-white disabled:opacity-50"
              onClick={() => run(() => retestMyIssue(issue.id, true, note))}
            >
              It works: close it
            </button>
            <button
              type="button"
              disabled={busy || !note.trim()}
              title={note.trim() ? "" : "Say what still goes wrong first"}
              className="rounded-lg border border-rose-300 bg-white px-3 py-2 text-xs font-semibold text-rose-700 disabled:opacity-50"
              onClick={() => run(() => retestMyIssue(issue.id, false, note))}
            >
              Still broken: reopen it
            </button>
          </div>
        </div>
      ) : null}

      <div>
        <div className="mb-2 text-xs font-semibold text-gray-700">Activity</div>
        <ul className="space-y-2">
          {(issue.comments || []).map((c) => (
            <li
              key={c.id}
              className={cx("rounded-lg border px-3 py-2 text-sm", c.kind === "CHANGE" ? "bg-gray-50 text-gray-600" : "bg-white")}
            >
              <div className="text-xs text-gray-500">{c.author_name || "System"} · {issueTime(c.created_at)}</div>
              <div className="whitespace-pre-wrap">{c.body}</div>
            </li>
          ))}
          {!issue.comments?.length ? <li className="text-xs text-gray-500">No activity yet: it is in the queue.</li> : null}
        </ul>
        <div className="mt-2 flex gap-2">
          <textarea
            className="flex-1 rounded-lg border px-2 py-1.5 text-sm"
            rows={2}
            placeholder="Add detail (steps, what you expected)..."
            value={comment}
            disabled={busy}
            onChange={(e) => setComment(e.target.value)}
          />
          <button
            type="button"
            disabled={busy || !comment.trim()}
            className="self-end rounded-lg bg-gray-900 px-3 py-2 text-xs font-semibold text-white disabled:opacity-50"
            onClick={() => run(async () => {
              const data = await commentOnMyIssue(issue.id, comment);
              setComment("");
              return data;
            })}
          >
            Comment
          </button>
        </div>
      </div>
    </div>
  );
}

export default function MyReportedIssuesScreen() {
  const [searchParams, setSearchParams] = useSearchParams();
  const selected = Number(searchParams.get("issue")) || null;
  const [issues, setIssues] = useState([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  const select = (id) => setSearchParams(id ? { issue: String(id) } : {});

  const load = useCallback(async () => {
    try {
      const data = await listMyIssues();
      setIssues(data.issues || []);
      setError("");
    } catch (err) {
      setError(`Could not load your reported issues: ${err.message}`);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const waiting = issues.filter((i) => i.status === "READY_FOR_RETEST").length;
  return (
    <Card
      title="My reported issues"
      subtitle={`Issues you reported from Ask Flash, with their ticket numbers. ${waiting ? `${waiting} waiting for your retest.` : ""}`}
    >
      <div className="px-5 py-4">
        {error ? <div className="mb-3 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">{error}</div> : null}
        <div className="overflow-x-auto">
          <table className="min-w-full text-sm">
            <thead>
              <tr className="border-b text-left text-xs text-gray-500">
                <th className="px-2 py-2">Ticket number</th>
                <th className="px-2 py-2">Summary</th>
                <th className="px-2 py-2">Status</th>
                <th className="px-2 py-2">Reported</th>
                <th className="px-2 py-2">Updated</th>
              </tr>
            </thead>
            <tbody>
              {issues.map((i) => (
                <tr
                  key={i.id}
                  onClick={() => select(i.id)}
                  className={cx(
                    "cursor-pointer border-b hover:bg-gray-50",
                    selected === i.id && "bg-orange-50",
                    CLOSED_ISSUE_STATUSES.includes(i.status) && "text-gray-500",
                  )}
                >
                  <td className="whitespace-nowrap px-2 py-2 text-xs font-medium">{i.reference}</td>
                  <td className="min-w-[16rem] px-2 py-2">
                    <div className="font-medium text-gray-900">{i.summary}</div>
                    <div className="text-xs text-gray-500">{i.screen}</div>
                  </td>
                  <td className="px-2 py-2"><StatusBadge status={i.status} /></td>
                  <td className="whitespace-nowrap px-2 py-2 text-xs">{issueTime(i.created_at)}</td>
                  <td className="whitespace-nowrap px-2 py-2 text-xs">{issueTime(i.updated_at)}</td>
                </tr>
              ))}
              {!loading && !issues.length ? (
                <tr>
                  <td colSpan={5} className="px-2 py-8 text-center text-sm text-gray-500">
                    You have not reported any issues. Use Ask Flash → Report an Issue on any screen.
                  </td>
                </tr>
              ) : null}
            </tbody>
          </table>
        </div>
        {selected ? (
          <div className="mt-4 rounded-xl border">
            <MyIssueDetail issueId={selected} onChanged={load} onClose={() => select(null)} />
          </div>
        ) : null}
      </div>
    </Card>
  );
}
