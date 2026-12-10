"""Réinitialiser la double authentification d'un compte (verrou.py), sur la VM : la seule façon pour un admin.

    docker compose exec web python -m claunote.totp              premier admin (compte 1)
    docker compose exec web python -m claunote.totp camille      un autre compte (admin ou invité)

Après ça, le compte scanne un nouveau QR code (Réglages → Compte, ou à sa prochaine connexion si le code est
obligatoire pour lui). Lève aussi un blocage après trop d'erreurs.
"""
import sys

from claunote import comptes, db, securite


def main(args: list[str]) -> str:
    db.init()
    identifiant = args[0] if args else None
    compte = db.compte_par_identifiant(identifiant) if identifiant else db.compte(1)
    if not compte or compte.get("supprime_le"):
        raise SystemExit(f"Compte « {identifiant} » introuvable.")
    db.totp_effacer(compte["id"])
    securite.noter("code_admin", None, f"double authentification de {compte['identifiant']} réinitialisée sur la VM",
                   alerte=f"Double authentification de {compte['identifiant']} réinitialisée depuis la VM.")
    if comptes.est_admin(compte) or compte.get("totp_obligatoire"):
        return (f"Double authentification de {compte['identifiant']} réinitialisée : nouveau QR code à scanner à la "
                "prochaine connexion (ou dans Réglages → Compte ; l'empreinte ou le visage marche toujours).")
    return f"Double authentification de {compte['identifiant']} retirée : le mot de passe suffit de nouveau."


if __name__ == "__main__":
    print(main(sys.argv[1:]))
    import threading
    for fil in threading.enumerate():   # l'alerte push part dans un fil : l'attendre avant de quitter
        if fil is not threading.current_thread():
            fil.join(15)
