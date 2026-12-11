// Licenses & professional designations rows (#668): Surplus Lines Broker, Property & Casualty (20 states), CPCU (in
// progress), FINRA Series 6 & 63 (previously held). The kinds and statuses come from the backend.
import { useEffect, useState } from "react";
import { Button, Input, Select } from "./ui";
import { getLicenseOptions } from "../services/api/candidates";

export const EMPTY_LICENSE_ROW = {
  kind: "LICENSE", name: "", issuer: "", regions: "", status: "ACTIVE", license_number: "", issue_date: "", expiry_date: "",
};

// the row as the API takes it: blanks are null
export function licensePayload(row) {
  const text = (v) => (String(v || "").trim() ? String(v).trim() : null);
  return {
    kind: row.kind, name: String(row.name || "").trim(), issuer: text(row.issuer), regions: text(row.regions),
    status: row.status, license_number: text(row.license_number), issue_date: row.issue_date || null,
    expiry_date: row.expiry_date || null,
  };
}

export default function LicensesEditor({ rows, onChange }) {
  const [options, setOptions] = useState({ kinds: [], statuses: [] });
  const [error, setError] = useState("");

  useEffect(() => {
    getLicenseOptions()
      .then((data) => setOptions({ kinds: data?.kinds || [], statuses: data?.statuses || [] }))
      .catch((err) => setError(`Could not load the license choices: ${err.message}`));
  }, []);

  const setField = (idx, field) => (value) => onChange(rows.map((r, i) => (i === idx ? { ...r, [field]: value } : r)));

  return (
    <div className="space-y-3">
      {error ? <div className="text-xs text-rose-700">{error}</div> : null}
      {rows.map((row, idx) => (
        <div key={`license-${idx}`} className="grid gap-2 rounded-lg border border-gray-200 bg-white p-3 md:grid-cols-2">
          <Select label="Type" value={row.kind} onChange={setField(idx, "kind")} options={options.kinds} />
          <Input label="Name" value={row.name} onChange={setField(idx, "name")} />
          <Input label="Issuing Body" value={row.issuer} onChange={setField(idx, "issuer")} />
          <Input label="States / Regions" value={row.regions} onChange={setField(idx, "regions")} />
          <Select label="Status" value={row.status} onChange={setField(idx, "status")} options={options.statuses} />
          <Input label="License Number" value={row.license_number} onChange={setField(idx, "license_number")} />
          <Input label="Issue Date" type="date" value={row.issue_date} onChange={setField(idx, "issue_date")} />
          <Input label="Expiry Date" type="date" value={row.expiry_date} onChange={setField(idx, "expiry_date")} />
          <div className="flex items-end justify-end md:col-span-2">
            <Button variant="danger" onClick={() => onChange(rows.filter((_, i) => i !== idx))}>Remove Row</Button>
          </div>
        </div>
      ))}
      <Button variant="secondary" onClick={() => onChange([...rows, { ...EMPTY_LICENSE_ROW }])}>
        Add License or Designation
      </Button>
    </div>
  );
}
