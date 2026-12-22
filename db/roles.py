"""Let the backend's own database accounts log in, with the passwords in their URLs.

What the accounts may do is set by db/migrations/0005_runtime_roles.sql. Put READONLY_DATABASE_URL and
SESSION_DATABASE_URL in .env, then:
    uv run python -m db.migrate
    uv run python -m db.roles
Run it again after changing a password in .env.
"""

import sys

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from backend.config import get_settings


class RoleError(RuntimeError):
    pass


def password_for(role: str, url: str) -> str:
    """The password in `url`, which has to log in as `role`."""
    params = conninfo_to_dict(url)
    if params.get("user") != role:
        raise RoleError(f"This URL logs in as {params.get('user')!r}, not as {role}.")
    if not params.get("password"):
        raise RoleError(f"The URL for {role} has no password.")
    return str(params["password"])


def enable_logins(owner_url: str, urls: dict[str, str]) -> None:
    """Set the password of each role (role name -> its URL). All URLs are checked before any change."""
    passwords = {role: password_for(role, url) for role, url in urls.items()}
    with psycopg.connect(owner_url, autocommit=True) as conn:
        for role, password in passwords.items():
            conn.execute(
                sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(role), sql.Literal(password))
            )


def main() -> None:
    settings = get_settings()
    urls = {"rag_readonly": settings.readonly_database_url, "rag_session": settings.session_database_url}
    missing = [role for role, url in urls.items() if not url]
    if missing:
        sys.exit("Set READONLY_DATABASE_URL and SESSION_DATABASE_URL in .env first (see .env.example).")
    try:
        enable_logins(settings.database_url, urls)
    except RoleError as error:
        sys.exit(str(error))
    except psycopg.errors.UndefinedObject:
        sys.exit("The roles do not exist yet. Run `uv run python -m db.migrate` first.")
    print("rag_readonly and rag_session can log in.")


if __name__ == "__main__":
    main()
