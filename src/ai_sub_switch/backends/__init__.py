"""Provider implementations shipped with the app."""

from types import MappingProxyType

from .claude import Cswap
from .codex import Codex

BUILTIN_PROVIDERS = MappingProxyType({"claude": Cswap, "codex": Codex})
