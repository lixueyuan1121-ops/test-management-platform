"""Integration checks against the installed, pinned tuitui-report-suite."""
import os
from pathlib import Path
import unittest

from app.services.task_feature_manual import BACKEND, ManualError, merge_manual


SUITE = Path(os.environ.get("TASK_REPORT_SUITE_DIR") or BACKEND / ".skills/tuitui-report-suite")


PNG = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0l"
       "EQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")


def source(name, title, body):
    html = f"<html><head><title>{title}</title></head><body>{body}</body></html>"
    return name, html.encode()


@unittest.skipUnless((SUITE / "scripts/merge_reports.py").is_file(), "需要安装 tuitui-report-suite")
class DraftManualTests(unittest.TestCase):
    def test_mixed_sources_keep_order_and_disclose_omissions(self):
        first = source("技能.html", "技能", "<article><h2>精选技能</h2></article>")
        draft = source("问问 &amp;.html", "搜索（草稿）", "<article><p>尚未验收的案例</p></article>")
        last = source("召回.html", "文件召回", "<article><h2>文件召回</h2></article>")
        html = merge_manual([first, draft, last])
        self.assertLess(html.index("01 · 精选技能"), html.index("02 · 文件召回"))
        self.assertIn("问问 &amp;amp;.html", html)
        self.assertIn("待确认", html)
        self.assertNotIn("尚未验收的案例", html)

    def test_multiple_articles_in_one_attachment_stay_one_task_section(self):
        def report(name, titles):
            body = "".join(f"<article><h2>{title}</h2><p>{title}内容</p></article>" for title in titles)
            html = f"<html><head><title>{name}</title></head><body><main>{body}</main></body></html>"
            return name, html.encode()

        html = merge_manual([
            report("需求A-市场报告.html", ["A 功能一", "A 功能二"]),
            report("需求B-市场报告.html", ["B 功能一", "B 功能二", "B 功能三"]),
        ])
        self.assertEqual(html.count('class="feature-section"'), 2)
        self.assertIn("01 · 需求A-市场报告", html)
        self.assertIn("02 · 需求B-市场报告", html)
        for title in ("A 功能一", "A 功能二", "B 功能一", "B 功能二", "B 功能三"):
            self.assertIn(title + "内容", html)

    def test_report_article_cards_keep_the_original_internal_layout(self):
        first = source("需求A-市场报告.html", "日报", """
            <main><article><h2>一、第一组</h2><p class="summary">第一组说明</p>
            <div class="steps"><section><h4>1. 第一步</h4><p>第一步内容</p></section></div>
            </article><article><h2>二、第二组</h2><p>第二组说明</p></article></main>
        """)
        html = merge_manual([first])
        self.assertEqual(html.count('class="report-article"'), 2)
        self.assertIn('class="report-article"><h2>一、第一组</h2>', html)
        self.assertIn('class="report-article"><h2>二、第二组</h2>', html)
        self.assertIn('.feature-section{background:transparent;border:0;padding:0}', html)
        self.assertIn('.feature-section>h2[id$="-title"]{background:#fff', html)
        self.assertIn('.feature-section .report-article{background:#fff', html)
        self.assertIn('class="steps"><section', html)

    def test_single_article_report_is_wrapped_before_merger_validation(self):
        report = source("智能体调用.html", "智能体调用", """
            <main><header><p>发布说明页头</p></header>
            <article><h2>智能体发现与调用</h2><p class="summary">正文摘要</p>
            <div class="steps"><section><h4>1. 调用智能体</h4><p>步骤内容</p></section></div>
            </article></main>
        """)
        html = merge_manual([report])
        self.assertEqual(html.count('class="feature-section"'), 1)
        self.assertEqual(html.count('class="report-article"'), 1)
        self.assertIn('class="feature-section" id="feature-1"', html)
        self.assertIn('class="report-article"><h2>智能体发现与调用</h2>', html)
        self.assertNotIn("发布说明页头", html)
        self.assertIn("步骤内容", html)

    def test_navigation_keeps_internal_heading_hierarchy_and_case_order(self):
        first = source("需求A-市场报告.html", "日报", """
            <main><article><h2>一、第一组</h2><h3>操作步骤</h3>
            <div class="steps"><section><h4>1. 第一步</h4><p>步骤内容</p></section></div>
            <h3>案例演示</h3><h4>案例一</h4><p>案例内容</p></article>
            <article><h2>二、第二组</h2><h3>操作步骤</h3>
            <div class="steps"><section><h4>1. 第二步</h4><p>第二步内容</p></section></div>
            </article></main>
        """)
        html = merge_manual([first])
        nav = html[html.index("<nav "):html.index("</nav>")]
        self.assertIn("nav-article-title", nav)
        self.assertIn("一、第一组", nav)
        self.assertIn("操作步骤", nav)
        self.assertIn("案例演示", nav)
        self.assertLess(nav.index("一、第一组"), nav.index("操作步骤"))
        self.assertLess(nav.index("操作步骤"), nav.index("1. 第一步"))
        self.assertLess(nav.index("1. 第一步"), nav.index("案例演示"))
        self.assertLess(nav.index("案例演示"), nav.index("案例一"))
        self.assertLess(nav.index("案例一"), nav.index("二、第二组"))

    def test_only_drafts_request_final_attachments(self):
        report = source("搜索.html", "搜索", '<p class="draft-banner">草稿 · 部分内容未验证</p>')
        with self.assertRaisesRegex(ManualError, "全部.*草稿.*定稿"):
            merge_manual([report])

    def test_empty_template_banner_keeps_report(self):
        report = source("搜索.html", "搜索", '<div class="draft-banner notice">  </div>'
                        '<article><h2>任务搜索</h2><p>已记录的操作步骤</p></article>')
        html = merge_manual([report])
        self.assertIn("已记录的操作步骤", html)
        self.assertNotIn("待确认", html)

    def test_browser_saved_report_keeps_steps_caption_links_and_three_embedded_screenshots(self):
        local = "./纳米work动态网站功能报告_files/截图_20261223_205943_594.png"
        report = source("纳米work动态网站功能报告.html", "动态网站",
                        '<main><article><h2>动态网站</h2><div class="steps"><section>'
                        '<h4>1. 发送制作并发布需求</h4><p>说明网站用途，发送任务。</p>'
                        f'<figure><img src="{local}"><figcaption>查看生成的页面卡片</figcaption></figure>'
                        '</section></div>' + f'<figure><img src="{PNG}"></figure>' * 3 +
                        '<a href="https://example.org/demo">查看案例</a></article></main>')
        html = merge_manual([report])
        self.assertIn("1. 发送制作并发布需求", html)
        self.assertIn("说明网站用途，发送任务。", html)
        self.assertIn("查看生成的页面卡片", html)
        self.assertIn("https://example.org/demo", html)
        self.assertNotIn("_files/", html)
        self.assertEqual(html.count("<img "), 3)
        self.assertEqual(html.count(PNG), 3)
        self.assertIn(local.encode(), report[1])

    def test_no_silent_loss_of_all_images_or_uncaptioned_step(self):
        for body in (
            '<article><figure><img src="./报告_files/a.png"><figcaption>截图</figcaption></figure></article>'
            f'<article><img src="{PNG}"></article>',
            f'<article><img src="{PNG}"><figure><img src="报告_files/a.png"></figure></article>',
        ):
            with self.subTest(body=body), self.assertRaisesRegex(ManualError, "截图须内嵌"):
                merge_manual([source("缺图.html", "定稿", body)])

    def test_preview_outside_article_does_not_block_real_screenshots(self):
        report = source("动态网站.html", "动态网站",
                        '<header><img src="logo.png"></header>'
                        f'<article><h2>动态网站</h2><p>发布后查看结果</p><img alt="结果" src="{PNG}"></article>'
                        '<div id="lightbox"><img id="lightboxImg" alt="大图预览" src=""></div>')
        html = merge_manual([report, source("下一项.html", "下一项", "<article><h2>下一项</h2></article>")])
        self.assertIn("01 · 动态网站", html)
        self.assertIn("02 · 下一项", html)
        self.assertIn("发布后查看结果", html)
        self.assertEqual(html.count(PNG), 1)
        self.assertNotIn("大图预览", html)
        self.assertNotIn("logo.png", html)

    def test_main_and_body_keep_embedded_images_but_not_discarded_controls(self):
        for tag in ("main", "div"):
            with self.subTest(tag=tag):
                report = source("详情.html", "详情",
                                f'<{tag}><button><img src="icon.png"></button>'
                                f'<img data-src="{PNG}" alt="演示截图"></{tag}>')
                html = merge_manual([report])
                self.assertEqual(html.count(PNG), 1)
                self.assertNotIn("icon.png", html)

    def test_required_screenshot_still_fails_closed(self):
        for src in ("", "file:///tmp/missing.png", "https://example.invalid/a.png"):
            with self.subTest(src=src):
                report = source("缺图.html", "定稿",
                                f'<article><img src="{PNG}"><figure><img src="{src}" alt="操作步骤截图"><figcaption>图注</figcaption></figure></article>')
                with self.assertRaisesRegex(ManualError, "缺图.html.*截图须内嵌"):
                    merge_manual([report])

    def test_other_attachment_errors_still_stop_publication(self):
        draft = source("搜索.html", "草稿", "<article>未确认</article>")
        broken = source("缺图.html", "定稿", '<article><img src="missing.png"></article>')
        with self.assertRaisesRegex(ManualError, "缺图.html.*截图须内嵌"):
            merge_manual([draft, broken])


if __name__ == "__main__":
    unittest.main()
