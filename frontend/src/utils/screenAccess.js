// #742: what a page offers follows the rights its endpoints check, so nobody is shown a form or tab that fails.
import { hasPermission } from "./permissionsRoleTemplate";

/** CEO 2026-12-11: every employee can raise a help desk ticket (the endpoints check my-tasks view). */
export const canRaiseTickets = (has = hasPermission) => has("my-tasks", "view");

/** The standups dashboard is /admin/agent-standups (admin-settings view). */
export const canSeeStandups = (has = hasPermission) => has("admin-settings", "view");
