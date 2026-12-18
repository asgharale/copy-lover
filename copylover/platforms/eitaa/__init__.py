from ..registry import register
from .external import EitaaClient

register("eitaa", EitaaClient)   # send-only: no parser