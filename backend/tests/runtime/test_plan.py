import pytest

from app.orchestration import Plan, PlannedTask, PlanValidationError

AGENTS = ["researcher", "analyst", "creative"]


def plan(*tasks: tuple[str, str, list[str]]) -> Plan:
    return Plan(
        tasks=[PlannedTask(id=i, agent=a, instruction="do", depends_on=d) for i, a, d in tasks]
    )


def test_valid_dag_and_final_tasks():
    p = plan(("r", "researcher", []), ("a", "analyst", ["r"]), ("c", "creative", ["r", "a"]))

    p.validate_for(AGENTS, max_tasks=5)

    assert p.final_task_ids() == ["c"]


def test_independent_tasks_are_all_final():
    p = plan(("r", "researcher", []), ("a", "analyst", []))
    assert p.final_task_ids() == ["r", "a"]


def test_single():
    p = Plan.single("analyst", "Analyse this")
    assert [(t.id, t.agent, t.instruction) for t in p.tasks] == [
        ("task-1", "analyst", "Analyse this")
    ]


@pytest.mark.parametrize(
    ("p", "message"),
    [
        (plan(("r", "researcher", []), ("r", "analyst", [])), "duplicate task ids: r"),
        (plan(("r", "hacker", [])), "unknown agent 'hacker'"),
        (plan(("r", "researcher", ["r"])), "depends on itself"),
        (plan(("r", "researcher", ["x"])), "unknown task 'x'"),
        (
            plan(("a", "analyst", ["b"]), ("b", "creative", ["a"]), ("r", "researcher", [])),
            "cycle between tasks: a, b",
        ),
        (plan(*[(f"t{i}", "analyst", []) for i in range(4)]), "4 tasks, the limit is 3"),
    ],
)
def test_invalid_plans(p, message):
    with pytest.raises(PlanValidationError, match=message):
        p.validate_for(AGENTS, max_tasks=3)


@pytest.mark.parametrize(
    "task",
    [
        {"id": " ", "agent": "a", "instruction": "x"},
        {"id": "t", "agent": "a", "instruction": ""},
        {"id": "t" * 65, "agent": "a", "instruction": "x"},
    ],
)
def test_task_fields_are_validated(task):
    with pytest.raises(ValueError):
        PlannedTask(**task)


def test_plan_needs_a_task():
    with pytest.raises(ValueError):
        Plan(tasks=[])
