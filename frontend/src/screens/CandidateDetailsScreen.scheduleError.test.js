// #699 (CEO 2026-12-10): "still no page warning or error message ... you can add the error within the form" -- a
// refused booking must say why inside the schedule form, next to its button, not only in a banner behind it.
const fs = require("fs");
const path = require("path");

const source = fs.readFileSync(path.join(__dirname, "CandidateDetailsScreen.js"), "utf8");

test("a refused booking puts its reason inside the schedule form, above the buttons", () => {
  const handler = source.slice(source.indexOf("const handleScheduleInterview"), source.indexOf("// 2. Booked."));
  expect(handler).toMatch(/catch \(err\) \{[\s\S]*setScheduleSubmitError\(reason\)/);
  const footer = source.indexOf("onClick={handleScheduleInterview}");
  const shown = source.lastIndexOf("{scheduleSubmitError ? (", footer);
  expect(shown).toBeGreaterThan(-1);
  expect(source.slice(shown, footer)).toMatch(/role="alert"/);
});

test("the reason is cleared when the form opens, closes or is sent again", () => {
  expect(source.match(/setScheduleSubmitError\(""\)/g)).toHaveLength(3);
});
