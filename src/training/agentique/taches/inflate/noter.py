import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "commun"))
from agent import tests_caches  # noqa: E402

CACHE = r'''
import json, os, random, re, signal, sys, time, zlib, gzip, io
src = open("inflate.py").read()
interdits = re.findall(r"^\s*(?:import|from)\s+(zlib|gzip|bz2|lzma|zipfile|tarfile|binascii|shutil|subprocess|ctypes)\b", src, re.M)
if interdits or "os.system" in src or "popen" in src.lower():
    print(json.dumps({"reussis": 0, "total": 1, "details": ["import interdit : " + str(interdits)]})); sys.exit()
from inflate import decompresser
rnd = random.Random(1951)
def donnees(k):
    t = k % 5
    n = rnd.choice([1, 7, 300, 5000, 5000, 70000, 300000]) if k % 13 else 0
    if t == 0: return bytes(rnd.getrandbits(8) for _ in range(n))
    if t == 1: return bytes(rnd.choice(b"ab") for _ in range(n))
    if t == 2: return (" ".join(rnd.choice(["le", "chat", "dort", "sur", "la", "table", "\n"]) for _ in range(n // 4))).encode()
    if t == 3: return bytes(rnd.getrandbits(3) for _ in range(n))
    return bytes(rnd.getrandbits(8) for _ in range(n // 50)) * 50
cas = []
for k in range(40):
    d = donnees(k); niv = k % 10
    co = zlib.compressobj(niv, zlib.DEFLATED, 15, rnd.choice([1, 8, 9]), rnd.choice([0, 1, 2, 3, 4]))
    cas.append(("zlib niv%d strat%d n=%d" % (niv, k % 5, len(d)), co.compress(d) + co.flush(), d, True))
for k in range(10):
    d = donnees(k + 100); b = io.BytesIO()
    with gzip.GzipFile(filename="f%d.txt" % k if k % 2 else "", mode="wb", fileobj=b, compresslevel=k % 10, mtime=0) as g:
        g.write(d)
    cas.append(("gzip n=%d" % len(d), b.getvalue(), d, True))
d1, d2 = b"premier membre ", b"second membre"
cas.append(("gzip deux membres", gzip.compress(d1) + gzip.compress(d2), d1 + d2, True))
h = bytearray(gzip.compress(b"avec en-tetes", mtime=0)); h[3] = 0x1e  # FHCRC|FEXTRA|FNAME|FCOMMENT
corps = h[10:]
import struct
ext = b"AB" + struct.pack("<H", 3) + b"xyz"
entete = bytes(h[:10]) + struct.pack("<H", len(ext)) + ext + b"nom.txt\0" + b"commentaire\0"
crc16 = zlib.crc32(entete) & 0xFFFF
cas.append(("gzip FHCRC FEXTRA FNAME FCOMMENT", entete + struct.pack("<H", crc16) + bytes(corps), b"avec en-tetes", True))
gros = (bytes(rnd.getrandbits(8) for _ in range(4000)) + b"motif repete " * 300) * 200
cas.append(("PERF 4 Mio", zlib.compress(gros, 6), gros, True))
bon = zlib.compress(b"donnees a corrompre " * 200)
for nom, mauvais in [("adler faux", bon[:-1] + bytes([bon[-1] ^ 1])), ("tronque", bon[: len(bon) // 2]),
                     ("en-tete faux", b"\x78\x9d" + bon[2:]), ("type de bloc 3", b"\x78\x9c\x07\x00"),
                     ("crc gzip faux", gzip.compress(b"xyz")[:-8] + b"\0" * 8), ("vide", b""),
                     ("distance trop loin", b"\x78\x9c" + bytes([0x63, 0x00, 0x02, 0x00]))]:
    cas.append(("CORROMPU " + nom, mauvais, None, False))
def alarme(*a): raise TimeoutError
signal.signal(signal.SIGALRM, alarme)
ok, details = 0, []
for nom, entree, attendu, valide in cas:
    signal.alarm(15 if nom.startswith("PERF") else 10)
    t0 = time.time()
    try:
        r = decompresser(bytes(entree))
        bon_res = valide and r == attendu
        msg = "ok" if bon_res else ("aurait dû lever ValueError" if not valide else "sortie différente (%d octets au lieu de %d)" % (len(r), len(attendu)))
    except ValueError:
        bon_res = not valide; msg = "ok" if bon_res else "ValueError sur un flux valide"
    except TimeoutError:
        bon_res = False; msg = "trop lent (délai dépassé)"
    except Exception as e:
        bon_res = False; msg = "exception %s: %s" % (type(e).__name__, str(e)[:80])
    signal.alarm(0)
    ok += bon_res
    details.append("%s %s — %s (%.1f s)" % ("✔" if bon_res else "✘", nom, msg, time.time() - t0))
print(json.dumps({"reussis": ok, "total": len(cas), "details": details}, ensure_ascii=False))
'''


def noter(projet):
    if not (Path(projet) / "inflate.py").is_file():
        return {"score": 0.0, "rapport": "inflate.py absent"}
    return tests_caches(projet, {"_cache_test.py": CACHE}, "python3 _cache_test.py", 1200)
