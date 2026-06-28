from __future__ import annotations
from ottercode.core.config import Config
from ottercode.core.tools import Registry
from ottercode.core.loop import AgentLoop
from ottercode.core.builtin import builtin_specs
from ottercode.llm import registry as llm_registry
from ottercode.paths import workdir


def build_agent(config: Config):
    """Wire all enabled mechanisms onto one AgentLoop. Returns (loop, state)."""
    # Resolve make_client through the module object so test monkeypatching of
    # ottercode.llm.registry.make_client takes effect (a bare
    # `from ... import make_client` would bind the name locally and bypass it).
    client = llm_registry.make_client(config)
    registry = Registry()
    state: dict = {}

    # Builtins always on.
    for spec in builtin_specs():
        registry.register(spec)

    system_parts = [f"You are a coding agent at {workdir()}. Use tools to solve tasks. Act, don't explain."]
    pre_turns = []
    post_turns = []

    if config.enable_planning:
        from ottercode.planning.todo import TodoState, todo_spec, make_pre_turn as todo_pre
        from ottercode.planning.subagent import subagent_spec, SUB_SYSTEM
        from ottercode.planning.skills import SkillRegistry, load_skill_spec, skills_dir_default
        todo_state = TodoState()
        state["todo"] = todo_state
        registry.register(todo_spec(todo_state))
        pre_turns.append(todo_pre(todo_state))
        # subagent gets a fresh registry of only builtins (no task tool)
        registry.register(subagent_spec(client, lambda: _subagent_registry(), SUB_SYSTEM))
        skill_reg = SkillRegistry()
        skill_reg.scan(skills_dir_default())
        state["skills"] = skill_reg
        registry.register(load_skill_spec(skill_reg))
        system_parts.append("Skills available:\n" + skill_reg.list_catalog() +
                            "\nUse load_skill for full details.")
        system_parts.append("Before multi-step tasks, use todo_write to plan.")

    if config.enable_compact:
        from ottercode.context.compact import make_pre_turn as compact_pre
        pre_turns.append(compact_pre(client, enabled=True))

    if config.enable_persistence:
        from ottercode.persistence.tasks import task_specs
        from ottercode.persistence.background import BackgroundRunner
        for spec in task_specs():
            registry.register(spec)
        bg = BackgroundRunner()
        state["background"] = bg
        post_turns.append(_make_bg_post_turn(bg))

    if config.enable_team:
        from ottercode.team.worktree import worktree_specs
        for spec in worktree_specs():
            registry.register(spec)

    system = "\n\n".join(system_parts)

    def pre_turn(messages):
        for fn in pre_turns:
            fn(messages)

    def post_turn(response, messages):
        for fn in post_turns:
            fn(response, messages)

    loop = AgentLoop(client, registry, system, pre_turn=pre_turn, post_turn=post_turn)
    return loop, state


def _subagent_registry():
    reg = Registry()
    for spec in builtin_specs():
        reg.register(spec)
    return reg


def _make_bg_post_turn(bg):
    def post_turn(response, messages):
        notifs = bg.collect()
        if notifs and messages and isinstance(messages[-1].get("content"), list):
            for n in notifs:
                messages[-1]["content"].append({"type": "text", "text": n})
    return post_turn


def main():
    from dotenv import load_dotenv
    load_dotenv(override=True)
    config = Config()
    import os
    config = Config(llm_backend=os.getenv("OTTER_LLM_BACKEND", "anthropic"),
                    model=os.getenv("OTTER_MODEL", "claude-sonnet-4-6"))
    paths_workdir = os.getenv("OTTER_WORKDIR", ".")
    from ottercode import paths
    paths.set_workdir(paths_workdir)
    loop, _ = build_agent(config)
    print("OtterCode CLI. Type q to quit.\n")
    history: list = []
    while True:
        try:
            query = input("otter >> ")
        except (EOFError, KeyboardInterrupt):
            break
        if query.strip().lower() in ("q", "exit", ""):
            break
        history.append({"role": "user", "content": query})
        loop.run(history)
        last = history[-1].get("content")
        if isinstance(last, list):
            for b in last:
                if isinstance(b, dict) and b.get("type") == "text":
                    print(b.get("text", ""))
        print()


if __name__ == "__main__":
    main()
