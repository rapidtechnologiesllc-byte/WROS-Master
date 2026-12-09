import {
  certificationRowsFrom,
  educationRowsFrom,
  experienceRowsFrom,
  experienceYearsFrom,
  parseNotice,
  skillsFrom,
} from "./resumeAutofill";

jest.mock("../services/api/client", () => ({ apiRequest: jest.fn() }));

const PARSED = {
  first_name: "Parbeen",
  email: "parbeenkumar.mba@gmail.com",
  phone: "+91 9822510504",
  work_history: [
    { employer: "Genpact", title: "Senior Talent Acquisition Lead", start_date: "2021-04", end_date: null, description: "Led hiring." },
    { employer: "Infosys BPM", title: "Talent Acquisition Manager", start_date: "2017-06", end_date: "2021-03", description: null },
  ],
  education: [{ institution: "Delhi University", degree: "B.Com", field: null, graduation_year: 2011 }],
  certifications: [{ name: "LinkedIn Certified Recruiter", issuer: null, year: 2019 }],
  skills: ["Sourcing", "ATS (Workday, Taleo)"],
  total_experience_years: 12,
  warning: null,
};

test("experience rows carry employer, title and dates a date input accepts", () => {
  expect(experienceRowsFrom(PARSED)).toEqual([
    { company_name: "Genpact", job_title: "Senior Talent Acquisition Lead", start_date: "2021-04-01", end_date: "", responsibilities: "Led hiring." },
    { company_name: "Infosys BPM", job_title: "Talent Acquisition Manager", start_date: "2017-06-01", end_date: "2021-03-01", responsibilities: "" },
  ]);
});

test("education, certification and skill rows are filled", () => {
  expect(educationRowsFrom(PARSED)[0]).toMatchObject({ education_institute: "Delhi University", degree: "B.Com", year_of_passing: "2011" });
  expect(certificationRowsFrom(PARSED)[0]).toMatchObject({ name: "LinkedIn Certified Recruiter", issue_date: "2019-01-01" });
  expect(skillsFrom(PARSED).map((s) => [s.name, s.isPrimary])).toEqual([["Sourcing", true], ["ATS (Workday, Taleo)", false]]);
  expect(experienceYearsFrom(PARSED)).toBe("12 years");
});

test("the notice says what was read and passes on a warning", () => {
  expect(parseNotice(PARSED)).toContain("2 experience, 1 education, 1 certification");
  expect(parseNotice({ ...PARSED, warning: "x@acme.com belongs to the client Acme" })).toContain("Warning: x@acme.com belongs");
  expect(parseNotice({})).toContain("no details could be read");
});
