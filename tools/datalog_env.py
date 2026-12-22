"""Settings shared by the tools scripts, read from the environment and the project's .env."""
import os
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

# Variables already set in the environment take priority over .env.
load_dotenv(Path(__file__).resolve().parent.parent / '.env')

TRUE_VALUES = {'1', 'true', 'yes', 'on'}
FALSE_VALUES = {'', '0', 'false', 'no', 'off'}


def env_path(name: str) -> Optional[Path]:
    """Return the path in environment variable name, or None if it is unset or empty."""
    value = os.environ.get(name)
    return Path(value) if value else None


def env_enabled(name: str) -> bool:
    """Return whether the boolean environment variable name is true (unset means false)."""
    value = os.environ.get(name, '').strip().lower()
    if value in TRUE_VALUES:
        return True
    if value in FALSE_VALUES:
        return False
    raise ValueError(f'{name} must be true or false, not {os.environ[name]!r}')
