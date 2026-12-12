"""Integration checks against the installed, pinned tuitui-report-suite."""
import os
from pathlib import Path
import unittest

from app.services.task_feature_manual import BACKEND, ManualError, merge_manual


SUITE = Path(os.environ.get("TASK_REPORT_SUITE_DIR") or BACKEND / ".skills/tuitui-report-suite")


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

    def test_other_attachment_errors_still_stop_publication(self):
        draft = source("搜索.html", "草稿", "<article>未确认</article>")
        broken = source("缺图.html", "定稿", '<article><img src="missing.png"></article>')
        with self.assertRaisesRegex(ManualError, "缺图.html.*截图须内嵌"):
            merge_manual([draft, broken])


if __name__ == "__main__":
    unittest.main()
