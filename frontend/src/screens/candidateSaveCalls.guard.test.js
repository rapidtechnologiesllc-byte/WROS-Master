// #707 (CEO 2026-12-10): "what's this error -- Update payload is required". A resume upload and the recruiter panel
// "refreshed" the candidate through the save (onUpdateCandidate / onRefresh) with nothing to save. A refresh is a
// reload (onReloadCandidate / onReload); the save is always called with the candidate's ID and what changed.
const fs = require("fs");
const path = require("path");

const read = (file) => fs.readFileSync(path.join(__dirname, file), "utf8");

test("the candidate save is never called without the ID and the changes", () => {
  const sources = ["CandidateDetailsScreen.js", "tabs/ProfileTabEditable.js", "CandidateEditModal.js"].map(read).join("\n");
  const calls = [...sources.matchAll(/\b(onUpdateCandidate|onRefresh)\(([^()]*(?:\([^()]*\))?[^()]*)\)/g)];
  expect(calls.length).toBeGreaterThan(0);
  calls.forEach(([call, , args]) => {
    expect({ call, args: args.split(",").filter((a) => a.trim()).length }).toEqual({ call, args: 2 });
  });
});

test("the resume upload and the recruiter panel reload the candidate instead", () => {
  expect(read("tabs/ProfileTabEditable.js")).toMatch(/await onReload\?\.\(\);/);
  expect(read("CandidateDetailsScreen.js")).toMatch(/await onReloadCandidate\?\.\(\);/);
  expect(read("../routes/wrappers/CandidateDetailsWrapper.jsx")).toMatch(/onReloadCandidate=\{async \(\) => \{/);
});
