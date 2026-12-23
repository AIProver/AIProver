"""Stages 1 and 2: rounds of agents and a referee, until an argument or a refutation is accepted.

Stage 1 has one agent, and stage 2, which follows if stage 1 ends open, three agents that share
a ledger of findings. A run whose stage 2 ended open may continue it with further rounds on the
same ledger, each with the budget of one of its first rounds.
"""

from concurrent.futures import ThreadPoolExecutor

from prover.utils import answer, json_lines, prompt

OUTCOMES = ("argument", "refuted", "open")
ROUNDS = {1: 3, 2: 2}
CATCHUP_SHARE = 0.2  # of the budget of each agent of stage 2, as in v1
DIRECTIONS = {
    1: ["Prove the statement or refute it, whichever the evidence favors."],
    2: ["Prove the statement directly.", "Attempt a refutation of the statement.",
        "Take an approach different from the one of the earlier report."],
}  # fmt: skip
AGENTS_LEDGER = """
Several agents work on this statement at once and share a ledger of findings. First call `read_findings`,
then post your plan with `post_finding` (kind `plan`) under a short `topic` that names its direction; a topic
that another agent claims is theirs, so take another unless yours differs. Post each result when you obtain it
(kind `positive` or `negative`, under the topic of your plan), with `alert` for a result that changes the
others' work. Call `read_findings`, which shows what is new since your last read, before each major step and
before you end, so that you use what the others found and do not repeat it.
"""
REFEREE_LEDGER = "\nThe agents shared a ledger of findings; read it with `read_findings`. You cannot post.\n"


def rounds(run, stage: int) -> int:
    """The rounds of `stage`, with those that the run was continued by."""
    return ROUNDS[stage] + (run.state.get("continued", 0) if stage == 2 else 0)


def argue(run) -> tuple[str, str]:
    """The outcome of the two stages and the report of their last referee."""
    report = run.state["notes"] or "(none)"
    for stage in ROUNDS:
        for number in range(1, rounds(run, stage) + 1):
            report = play(run, stage, number, report)
            if (outcome := answer(report, "outcome", OUTCOMES)) not in ("", "open"):
                return outcome, report
    return "open", report


def play(run, stage: int, number: int, previous: str) -> str:
    """One round: the agents of the stage at once, then, with a ledger, a short catch-up session for each agent
    on the findings that the others posted after it ended, and finally the referee, whose report is returned."""
    referee = f"{stage}-{number}-referee"
    if (report := run.finished(referee)) is not None:
        return report
    directions, ledger, path = DIRECTIONS[stage], stage == 2, run.folder / "ledger.jsonl"
    usd = run.state["usd"] / ROUNDS[stage] / (len(directions) + 1)

    def ask(name: str, label: str, template: str, share: float = 1, author: str = "", files=None, **fields) -> str:
        tools = {"reads": [run.folder], "library": run.library}
        if ledger:
            tools |= {"ledger": path, "author": author or name, "post": name != referee,
                      "round_name": f"{stage}-{number}"}  # claims end with the round
        text = prompt(template, statement=run.source, library=run.library_note, **fields)
        return run.ask(name, f"Round {number}, {label}", text, usd * share, tools, files,
                       ("outcome", OUTCOMES) if name == referee else ())  # fmt: skip

    def agent(i: int) -> str | Exception:
        try:
            return ask(f"{stage}-{number}-agent_{i}", f"agent {i}", "agent", 1 - CATCHUP_SHARE * ledger,
                       previous=previous, direction=directions[i - 1], ledger=AGENTS_LEDGER if ledger else "")
        except Exception as error:
            return error

    def catch_up(i: int, report: str | Exception) -> str | Exception:
        """The agent's report revised on the later findings of the others, or as it was without any."""
        name = f"{stage}-{number}-agent_{i}"
        ended = next((s["ended"] for s in run.state["steps"] if s["name"] == name), None) or 0
        rows = json_lines(path.read_text()) if path.exists() else []
        later = [f"[{r['kind']}] {r['title']} ({r['author']})\n{r['body']}" for r in rows
                 if r["author"] != name and r["time"] > ended]  # fmt: skip
        if isinstance(report, Exception) or not later:
            return report
        try:
            return ask(f"{name}-catchup", f"agent {i}, catch-up", "catchup", CATCHUP_SHARE, name,
                       {"report.md": report}, findings="\n\n".join(later))
        except Exception:
            return report  # the report before the catch-up still stands

    with ThreadPoolExecutor(len(directions)) as pool:
        results = list(pool.map(agent, range(1, len(directions) + 1)))
        if ledger:
            results = list(pool.map(catch_up, range(1, len(directions) + 1), results))
    reports = [f"## Agent {i}\n\n{r}" for i, r in enumerate(results, 1) if isinstance(r, str)]
    if not reports:  # otherwise the round goes on with the reports of the other agents
        raise results[-1]
    return ask(referee, "referee", "referee", reports="\n\n".join(reports), ledger=REFEREE_LEDGER if ledger else "")


def latest(run) -> str:
    """The report of the last referee, or "" if none has finished."""
    referees = [s for s in run.state["steps"] if s["name"].endswith("-referee") and s["status"] == "done"]
    return run.finished(max(referees, key=lambda s: s["ended"])["name"]) if referees else ""
