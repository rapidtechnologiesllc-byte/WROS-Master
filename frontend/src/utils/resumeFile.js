// The resume types the candidate forms accept (#742: drop or pick a PDF or DOCX resume).
export const RESUME_TYPES = [".pdf", ".docx"];

export const isResumeFile = (file) =>
  Boolean(file) && RESUME_TYPES.some((ext) => String(file.name || "").toLowerCase().endsWith(ext));
