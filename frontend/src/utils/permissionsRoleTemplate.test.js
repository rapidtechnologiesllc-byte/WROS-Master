import { hasAllPermissions, hasAnyPermission, hasPermission } from "./permissionsRoleTemplate";

beforeEach(() => localStorage.clear());

test("no stored permissions grants nothing", () => {
  expect(hasPermission("candidates", "view")).toBe(false);
  expect(hasPermission("", "view")).toBe(false);
});

test("role template permissions are read per action", () => {
  localStorage.setItem("hrms_permissions", JSON.stringify({ candidates: { can_view: true, can_edit: false } }));
  expect(hasPermission("candidates", "view")).toBe(true);
  expect(hasPermission("candidates", "edit")).toBe(false);
  expect(hasPermission("invoices", "view")).toBe(false);
  expect(hasPermission("candidates", "approve")).toBe(false);
});

test("legacy list permissions: exact, action and module wildcard", () => {
  localStorage.setItem("hrms_permissions", JSON.stringify(["jobs.view", "clients.*"]));
  expect(hasPermission("jobs", "view")).toBe(true);
  expect(hasPermission("jobs", "edit")).toBe(false);
  expect(hasPermission("clients", "delete")).toBe(true);
});

test("unreadable storage grants nothing", () => {
  localStorage.setItem("hrms_permissions", "{not json");
  jest.spyOn(console, "error").mockImplementation(() => {});
  expect(hasPermission("jobs", "view")).toBe(false);
});

test("any / all of a list", () => {
  localStorage.setItem("hrms_permissions", JSON.stringify(["jobs.view"]));
  expect(hasAnyPermission(["jobs.view", "clients.view"])).toBe(true);
  expect(hasAllPermissions(["jobs.view", "clients.view"])).toBe(false);
});
