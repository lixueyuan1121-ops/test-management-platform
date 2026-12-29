"""Compose a shareable management brief and its self-contained HTML edition."""
from collections import defaultdict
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
ISSUE_SEVERITY = {"blocker": "阻塞", "major": "重要", "minor": "一般"}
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


def issue_summary(issues):
    total = len(issues)
    new = sum(item.new for _, item in issues)
    blockers = sum(getattr(item.issue.severity, "value", item.issue.severity) == "blocker" for _, item in issues)
    parts = [f"当前有 {total} 项未关闭遗留问题"]
    if new:
        parts.append(f"本周新增 {new} 项")
    if blockers:
        parts.append(f"其中阻塞级 {blockers} 项")
    return "，".join(parts) + "。"


def brief_for(projects):
    releases = [(p, r) for p in projects for r in p.releases]
    tasks = [(p, w) for p in projects for w in p.tasks]
    issues = [(p, issue) for p in projects for issue in p.issues]
    weekly_tasks = [(p, w) for p, w in tasks if w.weekly]
    risks = [(p, w) for p, w in weekly_tasks if w.risk]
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
    elif issues:
        lines.append(("需关注", issue_summary(issues)))
    else:
        # Prefer a reported outcome or progress update over a bare task title.
        candidates = [(p, w) for p, w in weekly_tasks if w.open] if lines else weekly_tasks
        if candidates:
            p, w = min(candidates, key=lambda pair: (not pair[1].weekly,
                       not bool(pair[1].reports or pair[1].task.progress_note or pair[1].task.conclusion),
                       not pair[1].open, -pair[1].task.id))
            lines.append(("当前进展", task_sentence(w, p.name if p.id != delivered_project else "")))
    return lines or [("本周记录", "本周暂无发版记录，平台也未记录任务进展。")]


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


# Each quantitative column has its own scale and unit.
WORKLOAD_METRICS = (
    ("weekly_tasks", "本周跟进", "项"),
    ("ongoing", "当前待跟进", "项"),
)


def chart_cell(person, key, label, unit, peak):
    value = getattr(person, key)
    width = f"{value / peak:.2%}" if peak else "0%"
    note = f'<small>新分配 {person.assigned} 项</small>' if key == "weekly_tasks" and person.assigned else ""
    return (f'<td class="metric {key}"><span class="metric-label" aria-hidden="true">{label}</span>'
            f'<span class="reading">{value} {unit}</span><span class="bar-track" aria-hidden="true">'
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
        metrics = WORKLOAD_METRICS
        peaks = {key: max(getattr(p, key) for p in active) for key, _, _ in metrics}
        headers = "".join(f'<th scope="col">{label}</th>' for _, label, _ in metrics)
        rows = []
        for person in active:
            focus = " · ".join(short(area, 24) for area in person.focus_areas)
            cells = "".join(chart_cell(person, key, label, unit, peaks[key]) for key, label, unit in metrics)
            rows.append(f'<tr><th scope="row">{escape(person.name)}<small>{escape(focus)}</small></th>{cells}</tr>')
        content.append(f'<figure class="workload-chart" style="--workload-columns:{len(metrics)}"><figcaption>条长按本项目各列最高值折算</figcaption>'
                       f'<table aria-label="{escape(project.name)}成员工作量条形图"><thead><tr>'
                       f'<th scope="col">成员 / 主要分工</th>{headers}</tr></thead><tbody>{"".join(rows)}</tbody>'
                       f'</table></figure>')
    if quiet:
        content.append(f'<details><summary>本周暂无个人工作记录 · {len(quiet)} 人</summary>'
                       f'<p class="paragraph">{escape("、".join(quiet))}</p></details>')
    return "".join(content) + "</section>"


def tasks_section(project):
    tasks = [work for work in project.tasks if work.weekly]
    if not tasks:
        return ""
    tasks.sort(key=lambda work: (not work.risk, not work.open, work.task.id))
    rows = "".join(f'<li>{escape(task_sentence(work))}</li>' for work in tasks)
    return f'<section><h4>本周任务进展</h4><ul class="task-list">{rows}</ul></section>'


def issues_section(project):
    if not project.issues:
        return ""
    severity_order = {"blocker": 0, "major": 1, "minor": 2}
    issues = sorted(
        project.issues,
        key=lambda item: (not item.new,
                          severity_order.get(getattr(item.issue.severity, "value", item.issue.severity), 9),
                          item.issue.id),
    )
    rows = []
    for item in issues:
        issue = item.issue
        severity = getattr(issue.severity, "value", issue.severity)
        meta = [ISSUE_SEVERITY.get(severity, severity)]
        if item.new:
            meta.append("本周新增")
        if item.owner_name:
            meta.append(f"负责人 {item.owner_name}")
        if issue.external_ref:
            meta.append(str(issue.external_ref))
        description = f'<p>{escape(short(issue.description))}</p>' if (issue.description or "").strip() else ""
        rows.append(f'<li><strong>{escape(short(issue.title, 52))}</strong>'
                    f'<span class="issue-meta">{" · ".join(escape(value) for value in meta)}</span>'
                    f'{description}</li>')
    return '<section><h4>遗留问题</h4><ul class="issue-list">' + "".join(rows) + '</ul></section>'


def project_html(project, start, end):
    weekly = sum(w.weekly for w in project.tasks)
    ongoing = sum(w.open for w in project.tasks)
    risks = sum(w.risk for w in project.tasks)
    facts = []
    if project.releases:
        facts.append(f"发版 {len(project.releases)} 次")
    if weekly:
        facts.append(f"{weekly} 项任务有更新")
    if ongoing:
        facts.append(f"{ongoing} 项待跟进")
    if risks:
        facts.append(f"{risks} 项需关注")
    if project.issues:
        facts.append(f"{len(project.issues)} 项遗留问题")
    if project.archived:
        facts.append("项目已归档")
    status = "".join(f'<span class="status-pill">{fact}</span>' for fact in facts)
    status_bar = f'<div class="status-bar">{status}</div>' if status else ""
    content = [releases_section(project), tasks_section(project), issues_section(project)]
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
            f'<a class="back-overview" href="#overview">返回总览 ↑</a></div>{status_bar}'
            f'</header><div class="version-content">{"".join(content)}</div></article>')


def render_week(report):
    period = f"{report.start:%Y.%m.%d} — {report.end:%Y.%m.%d}"
    groups = defaultdict(list)
    for p in report.projects:
        if p.tasks or p.releases or p.people or p.issues:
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
    empty = "本周暂无发版记录，平台也未记录任务进展。"
    summary = "\n".join(summary_lines) or empty
    overview = "".join(leads) or f'<p class="paragraph">{empty}</p>'
    style = SHARED_STYLE.read_text(encoding="utf-8") + "\n" + Path(__file__).with_name("weekly_report.css").read_text(encoding="utf-8")
    title = "纳米 Work测试团队工作周报"
    html = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex,nofollow">
<title>{title} · {period}</title><style>{style}</style></head><body><main class="wrap weekly">
<header class="report-header"><time class="eyebrow">{period} · 北京时间</time><h1>{title}</h1></header>
<section id="overview" aria-labelledby="brief-title"><h2 id="brief-title">本周要点</h2>{overview}</section>
{''.join(sections)}<footer>统计范围为本周一至报告日。本周任务进展仅包含本周有记录的任务，当前待跟进包含此前未结束任务。多人协作的任务在项目内计一次，个人工作量按参与人分别计算。</footer>
</main></body></html>"""
    return {"title": f"{title}（{period}）", "summary": summary, "html": html}
