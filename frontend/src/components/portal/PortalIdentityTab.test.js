import { act } from "react";
import { createRoot } from "react-dom/client";
import PortalIdentityTab from "./PortalIdentityTab";
import { getPortalIdCard, savePortalIdCard, uploadPortalIdCard } from "../../services/api/candidatePortal";

jest.mock("../../services/api/candidatePortal", () => ({
  getPortalIdCard: jest.fn(),
  savePortalIdCard: jest.fn(),
  uploadPortalIdCard: jest.fn(),
}));
global.IS_REACT_ACT_ENVIRONMENT = true;

const setValue = (input, value) => {
  const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value").set;
  setter.call(input, value);
  input.dispatchEvent(new Event("input", { bubbles: true }));
};

const open = async () => {
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  await act(async () => root.render(<PortalIdentityTab token="T" />));
  return { host, root };
};

beforeEach(() => {
  getPortalIdCard.mockResolvedValue(null);
  savePortalIdCard.mockReset().mockResolvedValue({ status: "Success" });
  uploadPortalIdCard.mockReset().mockResolvedValue({ document_id: 41 });
});

test("uploads the card, then saves the number and the name as printed, linked to it", async () => {
  const { host, root } = await open();
  const form = host.querySelectorAll("form")[0];
  act(() => setValue(host.querySelector("#aadhar-number"), "2345 6789 0124"));
  act(() => setValue(host.querySelector("#aadhar-name"), "Ana Ruiz"));
  const file = new File(["x"], "aadhaar.jpg", { type: "image/jpeg" });
  const picker = host.querySelector("#aadhar-file");
  Object.defineProperty(picker, "files", { value: [file] });
  act(() => picker.dispatchEvent(new Event("change", { bubbles: true })));
  await act(async () => form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
  expect(uploadPortalIdCard).toHaveBeenCalledWith("T", "aadhar", file);
  expect(savePortalIdCard).toHaveBeenCalledWith("T", "aadhar", expect.objectContaining({
    aadhar: "234567890124", name_in_aadhar: "Ana Ruiz", document_id: 41, enrollment_number: "",
  }));
  expect(form.querySelector("[role=status]").textContent).toMatch(/^Saved\./);
  act(() => root.unmount());
});

test("refuses a number that is not an Aadhaar number, before sending anything", async () => {
  const { host, root } = await open();
  const form = host.querySelectorAll("form")[0];
  act(() => setValue(host.querySelector("#aadhar-number"), "12345"));
  act(() => setValue(host.querySelector("#aadhar-name"), "Ana Ruiz"));
  await act(async () => form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
  expect(form.querySelector("[role=alert]").textContent).toMatch(/12 digits/);
  expect(savePortalIdCard).not.toHaveBeenCalled();
  act(() => root.unmount());
});
