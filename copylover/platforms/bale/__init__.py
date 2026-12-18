from ..registry import register
from .external import BaleClient
from .parser import BaleParser

register("bale", BaleClient, BaleParser)