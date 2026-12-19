// #821: the offer carries the Job Title (org role) and function add-on onboarding starts from.
import { createOfferLetter, getLatestOfferRoleForCandidate, getOfferRoleChoices } from "./offerLetters";
import { apiRequest } from "./client";

jest.mock("./client", () => ({ apiRequest: jest.fn() }));

beforeEach(() => apiRequest.mockReset());

test("createOfferLetter sends the Job Title and function add-on with the offer", async () => {
  apiRequest.mockResolvedValue({ data: { id: 7 } });
  await createOfferLetter({
    candidateId: "CAN-1", jobId: "J-1", hiringManagerId: "U-1", position: "Engineer", orgRole: "Engineer",
    roleTemplateId: 12, salary: 100, joiningDate: "2027-01-15", offer_expire_date: "2027-01-05",
  });
  const [path, options] = apiRequest.mock.calls[0];
  expect(path).toBe("/offer-letter/create");
  const body = JSON.parse(options.body);
  expect(body.org_role).toBe("Engineer");
  expect(body.role_template_id).toBe(12);
  expect(body.position).toBe("Engineer");
});

test("createOfferLetter sends no function add-on when none is chosen", async () => {
  apiRequest.mockResolvedValue({ data: { id: 8 } });
  await createOfferLetter({ candidateId: "CAN-1", orgRole: "Engineer", roleTemplateId: "", salary: 1 });
  expect(JSON.parse(apiRequest.mock.calls[0][1].body).role_template_id).toBeNull();
});

test("the role choices and the latest offer role use the offer endpoints", async () => {
  apiRequest.mockResolvedValueOnce({ data: { org_roles: [], function_addons: [] } });
  await getOfferRoleChoices();
  expect(apiRequest.mock.calls[0][0]).toBe("/offer-letter/role-choices");

  apiRequest.mockResolvedValueOnce({ data: { offer_id: 3, org_role: "Engineer", role_template_id: 4 } });
  const latest = await getLatestOfferRoleForCandidate("CAN 1");
  expect(apiRequest.mock.calls[1][0]).toBe("/offer-letter/latest-for-candidate/CAN%201");
  expect(latest.org_role).toBe("Engineer");
});
