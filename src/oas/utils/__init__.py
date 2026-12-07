"""OAS Utils Package"""

from oas.utils.email import check_mx, verify_smtp, send_email, send_bulk_emails
from oas.utils.web_search import search_web, extract_links_from_page, check_url_status, check_multiple_urls

__all__ = [
    "check_mx",
    "verify_smtp",
    "send_email",
    "send_bulk_emails",
    "search_web",
    "extract_links_from_page",
    "check_url_status",
    "check_multiple_urls",
]