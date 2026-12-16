import { act } from "react";
import { createRoot } from "react-dom/client";
import ResumeVersions from "./ResumeVersions";

const LATEST = {
  version_id: 2, file_name: "cv-v2.pdf", uploaded_at: "2026-12-09T10:00:00", latest: true, first: false,
  compared_with_previous: { same_resume: false, changes: ["Title: Recruiter → Senior Recruiter", "Skill added: Python"] },
};
const FIRST = {
  version_id: 1, file_name: "cv-v1.pdf", uploaded_at: "2026-12-01T10:00:00", latest: false, first: true,
  compared_with_previous: null,
};

const render = (versions) => {
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  act(() => root.render(<ResumeVersions versions={versions} />));
  return { host, root };
};

test("shows nothing when there is no resume version", () => {
  const { host, root } = render([]);
  expect(host.innerHTML).toBe("");
  act(() => root.unmount());
});

test("lists each resume dated, newest first, with what changed", () => {
  const { host, root } = render([LATEST, FIRST]);
  const text = host.textContent;
  expect(text).toContain("Resume versions (2)");
  expect(text.indexOf("cv-v2.pdf")).toBeLessThan(text.indexOf("cv-v1.pdf"));
  expect(text).toContain("Latest");
  expect(text).toContain("First resume");
  expect(text).toContain("Title: Recruiter → Senior Recruiter");
  expect(text).toContain("Skill added: Python");
  expect(text).toContain(new Date("2026-12-09T10:00:00").toLocaleString());
  act(() => root.unmount());
});

test("says so when a later file is the same resume", () => {
  const { host, root } = render([{ ...LATEST, compared_with_previous: { same_resume: true, changes: [] } }, FIRST]);
  expect(host.textContent).toContain("Same resume as the one before");
  expect(host.textContent).not.toContain("Skill added: Python");
  act(() => root.unmount());
});
