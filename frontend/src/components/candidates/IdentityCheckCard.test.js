import { act } from "react";
import { createRoot } from "react-dom/client";
import IdentityCheckCard from "./IdentityCheckCard";
import { getIdentityCheck, rerunIdentityCheck } from "../../services/api/documents";

jest.mock("../../services/api/documents", () => ({ getIdentityCheck: jest.fn(), rerunIdentityCheck: jest.fn() }));
global.IS_REACT_ACT_ENVIRONMENT = true;

test("shows the status, score and reasons, and checks again on request", async () => {
  getIdentityCheck.mockResolvedValue({ status: "INCOMPLETE", score: 40, required: true,
    reasons: ["Missing: a copy of the PAN card"], checks: { aadhaar_name: { points: 15, of: 15, result: "pass" } } });
  rerunIdentityCheck.mockResolvedValue({ status: "PASS", score: 100, required: true, reasons: [], checks: {} });
  const host = document.createElement("div");
  const root = createRoot(host);
  await act(async () => root.render(<IdentityCheckCard candidateId="CAN-1" />));
  expect(host.textContent).toContain("Identity check (Aadhaar and PAN): incomplete, 40/100");
  expect(host.querySelector("li").textContent).toBe("Missing: a copy of the PAN card");
  await act(async () => host.querySelector("button").click());
  expect(rerunIdentityCheck).toHaveBeenCalledWith("CAN-1");
  expect(host.textContent).toContain("passed, 100/100");
  act(() => root.unmount());
});
