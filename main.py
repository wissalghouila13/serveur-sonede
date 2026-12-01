# main.py - Serveur SONEDE : validation des lectures + détection de fuite
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

app = FastAPI()

# ---------------- Réglages ----------------
UNITE = 1000              # l'index est en m³ : 1 m³ = 1000 litres
DEBIT_MAX_LH = 3000       # au-delà : débit impossible, lecture rejetée

NUIT = (2, 5)             # heures où presque personne ne consomme
SEUIL_NUIT_LH = 5         # débit moyen la nuit au-dessus duquel on soupçonne une fuite
SEUIL_RUPTURE_LH = 1500   # débit énorme : rupture de canalisation
DUREE_CONTINU_H = 24      # l'eau ne s'arrête jamais pendant 24 h : fuite

historique = []           # TOUTES les lectures reçues (valides ou rejetées)


class Lecture(BaseModel):
    compteur: str
    index: float
    heure: str | None = None   # optionnel, pour les tests (sinon : heure du serveur)


# ---------------- Réception et validation ----------------
def valides(compteur):
    return [e for e in historique if e["compteur"] == compteur and e["valide"]]


@app.post("/lecture")
def recevoir_lecture(lecture: Lecture):
    heure = datetime.fromisoformat(lecture.heure) if lecture.heure else datetime.now()
    valide, motif = True, "ok"

    v = valides(lecture.compteur)
    if v:
        prec = v[-1]
        delta = lecture.index - prec["index"]                    # en m³
        heures = (heure - datetime.fromisoformat(prec["heure"])).total_seconds() / 3600
        if delta < 0:
            valide, motif = False, "un compteur ne recule jamais"
        elif heures > 0 and delta * UNITE / heures > DEBIT_MAX_LH:
            valide, motif = False, f"saut impossible ({delta * UNITE / heures:.0f} L/h)"

    # Resynchronisation au démarrage : tant que la référence est peu sûre (2 lectures
    # valides ou moins), une même valeur rejetée qui revient 3 fois est la bonne.
    if not valide and len(v) <= 2:
        rejetes = [e["index"] for e in historique[-15:]
                   if e["compteur"] == lecture.compteur and not e["valide"]]
        if rejetes.count(lecture.index) >= 2:
            for e in v:
                e["valide"] = False
                e["motif"] = "ancienne référence abandonnée"
            valide, motif = True, "resynchronisation (valeur confirmée 3 fois)"

    entree = {
        "compteur": lecture.compteur,
        "index": lecture.index,
        "heure": heure.isoformat(timespec="seconds"),
        "valide": valide,
        "motif": motif,
    }
    historique.append(entree)
    print("OK     " if valide else "REJETE ", entree)
    return {"ok": valide, "motif": motif, "nb_lectures": len(historique)}


@app.get("/historique")
def voir_historique():
    return historique


@app.get("/reset")
def remise_a_zero():
    historique.clear()
    return {"ok": True}


# ---------------- Détection de fuite ----------------
def analyser(compteur):
    pts = [(datetime.fromisoformat(e["heure"]), e["index"]) for e in valides(compteur)]

    # débit (L/h) entre chaque paire de lectures successives
    debits = []
    for (t1, i1), (t2, i2) in zip(pts, pts[1:]):
        h = (t2 - t1).total_seconds() / 3600
        if h > 0:
            debits.append((t2, (i2 - i1) * UNITE / h))
    if not debits:
        return {"fuite": False, "diagnostic": "pas assez de lectures",
                "debit_lh": 0.0, "conso_m3": 0.0}

    fuite, diagnostic = False, "aucune anomalie"

    # règle 1 : rupture
    if debits[-1][1] > SEUIL_RUPTURE_LH:
        fuite, diagnostic = True, f"RUPTURE : {debits[-1][1]:.0f} L/h"

    # règle 2 : fuite nocturne (débit moyen entre 2h et 5h, dernière nuit mesurée)
    if not fuite:
        nuit = [p for p in pts if NUIT[0] <= p[0].hour + p[0].minute / 60 <= NUIT[1]]
        if len(nuit) >= 2:
            nuit = [p for p in nuit if p[0].date() == nuit[-1][0].date()]
            h = (nuit[-1][0] - nuit[0][0]).total_seconds() / 3600
            if h > 0:
                q = (nuit[-1][1] - nuit[0][1]) * UNITE / h
                if q > SEUIL_NUIT_LH:
                    fuite, diagnostic = True, f"FUITE NOCTURNE : {q:.1f} L/h entre {NUIT[0]}h et {NUIT[1]}h"

    # règle 3 : écoulement continu pendant 24 h
    if not fuite:
        t_fin = pts[-1][0]
        recents = [q for t, q in debits if t > t_fin - timedelta(hours=DUREE_CONTINU_H)]
        duree_h = (t_fin - pts[0][0]).total_seconds() / 3600
        if duree_h >= DUREE_CONTINU_H and all(q > 0 for q in recents):
            fuite, diagnostic = True, f"ECOULEMENT CONTINU depuis {DUREE_CONTINU_H} h"

    return {"fuite": fuite, "diagnostic": diagnostic,
            "debit_lh": debits[-1][1], "conso_m3": pts[-1][1] - pts[0][1]}


@app.get("/etat")
def etat():
    resultat = []
    for ref in sorted({e["compteur"] for e in historique}):
        v = valides(ref)
        if not v:
            continue
        d = analyser(ref)
        d.update(compteur=ref, index=v[-1]["index"], heure=v[-1]["heure"])
        resultat.append(d)
    return resultat


# ---------------- Dashboard ----------------
@app.get("/", response_class=HTMLResponse)
def dashboard():
    return (Path(__file__).parent / "dashboard.html").read_text(encoding="utf-8")