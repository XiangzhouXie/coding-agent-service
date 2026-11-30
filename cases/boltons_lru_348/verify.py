"""Development acceptance for Boltons #348; kept outside the editable source."""

import json
import sys
from pathlib import Path


def initial_insert(cache_type):
    cache = cache_type()
    cache["a"] = 1
    return dict(cache)


def replacement_views(cache_type):
    cache = cache_type()
    cache["a"] = 1
    cache["a"] = 200
    return {
        "getitem": cache["a"],
        "get": cache.get("a"),
        "dict": dict(cache),
        "values": list(cache.values()),
        "items": [list(item) for item in cache.items()],
    }


def repeated_replacement(cache_type):
    cache = cache_type()
    for value in (1, 200, 300):
        cache["a"] = value
    return dict(cache)


def mapping_update(cache_type):
    cache = cache_type()
    cache["a"] = 1
    cache.update({"a": 200})
    return dict(cache)


def existing_setdefault(cache_type):
    cache = cache_type()
    cache["a"] = 1
    value = cache.setdefault("a", 200)
    return [value, dict(cache)]


def delete_reinsert(cache_type):
    cache = cache_type()
    cache["a"] = 1
    del cache["a"]
    cache["a"] = 200
    return dict(cache)


def capacity_eviction(cache_type):
    cache = cache_type(max_size=2)
    cache["a"] = 1
    cache["b"] = 2
    cache["c"] = 3
    return dict(cache)


def replacement_at_capacity(cache_type):
    cache = cache_type(max_size=2)
    cache["a"] = 1
    cache["b"] = 2
    cache["a"] = 200
    return {"size": len(cache), "dict": dict(cache)}


def read_then_evict(cache_type):
    cache = cache_type(max_size=2)
    cache["a"] = 1
    cache["b"] = 2
    cache["a"]
    cache["c"] = 3
    return dict(cache)


def main() -> int:
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(sys.argv[1]).resolve()))
    from boltons.cacheutils import LRI, LRU

    checks = [
        (initial_insert, {"a": 1}),
        (replacement_views, {
            "getitem": 200, "get": 200, "dict": {"a": 200},
            "values": [200], "items": [["a", 200]],
        }),
        (repeated_replacement, {"a": 300}),
        (mapping_update, {"a": 200}),
        (existing_setdefault, [1, {"a": 1}]),
        (delete_reinsert, {"a": 200}),
        (capacity_eviction, {"b": 2, "c": 3}),
        (replacement_at_capacity, {"size": 2, "dict": {"a": 200, "b": 2}}),
    ]
    failures = []
    total = 0
    for cache_type in (LRI, LRU):
        expected_eviction = {"b": 2, "c": 3} if cache_type is LRI else {"a": 1, "c": 3}
        for check, expected in [*checks, (read_then_evict, expected_eviction)]:
            total += 1
            try:
                actual = check(cache_type)
            # Candidate exceptions count as failed checks, and must stay in the report.
            except Exception as exc:  # noqa: BLE001
                actual = {"error": f"{type(exc).__name__}: {exc}"}
            if actual != expected:
                failures.append({
                    "check": f"{cache_type.__name__}.{check.__name__}",
                    "expected": expected,
                    "actual": actual,
                })
    print(json.dumps({
        "passed": total - len(failures), "total": total, "failures": failures,
    }, ensure_ascii=False))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
