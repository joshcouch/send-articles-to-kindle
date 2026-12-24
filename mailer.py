"""SMTP delivery for sending generated EPUB files to a Kindle address."""

from __future__ import annotations

import logging
import os
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from pathlib import Path

from dotenv import load_dotenv

logger = logging.getLogger(__name__)

# Amazon Send-to-Kindle attachment limit is 50 MB (base64 overhead makes ~37 MB safer)
KINDLE_MAX_FILE_BYTES = 50 * 1024 * 1024


@dataclass(frozen=True)
class MailerConfig:
    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_pass: str
    kindle_email: str
    from_email: str

    @classmethod
    def from_env(cls, env_file: Path | str | None = None) -> MailerConfig:
        load_dotenv(dotenv_path=env_file)
        required = ("SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASS", "KINDLE_EMAIL")
        missing = [key for key in required if not os.getenv(key)]
        if missing:
            raise ValueError(
                f"Missing required environment variable(s): {', '.join(missing)}. "
                "Copy .env.example to .env and fill in your SMTP and Kindle settings."
            )
        try:
            port = int(os.environ["SMTP_PORT"])
        except ValueError as exc:
            raise ValueError(f"SMTP_PORT must be an integer, got: {os.environ['SMTP_PORT']!r}") from exc

        smtp_user = os.environ["SMTP_USER"].strip()
        return cls(
            smtp_host=os.environ["SMTP_HOST"].strip(),
            smtp_port=port,
            smtp_user=smtp_user,
            smtp_pass=os.environ["SMTP_PASS"],
            kindle_email=os.environ["KINDLE_EMAIL"].strip(),
            from_email=os.getenv("SMTP_FROM", smtp_user).strip(),
        )


def build_epub_email(
    epub_path: Path,
    config: MailerConfig,
    subject: str | None = None,
) -> EmailMessage:
    """Create an EmailMessage with the EPUB attached."""
    if not epub_path.exists():
        raise FileNotFoundError(f"EPUB file not found: {epub_path}")

    data = epub_path.read_bytes()
    if len(data) > KINDLE_MAX_FILE_BYTES:
        size_mb = len(data) / (1024 * 1024)
        raise ValueError(
            f"EPUB '{epub_path.name}' is {size_mb:.1f} MB, exceeding Amazon's 50 MB email limit."
        )

    msg = EmailMessage()
    msg["From"] = config.from_email
    msg["To"] = config.kindle_email
    msg["Subject"] = subject or epub_path.stem
    msg.set_content(f"Attached: {epub_path.name}\n")
    msg.add_attachment(
        data,
        maintype="application",
        subtype="epub+zip",
        filename=epub_path.name,
    )
    return msg


def send_epub(
    epub_path: Path | str,
    config: MailerConfig | None = None,
    subject: str | None = None,
    timeout: float = 60.0,
) -> None:
    """Send an EPUB file to the configured Kindle email address via SMTP."""
    cfg = config or MailerConfig.from_env()
    path = Path(epub_path)
    msg = build_epub_email(path, cfg, subject=subject)

    size_mb = path.stat().st_size / (1024 * 1024)
    logger.info(
        "Sending '%s' (%.2f MB) to %s via %s:%d",
        path.name,
        size_mb,
        cfg.kindle_email,
        cfg.smtp_host,
        cfg.smtp_port,
    )

    context = ssl.create_default_context()
    if cfg.smtp_port == 465:
        with smtplib.SMTP_SSL(
            cfg.smtp_host,
            cfg.smtp_port,
            timeout=timeout,
            context=context,
        ) as server:
            server.login(cfg.smtp_user, cfg.smtp_pass)
            server.send_message(msg)
    else:
        with smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=timeout) as server:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
            server.login(cfg.smtp_user, cfg.smtp_pass)
            server.send_message(msg)

    logger.info("Successfully emailed '%s' to %s", path.name, cfg.kindle_email)
