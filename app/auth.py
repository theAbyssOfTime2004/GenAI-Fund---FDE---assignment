"""App login for hosted mode: scrypt password hashes, lockout after failed tries."""
from datetime import timedelta
import base64
import hashlib
import hmac
import secrets
import string

from sqlalchemy import func, select

from app.models import User, utcnow

MAX_FAILED = 5
LOCK_MINUTES = 15
MIN_PASSWORD = 12
# A fixed hash used when the username does not exist, so both paths take the same time.
_DUMMY = None


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode('utf-8'), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return 'scrypt$' + base64.b64encode(salt).decode() + '$' + base64.b64encode(digest).decode()


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, salt, digest = stored.split('$')
        if scheme != 'scrypt':
            return False
        expected = base64.b64decode(digest)
        actual = hashlib.scrypt(password.encode('utf-8'), salt=base64.b64decode(salt),
                                n=2 ** 14, r=8, p=1, dklen=len(expected))
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def generate_password(length=18) -> str:
    alphabet = string.ascii_letters + string.digits
    return ''.join(secrets.choice(alphabet) for _ in range(length))


def check_new_password(password: str, username: str = '') -> None:
    if len(password) < MIN_PASSWORD:
        raise ValueError(f'Use at least {MIN_PASSWORD} characters.')
    if password.lower() in {username.lower(), 'password', 'admin', 'genaifund'} or len(set(password)) < 5:
        raise ValueError('This password is too easy to guess. Choose a different one.')


def user_count(db) -> int:
    return db.scalar(select(func.count()).select_from(User)) or 0


def create_user(db, username: str, password: str, must_change: bool = True) -> User:
    username = username.strip()
    if not 2 <= len(username) <= 60 or not all(c.isalnum() or c in '._-' for c in username):
        raise ValueError('Username must be 2 to 60 letters, numbers, dots, dashes or underscores.')
    if db.scalar(select(User).where(func.lower(User.username) == username.lower())):
        raise ValueError('That username already exists.')
    user = User(username=username, password_hash=hash_password(password), must_change_password=must_change)
    db.add(user)
    db.flush()
    return user


def authenticate(db, username: str, password: str):
    """Return (user, error). Locks an account for a while after repeated failures."""
    global _DUMMY
    user = db.scalar(select(User).where(func.lower(User.username) == username.strip().lower()))
    if user is None:
        if _DUMMY is None:
            _DUMMY = hash_password(secrets.token_hex(8))
        verify_password(password, _DUMMY)
        return None, 'Wrong username or password.'
    now = utcnow()
    locked = user.locked_until
    if locked is not None and locked.tzinfo is None:
        locked = locked.replace(tzinfo=now.tzinfo)
    if locked and locked > now:
        minutes = max(1, int((locked - now).total_seconds() // 60) + 1)
        return None, f'Too many failed attempts. Try again in {minutes} minutes.'
    if not verify_password(password, user.password_hash):
        user.failed_logins += 1
        if user.failed_logins >= MAX_FAILED:
            user.failed_logins = 0
            user.locked_until = now + timedelta(minutes=LOCK_MINUTES)
            return None, f'Too many failed attempts. Try again in {LOCK_MINUTES} minutes.'
        return None, 'Wrong username or password.'
    user.failed_logins = 0
    user.locked_until = None
    return user, None


def change_password(db, user_id: int, current: str, new: str, confirm: str) -> None:
    user = db.get(User, user_id)
    if user is None:
        raise ValueError('Please sign in again.')
    if not verify_password(current, user.password_hash):
        raise ValueError('Your current password is not correct.')
    if new != confirm:
        raise ValueError('The two new passwords do not match.')
    if new == current:
        raise ValueError('Choose a new password that is different from the current one.')
    check_new_password(new, user.username)
    user.password_hash = hash_password(new)
    user.must_change_password = False
