// Client contact approvals (client contact confidentiality, step 2): messages to a client's contacts held until the
// client's account manager, client owner, its Partner or the CEO approves; standing approvals and a client's domains.
import { apiRequest } from "./client";

const BASE = "/client-contact-approvals";

export const listHeldMessages = async (status) => {
  const query = status ? `?status=${encodeURIComponent(status)}` : "";
  const { data } = await apiRequest(`${BASE}${query}`, { method: "GET" });
  return data;
};

export const approveHeldMessage = async (id, standing, reason) => {
  const { data } = await apiRequest(`${BASE}/${id}/approve`, {
    method: "POST",
    body: JSON.stringify({ standing: Boolean(standing), reason: reason || null }),
  });
  return data;
};

export const rejectHeldMessage = async (id, reason) => {
  const { data } = await apiRequest(`${BASE}/${id}/reject`, {
    method: "POST",
    body: JSON.stringify({ reason: reason || null }),
  });
  return data;
};

export const listStandingApprovals = async (clientId) => {
  const { data } = await apiRequest(`${BASE}/standing?client_id=${encodeURIComponent(clientId)}`, { method: "GET" });
  return data;
};

export const revokeStandingApproval = async (id) => {
  const { data } = await apiRequest(`${BASE}/standing/${id}`, { method: "DELETE" });
  return data;
};

export const listClientDomains = async (clientId) => {
  const { data } = await apiRequest(`${BASE}/clients/${encodeURIComponent(clientId)}/domains`, { method: "GET" });
  return data;
};

export const addClientDomain = async (clientId, domain) => {
  const { data } = await apiRequest(`${BASE}/clients/${encodeURIComponent(clientId)}/domains`, {
    method: "POST",
    body: JSON.stringify({ domain }),
  });
  return data;
};

export const removeClientDomain = async (clientId, domainId) => {
  const { data } = await apiRequest(`${BASE}/clients/${encodeURIComponent(clientId)}/domains/${domainId}`, {
    method: "DELETE",
  });
  return data;
};
