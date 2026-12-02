// HR create-candidate screen with optional resume upload and email.
import { useEffect, useState } from "react";
import PhoneField from "../components/ui/PhoneField";
import {
  EDUCATION_LEVELS, GENDER_OPTIONS, SALARY_RATE_TYPES, SOURCE_OPTIONS, experienceYears,
} from "../utils/candidateFields";

import { FileText, Users } from "lucide-react";
import { createCandidate } from "../services/api/candidates";
import { apiRequest } from "../services/api/client";
import {
  Button,
  Card,
  Input,
  Select,
  LocationCascadeSelect,
  formatLocation,
  parseLocation,
} from "../components/ui";
import RateField from "../components/ui/RateField";
import {
  extractResumeText,
  inferFieldsFromResumeText,
} from "../utils/resumeAutofill";
import { getAllJobs } from "../services/api/jobs";
import { ScreenLevelBanner, useScreenBanner, ValidationSummary } from "../components/ScreenLevelBanner";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useRef } from "react";
import { handleApiError } from "../utils/apiErrorHandler";
import { hasPermission } from "../utils/permissionsRoleTemplate";
import { getReferrers } from "../services/api/referrals";
import { useSoftRefresh } from "../utils/softRefresh";

// The source that records an employee referral (needs "Referred By")
const EMPLOYEE_REFERRAL = "Employee Referral";

// Rows count as filled when any field has a value; only the key field is required
const hasAnyValue = (row, keys) => keys.some((k) => String(row[k] || "").trim());
const EDUCATION_KEYS = ["education_level", "education_institute", "degree", "field_of_study", "starting_year", "year_of_passing", "percentage"];
const EXPERIENCE_KEYS = ["company_name", "job_title", "start_date", "end_date", "responsibilities"];
const CERTIFICATION_KEYS = ["name", "organization", "issue_date", "expiry_date", "credential_id"];
const EMPTY_EDUCATION_ROW = { education_level: "", education_institute: "", degree: "", field_of_study: "", starting_year: "", year_of_passing: "", percentage: "" };
const EMPTY_EXPERIENCE_ROW = { company_name: "", job_title: "", start_date: "", end_date: "", responsibilities: "" };
const EMPTY_CERTIFICATION_ROW = { name: "", organization: "", issue_date: "", expiry_date: "", credential_id: "" };

// Added 2026-07-23 -- real bug: the Mobile input used to strip any
// country code the candidate typed (removed a leading "91", hard-capped
// to 10 digits) and candidateMobile was sent to WhatsApp as-is with no
// prepended code (app.services.whatsapp_routing_service.send_whatsapp_
// message uses candidate.candidateMobile directly as the "to" number),
// so a non-Indian number was silently unreachable over WhatsApp. Not an
// exhaustive ISO list -- the common countries this platform actually
// recruits in/for, easy to extend.


export default function CandidateCreate({ onBack, onSave }) {
  const { banner, showSuccess, showError, dismiss } = useScreenBanner();
  // the banner's functions are new each render: effects call the latest through a ref, so they don't re-run for it
  const showErrorRef = useRef(showError);
  showErrorRef.current = showError;
  const [candidateJobTitle, setCandidateJobTitle] = useState("");
  const [firstName, setFirstName] = useState("");
  const [middleName, setMiddleName] = useState("");
  const [lastName, setLastName] = useState("");
  const [email, setEmail] = useState("");
  const [mobile, setMobile] = useState("");
  const [linkedinUrl, setLinkedinUrl] = useState("");
  const [countryCode, setCountryCode] = useState("+91");
  const [gender, setGender] = useState("");
  const [dob, setDob] = useState("");
  const [source, setSource] = useState("");
  const [experience, setExperience] = useState("");
  const [joiningDate, setJoiningDate] = useState("");
  const [expectedSalary, setExpectedSalary] = useState("");
  const [currentSalary, setCurrentSalary] = useState("");
  const [locationValue, setLocationValue] = useState({
    countryCode: "",
    stateCode: "",
    city: "",
  });
  const [assignedHrManagerId, setAssignedHrManagerId] = useState("");
  const [assignedReportManagerId] = useState("");
  const [resumeFile, setResumeFile] = useState(null);
  const [resumeParsing, setResumeParsing] = useState(false);
  const [actionNotice, setActionNotice] = useState("");
  const [isSaving, setIsSaving] = useState(false);
  const [educationRows, setEducationRows] = useState([]);
  const [experienceRows, setExperienceRows] = useState([]);
  const [certificationRows, setCertificationRows] = useState([]);
  const [noticePeriod, setNoticePeriod] = useState("");
  const [errors, setErrors] = useState({});
  const today = new Date().toISOString().slice(0, 10);
  const [selectedJobId, setSelectedJobId] = useState("");
  const [availableJobs, setAvailableJobs] = useState([]);
  const [currentSalaryRateType, setCurrentSalaryRateType] = useState("$/Year");
  const [expectedSalaryRateType, setExpectedSalaryRateType] = useState("$/Year");
  const [showSkillsModal, setShowSkillsModal] = useState(false);
  const [selectedSkills, setSelectedSkills] = useState([]);
  const [customSource, setCustomSource] = useState("");
  const [referrers, setReferrers] = useState([]);
  const [referringEmployeeId, setReferringEmployeeId] = useState("");
  const [searchParams] = useSearchParams();
  const [skillName, setSkillName] = useState("");
  const [skillYears, setSkillYears] = useState("");
  const [skillDate, setSkillDate] = useState("");
  const [skillPrimary, setSkillPrimary] = useState(false);
  const navigate = useNavigate();

  // Redirect if user tries to create candidate without permission
  useEffect(() => {
    if (!hasPermission("candidates", "create")) {
      navigate("/candidates");
    }
  }, [navigate]);

  const isRecruitmentUser = () => {
    try {
      const userInfo = localStorage.getItem("user_info");
      if (!userInfo) return false;

      const user = JSON.parse(userInfo);
      // Check job title or department for recruitment keywords
      const jobTitle = (user.UserJobTitle || "").toLowerCase();
      const department = (user.department || "").toLowerCase();

      const recruitmentKeywords = ["recruit", "talent", "staffing", "hr", "hiring", "acquisition"];
      return recruitmentKeywords.some(
        keyword => jobTitle.includes(keyword) || department.includes(keyword)
      );
    } catch (error) {
      console.error('Failed to check recruiter status:', error);
      throw new Error(`Failed to determine user role: ${error.message}`);
    }
  };

  // Initialize source and assignment based on recruiter status
  useEffect(() => {
    const initializeSource = () => {
      try {
        const userInfo = localStorage.getItem("user_info");
        if (userInfo) {
          const user = JSON.parse(userInfo);

          // Auto-assign to current user if they are recruitment staff
          if (isRecruitmentUser()) {
            setAssignedHrManagerId(user.UserID || "");
          }
        }
      } catch (error) {
      }
    };

    initializeSource();
  }, []);

  // Field refs for scrolling to errors
  const fieldRefs = useRef({
    firstName: null,
    lastName: null,
    email: null,
    mobile: null,
    gender: null,
    candidateJobTitle: null,
  });

  useEffect(() => {
    loadAvailableJobs();
  }, []);

  // "Refer a Candidate" (My Referrals) opens this screen with ?referral=1
  useEffect(() => {
    if (searchParams.get("referral") === "1") setSource(EMPLOYEE_REFERRAL);
  }, [searchParams]);

  // Referrer list loads once the source is Employee Referral; the caller is preselected
  // when they are an employee themselves
  useEffect(() => {
    if (source !== EMPLOYEE_REFERRAL || referrers.length) return;
    getReferrers()
      .then((data) => {
        setReferrers(data?.employees || []);
        if (data?.self_employee_id) setReferringEmployeeId((current) => current || data.self_employee_id);
      })
      .catch((err) => showErrorRef.current(handleApiError(err, "Could not load the employee list.")));
  }, [source, referrers.length]);

  const loadAvailableJobs = async () => {
    try {
      const response = await getAllJobs();
      const jobsList = Array.isArray(response) ? response : response?.jobs || [];
      const openJobs = jobsList.filter(job => job.jobStatus === "OPEN" || job.status === "OPEN");
      setAvailableJobs(openJobs);
    } catch (error) {
    }
  };
  useSoftRefresh(loadAvailableJobs);

  const handleFieldClick = (fieldName) => {
    const ref = fieldRefs.current[fieldName];
    if (ref) {
      ref.focus();
      ref.scrollIntoView({ behavior: "smooth", block: "center" });
    }
  };

  const clearFieldError = (field) => {
    setErrors((prev) => {
      if (!prev[field]) return prev;
      const next = { ...prev };
      delete next[field];
      return next;
    });
  };

  const inferEducationRows = (resumeText) => {
    if (!resumeText) return [];

    const text = resumeText
      .replace(/\r/g, "\n")
      .replace(/[•|]/g, " ")
      .replace(/\s+/g, " ")
      .trim();
    const educationRegex = /(education|academic|academics|qualification)/i;
    const educationMatch = text.match(educationRegex);
    if (!educationMatch) return [];
    let educationSection = text.slice(educationMatch.index);
    const nextSectionRegex =
      /(experience|work experience|projects|skills|certifications|summary|profile)/i;

    const nextSectionMatch = educationSection.match(nextSectionRegex);

    if (nextSectionMatch && nextSectionMatch.index > 50) {
      educationSection = educationSection.slice(0, nextSectionMatch.index);
    }
    const degreeRegex =
      /\b(B\.?\s?TECH|M\.?\s?TECH|B\.?\s?E|M\.?\s?E|BCA|MCA|BBA|MBA|BSC|MSC|SSC|HSC|10TH|12TH|PHD|DIPLOMA|BACHELOR OF TECHNOLOGY|MASTER OF TECHNOLOGY|BACHELOR OF COMPUTER APPLICATION|MASTER OF COMPUTER APPLICATION)\b/gi;

    const degreeMatches = [...educationSection.matchAll(degreeRegex)];

    if (!degreeMatches.length) return [];

    const results = [];

    for (let i = 0; i < degreeMatches.length; i++) {
      const currentMatch = degreeMatches[i];
      const start = currentMatch.index;
      const end =
        i + 1 < degreeMatches.length
          ? degreeMatches[i + 1].index
          : educationSection.length;
      const block = educationSection.slice(start, end).trim();

      if (!block) continue;
      const degree = currentMatch[0].replace(/\s+/g, " ").toUpperCase();
      let institute = "";
      const instituteRegex =
        /([A-Z][A-Za-z0-9,&().\- ]+(College|University|Institute|School)[A-Za-z0-9,&().\- ]*)/i;
      const instituteMatch = block.match(instituteRegex);
      if (instituteMatch) {
        institute = instituteMatch[0].trim();
      }
      const yearMatches = block.match(/\b(19|20)\d{2}\b/g) || [];
      let percentage = "";
      const percentageRegex = /(\d+(\.\d+)?)\s*(%|CGPA|GPA|\/10)/i;
      const percentageMatch = block.match(percentageRegex);
      if (percentageMatch) {
        percentage = percentageMatch[1];
      }
      let field_of_study = "";
      const fieldRegex = /in\s([A-Za-z&\s]+)/i;
      const fieldMatch = block.match(fieldRegex);
      if (fieldMatch) {
        field_of_study = fieldMatch[1].trim().replace(/\s+/g, " ");
      }
      results.push({
        degree,
        education_institute: institute,
        starting_year: yearMatches[0] || "",
        year_of_passing: yearMatches[1] || "",
        field_of_study,
        percentage,
      });
    }

    const uniqueResults = results.filter(
      (item, index, self) =>
        index ===
        self.findIndex(
          (t) =>
            t.degree === item.degree && t.starting_year === item.starting_year,
        ),
    );

    return uniqueResults;
  };

  const inferExperienceRows = (resumeText) => {
    if (!resumeText) return [];

    const text = String(resumeText)
      .replace(/\r/g, "\n")
      .replace(/[•▪◦·]/g, " ")
      .replace(/\t/g, " ")
      .replace(/\s+/g, " ")
      .trim();
    const expRegex =
      /(experience|work experience|professional experience|employment|career history)/i;
    const expMatch = text.match(expRegex);

    if (!expMatch) return [];
    let experienceSection = text.slice(expMatch.index);
    const stopRegex =
      /(education|projects|skills|technical skills|certifications|achievements|summary)/i;
    const stopMatch = experienceSection.match(stopRegex);

    if (stopMatch && stopMatch.index > 100) {
      experienceSection = experienceSection.slice(0, stopMatch.index);
    }
    const dateRangeRegex =
      /((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)?\s?\d{4}|\d{1,2}\/\d{4})\s*[-–to]+\s*((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)?\s?\d{4}|\d{1,2}\/\d{4}|Present|Current)/gi;

    const matches = [...experienceSection.matchAll(dateRangeRegex)];

    if (!matches.length) return [];

    const blocks = [];
    for (let i = 0; i < matches.length; i++) {
      const current = matches[i];

      const start = Math.max(0, current.index - 150);

      const end =
        i + 1 < matches.length ? matches[i + 1].index : current.index + 300;

      const block = experienceSection.slice(start, end);

      blocks.push({
        block,
        dates: current[0],
      });
    }

    const titleKeywords = [
      "engineer",
      "developer",
      "intern",
      "analyst",
      "consultant",
      "manager",
      "designer",
      "architect",
      "scientist",
      "lead",
      "trainee",
      "specialist",
      "associate",
      "executive",
    ];

    const results = [];

    for (const item of blocks) {
      const block = item.block;

      const dates =
        item.dates.match(
          /\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)?\s?\d{4}\b|\b\d{1,2}\/\d{4}\b/gi,
        ) || [];

      const start_date = normalizeDate(dates[0]);

      const end_date = normalizeDate(dates[1]);

      let company_name = "";
      const beforeDate = block.split(item.dates)[0].trim();

      const possibleLines = beforeDate
        .split(/[-–|]/)
        .map((s) => s.trim())
        .filter(Boolean);

      if (possibleLines.length) {
        company_name = possibleLines[possibleLines.length - 1];
      }
      company_name = company_name.replace(/\s+/g, " ").trim();
      let job_title = "";

      const sentences = block.split(/[.!]/);

      for (const sentence of sentences) {
        const lower = sentence.toLowerCase();

        if (titleKeywords.some((k) => lower.includes(k))) {
          job_title = sentence
            .replace(company_name, "")
            .replace(item.dates, "")
            .trim();

          break;
        }
      }

      let score = 0;

      if (company_name) score++;
      if (job_title) score++;
      if (start_date) score++;

      if (score < 2) continue;

      results.push({
        company_name,
        job_title,
        start_date,
        end_date,
      });
    }

    return results.filter(
      (item, index, self) =>
        index ===
        self.findIndex(
          (t) =>
            t.company_name === item.company_name &&
            t.start_date === item.start_date,
        ),
    );
  };

  function normalizeDate(dateStr) {
    if (!dateStr) return "";

    const months = {
      jan: "01",
      feb: "02",
      mar: "03",
      apr: "04",
      may: "05",
      jun: "06",
      jul: "07",
      aug: "08",
      sep: "09",
      oct: "10",
      nov: "11",
      dec: "12",
    };

    dateStr = dateStr.trim();
    if (/^\d{1,2}\/\d{4}$/.test(dateStr)) {
      const [month, year] = dateStr.split("/");

      return `${year}-${month.padStart(2, "0")}-01`;
    }
    const parts = dateStr.split(/\s+/);

    if (parts.length >= 2) {
      const month = months[parts[0].slice(0, 3).toLowerCase()] || "01";

      const year = parts.find((p) => /\d{4}/.test(p)) || "0000";

      return `${year}-${month}-01`;
    }

    if (/^\d{4}$/.test(dateStr)) {
      return `${dateStr}-01-01`;
    }

    return "";
  }

  const handleResumeFileChange = async (event) => {
    const file = event.target.files?.[0] || null;
    setResumeFile(file);
    if (!file) return;
    setResumeParsing(true);
    setActionNotice("");
    try {
      // Auto-set source when recruiter/HR staff uploads resume
      if (isRecruitmentUser() && !source) {
        try {
          const userInfo = localStorage.getItem("user_info");
          if (userInfo) {
            const user = JSON.parse(userInfo);
            const jobTitle = (user.UserJobTitle || "").toLowerCase();
            // Set source based on specific job title
            if (jobTitle.includes("recruiter")) {
              setSource("Recruiter");
            } else if (jobTitle.includes("hr") || jobTitle.includes("talent")) {
              setSource("HR");
            } else {
              setSource("Internal");
            }
          }
        } catch (e) {
          // If parsing fails, just continue without auto-setting source
        }
      }

      const text = await extractResumeText(file);
      const fields = inferFieldsFromResumeText(text);
      if (fields.email) {
        setEmail(fields.email);
        clearFieldError("email");
      }
      if (fields.firstName) {
        setFirstName(fields.firstName);
        clearFieldError("firstName");
      }
      if (fields.middleName) setMiddleName(fields.middleName);
      if (fields.lastName) {
        setLastName(fields.lastName);
        clearFieldError("lastName");
      }
      if (fields.mobile) {
        setMobile(fields.mobile);
        clearFieldError("mobile");
      }
      if (fields.experience) setExperience(fields.experience);
      if (fields.currentLocation) setLocationValue(parseLocation(fields.currentLocation));
      const inferredEducation = inferEducationRows(text);
      if (inferredEducation.length) setEducationRows(inferredEducation);
      const inferredExperience = inferExperienceRows(text, fields._nameLine);
      if (inferredExperience.length) setExperienceRows(inferredExperience);
      const filled = Object.keys(fields).filter((k) => fields[k]).length;
      setActionNotice(
        filled
          ? `Resume parsed: filled ${filled} field(s). Review and correct before saving.`
          : "Resume attached. Could not infer details — fill the form manually.",
      );
    } catch (err) {
      setActionNotice(err.message || "Could not read resume for auto-fill.");
    } finally {
      setResumeParsing(false);
    }
  };

  const handleCreateCandidate = async () => {
    const newErrors = {};

    if (!firstName.trim()) newErrors.firstName = "First Name is required.";
    if (!lastName.trim()) newErrors.lastName = "Last Name is required.";
    if (!candidateJobTitle.trim()) newErrors.candidateJobTitle = "Current Job Title is required.";
    if (!gender.trim()) newErrors.gender = "Gender is required.";
    if (!mobile.trim()) newErrors.mobile = "Mobile is required.";
    else if (!/^\d{7,15}$/.test(mobile.replace(/\D/g, ''))) newErrors.mobile = "Mobile must be 7-15 digits.";
    if (linkedinUrl.trim() && !/linkedin\.com\/in\/[^/?#\s]+/i.test(linkedinUrl)) {
      newErrors.linkedinUrl = "Give the LinkedIn profile link, like https://www.linkedin.com/in/name";
    }
    if (!email.trim()) newErrors.email = "Email is required.";
    if (!locationValue?.countryCode || !locationValue?.city) newErrors.location = "Location (Country and City) is required.";
    if (source === EMPLOYEE_REFERRAL && !referringEmployeeId) newErrors.referringEmployee = "Select the employee who referred this candidate.";
    if (Object.keys(newErrors).length > 0) {
      setErrors(newErrors);
      return;
    }
    const filledEducationRows = educationRows.filter((row) => hasAnyValue(row, EDUCATION_KEYS));
    if (filledEducationRows.some((row) => !String(row.education_institute || "").trim())) {
      setActionNotice("Each education row needs an institute (or remove the row).");
      return;
    }

    const filledExperienceRows = experienceRows.filter((row) => hasAnyValue(row, EXPERIENCE_KEYS));
    if (filledExperienceRows.some((row) => !String(row.company_name || "").trim())) {
      setActionNotice("Each experience row needs a company (or remove the row).");
      return;
    }

    const filledCertificationRows = certificationRows.filter((row) => hasAnyValue(row, CERTIFICATION_KEYS));
    if (filledCertificationRows.some((row) => !String(row.name || "").trim())) {
      setActionNotice("Each certification row needs a name (or remove the row).");
      return;
    }

    setErrors({});
    setActionNotice("");
    setIsSaving(true);

    try {
      // Create the candidate in backend and receive generated password.
      // Format location: require all three fields (country, state, city)
      let formattedLocation = null;
      if (locationValue?.countryCode && locationValue?.stateCode && locationValue?.city) {
        const loc = formatLocation(locationValue);
        // Ensure it's a string, not an object
        formattedLocation = typeof loc === 'string' ? loc : null;
      } else if (locationValue?.countryCode || locationValue?.stateCode || locationValue?.city) {
        // Partial location entered but not complete
        throw new Error("Please select Country, State, and City for location");
      }

      const data = await createCandidate({
        candidate_email: email.trim(),
        candidate_role: "Candidate",
        candidate_job_title: candidateJobTitle || null,
        candidate_first_name: firstName || null,
        candidate_middle_name: middleName || null,
        candidate_last_name: lastName || null,
        candidate_mobile: mobile ? `${countryCode}${mobile}` : null,
        linkedin_url: linkedinUrl.trim() || null,
        candidate_gender: gender || null,
        candidate_date_of_birth: dob || null,
        candidate_source: source === "Other" ? customSource : (source || null),
        referring_employee_id: source === EMPLOYEE_REFERRAL ? referringEmployeeId : null,
        job_id: source === EMPLOYEE_REFERRAL ? (selectedJobId || null) : null,
        candidate_experience: experience || null,
        candidate_skills: selectedSkills.length > 0 ? selectedSkills.map(s => s.name).join(", ") : null,
        candidate_joining_date: joiningDate || null,
        candidate_notice_period: noticePeriod ? parseInt(noticePeriod, 10) : null,
        candidate_expected_salary: expectedSalary || null,
        candidate_expected_salary_type: expectedSalaryRateType || null,
        candidate_current_salary: currentSalary || null,
        candidate_current_salary_type: currentSalaryRateType || null,
        candidate_current_location: formattedLocation,
        assigned_hr_manager_id: assignedHrManagerId || null,
        assigned_report_manager_id: assignedReportManagerId || null,
        education_records: filledEducationRows.length
          ? filledEducationRows.map((row) => ({
              education_level: row.education_level || null,
              education_institute: row.education_institute.trim(),
              degree: row.degree.trim() || null,
              field_of_study: row.field_of_study.trim() || null,
              starting_year: row.starting_year.trim() || null,
              year_of_passing: row.year_of_passing.trim() || null,
              percentage: row.percentage.trim() || null,
              submitted_at: today,
              document_is_submitted: false,
            }))
          : null,
        experience_records: filledExperienceRows.length
          ? filledExperienceRows.map((row) => ({
              company_name: row.company_name.trim(),
              job_title: row.job_title.trim() || null,
              start_date: row.start_date || null,
              end_date: row.end_date || null,
              responsibilities: row.responsibilities.trim() || null,
              submitted_at: today,
              document_is_submitted: false,
            }))
          : null,
        skill_records: selectedSkills.length
          ? selectedSkills.map((sk) => ({
              name: sk.name,
              years_of_experience: sk.yearsOfExperience != null && sk.yearsOfExperience !== "" ? String(sk.yearsOfExperience) : null,
              last_used_date: sk.lastUsedDate || null,
              is_primary: Boolean(sk.isPrimary),
            }))
          : null,
        certification_records: filledCertificationRows.length
          ? filledCertificationRows.map((row) => ({
              name: row.name.trim(),
              organization: row.organization.trim() || null,
              issue_date: row.issue_date || null,
              expiry_date: row.expiry_date || null,
              credential_id: row.credential_id.trim() || null,
            }))
          : null,
      });

      // The queue answers with the message id and where to poll (/message-queue/tasks/{id}/status);
      // without them the candidate was not queued, which is an error, not "pending"
      if (!data?.message_id || !data?.polling_endpoint) {
        throw new Error("Candidate creation was not queued: the server returned no message id");
      }
      return { message_id: data.message_id, polling_endpoint: data.polling_endpoint, status: data.status };
    } catch (err) {
      const errorMessage = handleApiError(err, "Failed to create candidate.");
      showError(errorMessage);
      throw err;
    } finally {
      setIsSaving(false);
    }
  };

  const handleSaveOnly = async () => {
    try {
      const queueResponse = await handleCreateCandidate();
      // Success case: poll for task completion
      if (queueResponse && queueResponse.message_id) {
        const messageId = queueResponse.message_id;

        // Poll for task completion (max 30 seconds, check every 2 seconds)
        let isCompleted = false;
        let attemptCount = 0;
        const maxAttempts = 15;

        showSuccess(`⏳ Creating candidate... Message ID: ${messageId}`);

        while (attemptCount < maxAttempts && !isCompleted) {
          attemptCount++;
          await new Promise(resolve => setTimeout(resolve, 2000)); // Wait 2 seconds

          try {
            const statusResponse = await apiRequest(queueResponse.polling_endpoint, {
              method: "GET",
            });

            if (statusResponse?.data) {
              const taskStatus = statusResponse.data.status?.toLowerCase();

              if (taskStatus === 'completed') {
                showSuccess(`✓ Candidate created successfully!\n\nID: ${messageId}`);
                isCompleted = true;

                // Auto-redirect after success
                setTimeout(() => {
                  navigate("/candidates");
                }, 2000);
              } else if (taskStatus === 'failed') {
                showError(`✗ Candidate creation failed: ${statusResponse.data.error || 'Unknown error'}`);
                isCompleted = true;
              }
              // If still pending/processing, loop continues
            }
          } catch (pollError) {
            // Continue polling even if status check fails
            console.debug(`Poll attempt ${attemptCount}: status check not ready yet`);
          }
        }

        // If still not completed after max attempts, show timeout message
        if (!isCompleted) {
          showSuccess(`✓ Candidate creation in progress (Message ID: ${messageId})\n\nYou can check status in the candidates list.`);
          setTimeout(() => {
            navigate("/candidates");
          }, 3000);
        }
      }
    } catch (error) {
      // Error is already handled by handleCreateCandidate
      console.error("Candidate creation error handled");
    }
  };

  return (
    <div className="grid gap-4">
      <Card
        title="Create Candidate"
        icon={<Users className="h-4 w-4" />}
        right={
          <Button variant="ghost" onClick={() => navigate("/candidates")}>
            Back
          </Button>
        }
      >
        {actionNotice && (
          <div className="mb-4 rounded-lg border-l-4 border-red-500 bg-red-50 p-4">
            <p className="text-sm font-medium text-red-900">{actionNotice}</p>
          </div>
        )}
        {Object.keys(errors).length > 0 && (
          <ValidationSummary errors={errors} onFieldClick={handleFieldClick} />
        )}
        {banner && (
          <ScreenLevelBanner
            type={banner.type}
            message={banner.message}
            onDismiss={dismiss}
            onRetry={banner.type === "error" ? () => {} : undefined}
          />
        )}
        <div className="mb-4 rounded-xl border border-blue-100 bg-blue-50/60 p-4">
          <div className="mb-2 flex items-center gap-2 text-sm font-semibold text-gray-800">
            <FileText className="h-4 w-4 text-blue-600" />
            Resume attachment
          </div>
          <p className="mb-3 text-xs text-gray-600">
            Upload the candidate's resume in PDF or DOCX format.
          </p>
          <input
            type="file"
            accept=".pdf,.docx"
            disabled={resumeParsing}
            onChange={handleResumeFileChange}
            className="w-full rounded-xl border border-gray-200 bg-white px-3 py-2 text-sm file:mr-3 file:rounded-lg file:border-0 file:bg-blue-600 file:px-3 file:py-1.5 file:text-xs file:font-semibold file:text-white hover:file:bg-blue-700"
          />
          {resumeParsing ? (
            <div className="mt-2 text-xs font-medium text-blue-700">
              Reading resume…
            </div>
          ) : resumeFile ? (
            <div className="mt-2 text-xs text-gray-600">
              Selected: {resumeFile.name}
            </div>
          ) : null}
        </div>

        <div className="grid gap-3 md:grid-cols-2">
          <div>
            <Input
              label="Email *"
              value={email}
              onChange={(value) => {
                setEmail(value);
                clearFieldError("email");
              }}
              actionNotice={actionNotice}
              error={errors.email}
            />
            {errors.email ? (
              <div className="mt-1 text-xs text-red-500">{errors.email}</div>
            ) : null}
          </div>

          <div>
            <Select
              label="Open Jobs (Optional)"
              value={selectedJobId}
              onChange={(jobId) => {
                setSelectedJobId(jobId);
              }}
              options={[
                { value: "", label: "Select a job (optional)" },
                ...availableJobs.map(job => ({
                  value: job.jobID,
                  label: job.jobTitle || job.title
                }))
              ]}
            />
          </div>

          <div>
            <Input
              label="First Name *"
              value={firstName}
              onChange={(value) => {
                setFirstName(value);
                clearFieldError("firstName");
              }}
              actionNotice={actionNotice}
              error={errors.firstName}
            />
            {errors.firstName ? (
              <div className="mt-1 text-xs text-red-500">
                {errors.firstName}
              </div>
            ) : null}
          </div>

          <div>
            <Input
              label="Last Name *"
              value={lastName}
              onChange={(value) => {
                setLastName(value);
                clearFieldError("lastName");
              }}
              actionNotice={actionNotice}
              error={errors.lastName}
            />
            {errors.lastName ? (
              <div className="mt-1 text-xs text-red-500">{errors.lastName}</div>
            ) : null}
          </div>

          <Input
            label="Current Job Title *"
            value={candidateJobTitle}
            onChange={(value) => {
              setCandidateJobTitle(value);
              clearFieldError("candidateJobTitle");
            }}
            placeholder="e.g., Senior Software Engineer, Product Manager"
            error={errors.candidateJobTitle}
          />
          {errors.candidateJobTitle ? (
            <div className="mt-1 text-xs text-red-500">{errors.candidateJobTitle}</div>
          ) : null}

          <div>
            <PhoneField
              label="Mobile *"
              code={countryCode}
              number={mobile}
              onCodeChange={setCountryCode}
              onNumberChange={(v) => {
                setMobile(v);
                clearFieldError("mobile");
              }}
              actionNotice={actionNotice}
              error={errors.mobile}
            />
            {errors.mobile ? (
              <div className="mt-1 text-xs text-red-500">{errors.mobile}</div>
            ) : null}
          </div>

          <div>
            <Input
              label="LinkedIn profile URL"
              value={linkedinUrl}
              onChange={(value) => {
                setLinkedinUrl(value);
                clearFieldError("linkedinUrl");
              }}
              placeholder="https://www.linkedin.com/in/name"
              error={errors.linkedinUrl}
            />
            {errors.linkedinUrl ? (
              <div className="mt-1 text-xs text-red-500">{errors.linkedinUrl}</div>
            ) : null}
          </div>

          <div>
            <Select
              label="Gender *"
              value={gender}
              onChange={(value) => {
                setGender(value);
                clearFieldError("gender");
              }}
              options={["", ...GENDER_OPTIONS]}
              error={errors.gender}
            />
            {errors.gender ? (
              <div className="mt-1 text-xs text-red-500">{errors.gender}</div>
            ) : null}
          </div>
          <div>
            <Input
              label="Date of Birth"
              value={dob}
              onChange={(value) => {
                setDob(value);
                clearFieldError("dob");
              }}
              type="date"
            />
          </div>
          <div>
            <Select
              label="Source"
              value={source}
              onChange={(value) => {
                setSource(value);
                setCustomSource("");
                if (value !== EMPLOYEE_REFERRAL) setReferringEmployeeId("");
                clearFieldError("referringEmployee");
              }}
              options={[
                { value: "", label: "Select source" },
                ...SOURCE_OPTIONS.map(opt => ({ value: opt, label: opt }))
              ]}
            />
          </div>

          {source === "Other" && (
            <Input
              label="Other Source"
              value={customSource}
              onChange={setCustomSource}
              placeholder="Please specify the source"
            />
          )}

          {source === EMPLOYEE_REFERRAL && (
            <div>
              <Select
                label="Referred By *"
                value={referringEmployeeId}
                onChange={(value) => {
                  setReferringEmployeeId(value);
                  clearFieldError("referringEmployee");
                }}
                options={[
                  { value: "", label: referrers.length ? "Select the referring employee" : "Loading employees..." },
                  ...referrers.map((e) => ({ value: e.id, label: e.email ? `${e.name} (${e.email})` : e.name })),
                ]}
              />
              {errors.referringEmployee ? (
                <div className="mt-1 text-xs text-red-500">{errors.referringEmployee}</div>
              ) : null}
            </div>
          )}

          <Input
            label="Availability Date"
            value={joiningDate}
            onChange={(value) => {
              setJoiningDate(value);
            }}
            type="date"
          />
          <Input
            label="Notice Period (days)"
            type="number"
            placeholder="e.g., 30, 45, 60"
            value={noticePeriod}
            onChange={(v) => setNoticePeriod(String(v).replace(/\D/g, "").slice(0, 3))}
          />

          <div className="md:col-span-2">
            <div className="flex items-center justify-between mb-2">
              <div className="text-xs font-semibold text-gray-700">Skills</div>
              <button
                type="button"
                onClick={() => setShowSkillsModal(true)}
                className="text-xs text-blue-600 hover:text-blue-700 font-semibold"
              >
                {selectedSkills.length > 0 ? `Edit (${selectedSkills.length})` : "Add Skills"}
              </button>
            </div>
            {selectedSkills.length > 0 ? (
              <div className="text-sm text-gray-600">
                {selectedSkills.map(s => s.name).join(", ")}
              </div>
            ) : (
              <p className="text-sm text-gray-500">No skills added. Click "Add Skills" to add your top skills.</p>
            )}
          </div>

          <RateField
            label="Current Salary"
            value={currentSalary}
            onValueChange={setCurrentSalary}
            rateType={currentSalaryRateType}
            onRateTypeChange={setCurrentSalaryRateType}
            rateTypeOptions={SALARY_RATE_TYPES}
          />

          <RateField
            label="Expected Salary"
            value={expectedSalary}
            onValueChange={setExpectedSalary}
            rateType={expectedSalaryRateType}
            onRateTypeChange={setExpectedSalaryRateType}
            rateTypeOptions={SALARY_RATE_TYPES}
          />

          <div className="md:col-span-2">
            <div className="mb-1 text-xs font-semibold text-gray-700">
              Current Location *
            </div>
            <LocationCascadeSelect value={locationValue} onChange={setLocationValue} />
          </div>
        </div>

        <div className="mt-4 space-y-3">
          <div className="rounded-xl border bg-slate-50 p-3">
            <div className="text-sm font-semibold text-slate-800">
              Education records
            </div>
            <div className="mt-3 space-y-3">
              {educationRows.map((row, idx) => {
                const isRowIncomplete = !String(row.education_institute || "").trim();
                const hasAnyField = hasAnyValue(row, EDUCATION_KEYS);
                const shouldHighlight = actionNotice && hasAnyField && isRowIncomplete;

                return (
                <div
                  key={`edu-${idx}`}
                  className={`grid gap-2 rounded-lg border p-3 md:grid-cols-2 ${
                    shouldHighlight
                      ? "border-red-400 bg-red-50"
                      : "border-gray-200 bg-white"
                  }`}
                >
                  <Select
                    label="Education Level"
                    value={row.education_level || ""}
                    onChange={(v) =>
                      setEducationRows((prev) =>
                        prev.map((r, i) => (i === idx ? { ...r, education_level: v } : r)),
                      )
                    }
                    options={["", ...EDUCATION_LEVELS]}
                  />
                  <Input
                    label="Institute"
                    value={row.education_institute}
                    onChange={(v) =>
                      setEducationRows((prev) =>
                        prev.map((r, i) =>
                          i === idx ? { ...r, education_institute: v } : r,
                        ),
                      )
                    }
                  />
                  <Input
                    label="Degree"
                    value={row.degree}
                    onChange={(v) =>
                      setEducationRows((prev) =>
                        prev.map((r, i) =>
                          i === idx ? { ...r, degree: v } : r,
                        ),
                      )
                    }
                  />
                  <Input
                    label="Field of Study"
                    value={row.field_of_study}
                    onChange={(v) =>
                      setEducationRows((prev) =>
                        prev.map((r, i) =>
                          i === idx ? { ...r, field_of_study: v } : r,
                        ),
                      )
                    }
                  />
                  <Input
                    label="Starting Year"
                    value={row.starting_year}
                    onChange={(v) =>
                      setEducationRows((prev) =>
                        prev.map((r, i) =>
                          i === idx ? { ...r, starting_year: v } : r,
                        ),
                      )
                    }
                  />
                  <Input
                    label="Year of Passing"
                    value={row.year_of_passing}
                    onChange={(v) =>
                      setEducationRows((prev) =>
                        prev.map((r, i) =>
                          i === idx ? { ...r, year_of_passing: v } : r,
                        ),
                      )
                    }
                  />
                  <Input
                    label="Percentage"
                    value={row.percentage}
                    onChange={(v) =>
                      setEducationRows((prev) =>
                        prev.map((r, i) =>
                          i === idx ? { ...r, percentage: v } : r,
                        ),
                      )
                    }
                  />
                  <div className="md:col-span-2 flex justify-end">
                    <Button
                      variant="danger"
                      onClick={() =>
                        setEducationRows((prev) =>
                          prev.filter((_, i) => i !== idx),
                        )
                      }
                    >
                      Remove Row
                    </Button>
                  </div>
                </div>
              );
              })}
              <Button
                variant="secondary"
                onClick={() =>
                  setEducationRows((prev) => [...prev, { ...EMPTY_EDUCATION_ROW }])
                }
              >
                Add Education Row
              </Button>
            </div>
          </div>

          <div className="rounded-xl border bg-slate-50 p-3">
            <div className="text-sm font-semibold text-slate-800">
              Experience records
            </div>
            <div className="mt-3 space-y-3">
              {experienceRows.map((row, idx) => {
                const isRowIncomplete = !String(row.company_name || "").trim();
                const hasAnyField = hasAnyValue(row, EXPERIENCE_KEYS);
                const shouldHighlight = actionNotice && hasAnyField && isRowIncomplete;

                return (
                <div
                  className={`grid gap-2 rounded-lg border p-3 md:grid-cols-2 ${
                    shouldHighlight
                      ? "border-red-400 bg-red-50"
                      : "border-gray-200 bg-white"
                  }`}
                  key={`exp-${idx}`}
                >
                  <Input
                    label="Company Name"
                    value={row.company_name}
                    onChange={(v) =>
                      setExperienceRows((prev) =>
                        prev.map((r, i) =>
                          i === idx ? { ...r, company_name: v } : r,
                        ),
                      )
                    }
                  />
                  <Input
                    label="Job Title"
                    value={row.job_title}
                    onChange={(v) =>
                      setExperienceRows((prev) =>
                        prev.map((r, i) =>
                          i === idx ? { ...r, job_title: v } : r,
                        ),
                      )
                    }
                  />
                  <Input
                    label="Start Date"
                    type="date"
                    value={row.start_date}
                    onChange={(v) =>
                      setExperienceRows((prev) =>
                        prev.map((r, i) =>
                          i === idx ? { ...r, start_date: v } : r,
                        ),
                      )
                    }
                  />
                  <Input
                    label="End Date"
                    type="date"
                    value={row.end_date}
                    onChange={(v) =>
                      setExperienceRows((prev) =>
                        prev.map((r, i) =>
                          i === idx ? { ...r, end_date: v } : r,
                        ),
                      )
                    }
                  />
                  <div className="flex items-end text-sm text-gray-600">
                    {experienceYears(row.start_date, row.end_date)
                      ? `${experienceYears(row.start_date, row.end_date)} years${row.end_date ? "" : " (current)"}`
                      : "Years are calculated from the dates"}
                  </div>
                  <div className="md:col-span-2">
                    <Input
                      label="Responsibilities"
                      value={row.responsibilities || ""}
                      onChange={(v) =>
                        setExperienceRows((prev) =>
                          prev.map((r, i) => (i === idx ? { ...r, responsibilities: v } : r)),
                        )
                      }
                    />
                  </div>
                  <div className="md:col-span-2 flex justify-end">
                    <Button
                      variant="danger"
                      onClick={() =>
                        setExperienceRows((prev) =>
                          prev.filter((_, i) => i !== idx),
                        )
                      }
                    >
                      Remove Row
                    </Button>
                  </div>
                </div>
              );
              })}
              <Button
                variant="secondary"
                onClick={() =>
                  setExperienceRows((prev) => [...prev, { ...EMPTY_EXPERIENCE_ROW }])
                }
              >
                Add Experience Row
              </Button>
            </div>
          </div>

          <div className="rounded-xl border bg-slate-50 p-3">
            <div className="text-sm font-semibold text-slate-800">Certifications</div>
            <div className="mt-3 space-y-3">
              {certificationRows.map((row, idx) => {
                const setField = (field) => (v) =>
                  setCertificationRows((prev) => prev.map((r, i) => (i === idx ? { ...r, [field]: v } : r)));
                const highlight = actionNotice && hasAnyValue(row, CERTIFICATION_KEYS) && !String(row.name || "").trim();
                return (
                  <div
                    key={`cert-${idx}`}
                    className={`grid gap-2 rounded-lg border p-3 md:grid-cols-2 ${highlight ? "border-red-400 bg-red-50" : "border-gray-200 bg-white"}`}
                  >
                    <Input label="Certification Name" value={row.name} onChange={setField("name")} />
                    <Input label="Issuing Organization" value={row.organization} onChange={setField("organization")} />
                    <Input label="Issue Date" type="date" value={row.issue_date} onChange={setField("issue_date")} />
                    <Input label="Expiry Date" type="date" value={row.expiry_date} onChange={setField("expiry_date")} />
                    <Input label="Credential ID" value={row.credential_id} onChange={setField("credential_id")} />
                    <div className="flex items-end justify-end">
                      <Button variant="danger" onClick={() => setCertificationRows((prev) => prev.filter((_, i) => i !== idx))}>
                        Remove Row
                      </Button>
                    </div>
                  </div>
                );
              })}
              <Button variant="secondary" onClick={() => setCertificationRows((prev) => [...prev, { ...EMPTY_CERTIFICATION_ROW }])}>
                Add Certification Row
              </Button>
            </div>
          </div>
        </div>

        <div className="mt-4 flex items-center justify-end gap-2">
          <Button variant="secondary" onClick={onBack}>
            Cancel
          </Button>
          <Button onClick={handleSaveOnly} disabled={isSaving}>
            {isSaving ? "Adding..." : "Add Candidate"}
          </Button>
        </div>
      </Card>

      {showSkillsModal && (
        <div className="fixed inset-0 bg-black bg-opacity-50 flex items-center justify-center z-50">
          <Card className="w-full max-w-2xl mx-auto max-h-[90vh] overflow-y-auto">
            <div className="flex items-center justify-between mb-4">
              <h2 className="text-xl font-semibold">Manage Skills</h2>
              <button
                onClick={() => setShowSkillsModal(false)}
                className="text-gray-400 hover:text-gray-600"
              >
                ✕
              </button>
            </div>

            <div className="space-y-3 mb-6">
              {selectedSkills.length > 0 ? (
                selectedSkills.map((skill, idx) => (
                  <div key={idx} className="p-3 bg-gray-50 border border-gray-200 rounded-lg">
                    <div className="flex items-start justify-between">
                      <div className="flex-1">
                        <div className="font-semibold text-gray-900">{skill.name}</div>
                        {skill.yearsOfExperience && (
                          <div className="text-sm text-gray-600">Experience: {skill.yearsOfExperience} years</div>
                        )}
                        {skill.lastUsedDate && (
                          <div className="text-sm text-gray-600">Last used: {skill.lastUsedDate}</div>
                        )}
                        {skill.isPrimary && (
                          <div className="text-xs font-semibold text-blue-600 mt-1">Primary Skill</div>
                        )}
                      </div>
                      <button
                        onClick={() => setSelectedSkills(prev => prev.filter((_, i) => i !== idx))}
                        className="text-red-600 hover:text-red-700 text-sm font-semibold"
                      >
                        Remove
                      </button>
                    </div>
                  </div>
                ))
              ) : (
                <p className="text-gray-500 text-center py-4">No skills added yet</p>
              )}
            </div>

            <div className="border-t pt-4 space-y-3">
              <Input
                label="Skill Name"
                placeholder="e.g., Java, React, Project Management"
                value={skillName}
                onChange={setSkillName}
              />
              <Input
                label="Years of Experience"
                type="number"
                placeholder="e.g., 5"
                value={skillYears}
                onChange={setSkillYears}
              />
              <Input
                label="Last Used Date"
                type="date"
                value={skillDate}
                onChange={setSkillDate}
              />
              <div className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={skillPrimary}
                  onChange={(e) => setSkillPrimary(e.target.checked)}
                  className="w-4 h-4"
                />
                <label className="text-sm font-medium">
                  Mark as Primary Skill
                </label>
              </div>
              <Button
                onClick={() => {
                  if (skillName.trim()) {
                    const newSkill = {
                      name: skillName.trim(),
                      yearsOfExperience: skillYears ? parseInt(skillYears) : null,
                      lastUsedDate: skillDate || null,
                      isPrimary: skillPrimary,
                    };

                    setSelectedSkills(prev => {
                      if (skillPrimary) {
                        return [...prev.map(s => ({ ...s, isPrimary: false })), newSkill];
                      }
                      return [...prev, newSkill];
                    });

                    setSkillName('');
                    setSkillYears('');
                    setSkillDate('');
                    setSkillPrimary(false);
                  }
                }}
                className="w-full"
              >
                Add Skill
              </Button>
            </div>

            <div className="mt-6 flex items-center justify-end gap-2 border-t pt-4">
              <Button variant="secondary" onClick={() => setShowSkillsModal(false)}>
                Done
              </Button>
            </div>
          </Card>
        </div>
      )}
    </div>
  );
}
