import { browserTimeZone, timeZoneOptions, zonedToDate } from "../utils/zonedTime";
import ZonePreview from "../components/ZonePreview";
import { Link } from "react-router-dom";
import { apiFetch, showError } from "../services/api/client";
import { useEffect, useMemo, useRef, useState } from "react";
import { Button } from "../components/ui";
import CandidateThunderSwitch from "../components/CandidateThunderSwitch";
import { hasPermission, isBuLeader } from "../utils/permissionsRoleTemplate";
import RoundWaiverModal from "../components/RoundWaiverModal";
import ProfileTabEditable from "./tabs/ProfileTabEditable";
import FeedbackTab from "./tabs/FeedbackTab";
import DocumentsTab from "./tabs/DocumentsTab";
import TasksTab from "./tabs/TasksTab";
import InterviewsTab from "./tabs/InterviewsTab";
import IntelligenceTab from "./tabs/IntelligenceTab";
import HistoryTab from "./tabs/HistoryTab";
import MessagesTab from "./tabs/MessagesTab";
import CandidateJourney from "../components/candidate/CandidateJourney";
import {
  getCandidateStatus,
  updateCandidateStatus,
} from "../services/api/candidateStatus";
import {
  createCandidateHistoryEvent,
  HISTORY_EVENT_TYPES,
  LOGGED_ACTIVITY_EVENT,
} from "../services/api/candidateHistory";
import { getCandidateChecklists } from "../services/api/checklists";
import {
  createInterviewPanel,
  assignPanelMember,
  createInterview,
  getInterviewLogOptions,
} from "../services/api/interviews";
import { sendPlainEmail } from "../services/api/email";
import { getUserDirectory } from "../services/api/users";
import InPopupOrPage from "../components/InPopupOrPage";
import { deleteCandidate, updateCandidate } from "../services/api/candidates";
import {
  getOnlineInterviewEmailTemplate,
  getFaceToFaceInterviewEmailTemplate,
} from "../utils/interviewEmailTemplates";
import { Mail, MessageCircle, Phone } from "lucide-react";
import CandidateAssignJobModal from "./CandidateAssignJobModal";
import MergeCandidateModal from "../components/MergeCandidateModal";
import StatusDropdown from "../components/ui/StatusDropdown";
import PreonboardingModal from "./PreonboardingModal";
import { getCandidateNotes, createCandidateNote } from "../services/api/notes";
import { getCandidateSubmissions } from "../services/api/submissions";
import { getCandidateApplications, getActiveJobs } from "../services/api/jobs";
import { getSubmissionReadiness } from "../services/api/submissions";
import { AcceptButton } from "../styles/CandidateSearchStyles";
import { managerReviewApprove } from "../services/api/preOnboarding";
import { getEmailBodyHTML } from "../utils/preboardingEmailTemplate";
import ScreenErrorDisplay from "../components/ScreenErrorDisplay";
import { getAllOffers } from "../services/api/offerLetters";
import { getCandidatePipeline } from "../services/api/hiringPipeline";
import PreviousOfferModal from "./PreviousOfferModal";
import { alertDialog } from "../utils/dialogs";
import { useSoftRefresh } from "../utils/softRefresh";
import BookingReadiness from "../components/interviews/BookingReadiness";

// the time zone the times on the booking form were entered in, named in the history note (#669)
const bookerZone = () => {
  try {
    return `(${Intl.DateTimeFormat().resolvedOptions().timeZone})`;
  } catch (err) {
    console.error("[Schedule] could not read the browser's time zone", err);
    return "(local time)";
  }
};

const initialScheduleForm = {
  roundName: "",
  interviewerIds: [],
  interviewDate: "",
  startTime: "",
  endTime: "",
  durationMinutes: "60",
  timezone: browserTimeZone(),
  meetingPlatform: "Microsoft Teams",
  location: "",
  emailTemplate: "Online Interview",
  emailSubject: "",
  emailBody: "",
  ccEmails: "",
  extraNotes: "",
};


const meetingPlatformOptions = ["Microsoft Teams", "Other"];

// #762: the candidate's submissions (Activities). Internal and client submissions share one list.
function SubmissionsPanel({ candidateId }) {
  const [items, setItems] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!candidateId) return undefined;
    let cancelled = false;
    const load = async () => {
      try {
        setLoading(true);
        setError("");
        const response = await getCandidateSubmissions(candidateId);
        if (!cancelled) setItems(response?.submissions || []);
      } catch (err) {
        if (!cancelled) setError(err?.message || "Could not load submissions");
      } finally {
        if (!cancelled) setLoading(false);
      }
    };
    load();
    return () => { cancelled = true; };
  }, [candidateId]);

  return (
    <div className="bg-white border rounded-2xl shadow-sm">
      <div className="border-b px-5 py-4 flex items-center justify-between">
        <h3 className="text-sm font-semibold text-gray-900">Submissions</h3>
        <span className="text-xs text-gray-500">{items.length}</span>
      </div>
      <div className="px-5 py-4 text-xs space-y-3">
        {loading && <div className="text-gray-500">Loading...</div>}
        {error && <div className="text-red-600">{error}</div>}
        {!loading && !error && items.length === 0 && (
          <div className="text-gray-500 italic">No submissions yet.</div>
        )}
        {items.map((item) => (
          <div key={item.id} className="border-b pb-3 last:border-b-0 last:pb-0">
            <div className="flex items-center justify-between gap-2">
              <span className="text-gray-900 font-semibold">{item.demand_job_title || "Job"}</span>
              <span className="px-2 py-0.5 rounded-full bg-gray-100 text-gray-700">{item.status_label || item.status}</span>
            </div>
            <div className="text-gray-600 mt-1">
              {item.client_name ? `Client: ${item.client_name}` : "Internal"}
              {item.submitted_at ? ` · ${new Date(item.submitted_at).toLocaleDateString()}` : ""}
            </div>
            {item.client_feedback && <div className="text-gray-500 mt-1">{item.client_feedback}</div>}
          </div>
        ))}
      </div>
    </div>
  );
}

function UsersBUDetailsPanel({ candidate, onUpdate }) {
  const [isEditing, setIsEditing] = useState(false);
  const [recruiters, setRecruiters] = useState([]);
  const [loadingRecruiters, setLoadingRecruiters] = useState(false);
  const [selectedRecruiter, setSelectedRecruiter] = useState(candidate?.assigned_recruiter_id || "");
  const [saving, setSaving] = useState(false);

  // Candidate BU is not editable here: it is set when the candidate is first
  // submitted to a BU and then locked (Candidate.submission_bu_id /
  // associated_bu_id), so it is shown by name only.
  const candidateBuName =
    candidate?.associated_bu_name || candidate?.submission_bu_name || null;

  useEffect(() => {
    if (!isEditing) return;

    const loadData = async () => {
      try {
        setLoadingRecruiters(true);
        const users = await getUserDirectory();
        // Anyone can be the recruiter on a candidate: an assignment, not a title (CEO 2026-12-09: people who
        // recruit without "recruit" in their title, the CEO included, were missing). The Recruitment department
        // is listed first; the person assigned now is always there.
        const inRecruitment = (u) => /recruit/i.test(u.department_name || "");
        const byName = (a, b) => (a.user_name || "").localeCompare(b.user_name || "");
        // #727: only people flagged as recruiters are offered; the person already assigned always stays in the list
        const everyone = [...(users || [])].filter((u) => u.recruits || u.user_id === candidate?.assigned_recruiter_id).sort(
          (a, b) => Number(inRecruitment(b)) - Number(inRecruitment(a)) || byName(a, b),
        );
        const current = candidate?.assigned_recruiter_id;
        if (current && !everyone.some((u) => u.user_id === current)) {
          everyone.unshift({ user_id: current, user_name: candidate?.assigned_recruiter_name || "Assigned recruiter",
            user_email: "" });
        }
        setRecruiters(everyone);
      } catch (error) {
        console.error("Failed to load recruiters:", error);
        setRecruiters([]);
      } finally {
        setLoadingRecruiters(false);
      }
    };

    loadData();
  }, [isEditing, candidate?.assigned_recruiter_id, candidate?.assigned_recruiter_name]);

  const handleSave = async () => {
    if (!selectedRecruiter) {
      alertDialog("Please select a recruiter");
      return;
    }

    try {
      setSaving(true);
      const recruiter = recruiters.find(r => r.user_id === selectedRecruiter);
      const updates = {
        assigned_recruiter_id: selectedRecruiter,
        assigned_recruiter_name: recruiter?.user_name || "",
      };

      // Call backend API to update the candidate's recruiter assignment
      await updateCandidate(candidate.id, updates);

      // Then refresh the candidate data via the onUpdate callback
      if (onUpdate) {
        await onUpdate(updates);
      }
      setIsEditing(false);
    } catch (error) {
      console.error("Failed to update:", error);
      alertDialog("Failed to save changes");
    } finally {
      setSaving(false);
    }
  };

  if (!isEditing) {
    return (
      <>
      <div className="bg-white border rounded-2xl shadow-sm">
        <div className="border-b px-5 py-4 flex items-center justify-between">
          <h3 className="text-sm font-semibold text-gray-900">Users & BU Details</h3>
          <button
            onClick={() => {
              setSelectedRecruiter(candidate?.assigned_recruiter_id || "");
              setIsEditing(true);
            }}
            className="px-3 py-1 text-sm text-blue-600 hover:bg-blue-50 rounded-lg transition font-medium"
          >
            Edit
          </button>
        </div>
        <div className="px-5 py-4 space-y-4 text-xs">
          <div>
            <div className="text-gray-600 font-medium mb-1">Recruiter</div>
            <div className="text-gray-900 font-semibold">{candidate?.assigned_recruiter_name || "—"}</div>
          </div>

          <div className="border-t pt-3">
            <div className="text-gray-600 font-medium mb-1">Business Unit</div>
            <div className="text-gray-900 font-semibold">{candidateBuName || "Not yet submitted to a BU"}</div>
          </div>

          {candidate?.has_job_submission && (
            <>
              <div className="border-t pt-3">
                <div className="text-gray-600 font-medium mb-1">HR Manager</div>
                <div className="text-gray-900 font-semibold">{candidate?.assigned_hr_manager_name || "—"}</div>
              </div>

              <div>
                <div className="text-gray-600 font-medium mb-1">Hiring Manager</div>
                <div className="text-gray-900 font-semibold">{candidate?.assigned_hiring_manager_name || "—"}</div>
              </div>

              <div>
                <div className="text-gray-600 font-medium mb-1">HR BP</div>
                <div className="text-gray-900 font-semibold">{candidate?.assigned_hr_bp_name || "—"}</div>
              </div>

              <div>
                <div className="text-gray-600 font-medium mb-1">BU Head</div>
                <div className="text-gray-900 font-semibold">{candidate?.assigned_bu_head_name || "—"}</div>
              </div>

              <div>
                <div className="text-gray-600 font-medium mb-1">Report Manager</div>
                <div className="text-gray-900 font-semibold">{candidate?.assigned_report_manager_name || "—"}</div>
              </div>
            </>
          )}

          {!candidate?.has_job_submission && (
            <div className="border-t pt-3">
              <p className="text-gray-500 italic text-xs">Additional users will appear as the candidate proceeds through the recruitment process.</p>
            </div>
          )}
        </div>
      </div>
      {/* #813: Owner and Recruiter as two fields. Read-only. Shown when they differ (an organization owner always shows). */}
      {(candidate?.candidate_owner_is_org ||
        (candidate?.candidate_owner_name || "") !== (candidate?.candidate_recruiter_name || "")) && (
        <div className="bg-white border rounded-2xl shadow-sm mt-4">
          <div className="border-b px-5 py-4">
            <h3 className="text-sm font-semibold text-gray-900">Owner and Recruiter</h3>
          </div>
          <div className="px-5 py-4 text-xs space-y-2">
            <div>
              <div className="text-gray-500">Owner</div>
              <div className="text-gray-900 font-semibold">
                {candidate?.candidate_owner_is_org ? "Organization" : candidate?.candidate_owner_name || "—"}
              </div>
            </div>
            <div>
              <div className="text-gray-500">Recruiter</div>
              <div className="text-gray-900 font-semibold">{candidate?.candidate_recruiter_name || "—"}</div>
            </div>
          </div>
        </div>
      )}
      </>
    );
  }

  return (
    <div className="bg-white border rounded-2xl shadow-sm">
      <div className="border-b px-5 py-4">
        <h3 className="text-sm font-semibold text-gray-900">Edit Users & BU</h3>
      </div>
      <div className="px-5 py-4 space-y-4">
        <div>
          <label className="block text-sm font-medium text-gray-700 mb-2">Recruiter</label>
          <select
            value={selectedRecruiter}
            onChange={(e) => setSelectedRecruiter(e.target.value)}
            disabled={loadingRecruiters}
            className="w-full px-3 py-2 border border-gray-300 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
          >
            <option value="">{loadingRecruiters ? "Loading recruiters..." : "Select a recruiter"}</option>
            {recruiters.map((recruiter) => (
              <option key={recruiter.user_id} value={recruiter.user_id}>
                {recruiter.user_name} ({recruiter.user_email})
              </option>
            ))}
          </select>
        </div>

        <div>
          <label className="block text-sm font-medium text-gray-700 mb-2">Business Unit</label>
          <div className="text-sm text-gray-900">{candidateBuName || "Not yet submitted to a BU"}</div>
          <p className="mt-1 text-xs text-gray-500">Set when the candidate is first submitted to a business unit.</p>
        </div>
      </div>
      <div className="border-t px-5 py-4 flex gap-3 justify-end">
        <button
          onClick={() => setIsEditing(false)}
          disabled={saving}
          className="px-4 py-2 border border-gray-300 text-gray-700 rounded-lg hover:bg-gray-50 transition font-medium text-sm disabled:opacity-50"
        >
          Cancel
        </button>
        <button
          onClick={handleSave}
          disabled={saving || !selectedRecruiter}
          className="px-4 py-2 bg-blue-600 text-white rounded-lg hover:bg-blue-700 transition font-medium text-sm disabled:opacity-50 disabled:cursor-not-allowed"
        >
          {saving ? "Saving..." : "Save"}
        </button>
      </div>
    </div>
  );
}

export default function CandidateDetailsScreen({
  apiState,
  candidate,
  onBack,
  onUpdateCandidate,
  onReloadCandidate,
  onRefreshCandidates,
  setSelectedCandidate,
  limitedMode = false,
  defaultTab = "profile",
  autoOpenSchedule = false,
}) {
  const currentRole = localStorage.getItem("hrms_role") || "user";
  const [activeTab, setActiveTab] = useState(defaultTab || "profile");
  const [statusData, setStatusData] = useState(null);
  const [notice, setNotice] = useState("");
  const [noticeType, setNoticeType] = useState("success");
  const [showAssignModal, setShowAssignModal] = useState(false);
  // "Submit to Job" before the bench, "Submit to Client" for an employee (the modal re-checks per job)
  const [submitAction, setSubmitAction] = useState(null);
  useEffect(() => {
    let live = true;
    if (!candidate?.id) return undefined;
    getSubmissionReadiness(candidate.id)
      .then((r) => live && setSubmitAction(r?.action || null))
      .catch((err) => console.error("[CandidateDetails] Could not check submission readiness:", err));
    return () => {
      live = false;
    };
  }, [candidate?.id]);
  const [isChecklistAssigned, setIsChecklistAssigned] = useState(false);
  const [showScheduleMenu, setShowScheduleMenu] = useState(false);
  const scheduleMenuRef = useRef(null);
  const notesMenuRef = useRef(null);
  const [showScheduleModal, setShowScheduleModal] = useState(false);
  const [scheduleType, setScheduleType] = useState("");
  const [scheduleForm, setScheduleForm] = useState(initialScheduleForm);
  const [scheduleErrors, setScheduleErrors] = useState({});
  const [scheduling, setScheduling] = useState(false);
  const [users, setUsers] = useState([]);
  const [loadingUsers, setLoadingUsers] = useState(false);
  const [showPanelMemberDropdown, setShowPanelMemberDropdown] = useState(false);
  const [panelSearch, setPanelSearch] = useState("");
  const [preonboardingModal, setPreonboardingModal] = useState(false);
  const [radioStatus] = useState("");
  const [updatedStatus, setUpdatedStatus] = useState(null);
  const [notes, setNotes] = useState([]);
  const [loadingNotes, setLoadingNotes] = useState(false);
  const [noteInput, setNoteInput] = useState("");
  const [showNotesMenu, setShowNotesMenu] = useState(false);
  const [showNoteModal, setShowNoteModal] = useState(false);
  const [noteText, setNoteText] = useState("");
  const [savingNote, setSavingNote] = useState(false);
  const [showActivityModal, setShowActivityModal] = useState(false);
  const [showMergeModal, setShowMergeModal] = useState(false);
  const [selectedActivityType, setSelectedActivityType] = useState("");
  const [activityNote, setActivityNote] = useState("");
  const [activityLogging, setActivityLogging] = useState(false);
  const [candidateJobs, setCandidateJobs] = useState([]);
  // A screening call is a first conversation, not an interview round (round names come from the server)
  const [roundLevels, setRoundLevels] = useState({});
  // the server decides each round's level; a SCREEN round is a screening call (no job needed)
  const isScreeningCall = roundLevels[scheduleForm?.roundName || ""] === "SCREEN";
  // The same rounds as Log Interview, from the server
  const [roundNameOptions, setRoundNameOptions] = useState([]);
  // every online interview is recorded (CEO 2026-11-28): the server says whether Microsoft currently allows it
  const [recording, setRecording] = useState(null);
  useEffect(() => {
    getInterviewLogOptions()
      .then((options) => {
        setRecording(options?.recording || null);
        setRoundNameOptions((options?.interview_types || []).map((name) => ({ label: name, value: name })));
        setRoundLevels(options?.interview_levels || {});
      })
      .catch((err) => {
        console.error("[Candidate] Interview rounds unavailable:", err);
        showNotice(`Could not load the interview rounds: ${err.message}`, "error");
      });
  }, []);
  const [selectedJobId, setSelectedJobId] = useState("");
  const [loadingCandidateJobs, setLoadingCandidateJobs] = useState(false);
  // Where the candidate is in screen -> L1 -> L2 -> offer, and what is needed next
  const [hiringStage, setHiringStage] = useState(null);
  // a BU Head or above may waive the round the candidate is waiting on (the server checks too)
  const [waivingLevel, setWaivingLevel] = useState(null);
  const waivableLevel =
    isBuLeader() && hasPermission("convert-to-employee", "edit") && !hiringStage?.closed_at &&
    ["L1", "L2"].includes(hiringStage?.stage) ? hiringStage.stage : null;
  // the pipeline says the round was sat and needs the hiring manager's decision (mixed feedback)
  const decisionPending = (hiringStage?.blockers || []).some((b) => b.includes("hiring manager to decide"));
  useEffect(() => {
    if (!candidate?.id) return undefined;
    let live = true;
    getCandidatePipeline(candidate.id)
      .then((data) => { if (live) setHiringStage(data); })
      .catch((err) => console.warn("[CandidateDetails] hiring stage unavailable:", err?.message || err));
    return () => { live = false; };
  }, [candidate?.id]);
  const [offerId, setOfferId] = useState(null);
  const [previousOffer, setPreviousOffer] = useState([]);
  const [previousOfferModalState, setPreviousOfferModalState] = useState(false);
  const [screenError, setScreenError] = useState(null);
  const isApproved = candidate?.pipelineStatus === "Pre-Onboarding";
  const panelMemberDropdownRef = useRef(null);
  const noticeTimerRef = useRef(null);
  const candidateTabs = limitedMode
    ? ["feedback"]
    : [
        "profile",
        "messages",
        "interview",
        "intelligence",
        "documents",
        "tasks",
        "history",
      ];

  const canShowFullActions = !limitedMode;

  useEffect(() => {
    if (limitedMode) return;
    const fetchCandidateOffer = async () => {
      const canOffer = await getAllOffers({ candidate_id: candidate?.id });
      setPreviousOffer(canOffer?.offers);
    };
    fetchCandidateOffer();
  }, [candidate?.id, limitedMode]);

  useEffect(() => {
    if (limitedMode) {
      setActiveTab("feedback");
      return;
    }
    setActiveTab(defaultTab || "profile");
  }, [defaultTab, limitedMode]);


  useEffect(() => {
    if (limitedMode || !candidate?.id) return;
    const fetchStatus = async () => {
      try {
        const res = await getCandidateStatus(candidate.id);
        setStatusData(res);
      } catch (err) {
        console.error("Failed to fetch candidate status", err);
      }
    };
    fetchStatus();
  }, [candidate?.id, updatedStatus, limitedMode]);

  // every click and saved change: the pipeline status is re-read in the background (nothing is cleared)
  useSoftRefresh(async () => {
    if (limitedMode || !candidate?.id) return;
    setStatusData(await getCandidateStatus(candidate.id));
  });

  useEffect(() => {
    if (limitedMode || !candidate?.id) return;
    const checkChecklist = async () => {
      try {
        const res = await getCandidateChecklists(candidate.id);
        setIsChecklistAssigned(Boolean(res?.length > 0));
      } catch (err) {
        console.error("Failed to check checklist", err);
      }
    };
    checkChecklist();
  }, [candidate?.id, limitedMode]);

  useEffect(() => {
    if (!candidate?.id) return;
    const loadNotes = async () => {
      try {
        setLoadingNotes(true);
        const response = await getCandidateNotes(candidate?.id);
        setNotes(response?.notes || []);
      } catch (error) {
        console.error("Failed to fetch candidate notes", error);
      } finally {
        setLoadingNotes(false);
      }
    };
    loadNotes();
  }, [candidate?.id]);


  useEffect(() => {
    const handleClickOutside = (event) => {
      if (
        scheduleMenuRef.current &&
        !scheduleMenuRef.current.contains(event.target)
      ) {
        setShowScheduleMenu(false);
      }
    };
    if (showScheduleMenu) {
      document.addEventListener("mousedown", handleClickOutside);
    }
    return () => {
      document.removeEventListener("mousedown", handleClickOutside);
    };
  }, [showScheduleMenu]);
  useEffect(() => {
    const handleClickOutside = (event) => {
      if (
        notesMenuRef.current &&
        !notesMenuRef.current.contains(event.target)
      ) {
        setShowNotesMenu(false);
      }
    };
    if (showNotesMenu) {
      document.addEventListener("mousedown", handleClickOutside);
    }
    return () => {
      document.removeEventListener("mousedown", handleClickOutside);
    };
  }, [showNotesMenu]);

  useEffect(() => {
    const handleClickOutside = (event) => {
      if (
        panelMemberDropdownRef.current &&
        !panelMemberDropdownRef.current.contains(event.target)
      ) {
        setShowPanelMemberDropdown(false);
      }
    };
    if (showPanelMemberDropdown) {
      document.addEventListener("mousedown", handleClickOutside);
    }
    return () => {
      document.removeEventListener("mousedown", handleClickOutside);
    };
  }, [showPanelMemberDropdown]);

  useEffect(() => {
    if (!showScheduleModal) return;
    const fetchUsers = async () => {
      try {
        setLoadingUsers(true);
        setUsers(await getUserDirectory());
      } catch (err) {
        console.error("Failed to fetch users", err);
        showNotice("Failed to load panel members", "error");
      } finally {
        setLoadingUsers(false);
      }
    };
    fetchUsers();
  }, [showScheduleModal]);

  const interviewerOptions = useMemo(() => {
    if (!Array.isArray(users)) return [];
    return users
      .filter((user) => user?.user_id)
      .map((user) => ({
        value: user.user_id,
        label: user.job_title ? `${user.user_name || "Unknown"} (${user.job_title})` : user.user_name || "Unknown",
      }));
  }, [users]);

  const selectedPanelMembers = useMemo(() => {
    return interviewerOptions.filter((option) =>
      scheduleForm.interviewerIds.includes(option.value),
    );
  }, [interviewerOptions, scheduleForm.interviewerIds]);

  const filteredPanelMembers = useMemo(() => {
    if (!panelSearch.trim()) return interviewerOptions;
    return interviewerOptions.filter((member) =>
      member.label.toLowerCase().includes(panelSearch.toLowerCase()),
    );
  }, [panelSearch, interviewerOptions]);

  useEffect(() => {
    return () => {
      if (noticeTimerRef.current) {
        clearTimeout(noticeTimerRef.current);
      }
    };
  }, []);
  useEffect(() => {
    if (limitedMode) {
      setActiveTab("feedback");
    }
  }, [limitedMode]);

  const showNotice = (message, type = "success", duration = 3000) => {
    if (type === "error") {
      // one place for every error, shown where the person is working: the open pop-up, else the page; the newest
      // replaces the last, so a refused request is never said twice (#706)
      showError(message);
      return;
    }
    setNotice(message);
    setNoticeType(type);
    if (noticeTimerRef.current) {
      clearTimeout(noticeTimerRef.current);
    }
    noticeTimerRef.current = setTimeout(() => {
      setNotice("");
    }, duration);
  };

  useEffect(() => {
    if (limitedMode) return;
    // Load candidate job applications for Schedule button visibility
    const loadCandidateJobs = async () => {
      try {
        const candidateId = candidate?.candidate_id ?? candidate?.id ?? candidate?._id;
        const response = await getCandidateApplications(candidateId);
        const applications = response?.applications ?? [];
        setCandidateJobs(applications);
      } catch (error) {
        console.error("Failed to fetch candidate jobs:", error);
        setCandidateJobs([]);
      }
    };
    if (candidate?.id) {
      loadCandidateJobs();
    }
  }, [candidate?.id, candidate?.candidate_id, candidate?._id, limitedMode]);

  const buildTemplateValues = (templateName, type) => {
    const candidateName = candidate?.name || "Candidate";
    const jobTitle = candidate?.jobTitle || "Interview";
    if (templateName === "Face to Face Interview") {
      return getFaceToFaceInterviewEmailTemplate({ candidateName, jobTitle });
    }
    if (templateName === "Online Interview") {
      return getOnlineInterviewEmailTemplate({ candidateName, jobTitle });
    }
    if (type === "faceToFace") {
      return getFaceToFaceInterviewEmailTemplate({ candidateName, jobTitle });
    }
    return getOnlineInterviewEmailTemplate({ candidateName, jobTitle });
  };

  const recomputeEndTime = (dateValue, startTimeValue, durationValue) => {
    if (!dateValue || !startTimeValue || !durationValue) return "";
    const start = new Date(`${dateValue}T${startTimeValue}`);
    if (Number.isNaN(start.getTime())) return "";
    const end = new Date(start.getTime() + Number(durationValue) * 60 * 1000);
    const hours = String(end.getHours()).padStart(2, "0");
    const minutes = String(end.getMinutes()).padStart(2, "0");
    return `${hours}:${minutes}`;
  };

  const openScheduleModal = async (type) => {
    const today = new Date();
    const year = today.getFullYear();
    const month = String(today.getMonth() + 1).padStart(2, "0");
    const day = String(today.getDate()).padStart(2, "0");
    const defaultDate = `${year}-${month}-${day}`;
    const defaultTemplate =
      type === "online" ? "Online Interview" : "Face to Face Interview";
    const defaults = buildTemplateValues(defaultTemplate, type);
    setShowScheduleMenu(false);
    setScheduleType(type);
    setScheduleErrors({});
    setPanelSearch("");
    setShowPanelMemberDropdown(false);
    setScheduleForm({
      ...initialScheduleForm,
      interviewDate: defaultDate,
      meetingPlatform: type === "online" ? "Microsoft Teams" : "In Person",
      emailTemplate: defaultTemplate,
      emailSubject: defaults.subject,
      emailBody: defaults.body,
    });
    try {
      setLoadingCandidateJobs(true);
      const candidateId =
        candidate?.candidate_id ?? candidate?.id ?? candidate?._id;
      const response = await getCandidateApplications(candidateId);
      const applications = response?.applications ?? [];
      setCandidateJobs(applications);
      setSelectedJobId("");
    } catch (error) {
      console.error("Failed to fetch candidate applications", error);
      setCandidateJobs([]);
      setSelectedJobId("");
    } finally {
      setLoadingCandidateJobs(false);
    }
    setShowScheduleModal(true);
  };

  // opened once when the screen is asked to (autoOpenSchedule), not again on every render;
  // the ref holds the latest openScheduleModal so the effect needn't re-run when it changes
  const openScheduleRef = useRef(openScheduleModal);
  openScheduleRef.current = openScheduleModal;
  const autoOpenedSchedule = useRef(false);
  useEffect(() => {
    if (!autoOpenSchedule || autoOpenedSchedule.current) return;
    autoOpenedSchedule.current = true;
    openScheduleRef.current("online");
  }, [autoOpenSchedule]);

  const closeScheduleModal = () => {
    if (scheduling) return;
    setShowScheduleModal(false);
    setScheduleType("");
    setScheduleErrors({});
    setPanelSearch("");
    setShowPanelMemberDropdown(false);
    setCandidateJobs([]);
    setSelectedJobId("");
    setScheduleForm(initialScheduleForm);
  };

  const handleScheduleInputChange = (field, value) => {
    setScheduleForm((prev) => {
      const updated = {
        ...prev,
        [field]: value,
      };
      if (field === "emailTemplate") {
        const templateValues = buildTemplateValues(value, scheduleType);
        updated.emailSubject = templateValues.subject;
        updated.emailBody = templateValues.body;
      }
      if (
        field === "interviewDate" ||
        field === "startTime" ||
        field === "durationMinutes"
      ) {
        updated.endTime = recomputeEndTime(
          field === "interviewDate" ? value : updated.interviewDate,
          field === "startTime" ? value : updated.startTime,
          field === "durationMinutes" ? value : updated.durationMinutes,
        );
      }
      return updated;
    });

    if (scheduleErrors[field]) {
      setScheduleErrors((prev) => ({
        ...prev,
        [field]: "",
      }));
    }
  };

  const togglePanelMember = (memberId) => {
    const currentIds = Array.isArray(scheduleForm?.interviewerIds)
      ? scheduleForm?.interviewerIds
      : [];
    const isAlreadySelected = currentIds.includes(memberId);

    if (!isAlreadySelected && currentIds.length >= 4) {
      setScheduleErrors((prev) => ({
        ...prev,
        interviewerIds: "Maximum 4 panel members allowed",
      }));
      return;
    }
    const updatedIds = isAlreadySelected
      ? currentIds.filter((id) => id !== memberId)
      : [...currentIds, memberId];

    handleScheduleInputChange("interviewerIds", updatedIds);
  };

  const computedDateTime = useMemo(() => {
    if (
      !scheduleForm.interviewDate ||
      !scheduleForm.startTime ||
      !scheduleForm.endTime
    ) {
      return { startDateTime: "", endDateTime: "" };
    }
    // read in the time zone picked on the form (it was ignored: the browser's own zone was used)
    const start = zonedToDate(scheduleForm.interviewDate, scheduleForm.startTime, scheduleForm.timezone);
    const end = zonedToDate(scheduleForm.interviewDate, scheduleForm.endTime, scheduleForm.timezone);
    if (!start || !end) {
      return { startDateTime: "", endDateTime: "" };
    }
    if (end.getTime() <= start.getTime()) {
      end.setDate(end.getDate() + 1);
    }
    // the API stores UTC
    return {
      startDateTime: start.toISOString(),
      endDateTime: end.toISOString(),
    };
  }, [
    scheduleForm.interviewDate,
    scheduleForm.startTime,
    scheduleForm.endTime,
    scheduleForm.timezone,
  ]);

  const validateScheduleForm = () => {
    const errors = {};
    if (!scheduleForm.roundName.trim()) {
      errors.roundName = "Round name is required";
    }
    if (
      !Array.isArray(scheduleForm.interviewerIds) ||
      !scheduleForm.interviewerIds.length
    ) {
      errors.interviewerIds = "Please select at least one panel member";
    }
    const isMoreThanFourMembers =
      Array.isArray(scheduleForm?.interviewerIds) &&
      scheduleForm?.interviewerIds?.length > 4;

    if (isMoreThanFourMembers) {
      errors.interviewerIds = "Maximum 4 panel members allowed";
    }
    if (!scheduleForm.interviewDate) {
      errors.interviewDate = "Interview date is required";
    }
    if (!scheduleForm.startTime) {
      errors.startTime = "Start time is required";
    }
    if (!scheduleForm.endTime) {
      errors.endTime = "End time is required";
    }
    if (!scheduleForm.durationMinutes) {
      errors.durationMinutes = "Duration is required";
    }
    if (!scheduleForm.timezone) {
      errors.timezone = "Timezone is required";
    }
    if (!computedDateTime.startDateTime || !computedDateTime.endDateTime) {
      errors.startTime = "Please provide valid interview timing";
    }
    if (scheduleType === "faceToFace" && !scheduleForm.location.trim()) {
      errors.location = "Location is required";
    }
    if (!scheduleForm.emailSubject.trim()) {
      errors.emailSubject = "Email subject is required";
    }
    if (!scheduleForm.emailBody.trim()) {
      errors.emailBody = "Email body is required";
    }
    // A job is asked for only when the candidate is submitted to one, and not for a screening call
    // (a first conversation, possibly for future hiring)
    if (!selectedJobId && candidateJobs?.length > 0 && !isScreeningCall) {
      errors.selectedJobId = "Please select a job";
    }
    setScheduleErrors(errors);
    // never block silently: some checked fields (the invite email) are not shown in this form
    if (Object.keys(errors).length) {
      showNotice(`Can't schedule yet: ${Object.values(errors).join(". ")}`, "error", 6000);
    }
    return Object.keys(errors).length === 0;
  };

  const buildFaceToFaceEmailBody = (jobDescription = "") => {
    return `${scheduleForm.emailBody}

Location: ${scheduleForm.location}
Date: ${scheduleForm.interviewDate}
Start Time: ${scheduleForm.startTime}
End Time: ${scheduleForm.endTime}
Duration: ${scheduleForm.durationMinutes} minutes
Timezone: ${scheduleForm.timezone}
Meeting Platform: ${scheduleForm?.meetingPlatform}

${
  jobDescription
    ? `

Job Description:
${jobDescription}
`
    : ""
}
`;
  };

  const handleConvertToEmployee = async () => {
    if (!candidate?.id) {
      showNotice("Candidate details are missing", "error");
      return;
    }
    if (!candidate.candidateJoiningDate) {
      showNotice("Candidate has no joining date set - required to convert to employee", "error");
      return;
    }
    const buId = candidate.business_unit_id || candidate.associated_bu_id || candidate.submission_bu_id;
    if (!buId) {
      showNotice("Candidate has no business unit assigned - required to convert to employee", "error");
      return;
    }
    try {
      // Creates the Employee and their login. The backend carries the BU,
      // employer company and (for a client job) the project allocation
      // forward from the job the candidate was hired for.
      const response = await apiFetch("/api/v1/employees/convert-candidate", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${localStorage.getItem("hrms_token")}`,
        },
        body: JSON.stringify({
          candidate_id: candidate.id,
          employee_email: candidate.email || candidate.candidate_email || "",
          joining_date: candidate.candidateJoiningDate,
          business_unit_id: buId,
          first_name: candidate.candidateFirstName || (candidate.name || candidate.candidate_name || "").split(" ")[0] || null,
          last_name: candidate.candidateLastName || (candidate.name || candidate.candidate_name || "").split(" ").slice(1).join(" ") || null,
          job_title: candidate.jobTitle || null,
        }),
      });
      if (!response.ok) {
        const detail = await response.json().catch(() => ({}));
        throw new Error(detail?.detail || "Failed to convert candidate to employee");
      }
      const result = await response.json();
      showNotice(
        result.allocation_id
          ? "Converted to employee and allocated to the job's client"
          : "Candidate converted to employee",
        "success",
      );
      await onRefreshCandidates?.();
      onBack?.();
    } catch (error) {
      showNotice("Failed to convert candidate to employee: " + error.message, "error");
    }
  };

  const handleScheduleInterview = async () => {
    if (!candidate?.id) {
      showNotice("Candidate details are missing", "error");
      return;
    }
    if (!validateScheduleForm()) {
      return;
    }
    if (!candidate?.email) {
      showNotice("Candidate email is missing", "error");
      return;
    }
    const what = isScreeningCall
      ? "Screening call"
      : scheduleType === "online"
      ? "Online interview"
      : "Face-to-face interview";
    // 1. Book it: the only step the person waits for (#621)
    let interviewId = null;
    let selectedApplication = null;
    const form = { ...scheduleForm };
    const timing = { ...computedDateTime };
    const type = scheduleType;
    try {
      setScheduling(true);
        const candidateId =
        candidate?.candidate_id || candidate?.id || candidate?._id || null;
      if (selectedJobId) {
        const applicationRes = await getCandidateApplications(candidateId);
        selectedApplication =
          (applicationRes?.applications ?? []).find?.(
            (application) => String(application?.job_id) === String(selectedJobId),
          ) ?? null;
      }
      const panelRes = await createInterviewPanel({
        candidateId: candidate.id,
        roundName: form.roundName.trim(),
        jobId: selectedApplication?.job_id,
      });
      const panelId = panelRes?.id;
      if (!panelId) {
        throw new Error("the round was not created (no panel ID returned)");
      }
      await Promise.all(
        form.interviewerIds.map((interviewerId) =>
          assignPanelMember({ panelId, interviewerId }),
        ),
      );
      const interviewRes = await createInterview({
        panelId,
        candidateId: candidate.id,
        startTime: timing.startDateTime,
        endTime: timing.endDateTime,
        meetingLink: "",
        outlookEventId: "",
        status: "Scheduled",
        mode: type === "faceToFace" ? "IN_PERSON" : "ONLINE",
      });
      interviewId = interviewRes?.id;
      if (!interviewId) {
        throw new Error("the booking was not confirmed (no interview ID returned)");
      }
    } catch (err) {
      console.error("[Schedule] not booked", err);
      setScheduling(false);
      showNotice(`${what} not booked: ${err?.message || "the server did not answer"}. Nothing was sent; try again.`,
        "error", 8000);
      return;
    }

    // 2. Booked. The person is not held: the Teams meeting and the candidate's invitation are queued by the backend
    // for every booked call (retried; problems land on the candidate's history). The rest runs here without waiting.
    setScheduling(false);
    closeScheduleModal();
    setActiveTab("interview");
    setInterviewsVersion((n) => n + 1);
    showNotice(
      type === "online"
        ? `${what} booked. The Teams invite and the candidate's email go out automatically.`
        : `${what} booked.`,
    );
    const problems = [];
    const attempt = async (label, step) => {
      try {
        await step();
      } catch (err) {
        console.error(`[Schedule] booked, but ${label} failed`, err);
        problems.push(`${label} (${err?.message || "no answer"})`);
      }
    };
    // a screening call is not an interview: it moves a new candidate to Screening, never someone further along back
    const currentStage = statusData?.pipeline_status || "";
    await attempt("the candidate's stage", async () => {
      if (!isScreeningCall) {
        await updateCandidateStatus(candidate.id, { pipeline_status: "Interview" });
      } else if (!currentStage || currentStage === "Applied") {
        await updateCandidateStatus(candidate.id, { pipeline_status: "Screening" });
      }
      setStatusData(await getCandidateStatus(candidate.id));
    });
    await attempt("the history entry", () =>
      createCandidateHistoryEvent(candidate?.id, {
        event_type: HISTORY_EVENT_TYPES.INTERVIEW_SCHEDULED,
        note: `${form.roundName?.trim?.() || "Interview"} booked for ${form.interviewDate || "-"} from ${form.startTime || "-"} to ${form.endTime || "-"} ${bookerZone()} (${type || "online"}).`,
        interview_id: interviewId,
        performed_by_name: localStorage?.getItem?.("hrms_user_name") || "HR User",
        // recorded when it is booked, not at the interview's time (#669: it showed as the latest update after a move)
      }),
    );
    let jobDescription = "";
    if (selectedApplication?.job_id) {
      await attempt("the job description", async () => {
        const activeJobsRes = await getActiveJobs();
        const matchedJob = activeJobsRes?.jobs?.find?.(
          (job) => String(job?.job_id) === String(selectedApplication?.job_id),
        );
        jobDescription = matchedJob?.job_description || matchedJob?.description || "";
      });
    }
    if (type !== "online") {
      // an in-person interview has no Teams meeting: its invitation is the email written on the form
      await attempt("the candidate's email", () =>
        sendPlainEmail({
          toEmail: candidate.candidate_email,
          subject: form.emailSubject.trim(),
          bodyContent: buildFaceToFaceEmailBody(jobDescription),
          isHtml: false,
          ccEmails: form?.ccEmails?.split(",")?.map((email) => email.trim())?.filter(Boolean) ?? [],
        }),
      );
    }
    // The panel's brief goes with their reminder an hour before the call, built from everything known by then
    // (reported issue #3: sent at booking it had no details).
    await onRefreshCandidates?.();
    if (problems.length) {
      showNotice(`${what} is booked; don't book it again. Not done: ${problems.join("; ")}.`, "error", 10000);
    }
  };
  const fullName =
    candidate?.name ||
    `${candidate?.first_name || ""} ${candidate?.last_name || ""}`.trim() ||
    "Candidate";


  const openOfferModal = () => {
    setPreonboardingModal(true);
  };

  const handleSaveNote = async () => {
    if (!noteText?.trim()) {
      showNotice("Please enter note content", "error");

      return;
    }
    try {
      setSavingNote(true);

      await createCandidateNote(candidate?.id, {
        content: noteText?.trim(),
        category: "General",
      });
      const updatedNotes = await getCandidateNotes(candidate?.id);
      setNotes(updatedNotes?.notes || []);
      setNoteText("");
      setShowNoteModal(false);
      showNotice("Note added successfully", "success");
    } catch (error) {
      console.error("Failed to save candidate note", error);
      showNotice("Failed to save note", "error");
    } finally {
      setSavingNote(false);
    }
  };

  const handleAddNote = async () => {
    if (!noteInput?.trim()) {
      return;
    }
    try {
      setSavingNote(true);
      await createCandidateNote(candidate?.id, {
        content: noteInput?.trim(),
        category: "General",
      });
      const updatedNotes = await getCandidateNotes(candidate?.id);
      setNotes(updatedNotes?.notes || []);
      setNoteInput("");
      showNotice("Note added successfully", "success");
    } catch (error) {
      console.error("Failed to save candidate note", error);
      setScreenError("Failed to save note");
    } finally {
      setSavingNote(false);
    }
  };

  const [historyVersion, setHistoryVersion] = useState(0);
  // bumped when an interview is booked, so the Interview tab reloads even when it is already open
  const [interviewsVersion, setInterviewsVersion] = useState(0);
  // Permanent deletes: CEO and super users only (the server enforces the same flag)
  const canDeleteRecords = useMemo(() => {
    try {
      return Boolean(JSON.parse(localStorage.getItem("hrms_authority") || "{}").can_delete_records);
    } catch (err) {
      console.warn("[CandidateDetails] could not read the authority flags:", err);
      return false;
    }
  }, []);
  const handleDeleteCandidate = async () => {
    const label = candidate?.email || candidate?.id;
    if (window.prompt(`This permanently deletes ${label} and everything attached: history, interviews, documents, tasks. It cannot be undone.\n\nType DELETE to confirm.`) !== "DELETE") {
      return;
    }
    try {
      await deleteCandidate(candidate?.id);
      await onRefreshCandidates?.();
      window.location.assign("/candidates");
    } catch (error) {
      console.error("Failed to delete candidate", error);
      showNotice(`Could not delete: ${error?.message || "unknown error"}`, "error");
    }
  };
  const handleLogActivity = async () => {
    if (!selectedActivityType || !activityNote.trim()) {
      return;
    }
    try {
      setActivityLogging(true);
      await createCandidateHistoryEvent(candidate?.id, {
        event_type: LOGGED_ACTIVITY_EVENT[selectedActivityType] || HISTORY_EVENT_TYPES.ACTIVITY_LOGGED,
        note: activityNote.trim(),
      });
      setHistoryVersion((n) => n + 1);
      setShowActivityModal(false);
      setSelectedActivityType("");
      setActivityNote("");
      showNotice("Activity logged successfully", "success");
    } catch (error) {
      console.error("Failed to log activity", error);
      showNotice(`Failed to log activity: ${error?.message || "unknown error"}`, "error");
    } finally {
      setActivityLogging(false);
    }
  };

  const handleArchiveToggle = async () => {
    try {
      const currentStatus = candidate?.accountStatus || statusData?.status;
      const nextStatus = currentStatus === "Inactive" ? "Active" : "Inactive";
      const response = await updateCandidateStatus(candidate?.id, {
        status: nextStatus,
      });
      if (response?.status !== "success") {
        throw new Error(response?.message || "The server did not confirm the change");
      }
      setStatusData((prev) => ({
        ...prev,
        status: nextStatus,
      }));
      candidate.accountStatus = nextStatus;
      await onRefreshCandidates?.();
      setUpdatedStatus(Date.now());
      showNotice(
        nextStatus === "Inactive"
          ? "Candidate archived: hidden from the candidate list and no outreach"
          : "Candidate unarchived",
        "success",
      );
    } catch (error) {
      console.error("Failed to update candidate status", error);
      showNotice(`Could not archive/unarchive: ${error?.message || "unknown error"}`, "error");
    }
  };

  const handlePreOnboardingAction = async (record, action) => {
    try {
      const res = await managerReviewApprove(record, action);
      if (res?.status === "success") {
        if (action === "Approve") {
          const emailSend = await sendPlainEmail({
            toEmail: candidate?.email,
            subject: "Pre-Onboarding Task",
            bodyContent: getEmailBodyHTML(candidate?.name),
            isHtml: false,
          });
          if (emailSend?.status === "success") {
            showNotice(
              `Candidate ${candidate?.name} approved for Pre-Onboarding`,
              "success"
            );
          }
        } else {
          showNotice(`Candidate ${candidate?.name} has been rejected`, "success");
        }
      }
    } catch (err) {
      setScreenError(
        action === "Approve"
          ? "Candidate already moved to Pre-Onboarding"
          : "Failed to reject candidate",
      );
    }
  };

  return (
    <>
      <div className="grid gap-5">
        <ScreenErrorDisplay
          error={screenError}
          onDismiss={() => setScreenError(null)}
        />
        <InPopupOrPage show={notice}>
          {notice ? (
            <div
              role={noticeType === "error" ? "alert" : "status"}
              className={`rounded-xl border px-4 py-3 text-sm font-medium ${
                noticeType === "error"
                  ? "border-red-200 bg-red-50 text-red-700"
                  : "border-green-200 bg-green-50 text-green-700"
              }`}
            >
              {notice}
            </div>
          ) : null}
        </InPopupOrPage>

        <div className="bg-white border border-gray-200 rounded-2xl shadow-sm">
          <div className="px-6 py-5 flex flex-col xl:flex-row xl:items-center xl:justify-between gap-6 overflow-visible">
            <div className="flex items-start gap-4 min-w-0">
              <div className="w-14 h-14 rounded-full bg-orange-500 text-white flex items-center justify-center text-lg font-semibold shrink-0">
                {(fullName || "C")
                  .split(" ")
                  .map((w) => w[0])
                  .join("")
                  .slice(0, 2)
                  .toUpperCase()}
              </div>

              <div className="min-w-0">
                <div className="flex items-center gap-3 flex-wrap">
                  <h2 className="text-lg font-semibold text-gray-900 truncate">
                    {fullName}
                  </h2>
                  {candidate?.is_guidewire_candidate && (
                    <span
                      title="Guidewire candidate — our bread and butter, nurture for conversion"
                      className="rounded-full bg-blue-100 px-2.5 py-1 text-xs font-semibold text-blue-700 shrink-0"
                    >
                      Guidewire
                    </span>
                  )}
                  {statusData?.status && (
                    <StatusBadge type="account" value={statusData.status} />
                  )}
                  {preonboardingModal && (
                    <PreonboardingModal
                      fullName={fullName}
                      candidate={candidate}
                      onClose={() => setPreonboardingModal(false)}
                      status={radioStatus}
                      offerId={offerId}
                      onSuccess={(data) => {
                        setOfferId(data?.id);
                        setUpdatedStatus(data);
                      }}
                    />
                  )}

                  {previousOfferModalState ? (
                    <PreviousOfferModal
                      onClose={() => setPreviousOfferModalState(false)}
                      previousOffer={previousOffer}
                    />
                  ) : null}
                  {statusData?.pipeline_status && (
                    <StatusDropdown statusData={statusData} />
                  )}
                  <CandidateThunderSwitch candidateId={candidate?.candidate_id ?? candidate?.id ?? candidate?._id} />
                </div>
                <div className="mt-1 flex flex-wrap items-center gap-x-5 gap-y-1 text-sm text-gray-500">
                  {candidate?.email ? (
                    <a
                      href={`mailto:${candidate.candidate_email}`}
                      className="truncate text-blue-600 hover:underline"
                    >
                      {candidate.candidate_email}
                    </a>
                  ) : (
                    <span>-</span>
                  )}
                  {candidate?.phone ? (
                    <a
                      href={`tel:${candidate.candidate_mobile}`}
                      className="hover:underline"
                    >
                      {candidate.candidate_mobile}
                    </a>
                  ) : (
                    <span>-</span>
                  )}
                  <span className="truncate">{candidate?.jobTitle || "-"}</span>
                  {hiringStage?.stage ? (
                    <span className="text-gray-700">
                      Hiring stage: <strong>{hiringStage.stage}</strong>
                      {hiringStage.blockers?.length ? ` · Next: ${hiringStage.blockers.join("; ")}` : ""}
                      {(hiringStage.waivers || []).map((w) => (
                        <span key={w.level} className="ml-1 text-amber-700" title={w.reason}>
                          · {w.level} waived{w.waived_by ? ` by ${w.waived_by}` : ""}: {w.reason}
                        </span>
                      ))}
                      {waivableLevel && decisionPending ? (
                        // The round was sat and its feedback is mixed: the hiring manager decides it (Pass / Fail),
                        // a waiver is for a round never sat.
                        <Link
                          to="/hiring-pipeline"
                          className="ml-2 rounded-lg border border-amber-300 px-2 py-0.5 text-xs font-semibold text-amber-800 hover:bg-amber-50"
                        >
                          Decide {waivableLevel} (mixed feedback)
                        </Link>
                      ) : waivableLevel ? (
                        <button
                          type="button"
                          className="ml-2 rounded-lg border border-amber-300 px-2 py-0.5 text-xs font-semibold text-amber-800 hover:bg-amber-50"
                          onClick={() => setWaivingLevel(waivableLevel)}
                        >
                          Waive {waivableLevel}
                        </button>
                      ) : null}
                    </span>
                  ) : null}
                  {waivingLevel ? (
                    <RoundWaiverModal
                      candidateId={candidate.id}
                      candidateName={candidate?.name}
                      level={waivingLevel}
                      onClose={() => setWaivingLevel(null)}
                      onWaived={async (pipeline) => {
                        setWaivingLevel(null);
                        setHiringStage(pipeline);
                        showNotice(`${waivingLevel} waived. Hiring stage is now ${pipeline.stage}.`, "success");
                        await onRefreshCandidates?.();
                      }}
                    />
                  ) : null}
                </div>
              </div>
            </div>

            <div className="flex flex-wrap items-center justify-start xl:justify-end gap-2 overflow-visible">
              <Button variant="ghost" onClick={onBack}>
                Back
              </Button>
              {previousOffer?.length > 0 ? (
                <Button
                  variant="secondary"
                  onClick={() => setPreviousOfferModalState(true)}
                  className="h-[46px] border-blue-100 bg-blue-50 text-blue-700 transition-all duration-200 hover:border-blue-200 hover:bg-blue-100"
                >
                  Show Previous Offers
                </Button>
              ) : null}
              {hasPermission("candidates", "edit") &&
              candidate?.pipelineStatus === "Pre-onboarding-Approval" ? (
                <AcceptButton
                  disabled={isApproved}
                  onClick={() => handlePreOnboardingAction(apiState, "Approve")}
                >
                  {isApproved ? "Approved" : "Accept"}
                </AcceptButton>
              ) : null}
              {hasPermission("offer-letters", "create") &&
                hiringStage?.stage === "OFFER" && (
                  <Button
                    variant="secondary"
                    onClick={openOfferModal}
                    className="h-[46px] border-blue-100 bg-blue-50 text-blue-700 transition-all duration-200 hover:border-blue-200 hover:bg-blue-100"
                  >
                    Create Offer
                  </Button>
                )}

              {hasPermission("employees", "create") &&
                candidate?.pipelineStatus === "Offer" &&
                candidate?.candidateJoiningDate &&
                new Date(candidate?.candidateJoiningDate) <= new Date() && (
                  <Button
                    variant="secondary"
                    onClick={() => handleConvertToEmployee()}
                    className="h-[46px] border-green-100 bg-green-50 text-green-700 transition-all duration-200 hover:border-green-200 hover:bg-green-100"
                  >
                    Convert to Employee
                  </Button>
                )}

              {canShowFullActions && (
                <>
                  <Button
                    variant="secondary"
                    onClick={handleArchiveToggle}
                    className={`h-[46px] transition-all duration-200 ${
                      (candidate?.accountStatus || statusData?.status) ===
                      "Inactive"
                        ? "border-green-100 bg-green-50 text-green-700 hover:border-green-200 hover:bg-green-100"
                        : "border-red-100 bg-red-50 text-red-700 hover:border-red-200 hover:bg-red-100"
                    }`}
                  >
                    {(candidate?.accountStatus || statusData?.status) ===
                    "Inactive"
                      ? "Unarchive"
                      : "Archive"}
                  </Button>
                  {candidateJobs?.length > 0 && (
                    <div className="relative" ref={scheduleMenuRef}>
                      <Button
                        onClick={() => setShowScheduleMenu((prev) => !prev)}
                      >
                        Schedule
                      </Button>

                    {showScheduleMenu && (
                      <div className="absolute right-0 mt-2 w-56 bg-white border border-gray-200 rounded-xl shadow-lg z-50 overflow-hidden">
                        <button
                          type="button"
                          className="w-full text-left px-4 py-3 text-sm hover:bg-gray-50"
                          onClick={() => openScheduleModal("online")}
                        >
                          Online Interview
                        </button>
                        <button
                          type="button"
                          className="w-full text-left px-4 py-3 text-sm hover:bg-gray-50"
                          onClick={() => openScheduleModal("faceToFace")}
                        >
                          Face to Face Interview
                        </button>
                      </div>
                    )}
                    </div>
                  )}

                  <button
                    type="button"
                    className="p-2 rounded-xl border hover:bg-gray-100 cursor-pointer"
                    title="Send Email"
                    onClick={() => {
                      const email = candidate?.email?.trim();
                      if (!email) {
                        showNotice("Candidate email is not available", "error");
                        return;
                      }
                      const subject = encodeURIComponent(
                        "Regarding your application",
                      );
                      const body = encodeURIComponent(`Hi ${fullName},\n\n`);
                      const to = encodeURIComponent(email);
                      const gmailUrl = `https://mail.google.com/mail/?view=cm&fs=1&to=${to}&su=${subject}&body=${body}`;
                      const mailtoUrl = `mailto:${to}?subject=${subject}&body=${body}`;
                      const openedWindow = window.open(
                        gmailUrl,
                        "_blank",
                        "noopener,noreferrer",
                      );
                      if (!openedWindow) {
                        window.location.href = mailtoUrl;
                      }
                    }}
                  >
                    <Mail className="w-5 h-5 text-gray-600" />
                  </button>
                  <a
                    href={candidate?.phone ? `tel:${candidate.candidate_mobile}` : undefined}
                    className={`p-2 rounded-xl border border-gray-200 transition ${
                      candidate?.phone
                        ? "hover:bg-gray-100"
                        : "opacity-50 pointer-events-none"
                    }`}
                    title={`Call ${candidate?.name || "candidate"}`}
                    aria-disabled={!candidate?.phone}
                  >
                    <Phone className="w-5 h-5 text-gray-600" />
                  </a>
                  <button
                    type="button"
                    className="p-2 rounded-xl border border-gray-200 hover:bg-gray-100 transition disabled:opacity-50 disabled:cursor-not-allowed"
                    title={`Message ${candidate?.name || "candidate"} on WhatsApp`}
                    disabled={!candidate?.phone}
                    onClick={() => {
                      if (!candidate?.phone) return;
                      const cleanedPhone = candidate.candidate_mobile.replace(/\D/g, "");
                      if (!cleanedPhone) {
                        showNotice("Invalid phone number", "error");
                        return;
                      }
                      window.open(`https://wa.me/${cleanedPhone}`, "_blank");
                    }}
                  >
                    <MessageCircle className="w-5 h-5 text-green-600" />
                  </button>
                  <Button
                    disabled={isChecklistAssigned}
                    onClick={() => setShowAssignModal(true)}
                  >
                    {submitAction === "SUBMIT_TO_JOB" || !submitAction ? "Submit to Job" : "Submit to Client"}
                  </Button>
                  <div className="relative" ref={notesMenuRef}>
                    <button
                      type="button"
                      onClick={() => setShowNotesMenu((prev) => !prev)}
                      className="h-[46px] w-[46px] rounded-xl border border-gray-200 bg-white text-gray-600 hover:bg-gray-50 transition flex items-center justify-center text-xl"
                    >
                      ⋯
                    </button>

                    {showNotesMenu && (
                      <div className="absolute top-full -left-24 mt-2 w-48 rounded-xl border border-gray-200 bg-white shadow-xl  z-50 overflow-hidden">
                        <button
                          type="button"
                          onClick={() => {
                            setShowNotesMenu(false);
                            setShowNoteModal(true);
                          }}
                          className="w-full px-4 py-3 text-sm text-left text-gray-700 hover:bg-gray-50 border-b"
                        >
                          Add Note
                        </button>
                        <button
                          type="button"
                          onClick={() => {
                            setShowNotesMenu(false);
                            setShowMergeModal(true);
                          }}
                          className="w-full px-4 py-3 text-sm text-left text-gray-700 hover:bg-gray-50 border-b"
                        >
                          Merge candidate
                        </button>
                        {canDeleteRecords ? (
                          <button
                            type="button"
                            onClick={() => {
                              setShowNotesMenu(false);
                              handleDeleteCandidate();
                            }}
                            className="w-full px-4 py-3 text-sm text-left text-red-700 hover:bg-red-50 border-b"
                          >
                            Delete candidate
                          </button>
                        ) : null}
                        <button
                          type="button"
                          onClick={() => {
                            setShowNotesMenu(false);
                            setSelectedActivityType("email");
                            setShowActivityModal(true);
                          }}
                          className="w-full px-4 py-3 text-sm text-left text-gray-700 hover:bg-gray-50 border-b"
                        >
                          Log Email
                        </button>
                        <button
                          type="button"
                          onClick={() => {
                            setShowNotesMenu(false);
                            setSelectedActivityType("call");
                            setShowActivityModal(true);
                          }}
                          className="w-full px-4 py-3 text-sm text-left text-gray-700 hover:bg-gray-50 border-b"
                        >
                          Log Call
                        </button>
                        <button
                          type="button"
                          onClick={() => {
                            setShowNotesMenu(false);
                            setSelectedActivityType("linkedin");
                            setShowActivityModal(true);
                          }}
                          className="w-full px-4 py-3 text-sm text-left text-gray-700 hover:bg-gray-50 border-b"
                        >
                          Log LinkedIn
                        </button>
                        <button
                          type="button"
                          onClick={() => {
                            setShowNotesMenu(false);
                            setSelectedActivityType("whatsapp");
                            setShowActivityModal(true);
                          }}
                          className="w-full px-4 py-3 text-sm text-left text-gray-700 hover:bg-gray-50 border-b"
                        >
                          Log WhatsApp
                        </button>
                        <button
                          type="button"
                          onClick={() => {
                            setShowNotesMenu(false);
                            setSelectedActivityType("meeting");
                            setShowActivityModal(true);
                          }}
                          className="w-full px-4 py-3 text-sm text-left text-gray-700 hover:bg-gray-50"
                        >
                          Log Meeting
                        </button>
                      </div>
                    )}
                  </div>
                </>
              )}
            </div>
          </div>
        </div>

        {!limitedMode && (
          <CandidateJourney candidateId={candidate?.id} onNavigateTab={setActiveTab} />
        )}

        <div className="border-b">
          <div className="flex flex-wrap gap-2">
            {candidateTabs.map((tab) => (
              <button
                key={tab}
                onClick={() => setActiveTab(tab)}
                className={`px-4 py-2.5 text-sm font-medium rounded-t-xl transition ${
                  activeTab === tab
                    ? "bg-white border border-b-0 border-gray-300 text-gray-900 shadow-sm"
                    : "text-gray-500 hover:text-gray-800 hover:bg-gray-50"
                }`}
              >
                {tab.toUpperCase()}
              </button>
            ))}
          </div>
        </div>
        <div className="grid grid-cols-1 xl:grid-cols-[1fr_320px] gap-5">
          <div className="p-5 bg-white border rounded-2xl shadow-sm">
            {activeTab === "profile" && !limitedMode && (
              <ProfileTabEditable candidateId={candidate?.id} candidate={candidate} onRefresh={onUpdateCandidate}
                onReload={onReloadCandidate} />
            )}

            {activeTab === "feedback" && limitedMode && (
              <FeedbackTab
                candidateId={candidate?.id}
                limitedMode={limitedMode}
                limitedInterview={candidate?.limitedInterview || null}
              />
            )}

            {activeTab === "documents" && !limitedMode && (
              <DocumentsTab
                candidateId={candidate?.id}
                candidateEmail={candidate?.email || candidate?.candidate_email}
                candidateName={candidate?.name || candidate?.candidate_name}
              />
            )}

            {activeTab === "tasks" && !limitedMode && (
              <TasksTab candidateId={candidate?.id} />
            )}
            {activeTab === "messages" && !limitedMode && (
              <MessagesTab candidateId={candidate?.id} />
            )}
            {activeTab === "interview" && !limitedMode && (
              <InterviewsTab
                key={interviewsVersion}
                candidateId={candidate?.id}
                onScheduleInterview={() => openScheduleModal("online")}
              />
            )}
            {activeTab === "intelligence" && !limitedMode && (
              <IntelligenceTab candidateId={candidate?.id} currentRole={currentRole} />
            )}
            {activeTab === "history" && !limitedMode && (
              <HistoryTab
                key={historyVersion}
                candidateId={candidate?.id || candidate?.candidate_id}
              />
            )}
          </div>
          {!limitedMode && (
            <div className="space-y-5">
              {/* Users & BU Details Panel */}
              <UsersBUDetailsPanel
                candidate={candidate}
                onUpdate={async () => {
                  // the panel saved the recruiter itself; this only shows it (#707)
                  await onReloadCandidate?.();
                }}
              />

              {/* Submissions (#762) */}
              <SubmissionsPanel candidateId={candidate?.id} />

              {/* Notes Panel */}
              <div className="bg-white border rounded-2xl shadow-sm h-fit flex flex-col">
                <div className="border-b px-5 py-4">
                  <h3 className="text-sm font-semibold text-gray-900">Notes</h3>
                </div>

              {/* Note Input */}
              <div className="border-b px-5 py-3">
                <textarea
                  value={noteInput}
                  onChange={(e) => setNoteInput(e.target.value)}
                  placeholder="Add a note..."
                  className="w-full px-3 py-2 border border-gray-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500 text-xs resize-none"
                  rows={2}
                />
                <div className="flex justify-end mt-2">
                  <button
                    onClick={handleAddNote}
                    disabled={!noteInput.trim()}
                    className="px-3 py-1 bg-blue-600 text-white rounded text-xs hover:bg-blue-700 disabled:bg-gray-300 disabled:cursor-not-allowed transition font-medium"
                  >
                    Add Note
                  </button>
                </div>
              </div>

              <div className="max-h-[500px] overflow-y-auto flex-1">
                {loadingNotes ? (
                  <div className="p-5 text-sm text-gray-500">
                    Loading notes...
                  </div>
                ) : notes?.length ? (
                  <div className="divide-y divide-gray-100">
                    {notes.map((note) => (
                      <div key={note?.id} className="p-5">
                        <div className="flex items-center justify-between gap-3">
                          <p className="text-sm font-medium text-gray-900">
                            {note?.created_by_name || "HR User"}
                          </p>

                          <span className="text-xs text-gray-400">
                            {note?.created_at
                              ? new Date(note.created_at).toLocaleDateString()
                              : ""}
                          </span>
                        </div>
                        <p className="mt-2 text-sm text-gray-600 whitespace-pre-wrap break-words">
                          {note?.content || "-"}
                        </p>
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="p-5 text-sm text-gray-500">
                    No notes available
                  </div>
                )}
              </div>
            </div>
            </div>
          )}
        </div>
        {showMergeModal && <MergeCandidateModal candidate={candidate} onClose={() => setShowMergeModal(false)} />}
        {showNoteModal && (
          <div className="fixed inset-0 z-50 bg-black/45 flex items-center justify-center px-4 py-6">
            <div className="bg-white w-full max-w-2xl rounded-3xl shadow-2xl border border-gray-200 overflow-hidden">
              <div className="border-b px-6 py-5 flex items-center justify-between">
                <div>
                  <h2 className="text-xl font-semibold text-gray-900">
                    Add Note for{" "}
                    {candidate?.name ||
                      candidate?.candidate_name ||
                      "Candidate"}
                  </h2>
                </div>
                <button
                  type="button"
                  onClick={() => {
                    if (savingNote) return;

                    setShowNoteModal(false);
                  }}
                  className="text-2xl text-gray-400 hover:text-gray-600"
                >
                  ×
                </button>
              </div>
              <div className="px-6 py-5 space-y-5">
                <div>
                  <label className="block text-sm font-medium text-gray-700 mb-2">
                    Note
                  </label>
                  <textarea
                    rows={7}
                    value={noteText}
                    onChange={(event) =>
                      setNoteText(event?.target?.value || "")
                    }
                    placeholder="Write a note here..."
                    className="w-full rounded-2xl border border-gray-300 px-4 py-3 text-sm outline-none resize-none focus:border-gray-400"
                  />
                </div>
              </div>
              <div className="border-t px-6 py-4 flex items-center justify-end gap-3">
                <Button
                  variant="ghost"
                  onClick={() => {
                    if (savingNote) return;

                    setShowNoteModal(false);
                  }}
                >
                  Cancel
                </Button>
                <Button onClick={handleSaveNote} disabled={savingNote}>
                  {savingNote ? "Saving..." : "Save Note"}
                </Button>
              </div>
            </div>
          </div>
        )}

        {/* Activity Logging Modal */}
        {showActivityModal && (
          <div className="fixed inset-0 z-50 bg-black/45 flex items-center justify-center px-4 py-6">
            <div className="bg-white w-full max-w-md rounded-2xl shadow-2xl border border-gray-200 overflow-hidden">
              <div className="border-b px-6 py-5 flex items-center justify-between">
                <h2 className="text-lg font-semibold text-gray-900">
                  Log {selectedActivityType === 'email' ? 'Email' : selectedActivityType === 'call' ? 'Call' : selectedActivityType === 'linkedin' ? 'LinkedIn' : selectedActivityType === 'whatsapp' ? 'WhatsApp' : 'Meeting'}
                </h2>
                <button
                  onClick={() => {
                    setShowActivityModal(false);
                    setSelectedActivityType("");
                    setActivityNote("");
                  }}
                  className="text-gray-400 hover:text-gray-600"
                >
                  ✕
                </button>
              </div>

              <div className="p-6 space-y-4">
                <div>
                  <label className="block text-sm font-medium text-gray-700 mb-2">
                    Activity Details
                  </label>
                  <textarea
                    value={activityNote}
                    onChange={(e) => setActivityNote(e.target.value)}
                    placeholder="What happened? (e.g., Discussed technical skills, culture fit, next steps)"
                    className="w-full rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm text-gray-700 outline-none transition focus:border-blue-500 resize-none h-32"
                    autoFocus
                  />
                </div>

                <div className="flex gap-3 pt-2">
                  <button
                    onClick={() => {
                      setShowActivityModal(false);
                      setSelectedActivityType("");
                      setActivityNote("");
                    }}
                    className="flex-1 px-4 py-2 border border-gray-300 text-gray-700 rounded-lg hover:bg-gray-50 transition text-sm font-medium"
                  >
                    Cancel
                  </button>
                  <button
                    onClick={handleLogActivity}
                    disabled={activityLogging || !activityNote.trim()}
                    className="flex-1 px-4 py-2 bg-blue-600 text-white rounded-lg hover:bg-blue-700 transition text-sm font-medium disabled:opacity-50 disabled:cursor-not-allowed"
                  >
                    {activityLogging ? "Logging..." : "Log"}
                  </button>
                </div>
              </div>
            </div>
          </div>
        )}

        {showAssignModal && (
          <CandidateAssignJobModal
            onClose={() => setShowAssignModal(false)}
            candidateDetails={candidate}
          />
        )}
      </div>

      {showScheduleModal && (
        <div className="fixed inset-0 z-50 bg-black/45 flex items-center justify-center px-4 py-6">
          <div className="bg-white w-full max-w-6xl rounded-3xl shadow-2xl overflow-hidden border border-gray-200">
            <div className="border-b px-8 py-6 flex items-start justify-between">
              <div>
                <h2 className="text-2xl font-semibold text-gray-900">
                  {isScreeningCall
                    ? `Schedule Screening Call with ${candidate?.name || "Candidate"}`
                    : scheduleType === "online"
                    ? `Schedule Online Interview with ${
                        candidate?.name || "Candidate"
                      }`
                    : `Schedule Face to Face Interview with ${
                        candidate?.name || "Candidate"
                      }`}
                </h2>
                <p className="text-sm text-gray-500 mt-1">
                  {isScreeningCall
                    ? "A first call to see if the candidate fits. Not an interview round; no job needed."
                    : "Schedule Interview"}
                </p>
              </div>

              <button
                type="button"
                onClick={closeScheduleModal}
                disabled={scheduling}
                className="text-gray-400 hover:text-gray-600 text-2xl leading-none"
              >
                ×
              </button>
            </div>

            <div className="px-8 py-6 max-h-[78vh] overflow-y-auto">
              <div className="grid grid-cols-1 gap-8">
                <div className="space-y-8">
                  <CardBlock
                    title={isScreeningCall ? "Call Setup" : "Interview Setup"}
                    subtitle={isScreeningCall ? "Who the candidate will talk with, and when." : "Select panel members and define interview timing."}
                  >
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-5">
                      <SelectField
                        label={isScreeningCall ? "Call Type" : "Interview Type"}
                        value={scheduleType}
                        onChange={(e) => {
                          // the invite email and the platform follow the type
                          const type = e.target.value;
                          const template = type === "online" ? "Online Interview" : "Face to Face Interview";
                          const values = buildTemplateValues(template, type);
                          setScheduleType(type);
                          setScheduleForm((prev) => ({
                            ...prev,
                            emailTemplate: template,
                            emailSubject: values.subject,
                            emailBody: values.body,
                            meetingPlatform: type === "online" ? "Microsoft Teams" : "In Person",
                          }));
                        }}
                      >
                        <option value="faceToFace">Face to Face Interview</option>
                        <option value="online">Online Interview (Microsoft Teams)</option>
                      </SelectField>
                      {scheduleType === "online" ? (
                        <div className={`md:col-span-2 rounded-lg border px-3 py-2 text-xs ${
                          recording?.ready === false ? "border-rose-200 bg-rose-50 text-rose-800" : "border-emerald-200 bg-emerald-50 text-emerald-800"}`}>
                          Recording and transcription: <strong>On (required for every online interview)</strong>.
                          {recording?.ready === false
                            ? ` Microsoft is not letting HRMS switch it on yet (${recording.problem}). The meeting is still created; ask your Microsoft 365 administrator to grant access.`
                            : " The transcript comes back to this interview after it ends."}
                        </div>
                      ) : null}
                      <BookingReadiness
                        candidateId={candidate?.id}
                        level={roundLevels[scheduleForm?.roundName || ""]}
                        jobId={selectedJobId}
                      />
                      <FormField
                        label="Candidate ID"
                        value={candidate?.id || ""}
                        readOnly
                      />
                      {/* Only a candidate submitted to a job has one to pick */}
                      {(loadingCandidateJobs || candidateJobs?.length > 0) && (
                      <SelectField
                        label={isScreeningCall ? "Applied Job (optional)" : "Applied Job"}
                        value={selectedJobId}
                        onChange={(e) => setSelectedJobId(e?.target?.value)}
                        error={scheduleErrors?.selectedJobId}
                        disabled={loadingCandidateJobs}
                      >
                        <option value="">
                          {loadingCandidateJobs
                            ? "Loading jobs..."
                            : isScreeningCall
                            ? "No specific job (future hiring)"
                            : "Select Job"}
                        </option>
                        {candidateJobs?.map((job) => (
                          <option key={job?.job_id} value={job?.job_id}>
                            {job?.job_title ?? `Job ${job?.job_id}`}
                          </option>
                        ))}
                      </SelectField>
                      )}
                      <SelectField
                        label="Round Name"
                        value={scheduleForm.roundName || ""}
                        onChange={(e) =>
                          handleScheduleInputChange("roundName", e.target.value)
                        }
                        error={scheduleErrors.roundName}
                      >
                        <option value="">Select Round Name</option>

                        {roundNameOptions?.map((option) => (
                          <option key={option.value} value={option.value}>
                            {option.label}
                          </option>
                        ))}
                      </SelectField>

                      <div
                        className="md:col-span-2"
                        ref={panelMemberDropdownRef}
                      >
                        <label className="block text-sm font-medium text-gray-700 mb-1.5">
                          Panel Members
                        </label>
                        <button
                          type="button"
                          onClick={() =>
                            !loadingUsers &&
                            setShowPanelMemberDropdown((prev) => !prev)
                          }
                          className={`w-full min-h-[46px] rounded-xl border px-3 py-2.5 text-sm text-left transition ${
                            scheduleErrors.interviewerIds
                              ? "border-red-300"
                              : "border-gray-300"
                          } ${
                            loadingUsers
                              ? "bg-gray-100 text-gray-400 cursor-not-allowed"
                              : "bg-white text-gray-700"
                          }`}
                          disabled={loadingUsers}
                        >
                          {selectedPanelMembers?.length > 0
                            ? `${selectedPanelMembers?.length} panel member(s) selected`
                            : loadingUsers
                              ? "Loading panel members..."
                              : "Select panel members"}
                        </button>
                        {showPanelMemberDropdown && !loadingUsers && (
                          <div className="mt-2 rounded-xl border border-gray-200 bg-white shadow-lg max-h-72 overflow-auto p-2">
                            <div className="px-2 pb-2">
                              <input
                                type="text"
                                placeholder="Search panel members..."
                                value={panelSearch}
                                onChange={(e) => setPanelSearch(e.target.value)}
                                className="w-full px-3 py-2 text-sm border border-gray-200 rounded-lg outline-none focus:border-gray-400"
                              />
                            </div>
                            {filteredPanelMembers?.length > 0 ? (
                              filteredPanelMembers.map((option) => {
                                const isChecked =
                                  scheduleForm.interviewerIds.includes(
                                    option.value,
                                  );

                                return (
                                  <label
                                    key={option.value}
                                    className="flex items-center gap-3 px-3 py-2 rounded-lg hover:bg-gray-50 cursor-pointer"
                                  >
                                    <input
                                      type="checkbox"
                                      checked={isChecked}
                                      onChange={() =>
                                        togglePanelMember(option.value)
                                      }
                                      className="rounded"
                                    />
                                    <span className="text-sm text-gray-700">
                                      {option.label}
                                    </span>
                                  </label>
                                );
                              })
                            ) : (
                              <div className="px-3 py-2 text-sm text-gray-500">
                                No panel members found
                              </div>
                            )}
                          </div>
                        )}

                        {selectedPanelMembers?.length > 0 && (
                          <div className="mt-3">
                            <div className="text-sm font-medium text-gray-700 mb-2">
                              Selected Panel Members
                            </div>
                            <div className="flex flex-wrap gap-2">
                              {selectedPanelMembers.map((member) => (
                                <div
                                  key={member.value}
                                  className="inline-flex items-center gap-2 rounded-full bg-blue-50 text-blue-700 border border-blue-100 px-3 py-1.5 text-sm font-medium"
                                >
                                  <span>{member.label}</span>
                                  <button
                                    type="button"
                                    onClick={() =>
                                      togglePanelMember(member.value)
                                    }
                                    className="text-blue-500 hover:text-blue-700"
                                  >
                                    ×
                                  </button>
                                </div>
                              ))}
                            </div>
                          </div>
                        )}

                        {scheduleErrors.interviewerIds ? (
                          <p className="text-xs text-red-500 mt-1">
                            {scheduleErrors.interviewerIds}
                          </p>
                        ) : null}
                      </div>
                      <FormField
                        label={isScreeningCall ? "Call Date" : "Interview Date"}
                        type="date"
                        value={scheduleForm.interviewDate}
                        onChange={(e) =>
                          handleScheduleInputChange(
                            "interviewDate",
                            e.target.value,
                          )
                        }
                        error={scheduleErrors.interviewDate}
                      />
                      <SelectField
                        label="Meeting Platform"
                        value={scheduleForm.meetingPlatform}
                        onChange={(e) =>
                          handleScheduleInputChange(
                            "meetingPlatform",
                            e.target.value,
                          )
                        }
                      >
                        {meetingPlatformOptions.map((option) => (
                          <option key={option} value={option}>
                            {option}
                          </option>
                        ))}
                      </SelectField>

                      <SelectField
                        label="Timezone"
                        value={scheduleForm.timezone}
                        onChange={(e) =>
                          handleScheduleInputChange("timezone", e.target.value)
                        }
                        error={scheduleErrors.timezone}
                      >
                        {timeZoneOptions(scheduleForm.timezone, browserTimeZone(), candidate?.timezone).map((option) => (
                          <option key={option} value={option}>
                            {option}
                          </option>
                        ))}
                      </SelectField>
                      <ZonePreview date={scheduleForm.interviewDate} time={scheduleForm.startTime}
                        timeZone={scheduleForm.timezone} candidateTimeZone={candidate?.timezone} />
                      <SelectField
                        label="Duration"
                        value={scheduleForm.durationMinutes}
                        onChange={(e) =>
                          handleScheduleInputChange(
                            "durationMinutes",
                            e.target.value,
                          )
                        }
                        error={scheduleErrors.durationMinutes}
                      >
                        {[30, 45, 60, 90, 120].map((minutes) => (
                          <option key={minutes} value={String(minutes)}>
                            {formatDurationLabel(minutes)}
                          </option>
                        ))}
                      </SelectField>
                      <FormField
                        label="Start Time"
                        type="time"
                        value={scheduleForm.startTime}
                        onChange={(e) =>
                          handleScheduleInputChange("startTime", e.target.value)
                        }
                        error={scheduleErrors.startTime}
                      />
                      <FormField
                        label="End Time"
                        type="time"
                        value={scheduleForm.endTime}
                        readOnly
                        error={scheduleErrors.endTime}
                      />
                    </div>
                    {scheduleType === "faceToFace" && (
                      <div className="mt-5">
                        <FormField
                          label="Interview Location"
                          placeholder="e.g. BlitzenX Office, 3rd Floor, Hyderabad"
                          value={scheduleForm.location}
                          onChange={(e) =>
                            handleScheduleInputChange(
                              "location",
                              e.target.value,
                            )
                          }
                          error={scheduleErrors.location}
                        />
                      </div>
                    )}
                  </CardBlock>
                  <CardBlock
                    title="Notes"
                    subtitle="Optional notes for current phase."
                  >
                    <TextAreaField
                      label="Additional Notes (optional)"
                      placeholder="Add any useful note here"
                      value={scheduleForm.extraNotes}
                      onChange={(e) =>
                        handleScheduleInputChange("extraNotes", e.target.value)
                      }
                    />
                  </CardBlock>
                </div>
              </div>
            </div>

            <div className="border-t bg-white px-8 py-5 flex items-center justify-end gap-3">
              <Button
                variant="ghost"
                onClick={closeScheduleModal}
                disabled={scheduling}
              >
                Cancel
              </Button>

              <Button onClick={handleScheduleInterview} disabled={scheduling}>
                {scheduling
                  ? "Processing..."
                  : isScreeningCall
                  ? "Schedule Screening Call"
                  : "Schedule Interview"}
              </Button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
function CardBlock({ title, subtitle, children }) {
  return (
    <div className="rounded-2xl border border-gray-200 bg-white p-5 shadow-sm">
      <div className="mb-5">
        <h3 className="text-base font-semibold text-gray-900">{title}</h3>
        {subtitle ? (
          <p className="text-sm text-gray-500 mt-1">{subtitle}</p>
        ) : null}
      </div>
      {children}
    </div>
  );
}
function StatusBadge({ type, value }) {
  let styles = "bg-gray-100 text-gray-600";
  if (type === "account") {
    if (value === "Active") styles = "bg-green-100 text-green-700";
    if (value === "Inactive") styles = "bg-red-100 text-red-700";
  }
  if (type === "pipeline") {
    if (value === "Applied") styles = "bg-blue-100 text-blue-700";
    if (value === "Interview") styles = "bg-purple-100 text-purple-700";
    if (value === "Hired") styles = "bg-green-200 text-green-800";
  }
  return (
    <span className={`px-3 py-1 rounded-full text-xs font-semibold ${styles}`}>
      {value}
    </span>
  );
}

function FormField({
  label,
  error,
  readOnly = false,
  type = "text",
  value,
  onChange,
  placeholder,
}) {
  return (
    <div>
      <label className="block text-sm font-medium text-gray-700 mb-1.5">
        {label}
      </label>
      <input
        type={type}
        value={value}
        onChange={onChange}
        placeholder={placeholder}
        readOnly={readOnly}
        className={`w-full rounded-xl border px-3 py-2.5 text-sm outline-none transition ${
          readOnly
            ? "bg-gray-50 text-gray-700 border-gray-200 cursor-text"
            : error
              ? "border-red-300 focus:border-red-400"
              : "border-gray-300 focus:border-gray-400"
        }`}
      />
      {error ? <p className="text-xs text-red-500 mt-1">{error}</p> : null}
    </div>
  );
}

function SelectField({
  label,
  error,
  value,
  onChange,
  children,
  disabled = false,
}) {
  return (
    <div>
      <label className="block text-sm font-medium text-gray-700 mb-1.5">
        {label}
      </label>
      <select
        value={value}
        onChange={onChange}
        disabled={disabled}
        className={`w-full rounded-xl border px-3 py-2.5 text-sm outline-none transition bg-white ${
          disabled
            ? "bg-gray-100 text-gray-400 border-gray-200 cursor-not-allowed"
            : error
              ? "border-red-300 focus:border-red-400"
              : "border-gray-300 focus:border-gray-400"
        }`}
      >
        {children}
      </select>
      {error ? <p className="text-xs text-red-500 mt-1">{error}</p> : null}
    </div>
  );
}
function TextAreaField({
  label,
  error,
  value,
  onChange,
  placeholder,
  readOnly = false,
  rows = 6,
}) {
  return (
    <div>
      <label className="block text-sm font-medium text-gray-700 mb-1.5">
        {label}
      </label>
      <textarea
        rows={rows}
        value={value}
        onChange={onChange}
        placeholder={placeholder}
        readOnly={readOnly}
        className={`w-full rounded-xl border px-3 py-2.5 text-sm outline-none transition resize-none ${
          readOnly
            ? "bg-gray-50 text-gray-700 border-gray-200 cursor-text"
            : error
              ? "border-red-300 focus:border-red-400"
              : "border-gray-300 focus:border-gray-400"
        }`}
      />
      {error ? <p className="text-xs text-red-500 mt-1">{error}</p> : null}
    </div>
  );
}
function formatDurationLabel(value) {
  const map = {
    30: "30 min",
    45: "45 min",
    60: "1 hour",
    90: "1.5 hour",
    120: "2 hour",
  };
  return map[value] || `${value} min`;
}
