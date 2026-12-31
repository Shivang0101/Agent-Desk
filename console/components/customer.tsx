import type { Row } from "@/lib/api";

export const STAGE: Record<string, string> = { lead: "lead", customer: "customer", past: "past customer" };

/** The fields of a customer, for a new one and for a change. */
export const customerFields = (c: Row | null, people: Row[]): any[] => [
  { name: "name", label: "Name", value: c?.name, max: 120 },
  { name: "company", label: "Company", value: c?.company ?? "", optional: true, max: 120 },
  { name: "email", label: "Mail", value: c?.email ?? "", optional: true, max: 200 },
  { name: "phone", label: "Phone", value: c?.phone ?? "", optional: true, max: 40 },
  { name: "stage", label: "Where we stand", value: c?.stage ?? "customer", options: Object.entries(STAGE) },
  { name: "owner_id", label: "Who looks after them", value: c?.owner_id ?? "", optional: true, options: [["", "Nobody yet"], ...people.map((m) => [m.id, m.display_name])] },
  { name: "notes", label: "Notes", type: "textarea", value: c?.notes ?? "", optional: true, max: 4000, hint: "Agents and all colleagues read this. No passwords and no card numbers." },
];

/** An empty field of the form is left out of what it gives. Here empty means: take it away. */
export const customerValues = (v: Row): Row => ({ company: "", email: "", phone: "", notes: "", ...v, owner_id: v.owner_id || null });
