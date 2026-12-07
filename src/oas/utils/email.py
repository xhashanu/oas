#!/usr/bin/env python3
"""
OAS Email Utilities - MX check, SMTP verification, sending (Phase 2)
"""

import asyncio
import dns.resolver
import dns.exception
import smtplib
import socket
from typing import Dict, Any, List, Optional
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

from oas.config import settings


async def check_mx(domain: str) -> Dict[str, Any]:
    """Check MX records for a domain."""
    try:
        resolver = dns.resolver.AsyncResolver()
        answers = await resolver.resolve(domain, 'MX')
        
        records = []
        for rdata in answers:
            records.append({
                "priority": rdata.preference,
                "host": str(rdata.exchange).rstrip('.'),
            })
        
        # Sort by priority
        records.sort(key=lambda x: x["priority"])
        
        return {
            "domain": domain,
            "has_mx": True,
            "records": records,
        }
    except dns.resolver.NoAnswer:
        return {"domain": domain, "has_mx": False, "records": [], "error": "No MX records"}
    except dns.resolver.NXDOMAIN:
        return {"domain": domain, "has_mx": False, "records": [], "error": "Domain does not exist"}
    except dns.exception.DNSException as e:
        return {"domain": domain, "has_mx": False, "records": [], "error": str(e)}


async def verify_smtp(mx_host: str, test_email: str, timeout: int = 10) -> Dict[str, Any]:
    """Verify SMTP deliverability by connecting to MX host."""
    try:
        # Create SMTP connection
        loop = asyncio.get_event_loop()
        
        def _connect():
            smtp = smtplib.SMTP(timeout=timeout)
            smtp.connect(mx_host, 25)
            smtp.ehlo()
            # Try VRFY or RCPT TO
            try:
                code, msg = smtp.vrfy(test_email)
                if code == 250:
                    return {"deliverable": True, "method": "VRFY"}
            except:
                pass
            
            # Try RCPT TO
            try:
                smtp.mail("verify@toolbox24.org")
                code, msg = smtp.rcpt(test_email)
                if code in (250, 251):
                    return {"deliverable": True, "method": "RCPT"}
                elif code == 550:
                    return {"deliverable": False, "reason": "Mailbox unavailable", "method": "RCPT"}
            except:
                pass
            
            return {"deliverable": None, "reason": "Could not verify"}
        
        result = await loop.run_in_executor(None, _connect)
        result["mx_host"] = mx_host
        return result
        
    except socket.timeout:
        return {"mx_host": mx_host, "deliverable": False, "reason": "Connection timeout"}
    except ConnectionRefusedError:
        return {"mx_host": mx_host, "deliverable": False, "reason": "Connection refused"}
    except smtplib.SMTPException as e:
        return {"mx_host": mx_host, "deliverable": False, "reason": f"SMTP error: {e}"}
    except Exception as e:
        return {"mx_host": mx_host, "deliverable": False, "reason": f"Error: {e}"}


async def send_email(
    to_email: str,
    subject: str,
    body: str,
    from_email: str = None,
    from_name: str = "Ashanul",
    reply_to: str = None,
    headers: Dict[str, str] = None,
) -> Dict[str, Any]:
    """Send email via SMTP (Phase 2 - requires SMTP config)."""
    if not settings.SMTP_HOST or not settings.SMTP_PASSWORD:
        return {"success": False, "error": "SMTP not configured"}
    
    from_email = from_email or f"outreach@{settings.PRIMARY_DOMAIN}"
    reply_to = reply_to or f"outreach@{settings.PRIMARY_DOMAIN}"
    
    # Create message
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = f"{from_name} <{from_email}>"
    msg["To"] = to_email
    msg["Reply-To"] = reply_to
    
    # Add custom headers
    if headers:
        for k, v in headers.items():
            msg[k] = v
    
    # Add unsubscribe header
    msg["List-Unsubscribe"] = f"<mailto:{reply_to}?subject=unsubscribe>"
    
    # Plain text body
    msg.attach(MIMEText(body, "plain", "utf-8"))
    
    try:
        loop = asyncio.get_event_loop()
        
        def _send():
            with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT) as smtp:
                smtp.starttls()
                smtp.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
                smtp.send_message(msg)
                return smtp
        
        await loop.run_in_executor(None, _send)
        return {"success": True, "message_id": msg.get("Message-ID")}
        
    except smtplib.SMTPRecipientsRefused as e:
        return {"success": False, "error": "Recipient refused", "bounced": True, "details": str(e)}
    except smtplib.SMTPSenderRefused as e:
        return {"success": False, "error": "Sender refused", "details": str(e)}
    except smtplib.SMTPAuthenticationError as e:
        return {"success": False, "error": "Authentication failed", "details": str(e)}
    except Exception as e:
        return {"success": False, "error": str(e)}


async def send_bulk_emails(emails: List[Dict[str, Any]], rate_limit: float = 1.0) -> List[Dict[str, Any]]:
    """Send multiple emails with rate limiting."""
    results = []
    
    for email_data in emails:
        result = await send_email(**email_data)
        results.append(result)
        
        # Rate limiting
        if rate_limit > 0:
            await asyncio.sleep(rate_limit)
    
    return results