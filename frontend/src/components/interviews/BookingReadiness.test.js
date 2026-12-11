import { act } from "react";
import { createRoot } from "react-dom/client";
import BookingReadiness from "./BookingReadiness";
import { getBookingReadiness } from "../../services/api/interviews";

jest.mock("../../services/api/interviews", () => ({ getBookingReadiness: jest.fn() }));
global.IS_REACT_ACT_ENVIRONMENT = true;

const show = async (props) => {
  const host = document.createElement("div");
  const root = createRoot(host);
  await act(async () => root.render(<BookingReadiness candidateId="CAN-1" {...props} />));
  return { host, root };
};

test("lists every unmet requirement for the round, from the server", async () => {
  getBookingReadiness.mockResolvedValue({
    ready: false,
    blockers: [
      { rule: "not_screened", message: "The screening call is not done." },
      { rule: "identity", message: "Identity not verified (incomplete, 30/100)." },
    ],
  });
  const { host, root } = await show({ level: "L1", jobId: "JOB-1" });
  expect(getBookingReadiness).toHaveBeenCalledWith({ candidateId: "CAN-1", level: "L1", jobId: "JOB-1" });
  expect([...host.querySelectorAll("li")].map((li) => li.textContent)).toEqual([
    "The screening call is not done.",
    "Identity not verified (incomplete, 30/100).",
  ]);
  act(() => root.unmount());
});

test("says so when the round may be booked, with the identity score", async () => {
  getBookingReadiness.mockResolvedValue({ ready: true, blockers: [], identity_required: true,
    identity: { status: "PASS", score: 100 } });
  const { host, root } = await show({ level: "L1" });
  expect(host.textContent).toBe("Every requirement for this round is met. Identity check: pass, 100/100.");
  act(() => root.unmount());
});

test("asks nothing before a round is chosen", async () => {
  getBookingReadiness.mockClear();
  const { host, root } = await show({ level: undefined });
  expect(getBookingReadiness).not.toHaveBeenCalled();
  expect(host.textContent).toBe("");
  act(() => root.unmount());
});
