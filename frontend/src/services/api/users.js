// HR user directory API wrappers.
import { apiRequest } from "./client";

// 2026-08-12 real bug fix -- Avinash: "users.map is not a function."
// The backend returns {total_users, users: [...]} (AllUsersResponse), but
// ~11 callers to defensively re-unwrap `.users` themselves -- most did,
// two didn't (OpportunityPipelineScreen.js, ProfileTabEditable.js) and
// crashed on `.map()`. Unwrapped once here, so the function's real
// contract is "always returns a plain array" -- no caller should ever
// need to reach into `.users` again.
export const getAllUsers = async () => {
  const { data } = await apiRequest("/hr/users/all", {
    method: "GET",
  });
  return data?.users || [];
};

// Hiring-manager picker on Create Job (#764): gated by job:create, not user-admin access.
export const getHiringManagerCandidates = async () => {
  const { data } = await apiRequest("/jobs/hiring-manager-candidates", { method: "GET" });
  return data?.users || [];
};

// Colleagues for pickers and names on working screens: needs no user-admin access.
export const getUserDirectory = async () => {
  const { data } = await apiRequest("/hr/users/directory", { method: "GET" });
  return data?.users || [];
};

export const getAssignedCandidates = async () => {
  const { data } = await apiRequest("/hr/assignments/candidates", {
    method: "GET",
  });
  return data;
};

export const getAssignedInterviews = async () => {
  const { data } = await apiRequest("/hr/interviews/assigned", {
    method: "GET",
  });
  return data;
};

// HR/Admin user management
export const getHrMe = async () => {
  const { data } = await apiRequest("/hr/me", { method: "GET" });
  return data;
};

export const createHrUser = async (payload) => {
  const { data } = await apiRequest("/hr/users/create", {
    method: "POST",
    body: JSON.stringify({
      user_name: payload.user_name,
      user_email: payload.user_email,
      user_password: payload.user_password,
      user_role: payload.user_role,
    }),
  });
  return data;
};

// NOTE: backend `update_user` uses primitive query params (user_name/user_role),
// not a request body model.
export const updateHrUser = async (userId, { user_name, user_role } = {}) => {
  const params = new URLSearchParams();
  if (user_name != null) params.set("user_name", user_name);
  if (user_role != null) params.set("user_role", user_role);
  const qs = params.toString();
  const path = qs
    ? `/hr/users/${encodeURIComponent(userId)}?${qs}`
    : `/hr/users/${encodeURIComponent(userId)}`;

  const { data } = await apiRequest(path, { method: "PUT" });
  return data;
};

export const reactivateHrUser = async (userId) => {
  const { data } = await apiRequest(`/hr/users/${encodeURIComponent(userId)}/reactivate`, {
    method: "POST",
  });
  return data;
};

export const deleteHrUser = async (userId) => {
  const { data } = await apiRequest(`/hr/users/${encodeURIComponent(userId)}`, {
    method: "DELETE",
  });
  return data;
};

export const changeHrMePassword = async ({
  current_password,
  new_password,
}) => {
  const { data } = await apiRequest("/hr/users/me/change-password", {
    method: "PUT",
    body: JSON.stringify({
      current_password,
      new_password,
    }),
  });
  return data;
};

export const updateWhatsAppNumber = async (whatsapp_number) => {
  const { data } = await apiRequest("/hr/users/me/whatsapp", {
    method: "PUT",
    body: JSON.stringify({
      whatsapp_number: whatsapp_number || null,
    }),
  });
  return data;
};

// Force password change (no current password required - used after auto-creation or first login)
export const changePassword = async ({
  new_password,
}) => {
  // First-login reset for the signed-in user (clears password_reset_required)
  const { data } = await apiRequest("/auth/reset-password", {
    method: "POST",
    body: JSON.stringify({
      new_password,
    }),
  });
  return data;
};
export const searchUsers = async ({
  name,
  authority, // role-template authority: partner | bu_leader | director | finance_leader | org_level
  user_role,
  department,
  business_unit,
  skip = 0,
  limit = 50,
} = {}) => {
  const params = new URLSearchParams();
  if (name?.trim()) {
    params.set("name", name.trim());
  }
  if (authority?.trim()) {
    params.set("authority", authority.trim());
  }
  if (user_role?.trim()) {
    params.set("user_role", user_role.trim());
  }
  if (department?.trim()) {
    params.set("department", department.trim());
  }
  if (business_unit?.trim()) {
    params.set("business_unit", business_unit.trim());
  }
  params.set("skip", String(skip));
  params.set("limit", String(limit));
  const { data } = await apiRequest(`/hr/users/search?${params.toString()}`, {
    method: "GET",
  });
  return data;
};
export const getUserDetails = async (userId) => {
  const { data } = await apiRequest(`/hr/users/details/${userId}`, {
    method: "GET",
  });

  return data;
};

export const createHrAssignment = async (payload) => {
  const { data } = await apiRequest("/hr-assignments/", {
    method: "POST",
    body: JSON.stringify(payload),
  });

  return data;
};
export const getHrAssignmentByCandidate = async (candidateId) => {
  const { data } = await apiRequest(
    `/hr-assignments/by-candidate/${candidateId}`,
    {
      method: "GET",
    },
  );
  return data;
};
