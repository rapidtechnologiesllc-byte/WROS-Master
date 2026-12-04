// The statuses of a reported issue, shared by the issue log (Admin -> System -> Reported Issues) and the reporter's
// own view (My reported issues). READY_FOR_RETEST: a fix is delivered and waits for the reporter to confirm it.
export const ISSUE_STATUS_LABELS = {
  OPEN: "Open",
  IN_PROGRESS: "In progress",
  READY_FOR_RETEST: "Ready for retest",
  FIXED: "Fixed",
  WONT_FIX: "Will not fix",
  DUPLICATE: "Duplicate",
};
export const ISSUE_STATUS_STYLES = {
  OPEN: "bg-rose-100 text-rose-800",
  IN_PROGRESS: "bg-amber-100 text-amber-800",
  READY_FOR_RETEST: "bg-sky-100 text-sky-800",
  FIXED: "bg-emerald-100 text-emerald-800",
  WONT_FIX: "bg-gray-100 text-gray-700",
  DUPLICATE: "bg-gray-100 text-gray-700",
};
export const ISSUE_PRIORITY_STYLES = {
  CRITICAL: "text-red-700 font-semibold",
  HIGH: "text-orange-700 font-semibold",
  MEDIUM: "text-gray-800",
  LOW: "text-gray-500",
};
export const CLOSED_ISSUE_STATUSES = ["FIXED", "WONT_FIX", "DUPLICATE"];
export const issueTime = (iso) => (iso ? new Date(iso).toLocaleString() : "-");
