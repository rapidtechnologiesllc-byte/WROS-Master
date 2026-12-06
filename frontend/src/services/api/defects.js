// Reported issues: report one from the app (Ask Flash -> Report an Issue) and work the HRMS issue log
// (Admin -> System -> Reported Issues). Stored in HRMS; nothing is sent to an outside tracker.
// The reporter's own issues (/defects/mine): follow them, comment, and retest a fix (works -> closed, else reopened).
import { apiRequest, getRecentApiFailures } from "./client";

// The report carries the calls that failed in this session and the page it was raised on: the server checks the
// issue against them (is it a real bug, where it fails, how to fix it) the moment it is logged.
export const reportDefect = async (description, affected_screen, severity = "MEDIUM", blocking_production = false) => {
  const { data } = await apiRequest("/defects/report", {
    method: "POST",
    body: JSON.stringify({
      description,
      affected_screen,
      severity,
      blocking_production,
      page_url: window.location.pathname + window.location.search,
      recent_failures: getRecentApiFailures(),
    }),
  });
  return data;
};

export const retriageReportedIssue = async (id) => {
  const { data } = await apiRequest(`/defects/${id}/triage`, { method: "POST" });
  return data;
};

export const listReportedIssues = async (status) => {
  const query = status ? `?status=${encodeURIComponent(status)}` : "";
  const { data } = await apiRequest(`/defects${query}`, { method: "GET" });
  return data;
};

export const getReportedIssue = async (id) => {
  const { data } = await apiRequest(`/defects/${id}`, { method: "GET" });
  return data;
};

export const updateReportedIssue = async (id, changes) => {
  const { data } = await apiRequest(`/defects/${id}`, { method: "PUT", body: JSON.stringify(changes) });
  return data;
};

export const commentOnReportedIssue = async (id, body) => {
  const { data } = await apiRequest(`/defects/${id}/comments`, { method: "POST", body: JSON.stringify({ body }) });
  return data;
};

export const listMyIssues = async () => {
  const { data } = await apiRequest("/defects/mine", { method: "GET" });
  return data;
};

export const getMyIssue = async (id) => {
  const { data } = await apiRequest(`/defects/mine/${id}`, { method: "GET" });
  return data;
};

export const commentOnMyIssue = async (id, body) => {
  const { data } = await apiRequest(`/defects/mine/${id}/comments`, { method: "POST", body: JSON.stringify({ body }) });
  return data;
};

export const retestMyIssue = async (id, passed, note) => {
  const { data } = await apiRequest(`/defects/mine/${id}/retest`, {
    method: "POST",
    body: JSON.stringify({ passed, note: note || null }),
  });
  return data;
};
