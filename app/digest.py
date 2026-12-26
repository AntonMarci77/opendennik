"""Ranný súhrn pre účtovníka: jeden e-mail o tom, čo pribudlo v noci a čo horí. Skladá sa len z toho, čo používateľ v programe smie vidieť
(riadky prehľadu Moje firmy). Text je slovenský - dostávajú ho len ľudia kancelárie, nie klienti. Bez dôvodu sa neposiela:
počet dokladov, ktoré čakajú, sám osebe dôvodom nie je (ten je v programe na Moje firmy každý deň)."""
from __future__ import annotations

import datetime as dt

URGENT_DAYS = 3      # termín DPH do toľkoto dní (alebo po termíne) je sám dôvodom na súhrn

_sk = lambda d: ".".join(reversed(d.split("-"))) if d else ""
_n = lambda x: f"{x:,.2f}".replace(",", " ").replace(".", ",")


def build(name: str, rows: list[dict], base_url: str = "", today: dt.date | None = None, post: dict | None = None) -> tuple[str, str] | None:
    """rows: riadky firiem (kancelárske roly) doplnené o new_docs, month_docs, vies_lost, rejected_new, failed_new, rejected_open, problems, checks,
    mail_new (správy zadržané od včera: odosielateľ a predmet) a mail_held (počet všetkých zadržaných). post: pošta kancelárie pre toho, kto ju
    vidí - unassigned (počet nezaradených správ), unassigned_new (od včera) a error (schránka neodpovedá).
    Vráti (predmet, text) alebo None, keď niet čo hlásiť."""
    today = today or dt.date.today()
    link = lambda r: f"  {base_url}/#{r['id']}/doklady" if base_url else ""
    news, due, checks, broke, urgent = [], [], [], [], False
    for r in rows:
        docs = r.get("new_docs") or []
        if docs:
            shown = "; ".join(f"{d.get('number') or '?'} {d.get('partner') or ''} {_n(d['total']) if d.get('total') else ''}".strip() for d in docs[:5])
            news.append(f"- {r['name']}: nové doručené faktúry z iPoštára: {len(docs)} ({shown}{' ...' if len(docs) > 5 else ''}){link(r)}")
        mails = r.get("mail_new") or []
        if mails:
            who = "; ".join(dict.fromkeys(m.get("sender") or "?" for m in mails[:5]))
            news.append(f"- {r['name']}: e-maily s dokladmi od odosielateľa, ktorý nie je v zozname firmy, čakajú na rozhodnutie: {len(mails)} ({who}{' ...' if len(mails) > 5 else ''}){link(r)}")
        md = r.get("month_docs") or []
        if md:
            news.append(f"- {r['name']}: mesačné návrhy na schválenie (predpisy zo zmlúv, odpisy): {len(md)}{link(r)}")
        for x in r.get("vies_lost") or []:
            news.append(f"- {r['name']}: IČ DPH {x.get('ic_dph')} partnera {x.get('partner')} VIES už NEPOTVRDZUJE - pozri pred kontrolným a súhrnným výkazom")
        for x in r.get("rejected_new") or []:
            news.append(f"- {r['name']}: faktúru {x.get('number')} príjemca ODMIETOL" + (f" - {x['reason']}" if x.get("reason") else "") + link(r))
        for x in r.get("failed_new") or []:
            news.append(f"- {r['name']}: faktúra {x.get('number')} sa cez iPoštár NEODOSLALA" + (f" - {x['reason']}" if x.get("reason") else "") + link(r))
        v = r.get("vat")
        if v and v.get("ended") and (dt.date.fromisoformat(v["due"]) - today).days <= 7:
            late = dt.date.fromisoformat(v["due"]) < today
            urgent = urgent or (dt.date.fromisoformat(v["due"]) - today).days <= URGENT_DAYS
            due.append((v["due"], f"- {r['name']}: DPH za {v['label']}, termín {_sk(v['due'])}" + (" - PO TERMÍNE" if late else "") + (" (priznanie je u klienta)" if v.get("state") == "sent" else "")))
        for x in r.get("checks") or []:
            checks.append(f"- {r['name']}: {x}")
        for x in r.get("problems") or []:
            broke.append(f"- {r['name']}: {x}")
    post = post or {}
    if post.get("unassigned_new"):
        news.append(f"- E-maily s dokladmi, pri ktorých nie je jasná firma (Moje firmy - Nezaradené správy): {post['unassigned_new']}")
    if post.get("error"):
        broke.append(f"- Schránka na príjem dokladov e-mailom neodpovedá: {post['error']}")
    if not (news or checks or broke or urgent):     # termín o 4 až 7 dní sám e-mail nespustí, v súhrne z iného dôvodu ale je
        return None
    out = [f"Dobré ráno, {name},", ""]
    if news:
        out += ["Od včera v programe:", *news, ""]
    if due:
        out += ["DPH s termínom do 7 dní (obdobie ešte nie je uzavreté):", *[t for _, t in sorted(due)], ""]
    if checks:
        out += ["Kontroly obdobia, ktoré od včera hlásia chybu:", *checks, ""]
    if broke:
        out += ["Čo sa v noci nepodarilo:", *broke, ""]
    wait = sorted((r for r in rows if r.get("waiting")), key=lambda r: -r["waiting"])
    if wait:
        out.append(f"Doklady, ktoré čakajú na spracovanie: {sum(r['waiting'] for r in wait)}, firmy: {len(wait)}; najviac " + ", ".join(f"{r['name']} ({r['waiting']})" for r in wait[:5]) + ".")
    held = sum(r.get("mail_held") or 0 for r in rows)
    if held or post.get("unassigned"):
        out.append(f"E-maily s dokladmi, ktoré čakajú na rozhodnutie: zadržané {held}, nezaradené {post.get('unassigned') or 0}.")
    still = sum(r.get("rejected_open") or 0 for r in rows)
    if still:
        out.append(f"Odmietnuté faktúry, ktoré čakajú na opravu a nové odoslanie: {still}.")
    if base_url:
        out += ["", base_url]
    out += ["", "Tento súhrn posiela program raz denne, len keď je čo hlásiť. Vypnúť ho vie správca servera (DENNIK_DIGEST=off)."]
    return f"Denník: ranný súhrn {today.day}. {today.month}. {today.year}", "\n".join(out)
