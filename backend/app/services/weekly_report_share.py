from hashlib import sha256

from sqlalchemy.exc import IntegrityError

from app.models.task_digest import WeeklyReportDeployment
from app.services.nami_deploy import is_uploaded_html_url
from app.services.nami_file_share import canonical_work_share_url
from app.services.report_publishing import publish_digest_html


def _state(row):
    return row.url, row.hosting, row.verified_direct_url


def _link(state):
    url, hosting, verified = state
    work = canonical_work_share_url(url) if hosting == "nami" else None
    direct = verified if is_uploaded_html_url(verified) else None
    return {"share_url": work or direct, "link_type": "work_share" if work else "direct" if direct else "pending"}


def share_week(db, html):
    key = sha256(html.encode("utf-8")).hexdigest()
    row = db.get(WeeklyReportDeployment, key)
    if row is None:
        row = WeeklyReportDeployment(html_sha256=key)
        db.add(row)
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            row = db.get(WeeklyReportDeployment, key)
            if row is None:
                raise
    previous = _state(row)
    db.commit()  # Release the connection while Nami uploads and verifies the file.
    result = publish_digest_html(html, previous[0], previous[2])
    row = db.get(WeeklyReportDeployment, key, with_for_update=True, populate_existing=True)
    current = _state(row)
    # A slower retry must not overwrite a link another request just verified.
    ranks = {"pending": 0, "direct": 1, "work_share": 2}
    if current == previous or ranks[_link(result)["link_type"]] > ranks[_link(current)["link_type"]]:
        row.url, row.hosting, row.verified_direct_url = result
        current = result
    db.commit()
    return _link(current)
