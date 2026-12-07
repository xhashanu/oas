"""Unit tests for RFC 3464 DSN bounce parsing and deterministic reply classification."""

from __future__ import annotations

import base64
from email.mime.text import MIMEText

from oas.domain.enums import ReplyClassification
from oas.infra.gmail_client import parse_gmail_raw_message
from oas.services.inbox_service import classify_message_deterministic


def _encode_bytes(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def test_parse_rfc3464_hard_bounce_and_classify() -> None:
    dsn_rfc = (
        "From: Mail Delivery Subsystem <mailer-daemon@googlemail.com>\r\n"
        "To: outreach@toolbox24.me\r\n"
        "Subject: Delivery Status Notification (Failure)\r\n"
        "Message-ID: <dsn-123@googlemail.com>\r\n"
        'Content-Type: multipart/report; report-type=delivery-status; boundary="DSNBOUND"\r\n'
        "\r\n"
        "--DSNBOUND\r\n"
        "Content-Type: text/plain\r\n"
        "\r\n"
        "Address not found\r\n"
        "--DSNBOUND\r\n"
        "Content-Type: message/delivery-status\r\n"
        "\r\n"
        "Reporting-MTA: dns; googlemail.com\r\n"
        "Final-Recipient: rfc822; missing@mit.edu\r\n"
        "Action: failed\r\n"
        "Status: 5.1.1\r\n"
        "Diagnostic-Code: smtp; 550-5.1.1 The email account does not exist\r\n"
        "--DSNBOUND\r\n"
        "Content-Type: text/rfc822-headers\r\n"
        "\r\n"
        "Original-Message-ID: <step1-abc@toolbox24.me>\r\n"
        "--DSNBOUND--\r\n"
    )

    parsed = parse_gmail_raw_message(
        _encode_bytes(dsn_rfc.encode("utf-8")), gmail_id="gm-1", thread_id="th-1"
    )
    cls_val, conf = classify_message_deterministic(parsed)
    assert parsed["dsn"] is not None
    assert parsed["dsn"]["final_recipient"] == "missing@mit.edu"
    assert parsed["dsn"]["original_message_id"] == "<step1-abc@toolbox24.me>"
    assert cls_val == ReplyClassification.HARD_BOUNCE
    assert conf == 1.0


def test_opt_out_and_ooo_deterministic_classification() -> None:
    opt_msg = MIMEText("Please unsubscribe me from your list.", "plain")
    opt_msg["From"] = "librarian@uni.edu"
    opt_msg["Subject"] = "Re: Broken link"
    opt_msg["Message-ID"] = "<reply-1@uni.edu>"
    cls1, _ = classify_message_deterministic(
        parse_gmail_raw_message(_encode_bytes(opt_msg.as_bytes()), gmail_id="gm-2", thread_id="th-2")
    )
    assert cls1 == ReplyClassification.OPT_OUT

    ooo_msg = MIMEText("I am currently out of office returning Monday.", "plain")
    ooo_msg["From"] = "prof@uni.edu"
    ooo_msg["Subject"] = "Automatic reply: Out of office"
    ooo_msg["Auto-Submitted"] = "auto-replied"
    ooo_msg["Message-ID"] = "<reply-2@uni.edu>"
    cls2, _ = classify_message_deterministic(
        parse_gmail_raw_message(_encode_bytes(ooo_msg.as_bytes()), gmail_id="gm-3", thread_id="th-3")
    )
    assert cls2 == ReplyClassification.OOO
