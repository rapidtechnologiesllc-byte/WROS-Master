import { canRaiseTickets, canSeeStandups } from "./screenAccess";

const rights = (...granted) => (resource, action) => granted.includes(`${resource}:${action}`);

test("the help desk form needs both ticket-routing view and create", () => {
  expect(canRaiseTickets(rights())).toBe(false);
  expect(canRaiseTickets(rights("ticket-routing:view"))).toBe(false);
  expect(canRaiseTickets(rights("ticket-routing:view", "ticket-routing:create"))).toBe(true);
});

test("the standups tab needs admin-settings view", () => {
  expect(canSeeStandups(rights("agents:view"))).toBe(false);
  expect(canSeeStandups(rights("admin-settings:view"))).toBe(true);
});
