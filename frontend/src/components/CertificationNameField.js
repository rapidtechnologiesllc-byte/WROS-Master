// A certification name picked from the catalogue (#667): as you type, the catalogue's certifications whose words
// start with what you typed ("guidewire", "gw assoc"), with how many candidates hold each. Picking one links the row
// to that record; typing a name that is not listed is checked by the server ("Did you mean ...?").
import { useEffect, useState } from "react";
import { Input } from "./ui";
import { searchCertificationOptions } from "../services/api/candidates";

export default function CertificationNameField({ label = "Certification Name", name, certificationId, onChange }) {
  const [results, setResults] = useState([]);
  const [error, setError] = useState("");
  const [open, setOpen] = useState(false);

  useEffect(() => {
    if (!open || certificationId || !String(name || "").trim()) return undefined;
    let live = true;
    const timer = setTimeout(() => {
      searchCertificationOptions(name)
        .then((rows) => { if (live) { setResults(rows); setError(""); } })
        .catch((err) => { if (live) setError(`Could not search certifications: ${err.message}`); });
    }, 250);
    return () => { live = false; clearTimeout(timer); };
  }, [name, open, certificationId]);

  const pick = (option) => {
    onChange({ name: option.name, certification_id: option.id, organization: option.issuer || "" });
    setOpen(false);
  };

  return (
    <div className="space-y-1">
      <Input label={label} value={name || ""}
             onChange={(v) => { onChange({ name: v, certification_id: null }); setOpen(true); }} />
      {certificationId ? (
        <div className="text-xs text-emerald-700">From the certification list</div>
      ) : null}
      {error ? <div className="text-xs text-rose-700">{error}</div> : null}
      {open && !certificationId && String(name || "").trim() ? (
        <div className="max-h-56 overflow-y-auto rounded-lg border bg-white">
          {results.length === 0 ? (
            <div className="p-2 text-xs text-gray-500">
              Not in the certification list. It is added when saved, unless it is close to one already listed.
            </div>
          ) : results.map((option) => (
            <button key={option.id} type="button" onClick={() => pick(option)}
                    className="block w-full px-3 py-1.5 text-left text-sm hover:bg-bx-light">
              {option.name}
              <span className="ml-1 text-xs text-gray-500">
                {[option.issuer, `${option.candidates} candidate${option.candidates === 1 ? "" : "s"}`].filter(Boolean).join(" · ")}
              </span>
            </button>
          ))}
        </div>
      ) : null}
    </div>
  );
}
