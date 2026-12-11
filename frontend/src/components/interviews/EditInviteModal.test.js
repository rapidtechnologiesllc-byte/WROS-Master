// #704 (CEO 2026-12-10): "I don't see edit invite to add a new recipient".
import { act } from "react";
import { createRoot } from "react-dom/client";
import EditInviteModal from "./EditInviteModal";
import { assignPanelMember, deletePanelMember } from "../../services/api/interviews";
import { REQUEST_FAILED_EVENT } from "../../services/api/client";

global.IS_REACT_ACT_ENVIRONMENT = true;

jest.mock("../../services/api/interviews", () => ({ assignPanelMember: jest.fn(), deletePanelMember: jest.fn() }));
jest.mock("../../services/api/users", () => ({
  getUserDirectory: () => Promise.resolve([
    { user_id: "U1", user_name: "Alex Interviewer", user_email: "a@x.com", job_title: "CEO" },
    { user_id: "U2", user_name: "Sam Partner", user_email: "t@x.com", job_title: "Partner" },
  ]),
}));

const flush = () => act(async () => { await Promise.resolve(); await Promise.resolve(); });
const type = (input, value) => {
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
  act(() => { setter.call(input, value); input.dispatchEvent(new Event("input", { bubbles: true })); });
};

async function open(props) {
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  await act(async () => root.render(<EditInviteModal interview={{ id: 7, panel_id: 3, round_name: "L1 Interview" }} {...props} />));
  await flush();
  return { host, root };
}

const members = [{ id: 11, interviewer_id: "U1", interviewer_name: "Alex Interviewer", interviewer_email: "a@x.com" }];

test("adds a person to the round, so they get the invitation, and refreshes the list", async () => {
  assignPanelMember.mockResolvedValue({ id: 12 });
  const onChanged = jest.fn();
  const { host, root } = await open({ members, onChanged });
  type(host.querySelector("#edit-invite-search"), "sam");
  const options = [...host.querySelectorAll("li button")].filter((b) => b.textContent.includes("Add"));
  expect(options.map((b) => b.textContent)).toEqual(["Sam Partner (Partner)Add"]); // already invited is not offered
  await act(async () => options[0].click());
  expect(assignPanelMember).toHaveBeenCalledWith({ panelId: 3, interviewerId: "U2" });
  expect(onChanged).toHaveBeenCalled();
  expect(host.querySelector("[role=status]").textContent).toMatch(/Teams invitation is on its way/);
  act(() => root.unmount());
});

test("a refused change says why, through the one place that shows it inside the open dialog", async () => {
  deletePanelMember.mockRejectedValue(new Error("you may not edit this round"));
  const said = [];
  const listen = (event) => said.push(event.detail.message);
  window.addEventListener(REQUEST_FAILED_EVENT, listen);
  const { host, root } = await open({ members });
  const remove = [...host.querySelectorAll("button")].find((b) => b.textContent === "Remove");
  await act(async () => remove.click());
  window.removeEventListener(REQUEST_FAILED_EVENT, listen);
  expect(deletePanelMember).toHaveBeenCalledWith(11);
  expect(said).toEqual(["Not changed: you may not edit this round"]);
  act(() => root.unmount());
});
