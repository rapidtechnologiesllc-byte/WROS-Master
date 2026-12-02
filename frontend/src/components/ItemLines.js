// Item lines for an equipment request: one row per item (type, quantity, specification, price). Each row
// becomes its own task under the request, for IT.
import { Input, Select } from "./ui";

export const ITEM_TYPES = ["Laptop", "Monitor", "Docking station", "Keyboard / mouse", "Webcam", "Headset", "Phone", "Other"];
const EMPTY_LINE = { item: "", qty: 1, spec: "", price: "" };

export default function ItemLines({ label, value, onChange }) {
  const lines = Array.isArray(value) && value.length ? value : [{ ...EMPTY_LINE }];
  const update = (index, patch) => onChange(lines.map((line, i) => (i === index ? { ...line, ...patch } : line)));
  const remove = (index) => onChange(lines.filter((_, i) => i !== index));

  return (
    <div className="space-y-2">
      <div className="text-xs font-semibold text-gray-700">{label}</div>
      {lines.map((line, index) => (
        <div key={index} className="grid grid-cols-1 gap-2 rounded-lg border border-gray-200 p-3 sm:grid-cols-12">
          <div className="sm:col-span-3">
            <Select label={`Item ${index + 1}`} value={line.item} onChange={(v) => update(index, { item: v })}
              options={[{ value: "", label: "Select..." }, ...ITEM_TYPES.map((t) => ({ value: t, label: t }))]} />
          </div>
          <div className="sm:col-span-1">
            <Input label="Qty" type="number" value={line.qty} onChange={(v) => update(index, { qty: v })} />
          </div>
          <div className="sm:col-span-6">
            <label className="block">
              <div className="mb-1 text-xs font-semibold text-gray-700">Specification (screen size, RAM, storage, OS, software, colour)</div>
              <textarea className="w-full rounded-xl border border-bx-border bg-white px-3 py-2 text-sm outline-none focus:border-bx-orange"
                rows={2} value={line.spec} onChange={(e) => update(index, { spec: e.target.value })} />
            </label>
          </div>
          <div className="sm:col-span-2">
            <Input label="Price (USD)" value={line.price} onChange={(v) => update(index, { price: v })} />
          </div>
          {lines.length > 1 ? (
            <div className="sm:col-span-12">
              <button type="button" className="text-xs text-gray-500 underline" onClick={() => remove(index)}>Remove item</button>
            </div>
          ) : null}
        </div>
      ))}
      <button type="button" className="text-xs font-semibold text-bx-orange hover:underline"
        onClick={() => onChange([...lines, { ...EMPTY_LINE }])}>+ Add another item</button>
    </div>
  );
}
