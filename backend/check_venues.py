import ccxt.async_support as ccxt_async

supported = []
not_supported = []
for name in sorted(dir(ccxt_async)):
    if name.startswith('_') or not name.islower():
        continue
    cls = getattr(ccxt_async, name)
    if not isinstance(cls, type):
        continue
    try:
        inst = cls({})
        has = inst.has
        if 'watchOrderBook' in has:
            supported.append(name)
        else:
            not_supported.append(name)
    except Exception:
        continue

print("=== SUPPORTED watchOrderBook ===")
print(", ".join(supported))
print()
print("=== NOT supported ===")
print(", ".join(not_supported))
print()
print("=== TOTAL ===", len(supported), "supported,", len(not_supported), "not")
