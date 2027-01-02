"""La version de Claude Code de cette image répond-elle avec le forfait ? Demandé par la mise à jour AVANT le redémarrage.

    docker compose run --rm --no-deps -T web python -m claunote.essai_claude

Claude Code est repris à neuf chaque semaine, et une version peut cesser d'accepter le forfait : Anthropic annonce que
`claude -p` ignorera un jour CLAUDE_CODE_OAUTH_TOKEN par défaut (mode « bare », code.claude.com/docs/en/headless). Toute
l'IA de Claunote s'arrêterait d'un coup. infra/maj/action.sh garde alors la version d'avant et met à jour le reste.

Un seul appel, le plus petit possible (agent.sonder), avec les mêmes options que les vrais. La raison est écrite sur la
dernière ligne, et le code de fin dit :
    0  elle répond, ou elle a reconnu le forfait (limite d'usage), ou aucun jeton n'est réglé : rien à lui reprocher
    3  elle refuse : jeton pas reconnu, option disparue, programme cassé
    4  impossible à dire : réseau coupé, Claude en panne ou surchargé
"""
import os
import sys

REPOND, REFUSE, INCONNU = 0, 3, 4


def essayer() -> tuple[int, str]:
    from claunote import agent, reglages
    try:
        reglages.charger_dans_env()   # le jeton réglé sur le site passe avant celui du .env
        agent.rafraichir_env()
    except Exception as e:   # base injoignable : le jeton du .env, s'il y en a un
        print(f"réglages du site illisibles : {e.__class__.__name__}", flush=True)
    if not os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"):
        return REPOND, "aucun jeton Claude réglé : rien à essayer"
    agent.ATTENTES_PANNE = (20,)   # une panne passagère : un seul nouvel essai, la mise à jour attend
    try:
        with agent.forfait(True):   # travail interne : « Réponds OK », sans texte d'un compte
            agent.sonder()
    except (agent.LimiteAtteinte, agent.ModeleIndisponible) as e:
        return REPOND, f"forfait reconnu ({e})"
    except agent.ClaudeDeconnecte as e:
        return REFUSE, f"forfait pas reconnu : {e}"
    except agent.ClaudeIndisponible as e:
        return (INCONNU, f"Claude injoignable : {e}") if agent.PANNE.search(str(e)) else (REFUSE, str(e))
    except agent.ErreurAgent as e:
        return REFUSE, str(e)
    return REPOND, "Claude répond"


if __name__ == "__main__":
    code, raison = essayer()
    print(" ".join(raison.split())[:300], flush=True)
    sys.exit(code)
