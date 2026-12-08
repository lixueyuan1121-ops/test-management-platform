import unittest
from unittest.mock import patch
from app.services import report_publishing as service


class ReportPublishingTests(unittest.TestCase):
    def test_retry_shortens_existing_upload_without_uploading_again(self):
        old = 'https://ns.chat.360.cn/zhaomi-so/client-up/abc/index.html'
        with patch.object(service.settings, 'NAMI_DEPLOY_ENABLED', True), patch.object(service.nami_deploy, 'is_configured', return_value=True), patch.object(service.nami_deploy, 'shorten_uploaded_url', return_value='https://report.zhaomi.cn/') as shorten, patch.object(service.nami_deploy, 'deploy_html') as deploy:
            result = service.publish_html('html', '/d/test', prefer_shortlink=True, existing_url=old)
            self.assertEqual(result, {'url': 'https://report.zhaomi.cn/', 'hosting': 'nami'})
            shorten.assert_called_once_with(old)
            deploy.assert_not_called()

    def test_failed_shortlink_retry_keeps_existing_upload_for_next_retry(self):
        old = 'https://ns.chat.360.cn/zhaomi-so/client-up/abc/index.html'
        with patch.object(service.settings, 'NAMI_DEPLOY_ENABLED', True), patch.object(service.nami_deploy, 'is_configured', return_value=True), patch.object(service.nami_deploy, 'shorten_uploaded_url', side_effect=service.nami_deploy.NamiDeployError('expired')), patch.object(service.nami_deploy, 'deploy_html') as deploy:
            self.assertEqual(service.publish_html('html', '/d/test', prefer_shortlink=True, existing_url=old), {'url': old, 'hosting': 'nami'})
            deploy.assert_not_called()

    def test_retry_logs_provider_auth_code_and_recovery_failure_without_credentials(self):
        nd = service.nami_deploy
        from unittest.mock import Mock
        response = Mock(status_code=200)
        response.json.return_value = {'code': 110005, 'msg': 'sensitive-provider-body'}
        old = 'https://ns.chat.360.cn/zhaomi-so/client-up/abc/index.html'
        with (patch.object(service.settings, 'NAMI_DEPLOY_ENABLED', True),
              patch.object(nd, 'is_configured', return_value=True),
              patch.object(nd, '_read_vm_id', return_value='test-vm'),
              patch.object(nd, '_read_cookie', return_value='sensitive-test-cookie'),
              patch.object(nd.requests, 'post', return_value=response),
              patch('app.services.nami_auth_recovery.renew_cookie',
                    side_effect=nd.NamiDeployError('Nami 自动登录未启用')),
              self.assertLogs(level='WARNING') as logs):
            service.publish_html('html', prefer_shortlink=True, existing_url=old)
        recorded = '\n'.join(logs.output)
        self.assertIn('110005', recorded)
        self.assertIn('Nami 自动登录未启用', recorded)
        self.assertNotIn('sensitive-', recorded)

    def test_existing_shortlink_is_stable_without_network_calls(self):
        with patch.object(service.nami_deploy, 'deploy_html') as deploy, patch.object(service.nami_deploy, 'shorten_uploaded_url') as shorten:
            self.assertEqual(service.publish_html('html', '/d/test', prefer_shortlink=True, existing_url='https://report.zhaomi.cn/')['url'], 'https://report.zhaomi.cn/')
            deploy.assert_not_called()
            shorten.assert_not_called()

    def test_reuses_existing_nami_service_and_url(self):
        with patch.object(service.settings, 'NAMI_DEPLOY_ENABLED', True), patch.object(service.nami_deploy, 'is_configured', return_value=True), patch.object(service.nami_deploy, 'deploy_html', return_value='https://ns.chat.360.cn/example/index.html') as deploy:
            result = service.publish_html('<html>摘要</html>', '/d/existing')
            deploy.assert_called_once_with('<html>摘要</html>')
            self.assertEqual(result, {'url':'https://ns.chat.360.cn/example/index.html','hosting':'nami'})

    def test_existing_fallback_is_preserved(self):
        with patch.object(service.settings, 'NAMI_DEPLOY_ENABLED', True), patch.object(service.nami_deploy, 'is_configured', return_value=True), patch.object(service.nami_deploy, 'deploy_html', side_effect=RuntimeError('unavailable')):
            self.assertEqual(service.publish_html('html', 'https://platform/r/eval')['url'], 'https://platform/r/eval')
            self.assertEqual(service.publish_html('html', '/d/digest')['url'], '/d/digest')

    def test_digest_can_request_short_link_without_changing_global_settings(self):
        with patch.object(service.settings,'NAMI_DEPLOY_ENABLED',True), patch.object(service.settings,'NAMI_SHORTLINK_ENABLED',False), patch.object(service.nami_deploy,'is_configured',return_value=True), patch.object(service.nami_deploy,'deploy_html',return_value='https://report.zhaomi.cn/') as deploy:
            result=service.publish_html('html','/d/test',prefer_shortlink=True)
            deploy.assert_called_once_with('html',prefer_shortlink=True)
            self.assertEqual(result['url'],'https://report.zhaomi.cn/')
            self.assertFalse(service.settings.NAMI_SHORTLINK_ENABLED)

    def test_short_link_override_uses_existing_uploader_and_safe_fallback(self):
        nd=service.nami_deploy
        with patch.object(nd.settings,'NAMI_SHORTLINK_ENABLED',False), patch.object(nd,'_read_cookie',return_value='test'), patch.object(nd,'_upload',return_value='https://ns.chat.360.cn/client-up/abc') as upload, patch.object(nd,'_read_vm_id',return_value='test-vm'), patch.object(nd,'_get_short',return_value='https://report.zhaomi.cn/') as shorten:
            self.assertEqual(nd.deploy_html('html',prefer_shortlink=True),'https://report.zhaomi.cn/')
            upload.assert_called_once_with('html','test')
            shorten.assert_called_once()
            self.assertFalse(nd.settings.NAMI_SHORTLINK_ENABLED)
            shorten.side_effect=nd.NamiDeployError('unavailable')
            self.assertEqual(nd.deploy_html('html',prefer_shortlink=True),'https://ns.chat.360.cn/client-up/abc/index.html')


class DigestPublicationTests(unittest.TestCase):
    def test_explicit_republish_backfills_direct_target_for_legacy_short(self):
        short = 'https://old.zhaomi.cn/'
        direct = 'https://ns.chat.360.cn/zhaomi-so/client-up/legacy/index.html'
        with (patch.object(service.nami_deploy, 'verify_public_html') as verify,
              patch.object(service, 'publish_html', return_value={'url': direct}) as upload):
            self.assertEqual(service.publish_digest_html('HTML', short), (short, 'nami', direct))
            self.assertEqual(service.publish_digest_html('HTML', short, direct), (short, 'nami', direct))
            self.assertEqual([call.args[0] for call in verify.call_args_list], [short, direct, short, direct])
            upload.assert_called_once_with('HTML', prefer_shortlink=False)

    def test_broken_legacy_short_recovers_via_verified_official_upload(self):
        nd = service.nami_deploy
        broken = 'https://old.zhaomi.cn/'
        direct = 'https://ns.chat.360.cn/zhaomi-so/client-up/report/index.html'
        html = '<html><body>本次日报</body></html>'
        from requests import Response

        def get(url, **kwargs):
            response = Response()
            response.status_code = 403 if url == broken else 200
            response.headers['Content-Type'] = 'application/json' if url == broken else 'text/html'
            response._content = b'{}' if url == broken else html.encode()
            response._content_consumed = True
            return response

        with (patch.object(nd.settings, 'NAMI_DEPLOY_ENABLED', True),
              patch.object(nd, 'is_configured', return_value=True),
              patch.object(nd, 'deploy_html', return_value=direct) as upload,
              patch.object(nd, 'shorten_uploaded_url', return_value=broken),
              patch.object(nd.requests, 'get', side_effect=get)):
            self.assertEqual(service.publish_digest_html(html, broken), (direct, 'nami_direct', direct))
            upload.assert_called_once_with(html, prefer_shortlink=False)
