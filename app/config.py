"""Local configuration; loading configuration never makes network requests."""
from dataclasses import dataclass, field
import os
import re
from pathlib import Path
import secrets
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Settings:
    root: Path
    data_dir: Path
    database_url: str
    client_id: str = field(repr=False)
    client_secret: str = field(repr=False)
    redirect_uri: str
    llm_api_key: str = field(default='', repr=False)
    llm_model: str = ''
    llm_base_url: str = 'https://api.openai.com/v1'
    llm_timeout_seconds: float = 120.0
    # 'schema' sends a JSON schema (best for hosted APIs); 'plain' sends no response_format,
    # for local servers whose forced-JSON decoding degrades the text (seen with oMLX).
    llm_json_mode: str = 'schema'
    # 'off' asks local Qwen-style servers to skip hidden thinking (chat_template_kwargs);
    # 'default' sends nothing extra, which hosted APIs expect.
    llm_thinking: str = 'default'
    # Hosted mode: app login required, X connected from the browser, messages sent
    # through the Direct Messages API (no Chat passcode or encryption SDK needed).
    hosted: bool = False
    public_url: str = ''
    admin_username: str = ''
    admin_password: str = field(default='', repr=False)

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_api_key and self.llm_model)

    @property
    def public_host(self) -> str:
        return urlsplit(self.public_url).hostname or '' if self.public_url else ''

    @property
    def allowed_hosts(self) -> list:
        hosts = ['127.0.0.1', 'localhost', 'testserver']
        if self.public_host:
            hosts.append(self.public_host)
        return hosts

    @property
    def secure_cookies(self) -> bool:
        return self.public_url.startswith('https://')

    @property
    def account_path(self) -> Path:
        return self.data_dir / 'x_account.json'

    @property
    def token_path(self) -> Path:
        return self.data_dir / 'tokens.json'

    def x_account_dir(self, owner) -> Path | None:
        """Hosted mode: each app user ('user-<id>') keeps their own X connection here."""
        if not isinstance(owner, str) or not re.fullmatch(r'user-[0-9]{1,12}', owner):
            return None
        return self.data_dir / 'x_accounts' / owner

    @property
    def oauth_configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    def session_secret(self) -> str:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        path = self.data_dir / 'web_session_secret'
        try:
            with path.open('x', encoding='utf-8') as stream:
                stream.write(secrets.token_urlsafe(48))
        except FileExistsError:
            pass
        return path.read_text(encoding='utf-8')


def _parse_timeout(raw: str | None, default: float, name: str) -> float:
    if raw is None or not str(raw).strip():
        return default
    try:
        value = float(str(raw).strip())
    except ValueError as exc:
        raise ValueError(f'{name} must be a positive number.') from exc
    if value <= 0:
        raise ValueError(f'{name} must be a positive number.')
    return value


def _json_mode(raw):
    value = (raw or 'schema').strip().lower()
    if value not in ('schema', 'plain'):
        raise ValueError('LLM_JSON_MODE must be "schema" or "plain".')
    return value


def _redirect_uri(configured, public_url, default):
    """With a public URL, X must send people back to that same site, or the
    login cookie (set for the public site) is missing and every form fails."""
    configured = (configured or '').strip()
    if public_url and (not configured or urlsplit(configured).hostname != urlsplit(public_url).hostname):
        return default
    return configured or default


def _thinking(raw):
    value = (raw or 'default').strip().lower()
    if value not in ('default', 'off'):
        raise ValueError('LLM_THINKING must be "default" or "off".')
    return value


def load_settings(root: Path = ROOT) -> Settings:
    values = {}
    env = root / '.env'
    if env.exists():
        for line in env.read_text(encoding='utf-8-sig').splitlines():
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            if '=' not in line:
                raise ValueError('Invalid .env line: expected KEY=value.')
            key, value = line.split('=', 1)
            values[key.strip()] = value.strip().strip('"').strip("'")
    values.update(os.environ)
    data_dir = Path(values.get('APP_DATA_DIR', str(root / '.local')))
    if not data_dir.is_absolute():
        data_dir = root / data_dir
    hosted = values.get('APP_MODE', 'local').strip().lower() == 'hosted'
    public_url = values.get('APP_PUBLIC_URL', '').strip().rstrip('/')
    if public_url and not urlsplit(public_url).hostname:
        raise ValueError('APP_PUBLIC_URL must be a full URL such as https://outreach.example.com')
    default_redirect = (public_url + '/auth/x/callback') if public_url else 'http://127.0.0.1:3000/auth/x/callback'
    return Settings(
        root=root, data_dir=data_dir,
        database_url='sqlite:///' + (data_dir / 'outreach.sqlite3').as_posix(),
        client_id=values.get('X_CLIENT_ID', ''), client_secret=values.get('X_CLIENT_SECRET', ''),
        redirect_uri=_redirect_uri(values.get('X_REDIRECT_URI'), public_url, default_redirect),
        hosted=hosted, public_url=public_url,
        admin_username=values.get('ADMIN_USERNAME', '').strip(),
        admin_password=values.get('ADMIN_PASSWORD', ''),
        llm_api_key=values.get('LLM_API_KEY', ''), llm_model=values.get('LLM_MODEL', ''),
        llm_base_url=values.get('LLM_BASE_URL', 'https://api.openai.com/v1').rstrip('/'),
        llm_timeout_seconds=_parse_timeout(values.get('LLM_TIMEOUT_SECONDS'), 120.0, 'LLM_TIMEOUT_SECONDS'),
        llm_json_mode=_json_mode(values.get('LLM_JSON_MODE')),
        llm_thinking=_thinking(values.get('LLM_THINKING')),
    )
