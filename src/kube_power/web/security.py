"""What the browser may do with the pages (response headers), the size of the bodies read before the login, and the
page of the API documentation."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse

LOGIN_BODY, DEX_BODY = 16 * 1024, 1024 * 1024  # bytes; Dex: a SAML answer

# Scripts and styles only from kube-power: an address or a name written by someone else never runs. `unsafe-inline` for
# the styles only: the widths of the bars are in the pages.
POLICY = {
    "default-src": "'self'",
    "script-src": "'self'",
    "style-src": "'self' 'unsafe-inline'",
    "img-src": "'self' data:",
    "object-src": "'none'",
    "base-uri": "'none'",
    "form-action": "'self'",
    "frame-ancestors": "'none'",
}
HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",  # no page over another one that makes someone click on a switch
    "Referrer-Policy": "same-origin",
}
DEX = "/api/dex/"  # its pages are its own: they may lead to an identity provider

# One version, and its hash: another file, whoever serves it, is refused by the browser.
SWAGGER = "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.36.0/"
SWAGGER_JS = "sha384-fUpRgC19yPykTqzdrUbdAg8NTiu16NEKf9U12J+IJWCg8/1mEI8f2+PEIz60Wyd+"
SWAGGER_CSS = "sha384-z/AtSaOHGn5MJ5auAHXUypohywlIWLBZo1jeGmhdpVIbCnFhxAH92cwdV41oyINc"
DOCS = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>kube-power · API</title>
  <link rel="icon" type="image/svg+xml" href="../static/favicon.svg">
  <link rel="stylesheet" href="{SWAGGER}swagger-ui.css" integrity="{SWAGGER_CSS}" crossorigin="anonymous">
</head>
<body>
  <div id="swagger-ui"></div>
  <script src="{SWAGGER}swagger-ui-bundle.js" integrity="{SWAGGER_JS}" crossorigin="anonymous"></script>
  <script src="../static/api-docs.js"></script>
</body>
</html>
"""


def _policy(**more: str) -> str:
    rules = {name: " ".join(filter(None, (value, more.get(name.replace("-", "_"))))) for name, value in POLICY.items()}
    return "; ".join(f"{name} {value}" for name, value in rules.items())


PAGES_POLICY, DOCS_POLICY = _policy(), _policy(script_src=SWAGGER, style_src=SWAGGER)


async def read_body(request: Request, limit: int) -> bytes:
    """The body of a request, 413 as soon as it is bigger than `limit`: anyone may send one before the login."""
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            raise HTTPException(413, "request too big")
    return bytes(body)


def add_security_headers(app: FastAPI) -> None:
    @app.middleware("http")
    async def headers(request: Request, call_next):
        response = await call_next(request)
        path = request.url.path
        for name, value in HEADERS.items():
            response.headers.setdefault(name, value)
        if not path.startswith(DEX):
            response.headers["Content-Security-Policy"] = DOCS_POLICY if path == "/api/docs" else PAGES_POLICY
        return response


def add_api_docs(app: FastAPI) -> None:
    @app.get("/api/docs", include_in_schema=False)
    async def api_docs() -> HTMLResponse:
        return HTMLResponse(DOCS)
