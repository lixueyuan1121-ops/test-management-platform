"""Create and check Nami Work file shares for published HTML digests."""
import re

import requests

from app.services import nami_deploy as nd

_API = 'https://api.so.n.cn'
_ID = re.compile(r'[pt][0-9a-f]{20}')
_SHARE_PREFIX = 'https://work.n.cn/sharefile/'
_SHARE_URL = re.compile(re.escape(_SHARE_PREFIX) + f'({_ID.pattern})/?')
_LEGACY_SHARE_URL = re.compile(rf'https://({_ID.pattern})\.work\.n\.cn/?')


def canonical_work_share_url(url):
    if isinstance(url, str):
        match = _SHARE_URL.fullmatch(url) or _LEGACY_SHARE_URL.fullmatch(url)
        if match:
            return _SHARE_PREFIX + match[1]
    return None


def _post(path, payload, *, authenticated=False):
    cookie = nd._read_cookie() if authenticated else ''
    headers = nd._signed_headers(path, cookie)
    if not authenticated:
        headers.pop('Cookie')
    try:
        response = requests.post(_API + path, params={'appsource': 'so'}, json=payload,
                                 headers=headers, timeout=(5, 20), allow_redirects=False)
        if response.status_code != 200:
            raise nd.NamiDeployError(f'分享接口返回 HTTP {response.status_code}')
        result = response.json()
    except (ValueError, requests.RequestException) as exc:
        raise nd.NamiDeployError('分享接口请求失败或响应无效') from exc
    if not isinstance(result, dict):
        raise nd.NamiDeployError('分享接口响应无效')
    if result.get('code') != 0:
        code = result.get('code')
        raise nd.NamiDeployError(f'分享接口未成功 (code={code if isinstance(code, int) else "unknown"})')
    if not isinstance(result.get('data'), dict):
        raise nd.NamiDeployError('分享接口缺少 data')
    return result['data']


def create_share(direct):
    if not nd.is_uploaded_html_url(direct):
        raise nd.NamiDeployError('需要官方日报 HTML 上传地址')
    item = dict(id=1, type='s3', conversation_id='', msg_id='', nid='index.html',
                url=direct, file_type='html', expire_seconds=0, file_name='index.html', preview=0)
    data = _post('/api/yp/share/gen', {'share_list': [item]}, authenticated=True)
    rows = data.get('result_list')
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise nd.NamiDeployError('缺少日报分享结果')
    row = rows[0]
    share_id = row.get('share_id')
    if (row.get('id') != 1 or row.get('type') != 's3' or row.get('status', 1) != 1 or row.get('expired_time', 0) != 0
            or row.get('is_expired') or not isinstance(share_id, str) or not _ID.fullmatch(share_id)):
        raise nd.NamiDeployError('分享接口未返回有效的日报 share_id')
    return _SHARE_PREFIX + share_id


def verify_share(url, direct):
    match = _SHARE_URL.fullmatch(url) if isinstance(url, str) else None
    if not match or not nd.is_uploaded_html_url(direct):
        raise nd.NamiDeployError('无效的日报分享地址')
    info = _post('/api/yp/share/info', {'share_id': match[1], 'inline_ext': 'html,htm'})
    if (info.get('type') != 's3' or info.get('url') != direct or info.get('file_type') != 'html'
            or info.get('file_name') != 'index.html' or info.get('expired_time') != 0):
        raise nd.NamiDeployError('分享信息未指向本次永久 HTML 日报')
    try:
        with requests.get(url, timeout=(5, 12), allow_redirects=False, stream=True) as response:
            mime = response.headers.get('Content-Type', '').partition(';')[0].strip().lower()
            if response.status_code != 200 or mime != 'text/html':
                raise nd.NamiDeployError(f'分享预览页不可用 (HTTP {response.status_code})')
    except requests.RequestException as exc:
        raise nd.NamiDeployError('分享预览页访问失败') from exc
