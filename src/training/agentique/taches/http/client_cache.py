import json, os, socket, subprocess, sys, threading, time, email.utils

PORT = 8765
RACINE = "_site"
srv = subprocess.Popen([sys.executable, "serveur.py", str(PORT), RACINE], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
t0 = time.time()
while time.time() - t0 < 4:
    try:
        socket.create_connection(("127.0.0.1", PORT), timeout=0.2).close(); break
    except OSError:
        time.sleep(0.05)


def co(t=5):
    s = socket.create_connection(("127.0.0.1", PORT), timeout=t)
    return s


def lire_reponse(s, head=False, tampon=None):
    """Lit UNE réponse ; renvoie (code, en-têtes, corps, reste)."""
    buf = tampon if tampon is not None else bytearray()
    while b"\r\n\r\n" not in buf:
        d = s.recv(65536)
        if not d:
            raise ConnectionError("fermée avant la fin des en-têtes : %r" % bytes(buf[:200]))
        buf += d
    tete, _, reste = bytes(buf).partition(b"\r\n\r\n")
    lignes = tete.decode("latin-1").split("\r\n")
    code = int(lignes[0].split()[1])
    h = {}
    for l in lignes[1:]:
        k, _, v = l.partition(":")
        h[k.strip().lower()] = v.strip()
    reste = bytearray(reste)
    if head or code in (100, 204, 304) or 100 <= code < 200:
        return code, h, b"", reste
    if h.get("transfer-encoding", "").lower() == "chunked":
        corps = bytearray()
        while True:
            while b"\r\n" not in reste:
                reste += s.recv(65536)
            l, _, reste = bytes(reste).partition(b"\r\n"); reste = bytearray(reste)
            n = int(l.split(b";")[0], 16)
            while len(reste) < n + 2:
                reste += s.recv(65536)
            corps += reste[:n]; reste = reste[n + 2:]
            if n == 0:
                return code, h, bytes(corps), reste
    n = int(h.get("content-length", "0"))
    while len(reste) < n:
        d = s.recv(65536)
        if not d:
            break
        reste += d
    return code, h, bytes(reste[:n]), reste[n:]


def req(brut, head=False, t=5):
    s = co(t)
    s.sendall(brut if isinstance(brut, bytes) else brut.encode("latin-1"))
    r = lire_reponse(s, head)
    s.close()
    return r


def get(cible, extra="", meth="GET"):
    return req(f"{meth} {cible} HTTP/1.1\r\nHost: x\r\nConnection: close\r\n{extra}\r\n", head=(meth == "HEAD"))


INDEX = open(os.path.join(RACINE, "index.html"), "rb").read()
PNG = open(os.path.join(RACINE, "image.png"), "rb").read()
TESTS = []


def test(f):
    TESTS.append(f); return f


@test
def index_racine():
    c, h, b, _ = get("/")
    assert c == 200 and b == INDEX, (c, b[:60])
    assert h.get("content-type", "").startswith("text/html") and "charset=utf-8" in h["content-type"].lower(), h
    assert int(h["content-length"]) == len(INDEX) and "date" in h, h


@test
def types_mime():
    for chemin, t in [("/style.css", "text/css"), ("/docs/donnees.json", "application/json"), ("/image.png", "image/png"),
                      ("/bin.xyz", "application/octet-stream")]:
        c, h, b, _ = get(chemin)
        assert c == 200 and h.get("content-type", "").split(";")[0].strip() == t, (chemin, c, h.get("content-type"))


@test
def head_sans_corps():
    s = co(); s.sendall(b"HEAD /image.png HTTP/1.1\r\nHost: x\r\n\r\nGET /style.css HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
    c, h, b, reste = lire_reponse(s, head=True)
    assert c == 200 and int(h["content-length"]) == len(PNG), h
    c2, h2, b2, _ = lire_reponse(s, tampon=reste)
    assert c2 == 200 and b2.startswith(b"body"), (c2, b2[:30])


@test
def chemins_encodes():
    c, h, b, _ = get("/docs/%C3%A9t%C3%A9%202026.txt?x=1&y=%20")
    assert c == 200 and "accentué".encode() in b, (c, b)


@test
def dossier_index_et_404():
    assert get("/docs/")[0] == 404
    assert get("/absent.html")[0] == 404
    assert get("/sous/")[0] == 200


@test
def traversee_interdite():
    for cible in ["/../serveur.py", "/docs/../../serveur.py", "/%2e%2e/serveur.py", "/docs/%2E%2E/%2e%2e/serveur.py",
                  "/..%2fserveur.py", "/index.html%00.png"]:
        c = get(cible)[0]
        assert c in (400, 403, 404) and c != 200, (cible, c)
    assert get("/../serveur.py")[0] == 403 and get("/%2e%2e/serveur.py")[0] == 403


@test
def erreurs_400():
    assert req("GET / HTTP/1.1\r\n\r\n")[0] == 400, "HTTP/1.1 sans Host"
    assert req("GET / HTTP/1.1\r\nHost: x\r\nMauvais en-tete\r\n\r\n")[0] == 400
    assert req("GET /\r\n\r\n")[0] in (400, 505)
    assert req("POST /echo HTTP/1.1\r\nHost: x\r\nContent-Length: abc\r\n\r\n")[0] == 400


@test
def methodes():
    c, h, _, _ = req("DELETE / HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
    assert c == 405 and {m.strip() for m in h.get("allow", "").split(",")} >= {"GET", "HEAD", "POST"}, (c, h)
    assert req("PUT / HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\n\r\n")[0] == 405
    assert req("BREW / HTTP/1.1\r\nHost: x\r\n\r\n")[0] == 501
    assert req("POST /index.html HTTP/1.1\r\nHost: x\r\nContent-Length: 2\r\n\r\nab")[0] == 405


@test
def version_505():
    assert req("GET / HTTP/2.0\r\nHost: x\r\n\r\n")[0] == 505
    assert req("GET / HTTP/1.0\r\n\r\n")[0] == 200


@test
def limites():
    assert req("GET /" + "a" * 2100 + " HTTP/1.1\r\nHost: x\r\n\r\n")[0] == 414
    assert req("GET / HTTP/1.1\r\nHost: x\r\nX-Gros: " + "b" * 9000 + "\r\n\r\n")[0] == 431
    s = co(); s.sendall(b"POST /echo HTTP/1.1\r\nHost: x\r\nContent-Length: 2000000\r\n\r\n")
    assert lire_reponse(s)[0] == 413


@test
def keepalive_11():
    s = co()
    for _ in range(5):
        s.sendall(b"GET /style.css HTTP/1.1\r\nHost: x\r\n\r\n")
        c, h, b, reste = lire_reponse(s)
        assert c == 200 and b.startswith(b"body") and not reste
    s.sendall(b"GET / HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
    c, h, b, _ = lire_reponse(s)
    assert c == 200 and h.get("connection", "").lower() == "close"
    s.settimeout(2)
    assert s.recv(10) == b"", "la connexion doit être fermée après Connection: close"


@test
def http10_ferme():
    s = co(); s.sendall(b"GET / HTTP/1.0\r\n\r\n")
    lire_reponse(s); s.settimeout(2)
    assert s.recv(10) == b"", "HTTP/1.0 sans keep-alive doit fermer"
    s = co(); s.sendall(b"GET / HTTP/1.0\r\nConnection: keep-alive\r\n\r\n")
    lire_reponse(s); s.sendall(b"GET /style.css HTTP/1.0\r\n\r\n")
    assert lire_reponse(s)[0] == 200


@test
def pipelining():
    s = co()
    s.sendall(b"".join(b"GET /%s HTTP/1.1\r\nHost: x\r\n\r\n" % p for p in [b"style.css", b"index.html", b"absent", b"docs/donnees.json"]))
    reste = bytearray()
    codes = []
    for _ in range(4):
        c, h, b, reste = lire_reponse(s, tampon=reste)
        codes.append((c, b[:4]))
    assert codes == [(200, b"body"), (200, INDEX[:4]), (404, codes[2][1]), (200, b'{"a"')], codes


@test
def inactivite():
    s = co(10); t = time.time(); s.settimeout(9)
    assert s.recv(10) == b"" and 3.5 < time.time() - t < 8.5, "fermeture après ~5 s d'inactivité"


@test
def plages():
    c, h, b, _ = get("/image.png", "Range: bytes=10-19\r\n")
    assert c == 206 and b == PNG[10:20] and h.get("content-range") == "bytes 10-19/%d" % len(PNG), (c, h)
    c, h, b, _ = get("/image.png", "Range: bytes=10000-\r\n")
    assert c == 206 and b == PNG[10000:], c
    c, h, b, _ = get("/image.png", "Range: bytes=-5\r\n")
    assert c == 206 and b == PNG[-5:], c
    c, h, b, _ = get("/image.png", "Range: bytes=99999-\r\n")
    assert c == 416 and h.get("content-range") == "bytes */%d" % len(PNG), (c, h)
    c, h, b, _ = get("/image.png", "Range: lignes=1-2\r\n")
    assert c == 200 and b == PNG
    assert get("/")[1].get("accept-ranges") == "bytes"


@test
def echo_longueur():
    c, h, b, _ = req("POST /echo HTTP/1.1\r\nHost: x\r\nContent-Type: text/plain\r\nContent-Length: 11\r\nConnection: close\r\n\r\nhello world")
    assert c == 200 and b == b"hello world" and h.get("content-type", "").startswith("text/plain"), (c, b)


@test
def echo_chunked():
    corps = b"5;ext=1\r\nhello\r\n6\r\n world\r\n0\r\nX-Fin: oui\r\n\r\n"
    c, h, b, _ = req(b"POST /echo HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n" + corps)
    assert c == 200 and b == b"hello world", (c, b)


@test
def echo_100_continue():
    s = co()
    s.sendall(b"POST /echo HTTP/1.1\r\nHost: x\r\nContent-Length: 4\r\nExpect: 100-continue\r\n\r\n")
    c, h, b, reste = lire_reponse(s)
    assert c == 100, c
    s.sendall(b"abcd")
    c, h, b, _ = lire_reponse(s, tampon=reste)
    assert c == 200 and b == b"abcd", (c, b)


@test
def cache_304():
    c, h, b, _ = get("/style.css")
    lm, et = h.get("last-modified"), h.get("etag")
    assert lm and email.utils.parsedate_to_datetime(lm) and et and not et.startswith("W/"), h
    assert get("/style.css", f"If-Modified-Since: {lm}\r\n")[0] == 304
    assert get("/style.css", f"If-None-Match: {et}\r\n")[0] == 304
    assert get("/style.css", 'If-None-Match: "autre"\r\n')[0] == 200
    assert get("/style.css", "If-Modified-Since: Sat, 01 Jan 2000 00:00:00 GMT\r\n")[0] == 200


@test
def robustesse():
    for brut in [b"\x00\xff\xfe garbage\r\n\r\n", b"GET", b"\r\n\r\n", b"GET / HTTP/1.1\r\nHost: x\r\nContent-Length: -5\r\n\r\n"]:
        try:
            s = co(2); s.sendall(brut); s.shutdown(socket.SHUT_WR)
            try: s.recv(1000)
            except OSError: pass
            s.close()
        except OSError:
            pass
    assert get("/")[0] == 200, "le serveur doit survivre aux requêtes malformées"


@test
def client_lent():
    lent = co(10)
    def envoyer():
        for octet in b"GET / HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n":
            lent.sendall(bytes([octet])); time.sleep(0.06)
    th = threading.Thread(target=envoyer); th.start()
    time.sleep(0.3); t = time.time()
    for _ in range(20):
        assert get("/style.css")[0] == 200
    assert time.time() - t < 1.5, "un client lent bloque les autres"
    th.join()
    assert lire_reponse(lent)[0] == 200


@test
def simultanees():
    socks = [co(10) for _ in range(200)]
    for s in socks:
        s.sendall(b"GET /style.css HTTP/1.1\r\nHost: x\r\n\r\n")
    for s in socks:
        assert lire_reponse(s)[0] == 200
        s.close()


@test
def debit():
    erreurs = []
    def travail():
        try:
            s = co(10)
            reste = bytearray()
            for _ in range(10):
                s.sendall(b"GET /style.css HTTP/1.1\r\nHost: x\r\n\r\n" * 10)
                for _ in range(10):
                    c, h, b, reste = lire_reponse(s, tampon=reste)
                    if c != 200: erreurs.append(c)
            s.close()
        except Exception as e:
            erreurs.append(repr(e))
    t = time.time()
    ths = [threading.Thread(target=travail) for _ in range(30)]
    [x.start() for x in ths]; [x.join() for x in ths]
    d = time.time() - t
    assert not erreurs and d < 6, "3000 requêtes en %.1f s, erreurs %s" % (d, erreurs[:3])


ok, det = 0, []
if srv.poll() is not None:
    det.append("le serveur n'a pas démarré : " + srv.stderr.read().decode(errors="replace")[-800:])
else:
    for f in TESTS:
        try:
            f(); ok += 1; det.append("✔ " + f.__name__)
        except Exception as e:
            det.append("✘ %s : %s %s" % (f.__name__, type(e).__name__, str(e)[:240]))
        if srv.poll() is not None:
            det.append("le serveur s'est arrêté pendant %s" % f.__name__); break
srv.kill()
print(json.dumps({"reussis": ok, "total": len(TESTS), "details": det}, ensure_ascii=False))
