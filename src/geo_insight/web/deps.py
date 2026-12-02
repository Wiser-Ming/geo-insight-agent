from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit


@dataclass(frozen=True)
class WebSettings:
    data_directory: Path
    origin: str
    project_id: str
    local_token: str | None = None
    session_seconds: int = 8 * 60 * 60
    reviewer_id: str | None = None
    reviewer_token: str | None = None

    def __post_init__(self) -> None:
        parts = urlsplit(self.origin)
        if (parts.scheme != "http" or parts.hostname not in {"127.0.0.1", "localhost"} or parts.path
            or parts.query or parts.fragment or parts.username is not None):
            raise ValueError("Workbench requires a local HTTP origin")
        if not self.project_id or self.session_seconds <= 0 or self.local_token is not None and len(self.local_token) < 16:
            raise ValueError("Invalid workbench project, session duration or optional access token")
        if self.reviewer_id is not None or self.reviewer_token is not None:
            if (not self.reviewer_id or not self.reviewer_token or len(self.reviewer_token) < 16
                or self.reviewer_token == self.local_token):
                raise ValueError("Professional review requires a separate configured project member and local token")
