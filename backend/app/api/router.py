"""集中注册所有路由。"""
from fastapi import APIRouter
from app.api import task_ingest

from app.api import auth, issues, members, projects, reports, stats, tasks, tools, users, ai, checklist, exec_queue, devices, release, selectors, probe, api_env, perf, ai_eval, eval_queue, eval_judge, eval_export, eval_devices, eval_task, eval_report, feedback, release_checklist, runner_update, test_plan, hooks, requirement, ai_jobs, fail_cluster, rts, commander, record, modules

api_router = APIRouter()
from app.api import requirement_analysis
api_router.include_router(requirement_analysis.router)
from app.api import test_missions
api_router.include_router(test_missions.router)
api_router.include_router(auth.router)
from app.api import geelib_account
api_router.include_router(geelib_account.router)
api_router.include_router(projects.router)
api_router.include_router(members.router)
api_router.include_router(users.router)
api_router.include_router(task_ingest.router)
api_router.include_router(tasks.router)
api_router.include_router(reports.router)
api_router.include_router(stats.router)
api_router.include_router(issues.router)
api_router.include_router(tools.router)
api_router.include_router(ai.router)
api_router.include_router(ai_eval.router)
api_router.include_router(eval_queue.router)
api_router.include_router(eval_judge.router)
api_router.include_router(eval_export.router)
api_router.include_router(eval_devices.router)
api_router.include_router(eval_task.router)
api_router.include_router(eval_report.router)
api_router.include_router(checklist.router)
api_router.include_router(exec_queue.router)

from app.api import md_runs
api_router.include_router(md_runs.router)
api_router.include_router(devices.router)
api_router.include_router(release.router)
api_router.include_router(selectors.router)
api_router.include_router(probe.router)
api_router.include_router(api_env.router)
api_router.include_router(perf.router)
api_router.include_router(feedback.router)
api_router.include_router(release_checklist.router)
api_router.include_router(runner_update.router)
api_router.include_router(test_plan.router)
api_router.include_router(hooks.router)
api_router.include_router(requirement.router)
api_router.include_router(ai_jobs.router)
api_router.include_router(fail_cluster.router)
api_router.include_router(rts.router)
api_router.include_router(commander.router)

api_router.include_router(record.router)

api_router.include_router(modules.router)

from app.api import task_ledger
api_router.include_router(task_ledger.router)
api_router.include_router(task_ledger.public_router)
from app.api import verified_import
api_router.include_router(verified_import.router)

from app.api import verified_import_jobs
api_router.include_router(verified_import_jobs.router)

from app.api import selector_audit
api_router.include_router(selector_audit.router)

from app.api import signcheck
api_router.include_router(signcheck.router)
api_router.include_router(signcheck.hook_router)
