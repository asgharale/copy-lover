from ..registry import register
from .external import TelegramClient
from .parser import TelegramParser

register("telegram", TelegramClient, TelegramParser)