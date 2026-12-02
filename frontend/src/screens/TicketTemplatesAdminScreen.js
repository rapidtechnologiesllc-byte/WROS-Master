// Ticket templates (CEO 2026-12-02): the forms the ticket system raises (onboarding, offboarding, timesheet issues and
// so on). An administrator edits a template's name, impact, urgency, title and whether it can be raised. Its checklist
// and fields come with the template and are shown as a count.
import { useCallback, useEffect, useMemo, useState } from "react";
import { Card, Button, Input } from "../components/ui";
import { listAdminTicketTemplates, updateTicketTemplate } from "../services/api/tickets";

const IMPACTS = [
  ["INDIVIDUAL", "Individual"],
  ["DEPARTMENT", "Department"],
  ["MULTIPLE_DEPARTMENTS", "Multiple departments"],
  ["ORG_WIDE", "Organisation-wide"],
];
const URGENCIES = [
  ["LOW", "Low"],
  ["MODERATE", "Moderate"],
  ["CRITICAL", "Critical"],
];

export default function TicketTemplatesAdminScreen() {
  const [templates, setTemplates] = useState(null);
  const [selectedId, setSelectedId] = useState(null);
  const [draft, setDraft] = useState(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    try {
      const list = await listAdminTicketTemplates();
      setTemplates(list || []);
      setError("");
    } catch (err) {
      setError(err.message || "Could not load the ticket templates.");
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const selected = useMemo(
    () => (templates || []).find((t) => t.id === selectedId) || null,
    [templates, selectedId],
  );

  // a fresh copy of the editable fields whenever a different template is picked
  useEffect(() => {
    if (!selected) {
      setDraft(null);
      return;
    }
    setDraft({
      name: selected.name,
      impact: selected.impact,
      urgency: selected.urgency,
      title_template: selected.title_template,
      is_active: selected.is_active,
    });
  }, [selected]);

  const changed = Boolean(selected && draft && (
    draft.name !== selected.name || draft.impact !== selected.impact || draft.urgency !== selected.urgency
    || draft.title_template !== selected.title_template || draft.is_active !== selected.is_active
  ));

  const save = async () => {
    if (!selected || !draft) return;
    if (!draft.name.trim()) {
      setError("A template needs a name.");
      return;
    }
    setSaving(true);
    setError("");
    setNotice("");
    try {
      const updated = await updateTicketTemplate(selected.id, { ...draft, name: draft.name.trim() });
      setTemplates((current) => (current || []).map((t) => (t.id === updated.id ? updated : t)));
      setNotice("Saved. New tickets use the template as it is now.");
    } catch (err) {
      setError(err.message || "Could not save the template.");
    } finally {
      setSaving(false);
    }
  };

  const grouped = useMemo(() => {
    const groups = {};
    (templates || []).forEach((t) => {
      const key = t.group_name || "Other";
      groups[key] = groups[key] || [];
      groups[key].push(t);
    });
    return Object.entries(groups);
  }, [templates]);

  return (
    <div className="p-6 max-w-6xl mx-auto space-y-6">
      <div>
        <h1 className="text-xl font-semibold text-bx-navy">Ticket templates</h1>
        <p className="text-sm text-gray-600">Edit how each ticket is named, how urgent it is, and whether it can be raised.</p>
      </div>

      {error ? <div className="text-sm text-rose-700">{error}</div> : null}

      <div className="grid gap-6 md:grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)]">
        <Card>
          {templates === null ? (
            <p className="text-sm text-gray-500">Loading...</p>
          ) : templates.length === 0 ? (
            <p className="text-sm text-gray-500">No ticket templates yet.</p>
          ) : (
            <div className="space-y-4">
              {grouped.map(([group, items]) => (
                <div key={group}>
                  <div className="text-xs font-semibold uppercase text-gray-500 mb-1">{group}</div>
                  <ul className="divide-y">
                    {items.map((t) => (
                      <li key={t.id}>
                        <button
                          type="button"
                          onClick={() => { setSelectedId(t.id); setNotice(""); }}
                          className={`w-full text-left px-2 py-2 text-sm ${t.id === selectedId ? "bg-bx-light font-semibold" : "hover:bg-gray-50"}`}
                        >
                          {t.name}
                          {!t.is_active ? <span className="ml-2 text-xs text-gray-500">(not raised)</span> : null}
                        </button>
                      </li>
                    ))}
                  </ul>
                </div>
              ))}
            </div>
          )}
        </Card>

        <Card>
          {!selected || !draft ? (
            <p className="text-sm text-gray-500">Pick a template to edit it.</p>
          ) : (
            <div className="space-y-4">
              <div className="text-xs text-gray-500">Code {selected.code} · Category {selected.category}</div>
              <Input label="Name" value={draft.name} onChange={(v) => setDraft({ ...draft, name: v })} />
              <div className="grid grid-cols-2 gap-3">
                <label className="block text-sm">
                  <div className="mb-1 font-semibold text-gray-700">Impact</div>
                  <select className="w-full border rounded-bx px-2 py-2" value={draft.impact}
                    onChange={(e) => setDraft({ ...draft, impact: e.target.value })}>
                    {IMPACTS.map(([v, label]) => <option key={v} value={v}>{label}</option>)}
                  </select>
                </label>
                <label className="block text-sm">
                  <div className="mb-1 font-semibold text-gray-700">Urgency</div>
                  <select className="w-full border rounded-bx px-2 py-2" value={draft.urgency}
                    onChange={(e) => setDraft({ ...draft, urgency: e.target.value })}>
                    {URGENCIES.map(([v, label]) => <option key={v} value={v}>{label}</option>)}
                  </select>
                </label>
              </div>
              <Input label="Title" value={draft.title_template} onChange={(v) => setDraft({ ...draft, title_template: v })} />
              <label className="flex items-center gap-2 text-sm">
                <input type="checkbox" checked={draft.is_active}
                  onChange={(e) => setDraft({ ...draft, is_active: e.target.checked })} />
                Can be raised
              </label>
              <div className="text-xs text-gray-500">
                {(selected.checklist || []).length} checklist step(s) and {(selected.fields || []).length} field(s) come with the template.
              </div>
              <div className="flex items-center gap-3">
                <Button onClick={save} disabled={!changed || saving}>{saving ? "Saving..." : "Save template"}</Button>
                {notice ? <span className="text-sm text-emerald-700">{notice}</span> : null}
              </div>
            </div>
          )}
        </Card>
      </div>
    </div>
  );
}
