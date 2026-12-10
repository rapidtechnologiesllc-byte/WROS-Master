// Calendar periods for report filters (#643): this and last month, this and last quarter, as YYYY-MM-DD
const iso = (d) =>
  `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;

const span = (label, startYear, startMonth, months) => ({
  label,
  from: iso(new Date(startYear, startMonth, 1)),
  to: iso(new Date(startYear, startMonth + months, 0)), // day 0 = the last day of the month before
});

export const periodShortcuts = (today) => {
  const y = today.getFullYear();
  const m = today.getMonth();
  const q = m - (m % 3);
  return [
    span("This month", y, m, 1),
    span("Last month", y, m - 1, 1),
    span("This quarter", y, q, 3),
    span("Last quarter", y, q - 3, 3),
  ];
};
