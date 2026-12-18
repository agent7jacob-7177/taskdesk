"""The example entity registry built by hand (task 1655): the same rows as db/seed/example/, for unit tests of the
pure modules (flow, finance*, the calendar view) that take lane lists as parameters. tests/test_registry.py checks
that this copy equals what registry.load() reads from the seeded schema.
"""
from taskdesk import finance
from taskdesk.registry import Agent, FinLane, FlowLane, Person, QuotaProvider, Registry, Worker

PEOPLE = (Person("owner", "Alex", "owner"),)

AGENTS = (
    Agent("alpha-main", "alpha · main", "lane", host_key="alpha", on_calendar=True, sort=10, colour_slot=0),
    Agent("alpha", "alpha", "agent", is_main=True, dispatches=True, uploads=True, schedule_host=True, sort=20,
          colour_slot=3),
    Agent("beta", "beta", "agent", dispatches=True, peer=True, uploads=True, schedule_host=True, on_calendar=True,
          sort=30, colour_slot=1),
    Agent("gamma", "gamma", "agent", dispatches=True, peer=True, uploads=True, schedule_host=True, on_calendar=True,
          sort=40, colour_slot=5),
    Agent("delta", "delta", "agent", dispatches=True, peer=True, uploads=True, schedule_host=True, on_calendar=True,
          sort=50, colour_slot=2),
    Agent("omega", "omega", "host", schedule_host=True, sort=60, colour_slot=7),
    Agent("owner", "Alex", "human", person_key="owner", on_calendar=True, sort=70, colour_slot=4),
)

FLOW_LANES = (
    FlowLane("desktop", "in", "You · desktop", "you", owner_input=True, sort=10),
    FlowLane("tui", "in", "You · TUI", "you", owner_input=True, sort=20),
    FlowLane("chat", "in", "You · chat", "you", owner_input=True, sort=30),
    FlowLane("taskdesk", "in", "Task Desk", "you", owner_input=True, sort=40),
    FlowLane("peer", "in", "Peer agents", "peer", sort=50),
    FlowLane("cron", "in", "(schedule)", "sched", sort=60),
    FlowLane("script", "in", "(schedule)", "sched", sort=70),
    FlowLane("cli", "out", "CLI runs", "cli", sort=110),
    FlowLane("claude-code", "out", "Claude Code", "cc", task_lane=True, sort=120),
    FlowLane("qwen", "out", "Local Qwen", "qwen", task_lane=True, sort=130),
    FlowLane("beta", "out", "beta", "peer", agent_key="beta", task_lane=True, sort=140),
    FlowLane("gamma", "out", "gamma", "peer", agent_key="gamma", task_lane=True, sort=150),
    FlowLane("delta", "out", "delta", "peer", agent_key="delta", task_lane=True, sort=160),
    FlowLane("subagent", "out", "Subagents", "sub", sort=170),
    FlowLane("ask", "out", "Asks to the owner", "you", task_lane=True, sort=180),
)

QUOTA_PROVIDERS = (
    QuotaProvider("claude_max", "metric_prefix", "Claude Max", 10),
    QuotaProvider("gemini", "pool_label", "Gemini (Antigravity)", 20),
    QuotaProvider("claude_gpt", "pool_label", "Claude/GPT (Antigravity)", 30),
)

FIN_LANES = (
    FinLane("Claude Code Opus", "Claude Code Opus", "Opus", 10, 0, "claude", "claude_max", ladder_step=3,
            default_sizes=("L",), text_words=("opus",)),
    FinLane("Claude Code Sonnet", "Claude Code Sonnet", "Sonnet", 20, 1, "claude", "claude_max", ladder_step=2,
            default_sizes=("M",), text_words=("sonnet",)),
    FinLane("Local Qwen", "Local Qwen", "Qwen", 30, 4, "local", zero_cost=True, ladder_step=1,
            default_sizes=("XS", "S"), text_words=("local-agent", "qwen", "local")),
    FinLane("alpha main (Opus)", "alpha main (Opus)", "main Opus", 40, 5, "main", unmeasured=True, main_work=True,
            text_words=("alpha main",)),
    FinLane("alpha subagent (Opus)", "alpha subagent (Opus)", "subagent Opus", 50, 2, "main", unmeasured=True),
    FinLane("Gemini (Antigravity)", "Gemini (Antigravity)", "Gemini", 60, 6, "gemini", "gemini", zero_cost=True),
    FinLane("Other / unattributed", "Other / unattributed", "Other / unattributed", 99, 7, is_other=True),
)

WORKERS = (
    Worker("Claude Code Haiku", "Claude Haiku", "Other / unattributed"),
    Worker("Claude Code Opus", "Claude Opus", "Claude Code Opus"),
    Worker("Claude Code Sonnet", "Claude Sonnet", "Claude Code Sonnet"),
    Worker("Gemini (Antigravity) on gamma", "Gemini", "Gemini (Antigravity)", "gamma", cli_accepts=False),
    Worker("Gemini on gamma", "Gemini", "Gemini (Antigravity)", "gamma"),
    Worker("alpha main (Opus)", "alpha (main agent)", "alpha main (Opus)", "alpha"),
    Worker("alpha subagent (Opus)", "alpha (main agent)", "alpha subagent (Opus)", "alpha"),
    Worker("local Qwen on alpha", "Local Qwen", "Local Qwen", "alpha"),
    Worker("local Qwen on beta", "Local Qwen", "Local Qwen", "beta"),
    Worker("local Qwen on delta", "Local Qwen", "Local Qwen", "delta"),
    Worker("local Qwen on gamma", "Local Qwen", "Local Qwen", "gamma"),
    Worker("owner", "Alex", "Other / unattributed"),
    Worker("script", "Other", "Other / unattributed"),
)

SETTINGS = {
    "finance_epic": "0",
    "login_user": "owner",
    "site_label": "demo · home network",
    "worker_group_other": "Other",
}

EXAMPLE = Registry(people=PEOPLE, agents=AGENTS, flow_lanes=FLOW_LANES, fin_lanes=FIN_LANES, workers=WORKERS,
                   quota_providers=QUOTA_PROVIDERS, settings=SETTINGS)
FIN = finance.lanes_of(EXAMPLE)  # the Finance lanes of the example registry
