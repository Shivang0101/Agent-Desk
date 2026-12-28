/** A question in a window of our own. The browser's confirm() looks like a warning about the site, and cannot say what the
 * buttons do. */
export type Question = { title: string; text?: string; yes: string; no?: string; danger?: boolean };
export type Asked = Question & { answer: (yes: boolean) => void };

export const ask = (q: Question): Promise<boolean> =>
  new Promise((answer) => dispatchEvent(new CustomEvent<Asked>("ask", { detail: { ...q, answer } })));
