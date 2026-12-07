"""Public RFC 8058 One-Click Unsubscribe routes (POST 200 direct + scanner-safe GET)."""

from __future__ import annotations

import html

from fastapi import APIRouter, Request, status
from fastapi.responses import HTMLResponse

from oas.transport.api.deps import get_container, get_correlation_id

router = APIRouter(tags=["unsubscribe"])

_NO_STORE = {"Cache-Control": "no-store, no-cache, must-revalidate"}


def _render_html_page(title: str, body_html: str) -> str:
    return (
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
        f"<title>{html.escape(title)}</title>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<style>body{font-family:system-ui,-apple-system,sans-serif;max-width:480px;"
        "margin:4rem auto;padding:1.5rem;line-height:1.5;color:#111827;background:#f9fafb;}"
        ".card{background:#fff;border:1px solid #e5e7eb;border-radius:12px;padding:2rem;}"
        "button{background:#dc2626;color:#fff;border:0;border-radius:8px;padding:.75rem 1.25rem;"
        "font-weight:600;cursor:pointer;font-size:1rem;}"
        "button:hover{background:#b91c1c;}</style></head>"
        f"<body><div class='card'>{body_html}</div></body></html>"
    )


@router.get("/u/{token}", response_class=HTMLResponse)
async def unsubscribe_confirmation_page(token: str, request: Request) -> HTMLResponse:
    """Scanner-safe confirmation page: never mutates state on GET."""
    target = await get_container(request).suppression.get_masked_unsubscribe_target(token)
    masked = html.escape(str(target["masked_email"]))
    safe_token = html.escape(token, quote=True)

    if target["already_unsubscribed"]:
        content = (
            "<h1>Already Unsubscribed</h1>"
            f"<p><strong>{masked}</strong> has already been removed from future outreach.</p>"
        )
        return HTMLResponse(_render_html_page("Already Unsubscribed", content), headers=_NO_STORE)

    content = (
        "<h1>Confirm Unsubscribe</h1>"
        f"<p>Click below to opt <strong>{masked}</strong> out of all future outreach messages.</p>"
        f"<form method='POST' action='/u/{safe_token}'>"
        "<input type='hidden' name='List-Unsubscribe' value='One-Click'>"
        "<button type='submit'>Unsubscribe</button>"
        "</form>"
    )
    return HTMLResponse(_render_html_page("Confirm Unsubscribe", content), headers=_NO_STORE)


@router.post("/u/{token}", response_class=HTMLResponse)
async def one_click_unsubscribe(
    token: str,
    request: Request,
) -> HTMLResponse:
    """RFC 8058 POST endpoint returning 200 OK directly without redirects."""
    form = await request.form()
    flag = str(form.get("List-Unsubscribe") or "").strip()
    if flag != "One-Click":
        return HTMLResponse(
            _render_html_page(
                "Invalid Request",
                "<h1>Invalid Unsubscribe Request</h1><p>Missing List-Unsubscribe=One-Click parameter.</p>",
            ),
            status_code=status.HTTP_400_BAD_REQUEST,
            headers=_NO_STORE,
        )

    corr_id = get_correlation_id(request)
    result = await get_container(request).suppression.suppress_by_unsubscribe_token(
        token, correlation_id=corr_id
    )
    masked = html.escape(str(result["masked_email"]))
    return HTMLResponse(
        _render_html_page(
            "Unsubscribed",
            f"<h1>Unsubscribed</h1><p><strong>{masked}</strong> will receive no further emails.</p>",
        ),
        status_code=status.HTTP_200_OK,
        headers=_NO_STORE,
    )
