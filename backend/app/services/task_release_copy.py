"""Turn a published digest's release items into plain-language messages."""
import json
import re
from collections import defaultdict
from html.parser import HTMLParser

from sqlalchemy import func
from sqlalchemy.orm import sessionmaker

from app.models import RequirementAnalysis, Task, TaskDigest, TestCase
from app.models.task_digest import TaskDigestPublication, TaskDigestReleaseCopy
from app.services import ai_jobs, generators
from app.services.task_digest_summary import collect


def release_items(content, *, positions=None):
    items = []
    version, section = None, ''
    current = None
    for index, line in enumerate(content.splitlines()):
        heading = re.fullmatch(r'##\s+(.+?)\s*', line)
        if heading:
            group = re.fullmatch(r'(.*?)\s*版本更新说明', heading[1])
            version = group[1].strip() if group else None
            section, current = '', None
        elif line.startswith('#') or re.fullmatch(r'\*\*.+\*\*', line):
            section, current = line.strip('#* ').strip(), None
        elif version is not None:
            item = re.match(r'^(\d+[.、]\s*|[-*+]\s+)(\S.*)', line)
            if item:
                current = dict(id=len(items) + 1, version=version, section=section,
                               marker=item[1], title=item[2].replace('**', ''), details=[])
                items.append(current)
                if positions is not None:
                    positions.append((index, []))
            elif current and line.strip() and not line.strip().startswith(('标签：', '标签:')):
                current['details'].append(line.strip().replace('**', ''))
                if positions is not None and not line.lstrip().startswith(('- ', '* ', '+ ')):
                    positions[-1][1].append(index)
    return items


class _ManualText(HTMLParser):
    """Read visible instructions from an uploaded manual without images or page code."""
    def __init__(self):
        super().__init__()
        self.hidden = 0
        self.parts = []
        self.remaining = 2400

    def handle_starttag(self, tag, attrs):
        if tag in ('head', 'script', 'style', 'svg', 'template'):
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag in ('head', 'script', 'style', 'svg', 'template'):
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        if not self.hidden and self.remaining > 0:
            text = ' '.join(data.split())[:self.remaining]
            if text:
                self.parts.append(text)
                self.remaining -= len(text) + 1


def attach_task_sources(db, digest, published_at, items):
    ids = json.loads(digest.task_ids)
    project = digest.project_id
    rows = db.query(Task.id, Task.target_version, func.substr(Task.title, 1, 1600),
                    func.substr(Task.description, 1, 1600), func.substr(Task.feature_description, 1, 1600)).filter(
        Task.project_id == project, Task.id.in_(ids), Task.updated_at <= published_at).all()
    refs = {key: dict(id=key, version=' '.join((version or '').split()), title=title, description=description,
                      feature=feature, steps=[]) for key, version, title, description, feature in rows}
    attach_references(items, refs)
    refs = {item['reference']['id']: item['reference'] for item in items if 'reference' in item}
    if not refs:
        return
    requirements = db.query(RequirementAnalysis.task_id, func.substr(RequirementAnalysis.source_text, 1, 2400)).filter(
        RequirementAnalysis.project_id == project, RequirementAnalysis.task_id.in_(refs),
        RequirementAnalysis.updated_at <= published_at).order_by(RequirementAnalysis.id.desc())
    for key, requirement in requirements:
        if requirement:
            refs[key].setdefault('requirement', requirement)
    cases = db.query(TestCase.task_id, func.substr(TestCase.steps, 1, 700), func.substr(TestCase.expected, 1, 400)).filter(
        TestCase.project_id == project, TestCase.task_id.in_(refs), TestCase.review_status == 'adopted',
        TestCase.created_at <= published_at).order_by(TestCase.id)
    for key, steps, expected in cases:
        if steps and len(refs[key]['steps']) < 3:
            refs[key]['steps'].append({'actions': steps, 'result': expected})
    manuals = db.query(Task.id, Task.feature_html).filter(
        Task.project_id == project, Task.id.in_(refs), Task.updated_at <= published_at,
        Task.feature_html_name.isnot(None)).yield_per(1)
    for key, html in manuals:
        if html:
            parser = _ManualText()
            try:
                parser.feed(html.decode('utf-8', errors='replace'))
                parser.close()
            except (ValueError, AssertionError):
                continue
            if parser.parts:
                refs[key]['manual'] = ' '.join(parser.parts)


def _words(text):
    text = re.sub(r'[\W_]+', '', text.casefold())
    return {text[i:i+2] for i in range(len(text)-1)}


def attach_references(items, refs):
    groups = defaultdict(list)
    for ref in refs.values():
        groups[ref['version']].append((_words(ref['title']), ref))
    for item in items:
        words = _words(item['title'])
        matches = []
        for other, ref in groups[item['version']]:
            common = len(words & other)
            if common:
                score = 2 * common / (len(words) + len(other))
                matches.append((score, ref))
        matches.sort(key=lambda pair: pair[0], reverse=True)
        if matches and matches[0][0] >= 0.45 and (len(matches) == 1 or matches[0][0] - matches[1][0] >= 0.12):
            item['reference'] = matches[0][1]


_PROMPT = """把下面日报的每条发版事项改写成可以直接发给普通用户的中文。日报标题、说明和子项决定本次发布范围。
平台会逐字保留原编号和原标题。只生成标题下一行的解释，不输出标题或编号。一项含多个独立功能时，每个功能用一行简短说明。
每项写一至三句：先说用户现在能做什么，或之前遇到的具体问题有什么变化。有明确操作时写出入口、动作和可见结果。
保留平台、限制、例外和每个独立子功能；已知问题仍是已知问题。没有操作依据时直接说变化，不猜按钮、路径或上线状态。
reference 是该任务的参考材料，仅采用与本条吻合的需求和用户操作，不把计划、测试预期或其他功能写成此次完成的改动。
一句能说清就用一句，直接从使用场景写起；避免先复述标题，再换句话说一遍。写“在账单页选好月份再导出，文件里就只有这个月的账单”，避免“支持筛选态”“已完成优化”。保留产品实际按钮名。不要带测试账号、内部链接、人员、工单或日志。
例如原需求是‘权限变更后列表未刷新’，且操作记录确认移除成员后列表即时更新，可以写成‘移除成员后，成员列表会立即更新，无需手动刷新。’
仅返回 JSON 对象 {"items":[{"id":数字,"text":"完整的用户说明"}]}。每个输入 ID 恰好出现一次。"""


def rewrite(items, engine):
    rewritten = {}
    # Limit both source size and item count per model call, without dropping items.
    batches, batch, size = [], [], 0
    for item in items:
        n = len(json.dumps(item, ensure_ascii=False))
        if batch and (len(batch) >= 16 or n + size > 24000):
            batches.append(batch)
            batch, size = [], 0
        batch.append(item)
        size += n
    if batch:
        batches.append(batch)
    for batch in batches:
        prompt = _PROMPT + '\n' + json.dumps(batch, ensure_ascii=False)
        expected = {item['id'] for item in batch}
        for attempt in range(2):
            try:
                result = collect(engine, prompt).get('items')
                if not isinstance(result, list) or len(result) != len(batch):
                    raise ValueError
                texts = {}
                for row in result:
                    if not isinstance(row, dict) or type(row.get('id')) is not int or not isinstance(row.get('text'), str):
                        raise ValueError
                    value = '\n'.join(' '.join(line.split()) for line in row['text'].splitlines() if line.strip())
                    if not value or len(value) > 2500 or re.search(r'https?://', value, re.I):
                        raise ValueError
                    texts[row['id']] = value
                if set(texts) != expected:
                    raise ValueError
                rewritten.update(texts)
                break
            except ValueError:
                if attempt:
                    raise ValueError('发布文案未完整覆盖原需求，请重试') from None
                prompt += '\n上次结果不完整，请逐项核对 ID 和文案后重新返回。'
    return rewritten


def format_release_copy(title, items, texts):
    lines, previous = [], None
    for item in items:
        if lines:
            lines.append('')
        version = (item['version'] + ' 版本更新说明').strip()
        section = item['section']
        if previous is None or version != previous[0]:
            if not title.endswith(version):
                lines.append(version)
        if (version, section) != previous and section and section != '更新内容':
            lines.append(section)
        lines.append(item['marker'] + item['title'])
        lines.extend('   ' + line for line in texts[item['id']].splitlines())
        previous = (version, section)
    return '\n'.join(lines)


def run_copy_job(db, job):
    from app.api.task_ledger import source_hash
    publication = db.get(TaskDigestPublication, job.ref_id)
    digest = db.get(TaskDigest, publication.digest_id)
    if source_hash(digest) != publication.source_sha256:
        raise ValueError('日报已更新，请重新打开发布内容')
    items = release_items(digest.content)
    attach_task_sources(db, digest, publication.created_at, items)
    key, title, provider = publication.id, digest.title, job.provider
    factory = sessionmaker(bind=db.get_bind())
    db.rollback()
    texts = rewrite(items, generators.get_provider(provider))
    body = format_release_copy(title, items, texts)

    def persist(session):
        session.merge(TaskDigestReleaseCopy(publication_id=key, body=body))
        session.commit()
        return [], None

    ai_jobs._persist_with_retry(persist, factory)
    return {'publication_id': key}


ai_jobs.register_handler('task_release_copy', run_copy_job)
