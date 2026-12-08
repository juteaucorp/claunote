"""Double authentification des admins (verrou.py), sur la VM seulement : la seule façon de la réinitialiser.

    docker compose exec web python -m claunote.totp              premier admin (compte 1)
    docker compose exec web python -m claunote.totp camille      un autre compte admin

Après ça, l'admin scanne un nouveau QR code dans Réglages → Compte. Lève aussi un blocage après trop d'erreurs.
"""
import sys

from claunote import comptes, db, securite


def main(args: list[str]) -> str:
    db.init()
    identifiant = args[0] if args else None
    compte = db.compte_par_identifiant(identifiant) if identifiant else db.compte(1)
    if not compte or compte.get("supprime_le"):
        raise SystemExit(f"Compte « {identifiant} » introuvable.")
    if not comptes.est_admin(compte):
        raise SystemExit(f"« {compte['identifiant']} » n'est pas admin : seuls les admins ont la double authentification.")
    db.totp_effacer(compte["id"])
    securite.noter("code_admin", None, f"double authentification de {compte['identifiant']} réinitialisée sur la VM",
                   alerte=f"Double authentification de {compte['identifiant']} réinitialisée depuis la VM.")
    return (f"Double authentification de {compte['identifiant']} réinitialisée : scanne le nouveau QR code dans "
            "Réglages → Compte (Face ID / Touch ID marche toujours en attendant).")


if __name__ == "__main__":
    print(main(sys.argv[1:]))
    import threading
    for fil in threading.enumerate():   # l'alerte push part dans un fil : l'attendre avant de quitter
        if fil is not threading.current_thread():
            fil.join(15)
