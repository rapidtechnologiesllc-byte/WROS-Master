import { useCallback, useEffect, useRef, useState } from "react";
import { Select } from "antd";
import { getCandidatePage } from "../services/api/candidates";

// Pick one candidate by typing: names, emails, phones, job titles and IDs are searched on the server (#650),
// so the browser never loads every candidate. `stage` narrows to open hiring pipelines at those stages.
// onChange(candidateId, row) gives the list row (candidate_id, candidate_name, candidate_email, status, ...).
export default function CandidatePicker({ value, onChange, stage = "", placeholder = "Type a name or email", disabled }) {
  const [options, setOptions] = useState([]);
  const [rows, setRows] = useState({});
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const timer = useRef(null);
  const latest = useRef(0);

  const search = useCallback((q) => {
    clearTimeout(timer.current);
    timer.current = setTimeout(async () => {
      const ticket = ++latest.current;
      setLoading(true);
      setError("");
      try {
        const res = await getCandidatePage({ q, pageSize: 20, stage });
        if (ticket !== latest.current) return;
        setRows((prev) => ({ ...prev, ...Object.fromEntries(res.candidates.map((c) => [String(c.candidate_id), c])) }));
        setOptions(res.candidates.map((c) => ({
          value: String(c.candidate_id),
          label: `${c.candidate_name}${c.candidate_email ? ` (${c.candidate_email})` : ""}`,
        })));
      } catch (err) {
        if (ticket !== latest.current) return;
        console.error("[CandidatePicker] search failed:", err);
        setError(err.message || "Search failed");
        setOptions([]);
      } finally {
        if (ticket === latest.current) setLoading(false);
      }
    }, 250);
  }, [stage]);

  useEffect(() => {
    search("");
    return () => clearTimeout(timer.current);
  }, [search]);

  return (
    <div>
      <Select
        showSearch
        filterOption={false}
        onSearch={search}
        value={value || undefined}
        onChange={(id) => onChange?.(id, rows[String(id)])}
        options={options}
        loading={loading}
        disabled={disabled}
        placeholder={placeholder}
        notFoundContent={loading ? "Searching..." : "No matching candidates"}
        style={{ width: "100%" }}
        data-testid="candidate-picker"
      />
      {error && <div className="mt-1 text-xs text-rose-700">Could not search candidates: {error}</div>}
    </div>
  );
}
