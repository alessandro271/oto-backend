"""Convertir un ou plusieurs projets d'oto 1 en ZIP pour `node.import_tree` d'oto-core.

Usage, depuis la racine du dépôt :

    # depuis un instantané déposé par l'appelant (un dossier par projet) :
    python -m scripts.vers_oto_core --instantane <dossier> [--instantane <dossier> …] \\
        --sortie arbre.zip --rapport rapport.json

    # depuis la face REST d'une instance, sous le jeton de l'appelant :
    OTO_JETON=… python -m scripts.vers_oto_core --api https://<instance> --org <id> \\
        --projet <id> [--projet <id> …] --jeton-env OTO_JETON --sortie arbre.zip

Le jeton n'est lu que dans la variable d'environnement que l'appelant nomme ; le script
n'ouvre aucun fichier de secrets et n'émet que des lectures. Il n'importe rien : le ZIP
s'importe ensuite dans oto-core par `node.import_tree`, sous les droits de la personne.

Sorties : 0 — arbre écrit, rien de bloquant ; 1 — arbre écrit, mais l'import refuserait ce
que `bloquants` liste (laissé hors de l'arbre) ; 2 — rien n'a été converti (source
incomplète ou illisible).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .correspondance import convertir
from .lecture import LectureIncomplete, LectureInstantane, LectureRest
from .rapport import Rapport
from .zip_arbre import ecrire_zip


def _arguments(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="python -m scripts.vers_oto_core", description=__doc__.split("\n")[0])
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--instantane", type=Path, action="append",
                        help="dossier des réponses lues par l'appelant (un par projet)")
    source.add_argument("--api", help="adresse de l'instance (face REST), lue sous --jeton-env")
    p.add_argument("--org", type=int, help="organisation des projets (face REST)")
    p.add_argument("--projet", type=int, action="append", help="projet à convertir (face REST)")
    p.add_argument("--jeton-env", default="OTO_JETON", help="variable d'environnement qui porte le jeton")
    p.add_argument("--sortie", type=Path, required=True, help="chemin du ZIP écrit")
    p.add_argument("--rapport", type=Path, help="chemin du rapport JSON (sans contenu)")
    args = p.parse_args(argv)
    if args.api and (args.org is None or not args.projet):
        p.error("--api exige --org et au moins un --projet")
    return args


def main(argv: list[str] | None = None) -> int:
    args = _arguments(sys.argv[1:] if argv is None else argv)
    try:
        if args.instantane:
            projets = []
            for dossier in args.instantane:
                entete = json.loads((dossier / "projet.json").read_text(encoding="utf-8"))
                projets.append(LectureInstantane(dossier).lire(entete["id"]))
        else:
            source = LectureRest(args.api, args.org, os.environ.get(args.jeton_env, ""))
            projets = [source.lire(pid) for pid in args.projet]
    except (LectureIncomplete, OSError, json.JSONDecodeError, KeyError) as erreur:
        print(f"Rien n'a été converti : {erreur}", file=sys.stderr)
        return 2
    rapport = Rapport()
    donnees = ecrire_zip(convertir(projets, rapport), rapport)
    args.sortie.write_bytes(donnees)
    if args.rapport:
        args.rapport.write_text(rapport.en_json() + "\n", encoding="utf-8")
    print(rapport.en_texte())
    return 1 if rapport.bloquants else 0


if __name__ == "__main__":
    sys.exit(main())
