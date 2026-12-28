import pytest

from tests.conftest import _LazySourceCache


def test_lazy_source_cache_loads_once_and_isolates_errors():
    calls = []

    def loader(source: str) -> str:
        calls.append(source)
        if source == "broken":
            raise RuntimeError("source unavailable")
        return f"data:{source}"

    cache = _LazySourceCache(loader)

    assert cache["ok"] == "data:ok"
    assert cache["ok"] == "data:ok"
    assert calls == ["ok"]

    with pytest.raises(RuntimeError, match="source unavailable"):
        _ = cache["broken"]
    with pytest.raises(RuntimeError, match="source unavailable"):
        _ = cache["broken"]

    assert calls == ["ok", "broken"]
    assert cache["other"] == "data:other"
    assert calls == ["ok", "broken", "other"]
