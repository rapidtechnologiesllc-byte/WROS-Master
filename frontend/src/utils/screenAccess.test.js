import { canRaiseTickets, canSeeStandups } from "./screenAccess";

const rights = (...granted) => (resource, action) => granted.includes(`${resource}:${action}`);

test("every employee can raise a help desk ticket", () => {
  expect(canRaiseTickets(rights())).toBe(false);
  expect(canRaiseTickets(rights("my-tasks:view"))).toBe(true);
});

test("the standups tab needs admin-settings view", () => {
  expect(canSeeStandups(rights("agents:view"))).toBe(false);
  expect(canSeeStandups(rights("admin-settings:view"))).toBe(true);
});
