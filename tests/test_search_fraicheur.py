"""Fraîcheur dans le classement de `oto_search` (12/12/2026) : décroissance de demi-vie
180 j bornée à 0,6, bonus 1,2 d'une page relue depuis sa dernière écriture, et la
réponse compacte de la face MCP (dates au jour, `verified_at` seulement s'il dit
quelque chose). DB stubée."""
from datetime import datetime, timedelta, timezone

import pydantic_core
import pytest

from oto_mcp import search as S

from test_search_semantic import _stub_sources

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)


def _il_y_a(jours: float) -> datetime:
    return NOW - timedelta(days=jours)


def test_decroissance_demi_vie_et_plancher():
    f = S.facteur_fraicheur
    assert f({"updated_at": NOW}, NOW) == 1.0
    assert abs(f({"updated_at": _il_y_a(S.FRAICHEUR_DEMI_VIE_JOURS)}, NOW) - 0.5) < 1e-9 \
        or f({"updated_at": _il_y_a(S.FRAICHEUR_DEMI_VIE_JOURS)}, NOW) == S.FRAICHEUR_PLANCHER
    assert abs(f({"updated_at": _il_y_a(90)}, NOW) - 0.5 ** 0.5) < 1e-9
    # Une page de référence très ancienne garde le plancher : elle sort encore.
    assert f({"updated_at": _il_y_a(3000)}, NOW) == S.FRAICHEUR_PLANCHER
    # Sans date (tableau, connecteur) : neutre ; ISO texte accepté.
    assert f({}, NOW) == 1.0
    assert f({"updated_at": NOW.isoformat()}, NOW) == 1.0


def test_bonus_verifiee_seulement_si_relue_apres_ecriture():
    f = S.facteur_fraicheur
    u = _il_y_a(10)
    base = f({"updated_at": u}, NOW)
    assert f({"updated_at": u, "verified_at": _il_y_a(5)}, NOW) == base * S.BONUS_VERIFIEE
    # Relue AVANT la dernière écriture : la relecture ne vaut plus pour ce texte.
    assert f({"updated_at": u, "verified_at": _il_y_a(20)}, NOW) == base


def test_page_recente_passe_devant_une_ancienne_au_meme_rang(monkeypatch):
    # Rangs lexicaux 1 (ancienne) et 2 (récente) : l'écart RRF est minime, la
    # fraîcheur départage.
    vieille = {"id": 1, "project_id": 1, "title": "V", "headline": "<b>x</b>",
               "updated_at": _il_y_a(720)}
    neuve = {"id": 2, "project_id": 1, "title": "N", "headline": "<b>x</b>",
             "updated_at": _il_y_a(1)}
    _stub_sources(monkeypatch, lexical=[vieille, neuve])
    out = S.search("u1", 7, "x", now=NOW)
    assert [h["ref"] for h in out["hits"]] == [2, 1]


def test_page_relue_passe_devant_a_age_egal(monkeypatch):
    a = {"id": 1, "project_id": 1, "title": "A", "headline": "<b>x</b>",
         "updated_at": _il_y_a(30)}
    b = {"id": 2, "project_id": 1, "title": "B", "headline": "<b>x</b>",
         "updated_at": _il_y_a(30), "verified_at": _il_y_a(2)}
    _stub_sources(monkeypatch, lexical=[a, b])
    out = S.search("u1", 7, "x", now=NOW)
    assert [h["ref"] for h in out["hits"]] == [2, 1]


def test_plancher_garde_un_premier_rang_ancien_devant_un_rang_lointain(monkeypatch):
    # Limite assumée du réglage (décision ouverte) : à 0,6 contre 1, un hit ancien de
    # rang 1 (1/61 × 0,6) passe DERRIÈRE un hit frais de rang ≤ 41 (1/101 > 0,00984).
    rows = [{"id": 1, "project_id": 1, "title": "old", "headline": "<b>x</b>",
             "updated_at": _il_y_a(5000)}]
    rows += [{"id": 100 + i, "project_id": 1, "title": f"n{i}", "headline": "<b>x</b>",
              "updated_at": NOW} for i in range(50)]
    _stub_sources(monkeypatch, lexical=rows)
    out = S.search("u1", 7, "x", now=NOW, limit=50)
    pos = [h["ref"] for h in out["hits"]].index(1)
    assert 30 <= pos <= 45


def _horodatage(d: datetime) -> str:
    """La forme que la base rend (`db._conn._str_dict_row`) : `AAAA-MM-JJ HH:MM:SS`."""
    return d.replace(tzinfo=None, microsecond=0).isoformat(sep=" ")


@pytest.mark.parametrize("part_relue", [0, 3, 1])   # aucune, un tiers, toutes
def test_face_agent_toujours_plus_courte_qu_avant(monkeypatch, part_relue):
    rows = [{"id": i, "project_id": 1, "title": f"Page {i}", "headline": "<b>x</b> y",
             "updated_at": _horodatage(_il_y_a(i)),
             "verified_at": (_horodatage(_il_y_a(i - 0.5))
                             if part_relue and i % part_relue == 0 else None)}
            for i in range(1, 21)]
    _stub_sources(monkeypatch, lexical=rows)
    out = S.search("u1", 7, "x", now=NOW)
    # Avant ce lot : mêmes hits, horodatage complet, aucune clé `verified_at`.
    avant = {**out, "hits": [{k: v for k, v in h.items() if k != "verified_at"}
                             for h in out["hits"]]}
    taille_avant = len(pydantic_core.to_json(avant))
    compacte = S.compacter_pour_agent(out)
    assert len(pydantic_core.to_json(compacte)) < taille_avant
    assert all("verified_at" not in h for h in compacte["hits"])
    h2 = next(h for h in compacte["hits"] if h["ref"] == 2)
    attendu = _il_y_a(2).date().isoformat()
    assert h2["updated_at"] == (attendu + S.MARQUE_VERIFIEE if part_relue in (1,) else attendu)


def test_verified_at_absent_quand_la_relecture_ne_vaut_plus(monkeypatch):
    rows = [{"id": 1, "project_id": 1, "title": "A", "headline": "<b>x</b>",
             "updated_at": _horodatage(_il_y_a(1)), "verified_at": _horodatage(_il_y_a(9))}]
    _stub_sources(monkeypatch, lexical=rows)
    out = S.search("u1", 7, "x", now=NOW)
    assert "verified_at" not in out["hits"][0]


def test_skills_et_guides_ne_declinent_pas():
    from datetime import datetime, timedelta, timezone
    now = datetime(2026, 12, 14, tzinfo=timezone.utc)
    vieux = (now - timedelta(days=900)).isoformat()
    for kind in ("procedure", "guide"):
        assert S.facteur_fraicheur({"kind": kind, "updated_at": vieux}, now) == 1.0
    assert S.facteur_fraicheur({"kind": "page", "updated_at": vieux}, now) == S.FRAICHEUR_PLANCHER
