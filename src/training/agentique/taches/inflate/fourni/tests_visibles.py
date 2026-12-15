import zlib, gzip, time
from inflate import decompresser

cas = [b"", b"bonjour", b"abc" * 1000, bytes(range(256)) * 50]
for d in cas:
    assert decompresser(zlib.compress(d)) == d
    assert decompresser(gzip.compress(d)) == d
try:
    decompresser(zlib.compress(b"x" * 100)[:-1])
    raise SystemExit("un flux tronqué doit lever ValueError")
except ValueError:
    pass
print("tests visibles OK")
