"""Host implementations shipped with the app."""

from types import MappingProxyType

from .conductor import Conductor

BUILTIN_HOSTS = MappingProxyType({"conductor": Conductor})
