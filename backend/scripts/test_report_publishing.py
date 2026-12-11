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
    direct = 'https://ns.chat.360.cn/zhaomi-so/client-up/report/index.html'
    share = 'https://work.n.cn/sharefile/p0123456789abcdef0123'

    def test_existing_verified_upload_uses_file_share_api_without_reupload(self):
        nd = service.nami_deploy
        with (patch.object(nd, 'verify_public_html'), patch.object(service, 'publish_html') as upload,
              patch('app.services.nami_file_share.create_share', return_value=self.share) as create,
              patch('app.services.nami_file_share.verify_share') as verify):
            result = service.publish_digest_html('HTML', 'https://old.zhaomi.cn/', self.direct)
            self.assertEqual(result, (self.share, 'nami', self.direct))
            again = service.publish_digest_html('HTML', self.share, self.direct)
            self.assertEqual(again, result)
            legacy = service.publish_digest_html('HTML', 'https://p0123456789abcdef0123.work.n.cn/', self.direct)
            self.assertEqual(legacy, result)
            verify.assert_called_with(self.share, self.direct)
            create.assert_called_once_with(self.direct)
            self.assertEqual(verify.call_count, 3)
            upload.assert_not_called()

    def test_unavailable_share_keeps_verified_direct_without_claiming_shortlink_success(self):
        with (patch.object(service.nami_deploy, 'verify_public_html'),
              patch('app.services.nami_file_share.create_share', side_effect=service.nami_deploy.NamiDeployError('denied'))):
            self.assertEqual(service.publish_digest_html('HTML', self.direct), (self.direct, 'nami_direct', self.direct))

    def test_legacy_short_only_backfills_upload_and_uses_new_share(self):
        with (patch.object(service, 'publish_html', return_value={'url': self.direct}) as upload,
              patch.object(service.nami_deploy, 'verify_public_html'),
              patch.object(service.nami_file_share, 'create_share', return_value=self.share),
              patch.object(service.nami_file_share, 'verify_share')):
            self.assertEqual(service.publish_digest_html('HTML', 'https://old.zhaomi.cn/'), (self.share, 'nami', self.direct))
            upload.assert_called_once_with('HTML', prefer_shortlink=False)

    def test_legacy_short_still_available_if_upload_unavailable(self):
        legacy = 'https://old.zhaomi.cn/'
        with (patch.object(service, 'publish_html', return_value={'url': None}),
              patch.object(service.nami_deploy, 'verify_public_html') as check):
            self.assertEqual(service.publish_digest_html('HTML', legacy), (legacy, 'nami', None))
            self.assertEqual(check.call_args.args[0], legacy)

    def test_missing_upload_replaced_and_verified_before_sharing(self):
        fresh = self.direct.replace('/report/', '/new/')
        with (patch.object(service, 'publish_html', return_value={'url': fresh}) as upload,
              patch.object(service.nami_deploy, 'verify_public_html', side_effect=[service.nami_deploy.NamiMissingReport(), None]),
              patch.object(service.nami_file_share, 'create_share', return_value=self.share) as create,
              patch.object(service.nami_file_share, 'verify_share')):
            self.assertEqual(service.publish_digest_html('HTML', self.direct), (self.share, 'nami', fresh))
            upload.assert_called_once()
            create.assert_called_once_with(fresh)


class NamiFileShareTests(unittest.TestCase):
    direct = DigestPublicationTests.direct
    share = DigestPublicationTests.share
    share_id = 'p0123456789abcdef0123'

    def test_authenticated_generation_and_anonymous_preview_check(self):
        from unittest.mock import MagicMock
        fs = service.nami_file_share
        row = dict(id=1, type='s3', share_id=self.share_id, share_url=self.direct, status=1, is_expired=False)
        info = dict(type='s3', url=self.direct, file_type='html', file_name='index.html', expired_time=0)
        gen_response, info_response, landing = MagicMock(), MagicMock(), MagicMock()
        gen_response.status_code = info_response.status_code = landing.status_code = 200
        gen_response.json.return_value = {'code': 0, 'data': {'result_list': [row]}}
        info_response.json.return_value = {'code': 0, 'data': info}
        landing.headers = {'Content-Type': 'text/html; charset=UTF-8'}
        with (patch.object(fs.nd, '_read_cookie', return_value='unit-test'),
              patch.object(fs.requests, 'post', side_effect=[gen_response, info_response]) as post,
              patch.object(fs.requests, 'get') as get):
            get.return_value.__enter__.return_value = landing
            self.assertEqual(fs.create_share(self.direct), self.share)
            fs.verify_share(self.share, self.direct)
            create, lookup = post.call_args_list
            self.assertTrue(create.args[0].endswith('/api/yp/share/gen'))
            self.assertEqual(create.kwargs['headers']['Cookie'], 'unit-test')
            self.assertEqual(create.kwargs['json']['share_list'], [dict(id=1, type='s3', conversation_id='', msg_id='',
                nid='index.html', url=self.direct, file_type='html', expire_seconds=0, file_name='index.html', preview=0)])
            self.assertTrue(lookup.args[0].endswith('/api/yp/share/info'))
            self.assertEqual(lookup.kwargs['json']['share_id'], self.share_id)
            self.assertNotIn('Cookie', lookup.kwargs['headers'])
            self.assertFalse(create.kwargs['allow_redirects'])
            self.assertEqual(get.call_args.args, (self.share,))
            self.assertFalse(get.call_args.kwargs['allow_redirects'])

    def test_invalid_disabled_or_expired_ids_are_never_advertised(self):
        fs = service.nami_file_share
        for override in [dict(share_id='evil.example/'), dict(status=2), dict(is_expired=True), dict(expired_time=123)]:
            row = dict(id=1, type='s3', share_id=self.share_id, status=1)
            with (self.subTest(override=override),
                  patch.object(fs, '_post', return_value={'result_list': [row | override]}),
                  self.assertRaises(fs.nd.NamiDeployError)):
                fs.create_share(self.direct)

    def test_anonymous_info_for_another_file_is_rejected(self):
        fs = service.nami_file_share
        info = dict(type='s3', url=self.direct.replace('/report/', '/another/'), file_type='html',
                    file_name='index.html', expired_time=0)
        with (patch.object(fs, '_post', return_value=info), patch.object(fs.requests, 'get') as get,
              self.assertRaises(fs.nd.NamiDeployError)):
            fs.verify_share(self.share, self.direct)
        get.assert_not_called()
