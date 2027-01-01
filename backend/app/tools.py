"""Every tool an agent can have, in one place.

The worker shows these to the model; the guard looks tools up here again and does not take the
worker's word for how risky one is.
"""

from __future__ import annotations

import fnmatch
import re
from typing import Any

from app.config import load
from app.domain import Risk, ToolSpec
from app.safety.netguard import host_of

_TYPES: dict[str, Any] = {
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "array": list,
    "object": dict,
}


def obj(required: list[str], **properties: Any) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


def validate_args(schema: dict[str, Any], args: dict[str, Any]) -> str | None:
    """A small check of the parts of JSON Schema our tools use. Returns what is wrong, or None."""
    props, required = schema.get("properties", {}), schema.get("required", [])
    for key in required:
        if key not in args or (args[key] is None and props.get(key, {}).get("type") in _TYPES.keys()):
            return f"missing '{key}'"
    for key, value in args.items():
        if key not in props:
            if schema.get("additionalProperties") is False:
                return f"unknown argument '{key}'"
        elif value is not None and (wrong := _wrong(props[key], value)):
            return f"'{key}' {wrong}"
    return None


def _wrong(schema: dict[str, Any], value: Any) -> str | None:
    kind = schema.get("type")
    if isinstance(kind, str) and kind in _TYPES:
        if not isinstance(value, _TYPES[kind]) or (kind in ("integer", "number") and isinstance(value, bool)):
            return f"must be a {kind}"
        if kind == "object" and (inside := validate_args(schema, value)):
            return f"is wrong inside: {inside}"
        if kind == "array" and (item := schema.get("items")):
            for x in value:
                if wrong := _wrong(item, x):
                    return f"holds something that {wrong}"
        if (most := schema.get("maxLength")) and len(value) > most:
            return f"has {len(value)} characters, and {most} is the most"
    if (allowed := schema.get("enum")) and value not in allowed:
        return f"must be one of {allowed}"
    return None


S = {"type": "string"}


def _s(description: str) -> dict[str, str]:
    return {"type": "string", "description": description}


def _flag(description: str) -> dict[str, str]:
    return {"type": "boolean", "description": description}


def _record(
    name: str, risk: Risk, description: str, required: list[str], /, *, always_asks: bool = False, **args: Any
) -> ToolSpec:
    """A tool for the company's documents and records (app/guard/desk.py). Each write has an id that comes from the call, so
    running it again after a crash changes nothing."""
    return ToolSpec(
        name=name,
        risk=risk,
        description=description,
        input_schema=obj(required, **args),
        runs_in="guard",
        repeatable=True,
        always_asks=always_asks,
        source="records",
    )


ALL: list[ToolSpec] = [
    # ---- run by the worker
    ToolSpec(
        name="load_skill",
        risk=Risk.READ,
        repeatable=True,
        description="Read the full instructions of a skill listed in your system prompt before following it.",
        input_schema=obj(["name"], name=S),
    ),
    ToolSpec(
        name="remember",
        risk=Risk.WRITE,
        description="Save a lasting fact or preference about the person you work for, in one short sentence. All agents that work "
        "for them know it from then on; nobody else does. When something changed, name words of the old one in `instead_of`. "
        "Never save passwords, keys or bank details.",
        input_schema=obj(["content"], content=S, instead_of=_s("words from the memory that this replaces")),
    ),
    ToolSpec(
        name="search_memory",
        risk=Risk.READ,
        repeatable=True,
        description="Search what is saved about this person.",
        input_schema=obj(["query"], query=S),
    ),
    ToolSpec(
        name="search_chats",
        risk=Risk.READ,
        runs_in="guard",  # it marks the work as having read private data, which only the guard may do
        repeatable=True,
        description="Search this person's own earlier conversations with you and the other agents, for what was said or decided before.",
        input_schema=obj(["words"], words=_s("a few words that were probably used, not a question")),
    ),
    ToolSpec(
        name="ask_manager",
        risk=Risk.WRITE,
        runs_in="guard",
        repeatable=True,
        always_asks=True,
        source="company",  # exists only when there is someone to ask
        description="Ask the manager of the person you work for to decide something that is not theirs to decide, such as leave, a "
        "discount or an expense. The manager sees only what you write here, not the conversation. You wait for the answer.",
        input_schema=obj(
            ["request", "why"],
            request={
                "type": "string",
                "description": "What to say yes or no to, in one sentence",
                "maxLength": 300,
            },
            why={"type": "string", "description": "What the manager needs to know to decide", "maxLength": 1500},
        ),
    ),
    ToolSpec(
        name="save_skill",
        risk=Risk.CONFIG,
        description="Save a procedure you just carried out as a skill every agent in the workspace can use. "
        "Only when your human asks for it. Write clear numbered steps.",
        input_schema=obj(["name", "description", "body"], name=S, description=S, body=S),
    ),
    ToolSpec(
        name="save_to_list",
        risk=Risk.WRITE,
        repeatable=True,
        description="Keep things you find, such as leads, on a list your human can open and download. `key` is what makes "
        "a row unique, best a web address: a row saved before is updated, not added. The answer says which are new.",
        input_schema=obj(
            ["list", "rows"],
            list=_s("the list's name, e.g. leads"),
            rows={"type": "array", "items": obj(["key", "data"], key=S, data={"type": "object"})},
        ),
    ),
    ToolSpec(
        name="read_list",
        risk=Risk.READ,
        repeatable=True,
        description="Read the newest rows of a list. With `keys`, only says which of those are on it already: a quick way "
        "to skip what you have, however long the list is.",
        input_schema=obj(["list"], list=S, limit={"type": "integer"}, keys={"type": "array", "items": S}),
    ),
    ToolSpec(
        name="draft_message",
        risk=Risk.EXTERNAL,
        repeatable=True,
        always_asks=True,
        description="Show your human a message you wrote for them to send, such as a proposal. They approve it or say what to "
        "change. Nothing is sent: an approved message is kept on their list 'approved messages', and they send it themselves.",
        input_schema=obj(
            ["about", "to", "text"],
            about=_s("the web address of what it answers"),
            to=_s("who it is for"),
            text={"type": "string", "description": "the whole message, ready to send", "maxLength": 2000},
        ),
    ),
    ToolSpec(
        name="notify_human",
        risk=Risk.WRITE,
        description="Send your human a short progress update while you keep working.",
        input_schema=obj(["text"], text=S),
    ),
    ToolSpec(
        name="start_task",
        risk=Risk.WRITE,
        description="Start a separate background task for yourself. Its report arrives in this conversation.",
        input_schema=obj(["title", "goal"], title=S, goal=S),
    ),
    ToolSpec(
        name="ask_agent",
        risk=Risk.WRITE,
        description="Ask another agent in this workspace for help. Its answer arrives later as a new message.",
        input_schema=obj(["agent", "message"], agent=S, message=S),
    ),
    ToolSpec(
        name="split_work",
        risk=Risk.WRITE,
        runs_in="engine",
        description="Do several independent parts of a job at once, each by a short-lived helper with your tools. "
        "Waits for all of them and returns their results.",
        input_schema=obj(["tasks"], tasks={"type": "array", "items": obj(["task"], task=S, context=S)}),
    ),
    # ---- run by the guard
    ToolSpec(
        name="web_fetch",
        risk=Risk.READ,
        runs_in="guard",
        repeatable=True,
        description="Fetch a public web page and return its text. Of a feed or a long list you get the newest entries, shortened. "
        "Set links to true for a page that lists other pages, to see their addresses.",
        input_schema=obj(["url"], url=S, links={"type": "boolean"}),
    ),
    ToolSpec(
        name="web_search",
        risk=Risk.READ,
        runs_in="guard",
        repeatable=True,
        source="search",  # exists only with TAVILY_API_KEY
        description="Search the web. Returns titles, addresses and short excerpts. Open the page with web_fetch before you rely on "
        "one. Never put private details of anyone into a query.",
        input_schema=obj(["query"], query={"type": "string", "maxLength": 300}),
    ),
    ToolSpec(
        name="read_inbox",
        risk=Risk.READ,
        runs_in="guard",
        repeatable=True,
        source="practice",  # exists only in a practice workspace
        description="Read the new email in the shop's inbox.",
        input_schema=obj([]),
    ),
    ToolSpec(
        name="check_connections",
        risk=Risk.READ,
        runs_in="guard",
        repeatable=True,
        description="List the apps you are connected to and whether any need to be reconnected.",
        input_schema=obj([]),
    ),
    ToolSpec(
        name="list_payees",
        risk=Risk.READ,
        runs_in="guard",
        repeatable=True,
        source="payouts",
        description="List who you may pay, and how much is left of your limits.",
        input_schema=obj([]),
    ),
    ToolSpec(
        name="list_payments",
        risk=Risk.READ,
        runs_in="guard",
        repeatable=True,
        source="payments",
        description="Look up past payments: what went out, to whom, when and what for, what still waits for a person's yes, and what "
        "customers paid or still owe. Use it before you say what was or was not paid.",
        input_schema=obj(
            [], about=_s("Only payments that mention this, e.g. a name or an invoice number. Leave out for all.")
        ),
    ),
    ToolSpec(
        name="pay_vendor",
        risk=Risk.SPEND,
        runs_in="guard",
        repeatable=True,
        source="payouts",
        description="Pay a saved payee, within your limits. A person always has to approve it first.",
        input_schema=obj(
            ["payee", "amount", "purpose"],
            payee=S,
            currency=S,
            purpose=_s("What this pays for, e.g. an invoice number"),
            amount={"type": "number", "description": "In whole currency units, e.g. rupees, not paise"},
        ),
    ),
    ToolSpec(
        name="request_payment",
        risk=Risk.EXTERNAL,
        runs_in="guard",
        repeatable=True,
        source="checkout",
        description="Create a payment page for a customer and return its link. Share the link yourself; nobody is charged "
        "until the customer pays.",
        input_schema=obj(
            ["customer", "amount", "description"],
            customer=S,
            currency=S,
            description=_s("What the customer is paying for"),
            amount={"type": "number", "description": "In whole currency units, e.g. rupees, not paise"},
        ),
    ),
    ToolSpec(
        name="refund_payment",
        risk=Risk.SPEND,
        runs_in="guard",
        repeatable=True,
        source="checkout",
        description="Give a customer back all or part of what they paid. A person always has to approve it first.",
        input_schema=obj(
            ["request_id", "reason"],
            request_id=S,
            reason=_s("Why, in a few words"),
            amount={
                "type": "number",
                "description": "In whole currency units. Leave out to refund all that is left",
            },
        ),
    ),
    ToolSpec(
        name="check_payment",
        risk=Risk.READ,
        runs_in="guard",
        repeatable=True,
        source="checkout",
        description="Check whether a customer has paid a payment request.",
        input_schema=obj(["request_id"], request_id=S),
    ),
    # ---- the company's documents and records: run by the guard, and only for agents whose limits name them
    ToolSpec(
        name="ask_team",
        risk=Risk.WRITE,
        runs_in="engine",
        source="records",
        description="Give parts of a job to other agents, all at once, and wait for their answers. They see only what you write, "
        "so say everything they need: names, numbers, dates, what to bring back.",
        input_schema=obj(
            ["parts"], parts={"type": "array", "items": obj(["agent", "message"], agent=S, message=S)}
        ),
    ),
    _record(
        "search_documents",
        Risk.READ,
        "Look in the company's own documents, such as policies and price lists. Ask with the words that the document would use.",
        ["question"],
        question={"type": "string", "maxLength": 500},
    ),
    _record(
        "read_document",
        Risk.READ,
        "Read one whole page of a company document, when a found piece is not enough.",
        ["title", "page"],
        title=S,
        page={"type": "integer"},
    ),
    _record("list_people", Risk.READ, "List your human's colleagues, with team, managers and who is away.", []),
    _record(
        "find_customers",
        Risk.READ,
        "Find customers and leads by name, company, mail, phone or notes. Leave `about` out for the newest.",
        [],
        about=S,
        stage={"type": "string", "enum": ["lead", "customer", "past"]},
    ),
    _record(
        "save_customer",
        Risk.WRITE,
        "Write down a customer or lead, or change one by its `id`. Look with find_customers first.",
        [],
        id=S,
        name=S,
        company=S,
        email=S,
        phone=S,
        stage={"type": "string", "enum": ["lead", "customer", "past"]},
        notes=_s("replaces the old notes"),
    ),
    _record(
        "list_tickets",
        Risk.READ,
        "List support tickets, what waits for us first. Without `status`: all that are not solved.",
        [],
        status={"type": "string", "enum": ["open", "waiting", "solved"]},
        about=S,
        mine={"type": "boolean"},
    ),
    _record(
        "read_ticket",
        Risk.READ,
        "Read a whole ticket with its payment and approved discounts.",
        ["number"],
        number={"type": "integer"},
    ),
    _record(
        "open_ticket",
        Risk.WRITE,
        "Write down what a customer asked or complained about, in their own words.",
        ["customer", "subject", "text"],
        customer=_s("mail address, id or exact name; save them first if they are new"),
        subject=S,
        text=S,
        priority={"type": "string", "enum": ["low", "normal", "high"]},
        payment_request_id=S,
    ),
    _record(
        "update_ticket",
        Risk.WRITE,
        "Change a ticket, or leave a note for colleagues. Giving it to a colleague asks your human first.",
        ["number"],
        number={"type": "integer"},
        status={"type": "string", "enum": ["open", "waiting", "solved"]},
        priority={"type": "string", "enum": ["low", "normal", "high"]},
        who=S,
        note=S,
        payment_request_id=S,
    ),
    _record(
        "reply_to_ticket",
        Risk.EXTERNAL,
        "Write the answer to the customer of a ticket. Your human approves it or says what to change, and sends it. Write only the "
        "answer itself. Never promise a refund, a discount or a date that is not on record.",
        ["number", "text"],
        always_asks=True,
        number={"type": "integer"},
        text={"type": "string", "maxLength": 4000},
        solved=_flag("mark the ticket as solved with this reply"),
    ),
    _record(
        "offer_discount",
        Risk.EXTERNAL,
        "Ask your human's manager for a discount for one customer. Only after their yes may you mention it to anyone.",
        ["customer", "percent", "what", "why", "until"],
        always_asks=True,
        customer=_s("mail address, id or exact name"),
        percent={"type": "number"},
        what=_s("what it is for"),
        why={"type": "string", "description": "What the manager needs to know to decide", "maxLength": 1500},
        until=_s("the last day, as 2027-01-31"),
    ),
    _record(
        "list_todos",
        Risk.READ,
        "List people's tasks with their dates. Without `who`: your human's own.",
        [],
        who=_s("a name, or everybody"),
        state={"type": "string", "enum": ["open", "doing", "done"]},
    ),
    _record(
        "add_todos",
        Risk.WRITE,
        "Write down tasks for people. `who` is a name, me, or left out for nobody yet. Tasks for colleagues ask your human first; "
        "put them all into one call.",
        ["tasks"],
        tasks={"type": "array", "items": obj(["title"], title=S, who=S, due=_s("as 2027-01-31"), notes=S)},
    ),
    _record(
        "update_todo",
        Risk.WRITE,
        "Change a task of your human, or one that they gave, by its id.",
        ["id"],
        id=S,
        state={"type": "string", "enum": ["open", "doing", "done"]},
        title=S,
        due=S,
        notes=S,
        who=S,
    ),
    _record(
        "plan_job",
        Risk.WRITE,
        "Plan work that has several steps, takes days or needs several people, such as an onboarding. Each step has one who does it: a "
        "colleague, me for your human, or an agent. Your human sees the whole plan and says yes; then it runs by itself, also for days. "
        "Everybody with a step reads the results, so put nothing private in it.",
        ["title", "goal", "steps"],
        always_asks=True,
        title=S,
        goal=_s("what is true when the job is done, with every name and date the steps need"),
        steps={
            "type": "array",
            "items": obj(
                ["title", "who"],
                title=S,
                who=_s("a colleague's name, me, or an agent's name"),
                details=_s("what exactly to do, and what to bring back"),
                after={
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "numbers of the steps that must be over first; the first step is 1. Left out: it can begin at once",
                },
                not_before=_s("the first day or time, as 2027-01-31 or 2027-01-31 14:00"),
                due=_s("the last day, as 2027-01-31"),
            ),
        },
    ),
    _record(
        "check_jobs",
        Risk.READ,
        "See how jobs are going, step by step, with their results. Without `about`: the ones that are running.",
        [],
        about=_s("words from the title"),
    ),
    _record(
        "request_leave",
        Risk.WRITE,
        "Ask for days off for your human. Their manager decides; you cannot approve it.",
        ["kind", "first_day"],
        kind={"type": "string", "enum": ["holiday", "sick", "other"]},
        first_day=_s("as 2027-01-31"),
        last_day=_s("left out for one day"),
        reason=_s("only if your human gave one; the manager reads it"),
    ),
    _record(
        "check_leave",
        Risk.READ,
        "Your human's leave: days left, requests, who else is away, and what waits for their decision.",
        [],
    ),
    _record(
        "company_numbers",
        Risk.READ,
        "Counts for a report: tickets, customers and tasks of the last days.",
        [],
        days={"type": "integer"},
    ),
]
BY_NAME = {t.name: t for t in ALL}
# What belongs to one person, and so is not there where others read along. The worker does not offer it and the guard refuses it.
PRIVATE = frozenset(
    ("remember", "search_memory", "search_chats", "save_to_list", "read_list", "list_payments")
    + ("check_leave", "request_leave", "list_todos", "update_todo")
)


def private_here(sess: dict[str, Any]) -> frozenset[str]:
    """The tools that this piece of work does not have because of where it is."""
    if sess["surface"] != "shared":
        return frozenset()
    if sess["options"].get("room"):
        return PRIVATE
    if sess["options"].get(
        "check"
    ):  # it sees the tools that it has in a chat, and none of the private ones does anything
        return frozenset()
    if sess["options"].get("job"):  # a step of a job starts no work beside it: the plan is what people said yes to
        return PRIVATE | {"start_task", "plan_job"}
    return PRIVATE | {"draft_message", "plan_job"}  # a channel in Slack, where nobody can press a button


def place_of(sess: dict[str, Any]) -> dict[str, Any]:
    """What work that is started from here has to know about where it is."""
    return {k: v for k, v in sess["options"].items() if k in ("room", "job", "check")}


# Opened to an agent by name, never by leaving its limits empty: an agent that nobody thought about does not read the customers.
BY_INVITATION = frozenset(t.name for t in ALL if t.source == "records")


def never_allowed(tool: str) -> str | None:
    for rule in load("policy.yaml")["never"]:
        if fnmatch.fnmatchcase(tool.lower(), rule["pattern"]):
            return rule["reason"]
    return None


def looks_like_money(tool: str) -> bool:
    p, name = load("policy.yaml"), tool.lower()
    return not any(fnmatch.fnmatchcase(name, x) for x in p["money_exempt"]) and any(
        fnmatch.fnmatchcase(name, x) for x in p["money_words"]
    )


def connector_risk(tool: str, read_only: bool | None, destructive: bool | None) -> Risk:
    if looks_like_money(tool):
        return Risk.SPEND
    if read_only:
        return Risk.READ
    return Risk.DESTRUCTIVE if destructive else Risk.EXTERNAL


def connector_tool_name(connector: str, tool: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "_", f"mcp_{connector}_{tool}")[:64]


def destination(spec: ToolSpec, args: dict[str, Any]) -> str:
    """Where an action goes. Consent given for one destination does not cover another."""
    if spec.name == "web_fetch":
        return host_of(str(args.get("url", ""))) or "*"
    if spec.name == "web_search":
        return "api.tavily.com"
    if spec.name == "refund_payment":
        return f"payment:{args.get('request_id')}"
    if spec.name in ("reply_to_ticket", "update_ticket"):
        return f"ticket:{args.get('number')}"
    if spec.name == "pay_vendor":
        return f"payee:{str(args.get('payee', '')).strip().lower()}"
    if spec.source.startswith("mcp:"):
        return f"connector:{spec.source.split(':')[1]}"
    return "*"
