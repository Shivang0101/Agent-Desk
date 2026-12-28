import { useEffect, useState } from "react";

// What someone was typing survives a sign-in that ran out. Sign-ins last an hour, and the page notices when it
// asks for news, so without this a long text could vanish in the middle of a sentence.
// Anything that wants this has a data-draft name around its fields. Passwords and keys are never kept.

type Field = HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement;
type Drafts = Record<string, Record<string, string>>;
const KEY = () => `draft.${location.pathname}`;

const kept = new Map<string, unknown>(); // what useKept holds now

/** useState for what is open on a page, such as a form. It is the same again after a sign-in. */
export function useKept<T>(name: string, start: T): [T, (v: T) => void] {
  const [value, setValue] = useState(start);
  useEffect(() => {
    const saved = sessionStorage.getItem(`kept.${location.pathname}.${name}`);
    sessionStorage.removeItem(`kept.${location.pathname}.${name}`);
    if (saved) setValue(JSON.parse(saved));
    return () => void kept.delete(name);
  }, [name]);
  useEffect(() => void kept.set(name, value), [name, value]);
  return [value, setValue];
}

/** Called just before leaving for the sign-in page. */
export function keepDraft(): void {
  for (const [name, value] of kept) if (value != null) sessionStorage.setItem(`kept.${location.pathname}.${name}`, JSON.stringify(value));
  const drafts: Drafts = {};
  for (const box of document.querySelectorAll<HTMLElement>("[data-draft]")) {
    const fields = [...box.querySelectorAll<Field>("input, textarea, select")].filter((f) => !["password", "checkbox"].includes(f.type));
    const text = fields.some((f) => !(f instanceof HTMLSelectElement) && f.value && f.dataset.start !== f.value);
    if (text) drafts[box.dataset.draft!] = Object.fromEntries(fields.map((f) => [f.name, f.value]));
  }
  if (Object.keys(drafts).length) sessionStorage.setItem(KEY(), JSON.stringify(drafts));
}

/** Gives back what was kept under this name, once. */
export function takeDraft(name: string): Record<string, string> {
  const { [name]: mine = {}, ...others } = JSON.parse(sessionStorage.getItem(KEY()) ?? "{}") as Drafts;
  sessionStorage.setItem(KEY(), JSON.stringify(others));
  return mine;
}

/** Puts words into a field of another page, for when the person gets there. */
export function leaveDraft(path: string, name: string, values: Record<string, string>): void {
  sessionStorage.setItem(`draft.${path}`, JSON.stringify({ [name]: values }));
}
