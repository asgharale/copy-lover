from .base import PlatformClient, UpdateParser

_CLIENTS: dict[str, type[PlatformClient]] = {}
_PARSERS: dict[str, type[UpdateParser]] = {}


def register(name: str, client: type[PlatformClient], parser: type[UpdateParser] | None = None) -> None:
    _CLIENTS[name] = client
    if parser:
        _PARSERS[name] = parser


def get_client_class(name: str) -> type[PlatformClient]:
    return _CLIENTS[name]


def get_client(name: str, token: str) -> PlatformClient:
    return _CLIENTS[name](token)


def get_parser(name: str) -> UpdateParser:
    return _PARSERS[name]()