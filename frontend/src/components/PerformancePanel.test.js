// #755: the review meeting box -- reschedule with free times, a time that does not suit, cancel with a reason.
import { act } from "react";
import { createRoot } from "react-dom/client";
import { MeetingBox } from "./PerformancePanel";
import { bookReviewMeeting, cancelReviewMeeting, getMeetingTimes } from "../services/api/performance";

jest.mock("../utils/geo", () => ({ Country: { getAllCountries: () => [] }, State: { getStatesOfCountry: () => [] }, loadCities: jest.fn() }));
jest.mock("../services/api/performance", () => ({
  addNote: jest.fn(), giveFeedback: jest.fn(), linkRecording: jest.fn(), recordingBlobUrl: jest.fn(),
  uploadRecording: jest.fn(), writeReview: jest.fn(),
  bookReviewMeeting: jest.fn(), cancelReviewMeeting: jest.fn(), getMeetingTimes: jest.fn(),
}));

const REVIEW = {
  id: "R1", status: "SCHEDULED", can_manage_meeting: true,
  meeting_start: "2027-01-12T09:00:00Z", meeting_end: "2027-01-12T09:30:00Z", meeting_join_url: "https://teams/x",
};

const render = async (review, onSaved = jest.fn()) => {
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  await act(async () => root.render(<MeetingBox review={review} onSaved={onSaved} />));
  return { host, root, onSaved };
};
const button = (host, text) => [...host.querySelectorAll("button")].find((b) => b.textContent.trim() === text);
const click = async (el) => act(async () => el.dispatchEvent(new MouseEvent("click", { bubbles: true })));
const type = (el, value) => {
  const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), "value").set;
  act(() => {
    setter.call(el, value);
    el.dispatchEvent(new Event("input", { bubbles: true }));
  });
};

beforeEach(() => jest.resetAllMocks());

test("a booked meeting shows its length and join link, with reschedule and cancel", async () => {
  const { host, root } = await render(REVIEW);
  expect(host.textContent).toContain("30 min");
  expect(host.querySelector("a").getAttribute("href")).toBe("https://teams/x");
  expect(button(host, "Reschedule or change")).toBeTruthy();
  expect(button(host, "Cancel meeting")).toBeTruthy();
  act(() => root.unmount());
});

test("free times fill the form; a time that does not suit shows why and can be booked anyway", async () => {
  getMeetingTimes.mockResolvedValue({
    times: [{ start: "2027-01-14T13:30:00Z", end: "2027-01-14T14:00:00Z" }],
    reviewer_hours: "08:00-17:00 America/New_York", employee_hours: "13:00-22:00 Asia/Kolkata",
  });
  const refused = Object.assign(new Error("That time does not suit"), {
    status: 409, detail: { blockers: ["Asha works 13:00-22:00 Asia/Kolkata; this is Thu 14 Jan 02:00 for them."] },
  });
  bookReviewMeeting.mockRejectedValueOnce(refused).mockResolvedValueOnce({});
  const { host, root, onSaved } = await render(REVIEW);
  await click(button(host, "Reschedule or change"));
  await click(button(host, "Show free times"));
  expect(host.textContent).toContain("Reviewer works 08:00-17:00 America/New_York");
  await click(host.querySelector("button.rounded-lg"));
  await click(button(host, "Save the new time"));
  expect(bookReviewMeeting.mock.calls[0][1]).toMatchObject({ start: "2027-01-14T13:30:00.000Z", minutes: 30, anyway: false });
  expect(host.textContent).toContain("Asha works 13:00-22:00");
  await click(button(host, "Book anyway"));
  expect(bookReviewMeeting.mock.calls[1][1].anyway).toBe(true);
  expect(onSaved).toHaveBeenCalled();
  act(() => root.unmount());
});

test("cancelling needs a reason, then tells the server", async () => {
  cancelReviewMeeting.mockResolvedValue({});
  const { host, root, onSaved } = await render(REVIEW);
  await click(button(host, "Cancel meeting"));
  await click(button(host, "Cancel the meeting"));
  expect(cancelReviewMeeting).not.toHaveBeenCalled();
  expect(host.textContent).toContain("Say why");
  type(host.querySelector("textarea"), "On leave");
  await click(button(host, "Cancel the meeting"));
  expect(cancelReviewMeeting).toHaveBeenCalledWith("R1", "On leave");
  expect(onSaved).toHaveBeenCalled();
  act(() => root.unmount());
});

test("someone who may not arrange it sees the meeting only", async () => {
  const { host, root } = await render({ ...REVIEW, can_manage_meeting: false });
  expect(button(host, "Cancel meeting")).toBeUndefined();
  act(() => root.unmount());
});
