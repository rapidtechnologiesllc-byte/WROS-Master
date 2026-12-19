// #801 -- Flash approval of Thunder candidate emails. Thunder proposes; Flash (a person here) approves or rejects.
import { apiRequest } from "./client";

export const listThunderApprovals = async (status = "PENDING") => {
  const { data } = await apiRequest(`/thunder/approvals?status=${encodeURIComponent(status)}`, { method: "GET" });
  return data;
};

export const approveThunderApproval = async (approvalId) => {
  const { data } = await apiRequest(`/thunder/approvals/${approvalId}/approve`, { method: "POST" });
  return data;
};

export const rejectThunderApproval = async (approvalId) => {
  const { data } = await apiRequest(`/thunder/approvals/${approvalId}/reject`, { method: "POST" });
  return data;
};
