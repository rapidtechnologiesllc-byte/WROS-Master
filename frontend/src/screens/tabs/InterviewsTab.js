// Merged "Interviews" tab -- 2026-08-05, replacing the previous separate
// Feedback and Interview (Activity) tabs on CandidateDetailsScreen. Avinash's
// direct feedback: a candidate can interview for N jobs, each with N rounds,
// and the schedule (date/time/status/reschedule/cancel) for a round belongs
// together with that same round's outcome (feedback/recommendation) -- not
// two separately-navigated tabs. Grouped by job (2026-08-05's earlier
// regrouping work), each round now renders as ONE card with both blocks.
//
// FeedbackTab.js is kept unchanged and still used standalone for the
// Hiring-Manager limitedMode single-interview review card (a different,
// narrower context this merge doesn't touch).
import { browserTimeZone, dateInZone, timeInZone, timeZoneOptions, zonedToDate } from "../../utils/zonedTime";
import { getAssignees } from "../../services/api/tasks";
import { useCallback, useEffect, useMemo, useState } from "react";
import { FileText, X, Loader, AlertCircle, CheckCircle } from "lucide-react";
import { hasPermission } from "../../utils/permissionsRoleTemplate";
import ZonePreview from "../../components/ZonePreview";
import EditInviteModal from "../../components/interviews/EditInviteModal";
import {
  createCandidateHistoryEvent,
  HISTORY_EVENT_TYPES,
  LOGGED_ACTIVITY_EVENT,
} from "../../services/api/candidateHistory";
import {
  getCandidateInterviewHistory,
  getFeedbackForInterview,
  submitInterviewFeedback,
  markCandidateNoShow,
  getPanelMembers,
  updateInterview,
  resendInterviewInvite,
  getInviteReplies,
  getInterviewById,
  getMyInterviews,
  getFlashAnalysisForInterview,
  getInterviewLogOptions,
  getInterviewTranscript,
  addInterviewTranscript,
  logCompletedInterview,
} from "../../services/api/interviews";
import { useSoftRefresh } from "../../utils/softRefresh";
import { getCandidateApplications } from "../../services/api/jobs";
import { interviewPhase, timeUntil, useNow } from "../../utils/interviewTiming";

const SKIP_REASON_PREFIX = "[NOT_ATTENDED]";

const recommendationOptions = [
  { value: "", label: "Select recommendation" },
  { value: "No Hire", label: "No Hire" },
  { value: "Not sure", label: "Not sure" },
  { value: "Average", label: "Average" },
  { value: "Hire", label: "Hire" },
  { value: "Must Hire", label: "Must Hire" },
];

const normalizeFeedbackList = (res) => {
  if (Array.isArray(res)) return res;
  if (Array.isArray(res?.feedback)) return res.feedback;
  if (Array.isArray(res?.data)) return res.data;
  return [];
};

const normalizeMyInterviews = (res) => {
  if (Array.isArray(res)) return res;
  if (Array.isArray(res?.interviews)) return res.interviews;
  if (Array.isArray(res?.data)) return res.data;
  return [];
};

const isSkippedFeedback = (feedback) => {
  const comments = String(feedback?.comments || "").trim().toLowerCase();
  return comments.startsWith(SKIP_REASON_PREFIX.toLowerCase());
};

const getInterviewId = (interview) => Number(interview?.id ?? interview?.interview_id);

const getFeedbackBreakdown = (feedbackList = []) => {
  const submittedInterviewerIds = new Set();
  const skippedInterviewerIds = new Set();
  const feedbackByInterviewerId = new Map();

  feedbackList.forEach((feedback) => {
    const interviewerId =
      feedback?.interviewer_id || feedback?.interviewer_email || feedback?.interviewer_name;
    if (!interviewerId) return;
    feedbackByInterviewerId.set(interviewerId, feedback);
    if (isSkippedFeedback(feedback)) {
      skippedInterviewerIds.add(interviewerId);
    } else {
      submittedInterviewerIds.add(interviewerId);
    }
  });

  const doneInterviewerIds = new Set([...submittedInterviewerIds, ...skippedInterviewerIds]);
  return { submittedInterviewerIds, skippedInterviewerIds, doneInterviewerIds, feedbackByInterviewerId };
};

export default function InterviewsTab({ candidateId, onScheduleInterview }) {
  // Permission check: User can view all interviews but can only edit/submit feedback if they have interviews.edit
  const canEditInterviews = hasPermission('interviews', 'edit');

  const [historyData, setHistoryData] = useState(null);
  const [feedbackMap, setFeedbackMap] = useState({});
  const [panelMembersMap, setPanelMembersMap] = useState({});
  const [myPanelInterviewMap, setMyPanelInterviewMap] = useState(new Map());
  const [loggedInInterviewerId, setLoggedInInterviewerId] = useState("");

  const [loading, setLoading] = useState(false);
  const [feedbackLoading, setFeedbackLoading] = useState(false);
  const [error, setError] = useState("");
  const [actionError, setActionError] = useState(null);
  const [actionSuccess, setActionSuccess] = useState(null);

  const [showSubmitModal, setShowSubmitModal] = useState(false);
  const [showSkipModal, setShowSkipModal] = useState(false);
  const [selectedInterview, setSelectedInterview] = useState(null);
  const [submitting, setSubmitting] = useState(false);
  const [submitNotice, setSubmitNotice] = useState("");
  const [submitNoticeType, setSubmitNoticeType] = useState("success");
  const [skipReason, setSkipReason] = useState("");
  const [skipError, setSkipError] = useState("");

  const [selectedInterviewId, setSelectedInterviewId] = useState(null);
  const [selectedInterviewDetails, setSelectedInterviewDetails] = useState(null);
  const [flashAnalysis, setFlashAnalysis] = useState(null);
  const [detailsLoading, setDetailsLoading] = useState(false);
  const [detailsError, setDetailsError] = useState("");

  const [editInviteFor, setEditInviteFor] = useState(null);
  const refreshPanelMembers = async (panelId) => {
    const res = await getPanelMembers(panelId);
    const members = Array.isArray(res) ? res : res?.members || res?.panel_members || [];
    setPanelMembersMap((prev) => ({ ...prev, [panelId]: members }));
  };
  const [showRescheduleModal, setShowRescheduleModal] = useState(false);
  const [selectedInterviewIdForEdit, setSelectedInterviewIdForEdit] = useState(null);
  const [rescheduleForm, setRescheduleForm] = useState({
    interviewDate: "", startTime: "", endTime: "", durationMinutes: "60", status: "Scheduled", reason: "",
  });
  const [rescheduleErrors, setRescheduleErrors] = useState({});
  const [rescheduling, setRescheduling] = useState(false);
  const [rescheduleNotice, setRescheduleNotice] = useState("");
  const [rescheduleNoticeType, setRescheduleNoticeType] = useState("success");

  const [showCancelModal, setShowCancelModal] = useState(false);
  const [selectedInterviewForCancel, setSelectedInterviewForCancel] = useState(null);
  const [cancelReason, setCancelReason] = useState("");
  const [cancelling, setCancelling] = useState(false);
  const [cancelNotice, setCancelNotice] = useState("");
  const [cancelNoticeType, setCancelNoticeType] = useState("success");

  const [showActivityModal, setShowActivityModal] = useState(false);
  const [selectedActivityType, setSelectedActivityType] = useState("");
  const [activityNote, setActivityNote] = useState("");
  const [activityLogging, setActivityLogging] = useState(false);

  const [showLogInterviewModal, setShowLogInterviewModal] = useState(false);


  // silent: a background refresh keeps what is shown (no spinner, no cleared maps) until the new data arrives
  const fetchData = useCallback(async ({ silent = false } = {}) => {
    if (!candidateId) return;
    try {
      if (!silent) {
        setLoading(true);
        setError("");
        setFeedbackMap({});
        setPanelMembersMap({});
        setMyPanelInterviewMap(new Map());
        setLoggedInInterviewerId("");
      }

      const [candidateHistoryResult, myInterviewsResult] = await Promise.all([
        getCandidateInterviewHistory(candidateId),
        getMyInterviews(),
      ]);

      setHistoryData(candidateHistoryResult || null);

      const candidateInterviews = Array.isArray(candidateHistoryResult?.interviews)
        ? candidateHistoryResult.interviews
        : [];

      const myInterviews = normalizeMyInterviews(myInterviewsResult);
      const currentLoggedInInterviewerId = myInterviewsResult?.interviewer_id || "";
      setLoggedInInterviewerId(currentLoggedInInterviewerId);

      const nextMyPanelInterviewMap = new Map();
      myInterviews
        .filter((item) => String(item?.candidate_id) === String(candidateId))
        .forEach((item) => {
          const interviewId = Number(item?.interview_id ?? item?.id);
          if (interviewId) nextMyPanelInterviewMap.set(interviewId, item);
        });
      setMyPanelInterviewMap(nextMyPanelInterviewMap);

      if (!candidateInterviews.length) return;

      setFeedbackLoading(true);
      const uniquePanelIds = [...new Set(candidateInterviews.map((i) => i?.panel_id).filter(Boolean))];

      const [feedbackResults, panelResults] = await Promise.all([
        Promise.all(
          candidateInterviews.map(async (interview) => {
            const interviewId = getInterviewId(interview);
            try {
              const res = await getFeedbackForInterview(interviewId);
              return { interviewId, feedback: normalizeFeedbackList(res) };
            } catch (err) {
              console.error(`Failed to fetch feedback for interview ${interviewId}`, err);
              return { interviewId, feedback: [] };
            }
          }),
        ),
        Promise.all(
          uniquePanelIds.map(async (panelId) => {
            try {
              const res = await getPanelMembers(panelId);
              const members = Array.isArray(res)
                ? res
                : Array.isArray(res?.members)
                  ? res.members
                  : Array.isArray(res?.panel_members)
                    ? res.panel_members
                    : [];
              return { panelId, members };
            } catch (err) {
              console.error(`Failed to fetch panel members for panel ${panelId}`, err);
              return { panelId, members: [] };
            }
          }),
        ),
      ]);

      const nextFeedbackMap = {};
      feedbackResults.forEach(({ interviewId, feedback }) => { nextFeedbackMap[interviewId] = feedback; });
      setFeedbackMap(nextFeedbackMap);

      const nextPanelMembersMap = {};
      panelResults.forEach(({ panelId, members }) => { nextPanelMembersMap[panelId] = members; });
      setPanelMembersMap(nextPanelMembersMap);
    } catch (err) {
      console.error("Failed to load interviews tab", err);
      setError(err?.message || "Failed to load interviews");
    } finally {
      if (!silent) setLoading(false);
      setFeedbackLoading(false);
    }
  }, [candidateId]);
  useSoftRefresh(() => fetchData({ silent: true }));

  useEffect(() => {
    fetchData();
  }, [fetchData]);

  const interviews = useMemo(
    () => (Array.isArray(historyData?.interviews) ? historyData.interviews : []),
    [historyData],
  );

  // Grouped by job -- a candidate can interview for more than one job over
  // time; ordered by each job's earliest round so the most recent job
  // pipeline surfaces first, rounds within a job chronological (start_time
  // isn't a reliable ordinal across differently-named rounds).
  // A summary count opens the rounds it counts (CEO 2026-12-09: a number you can't click is a dead end)
  const [roundFilter, setRoundFilter] = useState(null);
  const roundMatches = useMemo(() => {
    const hasFeedback = (interview) => (feedbackMap[getInterviewId(interview)] || []).length > 0;
    const status = (interview) => String(interview?.status || "").toLowerCase();
    return {
      all: () => true,
      scheduled: (interview) => status(interview) === "scheduled",
      cancelled: (interview) => status(interview).includes("cancel"),
      completed: (interview) => {
        const panelMembers = panelMembersMap[interview?.panel_id] || [];
        const { doneInterviewerIds } = getFeedbackBreakdown(feedbackMap[getInterviewId(interview)] || []);
        return panelMembers.length > 0 && doneInterviewerIds.size >= panelMembers.length;
      },
      withFeedback: hasFeedback,
      // only an interview that is over can be "without feedback" (CEO 2026-12-10)
      withoutFeedback: (interview) => !hasFeedback(interview) && !status(interview).includes("cancel")
        && interviewPhase(interview?.start_time, interview?.end_time) === "ended",
    };
  }, [feedbackMap, panelMembersMap]);
  const shownInterviews = useMemo(
    () => interviews.filter(roundMatches[roundFilter || "all"]),
    [interviews, roundMatches, roundFilter],
  );

  const jobGroups = useMemo(() => {
    const byJob = new Map();
    shownInterviews.forEach((interview) => {
      const key = interview?.job_id || "unassigned";
      if (!byJob.has(key)) {
        byJob.set(key, {
          jobId: interview?.job_id || null,
          jobTitle: interview?.job_title || "No job linked",
          rounds: [],
          earliest: interview?.start_time || null,
        });
      }
      const group = byJob.get(key);
      group.rounds.push(interview);
      if (interview?.start_time && (!group.earliest || interview.start_time < group.earliest)) {
        group.earliest = interview.start_time;
      }
    });
    byJob.forEach((group) => {
      group.rounds.sort((a, b) => new Date(a?.start_time || 0) - new Date(b?.start_time || 0));
    });
    return [...byJob.values()].sort((a, b) => new Date(b.earliest || 0) - new Date(a.earliest || 0));
  }, [shownInterviews]);

  // the counts and the filters use the same rules, so a count always opens exactly what it counts
  const summary = useMemo(() => {
    const count = (key) => interviews.filter(roundMatches[key]).length;
    return {
      totalInterviews: interviews.length, scheduled: count("scheduled"), cancelled: count("cancelled"),
      completedInterviews: count("completed"), interviewsWithFeedback: count("withFeedback"),
      interviewsWithoutFeedback: count("withoutFeedback"),
    };
  }, [interviews, roundMatches]);

  // -- Feedback actions --------------------------------------------------
  const openSubmitModal = (interview) => {
    setSelectedInterview(interview);
    setSubmitNotice("");
    setSubmitNoticeType("success");
    setShowSubmitModal(true);
  };
  const closeSubmitModal = () => {
    if (submitting) return;
    setShowSubmitModal(false);
    setSelectedInterview(null);
    setSubmitNotice("");
    setSubmitNoticeType("success");
  };
  const openSkipModal = (interview) => {
    setSelectedInterview(interview);
    setSkipReason("");
    setSkipError("");
    setShowSkipModal(true);
  };
  const closeSkipModal = () => {
    if (submitting) return;
    setShowSkipModal(false);
    setSelectedInterview(null);
    setSkipReason("");
    setSkipError("");
  };

  const completeInterviewIfAllPanelDone = async (interview) => {
    const interviewId = getInterviewId(interview);
    const panelMembersRes = await getPanelMembers(interview?.panel_id);
    const panelMembers = Array.isArray(panelMembersRes)
      ? panelMembersRes
      : Array.isArray(panelMembersRes?.members)
        ? panelMembersRes.members
        : Array.isArray(panelMembersRes?.panel_members)
          ? panelMembersRes.panel_members
          : [];
    if (!interviewId || !panelMembers.length) return;

    const latestFeedbackRes = await getFeedbackForInterview(interviewId);
    const latestFeedbackList = normalizeFeedbackList(latestFeedbackRes);
    const { doneInterviewerIds } = getFeedbackBreakdown(latestFeedbackList);

    if (doneInterviewerIds.size >= panelMembers.length) {
      await updateInterview(interviewId, { status: "Completed" });

      const feedbackSummary = latestFeedbackList
        .map((feedback, index) => `${index + 1}. ${
          feedback?.interviewer_name || feedback?.reviewer_name || feedback?.interviewer_id || "Interviewer"
        }\n\nRecommendation: ${feedback?.recommendation || "N/A"}\n\nComments:\n${feedback?.comments?.trim?.() || "No feedback comments provided."}`)
        .join("\n\n");

      const historyNote = `Round: ${interview?.panel_round_name || interview?.round_name || "Interview"}\n\nPanel Feedback:\n\n${feedbackSummary}`.trim();
      try {
        await createCandidateHistoryEvent(candidateId, {
          event_type: HISTORY_EVENT_TYPES.INTERVIEW_COMPLETED,
          note: historyNote,
          interview_id: interviewId,
          event_at: interview?.end_time || interview?.start_time || new Date().toISOString(),
        });
      } catch (historyError) {
        console.error("HISTORY CREATION FAILED", historyError);
      }
    }
  };

  const handleNoShow = async () => {
    try {
      setSubmitting(true);
      await markCandidateNoShow(getInterviewId(selectedInterview));
      await fetchData();
      setSubmitting(false);
      closeSubmitModal();
    } catch (err) {
      console.error("Failed to report the candidate did not join", err);
      setSubmitNotice(err?.message || "Could not record that.");
      setSubmitNoticeType("error");
      setSubmitting(false);
    }
  };

  const handleSubmitFeedback = async (form) => {
    const interviewId = getInterviewId(selectedInterview);
    if (!interviewId) {
      setSubmitNotice("Interview is missing");
      setSubmitNoticeType("error");
      return;
    }
    if (!myPanelInterviewMap.has(interviewId)) {
      setSubmitNotice("You are not assigned as a panel member for this interview");
      setSubmitNoticeType("error");
      return;
    }
    try {
      setSubmitting(true);
      setSubmitNotice("");
      setSubmitNoticeType("success");
      await submitInterviewFeedback({
        interviewId,
        interviewerId: form.interviewerId,
        technicalScore: Number(form.technical_score),
        communicationScore: Number(form.communication_score),
        problemSolvingScore: Number(form.problem_solving_score),
        cultureFitScore: Number(form.culture_fit_score),
        comments: form.comments.trim(),
        recommendation: form.recommendation,
      });
      await fetchData();
      await completeInterviewIfAllPanelDone(selectedInterview);
      setSubmitNotice("Feedback submitted successfully");
      setSubmitNoticeType("success");
      setSubmitting(false);
      closeSubmitModal();
    } catch (err) {
      console.error("Failed to submit feedback", err);
      setSubmitNotice(err?.message || "Failed to submit feedback");
      setSubmitNoticeType("error");
      setSubmitting(false);
    }
  };

  const handleSkipFeedback = async () => {
    const interviewId = getInterviewId(selectedInterview);
    if (!interviewId) {
      setSkipError("Interview is missing");
      return;
    }
    if (!myPanelInterviewMap.has(interviewId)) {
      setSkipError("You are not assigned as a panel member for this interview");
      return;
    }
    if (!loggedInInterviewerId) {
      setSkipError("Logged-in interviewer details are missing");
      return;
    }
    if (!skipReason.trim()) {
      setSkipError("Reason is required");
      return;
    }
    try {
      setSubmitting(true);
      setSkipError("");
      await submitInterviewFeedback({
        interviewId,
        interviewerId: loggedInInterviewerId,
        technicalScore: 0,
        communicationScore: 0,
        problemSolvingScore: 0,
        cultureFitScore: 0,
        comments: `${SKIP_REASON_PREFIX} ${skipReason.trim()}`,
        recommendation: "Not sure",
      });
      await fetchData();
      await completeInterviewIfAllPanelDone(selectedInterview);
      setSubmitting(false);
      closeSkipModal();
    } catch (err) {
      console.error("Failed to skip feedback", err);
      setSkipError(err?.message || "Failed to mark as not attended");
      setSubmitting(false);
    }
  };

  // -- Schedule actions ----------------------------------------------------
  const openDetailsModal = async (interviewId) => {
    setSelectedInterviewId(interviewId);
    setDetailsError("");
    setDetailsLoading(true);
    setSelectedInterviewDetails(null);
    setFlashAnalysis(null);
    try {
      const [res, flashData] = await Promise.all([
        getInterviewById(interviewId),
        getFlashAnalysisForInterview(interviewId),
      ]);
      setSelectedInterviewDetails(res);
      setFlashAnalysis(flashData);
    } catch (err) {
      console.error("Failed to fetch interview details", err);
      setDetailsError("Failed to load interview details");
    } finally {
      setDetailsLoading(false);
    }
  };
  const closeDetailsModal = () => {
    setSelectedInterviewId(null);
    setSelectedInterviewDetails(null);
    setFlashAnalysis(null);
    setDetailsError("");
  };

  const openRescheduleModal = (interview) => {
    const start = safeDate(interview?.start_time);
    const end = safeDate(interview?.end_time);
    setSelectedInterview(interview);
    setSelectedInterviewIdForEdit(interview?.id ?? null);
    setRescheduleErrors({});
    setRescheduleNotice("");
    setRescheduleNoticeType("success");
    setRescheduleForm({
      interviewDate: start ? formatDateInput(start) : "",
      startTime: start ? formatTimeInput(start) : "",
      endTime: end ? formatTimeInput(end) : "",
      durationMinutes: getDurationMinutes(interview?.start_time, interview?.end_time),
      status: interview?.status || "Scheduled",
      reason: "",
      timezone: browserTimeZone(),
    });
    setShowRescheduleModal(true);
  };
  const closeRescheduleModal = () => {
    if (rescheduling) return;
    setShowRescheduleModal(false);
    setSelectedInterview(null);
    setSelectedInterviewIdForEdit(null);
    setRescheduleForm({ interviewDate: "", startTime: "", endTime: "", durationMinutes: "60", status: "Scheduled", reason: "",
      timezone: browserTimeZone() });
    setRescheduleErrors({});
    setRescheduleNotice("");
    setRescheduleNoticeType("success");
  };

  useEffect(() => {
    if (!showRescheduleModal) return;
    if (!rescheduleForm.startTime || !rescheduleForm.durationMinutes) return;
    const calculatedEndTime = addMinutesToTime(rescheduleForm.startTime, Number(rescheduleForm.durationMinutes));
    setRescheduleForm((prev) => (prev.endTime === calculatedEndTime ? prev : { ...prev, endTime: calculatedEndTime }));
  }, [showRescheduleModal, rescheduleForm.startTime, rescheduleForm.durationMinutes]);

  const handleRescheduleInputChange = (field, value) => {
    setRescheduleForm((prev) => {
      const updated = { ...prev, [field]: value };
      if (field === "interviewDate" || field === "startTime" || field === "durationMinutes") {
        updated.endTime = addMinutesToTime(
          field === "startTime" ? value : updated.startTime,
          Number(field === "durationMinutes" ? value : updated.durationMinutes),
        );
      }
      return updated;
    });
    if (rescheduleErrors[field]) setRescheduleErrors((prev) => ({ ...prev, [field]: "" }));
  };

  const validateRescheduleForm = () => {
    const errors = {};
    if (!rescheduleForm.interviewDate) errors.interviewDate = "Interview date is required";
    if (!rescheduleForm.startTime) errors.startTime = "Start time is required";
    if (!rescheduleForm.endTime) errors.endTime = "End time is required";
    if (!rescheduleForm.status) errors.status = "Status is required";
    if (!rescheduleForm.timezone) errors.timezone = "Time zone is required";
    const start = zonedToDate(rescheduleForm.interviewDate, rescheduleForm.startTime, rescheduleForm.timezone);
    const end = zonedToDate(rescheduleForm.interviewDate, rescheduleForm.endTime, rescheduleForm.timezone);
    if (!start || !end) {
      errors.startTime = "Please provide valid interview timing";
    }
    setRescheduleErrors(errors);
    return Object.keys(errors).length === 0;
  };

  const handleRescheduleInterview = async () => {
    if (!selectedInterviewIdForEdit) {
      setRescheduleNotice("Interview ID is missing");
      setRescheduleNoticeType("error");
      return;
    }
    if (!selectedInterview?.panel_id || !selectedInterview?.candidate_id) {
      setRescheduleNotice("Interview data is incomplete");
      setRescheduleNoticeType("error");
      return;
    }
    if (!validateRescheduleForm()) return;
    try {
      setRescheduling(true);
      setRescheduleNotice("");
      setRescheduleNoticeType("success");
      // Reported issue #4 (2026-12-08): rescheduling first cancelled the interview's Teams event (so there was no
      // calendar invite left to move) and then mailed the old invitation with the panel in CC. Now the booking is
      // just moved: the server moves the Teams event (Exchange updates every attendee) and sends the candidate a
      // "New time" invitation in their own time zone.
      const start = zonedToDate(rescheduleForm.interviewDate, rescheduleForm.startTime, rescheduleForm.timezone);
      const end = zonedToDate(rescheduleForm.interviewDate, rescheduleForm.endTime, rescheduleForm.timezone);
      if (end.getTime() <= start.getTime()) end.setTime(end.getTime() + 24 * 60 * 60 * 1000);
      const updatedStart = start.toISOString();
      const updatedEnd = end.toISOString();

      const payload = {
        panel_id: selectedInterview.panel_id,
        candidate_id: selectedInterview.candidate_id,
        start_time: updatedStart,
        end_time: updatedEnd,
        status: rescheduleForm.status,
        reason: rescheduleForm.reason || null,
      };
      await updateInterview(selectedInterviewIdForEdit, payload);
      setActionSuccess("Rescheduled. The calendar invite moves for everyone and the candidate gets the new time.");
      setRescheduling(false);
      closeRescheduleModal();
      await fetchData();
    } catch (err) {
      console.error("Failed to reschedule interview", err);
      setActionError(`Not rescheduled: ${err?.message || "the server did not answer"}. Nothing was sent; try again.`);
      setRescheduleNoticeType("error");
      setRescheduling(false);
    }
  };

  const openCancelModal = (interview) => {
    setSelectedInterviewForCancel(interview);
    setCancelNotice("");
    setCancelNoticeType("success");
    setShowCancelModal(true);
  };
  const closeCancelModal = () => {
    if (cancelling) return;
    setShowCancelModal(false);
    setSelectedInterviewForCancel(null);
    setCancelReason("");
    setCancelNotice("");
    setCancelNoticeType("success");
  };
  const handleCancelInterview = async () => {
    if (!selectedInterviewForCancel?.id) {
      setCancelNotice("Interview ID is missing");
      setCancelNoticeType("error");
      return;
    }
    try {
      setCancelling(true);
      setCancelNotice("");
      setCancelNoticeType("success");
      // #642: a cancel keeps the interview (status Cancelled, with its reason); the backend cancels the Teams
      // meeting, writes the history and tells the candidate and the team
      const reason = cancelReason.trim();
      if (!reason) {
        setCancelNotice("Say why the interview is cancelled");
        setCancelNoticeType("error");
        setCancelling(false);
        return;
      }
      await updateInterview(selectedInterviewForCancel.id, { status: "Cancelled", reason });
      await fetchData();
      setActionSuccess("Interview cancelled successfully");
      setCancelNoticeType("success");
      setCancelling(false);
      closeCancelModal();
    } catch (err) {
      console.error("Failed to cancel interview", err);
      setCancelNotice(`Not cancelled: ${err?.message || "the server did not answer"}`);
      setCancelNoticeType("error");
      setCancelling(false);
    }
  };

  const handleLogActivity = async () => {
    if (!selectedActivityType || !activityNote.trim()) {
      setActionError("Please select an activity type and enter a note");
      return;
    }
    try {
      setActivityLogging(true);
      const eventType = LOGGED_ACTIVITY_EVENT[selectedActivityType] || "Activity Logged";
      await createCandidateHistoryEvent(candidateId, {
        event_type: eventType,
        note: activityNote,
      });
      await fetchData();
      setActionSuccess(`${eventType} logged successfully`);
      setShowActivityModal(false);
      setSelectedActivityType("");
      setActivityNote("");
      setActivityLogging(false);
    } catch (err) {
      console.error("Failed to log activity", err);
      setActionError(err?.message || "Failed to log activity");
      setActivityLogging(false);
    }
  };

  if (loading) {
    return (
      <div className="space-y-6">
        <SectionCard title="Summary">
          <div className="grid grid-cols-2 gap-4 md:grid-cols-6">
            {Array.from({ length: 6 }).map((_, index) => <StatSkeleton key={index} />)}
          </div>
        </SectionCard>
        <SectionCard title="Interviews">
          <RoundSkeletonCard />
          <RoundSkeletonCard />
        </SectionCard>
      </div>
    );
  }

  if (error) {
    return <div className="rounded-2xl border border-red-200 bg-red-50 px-4 py-4 text-sm text-red-700">{error}</div>;
  }

  if (!historyData) {
    return (
      <div className="rounded-2xl border border-dashed border-gray-300 bg-gray-50 px-6 py-10 text-center text-gray-500">
        No interview data available
      </div>
    );
  }

  return (
    <>
      {/* Action Error Banner */}
      {actionError && (
        <div className="mb-6 p-4 bg-red-50 border border-red-200 rounded-lg">
          <div className="flex items-start gap-3">
            <AlertCircle className="w-5 h-5 text-red-600 flex-shrink-0 mt-0.5" />
            <div className="flex-1">
              <p className="text-red-700 text-sm font-medium">{actionError}</p>
            </div>
            <button
              onClick={() => setActionError(null)}
              className="text-red-600 hover:text-red-800 flex-shrink-0"
            >
              <X className="w-5 h-5" />
            </button>
          </div>
        </div>
      )}

      {/* Action Success Banner */}
      {actionSuccess && (
        <div className="mb-6 p-4 bg-green-50 border border-green-200 rounded-lg">
          <div className="flex items-start gap-3">
            <CheckCircle className="w-5 h-5 text-green-600 flex-shrink-0 mt-0.5" />
            <div className="flex-1">
              <p className="text-green-700 text-sm font-medium">{actionSuccess}</p>
            </div>
            <button
              onClick={() => setActionSuccess(null)}
              className="text-green-600 hover:text-green-800 flex-shrink-0"
            >
              <X className="w-5 h-5" />
            </button>
          </div>
        </div>
      )}
      <div className="space-y-6">
        <SectionCard title="Summary">
          <div className="grid grid-cols-2 gap-4 md:grid-cols-6">
            {[
              ["all", "Total Interviews", summary.totalInterviews, "blue"],
              ["scheduled", "Scheduled", summary.scheduled, "purple"],
              ["completed", "Completed", summary.completedInterviews, "green"],
              ["cancelled", "Cancelled", summary.cancelled, "red"],
              ["withFeedback", "With Feedback", summary.interviewsWithFeedback, "amber"],
              ["withoutFeedback", "Without Feedback", summary.interviewsWithoutFeedback, "gray"],
            ].map(([key, label, value, color]) => (
              <Stat
                key={key}
                label={label}
                value={value}
                color={color}
                active={(roundFilter || "all") === key}
                onClick={() => setRoundFilter(key === "all" || roundFilter === key ? null : key)}
              />
            ))}
          </div>
        </SectionCard>

        <SectionCard title="Scheduling Interview">
          {onScheduleInterview ? (
            <div className="flex justify-center">
              <button
                type="button"
                onClick={onScheduleInterview}
                className="inline-flex items-center rounded-xl bg-orange-500 px-6 py-2 text-sm font-medium text-white transition hover:bg-orange-600"
              >
                Schedule Interview
              </button>
            </div>
          ) : (
            <div className="text-sm text-gray-500">
              No scheduling options available
            </div>
          )}
        </SectionCard>

        <SectionCard title="Interview Rounds">
          {roundFilter && (
            <div className="mb-3 flex items-center gap-2 text-sm text-gray-600">
              Showing {shownInterviews.length} of {interviews.length} round{interviews.length === 1 ? "" : "s"}
              <button type="button" onClick={() => setRoundFilter(null)} className="font-medium text-blue-600 hover:underline">
                Show all
              </button>
            </div>
          )}
          {!interviews.length ? (
            <EmptyState
              title="No interviews scheduled"
              subtitle="Once an interview is scheduled for this candidate, its rounds, feedback and actions appear here."
            />
          ) : (
            <div className="space-y-6">
              {jobGroups.map((group) => (
                <div key={group.jobId || "unassigned"}>
                  <div className="mb-2 flex items-center gap-2">
                    <div className="text-sm font-bold text-bx-navy">{group.jobTitle}</div>
                    <span className="rounded-full bg-gray-100 px-2 py-0.5 text-[11px] font-medium text-gray-500">
                      {group.rounds.length} round{group.rounds.length === 1 ? "" : "s"}
                    </span>
                  </div>
                  <div className="space-y-4 border-l-2 border-gray-100 pl-4">
                    {group.rounds.map((interview) => {
                      const interviewId = getInterviewId(interview);
                      return (
                        <InterviewRoundCard
                          key={interviewId}
                          interview={interview}
                          feedbackList={feedbackMap[interviewId] || []}
                          feedbackLoading={feedbackLoading}
                          panelMembers={panelMembersMap[interview.panel_id] || []}
                          myPanelInterview={myPanelInterviewMap.get(interviewId)}
                          loggedInInterviewerId={loggedInInterviewerId}
                          onSubmitClick={() => openSubmitModal(interview)}
                          onSkipClick={() => openSkipModal(interview)}
                          onViewDetails={() => openDetailsModal(interviewId)}
                          onReschedule={canEditInterviews ? () => openRescheduleModal(interview) : undefined}
                          onCancel={canEditInterviews ? () => openCancelModal(interview) : undefined}
                          onEditInvite={canEditInterviews ? () => setEditInviteFor(interview) : undefined}
                        />
                      );
                    })}
                  </div>
                </div>
              ))}
            </div>
          )}
        </SectionCard>

        <SectionCard title="Log Interview">
          <div className="space-y-4">
            <div className="text-sm text-gray-600">
              Log feedback for completed interviews, or manually add past interview details.
            </div>
            <div className="flex flex-col sm:flex-row gap-3 justify-center">
              <button
                type="button"
                onClick={() => setShowLogInterviewModal(true)}
                className="inline-flex items-center justify-center gap-2 rounded-xl bg-green-600 px-6 py-2 text-sm font-medium text-white transition hover:bg-green-700"
              >
                <FileText className="h-4 w-4" />
                Log Interview
              </button>
            </div>
          </div>
        </SectionCard>
      </div>

      {showSubmitModal && (
        <SubmitFeedbackModal
          interview={selectedInterview}
          panelMembers={panelMembersMap[selectedInterview?.panel_id] || []}
          loggedInInterviewerId={loggedInInterviewerId}
          loading={submitting}
          notice={submitNotice}
          noticeType={submitNoticeType}
          onClose={closeSubmitModal}
          onSubmit={handleSubmitFeedback}
          onNoShow={handleNoShow}
        />
      )}

      {showSkipModal && (
        <SkipFeedbackModal
          reason={skipReason}
          error={skipError}
          loading={submitting}
          onReasonChange={(value) => { setSkipReason(value); setSkipError(""); }}
          onClose={closeSkipModal}
          onSubmit={handleSkipFeedback}
        />
      )}

      {selectedInterviewId && (
        <InterviewDetailsModal
          open={!!selectedInterviewId}
          onClose={closeDetailsModal}
          loading={detailsLoading}
          error={detailsError}
          interview={selectedInterviewDetails}
          flashAnalysis={flashAnalysis}
          panelMembers={
            panelMembersMap[selectedInterviewDetails?.panel_id]
            || panelMembersMap[interviews.find((item) => item.id === selectedInterviewId)?.panel_id]
            || []
          }
          onEditPanel={canEditInterviews && selectedInterviewDetails?.status === "Scheduled"
            ? () => setEditInviteFor(interviews.find((item) => item.id === selectedInterviewId) || selectedInterviewDetails)
            : undefined}
        />
      )}

      {editInviteFor && (
        <EditInviteModal
          interview={editInviteFor}
          members={panelMembersMap[editInviteFor.panel_id] || []}
          onClose={() => setEditInviteFor(null)}
          onChanged={() => refreshPanelMembers(editInviteFor.panel_id)}
        />
      )}
      {showRescheduleModal && (
        <RescheduleModal
          interview={selectedInterview}
          form={rescheduleForm}
          errors={rescheduleErrors}
          notice={rescheduleNotice}
          noticeType={rescheduleNoticeType}
          loading={rescheduling}
          onChange={handleRescheduleInputChange}
          onClose={closeRescheduleModal}
          onSubmit={handleRescheduleInterview}
        />
      )}

      {showCancelModal && (
        <CancelInterviewModal
          interview={selectedInterviewForCancel}
          notice={cancelNotice}
          noticeType={cancelNoticeType}
          loading={cancelling}
          reason={cancelReason}
          onReasonChange={setCancelReason}
          onClose={closeCancelModal}
          onConfirm={handleCancelInterview}
        />
      )}

      {/* Activity Logging Modal */}
      {showActivityModal && (
        <div className="fixed inset-0 z-50 bg-black/45 flex items-center justify-center px-4 py-6">
          <div className="bg-white w-full max-w-md rounded-2xl shadow-2xl border border-gray-200 overflow-hidden">
            <div className="border-b px-6 py-5 flex items-center justify-between">
              <h2 className="text-lg font-semibold text-gray-900">Log Activity</h2>
              <button
                onClick={() => {
                  setShowActivityModal(false);
                  setSelectedActivityType("");
                  setActivityNote("");
                }}
                className="text-gray-400 hover:text-gray-600"
              >
                <X className="h-5 w-5" />
              </button>
            </div>

            <div className="p-6 space-y-4">
              <div>
                <label className="block text-sm font-medium text-gray-700 mb-2">
                  Activity Type
                </label>
                <select
                  value={selectedActivityType}
                  onChange={(e) => setSelectedActivityType(e.target.value)}
                  className="w-full rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm text-gray-700 outline-none transition focus:border-blue-500"
                >
                  <option value="">Select activity type</option>
                  <option value="email">Email Sent</option>
                  <option value="call">Phone Call</option>
                  <option value="linkedin">LinkedIn Message</option>
                  <option value="whatsapp">WhatsApp Message</option>
                  <option value="meeting">Meeting</option>
                </select>
              </div>

              <div>
                <label className="block text-sm font-medium text-gray-700 mb-2">
                  Notes
                </label>
                <textarea
                  value={activityNote}
                  onChange={(e) => setActivityNote(e.target.value)}
                  placeholder="What happened in this activity? (e.g., Discussed technical skills, culture fit concerns, next round timing)"
                  className="w-full rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm text-gray-700 outline-none transition focus:border-blue-500 resize-none h-28"
                />
              </div>

              <div className="flex gap-3 pt-4">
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
                  disabled={activityLogging}
                  className="flex-1 px-4 py-2 bg-blue-600 text-white rounded-lg hover:bg-blue-700 transition text-sm font-medium disabled:opacity-50 flex items-center justify-center gap-2"
                >
                  {activityLogging && <Loader className="h-4 w-4 animate-spin" />}
                  Log Activity
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {showLogInterviewModal && (
        <LogInterviewModal
          candidateId={candidateId}
          onClose={() => setShowLogInterviewModal(false)}
          onLogged={() => { setShowLogInterviewModal(false); fetchData(); }}
        />
      )}
    </>
  );
}

function SectionCard({ title, children }) {
  return (
    <section className="bg-white border border-gray-200 rounded-2xl p-5 shadow-sm">
      <h3 className="text-sm font-semibold text-gray-500 mb-4 uppercase tracking-wide">{title}</h3>
      {children}
    </section>
  );
}

function InterviewRoundCard({
  interview,
  feedbackList,
  feedbackLoading,
  panelMembers = [],
  myPanelInterview,
  loggedInInterviewerId,
  onSubmitClick,
  onSkipClick,
  onViewDetails,
  onReschedule,
  onCancel,
  onEditInvite,
}) {
  const interviewId = getInterviewId(interview);
  const roundName = interview?.panel_round_name || interview?.round_name || "Interview Round";
  // this computer's zone, named, so the hour is right wherever the viewer is; the candidate's own time beside it
  const dateLabel = dateInZone(interview?.start_time);
  const startLabel = timeInZone(interview?.start_time, undefined, false);
  const endLabel = timeInZone(interview?.end_time);
  const candidateZone = interview?.candidate_timezone;
  const candidateLabel =
    candidateZone && candidateZone !== browserTimeZone()
      ? `${dateInZone(interview?.start_time, candidateZone)}, ${timeInZone(interview?.start_time, candidateZone)}`
      : "";
  const meetingLink = interview?.meeting_link || "";
  const isOnline = Boolean(meetingLink) || interview?.mode === "ONLINE";
  // where the interview is in time: before it starts nobody's feedback is pending (CEO 2026-12-10)
  const now = useNow();
  const phase = interviewPhase(interview?.start_time, interview?.end_time, now);
  const isUpcoming = interview?.status === "Scheduled" && phase === "upcoming";
  const feedbackDue = phase === "ended" || (feedbackList || []).length > 0;
  const [resend, setResend] = useState({ busy: false, note: "", error: false });
  // each attendee's reply to the Teams invitation (#684): read when the card opens, refreshed by the server
  const [invite, setInvite] = useState({ replies: {}, error: "" });
  const hasEvent = Boolean(meetingLink) && interview?.status === "Scheduled";
  useEffect(() => {
    if (!hasEvent || !interviewId) return undefined;
    let live = true;
    getInviteReplies(interviewId)
      .then((data) => { if (live) setInvite({ replies: data?.replies || {}, error: data?.error || "" }); })
      .catch((err) => {
        console.error("[InterviewRoundCard] invite replies failed", err);
        if (live) setInvite({ replies: {}, error: `Could not read the invitation replies: ${err.message}` });
      });
    return () => { live = false; };
  }, [hasEvent, interviewId]);
  const onResend = async () => {
    setResend({ busy: true, note: "", error: false });
    try {
      const done = await resendInterviewInvite(interviewId);
      const parts = [done?.meeting ? "a new Teams meeting is being set up" : null,
        done?.invitation ? "the candidate's invitation is on its way" : `the candidate was not emailed (${done?.why_not})`];
      setResend({ busy: false, note: `Sent again: ${parts.filter(Boolean).join("; ")}.`, error: !done?.invitation });
    } catch (err) {
      console.error("[InterviewRoundCard] resend failed", err);
      setResend({ busy: false, note: `Not sent: ${err.message}`, error: true });
    }
  };

  const { submittedInterviewerIds, skippedInterviewerIds, doneInterviewerIds, feedbackByInterviewerId } =
    getFeedbackBreakdown(feedbackList);

  const feedbackProgress = {
    done: doneInterviewerIds.size,
    submitted: submittedInterviewerIds.size,
    skipped: skippedInterviewerIds.size,
    total: panelMembers.length,
  };

  const derivedStatus =
    interview?.status === "Cancelled"
      ? "Cancelled"
      : feedbackProgress.total > 0 && feedbackProgress.done >= feedbackProgress.total
        ? "Completed"
        : interview?.status || "Scheduled";

  const currentUserAlreadyDone =
    Boolean(myPanelInterview?.feedback_submitted) ||
    Boolean(myPanelInterview?.my_feedback) ||
    Boolean(loggedInInterviewerId && doneInterviewerIds.has(loggedInInterviewerId));
  // a cancelled interview takes no action: book a new one with Schedule Interview (#673)
  const cancelled = interview?.status === "Cancelled";
  const canTakeAction = Boolean(myPanelInterview) && !currentUserAlreadyDone && interview?.status !== "No Show" && !cancelled;

  return (
    <div className="rounded-2xl border border-gray-200 bg-gray-50/60 p-4">
      <div className="flex flex-col gap-4 lg:flex-row lg:items-start lg:justify-between">
        <div className="space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <div className="text-base font-semibold text-gray-900">
              {interview?.number ? `Interview ${interview.number} · ` : ""}{roundName}
            </div>
            <StatusBadge status={derivedStatus} />
          </div>
          {interview?.status === "Cancelled" ? (
            <div className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
              Cancelled. Reason: {interview?.cancel_reason || "not recorded"}
            </div>
          ) : null}
          <div className="grid gap-1 text-sm text-gray-600 sm:grid-cols-2">
            <div><span className="font-medium text-gray-800">Date:</span> {dateLabel}</div>
            <div><span className="font-medium text-gray-800">Time:</span> {startLabel} - {endLabel}</div>
            {candidateLabel ? (
              <div className="sm:col-span-2 text-xs text-gray-500">
                Candidate's time: {candidateLabel}
              </div>
            ) : null}
            <div><span className="font-medium text-gray-800">Duration:</span> {calculateDuration(interview?.start_time, interview?.end_time)}</div>
            <div><span className="font-medium text-gray-800">Mode:</span> {interview?.meeting_platform || (meetingLink ? "Online (Teams)" : isOnline ? "Online (meeting being set up)" : "Offline / TBD")}</div>
          </div>
          {interview?.status === "Scheduled" && phase !== "ended" ? (
            <div className="text-sm font-medium text-purple-700">
              {phase === "upcoming" ? `Interviewing in ${timeUntil(interview?.start_time, now)}` : "Interview in progress"}
            </div>
          ) : null}
          {feedbackDue ? (
          <div className="text-sm text-gray-600">
            Feedback Progress: <span className="font-medium text-gray-800">{feedbackProgress.done} / {feedbackProgress.total || 0} done</span>
            <span className="ml-2 text-xs text-gray-500">({feedbackProgress.submitted} submitted, {feedbackProgress.skipped} not attended)</span>
          </div>
          ) : null}
          {interview?.experience_unverified ? (
            <div className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
              Logged without verified 5+ years of experience: verify it before an offer or a client submission.
            </div>
          ) : null}
          {interview?.logged_summary ? (
            <div className="rounded-lg border border-gray-200 bg-white px-3 py-2 text-sm text-gray-700 whitespace-pre-wrap">
              <span className="font-medium text-gray-800">Summary: </span>{interview.logged_summary}
              {interview.suggested_recommendation ? (
                <div className="mt-1 text-xs text-gray-500">Claude suggested: {interview.suggested_recommendation}</div>
              ) : null}
            </div>
          ) : null}
          {interview?.has_transcript ? <div className="text-xs text-gray-500">Transcript attached (View Details).</div> : null}
          {resend.note ? (
            <div className={`rounded-lg border px-3 py-2 text-xs ${resend.error ? "border-amber-200 bg-amber-50 text-amber-800" : "border-green-200 bg-green-50 text-green-800"}`}>
              {resend.note}
            </div>
          ) : null}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button type="button" onClick={onViewDetails} className="inline-flex items-center rounded-xl border border-gray-200 bg-white px-3 py-2 text-sm font-medium text-gray-700 transition hover:bg-gray-50">
            View Details
          </button>
          {onReschedule && !cancelled && (
            <button type="button" onClick={onReschedule} className="inline-flex items-center rounded-xl border border-amber-200 bg-amber-50 px-3 py-2 text-sm font-medium text-amber-700 transition hover:bg-amber-100">
              Reschedule
            </button>
          )}
          {onCancel && !cancelled && (
            <button type="button" onClick={onCancel} className="inline-flex items-center rounded-xl border border-red-200 bg-red-50 px-3 py-2 text-sm font-medium text-red-700 transition hover:bg-red-100">
              Cancel
            </button>
          )}
          {onReschedule && isUpcoming && !cancelled && (
            <button type="button" onClick={onResend} disabled={resend.busy} title="Send the calendar invite and the candidate's invitation again" className="inline-flex items-center rounded-xl border border-indigo-200 bg-indigo-50 px-3 py-2 text-sm font-medium text-indigo-700 transition hover:bg-indigo-100 disabled:opacity-60">
              {resend.busy ? "Sending..." : "Resend invite"}
            </button>
          )}
          {onEditInvite && isUpcoming && !cancelled && (
            <button type="button" onClick={onEditInvite} title="Add or remove people on this interview's invitation" className="inline-flex items-center rounded-xl border border-indigo-200 bg-indigo-50 px-3 py-2 text-sm font-medium text-indigo-700 transition hover:bg-indigo-100">
              Edit invite
            </button>
          )}
          {meetingLink && !cancelled ? (
            <a href={meetingLink} target="_blank" rel="noreferrer" className="inline-flex items-center rounded-xl border border-blue-200 bg-blue-50 px-3 py-2 text-sm font-medium text-blue-700 transition hover:bg-blue-100">
              Join Meeting
            </a>
          ) : null}
          {canTakeAction && phase !== "upcoming" && (
            <>
              <button type="button" onClick={onSubmitClick} className="inline-flex items-center rounded-xl border border-blue-200 bg-blue-50 px-3 py-2 text-sm font-medium text-blue-700 transition hover:bg-blue-100">
                Submit Feedback
              </button>
              <button type="button" onClick={onSkipClick} className="inline-flex items-center rounded-xl border border-orange-200 bg-orange-50 px-3 py-2 text-sm font-medium text-orange-700 transition hover:bg-orange-100">
                Skip Feedback
              </button>
            </>
          )}
        </div>
      </div>

      {panelMembers.length > 0 && (
        <div className="mt-4 rounded-xl border border-gray-200 bg-white p-3">
          <div className="mb-2 text-xs font-semibold uppercase tracking-wide text-gray-500">
            {feedbackDue ? "Panel Feedback Status" : "Panel"}
          </div>
          {invite.error ? <div className="mb-2 text-xs text-amber-700">{invite.error}</div> : null}
          <div className="grid gap-2 md:grid-cols-2">
            {panelMembers.map((member) => {
              const interviewerId = member?.interviewer_id;
              const panelFeedback = feedbackByInterviewerId.get(interviewerId);
              const hasSubmitted = submittedInterviewerIds.has(interviewerId);
              const hasSkipped = skippedInterviewerIds.has(interviewerId);
              // feedback is only pending once the interview is over; before that the person is simply booked
              const notDue = !hasSkipped && !hasSubmitted && !feedbackDue;
              const statusLabel = hasSkipped ? "Not Attended" : hasSubmitted ? "Submitted"
                : notDue ? (phase === "in_progress" ? "In interview" : "Scheduled") : "Pending feedback";
              const statusStyles = hasSkipped
                ? "border-orange-200 bg-orange-50 text-orange-700"
                : hasSubmitted
                  ? "border-green-200 bg-green-50 text-green-700"
                  : notDue
                    ? "border-purple-200 bg-purple-50 text-purple-700"
                    : "border-yellow-200 bg-yellow-50 text-yellow-700";
              const roleAndBU = [member?.interviewer_role, member?.business_unit_name]
                .filter(Boolean)
                .join(" • ") || "";
              return (
                <div key={`member-${interviewerId || member?.id}`} className={`rounded-lg border px-3 py-2 text-sm ${statusStyles}`}>
                  <div className="flex items-center justify-between gap-3">
                    <div>
                      <div className="font-medium">{member?.interviewer_name || member?.interviewer_email || "Panel Member"}</div>
                      {roleAndBU && <div className="text-xs opacity-75">{roleAndBU}</div>}
                    </div>
                    <span className="text-xs font-semibold">{statusLabel}</span>
                  </div>
                  {(() => {
                    const reply = invite.replies[String(member?.interviewer_email || "").toLowerCase()];
                    if (!hasEvent || !reply) return null;
                    const tone = reply.response === "declined" ? "text-red-700"
                      : reply.response === "accepted" ? "text-green-700" : "opacity-75";
                    return <div className={`mt-1 text-xs ${tone}`}>Invitation: {reply.label}</div>;
                  })()}
                  {hasSkipped && panelFeedback?.comments && (
                    <div className="mt-1 text-xs opacity-80">Reason: {panelFeedback.comments}</div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}

      <div className="mt-4">
        {feedbackLoading ? (
          <div className="text-sm text-gray-500">Loading feedback...</div>
        ) : feedbackList.length === 0 ? (
          feedbackDue && !cancelled ? (
            <div className="rounded-xl border border-dashed border-gray-300 bg-white px-4 py-3 text-sm text-gray-500">
              No feedback submitted yet
            </div>
          ) : null
        ) : (
          <div className="space-y-3">
            {feedbackList.map((feedback, index) => (
              <FeedbackEntryCard key={feedback?.id || `${interviewId}-${index}`} feedback={feedback} />
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

function FeedbackEntryCard({ feedback }) {
  const skipped = isSkippedFeedback(feedback);
  const headerItems = [
    { label: "Feedback ID", value: feedback?.id },
    { label: "Interviewer", value: feedback?.interviewer_name || feedback?.reviewer_name || feedback?.user_name || feedback?.submitted_by || feedback?.interviewer_id || "-" },
    { label: "Status", value: skipped ? "Not Attended" : "Submitted" },
    { label: "Recommendation", value: feedback?.recommendation || feedback?.decision || feedback?.result || "-" },
  ];
  const hiddenKeys = ["id", "interview_id", "interviewer_name", "reviewer_name", "user_name", "submitted_by", "interviewer_id", "recommendation", "decision", "result"];
  if (skipped) hiddenKeys.push("technical_score", "communication_score", "problem_solving_score", "culture_fit_score");
  const detailEntries = Object.entries(feedback || {}).filter(([key, value]) => !hiddenKeys.includes(key) && value !== null && value !== undefined && value !== "");

  return (
    <div className={`rounded-xl border p-4 shadow-sm ${skipped ? "border-orange-200 bg-orange-50" : "border-gray-200 bg-white"}`}>
      <div className="grid gap-3 md:grid-cols-4">
        {headerItems.map((item) => (
          <div key={item.label}>
            <div className="text-xs font-semibold uppercase tracking-wide text-gray-500 mb-1">{item.label}</div>
            <div className="text-sm text-gray-800 break-words">{String(item.value ?? "-")}</div>
          </div>
        ))}
      </div>
      {detailEntries.length > 0 && (
        <div className="mt-4 grid gap-3 md:grid-cols-2">
          {detailEntries.map(([key, value]) => (
            <div key={key}>
              <div className="text-xs font-semibold uppercase tracking-wide text-gray-500 mb-1">
                {skipped && key === "comments" ? "Reason" : formatLabel(key)}
              </div>
              <div className="text-sm text-gray-800 break-words">{String(value)}</div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function PanelMembers({ members }) {
  if (!members?.length) {
    return (
      <div className="mt-3">
        <div className="text-xs font-semibold text-gray-500 mb-2">Panel Members</div>
        <div className="text-sm text-gray-500">No panel members available</div>
      </div>
    );
  }
  return (
    <div className="mt-3">
      <div className="text-xs font-semibold text-gray-500 mb-2">Panel Members</div>
      <div className="flex flex-wrap gap-2">
        {members.map((member, index) => {
          const label = member?.interviewer_name || member?.user_name || member?.name || `Member ${index + 1}`;
          const roleAndBU = [member?.interviewer_role, member?.business_unit_name]
            .filter(Boolean)
            .join(" • ") || "";
          const fullLabel = roleAndBU ? `${label} (${roleAndBU})` : label;
          return (
            <span key={member?.id || member?.interviewer_id || `${label}-${index}`} className="rounded-full border border-indigo-100 bg-indigo-50 px-3 py-1 text-xs font-medium text-indigo-700">
              {fullLabel}
            </span>
          );
        })}
      </div>
    </div>
  );
}

function InterviewDetailsModal({ open, onClose, loading, error, interview, flashAnalysis, panelMembers, onEditPanel }) {
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 bg-black/45 flex items-center justify-center px-4 py-6">
      <div className="w-full max-w-3xl rounded-3xl border border-gray-200 bg-white shadow-2xl overflow-hidden">
        <div className="border-b px-6 py-5 flex items-start justify-between">
          <div>
            <h3 className="text-xl font-semibold text-gray-900">Interview Details</h3>
            <p className="mt-1 text-sm text-gray-500">View complete interview information for this candidate.</p>
          </div>
          <button type="button" onClick={onClose} className="text-gray-400 hover:text-gray-600 text-2xl leading-none">×</button>
        </div>
        <div className="max-h-[75vh] overflow-y-auto px-6 py-6">
          {loading && <div className="space-y-4"><RoundSkeletonCard /><RoundSkeletonCard /></div>}
          {!loading && error && <div className="rounded-2xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">{error}</div>}
          {!loading && !error && interview && (
            <div className="space-y-6">
              <div className="rounded-2xl border border-gray-200 bg-white p-5 shadow-sm">
                <div className="flex flex-wrap items-center gap-2">
                  <h4 className="text-lg font-semibold text-gray-900">{interview?.panel_round_name || "Interview"}</h4>
                  <StatusBadge status={interview?.status || "Scheduled"} />
                </div>
                <div className="mt-4 grid grid-cols-1 gap-4 md:grid-cols-2">
                  <DetailRow label="Interview ID" value={interview?.id} />
                  <DetailRow label="Panel ID" value={interview?.panel_id} />
                  <DetailRow label="Candidate Name" value={interview?.candidate_name} />
                  <DetailRow label="Candidate Email" value={interview?.candidate_email} />
                  <DetailRow label="Date" value={formatDate(interview?.start_time)} />
                  <DetailRow label="Time" value={`${formatTime(interview?.start_time)} - ${formatTime(interview?.end_time)}`} />
                  <DetailRow label="Feedback Count" value={interview?.feedback_count ?? 0} />
                  <DetailRow label="Mode" value={
                    interview?.mode === "IN_PERSON" ? "In person" : interview?.mode === "PHONE" ? "Phone"
                      : interview?.meeting_link ? "Online (Teams, recorded)" : interview?.mode === "ONLINE" ? "Online (meeting being set up)"
                        : "Not recorded"} />
                </div>
              </div>

              {interview ? <TranscriptSection interviewId={getInterviewId(interview)} /> : null}

              {flashAnalysis && (
                <div className="rounded-2xl border border-amber-200 bg-amber-50 p-5 shadow-sm">
                  <div className="flex items-center justify-between mb-4">
                    <h4 className="text-sm font-semibold text-amber-900">
                      {flashAnalysis.source === "rules" ? "Panel's own scores (AI recommendation pending)" : "AI recommendation"}
                    </h4>
                    <span className="text-xs font-medium text-amber-700 bg-white px-2 py-1 rounded">
                      {flashAnalysis.recommendation || "No recommendation yet"}
                      {flashAnalysis.confidence_pct != null ? ` • ${flashAnalysis.confidence_pct}%` : ""}
                    </span>
                  </div>
                  {flashAnalysis.source !== "rules" && flashAnalysis.based_on?.length ? (
                    <div className="mb-1 text-xs text-amber-900">Based on {flashAnalysis.based_on.join(", ")}.</div>
                  ) : null}
                  {flashAnalysis.state_text ? (
                    <div className="mb-3 text-xs text-amber-900">{flashAnalysis.state_text}</div>
                  ) : null}
                  <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-4">
                    <div className="bg-white rounded p-2">
                      <div className="text-xs text-gray-600">Technical</div>
                      <div className="text-lg font-bold text-gray-900">{flashAnalysis.technical_score ?? "—"}</div>
                    </div>
                    <div className="bg-white rounded p-2">
                      <div className="text-xs text-gray-600">Communication</div>
                      <div className="text-lg font-bold text-gray-900">{flashAnalysis.communication_score ?? "—"}</div>
                    </div>
                    <div className="bg-white rounded p-2">
                      <div className="text-xs text-gray-600">Problem-Solving</div>
                      <div className="text-lg font-bold text-gray-900">{flashAnalysis.problem_solving_score ?? "—"}</div>
                    </div>
                    <div className="bg-white rounded p-2">
                      <div className="text-xs text-gray-600">Culture Fit</div>
                      <div className="text-lg font-bold text-gray-900">{flashAnalysis.culture_fit_score ?? "—"}</div>
                    </div>
                  </div>
                  {flashAnalysis.rationale && (
                    <p className="text-sm text-amber-800 mb-3"><strong>Reasoning:</strong> {flashAnalysis.rationale}</p>
                  )}
                  {flashAnalysis.strengths && flashAnalysis.strengths.length > 0 && (
                    <div className="text-sm mb-2">
                      <strong className="text-amber-900">Strengths:</strong>
                      <div className="text-amber-800">{flashAnalysis.strengths.join(" • ")}</div>
                    </div>
                  )}
                  {flashAnalysis.concerns && flashAnalysis.concerns.length > 0 && (
                    <div className="text-sm">
                      <strong className="text-amber-900">Concerns:</strong>
                      <div className="text-amber-800">{flashAnalysis.concerns.join(" • ")}</div>
                    </div>
                  )}
                </div>
              )}

              <div className="rounded-2xl border border-gray-200 bg-white p-5 shadow-sm">
                <div className="mb-3 flex items-center justify-between gap-3">
                  <div className="text-sm font-semibold text-gray-900">Panel Members</div>
                  {onEditPanel && (
                    <button type="button" onClick={onEditPanel}
                      className="rounded-lg border border-blue-200 bg-white px-3 py-1 text-xs font-medium text-blue-700 hover:bg-blue-50">
                      Add / remove
                    </button>
                  )}
                </div>
                <PanelMembers members={panelMembers} />
              </div>
              <div className="rounded-2xl border border-gray-200 bg-white p-5 shadow-sm space-y-4">
                <div className="text-sm font-semibold text-gray-900">Meeting Information</div>
                <DetailRow
                  label="Meeting Link"
                  value={interview?.meeting_link ? (
                    <a href={interview.meeting_link} target="_blank" rel="noreferrer" className="text-blue-600 underline break-all">{interview.meeting_link}</a>
                  ) : "Not available"}
                />
                <DetailRow label="Outlook Event ID" value={interview?.outlook_event_id || "Not available"} />
              </div>
            </div>
          )}
        </div>
        <div className="border-t bg-white px-6 py-4 flex justify-end">
          <button type="button" onClick={onClose} className="inline-flex items-center rounded-xl border border-gray-200 bg-white px-4 py-2 text-sm font-medium text-gray-700 transition hover:bg-gray-50">Close</button>
        </div>
      </div>
    </div>
  );
}

function RescheduleModal({ interview, form, errors, notice, noticeType, loading, onChange, onClose, onSubmit }) {
  return (
    <div className="fixed inset-0 z-50 bg-black/45 flex items-center justify-center px-4 py-6">
      <div className="w-full max-w-2xl rounded-3xl border border-gray-200 bg-white shadow-2xl overflow-hidden">
        <div className="border-b px-6 py-5 flex items-start justify-between">
          <div>
            <h3 className="text-xl font-semibold text-gray-900">Reschedule Interview</h3>
            <p className="mt-1 text-sm text-gray-500">Update interview timing for {interview?.panel_round_name || "this interview"}.</p>
          </div>
          <button type="button" onClick={onClose} disabled={loading} className="text-gray-400 hover:text-gray-600 text-2xl leading-none">×</button>
        </div>
        <div className="px-6 py-6 space-y-5">
          {notice && (
            <div className={`rounded-2xl border px-4 py-3 text-sm ${noticeType === "error" ? "border-red-200 bg-red-50 text-red-700" : "border-green-200 bg-green-50 text-green-700"}`}>{notice}</div>
          )}
          <div className="grid grid-cols-1 gap-5 md:grid-cols-2">
            <ReadOnlyField label="Interview ID" value={interview?.id || "-"} />
            <ReadOnlyField label="Round Name" value={interview?.panel_round_name || "-"} />
            <FormField label="Interview Date" type="date" value={form.interviewDate} onChange={(e) => onChange("interviewDate", e.target.value)} error={errors.interviewDate} />
            <ReadOnlyField label="Status" value={form.status || "-"} />
            <SelectField label="Duration" value={form.durationMinutes} onChange={(e) => onChange("durationMinutes", e.target.value)}>
              {[30, 45, 60, 90, 120].map((minutes) => <option key={minutes} value={String(minutes)}>{formatDurationLabel(minutes)}</option>)}
            </SelectField>
            <FormField label="Start Time" type="time" value={form.startTime} onChange={(e) => onChange("startTime", e.target.value)} error={errors.startTime} />
            <SelectField label="Time zone" value={form.timezone} onChange={(e) => onChange("timezone", e.target.value)} error={errors.timezone}>
              {timeZoneOptions(form.timezone, browserTimeZone(), interview?.candidate_timezone).map((zone) => (
                <option key={zone} value={zone}>{zone}</option>
              ))}
            </SelectField>
            <ZonePreview date={form.interviewDate} time={form.startTime} timeZone={form.timezone}
              candidateTimeZone={interview?.candidate_timezone} />
            <FormField label="End Time" type="time" value={form.endTime} readOnly error={errors.endTime} />
            <FormField label="Add reason" type="textarea" value={form.reason} onChange={(e) => onChange("reason", e?.target?.value)} error={errors.reason} />
          </div>
        </div>
        <div className="border-t bg-white px-6 py-4 flex justify-end gap-3">
          <button type="button" onClick={onClose} disabled={loading} className="inline-flex items-center rounded-xl border border-gray-200 bg-white px-4 py-2 text-sm font-medium text-gray-700 transition hover:bg-gray-50">Close</button>
          <button type="button" onClick={onSubmit} disabled={loading} className="inline-flex items-center rounded-xl border border-amber-200 bg-amber-50 px-4 py-2 text-sm font-medium text-amber-700 transition hover:bg-amber-100 disabled:opacity-60">
            {loading ? "Updating..." : "Update Interview"}
          </button>
        </div>
      </div>
    </div>
  );
}

function CancelInterviewModal({ interview, notice, noticeType, loading, reason, onReasonChange, onClose, onConfirm }) {
  return (
    <div className="fixed inset-0 z-50 bg-black/45 flex items-center justify-center px-4 py-6">
      <div className="w-full max-w-lg rounded-3xl border border-gray-200 bg-white shadow-2xl overflow-hidden">
        <div className="border-b px-6 py-5 flex items-start justify-between">
          <div>
            <h3 className="text-xl font-semibold text-gray-900">Cancel Interview</h3>
            <p className="mt-1 text-sm text-gray-500">The interview stays on record as Cancelled, with your reason; the Teams meeting is cancelled and the candidate is told.</p>
          </div>
          <button type="button" onClick={onClose} disabled={loading} className="text-gray-400 hover:text-gray-600 text-2xl leading-none">×</button>
        </div>
        <div className="px-6 py-6 space-y-5">
          {notice && (
            <div className={`rounded-2xl border px-4 py-3 text-sm ${noticeType === "error" ? "border-red-200 bg-red-50 text-red-700" : "border-green-200 bg-green-50 text-green-700"}`}>{notice}</div>
          )}
          <div className="rounded-2xl border border-gray-200 bg-gray-50 p-4">
            <div className="text-sm text-gray-700">Are you sure you want to cancel this interview?</div>
            <div className="mt-4 grid gap-3">
              <DetailRow label="Interview ID" value={interview?.id || "-"} />
              <DetailRow label="Round Name" value={interview?.panel_round_name || "-"} />
              <DetailRow label="Date" value={formatDate(interview?.start_time)} />
              <DetailRow label="Time" value={`${formatTime(interview?.start_time)} - ${formatTime(interview?.end_time)}`} />
            </div>
          </div>
          <label className="block text-sm font-medium text-gray-700">
            Reason for cancelling <span className="text-red-600">*</span>
            <textarea
              value={reason}
              onChange={(e) => onReasonChange(e.target.value)}
              rows={3}
              maxLength={2000}
              placeholder="e.g. Booked by mistake; candidate withdrew; panel unavailable"
              className="mt-1 w-full rounded-xl border border-gray-300 px-3 py-2 text-sm focus:border-red-300 focus:outline-none"
            />
          </label>
        </div>
        <div className="border-t bg-white px-6 py-4 flex justify-end gap-3">
          <button type="button" onClick={onClose} disabled={loading} className="inline-flex items-center rounded-xl border border-gray-200 bg-white px-4 py-2 text-sm font-medium text-gray-700 transition hover:bg-gray-50">Close</button>
          <button type="button" onClick={onConfirm} disabled={loading || !reason.trim()} className="inline-flex items-center rounded-xl border border-red-200 bg-red-50 px-4 py-2 text-sm font-medium text-red-700 transition hover:bg-red-100 disabled:opacity-60">
            {loading ? "Cancelling..." : "Confirm Cancel"}
          </button>
        </div>
      </div>
    </div>
  );
}

export function SubmitFeedbackModal({ interview, panelMembers, loggedInInterviewerId, loading, notice, noticeType, onClose, onSubmit, onNoShow }) {
  const [sureNoShow, setSureNoShow] = useState(false);
  const [form, setForm] = useState({
    interviewerId: loggedInInterviewerId || "",
    technical_score: 5, communication_score: 5, problem_solving_score: 5, culture_fit_score: 5,
    comments: "", recommendation: "", interviewerName: "",
  });
  const [errors, setErrors] = useState({});

  useEffect(() => {
    if (loggedInInterviewerId) {
      const selectedMember = panelMembers.find((member) => String(member?.interviewer_id) === String(loggedInInterviewerId));
      setForm((prev) => ({ ...prev, interviewerId: loggedInInterviewerId, interviewerName: selectedMember?.interviewer_name || "Interviewer" }));
      return;
    }
    if (panelMembers.length === 1) {
      setForm((prev) => ({ ...prev, interviewerId: panelMembers[0]?.interviewer_id || "", interviewerName: panelMembers[0]?.interviewer_name || "Interviewer" }));
    }
  }, [loggedInInterviewerId, panelMembers]);

  const handleChange = (field, value) => {
    setForm((prev) => ({ ...prev, [field]: value }));
    if (errors[field]) setErrors((prev) => ({ ...prev, [field]: "" }));
  };

  const validate = () => {
    const nextErrors = {};
    if (!form.interviewerId.trim()) nextErrors.interviewerId = "Interviewer is required";
    ["technical_score", "communication_score", "problem_solving_score", "culture_fit_score"].forEach((field) => {
      const value = Number(form[field]);
      if (Number.isNaN(value) || value < 1 || value > 10) nextErrors[field] = "Score must be between 1 and 10";
    });
    if (!form.comments.trim()) nextErrors.comments = "Comments are required";
    if (!form.recommendation.trim()) nextErrors.recommendation = "Recommendation is required";
    setErrors(nextErrors);
    return Object.keys(nextErrors).length === 0;
  };

  const handleSubmit = () => {
    if (!validate()) return;
    onSubmit(form);
  };

  return (
    <div className="fixed inset-0 z-50 bg-black/45 flex items-center justify-center px-4 py-6">
      <div className="w-full max-w-2xl rounded-3xl border border-gray-200 bg-white shadow-2xl overflow-hidden">
        <div className="border-b px-6 py-5 flex items-start justify-between">
          <div>
            <h3 className="text-xl font-semibold text-gray-900">Submit Feedback</h3>
            <p className="mt-1 text-sm text-gray-500">Add interview feedback for {interview?.panel_round_name || "this interview"}.</p>
          </div>
          <button type="button" onClick={onClose} disabled={loading} className="text-gray-400 hover:text-gray-600 text-2xl leading-none">×</button>
        </div>
        <div className="px-6 py-6 space-y-5">
          {notice && (
            <div className={`rounded-2xl border px-4 py-3 text-sm ${noticeType === "error" ? "border-red-200 bg-red-50 text-red-700" : "border-green-200 bg-green-50 text-green-700"}`}>{notice}</div>
          )}
          <div className="grid grid-cols-1 gap-5 md:grid-cols-2">
            <ReadOnlyField label="Interview ID" value={getInterviewId(interview) || "-"} />
            <ReadOnlyField label="Round Name" value={interview?.panel_round_name || interview?.round_name || "-"} />
            <SelectField
              label="Interviewer"
              value={form.interviewerId}
              onChange={(e) => {
                const selectedMember = panelMembers.find((member) => String(member?.interviewer_id) === String(e.target.value));
                setForm((prev) => ({ ...prev, interviewerId: e.target.value, interviewerName: selectedMember?.interviewer_name || "Interviewer" }));
              }}
              error={errors.interviewerId}
              disabled={Boolean(loggedInInterviewerId)}
            >
              <option value="">Select interviewer</option>
              {panelMembers.map((member) => (
                <option key={`member-${member?.interviewer_id || member?.id}`} value={member?.interviewer_id || ""}>
                  {member?.interviewer_name || member?.interviewer_email || "Interviewer"}
                </option>
              ))}
            </SelectField>
            <SelectField label="Recommendation" value={form.recommendation} onChange={(e) => handleChange("recommendation", e.target.value)} error={errors.recommendation}>
              {recommendationOptions.map((opt) => <option key={`recommendation-${opt.value || "default"}`} value={opt.value}>{opt.label}</option>)}
            </SelectField>
            <FormField label="Technical Score" type="number" value={form.technical_score} onChange={(e) => handleChange("technical_score", e.target.value)} error={errors.technical_score} min="1" max="10" />
            <FormField label="Communication Score" type="number" value={form.communication_score} onChange={(e) => handleChange("communication_score", e.target.value)} error={errors.communication_score} min="1" max="10" />
            <FormField label="Problem Solving Score" type="number" value={form.problem_solving_score} onChange={(e) => handleChange("problem_solving_score", e.target.value)} error={errors.problem_solving_score} min="1" max="10" />
            <FormField label="Culture Fit Score" type="number" value={form.culture_fit_score} onChange={(e) => handleChange("culture_fit_score", e.target.value)} error={errors.culture_fit_score} min="1" max="10" />
          </div>
          <TextAreaField label="Comments" value={form.comments} onChange={(e) => handleChange("comments", e.target.value)} error={errors.comments} placeholder="Enter feedback comments" rows={5} />
        </div>
        <div className="border-t bg-white px-6 py-4 flex justify-end gap-3">
          {onNoShow && (
            <button
              type="button"
              disabled={loading}
              onClick={() => (sureNoShow ? onNoShow() : setSureNoShow(true))}
              className="mr-auto inline-flex items-center rounded-xl border border-orange-200 bg-orange-50 px-4 py-2 text-sm font-semibold text-orange-800 hover:bg-orange-100"
            >
              {sureNoShow ? "Yes, email them to reschedule" : "Candidate did not join"}
            </button>
          )}
          <button type="button" onClick={onClose} disabled={loading} className="inline-flex items-center rounded-xl border border-gray-200 bg-white px-4 py-2 text-sm font-medium text-gray-700 transition hover:bg-gray-50">Close</button>
          <button type="button" onClick={handleSubmit} disabled={loading} className="inline-flex items-center rounded-xl border border-blue-200 bg-blue-50 px-4 py-2 text-sm font-medium text-blue-700 transition hover:bg-blue-100 disabled:opacity-60">
            {loading ? "Submitting..." : "Submit Feedback"}
          </button>
        </div>
      </div>
    </div>
  );
}

function SkipFeedbackModal({ reason, error, loading, onReasonChange, onClose, onSubmit }) {
  return (
    <div className="fixed inset-0 z-50 bg-black/45 flex items-center justify-center px-4 py-6">
      <div className="w-full max-w-lg rounded-3xl border border-gray-200 bg-white shadow-2xl overflow-hidden">
        <div className="border-b px-6 py-5 flex items-start justify-between">
          <div>
            <h3 className="text-xl font-semibold text-gray-900">Skip Feedback</h3>
            <p className="mt-1 text-sm text-gray-500">Use this only if you did not attend the interview.</p>
          </div>
          <button type="button" onClick={onClose} disabled={loading} className="text-gray-400 hover:text-gray-600 text-2xl leading-none">×</button>
        </div>
        <div className="px-6 py-6 space-y-4">
          {error && <div className="rounded-2xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">{error}</div>}
          <div>
            <label className="block text-sm font-medium text-gray-700 mb-1.5">Reason <span className="text-red-500">*</span></label>
            <textarea rows={5} value={reason} onChange={(e) => onReasonChange(e.target.value)} placeholder="Example: I could not attend due to another scheduled meeting." className="w-full rounded-xl border border-gray-300 px-3 py-2.5 text-sm outline-none transition resize-none focus:border-gray-400" />
          </div>
        </div>
        <div className="border-t bg-white px-6 py-4 flex justify-end gap-3">
          <button type="button" onClick={onClose} disabled={loading} className="inline-flex items-center rounded-xl border border-gray-200 bg-white px-4 py-2 text-sm font-medium text-gray-700 transition hover:bg-gray-50">Cancel</button>
          <button type="button" onClick={onSubmit} disabled={loading} className="inline-flex items-center rounded-xl border border-orange-200 bg-orange-50 px-4 py-2 text-sm font-medium text-orange-700 transition hover:bg-orange-100 disabled:opacity-60">
            {loading ? "Saving..." : "Mark as Not Attended"}
          </button>
        </div>
      </div>
    </div>
  );
}

// the same colours as the History tab's counters
const STAT_COLORS = {
  blue: "bg-blue-50 border-blue-100 text-blue-700",
  purple: "bg-purple-50 border-purple-100 text-purple-700",
  green: "bg-green-50 border-green-100 text-green-700",
  red: "bg-red-50 border-red-100 text-red-700",
  amber: "bg-amber-50 border-amber-100 text-amber-700",
  gray: "bg-gray-50 border-gray-100 text-gray-700",
};

function Stat({ label, value, color = "gray", active = false, onClick }) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={active}
      title={`Show ${label.toLowerCase()}`}
      className={`rounded-xl border px-4 py-4 text-center transition hover:shadow-sm ${STAT_COLORS[color] || STAT_COLORS.gray} ${
        active ? "ring-2 ring-offset-1 ring-current" : ""
      }`}
    >
      <div className="text-2xl font-semibold underline-offset-4 hover:underline">{value ?? 0}</div>
      <div className="mt-1 text-xs font-medium opacity-80">{label}</div>
    </button>
  );
}

function StatusBadge({ status }) {
  const normalized = String(status || "").toLowerCase();
  let styles = "bg-gray-100 text-gray-700 border-gray-200";
  if (normalized.includes("completed")) styles = "bg-green-50 text-green-700 border-green-200";
  else if (normalized.includes("pending")) styles = "bg-orange-50 text-orange-700 border-orange-200";
  else if (normalized.includes("cancel")) styles = "bg-red-50 text-red-700 border-red-200";
  else if (normalized.includes("resched")) styles = "bg-amber-50 text-amber-700 border-amber-200";
  else if (normalized.includes("scheduled")) styles = "bg-yellow-50 text-yellow-700 border-yellow-200";
  return <span className={`rounded-full border px-2.5 py-1 text-xs font-medium ${styles}`}>{status}</span>;
}

function EmptyState({ title, subtitle }) {
  return (
    <div className="rounded-2xl border border-dashed border-gray-300 bg-gray-50 px-6 py-10 text-center">
      <div className="text-sm font-semibold text-gray-900">{title}</div>
      <div className="mt-1 text-sm text-gray-500">{subtitle}</div>
    </div>
  );
}

function StatSkeleton() {
  return (
    <div className="rounded-xl border border-gray-200 bg-gray-50 px-4 py-4">
      <div className="animate-pulse space-y-3">
        <div className="mx-auto h-6 w-10 rounded bg-gray-200" />
        <div className="mx-auto h-3 w-20 rounded bg-gray-100" />
      </div>
    </div>
  );
}

function RoundSkeletonCard() {
  return (
    <div className="rounded-2xl border border-gray-200 bg-gray-50/60 p-4">
      <div className="animate-pulse space-y-3">
        <div className="h-4 w-40 rounded bg-gray-200" />
        <div className="h-3 w-52 rounded bg-gray-100" />
        <div className="h-3 w-28 rounded bg-gray-100" />
      </div>
    </div>
  );
}

function ReadOnlyField({ label, value }) {
  return (
    <div>
      <label className="block text-sm font-medium text-gray-700 mb-1.5">{label}</label>
      <div className="w-full rounded-xl border border-gray-200 bg-gray-50 px-3 py-2.5 text-sm text-gray-700">{value}</div>
    </div>
  );
}

function FormField({ label, error, type = "text", value, onChange, placeholder, min, max, readOnly }) {
  return (
    <div>
      <label className="block text-sm font-medium text-gray-700 mb-1.5">{label}</label>
      <input
        type={type}
        value={value}
        onChange={onChange}
        placeholder={placeholder}
        min={min}
        max={max}
        readOnly={readOnly}
        className={`w-full rounded-xl border px-3 py-2.5 text-sm outline-none transition ${error ? "border-red-300 focus:border-red-400" : "border-gray-300 focus:border-gray-400"}`}
      />
      {error ? <p className="mt-1 text-xs text-red-500">{error}</p> : null}
    </div>
  );
}

function SelectField({ label, error, value, onChange, children, disabled = false }) {
  return (
    <div>
      <label className="block text-sm font-medium text-gray-700 mb-1.5">{label}</label>
      <select
        value={value}
        onChange={onChange}
        disabled={disabled}
        className={`w-full rounded-xl border px-3 py-2.5 text-sm outline-none transition bg-white ${
          disabled ? "bg-gray-100 text-gray-500 border-gray-200 cursor-not-allowed" : error ? "border-red-300 focus:border-red-400" : "border-gray-300 focus:border-gray-400"
        }`}
      >
        {children}
      </select>
      {error ? <p className="mt-1 text-xs text-red-500">{error}</p> : null}
    </div>
  );
}

function TextAreaField({ label, error, value, onChange, placeholder, rows = 4 }) {
  return (
    <div>
      <label className="block text-sm font-medium text-gray-700 mb-1.5">{label}</label>
      <textarea
        rows={rows}
        value={value}
        onChange={onChange}
        placeholder={placeholder}
        className={`w-full rounded-xl border px-3 py-2.5 text-sm outline-none transition resize-none ${error ? "border-red-300 focus:border-red-400" : "border-gray-300 focus:border-gray-400"}`}
      />
      {error ? <p className="mt-1 text-xs text-red-500">{error}</p> : null}
    </div>
  );
}

function DetailRow({ label, value }) {
  return (
    <div>
      <div className="text-xs font-semibold uppercase tracking-wide text-gray-500 mb-1">{label}</div>
      <div className="text-sm text-gray-800 break-words">{value || "-"}</div>
    </div>
  );
}

function safeDate(value) {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

function formatDate(value) {
  return dateInZone(value);
}

function formatTime(value) {
  return timeInZone(value);
}

function formatDateInput(date) {
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

function formatTimeInput(date) {
  const hours = String(date.getHours()).padStart(2, "0");
  const minutes = String(date.getMinutes()).padStart(2, "0");
  return `${hours}:${minutes}`;
}

function addMinutesToTime(timeValue, minutesToAdd) {
  if (!timeValue || !Number.isFinite(Number(minutesToAdd))) return "";
  const [hours, minutes] = String(timeValue).split(":").map(Number);
  if (Number.isNaN(hours) || Number.isNaN(minutes)) return "";
  const totalMinutes = hours * 60 + minutes + Number(minutesToAdd);
  const normalizedMinutes = ((totalMinutes % 1440) + 1440) % 1440;
  const nextHours = Math.floor(normalizedMinutes / 60);
  const nextMinutes = normalizedMinutes % 60;
  return `${String(nextHours).padStart(2, "0")}:${String(nextMinutes).padStart(2, "0")}`;
}

function getDurationMinutes(startValue, endValue) {
  const start = safeDate(startValue);
  const end = safeDate(endValue);
  if (!start || !end) return "60";
  const diff = Math.round((end.getTime() - start.getTime()) / 60000);
  return String(diff > 0 ? diff : 60);
}

function formatDurationLabel(value) {
  const map = { 30: "30 min", 45: "45 min", 60: "1 hour", 90: "1.5 hour", 120: "2 hour" };
  return map[value] || `${value} min`;
}

function calculateDuration(start, end) {
  if (!start || !end) return "-";
  const s = new Date(start);
  const e = new Date(end);
  const diff = Math.round((e - s) / 60000);
  if (diff === 30) return "30 min";
  if (diff === 45) return "45 min";
  if (diff === 60) return "1 hour";
  if (diff === 90) return "1.5 hour";
  if (diff === 120) return "2 hour";
  return `${diff} min`;
}

function formatLabel(key) {
  return String(key).replace(/_/g, " ").replace(/\b\w/g, (char) => char.toUpperCase());
}

const IN_PERSON = "In person";

// Record an interview that already happened (CEO 2026-11-02): date, type, panel members, platform,
// the interviewer's recommendation, and a summary and/or the transcript (pasted or a Word document).
// The date and length are read from a Teams transcript header when not given.
function LogInterviewModal({ candidateId, onClose, onLogged }) {
  const [jobs, setJobs] = useState([]);
  const [mode, setMode] = useState("online");
  const [options, setOptions] = useState(null);
  const [users, setUsers] = useState([]);
  const [form, setForm] = useState({
    interview_date: "", interview_time: "", duration_minutes: "60", interview_type: "", meeting_platform: "", timezone: browserTimeZone(),
    job_id: "", recommendation: "", summary: "", transcript_text: "", panel_member_ids: [],
  });
  const [file, setFile] = useState(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const set = (field) => (e) => setForm((f) => ({ ...f, [field]: e.target.value }));

  useEffect(() => {
    getInterviewLogOptions()
      .then(setOptions)
      .catch((err) => {
        console.error("[LogInterview] Failed to load form options:", err);
        setError(`Could not load the form: ${err.message}`);
      });
    getCandidateApplications(candidateId)
      .then((res) => {
        const applied = res?.applications ?? [];
        setJobs(applied);
        if (applied.length === 1) setForm((f) => ({ ...f, job_id: String(applied[0].job_id) }));
      })
      .catch((err) => {
        console.error("[LogInterview] Failed to load the candidate's jobs:", err);
        setError(`Could not load the candidate's jobs: ${err.message}`);
      });
    getAssignees()  // #742: the people list every employee may read (the client list needed clients view)
      .then((list) => setUsers(Array.isArray(list) ? list : []))
      .catch((err) => {
        console.error("[LogInterview] Failed to load users:", err);
        setError(`Could not load the people list: ${err.message}`);
      });
  }, [candidateId]);

  const platforms = (options?.meeting_platforms || []).filter((p) => p !== IN_PERSON);
  const toggleMember = (id) => setForm((f) => ({
    ...f,
    panel_member_ids: f.panel_member_ids.includes(id) ? f.panel_member_ids.filter((m) => m !== id) : [...f.panel_member_ids, id],
  }));

  const save = async () => {
    setError("");
    const platform = mode === "inperson" ? IN_PERSON : form.meeting_platform;
    if (!form.interview_type || !platform || !form.recommendation) {
      setError("Choose the round, the meeting platform and your recommendation.");
      return;
    }
    if (!form.summary.trim() && !form.transcript_text.trim() && !file) {
      setError("Add a summary, paste the transcript, or upload it.");
      return;
    }
    const data = new FormData();
    data.append("candidate_id", candidateId);
    data.append("meeting_platform", platform);
    ["interview_type", "recommendation", "summary", "transcript_text", "interview_date", "interview_time",
      "duration_minutes", "job_id"].forEach((key) => { if (String(form[key]).trim()) data.append(key, form[key]); });
    if (form.interview_date) data.append("timezone", form.timezone);
    if (form.panel_member_ids.length) data.append("panel_member_ids", form.panel_member_ids.join(","));
    if (file) data.append("transcript_file", file);
    setSaving(true);
    try {
      await logCompletedInterview(data);
      onLogged();
    } catch (err) {
      setError(err.message || "Could not log the interview.");
    } finally {
      setSaving(false);
    }
  };

  const field = "w-full rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm text-gray-700 outline-none focus:border-blue-500";
  const label = "block text-xs font-medium text-gray-700 mb-1";

  return (
    <div className="fixed inset-0 z-50 bg-black/45 flex items-center justify-center px-4 py-6">
      <div className="bg-white w-full max-w-2xl max-h-[90vh] overflow-y-auto rounded-2xl shadow-2xl border border-gray-200">
        <div className="sticky top-0 z-10 border-b bg-white px-6 py-4 flex items-center justify-between">
          <h2 className="text-lg font-semibold text-gray-900">Log Completed Interview</h2>
          <button onClick={onClose} className="text-gray-400 hover:text-gray-600" aria-label="Close"><X className="h-5 w-5" /></button>
        </div>
        <div className="p-6 space-y-4">
          {error ? <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">{error}</div> : null}
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <label className={label}>Interview Type</label>
              <select className={field} value={mode} onChange={(e) => setMode(e.target.value)}>
                <option value="inperson">Face to Face Interview</option>
                <option value="online">Online Interview</option>
              </select>
            </div>
            <div>
              <label className={label}>Applied Job</label>
              <select className={field} value={form.job_id} onChange={set("job_id")}>
                <option value="">{jobs.length ? "Select Job" : "Not submitted to a job yet"}</option>
                {jobs.map((job) => <option key={job.job_id} value={job.job_id}>{job.job_title ?? `Job ${job.job_id}`}</option>)}
              </select>
            </div>
            <div>
              <label className={label}>Round Name *</label>
              <select className={field} value={form.interview_type} onChange={set("interview_type")}>
                <option value="">Select Round Name</option>
                {(options?.interview_types || []).map((t) => <option key={t} value={t}>{t}</option>)}
              </select>
            </div>
            {mode === "online" ? (
              <div>
                <label className={label}>Meeting Platform *</label>
                <select className={field} value={form.meeting_platform} onChange={set("meeting_platform")}>
                  <option value="">Select…</option>
                  {platforms.map((t) => <option key={t} value={t}>{t}</option>)}
                </select>
              </div>
            ) : null}
            <div><label className={label}>Interview Date</label><input type="date" className={field} value={form.interview_date} onChange={set("interview_date")} /></div>
            <div>
              <label className={label}>Timezone</label>
              <select className={field} value={form.timezone} onChange={set("timezone")}>
                {timeZoneOptions(form.timezone, browserTimeZone(), ...(options?.timezones || [])).map((t) => <option key={t} value={t}>{t}</option>)}
              </select>
            </div>
            <div><label className={label}>Duration (minutes)</label><input type="number" min="1" className={field} value={form.duration_minutes} onChange={set("duration_minutes")} /></div>
            <div><label className={label}>Start Time</label><input type="time" className={field} value={form.interview_time} onChange={set("interview_time")} /></div>
          </div>
          <div className="text-[11px] text-gray-500 -mt-2">Leave the date empty to read it (and the length) from a Teams transcript.</div>
          <div>
            <label className={label}>Your recommendation *</label>
            <select className={field} value={form.recommendation} onChange={set("recommendation")}>
              <option value="">Select…</option>
              {(options?.recommendations || []).map((t) => <option key={t} value={t}>{t}</option>)}
            </select>
          </div>
          <div>
            <label className={label}>Panel Members (you are included when none are picked)</label>
            <div className="max-h-32 overflow-y-auto rounded-lg border border-gray-200 p-2 grid grid-cols-1 sm:grid-cols-2 gap-1">
              {users.map((u) => (
                <label key={u.user_id} className="flex items-center gap-2 text-sm text-gray-700">
                  <input type="checkbox" checked={form.panel_member_ids.includes(String(u.user_id))} onChange={() => toggleMember(String(u.user_id))} />
                  {u.user_name || u.user_email}
                </label>
              ))}
            </div>
          </div>
          <div>
            <label className={label}>Summary &amp; feedback</label>
            <textarea className={`${field} h-24 resize-none`} value={form.summary} onChange={set("summary")}
              placeholder="Discussion, strengths, concerns and your recommendation" />
          </div>
          <div>
            <label className={label}>Transcript (paste, or upload a .txt, .md, .vtt or .docx file below; only the text is kept)</label>
            <textarea className={`${field} h-24 resize-none`} value={form.transcript_text} onChange={set("transcript_text")}
              placeholder="Paste the meeting transcript" disabled={Boolean(file)} />
            <input type="file" accept=".txt,.md,.vtt,.docx" className="mt-2 text-sm" onChange={(e) => setFile(e.target.files?.[0] || null)} />
            {file ? <div className="mt-1 text-xs text-gray-600">Uploading {file.name} instead of pasted text.</div> : null}
          </div>
          <div className="flex gap-3 pt-2">
            <button onClick={onClose} disabled={saving} className="flex-1 px-4 py-2 border border-gray-300 text-gray-700 rounded-lg hover:bg-gray-50 text-sm font-medium">Cancel</button>
            <button onClick={save} disabled={saving} className="flex-1 px-4 py-2 bg-green-600 text-white rounded-lg hover:bg-green-700 text-sm font-medium disabled:opacity-50">
              {saving ? "Logging…" : "Log Interview"}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

// The transcript of a logged interview (nothing when the interview has none)
function TranscriptSection({ interviewId }) {
  const [data, setData] = useState(null);
  const [open, setOpen] = useState(false);
  const [adding, setAdding] = useState(false);
  const [text, setText] = useState("");
  const [file, setFile] = useState(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  const save = async () => {
    setSaving(true);
    setError("");
    try {
      const form = new FormData();
      if (text.trim()) form.append("transcript_text", text);
      if (file) form.append("transcript_file", file);
      await addInterviewTranscript(interviewId, form);
      setData(await getInterviewTranscript(interviewId));
      setAdding(false);
      setOpen(true);
    } catch (err) {
      setError(err?.message || "Could not save the transcript.");
    } finally {
      setSaving(false);
    }
  };

  useEffect(() => {
    let cancelled = false;
    if (!interviewId) return undefined;
    getInterviewTranscript(interviewId)
      .then((res) => { if (!cancelled) setData(res); })
      .catch((err) => {
        // a scheduled interview has no transcript (404); anything else is logged
        if (!/no logged transcript/i.test(err?.message || "")) console.error("[Transcript] Failed to load:", err);
        if (!cancelled) setData(null);
      });
    return () => { cancelled = true; };
  }, [interviewId]);

  if (!data?.transcript_text) {
    return (
      <div className="rounded-xl border border-gray-200 bg-white p-3 text-sm text-gray-700">
        <div>{data?.transcript_note || "No transcript yet. Teams transcripts are fetched automatically when the meeting was transcribed."}</div>
        {adding ? (
          <div className="mt-2 grid gap-2">
            <textarea aria-label="Transcript text" rows={5} className="w-full rounded-lg border p-2 text-xs" placeholder="Paste the transcript"
              value={text} onChange={(e) => setText(e.target.value)} />
            <input aria-label="Transcript file" type="file" accept=".docx,.txt,.vtt" onChange={(e) => setFile(e.target.files?.[0] || null)} />
            {error ? <div className="text-xs text-rose-700">{error}</div> : null}
            <button type="button" disabled={saving || (!text.trim() && !file)} onClick={save}
              className="w-fit rounded-lg bg-gray-900 px-3 py-1.5 text-xs font-semibold text-white disabled:opacity-50">
              {saving ? "Saving…" : "Save transcript"}
            </button>
          </div>
        ) : (
          <button type="button" className="mt-1 text-sm font-semibold text-blue-700 hover:underline" onClick={() => setAdding(true)}>Add transcript</button>
        )}
      </div>
    );
  }
  return (
    <div className="rounded-xl border border-gray-200 bg-white p-3">
      <button type="button" className="text-sm font-semibold text-blue-700 hover:underline" onClick={() => setOpen((v) => !v)}>
        {open ? "Hide transcript" : "Show transcript"}{data.transcript_file_name ? ` (${data.transcript_file_name})` : ""}
      </button>
      {open ? (
        <div className="mt-2 max-h-80 overflow-y-auto whitespace-pre-wrap text-xs text-gray-700">{data.transcript_text}</div>
      ) : null}
    </div>
  );
}
