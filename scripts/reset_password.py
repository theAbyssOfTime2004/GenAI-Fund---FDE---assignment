"""Give an app user a new one-time password (they must change it at the next sign in).

Usage: python -m scripts.reset_password <username>
Use the same APP_DATA_DIR as the running app.
"""
import sys

from sqlalchemy import func, select

from app.auth import generate_password, hash_password
from app.config import load_settings
from app.database import make_engine, migrate, session_factory
from app.models import User


def main(argv):
    if len(argv) != 2:
        print('Usage: python -m scripts.reset_password <username>')
        return 2
    settings = load_settings()
    engine = make_engine(settings)
    migrate(engine)
    password = generate_password()
    try:
        with session_factory(engine).begin() as db:
            user = db.scalar(select(User).where(func.lower(User.username) == argv[1].strip().lower()))
            if user is None:
                names = ', '.join(db.scalars(select(User.username))) or 'none'
                print(f'No user "{argv[1]}". Existing users: {names}')
                return 1
            user.password_hash = hash_password(password)
            user.must_change_password = True
            user.failed_logins = 0
            user.locked_until = None
    finally:
        engine.dispose()
    print(f'New one-time password for "{argv[1]}": {password}')
    print('They must choose their own password at the next sign in.')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
