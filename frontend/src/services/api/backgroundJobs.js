// System > Background Jobs (#672): every background job and a switch to pause and resume it
import { apiRequest } from "./client";

export const getBackgroundJobs = async () => {
  const { data } = await apiRequest("/system/background-jobs", { method: "GET" });
  return data;
};

export const pauseBackgroundJob = async (name, reason) => {
  const { data } = await apiRequest(`/system/background-jobs/${encodeURIComponent(name)}/pause`, {
    method: "POST",
    body: JSON.stringify({ reason }),
  });
  return data;
};

export const resumeBackgroundJob = async (name) => {
  const { data } = await apiRequest(`/system/background-jobs/${encodeURIComponent(name)}/resume`, { method: "POST" });
  return data;
};
