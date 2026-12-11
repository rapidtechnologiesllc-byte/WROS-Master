import { interviewPhase, timeUntil } from "./interviewTiming";

const now = Date.parse("2026-12-10T21:38:00Z");
const at = (minutes) => new Date(now + minutes * 60 * 1000).toISOString();

test("an interview is upcoming, in progress, then ended", () => {
  expect(interviewPhase(at(60), at(120), now)).toBe("upcoming");
  expect(interviewPhase(at(-10), at(50), now)).toBe("in_progress");
  expect(interviewPhase(at(-120), at(-60), now)).toBe("ended");
  expect(interviewPhase(at(-30), null, now)).toBe("in_progress"); // no end: an hour from the start
});

test("the countdown reads in hours and minutes, and in days from two days out", () => {
  expect(timeUntil(at(14 * 60 + 22), now)).toBe("14 hours, 22 minutes");
  expect(timeUntil(at(60), now)).toBe("1 hour");
  expect(timeUntil(at(5), now)).toBe("5 minutes");
  expect(timeUntil(at(26 * 60 + 1), now)).toBe("26 hours, 1 minute");
  expect(timeUntil(at(3 * 24 * 60 + 120), now)).toBe("3 days, 2 hours");
  expect(timeUntil(at(-1), now)).toBe("less than a minute");
});
