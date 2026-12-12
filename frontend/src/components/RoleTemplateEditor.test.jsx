// #759: saving an edited role template sends the whole permission list in one request, and a failed save stays open.
import { act } from "react";
import { createRoot } from "react-dom/client";
import RoleTemplateEditor from "./RoleTemplateEditor";
import { apiRequest } from "../services/api/client";

jest.mock("../services/api/client", () => ({ apiRequest: jest.fn() }));
jest.mock("../utils/geo", () => ({}));  // country-state-city is ESM; the ui barrel imports it
jest.mock("../utils/permissionsRoleTemplate", () => ({ hasPermission: () => true }));

const MODULES = [{ id: 1, name: "recruitment", resources: [
  { id: 11, name: "candidates" }, { id: 12, name: "jobs" },
] }];
const TEMPLATE = {
  id: 7, name: "Recruiter", description: "", specialization: "General", owner_role: null,
  permissions: [
    { resource_id: 11, resource_name: "candidates", can_view: true, can_create: true, can_edit: false, can_delete: false },
    { resource_id: 12, resource_name: "jobs", can_view: false, can_create: false, can_edit: false, can_delete: false },
  ],
};

const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 0)); });

beforeEach(() => {
  jest.resetAllMocks();
  apiRequest.mockImplementation(async (url, opts = {}) => {
    if (url.endsWith("/functions")) return { data: [] };
    if (opts.method === "GET") return { data: TEMPLATE };
    return { data: {} };
  });
});

const openEditor = async (onClose = jest.fn(), onSuccess = jest.fn()) => {
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  await act(async () => root.render(
    <RoleTemplateEditor mode="edit" templateId={7} onClose={onClose} onSuccess={onSuccess} modules={MODULES} />));
  await flush();
  return { host, root, onClose, onSuccess };
};

const save = async (host) => {
  const button = [...host.querySelectorAll("button")].find((b) => /Save Changes|Saving/.test(b.textContent));
  await act(async () => button.dispatchEvent(new MouseEvent("click", { bubbles: true })));
  await flush();
};

test("saving sends one PUT with every permission and no per-action calls", async () => {
  const { host, root, onSuccess } = await openEditor();
  await save(host);
  const puts = apiRequest.mock.calls.filter(([, o]) => o?.method === "PUT");
  expect(puts).toHaveLength(1);
  expect(JSON.parse(puts[0][1].body).permissions).toEqual([
    { resource_id: 11, can_view: true, can_create: true, can_edit: false, can_delete: false },
    { resource_id: 12, can_view: false, can_create: false, can_edit: false, can_delete: false },
  ]);
  expect(apiRequest.mock.calls.some(([url]) => /grant-permission|revoke-permission/.test(url))).toBe(false);
  expect(onSuccess).toHaveBeenCalled();
  act(() => root.unmount());
});

test("a failed save shows the error and stays open", async () => {
  const { host, root, onClose, onSuccess } = await openEditor();
  apiRequest.mockImplementation(async (url, opts = {}) => {
    if (url.endsWith("/functions")) return { data: [] };
    if (opts.method === "GET") return { data: TEMPLATE };
    throw new Error("Permission check failed");
  });
  await save(host);
  expect(host.textContent).toContain("Permission check failed");
  expect(onClose).not.toHaveBeenCalled();
  expect(onSuccess).not.toHaveBeenCalled();
  act(() => root.unmount());
});

test("a resource the screen does not know fails the save; it is not dropped", async () => {
  apiRequest.mockImplementation(async (url, opts = {}) => {
    if (url.endsWith("/functions")) return { data: [] };
    if (opts.method === "GET") return { data: { ...TEMPLATE, permissions: [{ ...TEMPLATE.permissions[0], resource_name: "ghost" }] } };
    return { data: {} };
  });
  const { host, root, onClose } = await openEditor();
  await save(host);
  expect(host.textContent).toContain('does not know the resource "ghost"');
  expect(apiRequest.mock.calls.some(([, o]) => o?.method === "PUT")).toBe(false);
  expect(onClose).not.toHaveBeenCalled();
  act(() => root.unmount());
});

// Enable All and the permission toggles change the form only: the page must not reload or close, and nothing is
// saved until Save is clicked.
test("Enable All and the toggles change the form without reloading the page or saving", async () => {
  const originalLocation = window.location;
  const reload = jest.fn();
  delete window.location;
  window.location = { ...originalLocation, reload };
  try {
    const { host, root, onClose, onSuccess } = await openEditor();
    const enableAll = [...host.querySelectorAll("button")].find((b) => b.textContent.trim() === "Enable All");
    await act(async () => enableAll.dispatchEvent(new MouseEvent("click", { bubbles: true })));
    await flush();
    const expand = host.querySelector("button.rounded-full");  // the module switch that opens the resource rows
    await act(async () => expand.dispatchEvent(new MouseEvent("click", { bubbles: true })));
    await flush();
    const toggle = [...host.querySelectorAll("button")].find((b) => b.title === "Delete");
    await act(async () => toggle.dispatchEvent(new MouseEvent("click", { bubbles: true })));
    await flush();

    expect(reload).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
    expect(onSuccess).not.toHaveBeenCalled();
    expect(apiRequest.mock.calls.some(([, o]) => o?.method === "PUT")).toBe(false);

    await save(host);
    const puts = apiRequest.mock.calls.filter(([, o]) => o?.method === "PUT");
    expect(puts).toHaveLength(1);
    expect(JSON.parse(puts[0][1].body).permissions).toEqual([
      { resource_id: 11, can_view: true, can_create: true, can_edit: true, can_delete: false },  // toggled off above
      { resource_id: 12, can_view: true, can_create: true, can_edit: true, can_delete: true },
    ]);
    expect(onSuccess).toHaveBeenCalled();
    act(() => root.unmount());
  } finally {
    window.location = originalLocation;
  }
});
