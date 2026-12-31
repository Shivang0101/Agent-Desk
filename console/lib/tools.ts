/** What each tool means for a person. The names are the ones in backend/app/tools.py; a test compares them. */
export const TOOLS: Record<string, string> = {
  web_fetch: "read web pages",
  web_search: "search the web",
  save_to_list: "keep lists",
  read_list: "read lists",
  draft_message: "draft messages for you to send",
  notify_human: "send you updates",
  remember: "remember facts about you",
  search_memory: "look up what is remembered about you",
  search_chats: "look in your earlier chats",
  ask_manager: "ask your manager",
  save_skill: "write down procedures",
  start_task: "start background tasks",
  ask_agent: "ask other agents",
  split_work: "split work between helpers",
  list_payees: "see who can be paid",
  list_payments: "look up past payments",
  pay_vendor: "ask to pay vendors",
  refund_payment: "ask to refund customers",
  request_payment: "make payment pages for customers",
  check_payment: "check if a customer has paid",
  load_skill: "follow your procedures",
  check_connections: "see its connected apps",
};
export const words = (tool: string) => TOOLS[tool] ?? tool;
export const sentence = (tools: string[]) => {
  const said = tools.map(words);
  return said.length < 2 ? said.join("") : `${said.slice(0, -1).join(", ")} and ${said.at(-1)}`;
};
/** What is worth knowing that an agent cannot do. `has` answers for one tool. */
export function cannot(has: (tool: string) => boolean): string {
  const money = ["pay_vendor", "refund_payment", "request_payment"].filter((t) => !has(t));
  const no = ["web_fetch", "draft_message"].filter((t) => !has(t)).map(words);
  no.push(...(money.length === 3 ? ["touch money"] : money.map(words)));
  return no.length < 2 ? no.join("") : `${no.slice(0, -1).join(", ")} or ${no.at(-1)}`;
}
/** `null`: any site. An empty list: none. */
export const reach = (sites?: string[] | null) => (!sites ? "any public site" : sites.length ? `only ${sites.join(", ")}` : "none");
