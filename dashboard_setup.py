"""Print a salted password hash for dashboard configuration."""

import getpass
import secrets
import os
import shlex
import sys

from dashboard import password_hash


if __name__ == "__main__":
    password = getpass.getpass("Admin password: ")
    if not password or password != getpass.getpass("Confirm password: "):
        raise SystemExit("Passwords must be nonempty and match.")
    salt = secrets.token_hex(16)
    credential = f"{salt}:{password_hash(password, salt)}"
    if "--write-env" in sys.argv[1:]:
        api_key = getpass.getpass("OpenRouter API key (optional; press Enter to skip): ").strip()
        content = (f"ADMIN_PASSWORD_HASH={shlex.quote(credential)}\n"
                   f"DASHBOARD_SECRET={shlex.quote(secrets.token_hex(32))}\n"
                   "DASHBOARD_INSECURE_LOCAL=1\n"
                   f"OPENROUTER_API_KEY={shlex.quote(api_key)}\n")
        try:
            fd = os.open(".env", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            raise SystemExit(".env already exists; no settings were changed. Edit it directly instead.")
        with os.fdopen(fd, "w", encoding="utf-8") as env_file:
            env_file.write(content)
        print("Created .env for local dashboard use.")
    else:
        print(credential)
