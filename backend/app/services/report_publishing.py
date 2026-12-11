"""Shared online HTML publication for evaluation reports and task digests."""
import hashlib
import logging
from app.core.config import settings
from app.services import nami_deploy, nami_file_share

log = logging.getLogger(__name__)


def publish_html(html, fallback_url=None, *, prefer_shortlink=None, existing_url=None):
    # 同一份日报的长链可重试换短链；已生成的短链始终复用，不重复上传。
    if existing_url and nami_deploy.is_short_url(existing_url):
        return {'url': existing_url, 'hosting': 'nami'}
    if settings.NAMI_DEPLOY_ENABLED and html:
        try:
            if nami_deploy.is_configured():
                if existing_url and prefer_shortlink:
                    url = nami_deploy.shorten_uploaded_url(existing_url)
                else:
                    url = (nami_deploy.deploy_html(html) if prefer_shortlink is None
                           else nami_deploy.deploy_html(html, prefer_shortlink=prefer_shortlink))
                if (settings.NAMI_SHORTLINK_ENABLED if prefer_shortlink is None else prefer_shortlink) and not nami_deploy.is_short_url(url):
                    log.warning('HTML publication returned the direct link; short-link service unavailable')
                return {'url': url, 'hosting': 'nami'}
        except nami_deploy.NamiDeployError as exc:
            if existing_url and prefer_shortlink:
                log.warning('为已上传的 HTML 重试生成短链失败：%s', exc)
            else:
                log.warning('HTML 上传或发布失败，稍后可重试')
        except Exception:
            log.warning('HTML publication unavailable; preserving the existing report link for retry')
    if existing_url:
        return {'url': existing_url, 'hosting': 'nami'}
    return {'url': fallback_url, 'hosting': 'platform'}


def publish_digest_html(html, existing_url, verified_direct=None):
    """Verify the published index before creating or reusing its Work file share."""
    body = html.encode('utf-8')
    checksum = hashlib.sha256(body).hexdigest()
    direct = verified_direct if nami_deploy.is_uploaded_html_url(verified_direct) else existing_url
    checkpoint = direct
    if nami_deploy.is_uploaded_html_url(direct):
        try:
            nami_deploy.verify_public_html(direct, checksum, len(body))
        except nami_deploy.NamiMissingReport:
            direct = None  # Restore the saved snapshot once when its prior upload is gone.
        except nami_deploy.NamiDeployError as exc:
            log.warning('日报上传内容校验失败：%s', exc)
            return direct, 'nami_pending', None
    if not nami_deploy.is_uploaded_html_url(direct):
        direct = publish_html(html, prefer_shortlink=False)['url']
        if nami_deploy.is_uploaded_html_url(direct):
            try:
                nami_deploy.verify_public_html(direct, checksum, len(body))
            except nami_deploy.NamiDeployError as exc:
                log.warning('新上传的日报校验失败：%s', exc)
                return direct, 'nami_pending', None
        else:
            if nami_deploy.is_short_url(existing_url):
                try:
                    nami_deploy.verify_public_html(existing_url, checksum, len(body))
                    return existing_url, 'nami', None
                except nami_deploy.NamiDeployError:
                    pass
            return checkpoint, 'nami_pending', None
    try:
        share = nami_file_share.canonical_work_share_url(existing_url) if direct == verified_direct else None
        if not share:
            if not settings.NAMI_DEPLOY_ENABLED:
                return direct, 'nami_direct', direct
            share = nami_file_share.create_share(direct)
        nami_file_share.verify_share(share, direct)
        return share, 'nami', direct
    except nami_deploy.NamiDeployError as exc:
        log.warning('日报 Work 文件分享暂不可用：%s', exc)
        return direct, 'nami_direct', direct
