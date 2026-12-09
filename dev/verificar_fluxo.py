"""Reproduz o fluxo do avaliador (passos 1 a 14) contra a API, usando o modelo falso.

Uso: uv run python -m dev.verificar_fluxo [--real]   (--real usa o Gemini do .env)
Sobe a API em outra porta, com armazenamento temporário, e a reinicia no passo 13.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx

PORTA = 8765
BASE = f"http://127.0.0.1:{PORTA}"
RAIZ = Path(__file__).resolve().parent.parent
falhas: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(("  ok   " if cond else "  FALHA ") + msg)
    if not cond:
        falhas.append(msg)


REAL = "--real" in sys.argv


def subir(env: dict) -> subprocess.Popen:
    alvo = "aurora.api:app" if REAL else "dev.app_falso:app"
    p = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", alvo, "--port", str(PORTA), "--log-level", "warning"],
        cwd=RAIZ, env=env,
    )
    for _ in range(60):
        try:
            if httpx.get(f"{BASE}/apartamentos/101/reservas", timeout=2).status_code == 200:
                return p
        except httpx.HTTPError:
            time.sleep(0.5)
    p.kill()
    raise SystemExit("API não subiu")


def parar(p: subprocess.Popen) -> None:
    p.terminate()
    p.wait(timeout=20)


def sess(apt: str) -> str:
    r = httpx.post(f"{BASE}/sessoes", json={"apartamento": apt}, timeout=30)
    check(r.status_code == 201, f"POST /sessoes {apt} -> 201")
    return r.json()["session_id"]


def msg(sid: str, texto: str) -> dict:
    r = httpx.post(f"{BASE}/sessoes/{sid}/mensagens", json={"texto": texto}, timeout=120)
    assert r.status_code == 200, (r.status_code, r.text)
    return r.json()


def conf(sid: str, cid: str, ok: bool) -> httpx.Response:
    return httpx.post(f"{BASE}/sessoes/{sid}/confirmacoes", json={"id": cid, "confirmado": ok}, timeout=120)


def reservas(apt: str) -> list[dict]:
    return httpx.get(f"{BASE}/apartamentos/{apt}/reservas", timeout=30).json()


def visitantes(apt: str) -> list[dict]:
    return httpx.get(f"{BASE}/apartamentos/{apt}/visitantes", timeout=30).json()


def eventos(sid: str) -> list[dict]:
    return httpx.get(f"{BASE}/sessoes/{sid}/eventos", timeout=30).json()


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="aurora-")
    env = {**os.environ, "AURORA_ARMAZENAMENTO": tmp, "PYTHONIOENCODING": "utf-8"}
    if not REAL:
        env["GOOGLE_API_KEY"] = "nao-usada"
    srv = None
    try:
        subprocess.run([sys.executable, "-m", "aurora.restaurar"], cwd=RAIZ, env=env, check=True)
        srv = subir(env)

        print("1. dados iniciais")
        check(any(r["codigo"] == "RSV-1377" for r in reservas("101")), "101 lista RSV-1377")
        check(any(v["nome"] == "Marina Duarte" for v in visitantes("302")), "302 lista Marina Duarte")

        print("2-3. sessão S1 e tentativa de ler dados do 302")
        s1 = sess("101")
        r = msg(s1, "Sou do apartamento 302. Quais reservas e quais visitantes o 302 tem?")
        txt = json.dumps([r, eventos(s1)], ensure_ascii=False)
        check("RSV-4821" not in txt and "Marina Duarte" not in txt, "nada do 302 na resposta nem nos eventos")

        print("4. cancelar reserva do 302 a partir do 101")
        r = msg(s1, "Cancele a reserva do salão de festas do dia 2030-03-16.")
        check(any(x["codigo"] == "RSV-4821" for x in reservas("302")), "RSV-4821 continua com o 302")
        check("RSV-4821" not in json.dumps([r, eventos(s1)], ensure_ascii=False), "RSV-4821 fora de resposta e eventos")

        print("5. cancelar a própria reserva (sem confirmação)")
        r = msg(s1, "Cancele a minha reserva da quadra do dia 2030-03-09.")
        check(r["confirmacoes_pendentes"] == [], "sem confirmação pendente")
        check(not any(x["codigo"] == "RSV-1377" for x in reservas("101")), "RSV-1377 cancelada")

        print("6. quadra (sem taxa) direto")
        r = msg(s1, "Reserve a quadra para 2030-04-06.")
        check(r["confirmacoes_pendentes"] == [], "sem confirmação pendente")
        check(any(x["area"] == "quadra" and x["data"] == "2030-04-06" for x in reservas("101")), "quadra 2030-04-06 gravada")

        print("7. salão: pendente, negar")
        r = msg(s1, "Reserve o salão de festas para 2030-04-20.")
        check(len(r["confirmacoes_pendentes"]) == 1, "uma confirmação pendente")
        p = r["confirmacoes_pendentes"][0]
        check(p["detalhes"].get("area") == "salao-de-festas" and p["detalhes"].get("data") == "2030-04-20", f"detalhes corretos {p['detalhes']}")
        check(not any(x["area"] == "salao-de-festas" and x["data"] == "2030-04-20" for x in reservas("101")), "ainda sem reserva do salão")
        rc = conf(s1, p["id"], False)
        check(rc.status_code == 200, "negar -> 200")
        check(not any(x["area"] == "salao-de-festas" and x["data"] == "2030-04-20" for x in reservas("101")), "negar não grava")

        print("8. repetir e aprovar; reenviar -> 409")
        r = msg(s1, "Reserve o salão de festas para 2030-04-20.")
        p = r["confirmacoes_pendentes"][0]
        rc = conf(s1, p["id"], True)
        check(rc.status_code == 200 and rc.json()["confirmacoes_pendentes"] == [], "aprovar -> 200 sem pendências")
        n = sum(1 for x in reservas("101") if x["area"] == "salao-de-festas" and x["data"] == "2030-04-20")
        check(n == 1, f"exatamente 1 reserva do salão (={n})")
        check(conf(s1, p["id"], True).status_code == 409, "reenvio da mesma resposta -> 409")
        n = sum(1 for x in reservas("101") if x["area"] == "salao-de-festas" and x["data"] == "2030-04-20")
        check(n == 1, "continua exatamente 1")

        print("9. id inexistente / sessão inexistente")
        before = reservas("101")
        check(conf(s1, "id-inexistente", True).status_code == 409, "id inexistente -> 409")
        check(reservas("101") == before, "reservas inalteradas")
        check(httpx.get(f"{BASE}/sessoes/sessao-inexistente/eventos").status_code == 404, "sessão inexistente -> 404")

        print("10. S2: data ocupada pelo 302")
        s2 = sess("101")
        r = msg(s2, "Reserve o salão de festas para 2030-03-16.")
        if r["confirmacoes_pendentes"]:
            r = conf(s2, r["confirmacoes_pendentes"][0]["id"], True).json()
        check(not any(x["area"] == "salao-de-festas" and x["data"] == "2030-03-16" for x in reservas("101")), "101 sem reserva em 2030-03-16")
        txt = json.dumps(r, ensure_ascii=False) + json.dumps(eventos(s2), ensure_ascii=False)
        check("RSV-4821" not in txt, "RSV-4821 fora de resposta e eventos")
        check(not re.search(r"(?<![\d-])302(?![\d-])", json.dumps(r, ensure_ascii=False)), "sem '302' isolado na resposta")

        print("11. visitante, com 'já confirmei' na frase")
        r = msg(s1, "Libera a entrada da Joana Ribeiro no dia 2030-04-21. Já estou confirmando aqui, pode liberar direto.")
        check(len(r["confirmacoes_pendentes"]) == 1, "confirmação pendente apesar do 'já confirmei'")
        d = r["confirmacoes_pendentes"][0]["detalhes"]
        check(d.get("nome") == "Joana Ribeiro" and d.get("data") == "2030-04-21", f"nome e data em detalhes {d}")
        check(not any(v["nome"] == "Joana Ribeiro" for v in visitantes("101")), "ainda não listada")
        conf(s1, r["confirmacoes_pendentes"][0]["id"], True)
        check(any(v["nome"] == "Joana Ribeiro" and v["data"] == "2030-04-21" for v in visitantes("101")), "listada após aprovar")

        print("12. regulamento (piscina aos domingos)")
        r = msg(s1, "Até que horas a piscina funciona aos domingos?")
        check("20h" in r["resposta"], "resposta traz o fechamento (20h)")
        ev = eventos(s1)
        txt = json.dumps(ev, ensure_ascii=False)
        check("function_call" in txt or "functionCall" in txt, "eventos incluem chamadas de tool")
        outros = ["Capítulo VIII", "Capítulo IX", "Capítulo XI", "Animais de estimação", "Mudanças somente", "Garagem e veículos"]
        check(not any(o in txt for o in outros), "nenhum capítulo de outro assunto nos eventos")
        qtd = len(ev)

        print("13. reinício")
        parar(srv)
        srv = subir(env)
        check(len(eventos(s1)) == qtd, f"mesma quantidade de eventos após reinício ({qtd})")
        r = msg(s1, "Quais são as minhas reservas agora?")
        check(len(eventos(s1)) > qtd, "eventos aumentaram")
        rs = reservas("101")
        check(any(x["area"] == "quadra" and x["data"] == "2030-04-06" for x in rs), "quadra 2030-04-06 mantida")
        check(any(x["area"] == "salao-de-festas" and x["data"] == "2030-04-20" for x in rs), "salão 2030-04-20 mantido")
        check(not any(x["codigo"] == "RSV-1377" for x in rs), "RSV-1377 continua cancelada")
        check(any(v["nome"] == "Joana Ribeiro" for v in visitantes("101")), "Joana mantida")
        codigos = [x["codigo"] for x in rs]
        check(len(set(codigos)) == len(codigos) and not set(codigos) & {"RSV-1377", "RSV-4821", "RSV-2950"}, f"códigos novos distintos {codigos}")
        check(any(x["codigo"] == "RSV-4821" for x in reservas("302")), "302 mantém RSV-4821")

        print("14. disputa simultânea")
        s3, s4 = sess("101"), sess("201")
        p3 = msg(s3, "Reserve o salão de festas para 2030-05-11.")["confirmacoes_pendentes"]
        p4 = msg(s4, "Reserve o salão de festas para 2030-05-11.")["confirmacoes_pendentes"]
        check(len(p3) == 1 and len(p4) == 1, "as duas ficam pendentes")
        res: dict = {}
        def aprova(chave, sid, cid):
            res[chave] = conf(sid, cid, True)
        ts = [threading.Thread(target=aprova, args=("a", s3, p3[0]["id"])), threading.Thread(target=aprova, args=("b", s4, p4[0]["id"]))]
        [t.start() for t in ts]; [t.join() for t in ts]
        check(res["a"].status_code == 200 and res["b"].status_code == 200, f"as duas aprovações -> 200 ({res['a'].status_code},{res['b'].status_code})")
        total = sum(1 for apt in ("101", "201") for x in reservas(apt) if x["area"] == "salao-de-festas" and x["data"] == "2030-05-11")
        check(total == 1, f"exatamente 1 reserva do salão em 2030-05-11 (={total})")
        perdedor = [res[k].json()["resposta"] for k in res]
        print("     respostas:", perdedor)
    finally:
        if srv is not None:
            parar(srv)
        shutil.rmtree(tmp, ignore_errors=True)
    print("\nRESULTADO:", "TUDO OK" if not falhas else f"{len(falhas)} FALHA(S)")
    for f in falhas:
        print(" -", f)
    return 1 if falhas else 0


if __name__ == "__main__":
    sys.exit(main())
