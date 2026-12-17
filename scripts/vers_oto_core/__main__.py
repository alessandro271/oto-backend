"""Convertir les projets d'oto 1 d'un espace d'arrivée en ZIP pour `node.import_tree` d'oto-core.

Usage, depuis la racine du dépôt :

    # depuis un instantané déposé par l'appelant (un dossier par projet) :
    python -m scripts.vers_oto_core --instantane <dossier> [--instantane <dossier> …] \\
        --sortie arbre.zip --rapport rapport.json

    # depuis la face REST d'une instance, sous le jeton de l'appelant, un espace à la fois :
    OTO_JETON=… python -m scripts.vers_oto_core --api https://<instance> --org <id> \\
        --repartition repartition.json --espace <nom> --jeton-env OTO_JETON \\
        --racine-fichiers admin/archives/oto-cx/fichiers --fichiers ./fichiers \\
        --sortie <nom>.zip --rapport <nom>.json

`--repartition` (voir `repartition.py`) dit où va chaque projet ; seuls les projets de
`--espace` sont convertis, mais les liens de tous sont lus, pour poser chaque tableau ou
procédure partagé chez son hôte. Sans répartition, les projets donnés forment un espace.

Le jeton n'est lu que dans la variable d'environnement que l'appelant nomme ; le script
n'ouvre aucun fichier de secrets et n'émet que des lectures. Il n'importe rien : le ZIP
s'importe ensuite dans oto-core par `node.import_tree`, sous les droits de la personne.

Fichiers bruts : `--racine-fichiers` est la racine où ils seront déposés (les pages
d'inventaire l'affichent) ; `--fichiers <dossier>` les télécharge sous ce dossier, rangés
`<id>-<slug-du-projet>/<nom>`, avec `<dossier>.manifeste.tsv` (chemin, taille). Le script
ne dépose rien. Le dépôt se fait ensuite, à la main, par exemple :

    rclone copy <dossier> otomata-shared:admin/archives/oto-cx/fichiers/
    rclone lsl otomata-shared:admin/archives/oto-cx/fichiers/   # tailles, contre le manifeste

Sorties : 0 — arbre écrit, rien de bloquant ; 1 — arbre écrit, mais ce que `bloquants`
liste en est resté dehors (ou un fichier n'a pas pu être préparé) ; 2 — rien n'a été
converti (source incomplète ou illisible, répartition invalide).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import repartition as rep
from .correspondance import Parametres, convertir
from .fichiers import preparer
from .lecture import LectureIncomplete, LectureInstantane, LectureRest
from .rapport import Rapport
from .zip_arbre import ecrire_zip


def _arguments(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="python -m scripts.vers_oto_core", description=__doc__.split("\n")[0])
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--instantane", type=Path, action="append",
                        help="dossier des réponses lues par l'appelant (un par projet)")
    source.add_argument("--api", help="adresse de l'instance (face REST), lue sous --jeton-env")
    p.add_argument("--org", type=int, help="org de la conversion ; un projet d'une autre org est exclu, "
                                           "sauf s'il est admis par la répartition")
    p.add_argument("--projet", type=int, action="append", help="projet à convertir (face REST, sans répartition)")
    p.add_argument("--repartition", type=Path, help="répartition des projets entre les espaces (JSON)")
    p.add_argument("--espace", help="l'espace converti, nommé dans la répartition")
    p.add_argument("--procedures-org", type=Path,
                   help="instantané : les procédures de l'org, corps compris (voir lecture.py)")
    p.add_argument("--racine-fichiers", help="racine de dépôt des fichiers bruts, affichée dans les inventaires")
    p.add_argument("--fichiers", type=Path, help="dossier local où télécharger les fichiers bruts")
    p.add_argument("--jeton-env", default="OTO_JETON", help="variable d'environnement qui porte le jeton")
    p.add_argument("--sortie", type=Path, required=True, help="chemin du ZIP écrit")
    p.add_argument("--rapport", type=Path, help="chemin du rapport JSON (sans contenu)")
    args = p.parse_args(argv)
    if (args.repartition is None) != (args.espace is None):
        p.error("--repartition et --espace vont ensemble")
    if args.api and args.org is None:
        p.error("--api exige --org")
    if args.api and not args.repartition and not args.projet:
        p.error("--api exige --repartition ou au moins un --projet")
    return args


class _Sources:
    """La source de chaque projet : son dossier d'instantané, ou la face REST sous son org."""

    def __init__(self, args: argparse.Namespace, repartition: rep.Repartition | None):
        self.args, self.repartition = args, repartition
        self.dossiers: dict[int, LectureInstantane] = {}
        self._rest: dict[int, LectureRest] = {}
        for dossier in args.instantane or []:
            lu = LectureInstantane(dossier)
            self.dossiers[lu.liens().projet_id] = lu

    def rest(self, org: int) -> LectureRest:
        if org not in self._rest:
            self._rest[org] = LectureRest(self.args.api, org, os.environ.get(self.args.jeton_env, ""))
        return self._rest[org]

    def de(self, projet_id: int):
        if not self.args.api:
            if projet_id not in self.dossiers:
                raise LectureIncomplete(f"aucun instantané pour le projet {projet_id}")
            return self.dossiers[projet_id]
        org = self.repartition.org_de_lecture(projet_id, self.args.org) if self.repartition else self.args.org
        return self.rest(org)

    def liens(self, projet_id: int):
        source = self.de(projet_id)
        return source.liens() if isinstance(source, LectureInstantane) else source.liens(projet_id)

    def adresse(self, projet_id: int, fichier_id: int):
        return self.de(projet_id).adresse_fichier(projet_id, fichier_id)

    def procedure_par_id(self, procedure_id: int):
        if self.args.api:
            return self.rest(self.args.org).procedure_par_id(procedure_id)
        return LectureInstantane.procedure_par_id(procedure_id, self.args.procedures_org)

    def procedures_org(self):
        if self.args.api:
            return self.rest(self.args.org).procedures_org()
        if self.args.procedures_org is None:
            raise LectureIncomplete("cet espace reçoit les procédures non liées : --procedures-org manque")
        return LectureInstantane.procedures_org(self.args.procedures_org)


def main(argv: list[str] | None = None) -> int:
    args = _arguments(sys.argv[1:] if argv is None else argv)
    rapport = Rapport()
    try:
        repartition = rep.charger(args.repartition) if args.repartition else None
        if repartition is not None and args.espace not in repartition.espaces:
            raise rep.RepartitionInvalide(f"l'espace {args.espace!r} n'est pas dans la répartition")
        sources = _Sources(args, repartition)
        if repartition is None:
            repartition = rep.une_seule(args.projet or list(sources.dossiers))
            args.espace = ""
        liens = {pid: sources.liens(pid) for pid in repartition.ordre()}
        if args.org is not None:
            autres = {pid for pid, l in liens.items()
                      if l.org_id != args.org and pid not in repartition.hors_org_admis}
            for pid in sorted(autres):
                rapport.laisser("projet_autre_org", projet=pid, org=liens[pid].org_id)
            repartition = repartition.sans(autres)
        hotes = rep.hotes(repartition, liens)
        projets = [sources.de(pid).lire(pid, repartition.tableau_exclu) for pid in repartition.espaces[args.espace]]
        liees = {ref for l in liens.values() for ref in l.procedures}
        procedures_org = []
        if repartition.procedures_non_liees == args.espace or (args.procedures_org and not args.repartition):
            procedures_org = [p for p in sources.procedures_org() if p.ref not in liees]
        procedures_org += [sources.procedure_par_id(i) for i in repartition.procedures_par_id.get(args.espace, [])
                           if str(i) not in liees and str(i) not in {p.ref for p in procedures_org}]
    except (LectureIncomplete, rep.RepartitionInvalide, OSError, json.JSONDecodeError, KeyError) as erreur:
        print(f"Rien n'a été converti : {erreur}", file=sys.stderr)
        return 2
    arbre = convertir(projets, rapport, Parametres(
        espace=args.espace, hotes=hotes if args.repartition else None,
        tableau_exclu=repartition.tableau_exclu, procedures_org=procedures_org,
        racine_fichiers=args.racine_fichiers))
    donnees = ecrire_zip(arbre.entrees, rapport)
    args.sortie.write_bytes(donnees)
    if args.fichiers:
        preparer(arbre.fichiers, args.fichiers, sources.adresse, rapport)
    if args.rapport:
        args.rapport.write_text(rapport.en_json() + "\n", encoding="utf-8")
    print(rapport.en_texte())
    return 1 if rapport.bloquants else 0


if __name__ == "__main__":
    sys.exit(main())
