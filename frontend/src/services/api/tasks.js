// S-434 -- org-wide Task Dashboard API wrapper.
import { apiRequest } from "./client";

export const getMyDayTasks = async () => {
  const { data } = await apiRequest("/tasks/my-day", { method: "GET" });
  return data;
};

export const getUpcomingUrgentTasks = async () => {
  const { data } = await apiRequest("/tasks/my-day/upcoming", { method: "GET" });
  return data;
};

export const createTask = async (payload) => {
  const { data } = await apiRequest("/tasks", { method: "POST", body: JSON.stringify(payload) });
  return data;
};

export const confirmUrgentTask = async (taskId) => {
  const { data } = await apiRequest(`/tasks/${taskId}/confirm-urgent`, { method: "POST" });
  return data;
};

export const completeTask = async (taskId) => {
  const { data } = await apiRequest(`/tasks/${taskId}/complete`, { method: "POST" });
  return data;
};

export const getScheduledTasks = async () => {
  const { data } = await apiRequest("/tasks/my-day/scheduled", { method: "GET" });
  return data;
};

export const getTaskUpdateOptions = async () => {
  const { data } = await apiRequest("/tasks/update-options", { method: "GET" });
  return data;
};

export const getTaskUpdates = async (taskId) => {
  const { data } = await apiRequest(`/tasks/${taskId}/updates`, { method: "GET" });
  return data?.updates || [];
};

export const logTaskUpdate = async (taskId, payload) => {
  const { data } = await apiRequest(`/tasks/${taskId}/updates`, { method: "POST", body: JSON.stringify(payload) });
  return data;
};

// Comment thread on a task (approval decisions post their note here too)
export const getTaskComments = async (taskId) => {
  const { data } = await apiRequest(`/tasks/${taskId}/comments`, { method: "GET" });
  if (!data || !Array.isArray(data.comments)) throw new Error("Unexpected response: no comments list.");
  return data.comments;
};

export const addTaskComment = async (taskId, body) => {
  const { data } = await apiRequest(`/tasks/${taskId}/comments`, { method: "POST", body: JSON.stringify({ body }) });
  return data;
};

export const getTaskOptions = async () => {
  const { data } = await apiRequest("/tasks/options", { method: "GET" });
  return data;
};

export const getCandidateTasks = async (candidateId) => {
  const { data } = await apiRequest(`/tasks/candidate/${encodeURIComponent(candidateId)}`, { method: "GET" });
  return data;
};

export const stopRepeatingTask = async (taskId) => {
  const { data } = await apiRequest(`/tasks/${taskId}/stop-repeating`, { method: "POST" });
  return data;
};

// The reply the system drafted for a task's candidate email (null when there is none)
export const getTaskReplyDraft = async (taskId) => {
  const { data } = await apiRequest(`/tasks/${taskId}/reply-draft`, { method: "GET" });
  return data;
};

// Send the drafted reply (edited text optional); the task closes once Thunder has sent it
export const approveTaskReplyDraft = async (taskId, text) => {
  const { data } = await apiRequest(`/tasks/${taskId}/reply-draft/approve`, {
    method: "POST",
    body: JSON.stringify({ text }),
  });
  return data;
};

export const discardTaskReplyDraft = async (taskId) => {
  const { data } = await apiRequest(`/tasks/${taskId}/reply-draft/discard`, { method: "POST" });
  return data;
};

// People a task can be given to (My Tasks permission only: no user administration needed)
export const getAssignees = async () => {
  const { data } = await apiRequest("/tasks/assignees", { method: "GET" });
  return data || [];
};

// One task by id (the link in a task email), even when it is not on today's list
export const getTask = async (taskId) => {
  const { data } = await apiRequest(`/tasks/${taskId}`, { method: "GET" });
  return data;
};

// To one person (assignedToUserId) or to a function (departmentId): the function's round-robin picks its person
export const assignTask = async (taskId, { assignedToUserId = null, departmentId = null, reason = "" } = {}) => {
  const { data } = await apiRequest(`/tasks/${taskId}/assign`, {
    method: "POST",
    body: JSON.stringify({ assigned_to_user_id: assignedToUserId, department_id: departmentId, reason: reason || null }),
  });
  return data;
};

// The forwarded email behind a task and the choices for it (null when the task has none)
export const getTaskEmail = async (taskId) => {
  const { data } = await apiRequest(`/tasks/${taskId}/email`, { method: "GET" });
  return data;
};

export const searchTaskEmailTargets = async (taskId, kind, q) => {
  const params = new URLSearchParams({ kind, q: q || "" });
  const { data } = await apiRequest(`/tasks/${taskId}/email/targets?${params}`, { method: "GET" });
  return data?.results || [];
};

export const resolveTaskEmail = async (taskId, payload) => {
  const { data } = await apiRequest(`/tasks/${taskId}/email/resolve`, { method: "POST", body: JSON.stringify(payload) });
  return data;
};

export const withdrawTask = async (taskId, reason) => {
  const { data } = await apiRequest(`/tasks/${taskId}/withdraw`, { method: "POST", body: JSON.stringify({ reason }) });
  return data;
};

export const reopenTask = async (taskId, reason) => {
  const { data } = await apiRequest(`/tasks/${taskId}/reopen`, { method: "POST", body: JSON.stringify({ reason }) });
  return data;
};

// Everything said or sent about a task (email, chat, text, calls, notes), oldest first
export const getTaskCommunications = async (taskId) => {
  const { data } = await apiRequest(`/tasks/${taskId}/communications`, { method: "GET" });
  return data?.items || [];
};

export const logTaskCommunication = async (taskId, payload) => {
  const { data } = await apiRequest(`/tasks/${taskId}/communications`, { method: "POST", body: JSON.stringify(payload) });
  return data;
};
