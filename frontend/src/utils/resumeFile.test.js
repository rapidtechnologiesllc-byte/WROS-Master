import { isResumeFile } from "./resumeFile";

test("PDF and DOCX resumes are accepted, any case", () => {
  expect(isResumeFile({ name: "Ana Rao.pdf" })).toBe(true);
  expect(isResumeFile({ name: "CV.DOCX" })).toBe(true);
});

test("other files and nothing are refused", () => {
  expect(isResumeFile({ name: "photo.png" })).toBe(false);
  expect(isResumeFile({ name: "resume.pdf.exe" })).toBe(false);
  expect(isResumeFile(null)).toBe(false);
});
