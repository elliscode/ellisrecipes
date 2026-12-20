"""HTML for the authorization pages. Plain forms with no JavaScript."""

from html import escape

_STYLE = """
body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;background:#f1f5f9;color:#0f172a;
margin:0;display:flex;min-height:100vh;align-items:center;justify-content:center}
main{background:#fff;max-width:380px;width:100%;margin:16px;padding:28px;border-radius:16px;
box-shadow:0 1px 3px rgba(15,23,42,.12)}
h1{font-size:1.25rem;margin:0 0 12px}
p{line-height:1.45;margin:0 0 16px;color:#334155}
label{display:block;font-weight:600;margin-bottom:6px}
input{width:100%;box-sizing:border-box;font-size:1.1rem;padding:10px 12px;border:1px solid #cbd5e1;border-radius:8px;
margin-bottom:16px}
button{width:100%;font-size:1rem;font-weight:600;padding:12px;border:0;border-radius:8px;background:#0f5f5a;
color:#fff;cursor:pointer}
.error{background:#fef2f2;color:#991b1b;padding:10px 12px;border-radius:8px}
.notice{background:#f0fdfa;color:#115e59;padding:10px 12px;border-radius:8px}
.small{font-size:.85rem;color:#64748b;margin-top:16px;margin-bottom:0}
"""


def _page(title, inner):
    return (
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>{escape(title)}</title><style>{_STYLE}</style></head>"
        f"<body><main>{inner}</main></body></html>"
    )


def _error(error):
    return f"<p class='error'>{escape(error)}</p>" if error else ""


def phone_form(request_id, client_name, error=None):
    return _page(
        "Authorize recipe uploads",
        "<h1>Authorize recipe uploads</h1>"
        f"<p>{escape(client_name)} is asking for permission to add recipes to Ellis Recipes. "
        "It will not see your phone number.</p>"
        f"{_error(error)}"
        "<form method='post' action='/authorize/otp'>"
        f"<input type='hidden' name='request_id' value='{escape(request_id)}'>"
        "<label for='phone'>Your phone number</label>"
        "<input id='phone' name='phone' type='tel' inputmode='tel' autocomplete='tel' required "
        "placeholder='555-555-0100' autofocus>"
        "<button type='submit'>Text me a code</button>"
        "</form>",
    )


def code_form(request_id, client_name, notice=None, error=None):
    notice_html = f"<p class='notice'>{escape(notice)}</p>" if notice else ""
    return _page(
        "Enter your code",
        "<h1>Enter your code</h1>"
        f"{notice_html}{_error(error)}"
        "<form method='post' action='/authorize/verify'>"
        f"<input type='hidden' name='request_id' value='{escape(request_id)}'>"
        "<label for='code'>6-digit code</label>"
        "<input id='code' name='code' inputmode='numeric' autocomplete='one-time-code' pattern='[0-9 ]*' "
        "maxlength='7' required autofocus>"
        f"<button type='submit'>Allow {escape(client_name)} to add recipes</button>"
        "</form>"
        "<p class='small'>Access lasts up to 4 months and can be revoked at any time.</p>",
    )


def error_page(message):
    return _page("Authorization error", f"<h1>Something went wrong</h1>{_error(message)}")
