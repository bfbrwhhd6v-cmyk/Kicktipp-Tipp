import json
import math
import os
import urllib.request
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

FD = "https://api.football-data.org/v4"
FD_KEY = os.environ["FD_KEY"]
TOPIC = os.environ["NTFY_TOPIC"]
AI_KEY = os.environ.get("ANTHROPIC_API_KEY", "").strip()
TEAMS = [t.strip().lower() for t in (os.environ.get("TEAMS") or "").split(",") if t.strip()]
STATE = "state.json"
BERLIN = ZoneInfo("Europe/Berlin")


def get(path):
    req = urllib.request.Request(FD + path, headers={"X-Auth-Token": FD_KEY})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def push(title, text):
    body = json.dumps(
        {"topic": TOPIC, "title": title, "message": text[:3500], "priority": 4, "tags": ["soccer"]}
    ).encode()
    req = urllib.request.Request("https://ntfy.sh/", data=body, headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=30).read()


def parse(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def nm(t):
    return t.get("shortName") or t["name"]


def wanted(m):
    if not TEAMS:
        return True
    names = " ".join(str(m[s].get(k) or "") for s in ("homeTeam", "awayTeam") for k in ("name", "shortName", "tla")).lower()
    return any(t in names for t in TEAMS)


def build(matches):
    tab = {}
    hs = as_ = n = 0
    fin = sorted((m for m in matches if m["status"] == "FINISHED"), key=lambda m: m["utcDate"])
    for m in fin:
        h, a = m["score"]["fullTime"]["home"], m["score"]["fullTime"]["away"]
        if h is None or a is None:
            continue
        hs += h
        as_ += a
        n += 1
        for team, gf, ga, side in ((m["homeTeam"], h, a, "h"), (m["awayTeam"], a, h, "a")):
            r = tab.setdefault(team["id"], empty(team))
            r["p"] += 1
            r["gf"] += gf
            r["ga"] += ga
            r[side + "p"] += 1
            r[side + "gf"] += gf
            r[side + "ga"] += ga
            if gf > ga:
                r["pts"] += 3
                r["form"].append("S")
            elif gf == ga:
                r["pts"] += 1
                r["form"].append("U")
            else:
                r["form"].append("N")
    ranked = sorted(tab.values(), key=lambda r: (-r["pts"], -(r["gf"] - r["ga"]), -r["gf"]))
    for i, r in enumerate(ranked, 1):
        r["rank"] = i
    league = (hs / n, as_ / n) if n else (1.55, 1.25)
    return tab, league


def empty(team):
    return {"name": nm(team), "p": 0, "pts": 0, "gf": 0, "ga": 0, "hp": 0, "hgf": 0, "hga": 0,
            "ap": 0, "agf": 0, "aga": 0, "form": [], "rank": "?"}


def shrink(goals, games, avg, k=4):
    return (goals + k * avg) / (games + k)


def pois(k, lam):
    return math.exp(-lam) * lam ** k / math.factorial(k)


def analyze(m, tab, league, matches):
    h = tab.get(m["homeTeam"]["id"]) or empty(m["homeTeam"])
    a = tab.get(m["awayTeam"]["id"]) or empty(m["awayTeam"])
    lh, la = league
    lam_h = shrink(h["hgf"], h["hp"], lh) * shrink(a["aga"], a["ap"], lh) / lh
    lam_a = shrink(a["agf"], a["ap"], la) * shrink(h["hga"], h["hp"], la) / la
    grid = {(i, j): pois(i, lam_h) * pois(j, lam_a) for i in range(8) for j in range(8)}
    pw = sum(p for (i, j), p in grid.items() if i > j)
    pd = sum(p for (i, j), p in grid.items() if i == j)
    pl = sum(p for (i, j), p in grid.items() if i < j)
    tot = pw + pd + pl
    pw, pd, pl = pw / tot, pd / tot, pl / tot
    out = max((pw, "h"), (pd, "d"), (pl, "a"))[1]
    cand = {k: v for k, v in grid.items()
            if (k[0] > k[1] if out == "h" else k[0] == k[1] if out == "d" else k[0] < k[1])}
    tip = max(cand, key=cand.get)

    ids = {m["homeTeam"]["id"], m["awayTeam"]["id"]}
    prev = [x for x in matches if x["status"] == "FINISHED" and {x["homeTeam"]["id"], x["awayTeam"]["id"]} == ids]
    f = lambda r: "".join(r["form"][-5:]) or "-"
    lines = [
        f'Tabelle: {h["name"]} Platz {h["rank"]} ({h["pts"]} Pkt), {a["name"]} Platz {a["rank"]} ({a["pts"]} Pkt)',
        f'Form (letzte 5, S/U/N): {h["name"]} {f(h)}, {a["name"]} {f(a)}',
        f'Heim {h["name"]}: {h["hgf"]}:{h["hga"]} Tore in {h["hp"]} Heimspielen',
        f'Auswärts {a["name"]}: {a["agf"]}:{a["aga"]} Tore in {a["ap"]} Auswärtsspielen',
        f'Erwartete Tore {lam_h:.1f} zu {lam_a:.1f}; Sieg {h["name"]} {pw*100:.0f} %, Remis {pd*100:.0f} %, Sieg {a["name"]} {pl*100:.0f} %',
    ]
    for x in prev:
        s = x["score"]["fullTime"]
        lines.append(f'Hinspiel: {nm(x["homeTeam"])} {s["home"]}:{s["away"]} {nm(x["awayTeam"])}')
    return tip, lines


def make_prompt(home, away, kick, phase, rule_tip, lines, last):
    heute = datetime.now(BERLIN).strftime("%d.%m.%Y")
    return f"""Du bist ein erfahrener Bundesliga-Analyst und hilfst bei einem Tippspiel unter Freunden (kein Geld). Heute ist {heute}.

Spiel: {home} gegen {away}, Anstoß {kick} Uhr, Bundesliga.
Phase: {phase} (TIPP = erste Analyse ca. 1 Stunde vor Anpfiff, CHECK = Nachprüfung ca. 20 Minuten vor Anpfiff)
Meine letzte Nachricht zu diesem Spiel: {last or "keine"}

Statistik-Grundlage (aus der Saison-Datenbank):
{chr(10).join(lines)}
Rechnerischer Tipp nach Statistik: {rule_tip}

Der Tipp muss vor Anpfiff abgegeben werden. Recherchiere mit der Websuche aktuell, bevorzugt bei kicker, Transfermarkt, bundesliga.com und den Vereinsseiten:
1. Offizielle oder voraussichtliche Aufstellung beider Teams (gib an, ob offiziell bestätigt).
2. Verletzte, Gesperrte und angeschlagene Spieler und ihre Bedeutung.
3. Bedeutung des Spiels, Trainersituation, Belastung durch Europapokal oder Pokal.
4. Wettquoten, falls auffindbar, als Gegencheck.
Erfinde nichts. Wenn du etwas nicht findest oder unsicher bist, schreibe das dazu.

Antworte auf Deutsch, ohne Markdown-Sterne, in dieser Form:
Zeile 1: TIPP {home} X:Y {away}
Zeile 2: Sicherheit: hoch, mittel oder niedrig, mit Halbsatz Begründung.
Dann kurze Abschnitte: Aufstellung / Ausfälle / Form und Duelle / Warum dieser Tipp / Alternative für mutige Tipper.
Bei Phase CHECK: Beginne mit einem Satz, ob sich seit der letzten Nachricht etwas geändert hat (Aufstellung, Ausfall, andere wichtige Meldung) und ob der Tipp bleibt oder sich ändert.
Maximal etwa 1500 Zeichen, gut lesbar auf dem Handy."""


def ask_claude(prompt):
    body = json.dumps({
        "model": "claude-sonnet-5-5",
        "max_tokens": 2000,
        "tools": [{"type": "web_search_20250305", "name": "web_search", "max_uses": 5}],
        "messages": [{"role": "user", "content": prompt}],
    }).encode()
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages", data=body,
        headers={"x-api-key": AI_KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=180) as r:
        data = json.load(r)
    return "".join(b.get("text", "") for b in data["content"] if b.get("type") == "text").strip()


def deliver(m, phase, mins, st, tab, league, matches):
    home, away = nm(m["homeTeam"]), nm(m["awayTeam"])
    kick = parse(m["utcDate"]).astimezone(BERLIN).strftime("%H:%M")
    tip, lines = analyze(m, tab, league, matches)
    rule_tip = f"{tip[0]}:{tip[1]}"
    text, note = "", ""
    if AI_KEY:
        try:
            text = ask_claude(make_prompt(home, away, kick, phase, rule_tip, lines, st.get("last", "")))
        except Exception as e:
            note = f"Claude-Analyse nicht erreichbar ({type(e).__name__}), Tipp nur nach Statistik.\n\n"
    if not text:
        if phase == "CHECK":
            head = f"Letzte Prüfung, noch ca. {int(mins)} Min. Tipp unverändert: {home} {rule_tip} {away}"
        else:
            head = f"Anpfiff {kick} Uhr, noch ca. {int(mins)} Min.\nMein Tipp: {home} {rule_tip} {away}"
        text = note + head + "\n\nWarum:\n- " + "\n- ".join(lines) + "\n\nHinweis: ohne Aufstellung und Verletztenliste, nur Statistik."
    st["tip"] = rule_tip
    st["last"] = text[:1500]
    label = {"TIPP": "Tipp", "CHECK": "Check", "TEST": "Test"}[phase]
    push(f"{label}: {home} - {away} ({kick})", text)


def main():
    now = datetime.now(timezone.utc)
    matches = get("/competitions/BL1/matches")["matches"]
    tab, league = build(matches)
    state = json.load(open(STATE)) if os.path.exists(STATE) else {}
    upcoming = sorted((m for m in matches if m["status"] in ("TIMED", "SCHEDULED") and wanted(m)),
                      key=lambda m: m["utcDate"])

    if os.environ.get("TEST") == "true":
        if upcoming:
            m = upcoming[0]
            mins = (parse(m["utcDate"]) - now).total_seconds() / 60
            deliver(m, "TEST", mins, {}, tab, league, matches)
        else:
            push("Tippkick Test", "Verbindung steht, aber kein kommendes Spiel gefunden.")
    else:
        for m in upcoming:
            mins = (parse(m["utcDate"]) - now).total_seconds() / 60
            if not 0 < mins <= 65:
                continue
            st = state.setdefault(str(m["id"]), {})
            if "t1" not in st:
                phase = "TIPP"
                st["t1"] = True
                if mins <= 30:
                    st["t2"] = True
            elif "t2" not in st and mins <= 25:
                phase = "CHECK"
                st["t2"] = True
            else:
                continue
            deliver(m, phase, mins, st, tab, league, matches)
            json.dump(state, open(STATE, "w"))

    keep = {str(m["id"]) for m in matches if abs((parse(m["utcDate"]) - now).total_seconds()) < 3 * 86400}
    state = {k: v for k, v in state.items() if k in keep}
    json.dump(state, open(STATE, "w"))


main()
