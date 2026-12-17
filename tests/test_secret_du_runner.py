"""`oto-mcp runner secret` (#2269) : le secret de machine du runner d'une instance, gardé
ou créé par la mise en ligne, jamais sur la sortie.

La base est doublée ici (`db.runner_workers`, une table en mémoire au même contrat :
le haché seul, révocation, label) ; le SQL des trois gestes est éprouvé en base réelle
par `tests/test_runner_workers_db.py`."""
from __future__ import annotations

import os
import stat

import pytest

from oto_mcp import cli, secret_du_runner as sr
from oto_mcp.db import runner_workers


class Base:
    """`runner_platform_workers` en mémoire : secret → ligne, comme le haché en base."""

    def __init__(self):
        self.lignes: list[dict] = []
        self.n = 0

    def create(self, label):
        self.n += 1
        ligne = {"worker_sub": f"worker:{self.n:08x}", "label": label.strip(),
                 "secret": f"otow_secret{self.n}", "revoked_at": None, "declared": True}
        self.lignes.append(ligne)
        return {"worker_sub": ligne["worker_sub"], "label": ligne["label"],
                "created_at": "t", "secret": ligne["secret"]}

    def verify(self, secret):
        for l in self.lignes:
            if l["secret"] == secret and l["revoked_at"] is None:
                return {"worker_sub": l["worker_sub"], "label": l["label"]}
        return None

    def list(self):
        return [{k: v for k, v in l.items() if k != "secret"} for l in self.lignes]

    def revoke(self, sub):
        for l in self.lignes:
            if l["worker_sub"] == sub and l["revoked_at"] is None:
                l["revoked_at"] = "maintenant"
                return True
        return False

    def actifs(self, label="exemple-prod recette"):
        return [l["worker_sub"] for l in self.lignes
                if l["label"] == label and l["revoked_at"] is None]


@pytest.fixture
def base(monkeypatch):
    b = Base()
    monkeypatch.setattr(runner_workers, "create_platform_worker", b.create)
    monkeypatch.setattr(runner_workers, "verify_worker_secret", b.verify)
    monkeypatch.setattr(runner_workers, "list_platform_workers", b.list)
    monkeypatch.setattr(runner_workers, "revoke_platform_worker", b.revoke)
    return b


LABEL = "exemple-prod recette"


def test_premiere_montee_cree_le_worker_et_ecrit_le_secret_en_0600(base, tmp_path, capsys):
    f = tmp_path / "runner.env"
    assert sr.main(["secret", "--fichier", str(f), "--label", LABEL]) == 0
    assert f.read_text() == "OTO_WORKER_SECRET=otow_secret1\n"
    assert stat.S_IMODE(os.stat(f).st_mode) == 0o600
    assert base.actifs() == ["worker:00000001"]
    sortie = capsys.readouterr()
    # le secret ne sort JAMAIS : ni sur la sortie, ni sur l'erreur
    assert "otow_" not in sortie.out + sortie.err
    assert "worker:00000001 déclaré" in sortie.out


def test_la_montee_suivante_garde_le_secret(base, tmp_path, capsys):
    f = tmp_path / "runner.env"
    assert sr.assurer(f, LABEL) == (sr.CREE, "worker:00000001")
    assert sr.assurer(f, LABEL) == (sr.GARDE, "worker:00000001")
    assert f.read_text() == "OTO_WORKER_SECRET=otow_secret1\n"
    assert len(base.lignes) == 1


def test_un_secret_revoque_est_remplace(base, tmp_path):
    f = tmp_path / "runner.env"
    sr.assurer(f, LABEL)
    base.revoke("worker:00000001")
    assert sr.assurer(f, LABEL) == (sr.CREE, "worker:00000002")
    assert f.read_text() == "OTO_WORKER_SECRET=otow_secret2\n"


def test_un_fichier_perdu_revoque_les_anciens_du_meme_label_seulement(base, tmp_path):
    f = tmp_path / "runner.env"
    sr.assurer(f, LABEL)
    base.create("un autre worker")           # posé à la main, autre label : intouché
    f.unlink()
    assert sr.assurer(f, LABEL) == (sr.CREE, "worker:00000003")
    assert base.actifs() == ["worker:00000003"]
    assert base.actifs("un autre worker") == ["worker:00000002"]


def test_un_fichier_sans_secret_ou_inconnu_est_remplace(base, tmp_path):
    f = tmp_path / "runner.env"
    f.write_text("AUTRE=1\n")
    assert sr.assurer(f, LABEL)[0] == sr.CREE
    f.write_text("OTO_WORKER_SECRET=otow_inconnu\n")
    assert sr.assurer(f, LABEL)[0] == sr.CREE
    assert f.read_text() == "OTO_WORKER_SECRET=otow_secret2\n"


def test_une_ecriture_impossible_revoque_le_worker_cree(base, tmp_path, capsys):
    f = tmp_path / "absent" / "runner.env"
    assert sr.main(["secret", "--fichier", str(f), "--label", LABEL]) == 1
    assert "l'amorce du rôle n'a pas tourné" in capsys.readouterr().err
    assert base.actifs() == []                # aucun worker actif dont personne n'a le secret


def test_un_label_vide_refuse(base, tmp_path):
    with pytest.raises(sr.Refus):
        sr.assurer(tmp_path / "runner.env", "  ")
    assert base.lignes == []


def test_l_ecriture_remplace_atomiquement_sans_reste(base, tmp_path):
    f = tmp_path / "runner.env"
    (tmp_path / "runner.env.nouveau").write_text("reste d'une montée tuée")
    sr.assurer(f, LABEL)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["runner.env"]


def test_le_point_d_entree_aiguille_runner(base, tmp_path, monkeypatch):
    f = tmp_path / "runner.env"
    monkeypatch.setattr("sys.argv", ["oto-mcp", "runner", "secret", "--fichier", str(f),
                                     "--label", LABEL])
    with pytest.raises(SystemExit) as fin:
        cli.main()
    assert fin.value.code == 0
    assert f.read_text().startswith("OTO_WORKER_SECRET=otow_")
