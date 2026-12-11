// #699/#706 (CEO 2026-12-10): "you can add the error within the form" / "showing on the main screen but not on the
// pop up". The screen's errors (a check before booking, a refused booking) go to the one shared place that shows
// inside the open pop-up, so they are seen in the schedule form, once.
const fs = require("fs");
const path = require("path");

const source = fs.readFileSync(path.join(__dirname, "CandidateDetailsScreen.js"), "utf8");

test("every error the screen raises goes to the shared pop-up-aware place", () => {
  const notice = source.slice(source.indexOf("const showNotice"), source.indexOf("setNotice(message);"));
  expect(notice).toMatch(/if \(type === "error"\) \{[\s\S]*showError\(message\);[\s\S]*return;/);
  expect(source).toMatch(/Can't schedule yet: /);
  expect(source).toMatch(/not booked: /);
});

test("the screen's own notices render through InPopupOrPage", () => {
  expect(source).toMatch(/<InPopupOrPage show=\{notice\}>/);
});
