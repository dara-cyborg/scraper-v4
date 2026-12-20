import os
import secrets
import tempfile
from pathlib import Path
from typing import Literal

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator


class Settings(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)
    host: Literal["127.0.0.1"] = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65535)
    data_dir: Path = Path("data")
    allowed_origins: tuple[str, ...]
    auth_token: SecretStr = SecretStr("")
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    @field_validator("allowed_origins")
    @classmethod
    def check_origins(cls, origins: tuple[str, ...]) -> tuple[str, ...]:
        import re

        for origin in origins:
            if not re.fullmatch(
                r"http://(?:127\.0\.0\.1|localhost):[0-9]{1,5}|chrome-extension://[a-p]{32}", origin
            ):
                raise ValueError("Expected an explicit local or extension origin")
        return origins


def load_settings(env_file: Path = Path(".env")) -> Settings:
    env = {**dotenv_values(env_file, interpolate=False), **os.environ}
    fields = {
        k: env["HUB_" + k.upper()] for k in Settings.model_fields if "HUB_" + k.upper() in env
    }
    port = fields.get("port", "8000")
    origins = fields.get("allowed_origins") or f"http://127.0.0.1:{port},http://localhost:{port}"
    fields["allowed_origins"] = [
        s.strip()
        for s in origins.split(",")
        if s.strip() != "chrome-extension://<stable-extension-id>"
    ]
    if "data_dir" not in fields and os.getenv("APPDATA"):
        fields["data_dir"] = str(Path(os.environ["APPDATA"]) / "comment-hub")
    return Settings.model_validate(fields)


def restrict_windows_file(path: Path) -> None:
    import win32api
    import win32security as security

    token = security.OpenProcessToken(win32api.GetCurrentProcess(), 8)
    sid = security.GetTokenInformation(token, security.TokenUser)[0]
    acl = security.ACL()
    acl.AddAccessAllowedAce(security.ACL_REVISION, 0x1F01FF, sid)
    security.SetNamedSecurityInfo(
        str(path),
        security.SE_FILE_OBJECT,
        security.DACL_SECURITY_INFORMATION | security.PROTECTED_DACL_SECURITY_INFORMATION,
        None,
        None,
        acl,
        None,
    )


def resolve_token(settings: Settings) -> SecretStr:
    if settings.auth_token.get_secret_value():
        return settings.auth_token
    directory = settings.data_dir
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / "auth.token"
    if not path.exists():
        # Publish only a fully written, private token. Concurrent startups share the winner.
        fd, name = tempfile.mkstemp(dir=directory)
        temporary = Path(name)
        try:
            with os.fdopen(fd, "w", encoding="ascii") as output:
                if os.name == "nt":
                    restrict_windows_file(temporary)
                output.write(secrets.token_urlsafe(32))
            try:
                os.link(temporary, path)
            except FileExistsError:
                pass
        finally:
            temporary.unlink(missing_ok=True)
    value = path.read_text(encoding="ascii").strip()
    if not value:
        raise RuntimeError("Empty hub token file")
    return SecretStr(value)
