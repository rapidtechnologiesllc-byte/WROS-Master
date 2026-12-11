// #709 (CEO 2026-12-10): before an L1 the candidate's identity is checked -- the Aadhaar and PAN, as printed on the
// cards, against the profile's name and date of birth. The candidate gives them here, from the link Thunder emails
// ("One step before your technical interview"): the number, the name as printed, and a photo or PDF of each card.
import { useEffect, useState } from "react";
import { getPortalIdCard, savePortalIdCard, uploadPortalIdCard } from "../../services/api/candidatePortal";

const CARDS = {
  aadhar: {
    title: "Aadhaar card",
    numberLabel: "Aadhaar number (12 digits)",
    numberKey: "aadhar",
    nameKey: "name_in_aadhar",
    check: (value) => (/^[2-9]\d{11}$/.test(value) ? "" : "An Aadhaar number has 12 digits and starts with 2 to 9."),
    normalize: (value) => value.replace(/\s/g, ""),
  },
  pan: {
    title: "PAN card",
    numberLabel: "PAN (10 characters, e.g. ABCPR1234K)",
    numberKey: "pan",
    nameKey: "name_in_pan",
    check: (value) => (/^[A-Z]{5}\d{4}[A-Z]$/.test(value) ? "" : "A PAN has 5 letters, 4 digits and a letter."),
    normalize: (value) => value.replace(/\s/g, "").toUpperCase(),
  },
};

function IdCardForm({ token, kind }) {
  const card = CARDS[kind];
  const [number, setNumber] = useState("");
  const [name, setName] = useState("");
  const [fatherName, setFatherName] = useState("");
  const [file, setFile] = useState(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");

  useEffect(() => {
    let alive = true;
    getPortalIdCard(token, kind)
      .then((existing) => {
        if (!alive || !existing) return;
        setNumber(existing[card.numberKey] || "");
        setName(existing[card.nameKey] || "");
        setFatherName(existing.father_name_in_pan || "");
        setSaved(Boolean(existing[card.numberKey]));
      })
      .catch((err) => alive && setError(`Your saved details could not be loaded: ${err.message}`));
    return () => {
      alive = false;
    };
  }, [token, kind, card.numberKey, card.nameKey]);

  const save = async (event) => {
    event.preventDefault();
    const value = card.normalize(number);
    const problem = card.check(value) || (!name.trim() ? "Enter the name exactly as printed on the card." : "")
      || (!file && !saved ? "Add a photo or PDF of the card." : "");
    if (problem) {
      setError(problem);
      setNote("");
      return;
    }
    setBusy(true);
    setError("");
    setNote("");
    try {
      const uploaded = file ? await uploadPortalIdCard(token, kind, file) : null;
      const details = {
        [card.numberKey]: value,
        [card.nameKey]: name.trim(),
        submitted_at: new Date().toISOString().slice(0, 10),
        document_id: uploaded?.document_id ?? null,
        ...(kind === "aadhar"
          ? { enrollment_number: "", aadhar_is_submitted: true }
          : { father_name_in_pan: fatherName.trim(), pan_is_submitted: true }),
      };
      await savePortalIdCard(token, kind, details);
      setSaved(true);
      setFile(null);
      setNote("Saved. We check it against your profile and let your recruiter know.");
    } catch (err) {
      setError(`Not saved: ${err.message}`);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={save} className="space-y-3 rounded-xl border border-gray-200 bg-white p-4">
      <div className="flex items-center justify-between">
        <h3 className="text-sm font-bold text-bx-navy">{card.title}</h3>
        {saved ? <span className="text-xs font-semibold text-green-700">Provided</span> : null}
      </div>
      {error ? (
        <div role="alert" className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-800">
          {error}
        </div>
      ) : null}
      {note ? (
        <div role="status" className="rounded-lg border border-green-200 bg-green-50 px-3 py-2 text-sm text-green-800">
          {note}
        </div>
      ) : null}
      <label className="block text-xs font-semibold text-gray-700">
        {card.numberLabel}
        <input
          id={`${kind}-number`}
          className="mt-1 w-full rounded-lg border border-gray-300 px-3 py-2 text-sm"
          value={number}
          onChange={(e) => setNumber(e.target.value)}
          autoComplete="off"
        />
      </label>
      <label className="block text-xs font-semibold text-gray-700">
        Name exactly as printed on the card
        <input
          id={`${kind}-name`}
          className="mt-1 w-full rounded-lg border border-gray-300 px-3 py-2 text-sm"
          value={name}
          onChange={(e) => setName(e.target.value)}
        />
      </label>
      {kind === "pan" ? (
        <label className="block text-xs font-semibold text-gray-700">
          Father&apos;s name as printed on the card
          <input
            id="pan-father"
            className="mt-1 w-full rounded-lg border border-gray-300 px-3 py-2 text-sm"
            value={fatherName}
            onChange={(e) => setFatherName(e.target.value)}
          />
        </label>
      ) : null}
      <label className="block text-xs font-semibold text-gray-700">
        {saved ? "Replace the card copy (optional)" : "Photo or PDF of the card"}
        <input
          id={`${kind}-file`}
          type="file"
          accept=".pdf,.jpg,.jpeg,.png"
          className="mt-1 block w-full text-sm"
          onChange={(e) => setFile(e.target.files?.[0] || null)}
        />
      </label>
      <button
        type="submit"
        disabled={busy}
        className="w-full rounded-lg bg-bx-orange px-4 py-2 text-sm font-semibold text-white disabled:opacity-60"
      >
        {busy ? "Saving…" : "Save"}
      </button>
    </form>
  );
}

export default function PortalIdentityTab({ token }) {
  return (
    <div className="space-y-4">
      <div className="rounded-xl border border-gray-200 bg-white p-4 text-sm text-gray-700">
        Before your technical interview we confirm your identity. Give your Aadhaar and PAN exactly as printed on the
        cards, with a clear photo or PDF of each. They are seen only by our HR team.
      </div>
      <IdCardForm token={token} kind="aadhar" />
      <IdCardForm token={token} kind="pan" />
    </div>
  );
}
