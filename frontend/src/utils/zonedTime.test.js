import { zonedToDate, timeZoneOptions } from "./zonedTime";

test("a wall-clock time is read in the chosen zone, not the browser's", () => {
  expect(zonedToDate("2026-12-11", "21:30", "Asia/Kolkata").toISOString()).toBe("2026-12-11T16:00:00.000Z");
  expect(zonedToDate("2026-12-11", "09:00", "America/New_York").toISOString()).toBe("2026-12-11T14:00:00.000Z");
  expect(zonedToDate("2026-07-01", "09:00", "America/New_York").toISOString()).toBe("2026-07-01T13:00:00.000Z");
  expect(zonedToDate("2026-12-11", "", "UTC")).toBeNull();
});

test("the zone list starts with the zones asked for, without repeats", () => {
  const list = timeZoneOptions("America/Chicago", "Asia/Kolkata");
  expect(list.slice(0, 2)).toEqual(["America/Chicago", "Asia/Kolkata"]);
  expect(new Set(list).size).toBe(list.length);
});
