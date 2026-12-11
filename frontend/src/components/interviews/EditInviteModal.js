import { useEffect, useMemo, useState } from "react";
import { X } from "lucide-react";
import { assignPanelMember, deletePanelMember } from "../../services/api/interviews";
import { getUserDirectory } from "../../services/api/users";
import { showError } from "../../services/api/client";

// #704 (CEO 2026-12-10): "I don't see edit invite to add a new recipient". The people on an interview's invitation are
// the round's interviewers (plus the candidate). Adding or removing one here updates the round's upcoming Teams
// meetings: Exchange invites whoever is added and sends a cancellation to whoever is removed.
export default function EditInviteModal({ interview, members = [], onClose, onChanged }) {
  const [directory, setDirectory] = useState([]);
  const [search, setSearch] = useState("");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");

  useEffect(() => {
    let alive = true;
    getUserDirectory()
      .then((users) => { if (alive) setDirectory(Array.isArray(users) ? users : []); })
      .catch((err) => {
        console.error("[EditInvite] people not loaded", err);
        if (alive) showError(`The list of people could not be loaded: ${err.message}`);
      });
    return () => { alive = false; };
  }, []);

  const onInvite = new Set(members.map((m) => String(m.interviewer_id)));
  const matches = useMemo(() => {
    const term = search.trim().toLowerCase();
    if (!term) return [];
    return directory
      .filter((u) => u?.user_id && !onInvite.has(String(u.user_id)))
      .filter((u) => `${u.user_name || ""} ${u.user_email || ""} ${u.job_title || ""}`.toLowerCase().includes(term))
      .slice(0, 8);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [search, directory, members]);

  const run = async (work, done) => {
    setBusy(true);
    setNote("");
    try {
      await work();
      setNote(done);
      await onChanged?.();
    } catch (err) {
      console.error("[EditInvite] not changed", err);
      showError(`Not changed: ${err.message}`); // shown at the top of this dialog, once (#706)
    } finally {
      setBusy(false);
    }
  };

  const add = (user) => run(async () => {
    await assignPanelMember({ panelId: interview.panel_id, interviewerId: user.user_id });
    setSearch("");
  }, `${user.user_name || "They"} added. The Teams invitation is on its way to them.`);

  const remove = (member) => run(
    () => deletePanelMember(member.id),
    `${member.interviewer_name || "They"} removed. Microsoft sends them a cancellation.`,
  );

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" role="dialog" aria-modal="true"
      aria-label="Edit invite">
      <div className="w-full max-w-lg rounded-2xl bg-white shadow-xl">
        <div className="flex items-center justify-between border-b px-6 py-4">
          <div>
            <h3 className="text-lg font-semibold text-gray-900">Edit invite</h3>
            <p className="text-sm text-gray-500">{interview?.panel_round_name || interview?.round_name || "Interview"}:
              the candidate and these people are invited.</p>
          </div>
          <button type="button" onClick={onClose} aria-label="Close" className="rounded p-1 text-gray-500 hover:bg-gray-100">
            <X className="h-5 w-5" />
          </button>
        </div>

        <div className="space-y-4 px-6 py-5">
          <ul className="space-y-2">
            {members.length === 0 ? <li className="text-sm text-gray-500">No interviewers on this round yet.</li> : null}
            {members.map((m) => (
              <li key={m.id} className="flex items-center justify-between rounded-xl border border-gray-200 px-3 py-2">
                <span className="text-sm text-gray-800">
                  {m.interviewer_name}
                  <span className="ml-2 text-xs text-gray-500">{m.interviewer_email}</span>
                </span>
                <button type="button" disabled={busy} onClick={() => remove(m)}
                  className="text-sm font-medium text-red-600 hover:text-red-800 disabled:opacity-50">Remove</button>
              </li>
            ))}
          </ul>

          <div>
            <label htmlFor="edit-invite-search" className="mb-1 block text-sm font-medium text-gray-700">Add a person</label>
            <input id="edit-invite-search" type="text" value={search} disabled={busy}
              onChange={(e) => setSearch(e.target.value)} placeholder="Search by name, email or title"
              className="w-full rounded-xl border border-gray-300 px-3 py-2 text-sm focus:border-blue-500 focus:outline-none" />
            {matches.length > 0 ? (
              <ul className="mt-2 max-h-56 overflow-auto rounded-xl border border-gray-200">
                {matches.map((u) => (
                  <li key={u.user_id}>
                    <button type="button" disabled={busy} onClick={() => add(u)}
                      className="flex w-full items-center justify-between px-3 py-2 text-left text-sm hover:bg-blue-50">
                      <span>{u.user_name}{u.job_title ? ` (${u.job_title})` : ""}</span>
                      <span className="text-xs font-medium text-blue-700">Add</span>
                    </button>
                  </li>
                ))}
              </ul>
            ) : null}
          </div>

          {note ? (
            <div role="status" className="rounded-xl border border-green-200 bg-green-50 px-3 py-2 text-sm text-green-700">
              {note}
            </div>
          ) : null}
        </div>

        <div className="flex justify-end border-t px-6 py-4">
          <button type="button" onClick={onClose} disabled={busy}
            className="rounded-xl border border-gray-300 px-4 py-2 text-sm font-medium text-gray-700 hover:bg-gray-50">Done</button>
        </div>
      </div>
    </div>
  );
}
