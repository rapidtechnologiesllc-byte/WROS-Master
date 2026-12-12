// #742: what a page offers follows the rights its endpoints check, so nobody is shown a form or tab that fails.
import { hasPermission } from "./permissionsRoleTemplate";

/** The help desk form loads categories and templates (ticket-routing view) and creates the ticket (create). */
export const canRaiseTickets = (has = hasPermission) => has("ticket-routing", "view") && has("ticket-routing", "create");

/** The standups dashboard is /admin/agent-standups (admin-settings view). */
export const canSeeStandups = (has = hasPermission) => has("admin-settings", "view");
