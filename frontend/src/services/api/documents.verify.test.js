import { verifyDocument } from "./documents";
import { apiRequest } from "./client";

jest.mock("./client", () => ({ apiRequest: jest.fn() }));

test("HR's verify and reject send the status the server reads (#709)", async () => {
  apiRequest.mockResolvedValue({ data: {} });
  await verifyDocument(5, true);
  await verifyDocument(6, false, "blurry");
  expect(apiRequest.mock.calls[0][0]).toBe("/documents/verify/5?verification_status=Verified");
  expect(apiRequest.mock.calls[1][0]).toBe("/documents/verify/6?verification_status=Rejected&notes=blurry");
});
