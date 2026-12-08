"""Shared online HTML publication for evaluation reports and task digests."""
import hashlib
import logging
from app.core.config import settings
from app.services import nami_deploy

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
    """Prefer a readable short URL, keeping the uploaded index as the retry checkpoint."""
    body = html.encode('utf-8')
    checksum = hashlib.sha256(body).hexdigest()

    def readable(url):
        try:
            nami_deploy.verify_public_html(url, checksum, len(body))
            return True
        except nami_deploy.NamiDeployError as exc:
            log.warning('日报公开 HTML 校验失败：%s', exc)
            return False

    legacy_short = nami_deploy.is_short_url(existing_url)
    if legacy_short:
        short_ok = readable(existing_url)
        backup_ok = nami_deploy.is_uploaded_html_url(verified_direct) and readable(verified_direct)
        if short_ok:
            if not backup_ok:
                # Older deployments stored only the provider short URL. Backfill
                # the platform alias target when the author explicitly republishes.
                candidate = publish_html(html, prefer_shortlink=False)['url']
                verified_direct = candidate if nami_deploy.is_uploaded_html_url(candidate) and readable(candidate) else None
            return existing_url, 'nami', verified_direct
        if backup_ok:
            return verified_direct, 'nami_direct', verified_direct

    def resolve(direct):
        short = publish_html(html, prefer_shortlink=True, existing_url=direct)['url']
        short_ok = nami_deploy.is_short_url(short) and readable(short)
        direct_ok = readable(direct)
        if short_ok:
            return short, 'nami', direct if direct_ok else None
        if direct_ok:
            return direct, 'nami_direct', direct
        return direct, 'nami_pending', None

    if nami_deploy.is_uploaded_html_url(existing_url):
        result = resolve(existing_url)
        if result[1] != 'nami_pending':
            return result

    direct = publish_html(html, prefer_shortlink=False)['url']
    if nami_deploy.is_uploaded_html_url(direct):
        # An old, rejected short URL may no longer identify its original upload.
        # Recover that snapshot's durable public URL on this explicit publish.
        if legacy_short:
            if readable(direct):
                return direct, 'nami_direct', direct
            return direct, 'nami_pending', None
        return resolve(direct)
    return existing_url, 'nami_pending', None
