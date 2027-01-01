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
  ask_team: "hand parts of a job to other agents",
  plan_job: "plan jobs that take days",
  check_jobs: "see how jobs are going",
  search_documents: "look in the company's documents",
  read_document: "read a page of a document",
  list_people: "see who works here",
  find_customers: "look up customers",
  save_customer: "write down customers",
  list_tickets: "see the tickets",
  read_ticket: "read a ticket",
  open_ticket: "open tickets",
  update_ticket: "change tickets",
  reply_to_ticket: "write answers to customers for you to approve",
  offer_discount: "ask your manager for a discount",
  list_todos: "see tasks",
  add_todos: "write down tasks",
  update_todo: "change tasks",
  request_leave: "ask your manager for leave",
  check_leave: "look up your leave",
  company_numbers: "count tickets, customers and tasks",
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
