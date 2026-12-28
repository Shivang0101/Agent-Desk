/** What each tool means for a person. The names are the ones in backend/app/tools.py; a test compares them. */
export const TOOLS: Record<string, string> = {
  web_fetch: "read web pages",
  save_to_list: "keep lists",
  read_list: "read lists",
  draft_message: "draft messages for you to send",
  notify_human: "send you updates",
  remember: "remember facts about you",
  search_memory: "look up what it remembers",
  save_skill: "write down procedures",
  start_task: "start background tasks",
  ask_agent: "ask other agents",
  split_work: "split work between helpers",
  list_payees: "see who can be paid",
  pay_vendor: "ask to pay vendors",
  refund_payment: "ask to refund customers",
  request_payment: "make payment pages for customers",
  check_payment: "check if a customer has paid",
  load_skill: "follow your procedures",
  check_connections: "see its connected apps",
};
export const words = (tool: string) => TOOLS[tool] ?? tool;
export const sentence = (tools: string[], and = "and") => {
  const said = tools.map(words);
  return said.length < 2 ? said.join("") : `${said.slice(0, -1).join(", ")} ${and} ${said.at(-1)}`;
};
/** The ones worth naming when an agent does not have them. */
export const SERIOUS = ["web_fetch", "pay_vendor", "refund_payment", "request_payment", "draft_message", "ask_agent", "save_skill"];
/** `null`: any site. An empty list: none. */
export const reach = (sites?: string[] | null) => (!sites ? "any public site" : sites.length ? `only ${sites.join(", ")}` : "none");
