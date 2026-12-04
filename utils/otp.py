import secrets
import time

from config import Config
from utils.gmail_service import (
    EmailDeliveryResult,
    GmailEmailService,
    RESULT_AMBIGUOUS,
    RESULT_FAILURE,
    RESULT_SUCCESS,
)


class OTPManager:
    # Bounded retry configuration for transient Gmail API network failures.
    MAX_SEND_ATTEMPTS = 3
    RETRY_DELAY_SECONDS = 2

    @staticmethod
    def _mask_email_log(email):
        """Mask an email address for logging — never expose the full address."""
        return GmailEmailService.mask_email(email)
    @staticmethod
    def generate_otp():
        return str(secrets.randbelow(900000) + 100000)

    @staticmethod
    def store_otp(email, otp, purpose='login', ip_address=None):
        from flask import session
        key = f'otp_{purpose}_{email}'
        stored = session.get(key)
        if stored:
            resend_count = stored.get('resend_count', 0)
        else:
            resend_count = 0
        session[key] = {
            'otp': otp,
            'timestamp': time.time(),
            'attempts': 0,
            'resend_count': resend_count,
            'ip_address': ip_address,
            'purpose': purpose,
        }
        session.permanent = True

    @staticmethod
    def verify_otp(email, otp, purpose='login'):
        from flask import session, flash
        key = f'otp_{purpose}_{email}'
        stored = session.get(key)

        if not stored:
            flash('OTP expired or not found. Please request a new one.', 'danger')
            return False

        if time.time() - stored['timestamp'] > Config.OTP_EXPIRY_SECONDS:
            session.pop(key, None)
            flash('OTP expired. Please request a new one.', 'danger')
            return False

        stored['attempts'] += 1
        if stored['attempts'] > Config.OTP_MAX_VERIFICATION_ATTEMPTS:
            session.pop(key, None)
            flash('Too many verification attempts. Please request a new OTP.', 'danger')
            return False

        if stored['otp'] == otp:
            session.pop(key, None)
            return True

        flash('Invalid OTP. Please try again.', 'danger')
        return False

    @staticmethod
    def is_otp_valid(email, purpose='login'):
        """Return True if a non-expired OTP challenge exists for *email*.

        Unlike ``verify_otp``, this method has **no side effects**: it does
        not increment the attempt counter, pop the session key, or show a
        flash message.  Useful for detecting duplicate submissions and
        deciding whether to show the existing OTP screen.
        """
        from flask import session
        key = f'otp_{purpose}_{email}'
        stored = session.get(key)
        if not stored:
            return False
        return time.time() - stored.get('timestamp', 0) <= Config.OTP_EXPIRY_SECONDS

    @staticmethod
    def can_resend(email, purpose='login'):
        """Check whether a resend is allowed.

        Returns (allowed, reason) tuple.  ``allowed`` is True when a new OTP
        can be sent.  ``reason`` is a user-facing string when not allowed.
        """
        from flask import session
        key = f'otp_{purpose}_{email}'
        stored = session.get(key)

        if not stored:
            return True, None

        resend_count = stored.get('resend_count', 0)
        if resend_count >= Config.OTP_MAX_RESENDS:
            return False, 'max_resends_reached'

        last_sent = stored.get('timestamp', 0)
        now = time.time()
        cooldown_remaining = Config.OTP_RESEND_COOLDOWN_SECONDS - (now - last_sent)
        if cooldown_remaining > 0:
            return False, f'cooldown:{int(cooldown_remaining)}'

        return True, None

    @staticmethod
    def increment_resend_count(email, purpose='login'):
        """Increment the resend counter after a successful email send."""
        from flask import session
        key = f'otp_{purpose}_{email}'
        stored = session.get(key)
        if stored:
            stored['resend_count'] = stored.get('resend_count', 0) + 1
            stored['timestamp'] = time.time()
            session[key] = stored

    @staticmethod
    def get_resend_remaining(email, purpose='login'):
        """Return the number of resends still available (0 to OTP_MAX_RESENDS)."""
        from flask import session
        key = f'otp_{purpose}_{email}'
        stored = session.get(key)
        if not stored:
            return Config.OTP_MAX_RESENDS
        return max(0, Config.OTP_MAX_RESENDS - stored.get('resend_count', 0))

    @staticmethod
    def send_email(to_email, subject, body, text_body=None, attachments=None, cc=None, bcc=None):
        """Send an email via the centralized Gmail API HTTPS service."""
        return GmailEmailService.send_email(
            to_email,
            subject,
            body,
            text_body=text_body,
            attachments=attachments,
            cc=cc,
            bcc=bcc,
            max_attempts=OTPManager.MAX_SEND_ATTEMPTS,
            retry_delay=OTPManager.RETRY_DELAY_SECONDS,
        )

    @staticmethod
    def is_configured():
        """Return True when Gmail API OAuth 2.0 credentials are configured."""
        return GmailEmailService.is_configured()

    @staticmethod
    def send_otp_email(to_email, otp, purpose='login'):
        subject_map = {
            'login': 'Your StudyHub Login OTP',
            'register': 'Your StudyHub Registration OTP',
            'forgot': 'Your StudyHub Password Reset OTP',
            'delete_account': 'Confirm Your Account Deletion - StudyHub'
        }
        action_map = {
            'login': 'sign in to your StudyHub account',
            'register': 'verify your StudyHub registration',
            'forgot': 'reset your StudyHub password',
            'delete_account': 'confirm deletion of your StudyHub account',
        }

        subject = subject_map.get(purpose, 'Your StudyHub OTP')
        action_text = action_map.get(purpose, f'complete your {purpose} verification')
        expiry_minutes = max(1, Config.OTP_EXPIRY_SECONDS // 60)

        if purpose == 'delete_account':
            text_body = (
                f'StudyHub - Account Deletion Confirmation\n\n'
                f'We received a request to permanently delete your StudyHub account.\n'
                f'Your verification code is: {otp}\n\n'
                f'This code expires in {expiry_minutes} minute(s). After verification, '
                f'your account will be permanently deleted and cannot be recovered.\n\n'
                f'If you did not request account deletion, you can safely ignore this email.'
            )
            body = f"""
            <html>
                <body style="margin: 0; padding: 0; background-color: #fef2f2; font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif;">
                    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background-color: #fef2f2; padding: 40px 0;">
                        <tr>
                            <td align="center">
                                <table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0" style="max-width: 600px; width: 100%;">
                                    <tr>
                                        <td style="background: linear-gradient(135deg, #dc2626 0%, #b91c1c 100%); padding: 32px 30px; border-radius: 12px 12px 0 0; text-align: center;">
                                            <h1 style="margin: 0; font-size: 28px; font-weight: 700; color: #ffffff; letter-spacing: -0.5px;">StudyHub</h1>
                                            <p style="margin: 8px 0 0; font-size: 14px; color: rgba(255,255,255,0.9);">Account Deletion Confirmation</p>
                                        </td>
                                    </tr>
                                    <tr>
                                        <td style="background-color: #ffffff; padding: 36px 30px; border-radius: 0 0 12px 12px; box-shadow: 0 4px 20px rgba(220, 38, 38, 0.08);">
                                            <h2 style="margin: 0 0 8px; font-size: 20px; font-weight: 600; color: #dc2626;">Delete Account Confirmation</h2>
                                            <p style="margin: 0 0 24px; font-size: 15px; color: #475569; line-height: 1.6;">
                                                We received a request to permanently delete your StudyHub account. Use the verification code below to confirm this action.
                                            </p>
                                            <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
                                                <tr>
                                                    <td align="center" style="padding: 20px 0;">
                                                        <div style="display: inline-block; background-color: #fef2f2; border: 2px solid #dc2626; border-radius: 10px; padding: 20px 36px; min-width: 240px;">
                                                            <span style="font-size: 34px; font-weight: 700; color: #dc2626; letter-spacing: 6px;">{otp}</span>
                                                        </div>
                                                    </td>
                                                </tr>
                                            </table>
                                            <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin-top: 24px;">
                                                <tr>
                                                    <td style="background-color: #fef3c7; border-left: 4px solid #f59e0b; padding: 14px 18px; border-radius: 6px;">
                                                        <p style="margin: 0; font-size: 14px; color: #92400e; line-height: 1.5;">
                                                            <strong>Warning:</strong> This code expires in {expiry_minutes} minute(s). After verification, your account will be permanently deleted and cannot be recovered.
                                                        </p>
                                                    </td>
                                                </tr>
                                            </table>
                                            <p style="margin: 24px 0 0; font-size: 14px; color: #64748b; line-height: 1.6;">
                                                If you did not request account deletion, please ignore this email and your account will remain safe.
                                            </p>
                                        </td>
                                    </tr>
                                    <tr>
                                        <td style="padding: 20px 30px 0; text-align: center;">
                                            <p style="margin: 0; font-size: 13px; color: #94a3b8;">
                                                &copy; {Config.APP_NAME} - College Study Material Platform
                                            </p>
                                        </td>
                                    </tr>
                                </table>
                            </td>
                        </tr>
                    </table>
                </body>
            </html>
            """
        else:
            text_body = (
                f'StudyHub Verification Code\n\n'
                f'Use the one-time verification code below to {action_text}:\n\n'
                f'{otp}\n\n'
                f'This code expires in {expiry_minutes} minute(s). Do not share it with anyone.\n\n'
                f'If you did not request this code, you can safely ignore this email.'
            )
            body = f"""
            <html>
                <body style="margin: 0; padding: 0; background-color: #f4f6f8; font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif;">
                    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background-color: #f4f6f8; padding: 40px 0;">
                        <tr>
                            <td align="center">
                                <table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0" style="max-width: 600px; width: 100%;">
                                    <tr>
                                        <td style="background-color: #2563eb; padding: 32px 30px; border-radius: 12px 12px 0 0; text-align: center;">
                                            <h1 style="margin: 0; font-size: 28px; font-weight: 700; color: #ffffff; letter-spacing: -0.5px;">StudyHub</h1>
                                            <p style="margin: 8px 0 0; font-size: 14px; color: rgba(255,255,255,0.9);">College Study Material Platform</p>
                                        </td>
                                    </tr>
                                    <tr>
                                        <td style="background-color: #ffffff; padding: 36px 30px; border-radius: 0 0 12px 12px; box-shadow: 0 4px 20px rgba(0,0,0,0.06);">
                                            <h2 style="margin: 0 0 8px; font-size: 20px; font-weight: 600; color: #1e293b;">Verification Code</h2>
                                            <p style="margin: 0 0 24px; font-size: 15px; color: #475569; line-height: 1.6;">
                                                Use the one-time verification code below to {action_text}.
                                            </p>
                                            <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
                                                <tr>
                                                    <td align="center" style="padding: 20px 0;">
                                                        <div style="display: inline-block; background-color: #f8fafc; border: 2px solid #2563eb; border-radius: 10px; padding: 20px 36px; min-width: 240px;">
                                                            <span style="font-size: 34px; font-weight: 700; color: #1d4ed8; letter-spacing: 6px;">{otp}</span>
                                                        </div>
                                                    </td>
                                                </tr>
                                            </table>
                                            <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin-top: 24px;">
                                                <tr>
                                                    <td style="background-color: #fef3c7; border-left: 4px solid #f59e0b; padding: 14px 18px; border-radius: 6px;">
                                                        <p style="margin: 0; font-size: 14px; color: #92400e; line-height: 1.5;">
                                                            <strong>Expires in {expiry_minutes} minute(s).</strong> Please enter this code before it expires and do not share it with anyone.
                                                        </p>
                                                    </td>
                                                </tr>
                                            </table>
                                            <p style="margin: 24px 0 0; font-size: 14px; color: #64748b; line-height: 1.6;">
                                                If you did not request this code, you can safely ignore this email. Your account will remain secure.
                                            </p>
                                        </td>
                                    </tr>
                                    <tr>
                                        <td style="padding: 20px 30px 0; text-align: center;">
                                            <p style="margin: 0; font-size: 13px; color: #94a3b8;">
                                                &copy; {Config.APP_NAME} - College Study Material Platform
                                            </p>
                                        </td>
                                    </tr>
                                </table>
                            </td>
                        </tr>
                    </table>
                </body>
            </html>
            """

        return OTPManager.send_email(to_email, subject, body, text_body=text_body)

    @staticmethod
    def send_notification_email(to_email, subject, body):
        """Send a plain notification email (not an OTP).

        Reuses the same Gmail API HTTPS service as OTP emails.
        Returns an ``EmailDeliveryResult``.  Callers that only need a
        success/failure boolean can use ``bool(result)``.
        """
        if not OTPManager.is_configured():
            return RESULT_FAILURE
        return OTPManager.send_email(to_email, subject, body)
