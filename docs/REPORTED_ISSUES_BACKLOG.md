# Reported Issues Backlog

Tracked issues for the HRMS. The GitHub issues are the source of truth; this file lists them so they stay in git.
The HRMS "Reported issues" log could not be used: production sign-in is not available to the tooling in this session.

Status is as of 2026-12-07. Update this file when an issue changes state.

| # | Title | Type | Status |
|---|---|---|---|
| [#610](https://github.com/rapidtechnologiesllc-byte/WROS-Master/issues/610) | HubSpot pipeline integration: live deal data replaces stage-probability map | Feature | Open, waiting for the HubSpot API key |
| [#611](https://github.com/rapidtechnologiesllc-byte/WROS-Master/issues/611) | Message queue monitor shows "N/A..." when a message has no ID | Bug | Open |
| [#612](https://github.com/rapidtechnologiesllc-byte/WROS-Master/issues/612) | Candidate History tab has no "Candidate Added" filter | Bug | Open |
| [#613](https://github.com/rapidtechnologiesllc-byte/WROS-Master/issues/613) | Review findings still open (import overwrites phone, email collisions, unread count, create_task commits) | Bug | Open, re-verify each item |
| [#614](https://github.com/rapidtechnologiesllc-byte/WROS-Master/issues/614) | Menu resources with no page: build or retire each | Bug | Open |
| [#615](https://github.com/rapidtechnologiesllc-byte/WROS-Master/issues/615) | Production server housekeeping (queue worker unit, log rotation, old builds, old Azure secrets) | Ops | Open, needs sudo / Azure access |
| [#616](https://github.com/rapidtechnologiesllc-byte/WROS-Master/issues/616) | Decisions: 4 jobs in pending_approval; rejection email UX | Decision | Open, waiting on CEO |

## Not yet filed

- **Deactivated user has no Reactivate action** (Users & Access Control, HIGH). Once a user is deactivated, the user row offers no way to reactivate the account. Code search found no user deactivate/reactivate path in the frontend or users API, so confirm on the live screen before fixing. File as a GitHub issue when approved.
