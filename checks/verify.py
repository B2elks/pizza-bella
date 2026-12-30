#!/usr/bin/env python3
"""Säkerhetskontroller för pizza-web. Körs från projektroten: python3 checks/verify.py

Bakgrund: 2026-12-28 läste en angripare alla ordrar (namn, nummer, spårningstoken)
via /api/orders och lät /api/orders/<id>/change sms:a en kund. Kraven nedan körs
mot appen med Flasks testklient och en tillfällig databas; inga sms skickas.
"""
import os
import re
import sys
import tempfile
from pathlib import Path

ROT = Path(__file__).resolve().parent.parent
FEL = []


def fail(msg):
    FEL.append(msg)


def check(villkor, msg):
    if not villkor:
        fail(msg)


tmp = tempfile.mkdtemp()
os.environ.update({
    "DB_PATH": os.path.join(tmp, "orders.db"),
    "TOKEN_SECRET": "test-token-secret",
    "SECRET_KEY": "test-secret-key-0123456789",
    "KITCHEN_PASSWORD": "rätt-köks-lösen",
    "INTERNAL_API_KEY": "intern-nyckel-0123456789",
    "ELKS_API_USER": "",
    "ELKS_API_PASS": "",
})
sys.path.insert(0, str(ROT))
os.chdir(ROT)
import web_app  # noqa: E402

web_app.init_db()
app = web_app.app
app.config["TESTING"] = True
INTERN = {"X-Internal-Key": "intern-nyckel-0123456789"}
TELEFON = "+46701234567"


def ny_klient():
    return app.test_client()


anon = ny_klient()

# --- 1. Röstagentens interna ändpunkter kräver nyckel ---
order = {"customer_name": "Test", "customer_phone": TELEFON,
         "items": [{"name": "Älgen", "price": 99}], "total_price": 99, "call_id": "c1"}
r = anon.post("/api/orders", json=order)
check(r.status_code in (401, 403), f"POST /api/orders utan nyckel gav {r.status_code}")
r = anon.post("/api/orders", json=order, headers={"X-Internal-Key": "fel"})
check(r.status_code in (401, 403), f"POST /api/orders med fel nyckel gav {r.status_code}")
r = anon.post("/api/orders", json=order, headers=INTERN)
check(r.status_code == 201, f"POST /api/orders med nyckel gav {r.status_code}")
oid = (r.get_json() or {}).get("id", 1)

r = anon.get("/api/orders/by-phone", query_string={"phone": TELEFON})
check(r.status_code in (401, 403), f"by-phone utan nyckel gav {r.status_code}")
r = anon.get("/api/orders/by-phone", query_string={"phone": TELEFON}, headers=INTERN)
check(r.status_code == 200 and len(r.get_json()) == 1, f"by-phone med nyckel gav {r.status_code} {r.get_data(as_text=True)[:200]}")

r = anon.post(f"/api/orders/{oid}/update", json={"items": [], "total_price": 0})
check(r.status_code in (401, 403), f"update utan nyckel gav {r.status_code}")

# --- 2. Publik köksvy: inga nummer, inga token ---
r = anon.get("/api/orders")
check(r.status_code == 200, f"GET /api/orders gav {r.status_code}")
body = r.get_data(as_text=True)
token = web_app.phone_to_token(TELEFON)
check(TELEFON not in body and TELEFON[1:] not in body, "publika /api/orders visar fullt telefonnummer")
check(token not in body, "publika /api/orders visar spårningstoken")
check('"token"' not in body and '"call_id"' not in body, "publika /api/orders har fälten token/call_id")
lista = r.get_json()
check(lista and lista[0].get("customer_name") == "Test", "publika /api/orders saknar ordern")

# --- 3. Köksåtgärder kräver inloggning ---
skyddade = [
    ("post", f"/api/orders/{oid}/oven", None),
    ("post", f"/api/orders/{oid}/ready", None),
    ("post", f"/api/orders/{oid}/picked", None),
    ("post", f"/api/orders/{oid}/cancel", None),
    ("post", f"/api/orders/{oid}/change", {"note": "x"}),
    ("post", "/api/unavailable/1", {"reason": "x"}),
    ("delete", "/api/unavailable/1", None),
    ("post", "/api/ingredients/unavailable", {"ingredient": "ost"}),
    ("delete", "/api/ingredients/unavailable", {"ingredient": "ost"}),
]
for metod, sokvag, data in skyddade:
    r = getattr(anon, metod)(sokvag, json=data)
    check(r.status_code == 401, f"{metod.upper()} {sokvag} utan inloggning gav {r.status_code}")

# Alla POST/DELETE-routes måste vara antingen skyddade eller uttryckligen publika
PUBLIKA_SKRIV = {"/login", "/logout", "/api/track/<token>/add-extra", "/api/track/<token>/remove-item"}
for regel in app.url_map.iter_rules():
    if regel.methods & {"POST", "DELETE", "PUT", "PATCH"} and regel.rule not in PUBLIKA_SKRIV:
        vy = app.view_functions[regel.endpoint]
        if not getattr(vy, "_skydd", None):
            fail(f"skrivande route utan skydd: {regel.rule}")

# --- 4. Inloggning ---
r = anon.post("/login", data={"password": "fel"})
check(r.status_code in (401, 403), f"fel lösenord gav {r.status_code}")
r = anon.get("/api/me")
check(r.get_json() == {"kitchen": False}, f"/api/me efter fel lösen: {r.get_data(as_text=True)}")

kok = ny_klient()
r = kok.post("/login", data={"password": "rätt-köks-lösen"})
check(r.status_code in (200, 302, 303), f"rätt lösenord gav {r.status_code}")
check(kok.get("/api/me").get_json() == {"kitchen": True}, "/api/me säger inte kitchen efter inloggning")
r = kok.post(f"/api/orders/{oid}/oven")
check(r.status_code == 200, f"oven inloggad gav {r.status_code}")
r = kok.post("/api/unavailable/1", json={"reason": "slut"})
check(r.status_code in (200, 201), f"unavailable inloggad gav {r.status_code}")
kok.post("/logout")
check(kok.post(f"/api/orders/{oid}/ready").status_code == 401, "utloggad kan fortfarande ändra")

cookie_hdr = [h for h in ny_klient().post("/login", data={"password": "rätt-köks-lösen"}).headers.getlist("Set-Cookie")]
check(any("HttpOnly" in c and "SameSite=Strict" in c and "Secure" in c for c in cookie_hdr),
      f"sessionscookien saknar HttpOnly/SameSite=Strict/Secure: {cookie_hdr}")

# Spärr mot lösenordsgissning
gissare = ny_klient()
for _ in range(12):
    gissare.post("/login", data={"password": "gissning"})
r = gissare.post("/login", data={"password": "rätt-köks-lösen"})
check(r.status_code == 429, f"inloggning efter 12 felförsök gav {r.status_code}, väntat 429")
web_app._login_fel.clear()

# --- 5. Kundens egen spårning fungerar fortfarande ---
anon2 = ny_klient()
r = anon2.post("/api/orders", json=dict(order, customer_phone="+46709999999"), headers=INTERN)
t2 = web_app.phone_to_token("+46709999999")
r = anon2.get(f"/api/track/{t2}")
check(r.status_code == 200, f"/api/track/<token> gav {r.status_code}")
r = anon2.get("/api/track/0000000000000000")
check(r.status_code == 404, f"/api/track med fel token gav {r.status_code}")

# --- 6. Konfiguration och kod ---
src = (ROT / "web_app.py").read_text()
for namn in ("SECRET_KEY", "KITCHEN_PASSWORD", "INTERNAL_API_KEY"):
    check(re.search(rf'if not {namn}:\s*\n\s*raise RuntimeError', src), f"{namn} krävs inte vid start")
check("compare_digest" in src, "lösen/nyckel jämförs inte i konstant tid")

va = (ROT / "voice_agent.py").read_text()
check(va.count("headers=INTERNAL_HEADERS") == 3 and "X-Internal-Key" in va, "voice_agent skickar inte X-Internal-Key i alla tre anrop")

html = (ROT / "static" / "index.html").read_text()
for falt in ("o.customer_name}", "o.change_note}", "${i.name}", "${ing.name}"):
    if falt in html.replace("esc(" + falt, ""):
        fail(f"index.html skriver {falt} utan esc()")
check("/api/me" in html, "index.html frågar inte /api/me")

if FEL:
    print(f"FEL ({len(FEL)}):\n  " + "\n  ".join(FEL))
    sys.exit(1)
print("OK: alla pizza-kontroller")
