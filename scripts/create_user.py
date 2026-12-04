"""Create an app login for hosted mode and print a one-time random password.

Usage: python -m scripts.create_user kai
The user must change this password the first time they sign in.
"""
import sys

from app.auth import create_user, generate_password
from app.config import load_settings
from app.database import make_engine, migrate, session_factory


def main(argv):
    if len(argv) != 2:
        print('Usage: python -m scripts.create_user <username>')
        return 2
    settings = load_settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    engine = make_engine(settings)
    migrate(engine)
    password = generate_password()
    try:
        with session_factory(engine).begin() as db:
            create_user(db, argv[1], password, must_change=True)
    except ValueError as exc:
        print(exc)
        return 1
    finally:
        engine.dispose()
    print(f'Created user "{argv[1]}".')
    print(f'One-time password: {password}')
    print('Send the username and password separately. The user must change the password at first sign in.')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
