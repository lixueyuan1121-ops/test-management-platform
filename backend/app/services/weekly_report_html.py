"""A self-contained, mobile-friendly HTML edition and its plain-text cover note."""
from datetime import timedelta
from html import escape
from pathlib import Path


STATUS = {
    "unassigned": "等待分配负责人", "pending": "等待开始测试", "testing": "正在测试",
    "waiting_fix": "等待开发修复", "regressing": "正在回归验证", "at_risk": "存在风险",
    "paused": "已暂停", "ready_online": "测试完成，等待上线", "blocked": "跟进受阻",
    "online": "已上线", "closed": "已关闭",
}


EVAL_STATUS = {
    "pending": "排队", "running": "执行中", "judging": "判定中", "done": "执行完成",
    "judged": "已判定", "failed": "执行失败", "cancelled": "已取消",
}


def short(text, limit=44):
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def release_name(project, release):
    return " ".join(filter(None, [project.name, release.sub_product, release.version]))


def summary_for(report):
    weekly = sum(w.weekly for p in report.projects for w in p.tasks)
    active = sum(w.open for p in report.projects for w in p.tasks)
    evals = sum(p.eval_runs for p in report.projects)
    releases = [(p, r) for p in report.projects for r in p.releases]
    releases.sort(key=lambda pair: (pair[1].release_date, pair[1].id), reverse=True)
    risks = [(p, w) for p in report.projects for w in p.tasks if w.risk]
    risks.sort(key=lambda pair: (not pair[1].task.affects_release, pair[1].task.risk_level != "red",
                                 pair[1].task.status.value != "blocked", pair[1].task.id))
    assigned = sum(report.assigned_by_day.values())
    first = f"本周共有 {weekly} 项任务有新记录，其中 {assigned} 项是本周新分配的。" if weekly else "本周任务台账暂无新记录。"
    delivered = [w for p in report.projects for w in p.tasks if w.went_online]
    if delivered:
        first += f"台账记录了 {len(delivered)} 项上线，包括「{short(delivered[0].task.title)}」。"
    if evals:
        first += f"团队还下发了 {evals} 次对话测评。"
    if releases:
        p, r = releases[0]
        shipped = f"已登记 {len(releases)} 次发版，最近一次是 {short(release_name(p, r))}"
        shipped += f"，上线内容包括「{short(r.content)}」。" if r.content and r.content.strip() else "。"
    else:
        shipped = "本周暂无发版记录。"
    followup = f"目前还有 {active} 项测试任务待跟进。" if active else "目前没有待跟进的测试任务。"
    if risks:
        p, w = risks[0]
        followup = f"当前有 {active} 项测试任务待跟进，其中 {len(risks)} 项需关注。{short(p.name)}的「{short(w.task.title)}」"
        followup += "已标记影响发版" if w.task.affects_release else STATUS[w.task.status.value]
        action = w.task.next_action or w.task.progress_note
        followup += f"，{short(action)}。" if action else "。"
    elif active:
        p, w = next((p, w) for p in report.projects for w in p.tasks if w.open)
        followup += f"{short(p.name)}的「{short(w.task.title)}」{STATUS[w.task.status.value]}。"
    return "\n".join([shipped, first, followup])


def task_html(work):
    task = work.task
    badges = [STATUS[task.status.value]]
    if work.went_online:
        badges.append("本周上线")
    if work.risk:
        if task.affects_release:
            badges.append("影响发版")
        if task.risk_level in ("red", "yellow"):
            badges.append("高风险" if task.risk_level == "red" else "需关注")
    if not work.weekly:
        badges.append("跨周待跟进")
    meta = [work.owners, f"{task.assigned_date:%m/%d} 分配"]
    if task.target_version:
        meta.append(f"计划版本 {task.target_version}")
    if task.module:
        meta.append(task.module)
    lines = []
    for label, value in [("进展", task.progress_note), ("结论", task.conclusion), ("关闭原因", task.close_note),
                         ("下一步", task.next_action), ("跟进人", task.action_owner),
                         ("预计完成", task.expected_completion),
                         ("最晚反馈", task.feedback_due_at)]:
        if value:
            lines.append(f"<p><b>{label}</b>　{escape(str(value))}</p>")
    for row in work.reports:
        if row.summary:
            lines.append(f"<p><b>{row.report_date:%m/%d} 反馈</b>　{escape(row.summary)}</p>")
    return (f'<li><span class="state">{" · ".join(badges)}</span><strong>{escape(task.title)}</strong>'
            f'<small>{escape(" · ".join(meta))}</small>{"".join(lines)}</li>')


def project_html(project):
    ongoing = sum(w.open for w in project.tasks)
    risks = sum(w.risk for w in project.tasks)
    status = "项目已归档。" if project.archived else f"{ongoing} 项待跟进，{risks} 项需关注。"
    sections = [f'<article><h3>{escape(project.name)}</h3><p>{status}'
                f'本周下发 {project.eval_runs} 次对话测评。</p>']
    priority = next((w for w in project.tasks if w.open and w.task.affects_release),
                    next((w for w in project.tasks if w.risk), None))
    if priority:
        task = priority.task
        note = f"「{short(task.title)}」{STATUS[task.status.value]}，测试负责人为{priority.owners}。"
        if task.next_action:
            owner = f"（{task.action_owner}跟进）" if task.action_owner else ""
            note += f"下一步{owner}：{short(task.next_action, 80)}"
        sections.append(f"<p>{escape(note)}</p>")
    for title, tasks in [
        ("需要关注", [w for w in project.tasks if w.risk]),
        ("本周有记录", [w for w in project.tasks if w.weekly and not w.risk]),
        ("跨周跟进，本周暂无更新", [w for w in project.tasks if not w.weekly and not w.risk]),
    ]:
        if tasks:
            sections.append(f'<details><summary>{title} · {len(tasks)} 项</summary><ul class="tasks">')
            for w in tasks:
                sections.append(task_html(w))
            sections.append("</ul></details>")
    if project.evaluations:
        sections.append('<h4>对话测评进展</h4><ul>')
        for name, counts in project.evaluations.items():
            states = "，".join(f"{label} {counts[state]} 次" for state, label in EVAL_STATUS.items() if counts[state])
            sections.append(f"<li><strong>{escape(name)}</strong>{states}</li>")
        sections.append("</ul>")
    sections.append("</article>")
    return "".join(sections)


def render_week(report):
    period = f"{report.start:%Y.%m.%d} — {report.end:%Y.%m.%d}"
    summary = summary_for(report)
    people = []
    for person in report.people:
        hours = f"{person.hours:g} 小时" if person.reports else "未填报"
        people.append("<tr>" + "".join(f"<td>{escape(str(cell))}</td>" for cell in [
            person.name, person.weekly_tasks, person.assigned, person.ongoing, person.eval_runs, hours,
            "、".join(short(name, 20) for name in person.highlights) or "—"]) + "</tr>")
    timeline = []
    for project in report.projects:
        for r in project.releases:
            meta = [f"{r.req_count} 项需求"]
            if r.channel:
                meta.append(r.channel)
            item = (f'<li><time>{r.release_date:%m/%d}</time><div><strong>{escape(release_name(project, r))}</strong>'
                    f'<small>{escape(" · ".join(meta))}</small><p>{escape(r.content or "尚未填写上线内容。")}</p>'
                    + (f'<p>备注　{escape(r.memo)}</p>' if r.memo else "") + '</div></li>')
            timeline.append((r.release_date, r.id, item))
    bars = []
    peak = max([1, *report.assigned_by_day.values()])
    for i in range((report.end - report.start).days + 1):
        day = report.start + timedelta(days=i)
        count = report.assigned_by_day[day]
        bars.append(f'<div class="day"><span>{day:%m/%d}</span><div class="track">'
                    f'<i style="width:{count / peak:.1%}"></i></div><b>{count} 项</b></div>')
    projects = [project_html(p) for p in report.projects if p.tasks or p.releases or p.evaluations]
    stylesheet = Path(__file__).with_name("weekly_report.css").read_text(encoding="utf-8")
    title = "团队工作周报"
    html = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title} · {period}</title>
<style>{stylesheet}</style></head><body><main>
<header><time>{period} · 北京时间</time><h1>{title}</h1>
{''.join('<p>' + escape(line) + '</p>' for line in summary.splitlines())}</header>
<section><h2>本周发版</h2>{'<ul class="releases">' + ''.join(item for _, _, item in sorted(timeline, reverse=True)) + '</ul>' if timeline else '<p>本周暂无发版记录。</p>'}</section>
<section><h2>成员工作量</h2><p>本周有分配、更新、终态变更或日报反馈的任务按负责人归集。多人协作时每人各计一项，团队合计按任务去重。工时按日报填报人统计。</p>
{('<div class="scroll"><table><thead><tr><th>成员</th><th>本周有记录</th><th>其中新分配</th><th>当前待跟进</th><th>下发测评次数</th><th>登记工时</th><th>涉及事项举例</th></tr></thead><tbody>' + ''.join(people) + '</tbody></table></div>') if people else '<p>暂无成员或工作记录。</p>'}
<figure><figcaption>每日新分配任务</figcaption>{''.join(bars)}</figure></section>
<section><h2>项目进展与下一步</h2>{''.join(projects) or '<p>暂无需要跟进的项目或本周工作记录。</p>'}</section>
</main></body></html>"""
    return {"title": f"{title}（{period}）", "summary": summary, "html": html}
