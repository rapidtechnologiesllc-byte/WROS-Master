// Resume auto-fill for the Create Candidate and Edit Candidate screens.
// The backend reads the resume (POST /candidates/resume/parse) with the same reader and parser the mailbox and
// Thunder use. The browser used to read it itself and flattened every PDF page into one line, so Education,
// Experience and Certifications never came through (CEO 2026-12-09).
import { apiRequest } from "../services/api/client";

export async function parseResumeFile(file) {
  const form = new FormData();
  form.append("file", file);
  const { data } = await apiRequest("/candidates/resume/parse", { method: "POST", body: form });
  return data || {};
}

// "2021-04" (the parser's month) -> "2021-04-01" for a date input; "" when unknown or still current.
function monthToDate(value) {
  return /^\d{4}-\d{2}$/.test(value || "") ? `${value}-01` : "";
}

export function educationRowsFrom(parsed) {
  return (parsed.education || [])
    .filter((e) => e && (e.institution || e.degree))
    .map((e) => ({
      education_level: "",
      education_institute: e.institution || "",
      degree: e.degree || "",
      field_of_study: e.field || "",
      starting_year: "",
      year_of_passing: e.graduation_year ? String(e.graduation_year) : "",
      percentage: "",
    }));
}

export function experienceRowsFrom(parsed) {
  return (parsed.work_history || [])
    .filter((j) => j && (j.employer || j.title))
    .map((j) => ({
      company_name: j.employer || "",
      job_title: j.title || "",
      start_date: monthToDate(j.start_date),
      end_date: monthToDate(j.end_date),
      responsibilities: j.description || "",
    }));
}

export function certificationRowsFrom(parsed) {
  return (parsed.certifications || [])
    .filter((c) => c && c.name)
    .map((c) => ({
      name: c.name,
      organization: c.issuer || "",
      issue_date: c.year ? `${c.year}-01-01` : "",
      expiry_date: "",
      credential_id: "",
    }));
}

// Licenses & professional designations read from the resume (#668)
export function licenseRowsFrom(parsed) {
  return (parsed.licenses || [])
    .filter((x) => x && x.name)
    .map((x) => ({
      kind: x.kind || "LICENSE",
      name: x.name,
      issuer: x.issuer || "",
      regions: x.regions || "",
      status: x.status || "ACTIVE",
      license_number: "",
      issue_date: "",
      expiry_date: "",
    }));
}

// The skills as the skill picker holds them: the first is the primary skill.
export function skillsFrom(parsed) {
  return (parsed.skills || []).map((name, index) => ({
    name,
    yearsOfExperience: null,
    lastUsedDate: null,
    isPrimary: index === 0,
  }));
}

export function experienceYearsFrom(parsed) {
  const years = parsed.total_experience_years;
  return typeof years === "number" ? `${years} years` : "";
}

// What the screen tells the person after reading: which sections came through, and any warning.
export function parseNotice(parsed) {
  const found = [
    parsed.first_name && "name",
    parsed.email && "email",
    parsed.phone && "phone",
    (parsed.work_history || []).length && `${parsed.work_history.length} experience`,
    (parsed.education || []).length && `${parsed.education.length} education`,
    (parsed.certifications || []).length && `${parsed.certifications.length} certification`,
    (parsed.skills || []).length && `${parsed.skills.length} skills`,
  ].filter(Boolean);
  const head = found.length
    ? `Resume read: ${found.join(", ")}. Review and correct before saving.`
    : "Resume attached, but no details could be read from it. Fill the form by hand.";
  return parsed.warning ? `${head} Warning: ${parsed.warning}.` : head;
}
