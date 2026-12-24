"""Identity of this studio.

Everything platform-specific about naming lives here, so the rest of the
package can stay identical to its copy in the sibling studio.
"""

import re
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version


@dataclass(frozen=True)
class Studio:
    name: str
    platform: str
    distribution: str
    package: str
    command: str
    config_env: str


STUDIO = Studio(
    name="Cimian Web Studio",
    platform="Cimian",
    distribution="cimian-web-studio",
    package="cimian_web_studio",
    command="cwsctl",
    config_env="CIMIAN_WEB_STUDIO_CONFIG",
)

# Packages from other projects this studio must never import.
FORBIDDEN_IMPORTS = ("fleetmate", "fleetmate_web_admin", "munki_web_studio")


def dated(text: str) -> str:
    """Python packaging drops the leading zeros of a date version, YYYY.MM.DD.HHMM.
    Put them back, so the studio reports the same text as the release tag."""
    found = re.fullmatch(r"(20\d\d)\.(\d{1,2})\.(\d{1,2})\.(\d{1,4})", text)
    if found is None:
        return text
    year, month, day, time = (int(part) for part in found.groups())
    return f"{year}.{month:02}.{day:02}.{time:04}"


try:
    __version__ = dated(version(STUDIO.distribution))
except PackageNotFoundError:  # pragma: no cover - only when run from an uninstalled tree
    __version__ = "0.0.0"
