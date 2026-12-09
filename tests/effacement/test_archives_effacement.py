"""Les archives froides du journal, réécrites sans l'org effacée (`effacement.archives`).

Un seau en mémoire porte deux mois archivés, au format de `deploy/archive_tool_calls.py`
(CSV gzip, en-tête, `NULL` = champ vide). Le registre `journal_archives` est le vrai.
"""
from __future__ import annotations

import csv
import gzip
import io

import pytest

psycopg = pytest.importorskip("psycopg")
from psycopg.rows import dict_row  # noqa: E402

from oto_mcp.effacement import archives  # noqa: E402

ORG, PARTANT = 42, "compte-qui-part"


class _Absent(Exception):
    response = {"Error": {"Code": "404"}}


class Seau:
    def __init__(self):
        self.objets: dict[str, bytes] = {}

    def get_object(self, Bucket, Key):  # noqa: N803
        return {"Body": io.BytesIO(self.objets[Key])}

    def head_object(self, Bucket, Key):  # noqa: N803
        if Key not in self.objets:
            raise _Absent()
        return {"ContentLength": len(self.objets[Key])}

    def upload_file(self, chemin, Bucket, Key):  # noqa: N803
        with open(chemin, "rb") as f:
            self.objets[Key] = f.read()

    def delete_object(self, Bucket, Key):  # noqa: N803
        self.objets.pop(Key, None)


def _archive(lignes: list[list[str]]) -> bytes:
    tampon = io.StringIO()
    w = csv.writer(tampon)
    w.writerow(["id", "created_at", "sub", "org_id", "tool", "args"])
    w.writerows(lignes)
    return gzip.compress(tampon.getvalue().encode())


def _relire(seau: Seau, cle: str) -> list[list[str]]:
    with gzip.open(io.BytesIO(seau.objets[cle]), "rt", newline="") as f:
        return list(csv.reader(f))[1:]


@pytest.fixture
def conn(live, pg_module_dsn):
    with psycopg.connect(pg_module_dsn, autocommit=True, row_factory=dict_row) as c:
        c.execute("DELETE FROM journal_archives")
        yield c


def test_les_lignes_de_l_org_et_des_partants_sortent_le_reste_demeure(conn):
    seau = Seau()
    seau.objets["journal/tool_calls/2026-08.csv.gz"] = _archive([
        ["1", "t", "x", str(ORG), "oto_doc", '{"a": "secret de l\'org"}'],
        ["2", "t", PARTANT, "", "oto_whoami", "{}"],
        ["3", "t", "voisin", "7", "oto_doc", "{}"],
        ["4", "t", PARTANT, "7", "oto_doc", "{}"],   # dans une AUTRE org : reste
    ])
    seau.objets["journal/tool_calls/2026-09.csv.gz"] = _archive([["5", "t", "voisin", "7", "x", "{}"]])
    conn.execute("INSERT INTO journal_archives (mois, cle, lignes) VALUES "
                 "('2026-08', 'journal/tool_calls/2026-08.csv.gz', 4), "
                 "('2026-09', 'journal/tool_calls/2026-09.csv.gz', 1)")
    out = archives.reecrire(conn, seau, "seau", id_effacement=9, org_id=ORG,
                            partants=(PARTANT,), depuis_mois="2026-01")
    assert out == {"mois_lus": 2, "mois_reecrits": 1, "lignes_retirees": 2}
    neuve = "journal/tool_calls/2026-08.effacement-9.csv.gz"
    assert "journal/tool_calls/2026-08.csv.gz" not in seau.objets
    assert [r[0] for r in _relire(seau, neuve)] == ["3", "4"]
    reg = {r["mois"]: r for r in conn.execute("SELECT mois, cle, lignes FROM journal_archives")}
    assert (reg["2026-08"]["cle"], reg["2026-08"]["lignes"]) == (neuve, 2)
    # Le mois sans rien de l'org n'est pas touché.
    assert reg["2026-09"]["cle"] == "journal/tool_calls/2026-09.csv.gz"
    # Rejouer ne refait rien.
    assert archives.reecrire(conn, seau, "seau", id_effacement=9, org_id=ORG,
                             partants=(PARTANT,), depuis_mois="2026-01")["mois_reecrits"] == 0


def test_les_lignes_gardees_sont_recopiees_octet_pour_octet(conn):
    """NULL (champ vide) et chaîne vide (`""`) ne se confondent pas, et un champ sur
    plusieurs lignes reste entier : la ligne gardée est celle de la source, telle quelle."""
    seau = Seau()
    garde = 'g1,t,voisin,7,oto_doc,"multi\nligne ""guillemets"""\r\n' \
            'g2,t,,7,"",\r\n'
    brut = ("id,created_at,sub,org_id,tool,args\r\n" + garde +
            f'x1,t,x,{ORG},oto_doc,"secret"\r\n').encode()
    seau.objets["journal/tool_calls/2026-08.csv.gz"] = gzip.compress(brut)
    conn.execute("INSERT INTO journal_archives (mois, cle, lignes) VALUES "
                 "('2026-08', 'journal/tool_calls/2026-08.csv.gz', 3)")
    archives.reecrire(conn, seau, "seau", id_effacement=9, org_id=ORG, partants=(),
                      depuis_mois="2026-01")
    neuf = gzip.decompress(seau.objets["journal/tool_calls/2026-08.effacement-9.csv.gz"])
    assert neuf.decode() == "id,created_at,sub,org_id,tool,args\r\n" + garde


def test_un_compte_qui_ne_tombe_pas_juste_ne_reecrit_rien(conn):
    seau = Seau()
    seau.objets["journal/tool_calls/2026-08.csv.gz"] = _archive([["1", "t", "x", str(ORG), "t", "{}"]])
    conn.execute("INSERT INTO journal_archives (mois, cle, lignes) VALUES "
                 "('2026-08', 'journal/tool_calls/2026-08.csv.gz', 3)")
    with pytest.raises(archives.ArchiveNonReecrite):
        archives.reecrire(conn, seau, "seau", id_effacement=9, org_id=ORG, partants=(),
                          depuis_mois="2026-01")
    assert list(seau.objets) == ["journal/tool_calls/2026-08.csv.gz"]


class _Refus(Exception):
    response = {"Error": {"Code": "AccessDenied"}}


class SeauQuiRefuseUneSuppression(Seau):
    """La suppression de l'ancien objet lève une fois (refus d'accès, panne réseau),
    APRÈS le dépôt de la neuve et le repointage du registre."""

    def __init__(self):
        super().__init__()
        self.refus = 1

    def delete_object(self, Bucket, Key):  # noqa: N803
        if self.refus:
            self.refus -= 1
            raise _Refus()
        super().delete_object(Bucket, Key)


def _passage(conn, seau, recu: dict, *, id_effacement: int, org_id: int) -> None:
    """Le geste de `travail` : le reçu `archives` n'est noté que si `reecrire` rend."""
    recu["archives"] = archives.reecrire(conn, seau, "seau", id_effacement=id_effacement,
                                         org_id=org_id, partants=(), depuis_mois="2026-01")


def test_une_suppression_coupee_se_rejoue_et_le_recu_attend(conn):
    seau = SeauQuiRefuseUneSuppression()
    origine = "journal/tool_calls/2026-08.csv.gz"
    neuve = "journal/tool_calls/2026-08.effacement-9.csv.gz"
    seau.objets[origine] = _archive([["1", "t", "x", str(ORG), "t", "{}"],
                                     ["2", "t", "voisin", "7", "t", "{}"]])
    conn.execute("INSERT INTO journal_archives (mois, cle, lignes) VALUES "
                 "('2026-08', %s, 2)", (origine,))
    recu: dict = {}
    with pytest.raises(_Refus):
        _passage(conn, seau, recu, id_effacement=9, org_id=ORG)
    # Le registre pointe déjà la neuve, l'origine est restée, rien n'est noté.
    assert conn.execute("SELECT cle FROM journal_archives").fetchone()["cle"] == neuve
    assert origine in seau.objets and recu == {}
    _passage(conn, seau, recu, id_effacement=9, org_id=ORG)
    assert sorted(seau.objets) == [neuve]
    assert [r[0] for r in _relire(seau, neuve)] == ["2"]
    assert "archives" in recu


def test_une_origine_qui_reste_leve_nommee(conn):
    """La suppression rend sans erreur mais l'objet reste : l'étape n'est pas faite."""
    class SeauSourd(Seau):
        def delete_object(self, Bucket, Key):  # noqa: N803
            pass

    seau = SeauSourd()
    origine = "journal/tool_calls/2026-08.csv.gz"
    seau.objets[origine] = _archive([["1", "t", "x", str(ORG), "t", "{}"],
                                     ["2", "t", "voisin", "7", "t", "{}"]])
    conn.execute("INSERT INTO journal_archives (mois, cle, lignes) VALUES "
                 "('2026-08', %s, 2)", (origine,))
    for _ in range(2):   # le passage suivant ne se dit pas fait non plus
        with pytest.raises(archives.ArchiveNonReecrite, match=origine.replace(".", r"\.")):
            archives.reecrire(conn, seau, "seau", id_effacement=9, org_id=ORG, partants=(),
                              depuis_mois="2026-01")


def test_deux_effacements_enchaines_sur_le_meme_mois(conn):
    seau = SeauQuiRefuseUneSuppression()
    seau.refus = 0
    origine = "journal/tool_calls/2026-08.csv.gz"
    seau.objets[origine] = _archive([["1", "t", "x", str(ORG), "t", "{}"],
                                     ["2", "t", "y", "77", "t", "{}"],
                                     ["3", "t", "voisin", "7", "t", "{}"]])
    conn.execute("INSERT INTO journal_archives (mois, cle, lignes) VALUES "
                 "('2026-08', %s, 3)", (origine,))
    archives.reecrire(conn, seau, "seau", id_effacement=9, org_id=ORG, partants=(),
                      depuis_mois="2026-01")
    apres_9 = "journal/tool_calls/2026-08.effacement-9.csv.gz"
    apres_11 = "journal/tool_calls/2026-08.effacement-9.effacement-11.csv.gz"
    assert archives.origines(apres_11) == [(11, apres_9), (9, origine)]
    # Le second effacement voit sa suppression coupée, puis la rejoue : il retire SON
    # origine (la sortie du premier), pas celle du premier.
    seau.refus = 1
    with pytest.raises(_Refus):
        archives.reecrire(conn, seau, "seau", id_effacement=11, org_id=77, partants=(),
                          depuis_mois="2026-01")
    assert sorted(seau.objets) == [apres_9, apres_11]
    out = archives.reecrire(conn, seau, "seau", id_effacement=11, org_id=77, partants=(),
                            depuis_mois="2026-01")
    assert out["mois_lus"] == 1
    assert sorted(seau.objets) == [apres_11]
    assert [r[0] for r in _relire(seau, apres_11)] == ["3"]
    reg = conn.execute("SELECT cle, lignes FROM journal_archives").fetchone()
    assert (reg["cle"], reg["lignes"]) == (apres_11, 1)


def test_l_origine_laissee_par_un_effacement_anterieur_bloque_sans_etre_retiree(conn):
    """Un effacement antérieur a laissé son origine (suppression coupée avant ce
    correctif) : elle porte aussi les lignes de l'org courante. Le second ne la retire
    pas — elle n'est pas la sienne — mais ne se dit pas fait : il la nomme."""
    seau = Seau()
    origine = "journal/tool_calls/2026-08.csv.gz"
    apres_9 = "journal/tool_calls/2026-08.effacement-9.csv.gz"
    seau.objets[origine] = _archive([["1", "t", "x", str(ORG), "t", "{}"],
                                     ["2", "t", "y", "77", "t", "{}"]])
    seau.objets[apres_9] = _archive([["2", "t", "y", "77", "t", "{}"]])
    conn.execute("INSERT INTO journal_archives (mois, cle, lignes) VALUES "
                 "('2026-08', %s, 1)", (apres_9,))
    with pytest.raises(archives.ArchiveNonReecrite, match=r"effacement 9"):
        archives.reecrire(conn, seau, "seau", id_effacement=11, org_id=77, partants=(),
                          depuis_mois="2026-01")
    assert origine in seau.objets
    assert "journal/tool_calls/2026-08.effacement-9.effacement-11.csv.gz" in seau.objets
