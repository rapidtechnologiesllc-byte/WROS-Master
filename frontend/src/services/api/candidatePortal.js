// S-017/HRMS-0417 -- Candidate Portal API wrapper.
//
// Deliberately does NOT use services/api/client.js's apiRequest(): that
// helper reads the bearer token from localStorage("hrms_token") and,
// on a 401, redirects the whole app to the internal /auth login page --
// exactly wrong for this route. A candidate portal visitor arrives via
// a magic link with no internal account and must never see the
// internal login screen; an expired/invalid link should render this
// screen's own "This link has expired" message instead. So every call
// here takes the token explicitly (from the URL path, held in
// CandidatePortalScreen's own state) and lets the caller handle 401s.
import { getApiBaseUrl, formatApiErrorMessage, sendForm } from "./client";

const portalRequest = async (path, token, options = {}) => {
  const { method = "GET", body } = options;
  // backend serves the portal under /api/v1 like every other route
  const normalizedPath = path.startsWith("/api") ? path : `/api/v1${path}`;
  const response = await fetch(`${getApiBaseUrl()}${normalizedPath}`, {
    method,
    headers: {
      Authorization: `Bearer ${token}`,
      ...(body ? { "Content-Type": "application/json" } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
  });

  let data = null;
  try {
    data = await response.json();
  } catch (_) {
    data = null;
  }

  if (!response.ok) {
    const error = new Error(formatApiErrorMessage(data));
    error.status = response.status;
    throw error;
  }
  return data;
};

export const getPortalHome = (token) => portalRequest("/portal/home", token);
export const getPortalMessages = (token) => portalRequest("/portal/messages", token);
export const getPortalProfileFields = (token) => portalRequest("/portal/profile-fields", token);
export const updatePortalProfile = (token, fields) =>
  portalRequest("/portal/profile", token, { method: "PATCH", body: { fields } });
export const getPortalInterviews = (token) => portalRequest("/portal/interviews", token);
export const getPortalOffers = (token) => portalRequest("/portal/offers", token);
export const getPortalOnboarding = (token) => portalRequest("/portal/onboarding", token);
export const uploadPortalDocument = async (token, docId, file) => {
  const form = new FormData();
  form.append("file", file);
  const response = await sendForm(`${getApiBaseUrl()}/api/v1/portal/onboarding/documents/${docId}`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}` },
    body: form,
  });
  let data = null;
  try {
    data = await response.json();
  } catch (_) {
    data = null;
  }
  if (!response.ok) {
    const error = new Error(formatApiErrorMessage(data));
    error.status = response.status;
    throw error;
  }
  return data;
};
export const respondToPortalOffer = (token, offerId, action, message) =>
  portalRequest(`/portal/offers/${offerId}/respond`, token, { method: "POST", body: { action, message } });
export const requestPortalReschedule = (token, interviewId, note) =>
  portalRequest(`/portal/interviews/${interviewId}/reschedule-request`, token, { method: "POST", body: { note } });
export const downloadPortalInterviewIcs = async (token, interviewId) => {
  const response = await fetch(`${getApiBaseUrl()}/api/v1/portal/interviews/${interviewId}/ics`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!response.ok) {
    throw new Error("Failed to download calendar invite.");
  }
  const blob = await response.blob();
  const url = window.URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `interview-${interviewId}.ics`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.URL.revokeObjectURL(url);
};

export const sendPortalReply = (token, conversationId, messageBody) =>
  portalRequest(`/portal/conversations/${conversationId}/messages`, token, {
    method: "POST",
    body: { message_body: messageBody },
  });

// S-346 real-time fix, 2026-08-06: the backend has supported this
// long-poll endpoint since the widget was first built, but nothing on
// the frontend ever called it -- MessagesTab fetched once on load and
// never again, so a reply arriving on another channel (e.g. WhatsApp)
// while the portal tab was open never appeared without a manual
// reload. No WebSocket infra exists in this codebase (see the backend
// endpoint's own docstring), so this is the documented fallback: poll
// on a short interval for messages newer than after_id.
export const pollPortalMessages = (token, conversationId, afterId) =>
  portalRequest(`/portal/conversations/${conversationId}/messages/poll?after_id=${afterId}`, token);

// #709: the candidate's Aadhaar and PAN for the identity check before an L1. The details go to the candidate's own
// forms and each card is uploaded to their documents, with the portal link's token as the candidate's sign-in.
const ID_FORM_PATH = { aadhar: "/candidates/aadhar-form/", pan: "/candidates/pan-form/" };
const ID_READ_PATH = { aadhar: "/candidates/aadhar", pan: "/candidates/pan" };

export const getPortalIdCard = async (token, kind) => {
  try {
    return await portalRequest(ID_READ_PATH[kind], token);
  } catch (error) {
    if (error.status === 404) return null; // nothing saved yet
    throw error;
  }
};

export const uploadPortalIdCard = async (token, kind, file) => {
  const form = new FormData();
  form.append("file", file);
  const response = await sendForm(`${getApiBaseUrl()}/api/v1/documents/upload/${kind}`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}` },
    body: form,
  });
  let data = null;
  try {
    data = await response.json();
  } catch (_) {
    data = null;
  }
  if (!response.ok) {
    const error = new Error(formatApiErrorMessage(data));
    error.status = response.status;
    throw error;
  }
  return data;
};

export const savePortalIdCard = (token, kind, details) =>
  portalRequest(ID_FORM_PATH[kind], token, { method: "POST", body: details });
