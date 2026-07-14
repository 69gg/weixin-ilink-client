"""Built-artifact smoke test used by the release workflow."""

from weixin_ilink_client import PROTOCOL_COMPAT_VERSION, MemoryStateStore

assert PROTOCOL_COMPAT_VERSION == "2.4.6"
assert MemoryStateStore()
