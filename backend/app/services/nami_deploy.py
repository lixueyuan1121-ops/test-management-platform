"""Nami 静态部署:把综合评价 HTML 上传到 n.cn 网关、换成公网短链(zhaomi.cn/ns.chat.360.cn)。

移植自 skill `nami-static-deploy` 的 deploy-static-zip.py(www.n.cn 上传 + get_short 取短链),
搬进后端服务以便一条龙无人值守时也能出短链。与原脚本的差异:
  · 用 requests(平台已依赖)替代 urllib;
  · **平台名用 platform.system()**——原脚本 os.uname() 在 Windows(线上部署形态)会 AttributeError;
  · cookie / cloud_config 路径可经 .env 配置(NAMI_COOKIE_PATH / NAMI_CLOUD_CONFIG_PATH),
    缺省读取当前 Nami Work 的配套配置；旧版安装沿用 ~/.openclaw/workspace/config。

失败(缺凭据/cookie 过期/网关错)一律抛 NamiDeployError,调用方回落自托管 /r/<code>,不阻断一条龙。
凭据在服务器上不存在或过期时,is_configured() 返回 False,调用方直接跳过(不发无谓请求)。
"""
import hashlib
import io
import json
import logging
import os
import platform
import random
import re
import uuid
import zipfile
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit

import requests

from app.core.config import settings

logger = logging.getLogger("test_platform")

_GATEWAY = "https://www.n.cn"
_UPLOAD_API_PATH = "/api/s3/upload/zip"
_UPLOAD_API_URL = f"{_GATEWAY}{_UPLOAD_API_PATH}?appsource=so"
_SHORT_API_URL = f"{_GATEWAY}/api/get_short?appsource=so"
_UA = "Mozilla/5.0 (Nami Static Deploy Backend)"
_TIMEOUT = 30


class NamiDeployError(Exception):
    """部署/取短链失败(缺凭据、cookie 过期、网关错误等)。调用方应回落自托管短链。"""


class NamiMissingReport(NamiDeployError):
    """A stored URL is gone or serves different bytes than the saved snapshot."""


class NamiAuthError(NamiDeployError):
    """Provider explicitly rejected authentication; other failures must not relogin."""


def _default_config_dir() -> Path:
    legacy = Path.home() / ".openclaw/workspace/config"
    # Keep partial server overrides paired with their original default.
    if settings.NAMI_COOKIE_PATH or settings.NAMI_CLOUD_CONFIG_PATH:
        return legacy
    home = Path(os.environ.get("NAMIWORK_HOME") or Path.home()).expanduser()
    state = Path(os.environ.get("NAMIWORK_STATE_DIR") or home / ".namiwork").expanduser()
    current = state / "workspace/config"
    if (current / ".cookie.json").is_file() and (current / "cloud_config.json").is_file():
        return current
    return legacy


def _cookie_path() -> Path:
    return Path(settings.NAMI_COOKIE_PATH or _default_config_dir() / ".cookie.json").expanduser()


def _cloud_config_path() -> Path:
    return Path(settings.NAMI_CLOUD_CONFIG_PATH or _default_config_dir() / "cloud_config.json").expanduser()


def is_configured() -> bool:
    """cookie 文件存在即认为"可尝试"(能否成功仍取决于 cookie 是否过期,失败再回落)。"""
    try:
        return _cookie_path().is_file()
    except OSError:
        return False


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise NamiDeployError(f"读取 {path} 失败:{e}")


def _extract_cookie_value(node) -> str:
    """从 cookie 配置(可能是字符串/字典/嵌套/列表)里抠出 "k=v; k2=v2" 形态 cookie。移植自 skill。"""
    if isinstance(node, str):
        c = node.strip()
        if c and "=" in c:
            return c
    if isinstance(node, dict):
        for key in ("cookie", "Cookie"):
            v = node.get(key)
            if isinstance(v, str) and v.strip():
                return v.strip()
        if node and all(isinstance(k, str) and isinstance(v, str) for k, v in node.items()):
            return "; ".join(f"{k}={v}" for k, v in node.items())
        for v in node.values():
            c = _extract_cookie_value(v)
            if c:
                return c
    if isinstance(node, list):
        for item in node:
            c = _extract_cookie_value(item)
            if c:
                return c
    return ""


def _read_cookie() -> str:
    cookie = _extract_cookie_value(_read_json(_cookie_path()))
    if not cookie:
        raise NamiDeployError(f"cookie 未在 {_cookie_path()} 中找到")
    return cookie


def _read_vm_id() -> str:
    """读 vm_id(取短链接口需要);读不到返回空串(调用方退回目录 URL 而非短链)。

    读空的具体原因打 warning——这是"短链变长目录 URL"最常见的根因(cloud_config 缺失/
    字段名变了/isProd 非布尔),否则会被静默吞掉无从排障。
    """
    path = _cloud_config_path()
    try:
        data = _read_json(path)
    except NamiDeployError as e:
        logger.warning("nami cloud_config 读取失败(%s):%s", path, e)
        return ""
    if not isinstance(data, dict):
        logger.warning("nami cloud_config 非对象(%s),无法取 vm_id", path)
        return ""
    raw = data.get("vm_id")
    is_prod = data.get("isProd")
    if not isinstance(raw, str) or not raw.strip() or not isinstance(is_prod, bool):
        logger.warning("nami cloud_config 缺 vm_id 或 isProd 非布尔(%s):vm_id=%r isProd=%r(类型 %s)",
                       path, raw, is_prod, type(is_prod).__name__)
        return ""
    return f"{'p' if is_prod else 't'}{raw.strip()}"


def _md5(v: str) -> str:
    return hashlib.md5(v.encode("utf-8")).hexdigest()


def _signed_headers(api_path: str, cookie: str) -> dict:
    """网关动态签名头(与 skill 一致)。平台名用 platform.system()——Windows 无 os.uname()。"""
    access_token = str(uuid.uuid4())
    timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
    zm_nonce = "".join(str(random.randint(0, 9)) for _ in range(16))
    zm_ua = _md5(_UA)
    zm_token = _md5("".join(["H5", timestamp, "1.3", access_token, zm_ua, api_path, zm_nonce]))
    return {
        "device-platform": "H5", "timestamp": timestamp, "zm-ver": "1.3",
        "access-token": access_token, "zm-token": zm_token, "zm-ua": zm_ua,
        "zm-nonce": zm_nonce, "nami-platform": platform.system().lower(),
        "func-ver": "1", "Request-Id": str(uuid.uuid4()), "Header-Tid": uuid.uuid4().hex,
        "cloud_src": "video", "Accept": "application/json", "Cookie": cookie,
    }


def _html_to_zip_bytes(html: str) -> bytes:
    """把 HTML 文本打成 index.html 在根层的 zip(网关只收 zip;不落地临时文件)。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("index.html", html)
    return buf.getvalue()


def _extract_uploaded_url(resp: dict) -> str:
    """从上传响应取目录级 URL(短链接口要不带 /index.html 的 base_url)。移植自 skill。"""
    if resp.get("code") == 110005:
        raise NamiAuthError("Nami 登录态已失效")
    if resp.get("code") != 0:
        raise NamiDeployError(f"上传失败:code={resp.get('code')} msg={resp.get('msg')}")
    data = resp.get("data")
    if not isinstance(data, dict):
        raise NamiDeployError("上传响应缺 data")
    base_url = data.get("base_url")
    if isinstance(base_url, str) and base_url.strip():
        return base_url.strip()
    up_urls = data.get("up_urls")
    if isinstance(up_urls, list):
        entries = [x.strip() for x in up_urls if isinstance(x, str) and x.strip()]
        if entries:
            url = entries[0]
            return url[:-len("/index.html")] if url.endswith("/index.html") else url
    up_url = data.get("up_url")
    if isinstance(up_url, str) and up_url.strip():
        return up_url.strip()
    raise NamiDeployError("上传响应无可用 URL(base_url/up_urls/up_url 皆空)")


def _upload(html: str, cookie: str) -> str:
    boundary = f"----WebKitFormBoundary{uuid.uuid4().hex}"
    file_bytes = _html_to_zip_bytes(html)
    pre = ("\r\n".join([
        f"--{boundary}", 'Content-Disposition: form-data; name="source_type"', "", "static",
        f"--{boundary}",
        'Content-Disposition: form-data; name="up_file"; filename="report.zip"',
        "Content-Type: application/zip", "",
    ]) + "\r\n").encode("utf-8")
    body = pre + file_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")
    headers = _signed_headers(_UPLOAD_API_PATH, cookie)
    headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    try:
        r = requests.post(_UPLOAD_API_URL, data=body, headers=headers, timeout=_TIMEOUT)
    except requests.RequestException as e:
        raise NamiDeployError(f"上传网络异常:{e}")
    if r.status_code == 401:
        raise NamiAuthError("Nami 登录态已失效")
    if r.status_code != 200:
        raise NamiDeployError(f"上传 HTTP {r.status_code}:{r.text[:200]}")
    try:
        return _extract_uploaded_url(r.json())
    except ValueError:
        raise NamiDeployError(f"上传响应非 JSON:{r.text[:200]}")


def _get_short(vm_id: str, base_url: str, cookie: str) -> str:
    try:
        r = requests.post(_SHORT_API_URL, json={"vm_id": vm_id, "base_url": base_url},
                          headers={"Content-Type": "application/json", "cookie": cookie},
                          timeout=15)
    except requests.RequestException as e:
        raise NamiDeployError(f"取短链网络异常:{type(e).__name__}")
    if r.status_code == 401:
        raise NamiAuthError("取短链登录态已失效 (HTTP 401)")
    if r.status_code != 200:
        raise NamiDeployError(f"取短链 HTTP {r.status_code}")
    try:
        data = r.json()
    except ValueError:
        raise NamiDeployError("取短链响应非 JSON")
    if isinstance(data, dict) and data.get("code") == 110005:
        raise NamiAuthError("取短链登录态已失效 (code=110005)")
    if not isinstance(data, dict) or data.get("code") != 0:
        code = data.get("code") if isinstance(data, dict) else "?"
        safe_code = code if isinstance(code, int) else "unknown"
        raise NamiDeployError(f"取短链失败:code={safe_code}")
    short = data.get("data", {}).get("shor_url") if isinstance(data.get("data"), dict) else ""
    if not is_short_url(short):
        raise NamiDeployError("取短链响应未返回有效的 zhaomi.cn 短链")
    return short.strip()


def _short_with_recovery(vm_id: str, base_url: str, cookie: str) -> str:
    try:
        return _get_short(vm_id, base_url, cookie)
    except NamiAuthError as exc:
        logger.warning("%s；尝试恢复服务端登录态", exc)
        from app.services.nami_auth_recovery import renew_cookie
        # Recovery validates against this same uploaded report and returns its URL.
        _, short = renew_cookie(cookie, probe_base_url=base_url, vm_id=vm_id)
        return short


def is_short_url(url: str | None) -> bool:
    """只认 HTTPS 的 zhaomi.cn 子域名首页，不把上传目录或任意 URL 当作短链。"""
    if not isinstance(url, str):
        return False
    try:
        parsed = urlsplit(url.strip())
        return bool(parsed.scheme == 'https' and
                    re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.zhaomi\.cn', parsed.netloc) and
                    parsed.path in ('', '/') and not parsed.query and not parsed.fragment)
    except ValueError:
        return False


def verify_short_html(url: str, expected_hash: str, max_bytes: int) -> None:
    """Read the public page as a recipient and compare it with the saved HTML."""
    if not is_short_url(url):
        raise NamiDeployError("无效的 HTML 分享短链")
    verify_public_html(url, expected_hash, max_bytes)


def is_uploaded_html_url(url: str | None) -> bool:
    return isinstance(url, str) and bool(re.fullmatch(
        r'https://ns\.chat\.360\.cn/zhaomi-so/client-up/[A-Za-z0-9_-]+/index\.html', url))


def verify_public_html(url: str, expected_hash: str, max_bytes: int) -> None:
    if not (is_short_url(url) or is_uploaded_html_url(url)):
        raise NamiDeployError("无效的公开 HTML 地址")
    target = url
    try:
        for _ in range(4):
            with requests.get(target, timeout=(5, 12), stream=True, allow_redirects=False) as response:
                if response.is_redirect:
                    target = urljoin(target, response.headers["Location"])
                    parts = urlsplit(target)
                    if not (is_short_url(target) or
                            (parts.scheme == "https" and parts.netloc == "ns.chat.360.cn")):
                        raise NamiDeployError("分享服务返回了不支持的跳转地址")
                    continue
                if response.status_code != 200:
                    trace = response.headers.get("x-trace-id", "")
                    trace = trace if re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", trace) else "-"
                    error = NamiMissingReport if response.status_code in (404, 410) else NamiDeployError
                    raise error(f"分享服务返回 HTTP {response.status_code} (trace={trace})")
                mime = response.headers.get("Content-Type", "").partition(";")[0].strip().lower()
                if mime not in ("text/html", "application/xhtml+xml"):
                    raise NamiDeployError("分享链接返回的文件类型不是 HTML")
                if response.headers.get("Content-Disposition", "").partition(";")[0].strip().lower() == "attachment":
                    raise NamiDeployError("分享服务返回下载附件")
                digest, size = hashlib.sha256(), 0
                for chunk in response.iter_content(65536):
                    size += len(chunk)
                    if size > max_bytes:
                        raise NamiMissingReport("分享页面超过预期大小")
                    digest.update(chunk)
                if digest.hexdigest() != expected_hash:
                    raise NamiMissingReport("分享页面与本次发布的 HTML 不一致")
                return
        raise NamiDeployError("分享链接跳转次数过多")
    except (requests.RequestException, ValueError) as exc:
        raise NamiDeployError(f"分享链接访问失败 ({type(exc).__name__})") from exc


def shorten_uploaded_url(url: str) -> str:
    """为已经上传的 HTML 换短链；重试不重新上传同一份报告。"""
    if is_short_url(url):
        return url
    try:
        parsed = urlsplit(url)
        if (parsed.scheme != 'https' or parsed.netloc != 'ns.chat.360.cn' or
                not parsed.path.startswith('/zhaomi-so/client-up/') or parsed.query or parsed.fragment):
            raise ValueError('不是已有静态报告的上传地址')
        path = parsed.path.rstrip('/')
        if path.endswith('/index.html'):
            path = path[:-len('/index.html')]
        if not re.fullmatch(r'/zhaomi-so/client-up/[A-Za-z0-9_-]+', path):
            raise ValueError('静态报告目录格式错误')
        base_url = urlunsplit((parsed.scheme, parsed.netloc, path, '', ''))
    except (TypeError, ValueError):
        raise NamiDeployError('无法为此地址生成 Nami 短链') from None
    vm_id = _read_vm_id()
    if not vm_id:
        raise NamiDeployError('短链配置缺少有效 vm_id')
    return _short_with_recovery(vm_id, base_url, _read_cookie())


def _dir_index_url(base_url: str) -> str:
    """目录级 URL 裸访问是 404(网关无目录索引),必须补 /index.html 才可打开。"""
    u = base_url.rstrip("/")
    return u if u.endswith("/index.html") else u + "/index.html"


def deploy_html(html: str, *, prefer_shortlink: bool | None = None) -> str:
    """把 HTML 部署为公网可访问链接,返回 URL。失败抛 NamiDeployError(调用方回落自托管)。

    默认返回 <目录URL>/index.html 直链(裸目录 URL 是 404,必须带 index.html 才可点开)。
    由 NAMI_SHORTLINK_ENABLED 或调用方 prefer_shortlink 决定是否换 zhaomi.cn 短链（需 vm_id）——取短链接口
    吃 n.cn 登录态(约 7 天过期,过期报 110005 Unauthorized;上传不受影响),失败仍回落直链。
    """
    if not html or not html.strip():
        raise NamiDeployError("HTML 为空,不部署")
    cookie = _read_cookie()
    try:
        base_url = _upload(html, cookie)
    except NamiAuthError:
        from app.services.nami_auth_recovery import renew_cookie
        cookie, _ = renew_cookie(cookie)
        base_url = _upload(html, cookie)  # Retry once only; never recurse.
    short_enabled = settings.NAMI_SHORTLINK_ENABLED if prefer_shortlink is None else prefer_shortlink
    if not short_enabled:
        return _dir_index_url(base_url)
    vm_id = _read_vm_id()
    if not vm_id:
        # vm_id 读不到 → 无法调取短链接口,退回 index.html 直链。记因便于排障。
        logger.warning("nami 取短链跳过:vm_id 读取为空(见 %s),退回直链 %s",
                       _cloud_config_path(), _dir_index_url(base_url))
        return _dir_index_url(base_url)
    try:
        return _short_with_recovery(vm_id, base_url, cookie)
    except NamiDeployError as e:
        logger.warning("nami 取短链失败(%s),回落 index.html 直链;若持续失败请刷新 %s 的登录 cookie",
                       e, _cookie_path())
        return _dir_index_url(base_url)
