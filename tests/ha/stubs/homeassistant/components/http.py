from dataclasses import dataclass


@dataclass(frozen=True)
class StaticPathConfig:
    url_path: str
    path: str
    cache_headers: bool = True
