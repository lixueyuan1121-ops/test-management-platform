"""Compose a shareable management brief and its self-contained HTML edition."""
from collections import Counter, defaultdict
from datetime import timedelta
from html import escape
from pathlib import Path


STATUS = {
    "unassigned": "等待分配负责人", "pending": "待测", "testing": "正在测试",
    "waiting_fix": "等待开发修复", "regressing": "正在回归验证", "at_risk": "存在风险",
    "paused": "已暂停", "ready_online": "已完成测试，等待上线", "blocked": "跟进受阻",
    "online": "已上线", "closed": "已关闭",
}
PLATFORMS = (("app", "移动端"), ("pc", "PC 端"), ("other", "未分类项目"))
SHARED_STYLE = Path(__file__).resolve().parents[2] / "skill_adapters" / "feature_report.css"


def short(text, limit=52):
    text = " ".join((text or "").split()).rstrip("。；;")
    return text if len(text) <= limit else text[:limit - 1] + "…"


def task_sentence(work, project_name=""):
    task = work.task
    who = f"{short(project_name, 24)}的" if project_name else ""
    status = STATUS[task.status.value]
    if work.risk and task.affects_release:
        status += "，影响发版"
    elif work.risk and task.status.value not in ("blocked", "at_risk"):
        status += "，存在" + ("高风险" if task.risk_level == "red" else "风险")
    sentence = f"{who}「{short(task.title, 36)}」{status}。"
    feedback = next((row.summary for row in reversed(work.reports) if row.summary), "")
    note = (task.progress_note or feedback) if work.open else (task.conclusion or task.close_note or feedback)
    if note:
        sentence += short(note) + "。"
    if work.open and task.next_action:
        owner = f"由{short(work.action_owner, 16)}跟进，" if work.action_owner else ""
        sentence += f"下一步{owner}{short(task.next_action)}。"
    if work.open and task.feedback_due_at:
        sentence += f"最晚 {task.feedback_due_at:%m/%d %H:%M} 反馈。"
    return sentence


def risk_order(work):
    t = work.task
    return (not t.affects_release, t.status.value != "blocked", t.risk_level != "red", t.id)


def brief_for(projects):
    releases = [(p, r) for p in projects for r in p.releases]
    tasks = [(p, w) for p in projects for w in p.tasks]
    risks = [(p, w) for p, w in tasks if w.risk]
    online = [(p, w) for p, w in tasks if w.went_online]
    lines = []
    delivered_project = None
    if releases:
        p, r = max(releases, key=lambda pair: (pair[1].release_date, pair[1].id))
        version = " ".join(filter(None, [r.sub_product, r.version]))
        subject = short(p.name, 24)
        lead = f"{subject}发布了 {short(version, 32)}"
        if len(releases) > 1:
            lead = f"本周发版 {len(releases)} 次，最近一次为{short(subject + ' ' + version)}"
        lines.append(("本周交付", lead + (f"，{short(r.content)}。" if r.content and r.content.strip() else "。")))
        delivered_project = p.id
    elif online:
        p, w = max(online, key=lambda pair: pair[1].task.online_at)
        lines.append(("本周交付", f"{short(p.name, 24)}的「{short(w.task.title, 36)}」本周上线。"))
        delivered_project = p.id
    if risks:
        p, w = min(risks, key=lambda pair: risk_order(pair[1]))
        lines.append(("需关注", task_sentence(w, p.name if p.id != delivered_project else "")))
    else:
        # Prefer a reported outcome or progress update over a bare task title.
        candidates = [(p, w) for p, w in tasks if w.open] if lines else tasks
        if candidates:
            p, w = min(candidates, key=lambda pair: (not pair[1].weekly,
                       not bool(pair[1].reports or pair[1].task.progress_note or pair[1].task.conclusion),
                       not pair[1].open, -pair[1].task.id))
            lines.append(("当前进展", task_sentence(w, p.name if p.id != delivered_project else "")))
        elif not lines:
            counts = Counter()
            for project in projects:
                counts.update(project.evaluation_states)
            if counts:
                lines.append(("测评进展", evaluation_summary(counts)))
    return lines or [("本周记录", "本周暂无发版记录，平台也未记录任务或测评进展。")]


def evaluation_summary(counts):
    total = sum(counts.values())
    lead = f"本周跟进 {total} 次对话测评"
    if counts["done"] + counts["judged"] == total:
        return lead + "，已全部完成执行。"
    if counts["cancelled"] == total:
        return lead + "，相关执行均已取消。"
    if counts["pending"] == total:
        return lead + "，目前等待执行。"
    notes = []
    if counts["done"] or counts["judged"]:
        notes.append("已有执行完成")
    if counts["pending"] or counts["running"] or counts["judging"]:
        notes.append("仍有测评在推进")
    if counts["cancelled"]:
        notes.append("部分执行已取消")
    if counts["failed"]:
        notes.append("执行异常需复核")
    return "，".join([lead, *notes]) + "。"


def releases_section(project):
    if not project.releases:
        return ""
    rows = []
    for r in project.releases:
        name = " ".join(filter(None, [r.sub_product, r.version]))
        meta = " · ".join(str(x) for x in [r.channel, f"{r.req_count} 项需求" if r.req_count else ""] if x)
        content = escape(r.content or "未填写上线内容。")
        memo = f'<p class="meta">{escape(r.memo)}</p>' if r.memo else ""
        rows.append(f'<li><time>{r.release_date:%m/%d}</time><div><strong>{escape(name)}</strong>'
                    f'<span class="release-meta">{escape(meta)}</span><p>{content}</p>{memo}</div></li>')
    return '<section><h4>本周发版</h4><ul class="release-list">' + "".join(rows) + '</ul></section>'


# Each quantitative column has its own scale and unit. Overlapping task counts
# and test runs must never be added together to calculate a person's workload.
WORKLOAD_METRICS = (
    ("weekly_tasks", "本周跟进", "项"),
    ("ongoing", "当前待跟进", "项"),
    ("eval_runs", "新下发测评", "次"),
    ("hours", "登记工时", "小时"),
)


def chart_cell(person, key, label, unit, peak):
    value = getattr(person, key)
    recorded = key != "hours" or person.reports > 0
    number = int(value) if value == int(value) else value
    value_text = f"{number} {unit}" if recorded else "未填报"
    width = f"{value / peak:.2%}" if peak and recorded else "0%"
    note = f'<small>新分配 {person.assigned} 项</small>' if key == "weekly_tasks" and person.assigned else ""
    return (f'<td class="metric {key}"><span class="metric-label" aria-hidden="true">{label}</span>'
            f'<span class="reading">{value_text}</span><span class="bar-track" aria-hidden="true">'
            f'<i style="width:{width}"></i></span>{note}</td>')


def members_section(project):
    if not project.people:
        return ""
    active, quiet = [], []
    for _, person in sorted(project.people.items(), key=lambda item: (item[1].name, item[0])):
        if person.weekly_tasks or person.ongoing or person.reports or person.focus_areas:
            active.append(person)
        else:
            quiet.append(person.name)

    content = ['<section><h4>项目成员与分工</h4>']
    if active:
        peaks = {key: max(getattr(p, key) for p in active) for key, _, _ in WORKLOAD_METRICS}
        headers = "".join(f'<th scope="col">{label}</th>' for _, label, _ in WORKLOAD_METRICS)
        rows = []
        for person in active:
            focus = " · ".join(short(area, 24) for area in person.focus_areas)
            cells = "".join(chart_cell(person, key, label, unit, peaks[key]) for key, label, unit in WORKLOAD_METRICS)
            rows.append(f'<tr><th scope="row">{escape(person.name)}<small>{escape(focus)}</small></th>{cells}</tr>')
        content.append(f'<figure class="workload-chart"><figcaption>条长按本项目各列最高值折算</figcaption>'
                       f'<table aria-label="{escape(project.name)}成员工作量条形图"><thead><tr>'
                       f'<th scope="col">成员 / 主要分工</th>{headers}</tr></thead><tbody>{"".join(rows)}</tbody>'
                       f'</table></figure>')
    if quiet:
        content.append(f'<details><summary>本周暂无个人工作记录 · {len(quiet)} 人</summary>'
                       f'<p class="paragraph">{escape("、".join(quiet))}</p></details>')
    return "".join(content) + "</section>"


def project_html(project, start, end):
    weekly = sum(w.weekly for w in project.tasks)
    ongoing = sum(w.open for w in project.tasks)
    risks = sum(w.risk for w in project.tasks)
    facts = [f"发版 {len(project.releases)} 次", f"{weekly} 项任务有更新", f"{ongoing} 项待跟进"]
    if risks:
        facts.append(f"{risks} 项需关注")
    if project.archived:
        facts.append("项目已归档")
    status = "".join(f'<span class="status-pill">{fact}</span>' for fact in facts)
    content = [releases_section(project)]
    if project.evaluation_states:
        content.append(f'<section><h4>对话测评</h4><p class="paragraph">{evaluation_summary(project.evaluation_states)}</p></section>')
    content.append(members_section(project))
    if project.assigned_by_day:
        days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
        peak = max(project.assigned_by_day.values())
        chart = "".join(f'<li><time>{day:%m/%d}</time><meter min="0" max="{peak}" '
                        f'value="{project.assigned_by_day[day]}" aria-label="{day:%m/%d} 新分配任务"></meter>'
                        f'<span>{project.assigned_by_day[day]} 项</span></li>' for day in days)
        content.append(f'<details><summary>每日新分配任务</summary><ul class="trend">{chart}</ul></details>')
    return (f'<article id="project-{project.id}" class="version-block"><header class="version-head">'
            f'<div class="version-heading"><h3>{escape(project.name)}</h3>'
            f'<a class="back-overview" href="#overview">返回总览 ↑</a></div><div class="status-bar">{status}</div>'
            f'</header><div class="version-content">{"".join(content)}</div></article>')


def render_week(report):
    period = f"{report.start:%Y.%m.%d} — {report.end:%Y.%m.%d}"
    groups = defaultdict(list)
    for p in report.projects:
        if p.tasks or p.evaluation_states or p.releases or p.people:
            groups[p.platform or "other"].append(p)
    leads, sections, summary_lines = [], [], []
    for key, label in PLATFORMS:
        projects = groups[key]
        if not projects:
            continue
        brief = brief_for(projects)
        summary_lines.append(f"{label}｜" + "".join(sentence for _, sentence in brief))
        points = "".join(f'<div><dt>{kind}</dt><dd>{escape(sentence)}</dd></div>' for kind, sentence in brief)
        leads.append(f'<div class="lead"><a href="#platform-{key}">{label}</a><dl>{points}</dl></div>')
        articles = "".join(project_html(p, report.start, report.end) for p in projects)
        sections.append(f'<section class="attribution-region" id="platform-{key}" aria-labelledby="heading-{key}">'
                        f'<h2 class="region-title" id="heading-{key}">{label}</h2>{articles}</section>')
    empty = "本周暂无发版记录，平台也未记录任务或测评进展。"
    summary = "\n".join(summary_lines) or empty
    overview = "".join(leads) or f'<p class="paragraph">{empty}</p>'
    style = SHARED_STYLE.read_text(encoding="utf-8") + "\n" + Path(__file__).with_name("weekly_report.css").read_text(encoding="utf-8")
    title = "团队工作周报"
    html = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex,nofollow">
<title>{title} · {period}</title><style>{style}</style></head><body><main class="wrap weekly">
<header class="report-header"><time class="eyebrow">{period} · 北京时间</time><h1>{title}</h1></header>
<section id="overview" aria-labelledby="brief-title"><h2 id="brief-title">本周要点</h2>{overview}</section>
{''.join(sections)}<footer>统计范围为本周一至报告日。多人协作的任务在项目内计一次，个人工作量按参与人分别计算，工时按日报填报人归属。</footer>
</main></body></html>"""
    return {"title": f"{title}（{period}）", "summary": summary, "html": html}
