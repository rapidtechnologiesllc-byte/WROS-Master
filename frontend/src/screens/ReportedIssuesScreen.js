// Reported issues (CEO 2026-11-27): every issue reported from Ask Flash -> Report an Issue, tracked in HRMS until it
// is fixed. Laid out like an issue log (key, summary, type, priority, status, reporter, assignee, created / updated);
// each issue opens with its description and a comment thread (status and assignee changes appear in it too).
// 2026-12-03: "Fixed" on someone else's report goes to "Ready for retest" and the reporter closes it; the reporter is
// emailed at each step. ?issue=<id> (from the emails) opens that issue.
// 2026-12-04: every report is triaged automatically (verdict, root cause, fix steps, evidence, same-failure link);
// the issue shows it, can run it again, and copies a fix brief to start the fix from.
import { useCallback, useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Card } from "../components/ui";
import {
  commentOnReportedIssue, getReportedIssue, listReportedIssues, retriageReportedIssue, updateReportedIssue,
} from "../services/api/defects";
import { getUserDirectory } from "../services/api/users";
import { hasPermission } from "../utils/permissionsRoleTemplate";
import cx from "../utils/cx";
import { useSoftRefresh } from "../utils/softRefresh";
import {
  CLOSED_ISSUE_STATUSES, ISSUE_PRIORITY_STYLES, ISSUE_STATUS_LABELS, ISSUE_STATUS_STYLES, TRIAGE_STYLES, issueTime,
} from "../utils/issueStatus";

const STATUS_LABELS = ISSUE_STATUS_LABELS;
const STATUS_STYLES = ISSUE_STATUS_STYLES;
const PRIORITY_STYLES = ISSUE_PRIORITY_STYLES;
const CLOSED = CLOSED_ISSUE_STATUSES;
const when = issueTime;

function TriagePanel({ issue, canEdit, busy, onRetriage }) {
  const [copied, setCopied] = useState("");
  const failures = issue.evidence?.failures || [];
  const copyBrief = async () => {
    try {
      await navigator.clipboard.writeText(issue.fix_brief);
      setCopied("Copied");
    } catch (err) {
      // the browser refused the clipboard: the brief is shown below to copy by hand
      console.error(`[ReportedIssues] could not copy the fix brief: ${err.message}`, err);
      setCopied("Copy blocked: see the brief below");
    }
    setTimeout(() => setCopied(""), 3000);
  };
  return (
    <div className="space-y-2 rounded-lg border p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <span className="font-semibold text-gray-700">Automatic triage</span>
          {issue.triage_verdict ? (
            <>
              <span className={cx("rounded px-2 py-0.5", TRIAGE_STYLES[issue.triage_verdict])}>{issue.triage_label}</span>
              <span className="text-gray-500">{(issue.triage_confidence || "").toLowerCase()} confidence · {when(issue.triaged_at)}</span>
            </>
          ) : <span className="text-gray-500">Not triaged yet</span>}
          {issue.duplicate_of ? <span className="rounded bg-orange-100 px-2 py-0.5 text-orange-800">Same failure as {issue.duplicate_of}</span> : null}
        </div>
        <div className="flex gap-2">
          {issue.fix_brief ? (
            <button type="button" onClick={copyBrief} className="rounded-lg border px-2 py-1 text-xs font-semibold text-gray-800">
              {copied || "Copy fix brief"}
            </button>
          ) : null}
          {canEdit ? (
            <button type="button" disabled={busy} onClick={onRetriage} className="rounded-lg border px-2 py-1 text-xs font-semibold text-gray-800 disabled:opacity-50">
              Run triage again
            </button>
          ) : null}
        </div>
      </div>
      {issue.root_cause ? <div className="text-sm text-gray-800"><span className="font-semibold">Root cause:</span> {issue.root_cause}</div> : null}
      {issue.fix_steps?.length ? (
        <ol className="list-decimal space-y-1 pl-5 text-sm text-gray-800">
          {issue.fix_steps.map((step) => <li key={step}>{step}</li>)}
        </ol>
      ) : null}
      {issue.fix_brief ? (
        <details className="text-xs text-gray-600">
          <summary className="cursor-pointer">Fix brief (everything needed to start the fix)</summary>
          <pre className="mt-1 whitespace-pre-wrap rounded bg-gray-50 p-2 font-mono">{issue.fix_brief}</pre>
        </details>
      ) : null}
      {failures.length ? (
        <details className="text-xs text-gray-600">
          <summary className="cursor-pointer">Evidence: {failures.length} failed call(s) before the report</summary>
          <ul className="mt-1 space-y-1">
            {failures.map((f, n) => (
              <li key={`${f.at}-${n}`} className="font-mono">
                {when(f.at)} · {f.source} · {f.method} {f.path} → {f.status} {f.error_type || ""} {f.message ? `· ${f.message.slice(0, 160)}` : ""}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
    </div>
  );
}

function IssueDetail({ issueId, people, onChanged, onClose }) {
  const [issue, setIssue] = useState(null);
  const [comment, setComment] = useState("");
  const [resolution, setResolution] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const canEdit = hasPermission("error-logs", "edit");

  const load = useCallback(async () => {
    try {
      const data = await getReportedIssue(issueId);
      setIssue(data);
      setResolution(data.resolution || "");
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
      const data = await action();
      if (data?.comments) {
        setIssue(data);
      } else {
        await load();
      }
      onChanged();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  if (!issue) {
    return <div className="p-4 text-sm text-gray-500">{error || "Loading..."}</div>;
  }
  return (
    <div className="space-y-4 p-4">
      <div className="flex items-start justify-between gap-3">
        <div>
          <div className="text-xs text-gray-500">
            {issue.reference}{issue.legacy_reference ? ` (formerly ${issue.legacy_reference})` : ""} · {issue.issue_type} · {issue.screen}
          </div>
          <h3 className="text-base font-semibold text-gray-900">{issue.summary}</h3>
        </div>
        <button type="button" onClick={onClose} className="text-sm text-gray-500 hover:text-gray-800">Close</button>
      </div>
      {error ? <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">{error}</div> : null}
      <div className="grid grid-cols-2 gap-3 text-xs sm:grid-cols-4">
        <div>
          <div className="text-gray-500">Status</div>
          <span className={cx("rounded px-2 py-0.5", STATUS_STYLES[issue.status])}>{STATUS_LABELS[issue.status]}</span>
        </div>
        <div>
          <div className="text-gray-500">Priority</div>
          <span className={PRIORITY_STYLES[issue.severity]}>{issue.severity}{issue.blocking ? " · blocking" : ""}</span>
        </div>
        <div><div className="text-gray-500">Reporter</div>{issue.reporter_name || "-"}</div>
        <div><div className="text-gray-500">Reported</div>{when(issue.created_at)}</div>
      </div>
      <div>
        <div className="mb-1 text-xs font-semibold text-gray-700">Description</div>
        <p className="whitespace-pre-wrap rounded-lg bg-gray-50 p-3 text-sm text-gray-800">{issue.description}</p>
      </div>
      <TriagePanel issue={issue} canEdit={canEdit} busy={busy} onRetriage={() => run(() => retriageReportedIssue(issue.id))} />
      {canEdit ? (
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <label className="text-xs text-gray-700">
            Assignee
            <select
              className="mt-1 w-full rounded-lg border px-2 py-1.5 text-sm"
              disabled={busy}
              value={issue.assignee_user_id || ""}
              onChange={(e) => run(() => updateReportedIssue(issue.id, { assignee_user_id: e.target.value }))}
            >
              <option value="">Unassigned</option>
              {people.map((p) => <option key={p.user_id} value={p.user_id}>{p.user_name}</option>)}
            </select>
          </label>
          <label className="text-xs text-gray-700">
            Status
            <select
              className="mt-1 w-full rounded-lg border px-2 py-1.5 text-sm"
              disabled={busy}
              value={issue.status}
              onChange={(e) => run(() => updateReportedIssue(issue.id, { status: e.target.value, resolution }))}
            >
              {Object.entries(STATUS_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select>
          </label>
          <label className="text-xs text-gray-700 sm:col-span-2">
            Resolution: what was done (or why not) and where (PR or commit). Needed to close the issue or send it for
            retest. "Fixed" on someone else's report goes to "Ready for retest": the reporter is emailed and closes it.
            <textarea
              className="mt-1 w-full rounded-lg border px-2 py-1.5 text-sm"
              rows={2}
              value={resolution}
              disabled={busy}
              onChange={(e) => setResolution(e.target.value)}
              onBlur={() => {
                if (resolution !== (issue.resolution || "")) run(() => updateReportedIssue(issue.id, { resolution }));
              }}
            />
          </label>
        </div>
      ) : issue.resolution ? (
        <div className="text-xs text-gray-700"><span className="font-semibold">Resolution:</span> {issue.resolution}</div>
      ) : null}
      <div>
        <div className="mb-2 text-xs font-semibold text-gray-700">Activity</div>
        <ul className="space-y-2">
          {(issue.comments || []).map((c) => (
            <li
              key={c.id}
              className={cx("rounded-lg border px-3 py-2 text-sm", c.kind === "CHANGE" ? "bg-gray-50 text-gray-600" : "bg-white")}
            >
              <div className="text-xs text-gray-500">{c.author_name || "System"} · {when(c.created_at)}</div>
              <div className="whitespace-pre-wrap">{c.body}</div>
            </li>
          ))}
          {!issue.comments?.length ? <li className="text-xs text-gray-500">No comments yet.</li> : null}
        </ul>
        <div className="mt-2 flex gap-2">
          <textarea
            className="flex-1 rounded-lg border px-2 py-1.5 text-sm"
            rows={2}
            placeholder="Add a comment..."
            value={comment}
            disabled={busy}
            onChange={(e) => setComment(e.target.value)}
          />
          <button
            type="button"
            disabled={busy || !comment.trim()}
            className="self-end rounded-lg bg-gray-900 px-3 py-2 text-xs font-semibold text-white disabled:opacity-50"
            onClick={() => run(async () => {
              const data = await commentOnReportedIssue(issue.id, comment);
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

export default function ReportedIssuesScreen() {
  const [issues, setIssues] = useState([]);
  const [openCount, setOpenCount] = useState(0);
  const [filter, setFilter] = useState("");
  const [searchParams] = useSearchParams();
  const linked = Number(searchParams.get("issue")) || null;
  const [selected, setSelected] = useState(linked);
  const [people, setPeople] = useState([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const data = await listReportedIssues(filter);
      setIssues(data.issues || []);
      setOpenCount(data.open_count || 0);
      setError("");
    } catch (err) {
      setError(`Could not load the reported issues: ${err.message}`);
    } finally {
      setLoading(false);
    }
  }, [filter]);

  useEffect(() => {
    load();
  }, [load]);

  useEffect(() => {
    if (linked) setSelected(linked);
  }, [linked]);

  useEffect(() => {
    if (!hasPermission("error-logs", "edit")) return;
    getUserDirectory()
      .then((data) => setPeople((data?.users || []).filter((u) => u.active !== false)))
      .catch((err) => setError(`Could not load people to assign: ${err.message}`));
  }, []);

  return (
    <Card title="Reported issues" subtitle={`Every issue reported from the app, tracked until it is fixed. ${openCount} open.`}>
      <div className="px-5 py-4">
        {error ? <div className="mb-3 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">{error}</div> : null}
        <select
          className="mb-3 w-52 rounded-lg border px-2 py-1.5 text-sm"
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
        >
          <option value="">All issues</option>
          {Object.entries(STATUS_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
        <div className="overflow-x-auto">
          <table className="min-w-full text-sm">
            <thead>
              <tr className="border-b text-left text-xs text-gray-500">
                <th className="px-2 py-2">Ticket</th>
                <th className="px-2 py-2">Summary</th>
                <th className="px-2 py-2">Type</th>
                <th className="px-2 py-2">Triage</th>
                <th className="px-2 py-2">Priority</th>
                <th className="px-2 py-2">Status</th>
                <th className="px-2 py-2">Reporter</th>
                <th className="px-2 py-2">Assignee</th>
                <th className="px-2 py-2">Created</th>
                <th className="px-2 py-2">Updated</th>
              </tr>
            </thead>
            <tbody>
              {issues.map((i) => (
                <tr
                  key={i.id}
                  onClick={() => setSelected(i.id)}
                  className={cx(
                    "cursor-pointer border-b hover:bg-gray-50",
                    selected === i.id && "bg-orange-50",
                    CLOSED.includes(i.status) && "text-gray-500",
                  )}
                >
                  <td className="whitespace-nowrap px-2 py-2 text-xs">
                    <div className="font-medium">{i.reference}</div>
                    {i.legacy_reference ? <div className="text-[11px] text-gray-400">{i.legacy_reference}</div> : null}
                  </td>
                  <td className="min-w-[18rem] px-2 py-2">
                    <div className="font-medium text-gray-900">{i.summary}</div>
                    <div className="text-xs text-gray-500">{i.screen}</div>
                  </td>
                  <td className="px-2 py-2 text-xs">{i.issue_type}</td>
                  <td className="px-2 py-2 text-xs">
                    {i.triage_verdict ? (
                      <span className={cx("whitespace-nowrap rounded px-2 py-0.5", TRIAGE_STYLES[i.triage_verdict])}>{i.triage_label}</span>
                    ) : "-"}
                  </td>
                  <td className={cx("px-2 py-2 text-xs", PRIORITY_STYLES[i.severity])}>{i.severity}{i.blocking ? " · blocking" : ""}</td>
                  <td className="px-2 py-2">
                    <span className={cx("rounded px-2 py-0.5 text-xs", STATUS_STYLES[i.status])}>{STATUS_LABELS[i.status]}</span>
                  </td>
                  <td className="px-2 py-2 text-xs">{i.reporter_name || "-"}</td>
                  <td className="px-2 py-2 text-xs">{i.assignee_name || "Unassigned"}</td>
                  <td className="whitespace-nowrap px-2 py-2 text-xs">{when(i.created_at)}</td>
                  <td className="whitespace-nowrap px-2 py-2 text-xs">{when(i.updated_at)}</td>
                </tr>
              ))}
              {!loading && !issues.length ? (
                <tr><td colSpan={10} className="px-2 py-8 text-center text-sm text-gray-500">No reported issues.</td></tr>
              ) : null}
            </tbody>
          </table>
        </div>
        {selected ? (
          <div className="mt-4 rounded-xl border">
            <IssueDetail issueId={selected} people={people} onChanged={load} onClose={() => setSelected(null)} />
          </div>
        ) : null}
      </div>
    </Card>
  );
}
