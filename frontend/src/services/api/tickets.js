// Help Desk/IT-HR Ticketing API wrapper.
import { apiRequest } from "./client";

export const getTicketCategories = async () => {
  const { data } = await apiRequest("/tickets/categories", { method: "GET" });
  return data;
};

export const createTicket = async (payload) => {
  const { data } = await apiRequest("/tickets", { method: "POST", body: JSON.stringify(payload) });
  return data;
};

export const listRoutingRules = async () => {
  const { data } = await apiRequest("/tickets/admin/routing", { method: "GET" });
  return data;
};

export const createRoutingRule = async (payload) => {
  const { data } = await apiRequest("/tickets/admin/routing", { method: "POST", body: JSON.stringify(payload) });
  return data;
};

export const listSLAPolicies = async () => {
  const { data } = await apiRequest("/tickets/admin/sla-policies", { method: "GET" });
  return data;
};

export const updateSLAPolicy = async (priority, payload) => {
  const { data } = await apiRequest(`/tickets/admin/sla-policies/${priority}`, { method: "PATCH", body: JSON.stringify(payload) });
  return data;
};

// Standard ticket kinds (onboarding, offboarding, timesheet issue, project roll-off...)
export const getTicketTemplates = async () => {
  const { data } = await apiRequest("/tickets/templates", { method: "GET" });
  return data;
};

export const createTicketFromTemplate = async (payload) => {
  const { data } = await apiRequest("/tickets/from-template", { method: "POST", body: JSON.stringify(payload) });
  return data;
};

// Employees and candidates a ticket can be about (search by name or email)
export const searchTicketPeople = async (q) => {
  const params = new URLSearchParams({ q: q || "" });
  const { data } = await apiRequest(`/tickets/people?${params}`, { method: "GET" });
  return data?.results || [];
};

// Every ticket template, retired ones included, for the template admin screen.
export const listAdminTicketTemplates = async () => {
  const { data } = await apiRequest("/tickets/admin/templates", { method: "GET" });
  return data;
};

// Edit a template: name, category, department, impact, urgency, title, checklist, fields, active.
// Only the fields sent change.
export const updateTicketTemplate = async (templateId, payload) => {
  const { data } = await apiRequest(`/tickets/admin/templates/${templateId}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
  return data;
};
