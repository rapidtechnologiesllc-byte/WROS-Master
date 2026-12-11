// Candidate onboarding API wrappers.
import { apiRequest } from "./client";

export const createCandidate = async (payload) => {
  const { data } = await apiRequest("/candidates/create", {
    method: "POST",
    body: JSON.stringify(payload),
  });
  return data;
};

export const getAllCandidates = async () => {
  const { data } = await apiRequest("/candidates/all", {
    method: "GET",
  });
  return data;
};

// #650: one page of the candidate list, newest first, searched on the server (every word must match)
export const getCandidatePage = async ({ page = 1, pageSize = 50, q = "", archived = false } = {}) => {
  const params = new URLSearchParams({ page: String(page), page_size: String(pageSize), archived: String(archived) });
  if (q.trim()) params.set("q", q.trim());
  const { data } = await apiRequest(`/candidates/page?${params.toString()}`, { method: "GET" });
  if (!data || !Array.isArray(data.candidates)) {
    throw new Error("Unexpected response: no candidate page.");
  }
  return data;
};

// #650: counts for the dashboards (total, archived, in_pipeline)
export const getCandidateSummary = async () => {
  const { data } = await apiRequest("/candidates/summary", { method: "GET" });
  if (!data || typeof data.in_pipeline !== "number") {
    throw new Error("Unexpected response: no candidate counts.");
  }
  return data;
};

export const updateCandidateThunderEnabled = async (candidateId, enabled) => {
  const { data } = await apiRequest(`/candidates/${candidateId}/thunder-config`, {
    method: "PATCH",
    body: JSON.stringify({ thunder_enabled: enabled }),
  });
  return data;
};

export const getPossibleDuplicates = async (candidateId, q = "") => {
  const { data } = await apiRequest(`/candidates/${candidateId}/possible-duplicates?q=${encodeURIComponent(q)}`, { method: "GET" });
  return data;
};

export const mergeCandidate = async (candidateId, intoCandidateId) => {
  const { data } = await apiRequest(`/candidates/${candidateId}/merge`, {
    method: "POST", body: JSON.stringify({ into_candidate_id: intoCandidateId }),
  });
  return data;
};

export const getCandidateById = async (candidateId) => {
  const { data } = await apiRequest(`/candidates/${candidateId}`, {
    method: "GET",
  });
  return data;
};

export const createCandidateAssignment = async ({
  candidateId,
  hiringManagerId,
  reportingManagerId,
}) => {
  const { data } = await apiRequest("/hr/assignments/create", {
    method: "POST",
    body: JSON.stringify({
      candidate_id: candidateId,
      hiring_manager_id: hiringManagerId || null,
      reporting_manager_id: reportingManagerId || null,
    }),
  });
  return data;
};

// Fields PUT /candidates/hr/update_candidate/{id} accepts (CandidateUpdateRequest).
// null/undefined are not sent, so a section save only changes its own fields.
const CANDIDATE_UPDATE_FIELDS = [
  "candidate_first_name", "candidate_middle_name", "candidate_last_name",
  "candidate_email", "candidate_mobile", "candidate_gender", "candidate_date_of_birth",
  "candidate_source", "candidate_experience", "candidate_skills", "candidate_joining_date",
  "candidate_notice_period", "candidate_expected_salary", "candidate_current_salary",
  "candidate_current_location", "candidate_job_title", "candidate_employee_type",
  "candidate_country", "employment_type",
  "assigned_hr_manager_id", "assigned_report_manager_id", "assigned_recruiter_id",
  // edited on the profile's Basic and Professional sections; dropped before 2026-12-01, so they never saved
  "candidate_secondary_email", "candidate_secondary_mobile", "linkedin_url",
  "candidate_expected_salary_type", "candidate_current_salary_type",
];

// Employment types labelled per country, accepted ones first (configured on the server)
export const getEmploymentTypes = async () => {
  const { data } = await apiRequest("/candidates/employment-types", { method: "GET" });
  return data;
};

export const updateCandidate = async (candidateId, payload) => {
  if (!payload) {
    throw new Error("Update payload is required");
  }
  const body = {};
  CANDIDATE_UPDATE_FIELDS.forEach((field) => {
    if (payload[field] != null && payload[field] !== "") body[field] = payload[field];
  });
  // what the editor saw for the fields being saved: the server refuses to overwrite someone else's newer change
  if (payload.expected) {
    body.expected = Object.fromEntries(Object.entries(payload.expected).filter(([field]) => field in body));
  }
  // PUT /candidate/{id} (used before) does not exist -- every save 404'd
  const { data } = await apiRequest(`/candidates/hr/update_candidate/${candidateId}`, {
    method: "PUT",
    body: JSON.stringify(body),
  });
  return data;
};

export const deleteCandidate = async (candidateId) => {
  const { data } = await apiRequest(
    `/candidates/${candidateId}`,
    {
      method: "DELETE",
    },
  );
  return data;
};

export const updateCandidateStatus = async (candidateId, payload) => {
  const { data } = await apiRequest(`/status/${candidateId}`, {
    method: "PUT",
    body: JSON.stringify(payload),
  });
  return data;
};

export const getCandidateStatus = async (candidateId) => {
  const { data } = await apiRequest(`/status/${candidateId}`, {
    method: "GET",
  });
  return data;
};

export const getAssignedCandidates = async () => {
  const { data } = await apiRequest("/hr/assignments/candidates", {
    method: "GET",
  });

  return data;
};
export const getCandidateContacts = async (candidateId) => {
  const { data } = await apiRequest(
    `/candidates/hr/candidate/${candidateId}/contacts`,
    {
      method: "GET",
    },
  );

  return data;
};

// HR profile: education / experience lists are saved as a whole
export const saveCandidateEducation = async (candidateId, items) => {
  const { data } = await apiRequest(`/candidates/${candidateId}/education`, {
    method: "PUT",
    body: JSON.stringify(items),
  });
  return data;
};

export const saveCandidateExperience = async (candidateId, items) => {
  const { data } = await apiRequest(`/candidates/${candidateId}/experience`, {
    method: "PUT",
    body: JSON.stringify(items),
  });
  return data;
};

export const saveCandidateSkills = async (candidateId, items) => {
  const { data } = await apiRequest(`/candidates/${candidateId}/skills`, {
    method: "PUT",
    body: JSON.stringify(items),
  });
  return data;
};

export const saveCandidateCertifications = async (candidateId, items) => {
  const { data } = await apiRequest(`/candidates/${candidateId}/certifications`, {
    method: "PUT",
    body: JSON.stringify(items),
  });
  return data;
};

export const getCandidateThunderStatus = async (candidateId) => {
  const { data } = await apiRequest(`/candidates/${candidateId}/thunder-status`, {
    method: "GET",
  });
  return data;
};

// Certification type-ahead: catalogue entries matching what was typed, with holder counts (#667)
export const searchCertificationOptions = async (q) => {
  const { data } = await apiRequest(`/candidates/certification-options?q=${encodeURIComponent(q || "")}`, { method: "GET" });
  return data?.options || [];
};

// Licenses & professional designations (#668)
export const getLicenseOptions = async () => {
  const { data } = await apiRequest(`/candidates/license-options`, { method: "GET" });
  return data;
};

export const saveCandidateLicenses = async (candidateId, items) => {
  const { data } = await apiRequest(`/candidates/${candidateId}/licenses`, {
    method: "PUT",
    body: JSON.stringify(items),
  });
  return data;
};
