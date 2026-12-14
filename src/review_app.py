"""Local review page (standard-library WSGI, no extra dependencies).

Runs on 127.0.0.1 only. Every form carries a random per-run token, and
requests whose Host or Origin is not local are refused, so other websites
open in the same browser cannot submit review decisions.
"""

import html
import secrets
import webbrowser
from datetime import date
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import parse_qs, quote, urlsplit
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from src.brand import BASE_CSS, DEFAULT_BRAND, brand_settings, css_variables, final_ads_page, header_html
from src.review_queue import (
    APPROVED,
    PENDING,
    REJECTED,
    ReviewEntry,
    ReviewError,
    ReviewQueue,
    approve,
    load_queue,
    reject,
    save_queue,
    update_copy,
)

LOCAL_HOSTS = {"127.0.0.1", "localhost"}
MAX_BODY = 100_000

STATUS_LABELS = {PENDING: "بانتظار المراجعة", APPROVED: "معتمد", REJECTED: "مرفوض"}
MESSAGES = {
    "approved": ("ok", "تم اعتماد الإعلان."),
    "rejected": ("ok", "تم رفض الإعلان."),
    "saved": ("ok", "تم حفظ التعديل. راجع التنبيهات ثم اعتمد."),
    "unchanged": ("ok", "لا يوجد تعديل للحفظ."),
    "needs_ack": ("err", "هذا الإعلان عليه تنبيهات: ضع علامة على «راجعت التنبيهات» ثم اعتمد."),
    "empty_copy": ("err", "لا يمكن اعتماد إعلان بلا عنوان ونص."),
    "new_issues": ("err", "حُفظ تعديلك، لكن النص الجديد فيه ملاحظات. راجعها قبل الاعتماد."),
}

PAGE_CSS = """
.counts{font-size:18px}
.msg{padding:10px 14px;border-radius:8px;margin-bottom:12px}
.msg.ok{background:#e1f4ea}.msg.err{background:#fde2e1}
.card{display:flex;gap:20px;background:#fff;border-radius:14px;padding:16px;margin-bottom:16px;
      border-right:6px solid #bbb;box-shadow:0 2px 8px rgba(11,58,64,.10)}
.card.approved{border-right-color:var(--primary-dark)}.card.rejected{border-right-color:#c62828;opacity:.75}
.card.pending{border-right-color:#f2b134}
.card img{width:320px;max-width:100%;height:auto;aspect-ratio:1;object-fit:contain;border:1px solid #e3eef0;
      border-radius:10px}
.card{flex-wrap:wrap}.info{flex:1;min-width:280px}
.counts{display:flex;flex-wrap:wrap;gap:4px 16px}.counts span{margin:0}
.info h2{margin:0 0 6px;font-size:28px;color:var(--primary-dark)}
.sku{color:#7a7a7a;font-size:16px;font-weight:normal}
.price s{color:#7a7a7a}.price b{color:var(--primary-dark)}
.flags{background:#fff7e0;border:1px solid #f1d58a;border-radius:8px;padding:8px 28px 8px 8px}
label{display:block;margin-top:8px;font-weight:bold}
input[type=text],textarea{width:100%;box-sizing:border-box;font:inherit;padding:6px 8px;margin-top:4px;
      border:1px solid #b9dde1;border-radius:8px}
input[type=text]:focus,textarea:focus{outline:2px solid var(--primary);border-color:var(--primary)}
textarea{height:100px}
.ack{font-weight:normal;margin-top:10px}
.buttons{margin-top:12px;display:flex;gap:8px}
button{font:inherit;font-weight:bold;padding:6px 20px;border:0;border-radius:8px;cursor:pointer}
.approve{background:var(--primary-dark);color:#fff}.save{background:#d6eef1;color:var(--text)}
.reject{background:#c62828;color:#fff}
.meta{color:#7a7a7a;font-size:15px;margin-top:8px}
"""


def _e(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _ar_date(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d.day:02d}/{d.month:02d}/{d.year}"


def _message_html(message: str) -> str:
    if message not in MESSAGES:
        return ""
    kind, text = MESSAGES[message]
    return f'<div class="msg {kind}">{_e(text)}</div>'


def render_entry(entry: ReviewEntry, token: str, currency: str, message: str = "") -> str:
    sku_q = quote(entry.sku, safe="")
    flags = entry.flags()
    flags_html = ""
    if flags:
        items = "".join(f"<li>{_e(f)}</li>" for f in flags)
        flags_html = f'<div class="flags"><b>تنبيهات تحتاج تأكيدك:</b><ul>{items}</ul></div>'
    ack = (
        '<label class="ack"><input type="checkbox" name="acknowledge" value="1"> '
        "راجعت التنبيهات أعلاه وأوافق على النشر</label>"
        if flags else ""
    )
    edited = " · عُدّل يدويًا" if entry.edited else ""
    note = f" · ملاحظة: {_e(entry.note)}" if entry.note else ""
    return f"""
<section class="card {_e(entry.status)}" id="{_e(entry.sku)}">
  <img src="/ads/{sku_q}" alt="{_e(entry.name_ar)}">
  <div class="info">
    <h2>{_e(entry.name_ar)} <span class="sku">{_e(entry.sku)}</span></h2>
    <p class="price"><s>{_e(entry.original_price)}</s> ← <b>{_e(entry.final_price)} {_e(currency)}</b>
       · الخصم الظاهر في الإعلان {entry.effective_percent}%
       · ينتهي {_e(_ar_date(entry.expiry_date))}</p>
    <p>الحالة: <b>{STATUS_LABELS[entry.status]}</b>{edited}{note}</p>
    {_message_html(message)}
    {flags_html}
    <form method="post" action="/entries/{sku_q}">
      <input type="hidden" name="token" value="{_e(token)}">
      <label>العنوان<input type="text" name="headline" value="{_e(entry.headline)}"></label>
      <label>نص الإعلان<textarea name="body">{_e(entry.body)}</textarea></label>
      <label>ملاحظة المراجع (اختياري)<input type="text" name="note" value="{_e(entry.note)}"></label>
      {ack}
      <div class="buttons">
        <button class="approve" name="action" value="approve">اعتماد</button>
        <button class="save" name="action" value="save">حفظ التعديل</button>
        <button class="reject" name="action" value="reject">رفض</button>
      </div>
    </form>
    <p class="meta">النص من: {_e(entry.copy_model or "—")}</p>
  </div>
</section>"""


def render_page(queue: ReviewQueue, token: str, currency: str, message: str = "",
                message_sku: str = "", brand: dict[str, Any] | None = None, logo_src: str = "") -> str:
    """The message is shown inside the card it belongs to, or at the top otherwise."""
    c = queue.counts()
    skus = {e.sku for e in queue.entries}
    msg_html = "" if message_sku in skus else _message_html(message)
    cards = "".join(
        render_entry(e, token, currency, message if e.sku == message_sku else "")
        for e in queue.entries
    )
    if not cards:
        cards = "<p>لا توجد منتجات في طابور المراجعة.</p>"
    brand = brand or DEFAULT_BRAND
    counts = f"""<div class="counts"><span>بانتظار المراجعة: {c[PENDING]}</span><span>معتمد: {c[APPROVED]}</span>
<span>مرفوض: {c[REJECTED]}</span><span>تاريخ التجهيز: {_e(_ar_date(queue.reference_date))}</span>
<span><a href="/preview">شكل الإعلانات المعتمدة ←</a></span></div>"""
    return f"""<!DOCTYPE html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8">
<title>مراجعة حملة العروض</title><style>{css_variables(brand)}{BASE_CSS}{PAGE_CSS}</style></head>
<body>{header_html(brand, logo_src, "مراجعة حملة العروض", counts)}<main>{msg_html}{cards}</main></body></html>"""


class ReviewApp:
    def __init__(self, queue_path: Path, root: Path, copy_cfg: dict[str, Any], currency: str = "",
                 token: str | None = None, brand: dict[str, Any] | None = None):
        self.queue_path = queue_path
        self.root = root.resolve()
        self.copy_cfg = copy_cfg
        self.currency = currency
        self.token = token or secrets.token_urlsafe(32)
        self.brand = brand or DEFAULT_BRAND
        self.logo_src = "/brand/logo" if self._logo_file() else ""

    # --- WSGI ---------------------------------------------------------------
    def __call__(self, environ: dict, start_response: Callable) -> Iterable[bytes]:
        if not self._host_ok(environ):
            return self._text(start_response, "403 Forbidden", "forbidden host")
        method = environ.get("REQUEST_METHOD", "GET")
        path = environ.get("PATH_INFO", "/").encode("latin-1").decode("utf-8", "replace")

        if method == "GET" and path == "/":
            query = parse_qs(environ.get("QUERY_STRING", ""))
            message = query.get("msg", [""])[0]
            message_sku = query.get("sku", [""])[0]
            page = render_page(load_queue(self.queue_path), self.token, self.currency, message, message_sku,
                               self.brand, self.logo_src)
            return self._respond(start_response, "200 OK", "text/html; charset=utf-8", page.encode("utf-8"))
        if method == "GET" and path == "/preview":
            approved = [e for e in load_queue(self.queue_path).entries if e.status == APPROVED]
            page = final_ads_page(
                approved, self.brand, lambda e: f"/ads/{quote(e.sku, safe='')}", self.logo_src, self.currency,
                "شكل الإعلانات بعد الاعتماد", '<a href="/">→ العودة إلى المراجعة</a>',
            )
            return self._respond(start_response, "200 OK", "text/html; charset=utf-8", page.encode("utf-8"))
        if method == "GET" and path == "/brand/logo":
            logo = self._logo_file()
            if not logo:
                return self._text(start_response, "404 Not Found", "not found")
            return self._respond(start_response, "200 OK", "image/png", logo.read_bytes())
        if method == "GET" and path.startswith("/ads/"):
            return self._ad_image(start_response, path[len("/ads/"):])
        if method == "POST" and path.startswith("/entries/"):
            return self._post_entry(environ, start_response, path[len("/entries/"):])
        return self._text(start_response, "404 Not Found", "not found")

    # --- handlers -------------------------------------------------------------
    def _ad_image(self, start_response, sku: str):
        try:
            entry = load_queue(self.queue_path).get(sku)
        except KeyError:
            return self._text(start_response, "404 Not Found", "not found")
        file = (self.root / entry.ad_image).resolve()
        if not file.is_relative_to(self.root) or not file.is_file():
            return self._text(start_response, "404 Not Found", "not found")
        return self._respond(start_response, "200 OK", "image/png", file.read_bytes())

    def _post_entry(self, environ, start_response, sku: str):
        if not self._origin_ok(environ):
            return self._text(start_response, "403 Forbidden", "forbidden origin")
        try:
            length = int(environ.get("CONTENT_LENGTH") or 0)
        except ValueError:
            length = -1
        if not 0 <= length <= MAX_BODY:
            return self._text(start_response, "400 Bad Request", "bad request")
        raw = environ["wsgi.input"].read(length).decode("utf-8", "replace")
        form = {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}
        if not secrets.compare_digest(form.get("token", ""), self.token):
            return self._text(start_response, "403 Forbidden", "invalid token; reload the page")

        queue = load_queue(self.queue_path)
        try:
            entry = queue.get(sku)
        except KeyError:
            return self._text(start_response, "404 Not Found", "not found")

        action = form.get("action", "")
        entry.note = form.get("note", "").strip()
        changed = update_copy(entry, form.get("headline", ""), form.get("body", ""), self.copy_cfg)
        if action == "approve":
            if changed and entry.copy_issues:
                message = "new_issues"  # the reviewer has not seen these issues yet
            else:
                try:
                    approve(entry, acknowledge=form.get("acknowledge") == "1")
                    message = "approved"
                except ReviewError as exc:
                    message = str(exc)
        elif action == "reject":
            reject(entry)
            message = "rejected"
        elif action == "save":
            message = "saved" if changed else "unchanged"
        else:
            return self._text(start_response, "400 Bad Request", "unknown action")

        save_queue(queue, self.queue_path)
        sku_q = quote(entry.sku, safe="")
        location = f"/?msg={message}&sku={sku_q}#{sku_q}"
        start_response("303 See Other", [("Location", location), ("Content-Length", "0")])
        return [b""]

    # --- helpers --------------------------------------------------------------
    def _logo_file(self) -> Path | None:
        if not self.brand.get("logo"):
            return None
        file = (self.root / self.brand["logo"]).resolve()
        return file if file.is_relative_to(self.root) and file.is_file() else None

    @staticmethod
    def _host_ok(environ) -> bool:
        host = environ.get("HTTP_HOST") or environ.get("SERVER_NAME", "")
        return urlsplit(f"//{host}").hostname in LOCAL_HOSTS

    @staticmethod
    def _origin_ok(environ) -> bool:
        origin = environ.get("HTTP_ORIGIN")
        return origin is None or urlsplit(origin).hostname in LOCAL_HOSTS

    @staticmethod
    def _respond(start_response, status: str, content_type: str, body: bytes):
        start_response(status, [
            ("Content-Type", content_type),
            ("Content-Length", str(len(body))),
            ("Cache-Control", "no-store"),
            ("X-Frame-Options", "DENY"),
        ])
        return [body]

    def _text(self, start_response, status: str, text: str):
        return self._respond(start_response, status, "text/plain; charset=utf-8", text.encode("utf-8"))


class _ExclusiveServer(WSGIServer):
    # On Windows, address reuse lets a second server bind the same port while
    # the first one keeps answering; refuse instead, so an old page never hides
    # a new one.
    allow_reuse_address = False


class _QuietHandler(WSGIRequestHandler):
    def log_message(self, format, *args):  # noqa: A002 - signature from the base class
        pass


def serve(settings: dict[str, Any], root: Path, open_browser: bool = True) -> None:
    cfg = settings["review"]
    host, port = cfg["host"], int(cfg["port"])
    if host not in LOCAL_HOSTS:
        raise ValueError("review.host must be 127.0.0.1 or localhost")
    queue_path = root / settings["paths"]["review_queue"]
    if not queue_path.exists():
        raise SystemExit(f"no review queue at {queue_path}; run: python -m src.cli build")
    app = ReviewApp(queue_path, root, settings["copy_generator"], settings["image"].get("currency_label", ""),
                    brand=brand_settings(settings))
    try:
        server = make_server(host, port, app, server_class=_ExclusiveServer, handler_class=_QuietHandler)
    except OSError:
        raise SystemExit(
            f"port {port} is already in use: another review page is probably still running.\n"
            "Close that window (or press Ctrl+C in it), then run this command again."
        )
    with server:
        url = f"http://{host}:{port}/"
        print(f"review page: {url}  (keep this window open; Ctrl+C to stop)")
        if open_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
