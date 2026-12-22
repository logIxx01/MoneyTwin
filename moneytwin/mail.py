import os
import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path

from .finance import UserError
from .storage import email_address


def mail_available():
    return bool(os.environ.get('MONEYTWIN_SMTP_HOST') and os.environ.get('MONEYTWIN_SMTP_FROM'))


def send_mail(recipient, subject, body, attachment=None):
    host = os.environ.get('MONEYTWIN_SMTP_HOST')
    sender = os.environ.get('MONEYTWIN_SMTP_FROM')
    recipient = email_address(recipient)
    if not recipient:
        raise UserError('Введите адрес получателя.')
    if not host or not sender:
        raise UserError('Для отправки настройте SMTP по инструкции в README.')
    message = EmailMessage()
    message['From'], message['To'], message['Subject'] = sender, recipient, subject
    message.set_content(body)
    if attachment:
        path = Path(attachment)
        maintype, subtype = ('application', 'pdf') if path.suffix.lower() == '.pdf' else ('text', 'csv')
        message.add_attachment(path.read_bytes(), maintype=maintype, subtype=subtype, filename=path.name)
    try:
        with smtplib.SMTP(host, int(os.environ.get('MONEYTWIN_SMTP_PORT', '587')), timeout=8) as client:
            client.starttls(context=ssl.create_default_context())
            username = os.environ.get('MONEYTWIN_SMTP_USER')
            if username:
                client.login(username, os.environ.get('MONEYTWIN_SMTP_PASSWORD', ''))
            client.send_message(message)
    except (OSError, smtplib.SMTPException, ValueError) as error:
        raise UserError('Письмо не отправлено. Проверьте настройки SMTP и соединение.') from error


def send_reset(recipient, code):
    send_mail(recipient, 'Восстановление доступа к MoneyTwin', f'Код MoneyTwin: {code}. Он действителен 10 минут.')
