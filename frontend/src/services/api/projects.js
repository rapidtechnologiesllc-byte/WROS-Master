// HRMS-0801 (Project Lifecycle) + HRMS-0804 (Milestones) + HRMS-0805
// (Unfilled Roles) + HRMS-0806 (Revenue Estimate) + S-358/HRMS-0519
// (SI Partner Engagement Tagging).
import { apiRequest } from "./client";

export const createProject = async (body) => {
  const { data } = await apiRequest("/projects", {
    method: "POST",
    body: JSON.stringify(body),
  });
  return data;
};

export const getProjects = async (filters = {}) => {
  const params = new URLSearchParams();
  if (filters.clientId) params.set("client_id", filters.clientId);
  if (filters.status) params.set("status", filters.status);
  const qs = params.toString();
  const { data } = await apiRequest(`/projects${qs ? `?${qs}` : ""}`, { method: "GET" });
  return data;
};

export const transitionProjectStatus = async (projectId, status) => {
  const { data } = await apiRequest(`/projects/${projectId}/status`, {
    method: "POST",
    body: JSON.stringify({ status }),
  });
  return data;
};

export const createMilestone = async (projectId, body) => {
  const { data } = await apiRequest(`/projects/${projectId}/milestones`, {
    method: "POST",
    body: JSON.stringify(body),
  });
  return data;
};

export const getMilestones = async (projectId) => {
  const { data } = await apiRequest(`/projects/${projectId}/milestones`, { method: "GET" });
  return data;
};

export const completeMilestone = async (projectId, milestoneId, completionDate) => {
  const { data } = await apiRequest(`/projects/${projectId}/milestones/${milestoneId}/complete`, {
    method: "POST",
    body: JSON.stringify({ completion_date: completionDate || undefined }),
  });
  return data;
};

export const getUnfilledRoles = async (projectId) => {
  const { data } = await apiRequest(`/projects/${projectId}/unfilled-roles`, { method: "GET" });
  return data;
};

export const getExpectedRevenue = async (projectId) => {
  const { data } = await apiRequest(`/projects/${projectId}/expected-revenue`, { method: "GET" });
  return data;
};

// The project form's choices (billing types, business types, statuses and their transitions,
// currencies per delivery engine, project managers), from the backend's own lists.
export const getProjectOptions = async () => {
  const { data } = await apiRequest("/projects/options", { method: "GET" });
  return data;
};

// Edit name, start/end dates, billing type and project manager; only the fields sent change
// (send null to clear a date or the manager).
export const updateProject = async (projectId, changes) => {
  const { data } = await apiRequest(`/projects/${projectId}`, {
    method: "PATCH",
    body: JSON.stringify(changes),
  });
  return data;
};

// Fixed-bid budget: the bid, the cost so far (approved labour + approved expenses) and the 80% / 100% alerts.
// Reading it raises any alert that is due.
export const getProjectBudget = async (projectId) => {
  const { data } = await apiRequest(`/projects/${projectId}/budget`, { method: "GET" });
  return data;
};

// The BU Head or the partner approves or rejects continuing past a budget alert.
export const decideBudgetAlert = async (projectId, alertId, decision) => {
  const { data } = await apiRequest(`/projects/${projectId}/budget-alerts/${alertId}/decide`, {
    method: "POST",
    body: JSON.stringify({ decision }),
  });
  return data;
};
