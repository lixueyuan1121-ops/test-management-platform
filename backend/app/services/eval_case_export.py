"""Export the selected dialogue cases with portable references to their input files."""
import ipaddress
import json
import re
import socket
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import PurePosixPath
from urllib.parse import quote, unquote, urljoin, urlsplit

import urllib3

from app.services import feishu

_CHUNK = 128 * 1024
_MAX_ARCHIVE_INPUT = 512 * 1024 * 1024


def _block(value, language='text'):
    fence = '~' * max([3] + [len(m) + 1 for m in re.findall(r'~{3,}', value)])
    return f'{fence}{language}\n{value}\n{fence}'


def _label(value):
    return re.sub(r'([\\*_\[\]<>#\x60])', r'\\\1', ' '.join(value.split()))


def markdown(rows, project_name):
    lines = ['# ' + _label(project_name) + ' · 对话测评用例', '',
             '每条用例只发送「提问」中的内容。「预期结果」和「产物检查」用于回答后的判定。']
    sessions = {}
    for row in rows:
        group = (row['conversation_group'] or '').strip()
        key = (row['ai_task_id'], group) if group else row['id']
        sessions.setdefault(key, []).append(row)
    for cases in sessions.values():
        grouped = cases[0]['conversation_group'] and any((r['turn_index'] or 0) > 0 for r in cases)
        for row in sorted(cases, key=lambda r: r['turn_index'] or 0):
            lines.extend(['', f"## 用例 {row['id']} · {_label(row['title'])}", ''])
            if row['dimension']:
                lines.append('- 维度：' + _label(row['dimension']))
            if row['conversation_group']:
                lines.extend(['- 对话组：' + _label(row['conversation_group']), f"- 轮次（从 0 开始）：{row['turn_index'] or 0}"])
            if grouped and row['ai_task_id'] is not None:
                lines.append(f"- 来源批次：{row['ai_task_id']}")
            lines.append('- 同批次同组的用例按轮次在同一会话内执行' if grouped else '- 单独开启会话')
            for title, field in [('对话配置', 'dialog_options'), ('输入附件', 'attachments'), ('提问', 'prompt'),
                                 ('预期结果', 'expected'), ('产物检查', 'verification_rules')]:
                value = row[field]
                if value or field == 'prompt':
                    rendered = _block(value or '') if field in ('prompt', 'expected') else _block(
                        json.dumps(value, ensure_ascii=False, indent=2), 'json')
                    lines.extend(['', '### ' + title, '', rendered])
    return '\n'.join(lines) + '\n'


def filename(name):
    base = PurePosixPath(str(name or '').replace('\\', '/')).name
    base = re.sub(r'[<>:"|?*\x00-\x1f\x7f]', '_', base).strip().rstrip('. ') or 'attachment'
    if re.fullmatch(r'(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?', base, re.I):
        base = '_' + base
    if len(base.encode()) > 200:
        ext = PurePosixPath(base).suffix[:16]
        base = base.encode()[:180].decode(errors='ignore') + ext
    return base


@contextmanager
def _remote(url, bearer=None):
    # Connect to the public address we checked; verify TLS against the original host.
    for _ in range(6):
        parts = urlsplit(url)
        if parts.scheme not in ('https', 'http') or not parts.hostname or parts.username is not None or parts.password is not None:
            raise ValueError('附件下载地址无效')
        host = parts.hostname.encode('idna').decode()
        port = parts.port or (443 if parts.scheme == 'https' else 80)
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        if not addresses or any(not ipaddress.ip_address(entry[4][0]).is_global or
                                ipaddress.ip_address(entry[4][0]).is_multicast for entry in addresses):
            raise ValueError('外部附件须提供可公开下载的地址')
        ip = addresses[0][4][0]
        pool = (urllib3.HTTPSConnectionPool(ip, port, server_hostname=host, assert_hostname=host)
                if parts.scheme == 'https' else urllib3.HTTPConnectionPool(ip, port))
        with pool:
            headers = {'Host': parts.netloc, 'Accept-Encoding': 'identity'}
            if bearer:
                headers['Authorization'] = 'Bearer ' + bearer
            path = quote(parts.path or '/', safe="/%:@!$&'()*+,;=-._~")
            if parts.query:
                path += '?' + quote(parts.query, safe="/?%:@!$&'()*+,;=-._~")
            with pool.urlopen('GET', path, headers=headers, preload_content=False, redirect=False, retries=False,
                              timeout=urllib3.Timeout(connect=5, read=20)) as response:
                if response.status in (301, 302, 303, 307, 308) and response.headers.get('location'):
                    url = urljoin(url, response.headers['location'])
                    bearer = None
                    continue
                if response.status != 200:
                    raise ValueError(f'附件服务返回 HTTP {response.status}')
                yield response
                return
    raise ValueError('附件下载重定向过多')


@contextmanager
def open_attachment(attachment, project_id, input_root, platform_origins):
    url = attachment.get('url')
    if isinstance(url, str) and url:
        parts = urlsplit(url)
        if parts.netloc.lower() in platform_origins and parts.path.startswith('/uploads/eval_inputs/'):
            match = re.fullmatch(r'/uploads/eval_inputs/(\d+)/([a-f0-9]{48}\.bin)', parts.path)
            if not match or int(match[1]) != project_id:
                raise ValueError('附件不属于当前项目或文件地址无效')
            with (input_root / str(project_id) / match[2]).open('rb') as source:
                yield source
        else:
            with _remote(url) as source:
                yield source
    else:
        token = attachment.get('file_token')
        if not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', token):
            raise ValueError('缺少可下载的附件地址')
        if not feishu.is_configured():
            raise ValueError('平台未配置飞书附件读取权限')
        with _remote(f'{feishu._base()}/open-apis/drive/v1/medias/{token}/download', feishu._get_token()) as source:
            yield source


def archive(rows, project_id, project_name, input_root, platform_origins):
    out = tempfile.TemporaryFile()
    remaining = _MAX_ARCHIVE_INPUT
    try:
        with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED, compresslevel=1) as bundle:
            packaged = []
            for row in rows:
                files = []
                for index, attachment in enumerate(row['attachments'], 1):
                    if isinstance(attachment, str):
                        attachment = {'url': attachment}
                    if not isinstance(attachment, dict):
                        raise ValueError(f"用例 {row['id']} 的第 {index} 个附件格式无效")
                    name = attachment.get('name') or unquote(str(attachment.get('url') or '').split('?')[0].rsplit('/', 1)[-1])
                    name = filename(name)
                    path = f"attachments/{row['id']}/{index}/{name}"
                    try:
                        with open_attachment(attachment, project_id, input_root, platform_origins) as source, bundle.open(path, 'w') as target:
                            while chunk := source.read(_CHUNK):
                                remaining -= len(chunk)
                                if remaining < 0:
                                    raise ValueError('所选附件合计超过 512 MiB，请分批导出')
                                target.write(chunk)
                    except (ValueError, OSError, urllib3.exceptions.HTTPError) as exc:
                        reason = str(exc) if isinstance(exc, ValueError) else '文件缺失或下载失败'
                        raise ValueError(f"用例 {row['id']} 的附件「{name}」：{reason}") from None
                    files.append({'name': name, 'path': path})
                packaged.append({**row, 'attachments': files})
            bundle.writestr('对话测评用例.md', markdown(packaged, project_name))
        out.seek(0)
        return out
    except BaseException:
        out.close()
        raise
