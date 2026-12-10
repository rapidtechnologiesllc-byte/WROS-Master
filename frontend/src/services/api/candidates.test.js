import { apiRequest } from "./client";
import { getCandidatePage, getCandidateSummary, updateCandidate } from "./candidates";

jest.mock("./client", () => ({ apiRequest: jest.fn() }));

beforeEach(() => apiRequest.mockResolvedValue({ data: {} }));  // CRA resets mocks before each test

const sentBody = () => JSON.parse(apiRequest.mock.calls[apiRequest.mock.calls.length - 1][1].body);

test("only known fields with a value are sent", async () => {
  await updateCandidate("C1", { candidate_first_name: "Asha", candidate_last_name: "", unknown_field: "x" });
  expect(sentBody()).toEqual({ candidate_first_name: "Asha" });
});

test("profile fields that used to be dropped are sent", async () => {
  await updateCandidate("C1", {
    candidate_secondary_email: "a@b.com", linkedin_url: "https://linkedin.com/in/a",
    candidate_expected_salary_type: "ANNUAL",
  });
  expect(Object.keys(sentBody()).sort()).toEqual(
    ["candidate_expected_salary_type", "candidate_secondary_email", "linkedin_url"]);
});

test("what the editor saw travels only for the fields being saved", async () => {
  await updateCandidate("C1", {
    candidate_job_title: "Architect",
    expected: { candidate_job_title: null, candidate_first_name: "Old" },
  });
  expect(sentBody().expected).toEqual({ candidate_job_title: null });
});

test("an empty save is refused", async () => {
  await expect(updateCandidate("C1", null)).rejects.toThrow("Update payload is required");
});

// #650: the list is paged and searched on the server
test("a candidate page asks for one page, the search and the archived switch", async () => {
  apiRequest.mockResolvedValue({ data: { candidates: [], total: 0 } });
  await getCandidatePage({ page: 3, pageSize: 25, q: "  asha rao ", archived: true });
  expect(apiRequest.mock.calls[0][0]).toBe("/candidates/page?page=3&page_size=25&archived=true&q=asha+rao");
});

test("a page without rows is an error, not an empty list", async () => {
  apiRequest.mockResolvedValue({ data: {} });
  await expect(getCandidatePage()).rejects.toThrow("no candidate page");
});

test("the dashboard counts come from the summary", async () => {
  apiRequest.mockResolvedValue({ data: { total: 5, archived: 1, in_pipeline: 3, stages: [] } });
  await expect(getCandidateSummary()).resolves.toMatchObject({ in_pipeline: 3 });
  apiRequest.mockResolvedValue({ data: {} });
  await expect(getCandidateSummary()).rejects.toThrow("no candidate counts");
});
