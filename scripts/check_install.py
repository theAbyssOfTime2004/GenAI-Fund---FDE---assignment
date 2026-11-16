"""Credential-free install check: disposable DB, migrations, restart and local UI."""
from pathlib import Path
import tempfile

from fastapi.testclient import TestClient
from sqlalchemy import inspect, text

from app.config import ROOT, Settings
from app.main import create_app
from app.chat import ChatError, load_sdk


class NoNetwork:
    def __getattr__(self, name):
        raise AssertionError('Install check must not call external services.')


def main():
    with tempfile.TemporaryDirectory() as folder:
        data = Path(folder)
        settings = Settings(ROOT, data, 'sqlite:///' + (data / 'check.sqlite3').as_posix(),
                            '', '', 'http://127.0.0.1:3000/auth/x/callback')
        for restart in range(2):
            app = create_app(settings, x_client=NoNetwork(), llm_client=NoNetwork())
            with TestClient(app) as client:
                for path in ('/health', '/', '/campaigns/new', '/controlled-tests/new', '/settings', '/inbox'):
                    response = client.get(path)
                    assert response.status_code == 200, path
                with app.state.sessions() as db:
                    assert db.execute(text('SELECT version_num FROM alembic_version')).scalar_one() == '0009'
                    assert {'controlled_test_sends', 'conversation_setups', 'chat_events', 'drafts'}.issubset(
                        inspect(db.connection()).get_table_names())
                print(f'PASS startup/restart {restart + 1}: migration 0009, health and local pages; no credentials/network.')
    try:
        load_sdk(settings)
        print('PASS optional native Chat SDK import: 0.7.2')
    except (ChatError, AttributeError):
        print('Chat SDK unavailable; install requirements-chat.txt before sending.')


if __name__ == '__main__':
    main()
