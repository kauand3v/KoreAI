from app.core.db import SQLiteDatabase
from app.memory import SQLiteRunStore
from app.orchestration import Plan, Run, RunStatus, TaskStatus


def finished_run(tenant=None, objective="o") -> Run:
    run = Run(objective=objective, tenant_id=tenant)
    run.start(Plan.single("analyst", objective))
    run.task("task-1").start()
    run.task("task-1").succeed("done", model="mock/m1", usage=run.usage)
    run.complete("done")
    return run


def test_runs_are_listed_per_tenant_most_recent_first(db):
    store = SQLiteRunStore(db)
    a1, a2 = finished_run("acme", "first"), finished_run("acme", "second")
    other, untenanted = finished_run("globex"), finished_run()
    for run in (a1, a2, other, untenanted):
        store.save(run)

    assert [r.id for r in store.list(tenant_id="acme")] == [a2.id, a1.id]
    assert [r.id for r in store.list(tenant_id="acme", limit=1)] == [a2.id]
    assert [r.id for r in store.list(tenant_id="globex")] == [other.id]
    assert [r.id for r in store.list()] == [untenanted.id]


def test_active_runs_are_served_live_and_written_when_they_finish(db):
    store = SQLiteRunStore(db)
    run = Run(objective="o", tenant_id="acme")
    store.save(run)
    run.start(Plan.single("analyst", "o"))

    assert store.get(run.id) is run  # live object, current state
    assert store.list(tenant_id="acme")[0] is run
    assert SQLiteRunStore(db).get(run.id).status is RunStatus.PLANNING  # last write

    run.task("task-1").start()
    run.task("task-1").succeed("out", model="m", usage=run.usage)
    run.complete("out")
    store.update(run)

    stored = SQLiteRunStore(db).get(run.id)
    assert stored.status is RunStatus.COMPLETED and stored.output == "out"
    assert stored.task("task-1").status is TaskStatus.SUCCEEDED


def test_runs_survive_a_restart_and_interrupted_ones_fail(db, tmp_path):
    store = SQLiteRunStore(db)
    done = finished_run("acme")
    interrupted = Run(objective="o", tenant_id="acme")
    store.save(done)
    store.save(interrupted)
    interrupted.start(Plan.single("analyst", "o"))
    interrupted.task("task-1").start()
    store.update(interrupted)

    restarted_db = SQLiteDatabase(db.path)
    restarted = SQLiteRunStore(restarted_db)
    assert restarted.recover() == 1
    assert restarted.recover() == 0

    assert restarted.get(done.id).status is RunStatus.COMPLETED
    failed = restarted.get(interrupted.id)
    assert failed.status is RunStatus.FAILED and "interrupted" in failed.error
    assert failed.task("task-1").status is TaskStatus.FAILED
    assert restarted.get("missing") is None
    restarted_db.close()
