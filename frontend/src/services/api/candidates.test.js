import { apiRequest } from "./client";
import { updateCandidate } from "./candidates";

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
